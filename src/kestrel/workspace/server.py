"""Serve the workspace to a browser on this computer.

The campaign store stays the only record. Each run is a separate ``kestrel campaign`` process, so
neither closing the browser nor stopping this server ends research. Every request for data needs
the token in the printed link. A page from another site cannot read that token, and another local
account cannot read it unless it can read this process's output.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import Field, StringConstraints, TypeAdapter, ValidationError

from kestrel.campaign import proposal
from kestrel.campaign.plan import AgentSpec, Plan, resolve_plan
from kestrel.campaign.store import RETRYABLE, NotFound, Refused, State, Store
from kestrel.models.common import StrictModel
from kestrel.workspace.code import ASSETS, CodeMaps

HOST = "127.0.0.1"
MAX_BODY = 4 * 1024 * 1024
MAX_TEXT = 1024 * 1024
LOG_TAIL = 64 * 1024
RECOVER_SECONDS = 2.0
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
# Commands that start an agent speaking ACP. Only the first has been tried with Kestrel.
KNOWN_AGENTS = {
    "claude": ["claude-agent-acp"], "codex": ["codex-acp"],
    "opencode": ["opencode", "acp"], "pi": ["pi-acp"],
}

Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Create(StrictModel):
    action: Literal["create"]
    plan: dict[str, Any]
    folder: Words = Field(description="Relative workspaces and checks start here.")


class Propose(StrictModel):
    action: Literal["propose"]
    question: Words
    folder: Words
    command: list[Words] = Field(min_length=1)
    env: list[Words] = Field(default_factory=list)
    max_usd: float = Field(default=1, gt=0, allow_inf_nan=False)


class Revise(StrictModel):
    action: Literal["revise"]
    campaign: Words
    message: Words


class Approve(StrictModel):
    action: Literal["approve"]
    campaign: Words
    reply_sha256: Words = Field(description="The version that the person read.")
    by: Words


class Reject(StrictModel):
    action: Literal["reject"]
    campaign: Words
    by: Words
    reason: Words


class Run(StrictModel):
    action: Literal["run"]
    campaign: Words


class Pause(StrictModel):
    action: Literal["pause"]
    campaign: Words
    paused: bool


class Retry(StrictModel):
    action: Literal["retry"]
    task: Words
    resume: bool = False
    set_aside: bool = False
    message: str | None = None
    agent: str | None = None


class Cancel(StrictModel):
    action: Literal["cancel"]
    task: Words


class Resolve(StrictModel):
    action: Literal["resolve"]
    attempt: Words
    outcome: Literal["succeeded", "failed"]
    by: Words
    reason: Words


class Abandon(StrictModel):
    action: Literal["abandon"]
    investigation: Words
    by: Words
    reason: Words
    reopen_when: Words


class Reopen(StrictModel):
    action: Literal["reopen"]
    investigation: Words
    by: Words
    reason: Words


Action = (
    Create | Propose | Revise | Approve | Reject
    | Run | Pause | Retry | Cancel | Resolve | Abandon | Reopen
)
ACTIONS: TypeAdapter[Action] = TypeAdapter(Annotated[Action, Field(discriminator="action")])


class Workspace:
    """What the browser can ask for. Every answer comes from the store or from files on disk."""

    def __init__(self, root: Path, code: Path | None = None):
        self.root = root.resolve()
        self.code = code.resolve() if code else None
        self.maps = CodeMaps()
        self._launch_lock = threading.Lock()
        self._launches: list[dict[str, Any]] = []
        self._recovered = 0.0

    def store(self) -> Store:
        return Store(self.root).open()

    def overview(self) -> dict[str, Any]:
        campaigns = []
        if Store(self.root).path.is_file():
            store = self.store()
            for name in store.campaigns():
                view = store.snapshot(name)
                campaigns.append({
                    "id": name, "objective": view["objective"],
                    "statuses": [task["status"] for task in view["tasks"]],
                    "running": self._running(store, view), "proposal": view["proposal"],
                })
        return {
            "store": str(self.root), "code": str(self.code) if self.code else None,
            "campaigns": campaigns,
            "agents": [
                {"name": name, "command": command}
                for name, command in KNOWN_AGENTS.items() if shutil.which(command[0])
            ],
        }

    def campaign(self, name: str, after: int) -> dict[str, Any]:
        store = self.store()
        if time.monotonic() - self._recovered > RECOVER_SECONDS:
            self._recovered = time.monotonic()
            store.recover()
        view = store.snapshot(name)
        for task in view["tasks"]:
            task["retryable"] = task["status"] in RETRYABLE
            for attempt in task["attempts"]:
                attempt["explanation"] = store.explanation(attempt["id"])
        if view["proposal"]:
            view["proposal"]["versions"] = self._versions(store, view)
            view["proposal"]["grants"] = self._grants(store, view["id"])
        return {
            **view, "running": self._running(store, view), "launches": self._reports(name),
            "events": store.events(name, after),
        }

    def _running(self, store: Store, view: dict[str, Any]) -> bool:
        """Whether a run is in progress, or one that this server started is about to begin.

        A proposal has one task, so a revision counts too. Elsewhere a retry may join a run.
        """
        return store.is_running(view["id"]) or any(
            item["campaign"] == view["id"] and (item["command"] == "run" or view["proposal"])
            and item["process"].poll() is None for item in self._launches
        )

    @staticmethod
    def _grants(store: Store, name: str) -> bool:
        """Whether Kestrel can give permissions to the agent that planned."""
        names = [e["data"].get("agent_name") for e in store.events(name) if e["kind"] == "session"]
        return bool(names) and proposal.CLAUDE in (names[-1] or "")

    def _versions(self, store: Store, view: dict[str, Any]) -> list[dict[str, Any]]:
        """Every plan the agent proposed, with what would stop it from being created."""
        agent, folder = store.agents(view["id"])["agent"], Path(view["proposal"]["folder"])
        sessions = {e["subject"]: e["data"] for e in store.events(view["id"])
                    if e["kind"] == "session"}
        versions = []
        for attempt in view["tasks"][0]["attempts"]:
            if attempt["reply_sha256"] is None:
                continue
            offered = sessions.get(attempt["id"], {})
            version = {"attempt": attempt["id"], "reply_sha256": attempt["reply_sha256"],
                       "plan": None, "problem": None, "model": offered.get("model"),
                       "models": offered.get("models") or [], "sandboxes": None}
            try:
                found = proposal.read_reply(store.artifact(attempt["reply_sha256"]).read_text())
                if found is None:
                    continue  # The agent asked something instead.
                version["plan"] = found.model_dump()
                proposal.to_plan(found, agent, folder, self.root,
                                 {m["value"] for m in version["models"]})
                if self._grants(store, view["id"]):
                    version["sandboxes"] = proposal.sandboxes(found, folder, self.root)
            except (OSError, ValueError) as error:
                version["problem"] = proposal.explain(error)
            versions.append(version)
        return versions

    def artifact(self, digest: str) -> dict[str, Any]:
        """The archived bytes as text, and whether they still match their hash."""
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise NotFound("An artifact is named by its SHA-256.")
        path = self.store().artifact(digest)
        if not path.is_file():
            raise NotFound("The store does not hold this artifact.")
        with path.open("rb") as stream:
            data = stream.read(MAX_TEXT + 1)
            stream.seek(0)
            intact = hashlib.file_digest(stream, "sha256").hexdigest() == digest
        return {"bytes": path.stat().st_size, "intact": intact, **_text(data)}

    def log(self, attempt: str) -> dict[str, Any]:
        path = self._attempt(attempt)
        if not path.is_file():
            return {"text": "", "truncated": False}
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - LOG_TAIL))
            return {"text": stream.read().decode("utf-8", "replace"), "truncated": size > LOG_TAIL}

    def _attempt(self, attempt: str) -> Path:
        store, task = self.store(), self._task(attempt.rpartition("#")[0])
        if attempt not in {item["id"] for item in task["attempts"]}:
            raise NotFound(f"No attempt named {attempt}.")
        return store.log_path(attempt)

    def _task(self, name: str) -> dict[str, Any]:
        for task in self.store().snapshot(name.partition("/")[0])["tasks"]:
            if task["id"] == name:
                return task
        raise NotFound(f"No task named {name}.")

    def files(self, name: str) -> dict[str, str | None]:
        """The hash that each declared output has in the workspace now, or null if it is gone."""
        task, found = self._task(name), {}
        for output in (*task["outputs"], *task["optional_outputs"]):
            try:
                found[output] = Store._file_hash(Path(task["workspace"]), output)
            except (OSError, ValueError):
                found[output] = None
        return found

    def ask_code(self, task: str, method: str, args: list[str]) -> Any:
        """Only the folder given at startup and the workspaces of recorded tasks can be read."""
        folder = Path(self._task(task)["workspace"]) if task else self.code
        if folder is None:
            raise NotFound("Start the workspace with --code FOLDER to map a project.")
        return self.maps.ask(folder, method, args)

    def act(self, action: Action) -> dict[str, Any]:
        match action:
            case Create():
                folder = self._folder(action.folder)
                self._make_workspaces(Plan.model_validate(action.plan), folder.resolve())
                plan = resolve_plan(action.plan, folder)
                Store(self.root).open(create=True).create(plan)
                return {"campaign": plan.id}
            case Propose():
                folder = self._folder(action.folder)
                name = f"plan-{secrets.token_hex(4)}"
                agent = AgentSpec(command=action.command, env=action.env)
                Store(self.root).open(create=True).create(
                    proposal.planning(name, action.question, agent, folder, action.max_usd),
                    proposal={"question": action.question, "folder": str(folder)},
                )
                with self._launch_lock:
                    self._launch("run", name, [name])
                return {"campaign": name}
            case Revise():
                self._revise(action)
            case Approve():
                return {"campaign": self._approve(action)}
            case Reject():
                self.store().reject(action.campaign, by=action.by, reason=action.reason)
            case Run():
                with self._launch_lock:
                    store = self.store()
                    if self._running(store, store.snapshot(action.campaign)):
                        raise Refused(f"Campaign {action.campaign} is already running.")
                    self._launch("run", action.campaign, [action.campaign])
            case Retry():
                task = self._task(action.task)
                if task["status"] not in RETRYABLE:
                    raise Refused(f"Task {action.task} is {task['status']}.")
                options = ["--resume"] * action.resume + ["--set-aside"] * action.set_aside
                if action.message and action.message.strip():
                    options.append(f"--message={action.message}")
                if action.agent:
                    options.append(f"--agent={action.agent}")
                with self._launch_lock:
                    self._launch("retry", action.task.partition("/")[0], [*options, action.task])
            case Pause():
                self.store().pause(action.campaign, action.paused)
            case Cancel():
                return {"result": self.store().cancel(action.task)}
            case Resolve():
                store = self.store()
                store.finish(action.attempt, State(action.outcome), by=action.by,
                             reason=action.reason)
            case Abandon():
                self.store().abandon(action.investigation, by=action.by, reason=action.reason,
                                     reopen_when=action.reopen_when)
            case Reopen():
                self.store().reopen(action.investigation, by=action.by, reason=action.reason)
        return {}

    @staticmethod
    def _folder(name: str) -> Path:
        folder = Path(name).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise Refused(f"{name} is not the full path of an existing folder.")
        return folder.resolve()

    def _revise(self, action: Revise) -> None:
        store = self.store()
        view = store.snapshot(action.campaign)
        if view["proposal"] is None:
            raise Refused(f"Campaign {action.campaign} is not a proposal.")
        last = view["tasks"][0]["attempts"][-1:]
        session = [e["data"] for e in store.events(action.campaign)
                   if last and e["kind"] == "session" and e["subject"] == last[0]["id"]]
        message, options = action.message, []
        if session and session[0].get("can_resume"):
            options.append("--resume")
        elif plans := [v for v in self._versions(store, view) if v["plan"]]:
            # A new session knows nothing of the earlier one, so it receives the plan to change.
            message = f"Your last plan was:\n{json.dumps(plans[-1]['plan'])}\n\n{message}"
        task = f"{action.campaign}/{proposal.TASK}"
        with self._launch_lock:
            if self._running(store, view):
                raise Refused("The agent is still working on this proposal.")
            self._launch("retry", action.campaign, [*options, f"--message={message}", task])

    def _approve(self, action: Approve) -> str:
        store = self.store()
        view = store.snapshot(action.campaign)
        if view["proposal"] is None:
            raise Refused(f"Campaign {action.campaign} is not a proposal.")
        for version in self._versions(store, view):
            if version["reply_sha256"] == action.reply_sha256 and version["plan"]:
                break
        else:
            raise Refused("This proposal has no such plan.")
        folder = Path(view["proposal"]["folder"])
        found = proposal.Proposal.model_validate(version["plan"])
        plan = proposal.to_plan(
            found, store.agents(action.campaign)["agent"], folder, self.root,
            {m["value"] for m in version["models"]})
        self._make_workspaces(plan, folder)
        approves = {"campaign": action.campaign, "by": action.by,
                    "reply_sha256": action.reply_sha256}
        if self._grants(store, action.campaign):
            approves["settings"] = proposal.settings(found, folder, self.root)
        store.create(plan, approves=approves)
        return plan.id

    @staticmethod
    def _make_workspaces(plan: Plan, folder: Path) -> None:
        """Give each task its own folder inside the one that the person named."""
        wanted = [(folder / t.workspace).resolve() for i in plan.investigations for t in i.tasks]
        for workspace in wanted:
            if not workspace.is_relative_to(folder):
                raise Refused(f"{workspace} is outside {folder}.")
        for workspace in wanted:
            workspace.mkdir(parents=True, exist_ok=True)

    def _launch(self, command: str, campaign: str, arguments: list[str]) -> None:
        """Start the same command a person would type, in its own session, so it outlives us."""
        folder = self.root / "logs"
        folder.mkdir(mode=0o700, exist_ok=True)
        log = folder / f"{command}-{secrets.token_hex(8)}.txt"
        with log.open("xb") as output:
            process = subprocess.Popen(
                [sys.executable, "-m", "kestrel", "campaign", command,
                 "--store", str(self.root), *arguments],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self._launches.append(
            {"command": command, "campaign": campaign, "process": process, "log": log,
             "id": log.stem, "subject": arguments[-1]}
        )

    def _reports(self, campaign: str) -> list[dict[str, Any]]:
        """Commands this server started. ``refused`` is true if one exited without doing work."""
        reports = []
        for item in self._launches:
            if item["campaign"] == campaign:
                code = item["process"].poll()
                reports.append({
                    "id": item["id"], "command": item["command"], "subject": item["subject"],
                    "exit_code": code, "refused": code not in (None, 0, 1),
                    "output": item["log"].read_text("utf-8", "replace")[-LOG_TAIL:],
                })
        return reports


def _text(data: bytes) -> dict[str, Any]:
    truncated = len(data) > MAX_TEXT
    try:
        text = data[:MAX_TEXT].decode("utf-8", "ignore" if truncated else "strict")
    except UnicodeDecodeError:
        return {"text": None, "truncated": truncated}
    return {"text": None if "\0" in text else text, "truncated": truncated}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, workspace: Workspace, port: int = 0):
        super().__init__((HOST, port), Handler)
        self.workspace = workspace
        self.token = secrets.token_urlsafe(32)
        self.names = {f"{name}:{self.server_port}" for name in (HOST, "localhost")}

    @property
    def link(self) -> str:
        # Browsers never send the part after "#", so the token stays out of requests and logs.
        return f"http://{HOST}:{self.server_port}/#token={self.token}"


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *_: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def _answer(self, handle: Any) -> None:
        status, kind = HTTPStatus.OK, "application/json"
        try:
            # A name that resolves to this computer would let another site's page call in.
            if self.headers.get("Host") not in self.server.names:
                raise PermissionError("This address is not served.")
            path = urlsplit(self.path).path
            if self.command == "GET" and path in PAGES:
                name, kind = PAGES[path]
                body = (ASSETS / name).read_bytes()
            else:
                given = self.headers.get("Authorization", "").encode()
                if not hmac.compare_digest(given, f"Bearer {self.server.token}".encode()):
                    raise PermissionError("Open the link that kestrel workspace printed.")
                body = json.dumps(handle(path)).encode()
        except PermissionError as error:
            status, kind, body = self._error(HTTPStatus.FORBIDDEN, str(error))
        except NotFound as error:
            status, kind, body = self._error(HTTPStatus.NOT_FOUND, str(error))
        except ValidationError as error:
            status, kind, body = self._error(HTTPStatus.BAD_REQUEST, proposal.explain(error))
        except ValueError as error:  # Includes Refused and CodeError.
            status, kind, body = self._error(HTTPStatus.CONFLICT, str(error))
        except Exception as error:
            status, kind, body = self._error(
                HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(error).__name__}: {error}"
            )
        if status != HTTPStatus.OK:
            self.close_connection = True  # The request's body may not have been read.
        self.send_response(status)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _error(status: HTTPStatus, message: str) -> tuple[HTTPStatus, str, bytes]:
        return status, "application/json", json.dumps({"error": message}).encode()

    def _get(self, path: str) -> Any:
        query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        workspace = self.server.workspace
        match path.removeprefix("/api/").split("/"):
            case ["overview"]:
                return workspace.overview()
            case ["campaigns", name]:
                after = query.get("after", "0")
                if not after.isdecimal():
                    raise ValueError("after must be an event number.")
                return workspace.campaign(unquote(name), int(after))
            case ["artifacts", digest]:
                return workspace.artifact(digest)
            case ["log"]:
                return workspace.log(query.get("attempt", ""))
            case ["files"]:
                return workspace.files(query.get("task", ""))
        raise NotFound("Nothing is served here.")

    def _post(self, path: str) -> Any:
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or int(length) > MAX_BODY:
            raise ValueError("The request is too large or has no length.")
        body = json.loads(self.rfile.read(int(length)))
        if path == "/api/code":
            question = _Question.model_validate(body)
            return self.server.workspace.ask_code(question.task, question.method, question.args)
        if path == "/api/act":
            return self.server.workspace.act(ACTIONS.validate_python(body))
        raise NotFound("Nothing is served here.")


class _Question(StrictModel):
    task: str = ""
    method: str
    args: list[str] = Field(default_factory=list)
