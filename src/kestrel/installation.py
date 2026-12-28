"""Discover projects and manage opt-in agent adapters."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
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
    codex = "codex"
    gemini = "gemini"
    opencode = "opencode"
    antigravity = "antigravity"


AgentOption = Annotated[Agent, typer.Option(help="Agent to configure.")]
ApplyOption = Annotated[bool, typer.Option(help="Authorize the displayed configuration change.")]
TrailersOption = Annotated[
    bool,
    typer.Option(
        help="Manage the git hook that adds Kestrel-Session trailers for recently active sessions."
    ),
]


def _commit_trailers(action: str, *, apply: bool = False) -> None:
    from kestrel.integrations.git_trailers import manage

    try:
        for line in manage(action, Path.cwd(), apply=apply):
            typer.echo(line)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        _abort(error)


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


@dataclass(frozen=True)
class _HookHarness:
    """A harness configured by one command entry in a project-local hooks JSON file."""

    label: str
    settings: str
    event: str
    matcher: str
    marker: str
    hook: dict = field(default_factory=dict)
    require_project_cwd: bool = False
    settings_key: str = "hooks"


_CLAUDE_MARKER = " # kestrel-managed-claude-v1 sha256="
_HANDOFF_MARKERS = {
    "claude-code": " # kestrel-managed-claude-handoff-v1 sha256=",
    "codex": " # kestrel-managed-codex-handoff-v1 sha256=",
}
_CODEX_EXPECT_MARKER = " # kestrel-managed-codex-handoff-expect-v1 sha256="
_HOOK_HARNESSES = {
    "claude-code": _HookHarness(
        "Claude Code", ".claude/settings.local.json", "PostToolUse",
        "Write|Edit|MultiEdit|NotebookEdit",
        _CLAUDE_MARKER, {"timeout": 5}, require_project_cwd=True,
    ),
    "codex": _HookHarness(
        "Codex", ".codex/hooks.json", "PostToolUse", "^apply_patch$",
        " # kestrel-managed-codex-v1 sha256=",
    ),
    "antigravity": _HookHarness(
        "Antigravity App", ".agents/hooks.json", "PostToolUse", "write_file|edit_file",
        " # kestrel-managed-antigravity-v1 sha256=", settings_key="kestrel-rerun-review",
    ),
    "gemini": _HookHarness(
        "Gemini CLI", ".gemini/settings.json", "AfterTool", "^write_file$",
        " # kestrel-managed-gemini-v1 sha256=",
        {"name": "Kestrel verification", "timeout": 5000},
    ),
}


def _sealed_group(group: dict, marker: str = _CLAUDE_MARKER) -> dict:
    digest = hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()
    hook = group["hooks"][0]
    return {**group, "hooks": [{**hook, "command": hook["command"] + marker + digest}]}


def _hook_group(
    harness: str,
    manifest: Path,
    *,
    advisory: bool = False,
    draft_protocol: bool = False,
    approval: Path | None = None,
    proposal_reviews: Path | None = None,
) -> dict:
    spec = _HOOK_HARNESSES[harness]
    command = shlex.join(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.command_hooks",
            "--harness",
            harness,
            "--project",
            str(manifest),
            *(["--require-project-cwd"] if spec.require_project_cwd else []),
            *(
                ["--draft-protocol"]
                if draft_protocol
                else ["--mode", "advisory" if advisory else "record"]
            ),
            *(["--approval", str(approval)] if approval is not None else []),
            *(["--proposal-reviews", str(proposal_reviews)] if proposal_reviews else []),
        ]
    )
    return _sealed_group(
        {
            "matcher": "startup" if draft_protocol else spec.matcher,
            "hooks": [{"type": "command", "command": command, **spec.hook,
                       **({"timeout": 15} if proposal_reviews else {})}],
        },
        spec.marker,
    )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Settings contain duplicate keys.")
    return result


def _read_settings(target: Path) -> tuple[bytes | None, dict]:
    if target.parent.is_symlink():
        raise ValueError(f"Refusing to use a symlinked settings directory at {target.parent}.")
    before = _read_regular(target)
    try:
        settings = (
            json.loads(before, object_pairs_hook=_unique_json_object) if before is not None else {}
        )
    except json.JSONDecodeError as error:
        raise ValueError(
            f"Cannot read {target} as plain JSON ({error.msg}); edit it manually."
        ) from None
    if not isinstance(settings, dict):
        raise ValueError(f"Expected a settings object at {target}.")
    return before, settings


def _managed_hook(hooks: dict, target: Path, marker: str) -> tuple[str, int] | None:
    owned = None
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for index, group in enumerate(groups):
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                continue
            for hook in entries:
                command = hook.get("command") if isinstance(hook, dict) else None
                if not isinstance(command, str) or marker not in command:
                    continue
                original, _, _ = command.rpartition(marker)
                unsigned = {**group, "hooks": [{**hook, "command": original}]}
                if owned is not None or group != _sealed_group(unsigned, marker):
                    raise ValueError(f"Modified or duplicate Kestrel hook at {target}.")
                owned = event, index
    return owned


def _validate_handoff_manifest(manifest: Path, data: bytes | None = None) -> bytes:
    from kestrel.verification import Project
    from kestrel.verification.builtins import BUILTINS

    data = manifest.read_bytes() if data is None else data
    project = Project.model_validate_json(data)
    if not project.outputs or set(project.outputs) - {
        path for subject in project.subjects for path in subject.evidence.values()
    }:
        raise ValueError("Handoff verification requires declared outputs with audit evidence.")
    verifier_ids = {requirement.verifier for requirement in project.protocol.requirements}
    if unknown := verifier_ids - BUILTINS.keys():
        names = ", ".join(sorted(unknown))
        raise ValueError(f"Handoff verification has unknown verifiers: {names}.")
    return data


def _handoff_group(
    harness: str, manifest: Path, approval: Path | None, *,
    advisory: bool = False, data: bytes | None = None,
) -> dict:
    data = _validate_handoff_manifest(manifest, data)
    if harness == "codex":
        from kestrel.integrations.codex_handoff import validate_outputs
        from kestrel.verification import Project

        validate_outputs(Project.model_validate_json(data))
    return _pinned_handoff_group(
        harness, manifest, hashlib.sha256(data).hexdigest(), approval, advisory=advisory,
    )


def _pinned_handoff_group(
    harness: str, manifest: Path, digest: str, approval: Path | None, *,
    advisory: bool = False, expect: bool = False,
) -> dict:
    command = shlex.join([
        sys.executable, *(["-I"] if harness == "codex" else []),
        "-m", "kestrel.integrations.command_hooks",
        "--harness", harness, "--project", str(manifest),
        "--handoff-sha256", digest,
        *(["--mode", "advisory"] if advisory else []),
        *(["--approval", str(approval)] if approval is not None else []),
    ])
    return _sealed_group(
        {"hooks": [{"type": "command", "command": command, "timeout": 30}]},
        _CODEX_EXPECT_MARKER if expect else _HANDOFF_MARKERS[harness],
    )


def _remove_hook(hooks: dict, owned: tuple[str, int]) -> None:
    event, index = owned
    hooks[event].pop(index)
    if not hooks[event]:
        del hooks[event]


def _hook_settings(
    harness: str, action: str, manifest: Path, *, apply: bool = False, advisory: bool = False,
    draft_protocol: bool = False, approval: Path | None = None,
    proposal_reviews: Path | None = None, handoff: bool = False, handoff_advisory: bool = False,
) -> None:
    spec = _HOOK_HARNESSES[harness]
    target = manifest.parent / spec.settings
    before, settings = _read_settings(target)
    hooks = settings.get(spec.settings_key, {})
    if not isinstance(hooks, dict):
        raise ValueError(f"Expected a {spec.label} settings object with a hook list at {target}.")
    owned = _managed_hook(hooks, target, spec.marker)
    handoff_marker = _HANDOFF_MARKERS.get(harness)
    owned_handoff = _managed_hook(hooks, target, handoff_marker) if handoff_marker else None
    owned_expect = (
        _managed_hook(hooks, target, _CODEX_EXPECT_MARKER) if harness == "codex" else None
    )
    if owned_handoff and owned_handoff[0] != "Stop":
        raise ValueError(f"Managed {spec.label} handoff hook is outside Stop at {target}.")
    if owned_expect and owned_expect[0] != "UserPromptSubmit":
        raise ValueError(f"Managed {spec.label} handoff registration is misplaced at {target}.")
    current_handoff = hooks["Stop"][owned_handoff[1]] if owned_handoff else None
    current_expect = hooks["UserPromptSubmit"][owned_expect[1]] if owned_expect else None
    current = hooks[owned[0]][owned[1]] if owned else None
    if harness == "antigravity" and current is None and spec.settings_key in settings:
        raise ValueError(f"Existing Antigravity hook definition at {target}.")
    if proposal_reviews and current:
        command = current["hooks"][0]["command"].rpartition(spec.marker)[0]
        if "--proposal-reviews" not in shlex.split(command):
            raise ValueError(f"Existing Kestrel hook at {target}. Use a fresh proposal workspace.")
    event = "SessionStart" if draft_protocol else spec.event
    if not isinstance(hooks.get(event, []), list):
        raise ValueError(f"Expected a {spec.label} hook list for {event} at {target}.")
    if current and owned[0] == spec.event and not draft_protocol and approval is None:
        # Keep an existing approval binding unless the operator supplies a new one.
        command, _, _ = current["hooks"][0]["command"].rpartition(spec.marker)
        arguments = shlex.split(command)
        if len(arguments) >= 2 and arguments[-2] == "--approval":
            approval = Path(arguments[-1])
    if approval is not None and action != "remove" and not (
        action == "status" and harness == "codex" and owned_handoff
    ):
        from kestrel.verification.run import check_approval, external_path, project_version

        approval = external_path(approval, manifest)
        _, version = project_version(manifest)
        check_approval(approval, manifest, version)
    desired = _hook_group(
        harness, manifest, advisory=advisory, draft_protocol=draft_protocol, approval=approval,
        proposal_reviews=proposal_reviews,
    )
    unchanged = bool(owned and owned[0] == event and current == desired)
    desired_handoff, desired_expect = current_handoff, current_expect
    if action == "init" and not draft_protocol and (
        handoff or (owned_handoff and harness == "claude-code")
    ):
        lifecycle_events = ("Stop", "UserPromptSubmit") if harness == "codex" else ("Stop",)
        for lifecycle_event in lifecycle_events:
            if not isinstance(hooks.get(lifecycle_event, []), list):
                raise ValueError(
                    f"Expected a {spec.label} hook list for {lifecycle_event} at {target}."
                )
        data = manifest.read_bytes()
        desired_handoff = _handoff_group(
            harness, manifest, approval, advisory=handoff_advisory, data=data,
        )
        if harness == "codex":
            desired_expect = _pinned_handoff_group(
                harness, manifest, hashlib.sha256(data).hexdigest(), approval, expect=True,
            )
    elif draft_protocol:
        desired_handoff = None
    if action == "status":
        if current is None:
            state = "not installed"
        elif owned[0] == "SessionStart" and current == _hook_group(
            harness, manifest, draft_protocol=True
        ):
            state = "up to date (protocol drafting at session start)"
        elif unchanged:
            state = "up to date (record-only live audit)"
        elif current == _hook_group(harness, manifest, advisory=True, approval=approval):
            state = "up to date (model-facing advice enabled)"
        else:
            state = "update available; existing hook may send advice until updated and restarted"
        typer.echo(f"{spec.label} hook: {state} ({target})")
        if owned_handoff or owned_expect or harness == "codex":
            handoff_state = "disabled"
            if current_handoff:
                command = current_handoff["hooks"][0]["command"].rpartition(handoff_marker)[0]
                args = shlex.split(command)
                pin = args[args.index("--handoff-sha256") + 1]
                approved = (
                    Path(args[args.index("--approval") + 1]) if "--approval" in args else None
                )
                try:
                    expected = _handoff_group(
                        harness, manifest, approved, advisory="--mode" in args,
                    )
                    paired = harness != "codex" or current_expect == _pinned_handoff_group(
                        harness, manifest, pin, approved, expect=True,
                    )
                    if approved is not None:
                        from kestrel.verification.run import check_approval, project_version

                        _, version = project_version(manifest)
                        check_approval(approved, manifest, version)
                    handoff_state = (
                        "up to date" if expected == current_handoff and paired
                        else "verification incomplete. Review and reapply the handoff setup"
                    )
                except (OSError, ValueError):
                    handoff_state = (
                        "verification incomplete. Review the pinned or approved manifest"
                    )
                if "--mode" in args:
                    handoff_state += " (model-facing advice enabled)"
            elif current_expect:
                handoff_state = "verification incomplete. The Stop hook is missing"
            typer.echo(f"{spec.label} handoff audit: {handoff_state} ({target})")
        return
    if action == "remove" and not any((owned, owned_handoff, owned_expect)):
        typer.echo(f"{spec.label} hook is not installed: {target}")
        return
    if action == "init" and unchanged and (current_handoff, current_expect) == (
        desired_handoff, desired_expect
    ):
        typer.echo(f"{spec.label} hook is up to date: {target}")
        return
    if owned and (action == "remove" or owned[0] != event):
        _remove_hook(hooks, owned)
    if owned_handoff and (action == "remove" or desired_handoff is None):
        _remove_hook(hooks, owned_handoff)
    if owned_expect and action == "remove":
        _remove_hook(hooks, owned_expect)
    if action == "remove":
        if not hooks:
            settings.pop(spec.settings_key, None)
        verb = "Remove"
    else:
        verb = "Update" if owned else "Install"
        if owned and owned[0] == event:
            hooks[event][owned[1]] = desired
        else:
            hooks.setdefault(event, []).append(desired)
        if desired_handoff is not None:
            if owned_handoff:
                hooks["Stop"][owned_handoff[1]] = desired_handoff
            else:
                hooks.setdefault("Stop", []).append(desired_handoff)
            typer.echo(f"Authorize {spec.label} handoff audits for {manifest}.")
        if desired_expect is not None:
            if owned_expect:
                hooks["UserPromptSubmit"][owned_expect[1]] = desired_expect
            else:
                hooks.setdefault("UserPromptSubmit", []).append(desired_expect)
        settings[spec.settings_key] = hooks
        if draft_protocol:
            typer.echo(f"Request a protocol draft at Claude Code startup in {manifest.parent}.")
        else:
            mode = (
                "model-facing advice enabled" if advisory else "record-only; no model-facing advice"
            )
            typer.echo(f"Authorize live audits for {manifest} ({mode}).")
    typer.echo(f"{verb} the {spec.label} hook at {target}.")
    if not apply:
        typer.echo("Preview only. Repeat with --apply to authorize this change.")
        return
    if action == "remove" and not settings:
        # An empty settings file has no effect, so removal leaves no Kestrel residue behind.
        if _read_regular(target) != before:
            raise ValueError(f"File changed during setup at {target}. Inspect it and retry.")
        target.unlink()
        with contextlib.suppress(OSError):  # Keep a settings directory that holds other files.
            target.parent.rmdir()
    else:
        _install(target, (json.dumps(settings, indent=2) + "\n").encode(), before)
    if harness == "codex" and action == "init" and desired_handoff:
        typer.echo(
            "Codex hooks installed. Start a fresh local session and review them "
            "in Codex's trust controls."
        )
        return
    typer.echo(
        f"{spec.label} hook {'removed' if action == 'remove' else 'installed'}. "
        + ("Start a fresh local session." if proposal_reviews else f"Restart {spec.label}.")
    )


_OPENCODE_PLUGIN = Path(__file__).resolve().parent / "integrations" / "opencode.ts"


def _opencode_settings(action: str, manifest: Path, *, apply: bool = False) -> None:
    """Manage the bundled plugin URI in opencode.json; other plugin entries stay unchanged."""
    target = manifest.parent / "opencode.json"
    before, settings = _read_settings(target)
    plugins = settings.get("plugin", [])
    if not isinstance(plugins, list):
        raise ValueError(f"Expected an OpenCode plugin list at {target}.")
    uri = _OPENCODE_PLUGIN.as_uri()
    installed = uri in plugins
    others = [
        entry for entry in plugins
        if isinstance(entry, str) and entry != uri
        and entry.endswith("kestrel/integrations/opencode.ts")
    ]
    if action == "status":
        typer.echo(f"OpenCode plugin: {'installed' if installed else 'not installed'} ({target})")
    for entry in others:
        typer.echo(f"Unmanaged Kestrel plugin entry left unchanged: {entry}")
    if action == "status":
        return
    if action == "remove" and not installed:
        typer.echo(f"OpenCode plugin is not installed: {target}")
        return
    if action == "init" and installed:
        typer.echo(f"OpenCode plugin is up to date: {target}")
    else:
        if action == "remove":
            settings["plugin"] = [entry for entry in plugins if entry != uri]
            if not settings["plugin"]:
                del settings["plugin"]
            verb = "Remove"
        else:
            settings["plugin"] = [*plugins, uri]
            typer.echo(f"Authorize live audits for {manifest} at OpenCode launch.")
            verb = "Install"
        typer.echo(f"{verb} the OpenCode plugin entry at {target}.")
        if not apply:
            typer.echo("Preview only. Repeat with --apply to authorize this change.")
            return
        _install(target, (json.dumps(settings, indent=2) + "\n").encode(), before)
        typer.echo(f"OpenCode plugin {'removed' if action == 'remove' else 'installed'}.")
    if action == "init":
        typer.echo(
            "Launch with "
            + shlex.join([f"KESTREL_PYTHON={sys.executable}", f"KESTREL_PROJECT={manifest}"])
            + " opencode"
        )


_ANTIGRAVITY_MARKER = " # kestrel-managed-antigravity-v1 sha256="
_ANTIGRAVITY_HANDOFF_MARKER = " # kestrel-managed-antigravity-handoff-v1 sha256="
_ANTIGRAVITY_KEY = "kestrel-verification"


def _sealed_handler(handler: dict, marker: str = _ANTIGRAVITY_MARKER) -> dict:
    digest = hashlib.sha256(json.dumps(handler, sort_keys=True).encode()).hexdigest()
    return {**handler, "command": handler["command"] + marker + digest}


def _antigravity_command(
    manifest: Path,
    event: str,
    *,
    advisory: bool = False,
    approval: Path | None = None,
    handoff_sha256: str | None = None,
) -> str:
    return shlex.join(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.antigravity_session",
            "--project",
            str(manifest),
            "--event",
            event,
            *(["--advisory"] if advisory else []),
            *(["--approval", str(approval)] if approval is not None else []),
            *(["--handoff-sha256", handoff_sha256] if handoff_sha256 is not None else []),
        ]
    )


def _antigravity_definition(
    manifest: Path,
    *,
    advisory: bool = False,
    approval: Path | None = None,
    handoff_sha256: str | None = None,
) -> dict:
    post_group = _sealed_group(
        {
            "matcher": "write_file|edit_file",
            "hooks": [
                {
                    "type": "command",
                    "command": _antigravity_command(
                        manifest, "post-tool", advisory=advisory, approval=approval
                    ),
                    "timeout": 15,
                }
            ],
        },
        _ANTIGRAVITY_MARKER,
    )
    definition: dict = {"PostToolUse": [post_group]}
    if advisory or handoff_sha256 is not None:
        definition["PreInvocation"] = [
            _sealed_handler(
                {
                    "type": "command",
                    "command": _antigravity_command(
                        manifest,
                        "pre-invocation",
                        advisory=advisory,
                        approval=approval,
                        handoff_sha256=handoff_sha256,
                    ),
                    "timeout": 15,
                },
                _ANTIGRAVITY_MARKER,
            )
        ]
    if handoff_sha256 is not None:
        definition["Stop"] = [
            _sealed_handler(
                {
                    "type": "command",
                    "command": _antigravity_command(
                        manifest,
                        "stop",
                        advisory=advisory,
                        approval=approval,
                        handoff_sha256=handoff_sha256,
                    ),
                    "timeout": 30,
                },
                _ANTIGRAVITY_HANDOFF_MARKER,
            )
        ]
    return definition


def _verify_sealed_flat_handler(handlers: object, target: Path, marker: str) -> list[str]:
    if not isinstance(handlers, list) or len(handlers) != 1 or not isinstance(handlers[0], dict):
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    handler = handlers[0]
    cmd = handler.get("command")
    if not isinstance(cmd, str) or marker not in cmd:
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    original, _, _ = cmd.rpartition(marker)
    if handler != _sealed_handler({**handler, "command": original}, marker):
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    return shlex.split(original)


def _verify_antigravity_entry(entry: object, target: Path) -> tuple[Path | None, bool]:
    if not isinstance(entry, dict):
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    unknown_keys = set(entry) - {"PostToolUse", "PreInvocation", "Stop"}
    if unknown_keys or "PostToolUse" not in entry:
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    post = entry["PostToolUse"]
    if not isinstance(post, list) or len(post) != 1 or not isinstance(post[0], dict):
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    owned_post = _managed_hook({"PostToolUse": post}, target, _ANTIGRAVITY_MARKER)
    if owned_post != ("PostToolUse", 0):
        raise ValueError(f"Modified or unmanaged Antigravity hook at {target}.")
    command = post[0]["hooks"][0]["command"].rpartition(_ANTIGRAVITY_MARKER)[0]
    arguments = shlex.split(command)
    approval = None
    if "--approval" in arguments:
        idx = arguments.index("--approval")
        if idx + 1 < len(arguments):
            approval = Path(arguments[idx + 1])
    if "PreInvocation" in entry:
        _verify_sealed_flat_handler(entry["PreInvocation"], target, _ANTIGRAVITY_MARKER)
    has_handoff = False
    if "Stop" in entry:
        _verify_sealed_flat_handler(entry["Stop"], target, _ANTIGRAVITY_HANDOFF_MARKER)
        has_handoff = True
    return approval, has_handoff


def _antigravity_settings(
    action: str,
    manifest: Path,
    *,
    apply: bool = False,
    advisory: bool = False,
    approval: Path | None = None,
    handoff: bool = False,
) -> None:
    target = manifest.parent / ".agents/hooks.json"
    before, settings = _read_settings(target)
    current = settings.get(_ANTIGRAVITY_KEY)
    existing_approval, has_handoff = (
        _verify_antigravity_entry(current, target) if current is not None else (None, False)
    )
    if current is not None and approval is None:
        approval = existing_approval
    if approval is not None and action != "remove":
        from kestrel.verification.run import check_approval, external_path, project_version

        approval = external_path(approval, manifest)
        _, version = project_version(manifest)
        check_approval(approval, manifest, version)
    effective_handoff = handoff or has_handoff
    handoff_sha256: str | None = None
    if action != "remove" and effective_handoff:
        if action == "status":
            try:
                handoff_sha256 = hashlib.sha256(_validate_handoff_manifest(manifest)).hexdigest()
            except (OSError, ValueError):
                handoff_sha256 = None
        else:
            handoff_sha256 = hashlib.sha256(_validate_handoff_manifest(manifest)).hexdigest()
    desired = _antigravity_definition(
        manifest, advisory=advisory, approval=approval, handoff_sha256=handoff_sha256
    )
    unchanged = current == desired
    if action == "status":
        record_def = _antigravity_definition(
            manifest,
            advisory=False,
            approval=approval,
            handoff_sha256=handoff_sha256 if has_handoff else None,
        )
        advisory_def = _antigravity_definition(
            manifest,
            advisory=True,
            approval=approval,
            handoff_sha256=handoff_sha256 if has_handoff else None,
        )
        if current is None:
            state = "not installed"
        elif current == record_def:
            state = "up to date (record-only live audit)"
        elif current == advisory_def:
            state = "up to date (model-facing advice enabled)"
        elif current["PostToolUse"] == record_def["PostToolUse"]:
            state = "up to date (record-only live audit)"
        elif current["PostToolUse"] == advisory_def["PostToolUse"]:
            state = "up to date (model-facing advice enabled)"
        else:
            state = "update available; existing hook may send advice until updated and restarted"
        typer.echo(f"Antigravity hook: {state} ({target})")
        if has_handoff:
            handoff_up_to_date = handoff_sha256 is not None and current in (
                record_def,
                advisory_def,
            )
            handoff_state = "up to date" if handoff_up_to_date else "update available"
            typer.echo(f"Antigravity handoff audit: {handoff_state} ({target})")
        return
    if action == "remove" and current is None:
        typer.echo(f"Antigravity hook is not installed: {target}")
        return
    if action == "init" and unchanged:
        typer.echo(f"Antigravity hook is up to date: {target}")
        return
    if action == "remove":
        settings.pop(_ANTIGRAVITY_KEY, None)
        verb = "Remove"
    else:
        verb = "Update" if current is not None else "Install"
        settings[_ANTIGRAVITY_KEY] = desired
        if effective_handoff:
            typer.echo(f"Authorize Antigravity handoff audits for {manifest}.")
        mode = (
            "model-facing advice enabled" if advisory else "record-only; no model-facing advice"
        )
        typer.echo(f"Authorize live audits for {manifest} ({mode}).")
    typer.echo(f"{verb} the Antigravity hook at {target}.")
    if not apply:
        typer.echo("Preview only. Repeat with --apply to authorize this change.")
        return
    _install(target, (json.dumps(settings, indent=2) + "\n").encode(), before)
    typer.echo(
        f"Antigravity hook {'removed' if action == 'remove' else 'installed'}. "
        "Trust the workspace and start a fresh Antigravity session."
    )


_HARNESS_LABELS = {
    Agent.claude: "Claude Code", Agent.codex: "Codex", Agent.gemini: "Gemini CLI",
    Agent.opencode: "OpenCode", Agent.antigravity: "Antigravity",
}
_EXECUTABLES = {
    Agent.claude: "claude", Agent.codex: "codex", Agent.gemini: "gemini",
    Agent.opencode: "opencode", Agent.antigravity: "agy",
}


def _find_executable(agent: Agent) -> str | None:
    found = shutil.which(_EXECUTABLES[agent])
    if found or agent != Agent.antigravity:
        return found
    if sys.platform == "darwin":
        for candidate in (
            Path("/Applications/Antigravity.app"),
            Path.home() / "Applications" / "Antigravity.app",
        ):
            if candidate.exists():
                return str(candidate)
    return None


def _manage_project_adapter(agent: Agent, action: str, manifest: Path, **options) -> None:
    if agent == Agent.opencode:
        _opencode_settings(action, manifest, apply=options.get("apply", False))
    elif agent == Agent.antigravity:
        _antigravity_settings(
            action,
            manifest,
            apply=options.get("apply", False),
            advisory=options.get("advisory", False),
            approval=options.get("approval"),
            handoff=options.get("handoff", False),
        )
    else:
        _hook_settings(agent.value, action, manifest, **options)


@app.command()
def init(
    agent: AgentOption = Agent.pi,
    apply: ApplyOption = False,
    project: Annotated[
        bool, typer.Option(help="Approve the nearest manifest for instrumentation.")
    ] = False,
    advisory: Annotated[
        bool,
        typer.Option(help="Enable model-facing advice in a Claude Code, Codex, or Gemini hook."),
    ] = False,
    draft_protocol: Annotated[
        bool, typer.Option(help="Ask Claude Code to draft a protocol before starting research.")
    ] = False,
    commit_trailers: TrailersOption = False,
    handoff: Annotated[
        bool,
        typer.Option(
            help="Audit declared outputs when a Claude Code, Codex, or Antigravity turn ends."
        ),
    ] = False,
    handoff_advisory: Annotated[
        bool, typer.Option(help="Allow Codex to continue once with advice after a handoff finding.")
    ] = False,
    approval: Annotated[
        Path | None, typer.Option(help="Require a matching external approval for live audits.")
    ] = None,
) -> None:
    """Preview or install the selected agent's adapter."""
    if handoff and (
        agent not in {Agent.claude, Agent.codex, Agent.antigravity}
        or not project
        or draft_protocol
        or commit_trailers
    ):
        _abort(
            ValueError("--handoff requires Claude Code, Codex, or Antigravity project auditing.")
        )
    if handoff_advisory and (agent != Agent.codex or not handoff):
        _abort(ValueError("--handoff-advisory requires Codex and --handoff."))
    if approval is not None and (
        agent not in {Agent.claude, Agent.codex, Agent.antigravity} or not project or draft_protocol
    ):
        _abort(
            ValueError(
                "--approval requires --project and a Claude Code, Codex, or Antigravity audit."
            )
        )
    if commit_trailers:
        if project or advisory or draft_protocol:
            _abort(ValueError("--commit-trailers is a separate repository setup step."))
        _commit_trailers("install", apply=apply)
        return
    if draft_protocol and (agent != Agent.claude or project or advisory):
        _abort(ValueError("--draft-protocol is a separate Claude Code setup mode."))
    if advisory and agent == Agent.pi:
        _abort(ValueError("Use Pi's --kestrel-advisory launch flag for model-facing advice."))
    if advisory and agent == Agent.opencode:
        _abort(ValueError("Launch OpenCode with KESTREL_ADVISORY=1 for model-facing advice."))
    if agent == Agent.gemini and not advisory:
        _abort(ValueError("Gemini CLI live recording requires --advisory; see docs/usage.md."))
    if agent != Agent.pi:
        label = _HARNESS_LABELS[agent]
        try:
            manifest = (
                Path.cwd().resolve() / PROJECT_MANIFEST
                if draft_protocol
                else discover_project(Path.cwd())
            )
            if (not project and not draft_protocol) or manifest is None or manifest.is_symlink():
                raise ValueError(
                    f"{label} setup requires --project and a regular kestrel.verify.json."
                )
            if not _find_executable(agent):
                raise ValueError(f"{label} was not found on PATH.")
            _manage_project_adapter(
                agent, "init", manifest, apply=apply, advisory=advisory,
                draft_protocol=draft_protocol, approval=approval,
                **({"handoff": True, "handoff_advisory": handoff_advisory} if handoff else {}),
            )
            if agent == Agent.gemini:
                typer.echo("Launch the local CLI with KESTREL_GEMINI_LOCAL=1 gemini.")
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
def status(agent: AgentOption = Agent.pi, commit_trailers: TrailersOption = False) -> None:
    """Report adapter installation, executable paths, and the nearest verification manifest."""
    if commit_trailers:
        _commit_trailers("status")
        return
    if agent != Agent.pi:
        label = _HARNESS_LABELS[agent]
        executable = _find_executable(agent)
        typer.echo(f"{label} executable: {executable or 'not found on PATH'}")
        try:
            manifest = discover_project(Path.cwd())
            typer.echo(f"Verification manifest: {manifest or 'none found'}")
            _manage_project_adapter(
                agent, "status", manifest or Path.cwd().resolve() / PROJECT_MANIFEST
            )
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
def uninstall(
    agent: AgentOption = Agent.pi,
    apply: ApplyOption = False,
    commit_trailers: TrailersOption = False,
) -> None:
    """Preview or remove the unmodified managed adapter."""
    if commit_trailers:
        _commit_trailers("remove", apply=apply)
        return
    try:
        if agent != Agent.pi:
            manifest = discover_project(Path.cwd())
            _manage_project_adapter(
                agent, "remove", manifest or Path.cwd() / PROJECT_MANIFEST, apply=apply
            )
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
