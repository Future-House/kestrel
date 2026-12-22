"""User-scoped Codex proposal hook and explicit project enrollment."""

import hashlib
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Annotated, Literal

import typer

from kestrel.installation import _install, _managed_hook, _read_settings, _sealed_group
from kestrel.models.common import StrictModel

app = typer.Typer(help="Manage the global Codex proposal review hook.", no_args_is_help=True)
_MARKER = " # kestrel-managed-codex-proposals-v1 sha256="
_LOCAL_MARKER = " # kestrel-managed-codex-v1 sha256="
_EVENT = "PostToolUse"
_REGISTRY = "kestrel/proposal-projects.json"


class Registry(StrictModel):
    schema_version: Literal["kestrel.codex_proposal_projects/v1"] = (
        "kestrel.codex_proposal_projects/v1"
    )
    projects: dict[str, str]


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()


def _registry(path: Path) -> tuple[bytes | None, Registry]:
    before, payload = _read_settings(path)
    return before, Registry.model_validate(payload) if before is not None else Registry(projects={})


def _journal(registry: Path, root: str) -> Path:
    key = hashlib.sha256(root.encode()).hexdigest()
    return registry.parent / "proposal-reviews" / f"{key}.jsonl"


def enrolled(root: Path) -> bool:
    _, registry = _registry(_codex_home() / _REGISTRY)
    return str(root) in registry.projects


def dispatch(raw: bytes, registry: Path) -> dict:
    """Send only exact enrolled roots to the existing native proposal adapter."""
    event = json.loads(raw)
    if (
        not isinstance(event, dict)
        or event.get("hook_event_name") != _EVENT
        or event.get("tool_name") != "apply_patch"
        or event.get("tool_target_is_remote") is not False
        or not isinstance(cwd := event.get("cwd"), str)
    ):
        return {}
    _, state = _registry(registry)
    if cwd not in state.projects:
        return {}
    from kestrel.integrations.rerun_review import review_hook

    manifest = Path(cwd) / state.projects[cwd]
    journal = _journal(registry, cwd)
    if not journal.parent.is_dir() or journal.parent.resolve() != journal.parent:
        raise ValueError("The global proposal journal directory is unavailable.")
    return review_hook(raw, manifest, journal, "codex", isolated=True)


def _group(registry: Path) -> dict:
    command = shlex.join(
        [
            sys.executable,
            "-I",
            "-m",
            "kestrel.integrations.command_hooks",
            "--harness",
            "codex",
            "--proposal-registry",
            str(registry),
        ]
    )
    return _sealed_group(
        {
            "matcher": "^apply_patch$",
            "hooks": [{"type": "command", "command": command, "timeout": 15}],
        },
        _MARKER,
    )


def _hook_state() -> tuple[Path, bytes | None, dict, dict, tuple[str, int] | None]:
    path = _codex_home() / "hooks.json"
    before, settings = _read_settings(path)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get(_EVENT, []), list):
        raise ValueError(f"Invalid Codex hook configuration at {path}.")
    return path, before, settings, hooks, _managed_hook(hooks, path, _MARKER)


def _setup(*, apply: bool, remove: bool) -> None:
    from kestrel.agent_session import refuse_in_agent_session

    refuse_in_agent_session("configure global Codex proposal reviews")
    path, before, settings, hooks, owned = _hook_state()
    desired = _group(path.parent / _REGISTRY)
    if remove and owned is None:
        typer.echo(f"Global Kestrel proposal hook is absent at {path}.")
        return
    if not remove and owned and owned[0] == _EVENT and hooks[_EVENT][owned[1]] == desired:
        typer.echo(f"Global Kestrel proposal hook is installed at {path}.")
        return
    if owned:
        event, index = owned
        hooks[event].pop(index)
        if not hooks[event]:
            del hooks[event]
    if not remove:
        hooks.setdefault(_EVENT, []).append(desired)
    action = "remove" if remove else "install"
    if apply:
        _install(path, (json.dumps(settings, indent=2) + "\n").encode(), before)
        typer.echo(f"Global Kestrel proposal hook {action} complete at {path}.")
    else:
        typer.echo(f"Preview at {path}. Use --apply to {action} the hook.")


@app.command()
def install(apply: bool = False) -> None:
    """Install the single Codex user hook. Review the definition in a fresh Codex session."""
    try:
        _setup(apply=apply, remove=False)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def uninstall(apply: bool = False) -> None:
    """Remove the user hook and retain enrollments and journals."""
    try:
        _setup(apply=apply, remove=True)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def enroll(
    project: Annotated[Path, typer.Option(help="Manifest in the exact Codex session root.")] = Path(
        "kestrel.verify.json"
    ),
    remove: Annotated[
        bool, typer.Option(help="Remove the enrollment and retain its journal.")
    ] = False,
) -> None:
    """Enable or disable one project's use of the global hook."""
    from kestrel.agent_session import refuse_in_agent_session
    from kestrel.verification.run import external_path, project_version

    try:
        refuse_in_agent_session("enroll a Codex proposal project")
        project = project.parent.resolve() / project.name
        root = str(project.parent)
        registry = _codex_home() / _REGISTRY
        if external_path(registry, project) != registry:
            raise ValueError("Expected a regular proposal project registry.")
        journal = _journal(registry, root)
        before, state = _registry(registry)
        if remove:
            if state.projects.pop(root, None) is not None:
                _install(registry, (state.model_dump_json(indent=2) + "\n").encode(), before)
            typer.echo(f"Global proposal reviews disabled for {root}.")
            return
        spec, _ = project_version(project)
        if spec.protocol.rerun is None:
            raise ValueError("A versioned rerun protocol is required.")
        local = project.parent / ".codex/hooks.json"
        _, settings = _read_settings(local)
        hooks = settings.get("hooks", {})
        if isinstance(hooks, dict) and _managed_hook(hooks, local, _LOCAL_MARKER):
            raise ValueError("Remove the project-local Kestrel Codex hook before enrolling.")
        journal.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if journal.parent.resolve() != journal.parent:
            raise ValueError("Expected a regular proposal journal directory.")
        if state.projects.get(root) != project.name:
            state.projects[root] = project.name
            _install(registry, (state.model_dump_json(indent=2) + "\n").encode(), before)
        typer.echo(f"Enrolled {project}.\nJournal {journal}")
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def status() -> None:
    """Show the installed hook and the current project journal paths."""
    try:
        path, _, _, _, owned = _hook_state()
        registry = path.parent / _REGISTRY
        _, state = _registry(registry)
        typer.echo(f"Global hook {'installed' if owned else 'absent'} at {path}.")
        for root, manifest in sorted(state.projects.items()):
            typer.echo(f"{Path(root) / manifest}\n  Journal {_journal(registry, root)}")
        if not state.projects:
            typer.echo("No projects enrolled.")
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
