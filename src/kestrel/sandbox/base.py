"""Sandbox protocol for untrusted, generated code (recipe ``python`` steps, builder ``run_python``).

Contract every backend implements (invariant 3):

- **No network at all.** Data is fetched by trusted Kestrel code (``kestrel.datasets.hf``)
  and staged into the job's input directory, which the code can only read.
- **One writable directory** (the output dir). Everything else is unreadable except the
  interpreter's own standard library and the read-only inputs/code.
- **Empty environment** (no tokens, no ``HOME``); no subprocesses; wall-clock, CPU, memory,
  per-file and total output-size limits; stdout/stderr truncated.
- **Outputs are checked by trusted code** after the run: only regular, single-link files are
  accepted (symlinks/hard links could point at host files), total size is bounded, and every
  file is hashed.
- With no working backend, ``NullSandbox.run`` **raises**. Kestrel never falls back to running
  code in-process or as a plain subprocess.

Generated code receives ``INPUT_DIR`` and ``OUTPUT_DIR`` (also ``sys.argv[1:3]``) and has only
the Python standard library (``-S -s``: no site-packages, so no third-party code).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import Field

from kestrel.models.common import StrictModel

SANDBOX_PRELUDE_VERSION = "kestrel.sandbox.prelude/v1"
PRELUDE = (
    "# --- kestrel sandbox prelude v1 ---\n"
    "import sys as _kestrel_sys\n"
    "INPUT_DIR, OUTPUT_DIR = _kestrel_sys.argv[1], _kestrel_sys.argv[2]\n"
    "del _kestrel_sys\n"
    "# --- end prelude ---\n"
)


# The only environment variables generated code ever sees (no HOME, PATH, or tokens).
SANDBOX_ENV = {"PYTHONHASHSEED": "0", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}


class SandboxUnavailable(RuntimeError):
    """No isolating backend is available; the code was NOT executed."""


class SandboxLimits(StrictModel):
    wall_time_s: float = Field(default=60.0, gt=0)
    cpu_time_s: int = Field(default=60, gt=0)
    memory_mb: int = Field(default=1024, gt=0)
    max_file_bytes: int = Field(default=64 * 1024 * 1024, gt=0, description="Per output file.")
    max_output_bytes: int = Field(default=256 * 1024 * 1024, gt=0, description="Output dir total.")
    max_output_files: int = Field(default=100, gt=0)
    max_stdout_bytes: int = Field(default=64 * 1024, gt=0, description="stdout/stderr kept.")
    max_open_files: int = Field(default=64, gt=0)


class SandboxResult(StrictModel):
    backend: str
    ok: bool = Field(description="Exit code 0, no timeout, no limit or output violations.")
    returncode: int | None
    timed_out: bool = False
    killed_reason: str | None = None
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    violations: list[str] = Field(default_factory=list)
    output_files: dict[str, str] = Field(
        default_factory=dict, description="Relative path -> sha256 of accepted output files."
    )
    code_sha256: str
    prelude: str = SANDBOX_PRELUDE_VERSION
    wall_time_s: float = 0.0
    limits: SandboxLimits


@dataclass
class SandboxJob:
    """Code plus read-only inputs. ``inputs`` maps a name to a host file or directory; it is
    copied to ``INPUT_DIR/<name>`` before the run (the originals are never exposed)."""

    code: str
    inputs: dict[str, Path] = field(default_factory=dict)
    limits: SandboxLimits = field(default_factory=SandboxLimits)

    def code_sha256(self) -> str:
        return "sha256:" + hashlib.sha256(self.code.encode("utf-8")).hexdigest()


@runtime_checkable
class Sandbox(Protocol):
    name: str

    def availability(self) -> tuple[bool, str]: ...

    def run(self, job: SandboxJob, output_dir: Path) -> SandboxResult: ...


class NullSandbox:
    """Default when no backend works: refuses to run anything."""

    name = "none"

    def __init__(self, reason: str = "no sandbox backend available"):
        self.reason = reason

    def availability(self) -> tuple[bool, str]:
        return False, self.reason

    def run(self, job: SandboxJob, output_dir: Path) -> SandboxResult:
        raise SandboxUnavailable(
            f"Refusing to execute generated code: {self.reason}. Kestrel never runs such code "
            "in-process or as an unsandboxed subprocess. Install Docker, or use macOS "
            "sandbox-exec (backend 'seatbelt')."
        )


# ---------------------------------------------------------------- shared helpers for backends


@dataclass
class Workspace:
    """``root/{inputs,code,output}`` with resolved (symlink-free) paths."""

    root: Path
    inputs: Path
    code: Path
    output: Path
    main: Path

    def cleanup(self) -> None:
        for p in self.root.rglob("*"):  # restore write bits removed when staging inputs
            if not p.is_symlink():
                p.chmod(p.stat().st_mode | stat.S_IWUSR)
        shutil.rmtree(self.root, ignore_errors=True)


def make_workspace(job: SandboxJob) -> Workspace:
    root = Path(tempfile.mkdtemp(prefix="kestrel-sbx-")).resolve()
    ws = Workspace(root, root / "inputs", root / "code", root / "output", root / "code" / "main.py")
    for d in (ws.inputs, ws.code, ws.output):
        d.mkdir()
    for name, src in job.inputs.items():
        if "/" in name or name in {"", ".", ".."}:
            raise ValueError(f"invalid input name {name!r}")
        src = Path(src)
        dest = ws.inputs / name
        if src.is_dir():
            shutil.copytree(src, dest, symlinks=False)
        else:
            shutil.copyfile(src, dest)
    ws.main.write_text(PRELUDE + job.code, encoding="utf-8")
    for p in [*ws.inputs.rglob("*"), ws.main]:  # read-only copies (defence in depth)
        mode = p.stat().st_mode
        p.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    return ws


def _read_capped(path: Path, cap: int) -> tuple[str, bool]:
    if not path.exists():
        return "", False
    with path.open("rb") as f:
        data = f.read(cap + 1)
    return data[:cap].decode("utf-8", errors="replace"), len(data) > cap


def collect_outputs(
    produced: Path, dest: Path, limits: SandboxLimits
) -> tuple[dict[str, str], list[str]]:
    """Validate the sandbox output dir with trusted code; copy accepted files to ``dest``.

    Rejects symlinks, hard links, special files, too many files, and oversize totals. Nothing
    is copied if any violation is found.
    """
    violations: list[str] = []
    files: list[tuple[str, Path]] = []
    total = 0
    for p in sorted(produced.rglob("*")):
        rel = p.relative_to(produced).as_posix()
        st = p.lstat()
        if stat.S_ISLNK(st.st_mode):
            violations.append(f"symlink in output: {rel}")
        elif stat.S_ISDIR(st.st_mode):
            continue
        elif not stat.S_ISREG(st.st_mode):
            violations.append(f"special file in output: {rel}")
        elif st.st_nlink != 1:
            violations.append(f"hard link in output: {rel}")
        else:
            total += st.st_size
            files.append((rel, p))
    if len(files) > limits.max_output_files:
        violations.append(f"too many output files: {len(files)} > {limits.max_output_files}")
    if total > limits.max_output_bytes:
        violations.append(f"output too large: {total} > {limits.max_output_bytes} bytes")
    if violations:
        return {}, violations
    out: dict[str, str] = {}
    for rel, p in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = p.read_bytes()
        target.write_bytes(data)
        out[rel] = "sha256:" + hashlib.sha256(data).hexdigest()
    return out, violations


def read_streams(stdout: Path, stderr: Path, cap: int) -> dict:
    out, out_t = _read_capped(stdout, cap)
    err, err_t = _read_capped(stderr, cap)
    return {"stdout": out, "stderr": err, "stdout_truncated": out_t, "stderr_truncated": err_t}


def interpreter() -> tuple[Path, Path]:
    """(real interpreter binary, its installation prefix): the base Python, not a venv."""
    import sys

    prefix = Path(sys.base_prefix).resolve()
    ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for cand in (prefix / "bin" / ver, prefix / "bin" / "python3"):
        if cand.exists():
            return cand.resolve(), prefix
    return Path(os.path.realpath(sys.executable)), prefix


@dataclass
class Supervised:
    returncode: int | None
    timed_out: bool
    killed_reason: str | None
    wall_time_s: float
    streams: dict


def supervise(
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    limits: SandboxLimits,
    preexec=None,
    rss_kb=None,
    kill=None,
    poll_s: float = 0.1,
) -> Supervised:
    """Run ``argv`` (already wrapped by a backend), enforce wall time (and RSS via ``rss_kb``),
    capture capped stdout/stderr into a host-only temp dir."""
    import signal
    import subprocess
    import time

    logs = Path(tempfile.mkdtemp(prefix="kestrel-sbx-logs-")).resolve()
    out_p, err_p = logs / "stdout", logs / "stderr"
    t0 = time.monotonic()
    timed_out, killed = False, None
    try:
        with out_p.open("wb") as fo, err_p.open("wb") as fe:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=fo,
                stderr=fe,
                env=env,
                cwd=str(cwd),
                preexec_fn=preexec,
                start_new_session=True,
                close_fds=True,
            )
            while proc.poll() is None:
                if time.monotonic() - t0 > limits.wall_time_s:
                    timed_out, killed = True, f"wall time > {limits.wall_time_s}s"
                elif rss_kb is not None:
                    rss = rss_kb(proc.pid)
                    if rss is not None and rss > limits.memory_mb * 1024:
                        killed = f"memory {rss // 1024} MB > {limits.memory_mb} MB"
                if killed:
                    if kill is not None:
                        kill()
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    break
                time.sleep(poll_s)
        rc = proc.returncode
        if rc is not None and rc < 0 and not killed:
            sig = -rc
            killed = {
                signal.SIGXCPU: f"cpu time > {limits.cpu_time_s}s",
                signal.SIGXFSZ: f"file size > {limits.max_file_bytes} bytes",
            }.get(sig, f"signal {sig}")
        return Supervised(
            returncode=rc,
            timed_out=timed_out,
            killed_reason=killed,
            wall_time_s=round(time.monotonic() - t0, 3),
            streams=read_streams(out_p, err_p, limits.max_stdout_bytes),
        )
    finally:
        shutil.rmtree(logs, ignore_errors=True)


def finish(
    backend: str, job: SandboxJob, sup: Supervised, produced: Path, output_dir: Path
) -> SandboxResult:
    """Collect outputs (only for clean exits) and build the result record."""
    files: dict[str, str] = {}
    violations: list[str] = []
    if sup.returncode == 0 and not sup.killed_reason:
        files, violations = collect_outputs(produced, Path(output_dir), job.limits)
    return SandboxResult(
        backend=backend,
        ok=(sup.returncode == 0 and not sup.killed_reason and not violations),
        returncode=sup.returncode,
        timed_out=sup.timed_out,
        killed_reason=sup.killed_reason,
        violations=violations,
        output_files=files,
        code_sha256=job.code_sha256(),
        wall_time_s=sup.wall_time_s,
        limits=job.limits,
        **sup.streams,
    )
