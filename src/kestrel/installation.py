"""Discover projects and manage the bundled Pi adapter without editing Pi settings."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from enum import StrEnum
from pathlib import Path
from typing import Annotated, NoReturn

import typer

app = typer.Typer(
    help="Manage the Kestrel agent integration.", no_args_is_help=True, add_completion=False
)

PROJECT_MANIFEST = "kestrel.verify.json"
_PI_EXTENSION = Path(__file__).resolve().parent / "verification" / "pi.ts"
_MANAGED = b"// Kestrel-managed Pi extension v1; sha256="


class Agent(StrEnum):
    pi = "pi"


AgentOption = Annotated[Agent, typer.Option(help="Agent to configure.")]
ApplyOption = Annotated[bool, typer.Option(help="Authorize the displayed change to Pi.")]


def pi_extension() -> None:
    """Print the bundled Pi extension path for explicit loading by Pi."""
    typer.echo(_PI_EXTENSION)


def discover_project(start: Path) -> Path | None:
    """Find the closest manifest from a directory, stopping at the home or Git root."""
    directory = start.resolve()
    home = Path.home().resolve()
    for parent in (directory, *directory.parents):
        manifest = parent / PROJECT_MANIFEST
        if manifest.is_file():
            return manifest
        if parent == home or (parent / ".git").exists():
            break
    return None


def _agent_dir() -> Path:
    override = os.environ.get("PI_CODING_AGENT_DIR")
    return Path(override).expanduser() if override else Path.home() / ".pi" / "agent"


def _default_pi_session_dir(cwd: Path) -> Path:
    # Pi 1.8 groups its default session storage by the launch directory.
    key = str(cwd.resolve()).lstrip("/\\").translate(str.maketrans("/\\:", "---"))
    return _agent_dir().resolve() / "sessions" / f"--{key}--"


def _target() -> Path:
    return (_agent_dir() / "extensions").resolve() / "futurehouse-kestrel.ts"


def _managed_extension(body: bytes) -> bytes:
    return _MANAGED + hashlib.sha256(body).hexdigest().encode("ascii") + b"\n" + body


_APPROVALS = b"const kestrelApprovedProjects = "


def _approved_projects(current: bytes | None) -> set[str]:
    first_line = (current or b"").partition(b"\n")[2].partition(b"\n")[0]
    if not first_line.startswith(_APPROVALS):
        return set()  # Older managed installations had no project approvals.
    return set(json.loads(first_line[len(_APPROVALS) :].removesuffix(b";")))


def _bundled_extension(approved: set[str]) -> bytes:
    approvals = json.dumps(sorted(approved)).encode("ascii")
    body = _PI_EXTENSION.read_bytes().removeprefix(_APPROVALS + b"[];\n")
    return _managed_extension(_APPROVALS + approvals + b";\n" + body)


def _read_installed(path: Path) -> bytes | None:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"Refusing to change a non-regular extension at {path}.")
        current = path.read_bytes()
    except FileNotFoundError:
        return None
    header, sep, body = current.partition(b"\n")
    if not sep or not header.startswith(_MANAGED) or current != _managed_extension(body):
        raise ValueError(
            f"Unmanaged or modified extension at {path}. Inspect or move it before retrying."
        )
    return current


def _install(path: Path, desired: bytes, before: bytes | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".kestrel-") as staging:
        temp = Path(staging) / "adapter.tmp"
        temp.write_bytes(desired)
        if before is None:
            # Publish the complete file without clobbering a newly occupied path.
            os.link(temp, path)
        else:
            _require_unchanged(path, before)
            temp.replace(path)


def _require_unchanged(path: Path, before: bytes) -> None:
    if _read_installed(path) != before:
        raise ValueError(f"Extension changed during setup at {path}. Inspect it and retry.")


def _abort(error: Exception) -> NoReturn:
    typer.echo(f"Kestrel: {error}", err=True)
    raise typer.Exit(1)


def pi_session_paths(paths: list[Path] | None = None) -> list[Path]:
    """Select local Pi logs without looking outside the default cwd directory."""
    if paths:
        return paths
    directory = _default_pi_session_dir(Path.cwd())
    found = sorted(path for path in directory.glob("*.jsonl") if path.is_file())
    if not found:
        raise ValueError(f"No saved Pi sessions in {directory}. Supply a session path explicitly.")
    return found


@app.command()
def init(
    agent: AgentOption = Agent.pi,
    apply: ApplyOption = False,
    project: Annotated[
        bool, typer.Option(help="Approve the nearest manifest for automatic audits.")
    ] = False,
) -> None:
    """Preview or install the bundled adapter in the agent's user directory."""
    if not shutil.which(agent.value):
        _abort(ValueError("Pi was not found on PATH. Install Pi first, then retry."))
    try:
        target = _target()
        current = _read_installed(target)
        approved = _approved_projects(current)
        if project:
            manifest = discover_project(Path.cwd())
            if manifest is None or manifest.is_symlink():
                raise ValueError("No regular kestrel.verify.json found for project approval.")
            typer.echo(f"Authorize automatic audits and model-facing feedback for {manifest}.")
            approved.add(str(manifest))
        desired = _bundled_extension(approved)
        if current == desired:
            typer.echo(f"Pi extension is up to date: {target}")
            return
        action = "Install" if current is None else "Update"
        typer.echo(f"{action} the Pi extension at {target}.")
        typer.echo("This user-wide install leaves Pi settings and other extensions unchanged.")
        typer.echo("Automatic audits require explicit project approval and Pi project trust.")
        if not apply:
            typer.echo("Preview only. Repeat with --apply to authorize this change.")
            return
        _install(target, desired, current)
        typer.echo("Pi extension installed. Restart Pi to load it.")
    except (OSError, ValueError) as error:
        _abort(error)


