"""Local background runs (offline only): pre-flight, launch as a subprocess, status, log, cancel.

Each job is ``kestrel bench run`` in a child process (own session, so cancel can stop the whole
group) writing ``<workspace>/runs/<run_id>/status.json`` (``kestrel.job_status/v1``:
queued/running/done/failed/cancelled, pid, log path) and ``job.log`` next to the run it produces.
No remote jobs, no queue: one job at a time. Paid or networked designers are refused here: the
UI never passes ``--allow-paid-api`` (use the CLI, with an approved budget, for that).

Safety: the child gets a scrubbed environment (no ``*_API_KEY``/``*_TOKEN`` variables, hub offline),
only processes this server started can be cancelled (never a pid read from a file), and a
``status.json`` whose process has vanished is reported as ``failed``, not ``running``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from kestrel.api.files import atomic_write_text
from kestrel.api.paths import UnsafePath, check_id
from kestrel.api.workspace import Workspace
from kestrel.models.common import StrictModel

JOB_SCHEMA_VERSION = "kestrel.job_status/v1"
JobState = Literal["queued", "running", "done", "failed", "cancelled"]
LOG_NAME = "job.log"
STATUS_NAME = "status.json"
MAX_LOG_TAIL = 64 * 1024
SECRET_ENV_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")
SPLITS = ("all", "dev", "heldout")


class JobError(ValueError):
    status = 422
    code = "job_invalid"


class JobConflict(JobError):
    status = 409
    code = "job_conflict"


class JobNotFound(JobError):
    status = 404
    code = "not_found"


class JobStatusFile(StrictModel):
    schema_version: str = JOB_SCHEMA_VERSION
    run_id: str
    state: JobState
    suite: str
    designers: list[str]
    split: str
    prereg: str | None = None
    pid: int | None = None
    created: str
    started: str | None = None
    finished: str | None = None
    exit_code: int | None = None
    log: str = LOG_NAME
    command: list[str] = Field(default_factory=list)
    error: str | None = None


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def scrubbed_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in (base if base is not None else os.environ).items()
        if not k.upper().endswith(SECRET_ENV_SUFFIXES) and not k.startswith("KESTREL_AGENT")
    }
    env.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONUNBUFFERED": "1"})
    return env


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def default_registry() -> dict[str, Any]:
    """The same designer registry the CLI uses (``kestrel designers list``)."""
    from kestrel.cli import _registry  # single source of truth; no live clients are built

    return _registry(None, None)


class JobManager:
    def __init__(
        self,
        ws: Workspace,
        *,
        command_factory: Callable[[Path, str, Sequence[str], str, Path | None], list[str]]
        | None = None,
        registry: dict[str, Any] | None = None,
    ) -> None:
        self.ws = ws
        self._factory = command_factory
        self._registry = registry
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._cancelled: set[str] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _command(
        self,
        suite_dir: Path,
        run_id: str,
        designers: Sequence[str],
        split: str,
        prereg: Path | None,
    ) -> list[str]:
        if self._factory is not None:  # tests inject a tiny fake command
            return self._factory(suite_dir, run_id, designers, split, prereg)
        cmd = [
            sys.executable,
            "-m",
            "kestrel.cli",
            "bench",
            "run",
            "--suite",
            str(suite_dir),
            "--runs-dir",
            str(self.ws.runs_dir),
            "--run-id",
            run_id,
            "--split",
            split,
        ]
        for d in designers:
            cmd += ["--designer", d]
        if prereg is not None:
            cmd += ["--prereg", str(prereg)]
        return cmd  # never --allow-paid-api

    def _run_dir(self, run_id: str) -> Path:
        try:
            check_id(run_id, "run id")
        except UnsafePath:
            raise JobNotFound("not found") from None
        return self.ws.runs_dir / run_id

    def _suite(self, name: str) -> Path:
        try:
            p = self.ws.resolve(f"suites/{name}")
        except UnsafePath:
            raise JobNotFound("no such suite") from None
        if not (p / "suite.yaml").is_file():
            raise JobNotFound("no such suite")
        return p

    def _write(self, st: JobStatusFile) -> None:
        d = self._run_dir(st.run_id)
        atomic_write_text(d / STATUS_NAME, st.model_dump_json(indent=2) + "\n")

    def _read(self, run_id: str) -> JobStatusFile:
        p = self._run_dir(run_id) / STATUS_NAME
        if not p.is_file():
            raise JobNotFound("no job status for this run")
        try:
            return JobStatusFile.model_validate_json(p.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise JobError(f"{p.name} is not a valid job status: {exc}") from None

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, suite_name: str, designers: Sequence[str] | None = None) -> dict[str, Any]:
        from kestrel.benchmarks import load_suite
        from kestrel.designers import DesignContext

        suite_dir = self._suite(suite_name)
        try:
            suite = load_suite(suite_dir)
        except Exception as exc:
            raise JobError(f"suite does not load: {type(exc).__name__}: {exc}") from None
        registry = self._registry if self._registry is not None else default_registry()
        names = list(designers or suite.manifest.designers or registry)
        ctx = DesignContext(
            pools=suite.pools,
            work_dir=self.ws.kestrel_dir / "preflight",
            experts_dir=suite.experts_dir,
            allow_paid_api=False,
        )
        rows = []
        for n in names:
            d = registry.get(n)
            if d is None:
                rows.append(
                    {
                        "name": n,
                        "known": False,
                        "offline": False,
                        "launchable": False,
                        "available": False,
                        "reason": f"unknown designer; known: {sorted(registry)}",
                        "requires_network": False,
                        "requires_paid_api": False,
                        "unsupported_cases": [],
                    }
                )
                continue
            av = d.availability(ctx)
            offline = not d.info.requires_network and not d.info.requires_paid_api
            unsupported = []
            if av.available:
                for c in suite.cases:
                    cav = d.check_case(c, ctx)
                    if not cav.available:
                        unsupported.append({"case_id": c.case_id, "reason": cav.reason})
            rows.append(
                {
                    "name": n,
                    "known": True,
                    "offline": offline,
                    "launchable": offline,
                    "available": av.available,
                    "reason": av.reason,
                    "requires_network": d.info.requires_network,
                    "requires_paid_api": d.info.requires_paid_api,
                    # recorded by bench with reasons, never silently skipped or claimed
                    "unsupported_cases": unsupported,
                }
            )
        return {
            "suite": suite_name,
            "provenance": str(suite.manifest.provenance),
            "n_cases": len(suite.cases),
            "variants_file": suite.manifest.variants_file,
            "designers": rows,
            "preregistrations": self._prereg_status(suite, names),
            "paid_note": "Offline runs only. Paid or networked designers are never started "
            "from the UI; use the CLI with --allow-paid-api and an approved budget.",
        }

    def _prereg_status(self, suite: Any, names: list[str]) -> list[dict[str, Any]]:
        from kestrel.prereg import check_run_against, load_preregistration

        out: list[dict[str, Any]] = []
        d = self.ws.root / "preregistrations"
        for p in sorted(d.glob("*.y*ml")) if d.is_dir() else []:
            rel = self.ws.rel(p)
            try:
                pr = load_preregistration(p, require_locked=False)
            except Exception as exc:
                out.append(
                    {"path": rel, "study_id": None, "status": "invalid", "problems": [str(exc)]}
                )
                continue
            problems: list[str] = []
            if pr.status == "locked":
                try:
                    load_preregistration(p, require_locked=True)
                    problems = check_run_against(
                        pr, suite=suite, designers=names, profile=None, split="all"
                    )
                except Exception as exc:
                    problems = [str(exc)]
            out.append(
                {
                    "path": rel,
                    "study_id": pr.study_id,
                    "status": pr.status,
                    "matches_suite": (not problems) if pr.status == "locked" else None,
                    "problems": problems,
                }
            )
        return out

    # ------------------------------------------------------------------ launch
    def launch(
        self,
        suite_name: str,
        designers: Sequence[str],
        *,
        split: str = "all",
        run_id: str | None = None,
        prereg: str | None = None,
    ) -> JobStatusFile:
        if split not in SPLITS:
            raise JobError(f"split must be one of {SPLITS}")
        suite_dir = self._suite(suite_name)
        pre = self.preflight(suite_name, designers or None)
        chosen = [r for r in pre["designers"]]
        bad = [r for r in chosen if not r["known"] or not r["launchable"]]
        if bad:
            raise JobError(
                "not launchable offline from the UI: "
                + "; ".join(
                    f"{r['name']} ({'unknown' if not r['known'] else 'needs network/paid API'})"
                    for r in bad
                )
            )
        names = [r["name"] for r in chosen]
        prereg_path: Path | None = None
        if prereg is not None:
            try:
                prereg_path = self.ws.resolve(prereg)
            except UnsafePath:
                raise JobNotFound("no such pre-registration") from None
            if not prereg_path.is_file() or not prereg_path.is_relative_to(
                self.ws.root / "preregistrations"
            ):
                raise JobNotFound("no such pre-registration")
        if run_id is None:
            run_id = f"ui-{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%S}"
        run_dir = self._run_dir(run_id)
        with self._lock:
            if any(p.poll() is None for p in self._procs.values()):
                raise JobConflict("another job is still running; wait or cancel it")
            if run_dir.exists():
                raise JobConflict(f"run {run_id!r} already exists (runs are immutable)")
            run_dir.mkdir(parents=True)
            cmd = self._command(suite_dir, run_id, names, split, prereg_path)
            st = JobStatusFile(
                run_id=run_id,
                state="queued",
                suite=suite_name,
                designers=names,
                split=split,
                prereg=prereg,
                created=_now(),
                command=cmd,
            )
            self._write(st)
            log = (run_dir / LOG_NAME).open("ab")
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    cwd=self.ws.root,
                    env=scrubbed_env(),
                    start_new_session=True,
                )
            except OSError as exc:
                st = st.model_copy(update={"state": "failed", "error": f"could not start: {exc}"})
                self._write(st)
                log.close()
                return st
            log.close()
            self._procs[run_id] = proc
            st = st.model_copy(update={"state": "running", "pid": proc.pid, "started": _now()})
            self._write(st)
        threading.Thread(
            target=self._monitor, args=(run_id, proc), name=f"job-{run_id}", daemon=True
        ).start()
        return st

    def _monitor(self, run_id: str, proc: subprocess.Popen[bytes]) -> None:
        code = proc.wait()
        with self._lock:
            st = self._read(run_id)
            if run_id in self._cancelled:
                state: JobState = "cancelled"
                err = "cancelled by user"
            elif code == 0 and (self._run_dir(run_id) / "run.json").is_file():
                state, err = "done", None
            else:
                state = "failed"
                err = f"exit code {code}" if code != 0 else "finished without writing run.json"
            self._write(
                st.model_copy(
                    update={"state": state, "exit_code": code, "finished": _now(), "error": err}
                )
            )

    # ------------------------------------------------------------------ status / log / cancel
    def status(self, run_id: str) -> JobStatusFile:
        st = self._read(run_id)
        # a previous server (or crash) may have started it: only believe a live pid
        orphan = st.state in ("queued", "running") and run_id not in self._procs
        if orphan and (st.pid is None or not _pid_alive(st.pid)):
            st = st.model_copy(
                update={
                    "state": "failed",
                    "finished": st.finished or _now(),
                    "error": "the process is gone (server restarted or it crashed)",
                }
            )
            with contextlib.suppress(OSError):
                self._write(st)
        return st

    def all_jobs(self) -> list[JobStatusFile]:
        out: list[JobStatusFile] = []
        d = self.ws.runs_dir
        for rd in sorted(d.iterdir(), reverse=True) if d.is_dir() else []:
            if rd.is_dir() and (rd / STATUS_NAME).is_file():
                with contextlib.suppress(JobError):
                    out.append(self.status(rd.name))
        return out

    def log_tail(self, run_id: str, max_bytes: int = MAX_LOG_TAIL) -> dict[str, Any]:
        self._read(run_id)
        p = self._run_dir(run_id) / LOG_NAME
        if not p.is_file():
            return {"run_id": run_id, "text": "", "size": 0, "truncated": False}
        size = p.stat().st_size
        n = max(1, min(max_bytes, MAX_LOG_TAIL))
        with p.open("rb") as fh:
            fh.seek(max(0, size - n))
            data = fh.read()
        return {
            "run_id": run_id,
            "text": data.decode("utf-8", errors="replace"),
            "size": size,
            "truncated": size > n,
        }

    def cancel(self, run_id: str) -> JobStatusFile:
        st = self.status(run_id)
        if st.state not in ("queued", "running"):
            raise JobConflict(f"job is already {st.state}")
        proc = self._procs.get(run_id)
        if proc is None or proc.poll() is not None:
            raise JobConflict("this server did not start that process, so it will not signal it")
        with self._lock:
            self._cancelled.add(run_id)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        # _monitor writes the final state; wait for it
        for _ in range(100):
            st = self._read(run_id)
            if st.state not in ("queued", "running"):
                break
            threading.Event().wait(0.05)
        return st

    def json(self, st: JobStatusFile) -> dict[str, Any]:
        return json.loads(st.model_dump_json())
