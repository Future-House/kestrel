"""Durable campaign state in one SQLite file, with outputs kept by content hash.

Every state change and its event commit in one transaction. The prompt's intent commits before
the prompt is sent, so an attempt interrupted by a crash was either never sent, which is safe to
repeat, or has an ``unknown`` outcome, which a person resolves. A task's lock file is held by the
controller and inherited by the agent process, so a held lock means one of them is alive.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from kestrel.api.files import atomic_write_bytes, sha256_bytes
from kestrel.campaign.plan import AgentSpec, Limits, Plan
from kestrel.models.handoff import HandoffManifest, HandoffOutput

SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE campaigns (
    id TEXT PRIMARY KEY, objective TEXT NOT NULL, limits TEXT NOT NULL, agents TEXT NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE investigations (
    id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id),
    objective TEXT NOT NULL
);
CREATE TABLE tasks (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id),
    investigation_id TEXT NOT NULL REFERENCES investigations(id),
    prompt TEXT NOT NULL, agent TEXT NOT NULL, workspace TEXT NOT NULL,
    outputs TEXT NOT NULL, reserve_usd REAL, withdrawn INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE dependencies (
    task_id TEXT NOT NULL REFERENCES tasks(id), needs TEXT NOT NULL REFERENCES tasks(id),
    PRIMARY KEY (task_id, needs)
);
CREATE TABLE attempts (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, task_id TEXT NOT NULL REFERENCES tasks(id),
    agent TEXT NOT NULL, state TEXT NOT NULL, resumes TEXT REFERENCES attempts(id),
    session_id TEXT, process_group INTEGER, started_at TEXT NOT NULL, sent_at TEXT, ended_at TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0, reason TEXT,
    session_usd REAL, session_tokens INTEGER, cost_usd REAL,
    cost_final INTEGER NOT NULL DEFAULT 0, handoff TEXT, reply_sha256 TEXT
);
CREATE UNIQUE INDEX one_active_attempt ON attempts(task_id) WHERE state IN ('starting','running');
CREATE TABLE events (
    seq INTEGER PRIMARY KEY, campaign_id TEXT NOT NULL REFERENCES campaigns(id),
    subject TEXT NOT NULL, kind TEXT NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL
);
"""


class State(StrEnum):
    STARTING = "starting"  # Recorded; the prompt has not been sent.
    RUNNING = "running"  # The prompt was sent, or was about to be.
    SUCCEEDED = "succeeded"  # The turn ended and every declared output was archived.
    FAILED = "failed"
    CANCELLED = "cancelled"  # The agent confirmed the cancellation.
    UNKNOWN = "unknown"  # Work may have happened. A person must resolve it.


ACTIVE = (State.STARTING, State.RUNNING)


class Refused(ValueError):
    """The campaign's state or limits do not allow this action."""