@app.command()
def status(agent: AgentOption = Agent.pi) -> None:
    """Report adapter installation, executable paths, and the nearest verification manifest."""
    typer.echo(f"Pi executable: {shutil.which(agent.value) or 'not found on PATH'}")
    typer.echo(f"Kestrel executable: {shutil.which('kestrel') or 'not found on PATH'}")
    try:
        cwd = Path.cwd()
        manifest = discover_project(cwd)
        typer.echo(f"Verification manifest: {manifest or 'none found'}")
        target = _target()
        current = _read_installed(target)
        if current is None:
            state = "not installed"
        elif current == _bundled_extension(_approved_projects(current)):
            state = "up to date"
        else:
            state = "differs from bundled version; run init to preview an update"
        typer.echo(f"Pi extension: {state} ({target})")
        if manifest:
            approved = str(manifest) in _approved_projects(current)
            typer.echo(f"Automatic audit approval: {'approved' if approved else 'not approved'}")
        typer.echo(f"Default Pi session directory for this cwd: {_default_pi_session_dir(cwd)}")
        if session_dir := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
            typer.echo(f"Custom Pi session directory: {session_dir}; select logs explicitly.")
    except (OSError, ValueError) as error:
        _abort(error)


@app.command()
def uninstall(agent: AgentOption = Agent.pi, apply: ApplyOption = False) -> None:
    """Preview or remove the unmodified managed adapter, even if Pi is no longer installed."""
    try:
        target = _target()
        current = _read_installed(target)
        if current is None:
            typer.echo(f"{agent.value} extension is not installed: {target}")
            return
        typer.echo(f"Remove the Pi extension at {target}.")
        if not apply:
            typer.echo("Preview only. Repeat with --apply to authorize this change.")
            return
        _require_unchanged(target, current)
        target.unlink()
        typer.echo("Pi extension removed. Restart Pi to unload it.")
    except (OSError, ValueError) as error:
        _abort(error)


if __name__ == "__main__":
    app()
