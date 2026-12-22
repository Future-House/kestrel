"""Read a labllm task folder without holding, repairing or writing it.

labllm keeps each task in ``state.sqlite`` with a rollback journal, so a read that is open while a
pass commits makes the pass wait. Each read here is one short transaction that leaves answers
unread. labllm itself is not imported.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import Field

from kestrel.models.common import StrictModel

#: labllm's mark on a task's SQLite file, and the table layout this module reads.
APPLICATION_ID = 0x6C6C6D74
LAYOUT = 3
#: The endings that give a case a current answer. "unfinished" and "held" do not.
ENDINGS = ("settled", "unsettled", "refused", "dropped")
#: labllm counts a holder on another host as gone when its file is untouched for this long.
STALE_HOLDER_S = 120.0
#: How long a read waits for a write in progress. labllm's writes wait up to 120 s for reads.
READ_WAIT_S = 1.0
#: Reasons and check messages can quote source text, so a snapshot keeps only their start.
_TEXT_LIMIT = 300

ReadState = Literal["ok", "absent", "empty", "busy", "needs_repair", "unknown_layout", "unreadable"]


class Pass(StrictModel):
    pass_id: int
    kind_version: str
    repo_version: str
    labllm_version: str
    models: dict[str, str] = Field(description="Provider and name, by role.")
    ceiling_usd: float
    ended: bool
    stopped: str | None
    spent_usd: float | None = Field(description="Null until the pass records its end.")
    unit_spend_usd: float = Field(description="Sum over the cases the pass has recorded.")
    endings: dict[str, int]


class Case(StrictModel):
    """One case in the latest pass that gave it an ending, or in its latest pass if none did."""

    key: str
    pass_id: int
    ending: str
    reason: str | None

    @property
    def ended(self) -> bool:
        return self.ending in ENDINGS


class FailedCheck(StrictModel):
    key: str
    pass_id: int
    name: str
    message: str


class TaskData(StrictModel):
    passes: list[Pass]
    cases: list[Case]
    failed_checks: list[FailedCheck]
    outcome_rows: int
    other_kinds: list[str]


class TaskReading(StrictModel):
    """What one read found. Only an ok read has ``data``; a watcher may add the last good data."""

    state: ReadState
    detail: str | None = None
    held: bool = Field(description="Whether a live process held the task before or after the read.")
    data: TaskData | None = None


def _short(text: str | None) -> str | None:
    return text if text is None or len(text) <= _TEXT_LIMIT else text[:_TEXT_LIMIT] + " [cut]"


def is_held(folder: Path) -> bool:
    """Whether a live process holds the task, by the rule labllm applies to its holder file."""
    try:
        with (folder / "state.holder").open("rb") as stream:
            age = time.time() - os.fstat(stream.fileno()).st_mtime
            raw = stream.read()
    except OSError:
        return False
    if age > STALE_HOLDER_S:
        return False
    try:
        holder = json.loads(raw)
    except ValueError:
        return True  # Its maker has not written it yet.
    if not isinstance(holder, dict):
        return True
    pid = holder.get("pid")
    if holder.get("host") != socket.gethostname() or not isinstance(pid, int):
        return True
    try:
        os.kill(pid, 0)  # Signal 0 only asks whether the process exists.
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _data(connection: sqlite3.Connection, kind: str) -> TaskData:
    endings: dict[int, dict[str, int]] = {}
    unit_spend: dict[int, float] = {}
    rows = connection.execute(
        "SELECT pass_id, ending, count(*), total(spent_usd) FROM outcomes WHERE kind=? "
        "GROUP BY pass_id, ending",
        (kind,),
    ).fetchall()
    for pass_id, ending, count, spent in rows:
        endings.setdefault(pass_id, {})[ending] = count
        unit_spend[pass_id] = unit_spend.get(pass_id, 0.0) + spent
    passes = [
        Pass(
            pass_id=row[0],
            kind_version=row[1],
            repo_version=row[2],
            labllm_version=row[3],
            models={
                role: f"{model['provider']}/{model['name']}"
                for role, model in json.loads(row[4]).items()
            },
            ceiling_usd=row[5],
            # labllm records the spend of a pass when it ends, whether it finished or stopped.
            ended=row[7] is not None,
            stopped=_short(row[6]),
            spent_usd=row[7],
            unit_spend_usd=unit_spend.get(row[0], 0.0),
            endings=endings.get(row[0], {}),
        )
        for row in connection.execute(
            "SELECT pass_id, kind_version, repo_version, labllm_version, models, ceiling_usd, "
            "stopped, spent_usd FROM passes WHERE kind=? ORDER BY pass_id",
            (kind,),
        ).fetchall()
    ]
    cases: dict[str, Case] = {}
    for key, pass_id, ending, reason in connection.execute(
        "SELECT key, pass_id, ending, reason FROM outcomes WHERE kind=? ORDER BY key, pass_id",
        (kind,),
    ).fetchall():
        if ending in ENDINGS or key not in cases or not cases[key].ended:
            cases[key] = Case(key=key, pass_id=pass_id, ending=ending, reason=_short(reason))
    return TaskData(
        passes=passes,
        cases=list(cases.values()),
        # labllm writes a null message for a check that passed.
        failed_checks=[
            FailedCheck(key=key, pass_id=pass_id, name=name, message=_short(message) or "")
            for key, pass_id, name, message in connection.execute(
                "SELECT key, pass_id, name, message FROM checks "
                "WHERE kind=? AND message IS NOT NULL ORDER BY key, pass_id, seq",
                (kind,),
            ).fetchall()
        ],
        outcome_rows=sum(sum(counts.values()) for counts in endings.values()),
        other_kinds=[
            other
            for (other,) in connection.execute(
                "SELECT DISTINCT kind FROM passes WHERE kind<>? ORDER BY kind", (kind,)
            ).fetchall()
        ],
    )


def _read(path: Path, kind: str) -> tuple[ReadState, str | None, TaskData | None]:
    if not path.is_file():
        return "absent", None, None
    try:
        with closing(
            sqlite3.connect(
                f"{path.absolute().as_uri()}?mode=ro",
                uri=True,
                timeout=READ_WAIT_S,
                isolation_level=None,
            )
        ) as connection:
            connection.execute("BEGIN")
            application = connection.execute("PRAGMA application_id").fetchone()[0]
            layout = connection.execute("PRAGMA user_version").fetchone()[0]
            tables = connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()[0]
            if not tables and not application:
                return "empty", None, None
            if application != APPLICATION_ID:
                return "unknown_layout", "The file is not a labllm task.", None
            if layout != LAYOUT:
                return (
                    "unknown_layout",
                    f"The file has layout {layout}, and Kestrel reads layout {LAYOUT}.",
                    None,
                )
            return "ok", None, _data(connection, kind)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY:
            return "busy", None, None
        if exc.sqlite_errorcode == sqlite3.SQLITE_READONLY_ROLLBACK:
            return "needs_repair", None, None
        if not path.is_file():
            return "absent", None, None
        return "unreadable", f"SQLite could not read the file ({exc}).", None
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return "unreadable", f"The file could not be read as a task ({type(exc).__name__}).", None


def read_task(folder: Path, kind: str) -> TaskReading:
    """Read one task's passes, endings and failed checks of ``kind``."""
    before = is_held(folder)
    state, detail, data = _read(folder / "state.sqlite", kind)
    return TaskReading(state=state, detail=detail, held=before or is_held(folder), data=data)
