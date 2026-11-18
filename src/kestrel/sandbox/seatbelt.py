"""macOS Seatbelt (``sandbox-exec``) backend: best-effort local isolation.

``sandbox-exec`` is deprecated by Apple but still ships and works; treat this backend as a
best-effort fallback for local development on macOS, not as a hardened boundary. Prefer the
Docker backend where available.

Profile (``deny default``; everything below is the complete allow list):

- ``process-exec`` of the interpreter binary only, no ``process-fork`` (so no subprocesses,
  no ``os.system``, no re-exec of other programs);
- read: the interpreter prefix (stdlib), system libraries needed by ``dyld``, the job's
  ``inputs/`` and ``code/`` copies, ``/dev/{null,urandom,random}``; metadata (``stat``) only
  on the ancestors of those paths;
- write: the job's ``output/`` dir and ``/dev/null``;
- no network rule at all, so all sockets (IP and Unix-domain) and DNS are denied.

Limits: ``RLIMIT_CPU``, ``RLIMIT_FSIZE`` (per file, also caps the captured stdout/stderr
files), ``RLIMIT_NOFILE``, ``RLIMIT_CORE``; wall clock via process-group kill; memory via an
RSS watchdog (macOS does not enforce ``RLIMIT_AS``). The environment is empty apart from
``PYTHONHASHSEED=0`` / ``PYTHONUTF8=1`` / ``PYTHONDONTWRITEBYTECODE=1``.
"""

from __future__ import annotations

import platform
import resource
import shutil
import subprocess
import tempfile
from pathlib import Path

from kestrel.sandbox.base import (
    SANDBOX_ENV,
    SandboxJob,
    SandboxResult,
    SandboxUnavailable,
    finish,
    interpreter,
    make_workspace,
    supervise,
)

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_SYSTEM_READ = (
    "/usr/lib",
    "/System/Library",
    "/System/Volumes/Preboot/Cryptexes",
    "/Library/Preferences/Logging",
)
# "/" itself (not its subtree): dyld/getpath read it; it exposes only top-level names.
_DEVICES = ("/", "/dev/null", "/dev/urandom", "/dev/random")


def _q(path: Path | str) -> str:
    s = str(path)
    if '"' in s or "\\" in s or "\n" in s:
        raise ValueError(f"unsupported character in sandbox path: {s!r}")
    return f'"{s}"'


def seatbelt_profile(*, python: Path, prefix: Path, inputs: Path, code: Path, output: Path) -> str:
    reads = [prefix, python.parent, inputs, code, output]
    read_rules = " ".join(f"(subpath {_q(p)})" for p in reads)
    read_rules += " " + " ".join(f"(subpath {_q(p)})" for p in _SYSTEM_READ)
    read_rules += " " + " ".join(f"(literal {_q(p)})" for p in _DEVICES)
    meta = " ".join(f"(path-ancestors {_q(p)})" for p in reads)
    return "\n".join(
        [
            "(version 1)",
            "(deny default)",
            f"(allow process-exec (literal {_q(python)}))",
            f"(allow file-read* {read_rules})",
            f'(allow file-read-metadata {meta} (literal "/"))',
            f'(allow file-write* (subpath {_q(output)}) (literal "/dev/null"))',
            "(allow sysctl-read)",
            "",
        ]
    )


def _rss_kb(pid: int) -> int | None:
    try:
        out = subprocess.run(
            ["/bin/ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=2
        ).stdout.strip()
        return int(out) if out else None
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


class SeatbeltSandbox:
    name = "seatbelt"

    def __init__(self, sandbox_exec: str = SANDBOX_EXEC, poll_s: float = 0.1):
        self.sandbox_exec = sandbox_exec
        self.poll_s = poll_s

    def availability(self) -> tuple[bool, str]:
        if platform.system() != "Darwin":
            return False, "seatbelt backend needs macOS"
        if not Path(self.sandbox_exec).exists():
            return False, f"{self.sandbox_exec} not found"
        return True, "macOS sandbox-exec (deprecated by Apple; best-effort isolation)"

    def run(self, job: SandboxJob, output_dir: Path) -> SandboxResult:
        ok, reason = self.availability()
        if not ok:
            raise SandboxUnavailable(reason)
        lim = job.limits
        python, prefix = interpreter()
        ws = make_workspace(job)
        prof_dir = Path(tempfile.mkdtemp(prefix="kestrel-sbx-prof-")).resolve()
        try:
            profile = prof_dir / "profile.sb"
            profile.write_text(
                seatbelt_profile(
                    python=python, prefix=prefix, inputs=ws.inputs, code=ws.code, output=ws.output
                )
            )
            argv = [self.sandbox_exec, "-f", str(profile), str(python), "-S", "-s", "-B"]
            argv += [str(ws.main), str(ws.inputs), str(ws.output)]

            def rlimits() -> None:  # runs in the child before exec
                cap = max(lim.max_file_bytes, lim.max_stdout_bytes)
                for res, val in (
                    (resource.RLIMIT_CPU, lim.cpu_time_s),
                    (resource.RLIMIT_FSIZE, cap),
                    (resource.RLIMIT_NOFILE, lim.max_open_files),
                    (resource.RLIMIT_CORE, 0),
                ):
                    resource.setrlimit(res, (val, val))

            sup = supervise(
                argv,
                env=dict(SANDBOX_ENV),
                cwd=ws.output,
                limits=lim,
                preexec=rlimits,
                rss_kb=_rss_kb,
                poll_s=self.poll_s,
            )
            return finish(self.name, job, sup, ws.output, output_dir)
        finally:
            ws.cleanup()
            shutil.rmtree(prof_dir, ignore_errors=True)
