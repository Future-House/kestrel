"""Discover projects and manage opt-in agent adapters."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import sys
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
    claude = "claude-code"


AgentOption = Annotated[Agent, typer.Option(help="Agent to configure.")]
ApplyOption = Annotated[bool, typer.Option(help="Authorize the displayed configuration change.")]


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


def _read_regular(path: Path) -> bytes | None:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"Refusing to change a non-regular file at {path}.")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _read_installed(path: Path) -> bytes | None:
    current = _read_regular(path)
    if current is None:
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
            if _read_regular(path) != before:
                raise ValueError(f"File changed during setup at {path}. Inspect it and retry.")
            temp.chmod(stat.S_IMODE(path.stat().st_mode))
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


_CLAUDE_MARKER = " # kestrel-managed-claude-v1 sha256="


def _sealed_claude_group(group: dict) -> dict:
    digest = hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()
    hook = group["hooks"][0]
    return {**group, "hooks": [{**hook, "command": hook["command"] + _CLAUDE_MARKER + digest}]}


def _claude_group(
    manifest: Path,
    *,
    advisory: bool = False,
    draft_protocol: bool = False,
    approval: Path | None = None,
) -> dict:
    command = shlex.join(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.command_hooks",
            "--harness",
            "claude-code",
            "--project",
            str(manifest),
            "--require-project-cwd",
            *(
                ["--draft-protocol"]
                if draft_protocol
                else ["--mode", "advisory" if advisory else "record"]
            ),
            *(["--approval", str(approval)] if approval is not None else []),
        ]
    )
    return _sealed_claude_group(
        {
            "matcher": "startup" if draft_protocol else "Write|Edit|MultiEdit",
            "hooks": [{"type": "command", "command": command, "timeout": 5}],
        }
    )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Claude settings contain duplicate keys.")
    return result


def _managed_claude_hook(hooks: dict, target: Path) -> tuple[str, int] | None:
    owned = None
    for event in ("PostToolUse", "SessionStart"):
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"Expected a Claude hook list at {target}.")
        for index, group in enumerate(groups):
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                continue
            for hook in entries:
                command = hook.get("command") if isinstance(hook, dict) else None
                if not isinstance(command, str) or _CLAUDE_MARKER not in command:
                    continue
                original, _, _ = command.rpartition(_CLAUDE_MARKER)
                unsigned = {**group, "hooks": [{**hook, "command": original}]}
                if owned is not None or group != _sealed_claude_group(unsigned):
                    raise ValueError(f"Modified or duplicate Kestrel hook at {target}.")
                owned = event, index
    return owned


def _claude_settings(
    action: str, manifest: Path, *, apply: bool = False, advisory: bool = False,
    draft_protocol: bool = False,
    approval: Path | None = None,
) -> None:
    target = manifest.parent / ".claude" / "settings.local.json"
    if target.parent.is_symlink():
        raise ValueError(f"Refusing to use a symlinked settings directory at {target.parent}.")
    before = _read_regular(target)
    settings = (
        json.loads(before, object_pairs_hook=_unique_json_object) if before is not None else {}
    )
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        raise ValueError(f"Expected a Claude settings object with a hook list at {target}.")
    owned = _managed_claude_hook(hooks, target)
    current = hooks[owned[0]][owned[1]] if owned else None
    event = "SessionStart" if draft_protocol else "PostToolUse"
    if current and owned[0] == "PostToolUse" and not draft_protocol and approval is None:
        command, _, _ = current["hooks"][0]["command"].rpartition(_CLAUDE_MARKER)
        arguments = shlex.split(command)
        if len(arguments) >= 2 and arguments[-2] == "--approval":
            approval = Path(arguments[-1])
    if approval is not None and action != "remove":
        from kestrel.verification.run import check_approval, external_path, project_version

        approval = external_path(approval, manifest)
        _, version = project_version(manifest)
        check_approval(approval, manifest, version)
    desired = _claude_group(
        manifest, advisory=advisory, draft_protocol=draft_protocol, approval=approval
    )
    unchanged = bool(owned and owned[0] == event and current == desired)
    if action == "status":
        if current is None:
            state = "not installed"
        elif owned[0] == "SessionStart" and current == _claude_group(manifest, draft_protocol=True):
            state = "up to date (protocol drafting at session start)"
        elif unchanged:
            state = "up to date (record-only live audit)"
        elif current == _claude_group(manifest, advisory=True, approval=approval):
            state = "up to date (model-facing advice enabled)"
        else:
            state = "update available; existing hook may send advice until updated and restarted"
        typer.echo(f"Claude Code hook: {state} ({target})")
        return
    if action == "remove" and not owned:
        typer.echo(f"Claude Code hook is not installed: {target}")
        return
    if action == "init" and unchanged:
        typer.echo(f"Claude Code hook is up to date: {target}")
        return
    if owned and (action == "remove" or owned[0] != event):
        previous_event, index = owned
        hooks[previous_event].pop(index)
        if not hooks[previous_event]:
            del hooks[previous_event]
    if action == "remove":
        if not hooks:
            settings.pop("hooks")
        verb = "Remove"
    else:
        verb = "Update" if owned else "Install"
        if owned and owned[0] == event:
            hooks[event][owned[1]] = desired
        else:
            hooks.setdefault(event, []).append(desired)
        settings["hooks"] = hooks
        if draft_protocol:
            typer.echo(f"Request a protocol draft at Claude Code startup in {manifest.parent}.")
        else:
            mode = (
                "model-facing advice enabled" if advisory else "record-only; no model-facing advice"
            )
            typer.echo(f"Authorize live audits for {manifest} ({mode}).")
    typer.echo(f"{verb} the Claude Code hook at {target}.")
    if not apply:
        typer.echo("Preview only. Repeat with --apply to authorize this change.")
        return
    _install(target, (json.dumps(settings, indent=2) + "\n").encode(), before)
    typer.echo(
        f"Claude Code hook {'removed' if action == 'remove' else 'installed'}. Restart Claude Code."
    )


@app.command()
def init(
    agent: AgentOption = Agent.pi,
    apply: ApplyOption = False,
    project: Annotated[
        bool, typer.Option(help="Approve the nearest manifest for instrumentation.")
    ] = False,
    advisory: Annotated[
        bool, typer.Option(help="Enable model-facing advice in the Claude Code hook.")
    ] = False,
    draft_protocol: Annotated[
        bool, typer.Option(help="Ask Claude Code to draft a protocol before starting research.")
    ] = False,
    approval: Annotated[
        Path | None, typer.Option(help="Require a matching external approval for Claude audits.")
    ] = None,
) -> None:
    """Preview or install the selected agent's adapter."""
    if approval is not None and (agent != Agent.claude or not project or draft_protocol):
        _abort(ValueError("--approval requires Claude Code live auditing with --project."))
    if draft_protocol and (agent != Agent.claude or project or advisory):
        _abort(ValueError("--draft-protocol is a separate Claude Code setup mode."))
    if advisory and agent != Agent.claude:
        _abort(ValueError("Use Pi's --kestrel-advisory launch flag for model-facing advice."))
    if agent == Agent.claude:
        try:
            manifest = (
                Path.cwd().resolve() / PROJECT_MANIFEST
                if draft_protocol
                else discover_project(Path.cwd())
            )
            if (not project and not draft_protocol) or manifest is None or manifest.is_symlink():
                raise ValueError(
                    "Claude Code setup requires --project and a regular kestrel.verify.json."
                )
            if not shutil.which("claude"):
                raise ValueError("Claude Code was not found on PATH.")
            _claude_settings(
                "init", manifest, apply=apply, advisory=advisory,
                draft_protocol=draft_protocol, approval=approval,
            )
        except (OSError, ValueError) as error:
            _abort(error)
        return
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
            typer.echo(
                f"Authorize lifecycle recording for {manifest}; live audits are off by default."
            )
            approved.add(str(manifest))
        desired = _bundled_extension(approved)
        if current == desired:
            typer.echo(f"Pi extension is up to date: {target}")
            return
        action = "Install" if current is None else "Update"
        typer.echo(f"{action} the Pi extension at {target}.")
        typer.echo("This user-wide install leaves Pi settings and other extensions unchanged.")
        typer.echo("Managed discovery requires explicit project approval and Pi project trust.")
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
    if agent == Agent.claude:
        typer.echo(f"Claude Code executable: {shutil.which('claude') or 'not found on PATH'}")
        try:
            manifest = discover_project(Path.cwd())
            typer.echo(f"Verification manifest: {manifest or 'none found'}")
            _claude_settings("status", manifest or Path.cwd().resolve() / PROJECT_MANIFEST)
        except (OSError, ValueError) as error:
            _abort(error)
        return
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
            state = (
                "differs from bundled version and may send advice; "
                "run init to preview an update, then restart Pi"
            )
        typer.echo(f"Pi extension: {state} ({target})")
        if manifest:
            approved = str(manifest) in _approved_projects(current)
            typer.echo(
                f"Project instrumentation approval: {'approved' if approved else 'not approved'}"
            )
        typer.echo(f"Default Pi session directory for this cwd: {_default_pi_session_dir(cwd)}")
        if session_dir := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
            typer.echo(f"Custom Pi session directory: {session_dir}; select logs explicitly.")
    except (OSError, ValueError) as error:
        _abort(error)


@app.command()
def uninstall(agent: AgentOption = Agent.pi, apply: ApplyOption = False) -> None:
    """Preview or remove the unmodified managed adapter."""
    try:
        if agent == Agent.claude:
            manifest = discover_project(Path.cwd())
            _claude_settings("remove", manifest or Path.cwd() / PROJECT_MANIFEST, apply=apply)
            return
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
