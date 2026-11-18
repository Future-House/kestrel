"""Sandboxes for untrusted, generated code (see ``kestrel.sandbox.base`` for the contract).

``select_sandbox()`` picks Docker when it works, else macOS Seatbelt, else ``NullSandbox``,
which refuses to run. There is no in-process or plain-subprocess fallback.
"""

from __future__ import annotations

from kestrel.sandbox.base import (
    PRELUDE,
    SANDBOX_ENV,
    NullSandbox,
    Sandbox,
    SandboxJob,
    SandboxLimits,
    SandboxResult,
    SandboxUnavailable,
)
from kestrel.sandbox.docker import DockerSandbox
from kestrel.sandbox.seatbelt import SeatbeltSandbox

BACKENDS = ("docker", "seatbelt")


def select_sandbox(preferred: str | None = None) -> Sandbox:
    """``preferred`` in {None, 'docker', 'seatbelt', 'none'}; never returns an unsafe runner."""
    if preferred == "none":
        return NullSandbox("sandbox disabled by configuration")
    if preferred not in (None, *BACKENDS):
        raise ValueError(f"unknown sandbox backend {preferred!r}; known: {BACKENDS}")
    reasons = []
    for cls in (DockerSandbox, SeatbeltSandbox):
        if preferred and cls.name != preferred:
            continue
        sb = cls()
        ok, why = sb.availability()
        if ok:
            return sb
        reasons.append(f"{cls.name}: {why}")
    return NullSandbox("; ".join(reasons) or "no sandbox backend available")


__all__ = [
    "BACKENDS",
    "PRELUDE",
    "SANDBOX_ENV",
    "DockerSandbox",
    "NullSandbox",
    "Sandbox",
    "SandboxJob",
    "SandboxLimits",
    "SandboxResult",
    "SandboxUnavailable",
    "SeatbeltSandbox",
    "select_sandbox",
]