def _left_running(group: int | None) -> bool:
    """Whether commands outlived the agent that led this process group.

    Commands may not inherit the task's lock, but a group keeps its ID while any member lives.
    The agent does hold the lock, so a live leader with a free lock is a reused process ID.
    """
    if group is None:
        return False
    try:
        os.kill(group, 0)
        return False
    except PermissionError:
        return False
    except ProcessLookupError:
        pass
    try:
        os.killpg(group, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _hash(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


class Store:
    def __init__(self, root: Path):
        self.root = Path(os.path.abspath(root))
        self.path = self.root / "campaigns.sqlite3"

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    raise Refused(f"Campaign store version {version} is not supported.")
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    def open(self, *, create: bool = False) -> Store:
        if self.path.is_file():
            return self
        if not create:
            raise Refused(f"No campaign store at {self.root}.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Build the file aside, so an interrupted creation never leaves a partial schema.
        fd, name = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        os.close(fd)
        db = sqlite3.connect(name)
        try:
            db.executescript(f"BEGIN; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
        finally:
            db.close()
        try:
            os.link(name, self.path)
        except FileExistsError:
            pass  # Another process created the store first.
        finally:
            os.unlink(name)
        return self

    def _event(
        self, db: sqlite3.Connection, campaign: str, subject: str, kind: str, /, **data: Any
    ) -> str:
        at = datetime.now(UTC).isoformat()
        db.execute(
            "INSERT INTO events (campaign_id, subject, kind, at, data) VALUES (?, ?, ?, ?, ?)",
            (campaign, subject, kind, at, json.dumps(data, sort_keys=True)),
        )
        return at

    @staticmethod
    def _one(db: sqlite3.Connection, table: str, identity: str) -> sqlite3.Row:
        row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (identity,)).fetchone()
        if row is None:
            raise Refused(f"No {table[:-1]} named {identity}.")
        return row

    def create(self, plan: Plan) -> None:
        for task in (task for item in plan.investigations for task in item.tasks):
            if self.root.resolve().is_relative_to(Path(task.workspace).resolve()):
                raise Refused(
                    f"The campaign store is inside the workspace of task {task.id}, where an "
                    "agent could edit it. Choose a store outside every workspace."
                )
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM campaigns WHERE id = ?", (plan.id,)).fetchone():
                raise Refused(f"Campaign {plan.id} already exists.")
            agents = {name: spec.model_dump() for name, spec in plan.agents.items()}
            db.execute(
                "INSERT INTO campaigns (id, objective, limits, agents) VALUES (?, ?, ?, ?)",
                (plan.id, plan.objective, plan.limits.model_dump_json(), json.dumps(agents)),
            )
            for item in plan.investigations:
                investigation = f"{plan.id}/{item.id}"
                db.execute(
                    "INSERT INTO investigations VALUES (?, ?, ?)",
                    (investigation, plan.id, item.objective),
                )
                for task in item.tasks:
                    identity = f"{investigation}/{task.id}"
                    db.execute(
                        "INSERT INTO tasks (id, campaign_id, investigation_id, prompt, agent,"
                        " workspace, outputs, reserve_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (identity, plan.id, investigation, task.prompt, task.agent,
                         task.workspace, json.dumps(task.outputs), task.reserve_usd),
                    )
                    db.executemany(
                        "INSERT INTO dependencies VALUES (?, ?)",
                        [(identity, f"{investigation}/{name}") for name in set(task.depends_on)],
                    )
            self._event(db, plan.id, plan.id, "created")

    def pause(self, campaign: str, paused: bool) -> None:
        """Stop or allow new attempts. Attempts already running continue."""
        with self.transaction() as db:
            self._one(db, "campaigns", campaign)
            db.execute("UPDATE campaigns SET paused = ? WHERE id = ?", (paused, campaign))
            self._event(db, campaign, campaign, "paused" if paused else "unpaused")

    def agents(self, campaign: str) -> dict[str, AgentSpec]:
        with self.transaction() as db:
            saved = json.loads(self._one(db, "campaigns", campaign)["agents"])
        return {name: AgentSpec.model_validate(spec) for name, spec in saved.items()}

    @staticmethod
    def _attempts(db: sqlite3.Connection, task: str) -> list[sqlite3.Row]:
        """Attempts that count: one that ended before its prompt was sent did no work."""
        return db.execute(
            "SELECT * FROM attempts WHERE task_id = ? AND"
            " (sent_at IS NOT NULL OR state = 'starting') ORDER BY seq", (task,),
        ).fetchall()

    def _status(self, db: sqlite3.Connection, task: sqlite3.Row) -> str:
        """Derived from the attempts, so a task and its attempts cannot disagree."""
        if attempts := self._attempts(db, task["id"]):
            return attempts[-1]["state"]
        if task["withdrawn"]:
            return State.CANCELLED
        return "blocked" if self._unmet(db, task["id"]) else "ready"

    def _unmet(self, db: sqlite3.Connection, task: str) -> list[str]:
        needs = db.execute(
            "SELECT t.* FROM dependencies d JOIN tasks t ON t.id = d.needs WHERE d.task_id = ?",
            (task,),
        ).fetchall()
        return [need["id"] for need in needs if self._status(db, need) != State.SUCCEEDED]

    @staticmethod
    def _charge(attempt: sqlite3.Row, reserve: float | None) -> float:
        """An unknown or unfinished cost keeps its reservation, because unknown is not zero."""
        if attempt["sent_at"] is None and attempt["state"] not in ACTIVE:
            return 0.0
        if attempt["cost_final"] and attempt["cost_usd"] is not None:
            return attempt["cost_usd"]
        return max(reserve or 0.0, attempt["cost_usd"] or 0.0)

    def _charged(self, db: sqlite3.Connection, campaign: str) -> float:
        rows = db.execute(
            "SELECT a.*, t.reserve_usd FROM attempts a JOIN tasks t ON t.id = a.task_id"
            " WHERE t.campaign_id = ?", (campaign,),
        )
        return sum(self._charge(row, row["reserve_usd"]) for row in rows)

    def ready(self, campaign: str) -> list[str]:
        with self.transaction() as db:
            tasks = db.execute(
                "SELECT * FROM tasks WHERE campaign_id = ? ORDER BY seq", (campaign,)
            ).fetchall()
            return [task["id"] for task in tasks if self._status(db, task) == "ready"]

    def snapshot(self, campaign: str) -> dict[str, Any]:
        with self.transaction() as db:
            row = self._one(db, "campaigns", campaign)
            tasks = []
            for task in db.execute(
                "SELECT * FROM tasks WHERE campaign_id = ? ORDER BY seq", (campaign,)
            ).fetchall():
                attempts = db.execute(
                    "SELECT * FROM attempts WHERE task_id = ? ORDER BY seq", (task["id"],)
                ).fetchall()
                tasks.append({
                    "id": task["id"], "status": self._status(db, task),
                    "attempts": [
                        {**dict(a), "handoff": json.loads(a["handoff"]) if a["handoff"] else None,
                         "log": str(self.log_path(a["id"]))}
                        for a in attempts
                    ],
                })
            unknown = db.execute(
                "SELECT count(*) FROM attempts a JOIN tasks t ON t.id = a.task_id WHERE"
                " t.campaign_id = ? AND a.sent_at IS NOT NULL AND a.cost_usd IS NULL", (campaign,),
            ).fetchone()[0]
            return {
                "id": campaign, "objective": row["objective"], "paused": bool(row["paused"]),
                "limits": json.loads(row["limits"]), "charged_usd": self._charged(db, campaign),
                "attempts_without_cost": unknown, "tasks": tasks,
            }

    def events(self, campaign: str) -> list[dict[str, Any]]:
        with self.transaction() as db:
            self._one(db, "campaigns", campaign)
            rows = db.execute(
                "SELECT * FROM events WHERE campaign_id = ? ORDER BY seq", (campaign,)
            )
            return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    @contextmanager
    def lock(self, task: str) -> Iterator[int]:
        """Hold a task's lock. The agent process inherits the descriptor."""
        import fcntl  # POSIX only, so the rest of Kestrel still imports elsewhere.

        folder = self.root / "locks"
        folder.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(folder / _hash(task), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Refused(f"A controller or agent is still running task {task}.") from error
            yield fd
        finally:
            os.close(fd)  # The kernel releases the lock when the last holder closes it.

    def start(
        self, task_id: str, *, retry: bool = False, resume: bool = False, agent: str | None = None
    ) -> dict[str, Any]:
        """Record a new attempt, or refuse it. The caller holds the task's lock."""
        with self.transaction() as db:
            task = self._one(db, "tasks", task_id)
            campaign = self._one(db, "campaigns", task["campaign_id"])
            limits = Limits.model_validate_json(campaign["limits"])
            agent = agent or task["agent"]
            if agent not in json.loads(campaign["agents"]):
                raise Refused(f"Campaign {campaign['id']} declares no agent named {agent}.")
            if campaign["paused"]:
                raise Refused(f"Campaign {campaign['id']} is paused.")
            attempts = self._attempts(db, task_id)
            last = attempts[-1] if attempts else None
            status = self._status(db, task)
            if retry:
                if status not in (State.FAILED, State.CANCELLED):
                    raise Refused(
                        f"Task {task_id} is {status}. "
                        "Only a failed or cancelled task can be retried."
                    )
                if unmet := self._unmet(db, task_id):
                    raise Refused(f"Task {task_id} still needs {', '.join(unmet)}.")
                if resume and (last is None or last["session_id"] is None):
                    raise Refused(f"Task {task_id} has no agent session to resume.")
                if resume and agent != last["agent"]:
                    raise Refused("Only the agent that created a session can resume it.")
                db.execute("UPDATE tasks SET withdrawn = 0 WHERE id = ?", (task_id,))
            elif status != "ready":
                raise Refused(f"Task {task_id} is {status}.")
            workspace = Path(task["workspace"])
            for row in db.execute(
                "SELECT t.id, t.workspace FROM attempts a JOIN tasks t ON t.id = a.task_id"
                " WHERE a.state IN ('starting','running')"
            ):
                other = Path(row["workspace"])
                if workspace.is_relative_to(other) or other.is_relative_to(workspace):
                    raise Refused(f"Task {row['id']} is using workspace {other}.")
            count = db.execute(
                "SELECT count(*) FROM attempts a JOIN tasks t ON t.id = a.task_id WHERE"
                " t.campaign_id = ? AND (a.sent_at IS NOT NULL OR a.state = 'starting')",
                (campaign["id"],),
            ).fetchone()[0]
            if limits.max_attempts is not None and count >= limits.max_attempts:
                raise Refused(f"Campaign {campaign['id']} reached {limits.max_attempts} attempts.")
            if limits.max_usd is not None:
                charged = self._charged(db, campaign["id"])
                if charged + task["reserve_usd"] > limits.max_usd:
                    raise Refused(
                        f"Reserving ${task['reserve_usd']:.2f} would exceed the "
                        f"${limits.max_usd:.2f} limit, with ${charged:.2f} already charged."
                    )
            outputs = json.loads(task["outputs"])
            if not resume and (old := [n for n in outputs if os.path.lexists(workspace / n)]):
                raise Refused(
                    f"Outputs already exist in {workspace}: {', '.join(old)}. "
                    "Move them so this attempt's files cannot be confused with them."
                )
            inputs = self._inputs(db, task_id)
            number = 1 + db.execute(
                "SELECT count(*) FROM attempts WHERE task_id = ?", (task_id,)
            ).fetchone()[0]
            identity = f"{task_id}#{number}"
            at = self._event(
                db, campaign["id"], identity, "starting", agent=agent, inputs=inputs,
                resumes=last["id"] if resume else None,
            )
            db.execute(
                "INSERT INTO attempts (id, task_id, agent, state, resumes, started_at)"
                " VALUES (?, ?, ?, 'starting', ?, ?)",
                (identity, task_id, agent, last["id"] if resume else None, at),
            )
            return {
                "id": identity, "campaign_id": campaign["id"], "task_id": task_id, "agent": agent,
                "prompt": task["prompt"], "workspace": str(workspace), "outputs": outputs,
                "inputs": inputs, "reserve_usd": task["reserve_usd"],
                "seconds": limits.attempt_seconds,
                "resume_session": last["session_id"] if resume else None,
                "resume_session_usd": last["session_usd"] if resume else None,
            }

    def _inputs(self, db: sqlite3.Connection, task: str) -> dict[str, str]:
        inputs: dict[str, str] = {}
        for row in db.execute(
            "SELECT needs FROM dependencies WHERE task_id = ? ORDER BY needs", (task,)
        ).fetchall():
            source = self._attempts(db, row["needs"])[-1]
            for output in HandoffManifest.model_validate_json(source["handoff"]).outputs:
                if inputs.setdefault(output.name, output.sha256) != output.sha256:
                    raise Refused(f"Two dependencies deliver different versions of {output.name}.")
        return inputs

    def place_inputs(self, attempt: Mapping[str, Any]) -> None:
        """Give the workspace the archived bytes its dependencies delivered."""
        workspace = Path(attempt["workspace"])
        for name, digest in attempt["inputs"].items():
            target = workspace / name
            if not target.parent.resolve().is_relative_to(workspace.resolve()):
                raise Refused(f"{target} is outside the workspace.")
            if not os.path.lexists(target):
                target.parent.mkdir(parents=True, exist_ok=True)
                self._copy(self.artifact(digest), target)
            if self._file_hash(workspace, name) != digest:
                raise Refused(f"{target} differs from the version that the dependency delivered.")

    def log_path(self, attempt: str) -> Path:
        """Where the agent's stderr is kept."""
        folder = self.root / "logs"
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder / f"{_hash(attempt)}.log"

    def launched(self, attempt: str, process_group: int) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE attempts SET process_group = ? WHERE id = ?", (process_group, attempt)
            )

    def session(self, attempt: Mapping[str, Any], session_id: str, **details: Any) -> None:
        with self.transaction() as db:
            db.execute(
                "UPDATE attempts SET session_id = ? WHERE id = ?", (session_id, attempt["id"])
            )
            self._event(db, attempt["campaign_id"], attempt["id"], "session",
                        session_id=session_id, **details)

    def sending(self, attempt: Mapping[str, Any]) -> None:
        """Commit the intent to send. After this, an interruption leaves the outcome unknown."""
        with self.transaction() as db:
            at = self._event(db, attempt["campaign_id"], attempt["id"], "running")
            changed = db.execute(
                "UPDATE attempts SET state = 'running', sent_at = ? WHERE id = ?"
                " AND state = 'starting' AND cancel_requested = 0", (at, attempt["id"]),
            ).rowcount
            if not changed:
                raise Refused(f"Attempt {attempt['id']} was cancelled before its prompt was sent.")

    def observe(self, attempt: Mapping[str, Any], kind: str, /, **data: Any) -> None:
        with self.transaction() as db:
            self._event(db, attempt["campaign_id"], attempt["id"], kind, **data)

    def usage(self, attempt: Mapping[str, Any], *, session_usd: float | None,
              session_tokens: int | None) -> float | None:
        """Save the agent's cumulative session cost and return this attempt's share.

        A total that falls never lowers the recorded cost, so an agent cannot free up budget.
        """
        cost = session_usd
        if session_usd is not None and attempt["resume_session"]:
            before = attempt["resume_session_usd"]
            # A total below the earlier one means the agent restarted its count.
            cost = session_usd - before if before is not None and session_usd >= before else None
        with self.transaction() as db:
            db.execute(
                "UPDATE attempts SET session_usd = coalesce(?, session_usd),"
                " cost_usd = coalesce(max(coalesce(cost_usd, 0), ?), cost_usd),"
                " session_tokens = coalesce(?, session_tokens)"
                " WHERE id = ?", (session_usd, cost, session_tokens, attempt["id"]),
            )
        return cost

    def cancel(self, task_id: str) -> str:
        """Ask the controller to stop an active attempt, or withdraw a task that has none."""
        with self.transaction() as db:
            task = self._one(db, "tasks", task_id)
            status = self._status(db, task)
            if status not in (*ACTIVE, "ready", "blocked"):
                raise Refused(f"Task {task_id} is {status}.")
            # Withdrawing also covers an attempt that ends before its prompt is sent.
            db.execute("UPDATE tasks SET withdrawn = 1 WHERE id = ?", (task_id,))
            db.execute(
                "UPDATE attempts SET cancel_requested = 1 WHERE task_id = ? AND"
                " state IN ('starting','running')", (task_id,),
            )
            kind = "cancel_requested" if status in ACTIVE else "withdrawn"
            self._event(db, task["campaign_id"], task_id, kind)
            return kind

    def cancel_requested(self, attempt: str) -> bool:
        with self.transaction() as db:
            return bool(self._one(db, "attempts", attempt)["cancel_requested"])

    def reason(self, attempt: str) -> str | None:
        with self.transaction() as db:
            return self._one(db, "attempts", attempt)["reason"]

    def finish(
        self, attempt_id: str, state: State, *, reason: str | None = None,
        reply: str | None = None, by: str | None = None,
    ) -> State:
        """End an attempt. Success requires every declared output, archived by hash.

        ``by`` names the person who resolves an unknown outcome. Files are archived before the
        transaction, so a large output does not block other controllers.
        """
        expected = (State.UNKNOWN,) if by else ACTIVE
        with self.transaction() as db:
            row = self._ending(db, attempt_id, expected)
            started = db.execute(
                "SELECT data FROM events WHERE subject = ? AND kind = 'starting'", (attempt_id,)
            ).fetchone()
        handoff = reply_sha256 = None
        if state == State.SUCCEEDED:
            try:
                handoff = self._handoff(attempt_id, row, json.loads(started["data"])["inputs"])
            except (OSError, ValueError) as error:
                if by:
                    raise Refused(str(error)) from error
                state, reason = State.FAILED, str(error)
        if reply:
            data = reply.encode("utf-8", "replace")
            reply_sha256 = sha256_bytes(data)
            atomic_write_bytes(self.artifact(reply_sha256), data)
        with self.transaction() as db:
            self._ending(db, attempt_id, expected)
            at = self._event(db, row["campaign_id"], attempt_id, "resolved" if by else "ended",
                             state=state, reason=reason, **({"by": by} if by else {}))
            db.execute(
                "UPDATE attempts SET state = ?, reason = ?, ended_at = coalesce(ended_at, ?),"
                " handoff = ?, reply_sha256 = coalesce(?, reply_sha256),"
                " cost_final = ? WHERE id = ?",
                (state, reason, at, handoff, reply_sha256,
                 not by and state != State.UNKNOWN, attempt_id),
            )
        return state

    @staticmethod
    def _ending(
        db: sqlite3.Connection, attempt: str, expected: tuple[State, ...]
    ) -> sqlite3.Row:
        row = db.execute(
            "SELECT a.state, a.agent AS producer, t.* FROM attempts a"
            " JOIN tasks t ON t.id = a.task_id WHERE a.id = ?", (attempt,),
        ).fetchone()
        if row is None:
            raise Refused(f"No attempt named {attempt}.")
        if row["state"] not in expected:
            raise Refused(f"Attempt {attempt} is {row['state']}.")
        return row

    def recover(self) -> list[str]:
        """Settle attempts whose controller, agent and commands are all gone."""
        active = "SELECT * FROM attempts WHERE state IN ('starting','running')"
        with self.transaction() as db:
            tasks = [row["task_id"] for row in db.execute(active)]
        settled = []
        for task in tasks:
            try:
                with self.lock(task):
                    with self.transaction() as db:  # Read again: the state may have moved.
                        row = db.execute(f"{active} AND task_id = ?", (task,)).fetchone()
                    if row is None or _left_running(row["process_group"]):
                        continue
                    if row["state"] == State.STARTING:
                        state, reason = State.FAILED, "The controller stopped before sending."
                    else:
                        state, reason = State.UNKNOWN, "The controller stopped during the turn."
                    self.finish(row["id"], state, reason=reason)
                    settled.append(row["id"])
            except Refused:
                continue  # A controller or agent still holds the lock.
        return settled

    def artifact(self, digest: str) -> Path:
        name = digest.removeprefix("sha256:")
        return self.root / "artifacts" / name[:2] / name

    @staticmethod
    def _file_hash(workspace: Path, name: str) -> str:
        path = workspace / name
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file():
            raise ValueError(f"{name} is missing or is not a file inside {workspace}.")
        with path.open("rb") as stream:
            return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()

    @staticmethod
    def _copy(source: Path, target: Path) -> None:
        fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
        try:
            with os.fdopen(fd, "wb") as out, source.open("rb") as stream:
                shutil.copyfileobj(stream, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, target)
        except BaseException:
            os.unlink(name)
            raise

    def _archive(self, source: Path) -> str:
        """Copy first and hash the copy, so a file that changes meanwhile is never mislabelled."""
        folder = self.root / "artifacts"
        folder.mkdir(mode=0o700, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=folder, suffix=".tmp")
        os.close(fd)
        copy = Path(name)
        try:
            self._copy(source, copy)
            digest = self._file_hash(folder, copy.name)
            target = self.artifact(digest)
            target.parent.mkdir(mode=0o700, exist_ok=True)
            os.replace(copy, target)
        finally:
            copy.unlink(missing_ok=True)
        return digest

    def _handoff(self, attempt: str, row: sqlite3.Row, inputs: dict[str, str]) -> str:
        workspace = Path(row["workspace"])
        outputs = []
        for name in json.loads(row["outputs"]):
            self._file_hash(workspace, name)  # Rejects links that leave the workspace.
            outputs.append(HandoffOutput(name=name, sha256=self._archive(workspace / name)))
        return HandoffManifest(
            producer=row["producer"], stage_id=row["id"], run_id=attempt,
            input_checksums=inputs, outputs=outputs, n_completed=1, n_pending=0,
        ).model_dump_json()
