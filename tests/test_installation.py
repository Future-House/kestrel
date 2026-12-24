import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel import installation


@pytest.fixture
def pi(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / ("pi.exe" if os.name == "nt" else "pi")
    executable.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    root = home / ".pi" / "agent"
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    monkeypatch.delenv("PI_CODING_AGENT_SESSION_DIR", raising=False)
    return root


def invoke(*args, code=0):
    result = CliRunner().invoke(installation.app, list(args))
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def test_preview_install_repeat_status_and_remove(pi):
    settings = pi / "settings.json"
    existing = pi / "extensions" / "existing.ts"
    existing.parent.mkdir(parents=True)
    settings.write_bytes(b'{"extensions":["./other.ts"],"theme":"dark"}\n')
    existing.write_text("export default function () {}\n")
    initial = {path: path.read_bytes() for path in pi.rglob("*") if path.is_file()}

    assert "Preview only" in invoke("init", "--agent", "pi")
    assert set(p for p in pi.rglob("*") if p.is_file()) == set(initial)
    assert "not installed" in invoke("status")
    assert "installed" in invoke("init", "--apply")
    target = pi / "extensions" / "futurehouse-kestrel.ts"
    installed = target.read_bytes()
    assert installed.endswith(installation._PI_EXTENSION.read_bytes())
    before = target.stat().st_mtime_ns
    assert "up to date" in invoke("status")
    assert "up to date" in invoke("init", "--apply")
    assert target.stat().st_mtime_ns == before

    assert "Preview only" in invoke("uninstall")
    assert target.read_bytes() == installed
    assert "removed" in invoke("uninstall", "--apply")
    assert "not installed" in invoke("uninstall", "--apply")
    assert {path: path.read_bytes() for path in pi.rglob("*") if path.is_file()} == initial


def test_missing_pi_and_custom_agent_directory(pi, tmp_path, monkeypatch):
    custom = tmp_path / "Pi config"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(custom))
    output = invoke("status")
    assert str(custom / "extensions") in output
    assert str(custom / "sessions") in output
    invoke("init", "--apply")
    assert custom.is_dir()
    assert not pi.exists()
    monkeypatch.setenv("PATH", str(tmp_path / "not-on-path"))
    assert "not found on PATH" in invoke("status")
    assert "Pi was not found" in invoke("init", "--apply", code=1)
    assert "removed" in invoke("uninstall", "--apply")
    assert "Invalid value" in invoke("init", "--agent", "claude", code=2)


def test_claude_local_settings_lifecycle(pi, tmp_path, monkeypatch):
    executable = Path(os.environ["PATH"]) / "claude"
    executable.touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "kestrel.verify.json").touch()
    local = tmp_path / ".claude" / "settings.local.json"
    local.parent.mkdir()
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo fixture"}]}
    initial = {"permissions": {"allow": ["Read"]}, "hooks": {"PostToolUse": [other]}}
    local.write_text(json.dumps(initial))
    before = local.read_bytes()
    agent = ("--agent", "claude-code")
    assert "requires --project" in invoke("init", *agent, "--apply", code=1)
    assert "Preview only" in invoke("init", *agent, "--project")
    assert local.read_bytes() == before

    def fail(*_):
        raise PermissionError("simulated settings replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail)
        assert "simulated settings replace failure" in invoke(
            "init", *agent, "--project", "--apply", code=1
        )
    assert local.read_bytes() == before and list(local.parent.iterdir()) == [local]
    assert "installed" in invoke("init", *agent, "--project", "--apply")
    assert "up to date" in invoke("status", *agent)
    installed = local.read_bytes()
    legacy = json.loads(installed)
    groups = legacy["hooks"]["PostToolUse"]
    command, _, _ = groups[-1]["hooks"][0]["command"].rpartition(installation._CLAUDE_MARKER)
    groups[-1]["hooks"][0]["command"] = command.removesuffix(" --mode record")
    groups[-1] = installation._sealed_group(groups[-1])
    local.write_text(json.dumps(legacy))
    legacy_bytes = local.read_bytes()
    assert "may send advice" in invoke("status", *agent)
    assert "Preview only" in invoke("init", *agent, "--project")
    assert local.read_bytes() == legacy_bytes
    invoke("init", *agent, "--project", "--apply")
    assert local.read_bytes() == installed
    mtime = local.stat().st_mtime_ns
    assert "up to date" in invoke("init", *agent, "--project", "--apply")
    assert local.stat().st_mtime_ns == mtime
    monkeypatch.setattr(installation.sys, "executable", str(tmp_path / "new Python"))
    assert "update available" in invoke("status", *agent)
    assert "Update" in invoke("init", *agent, "--project")
    assert local.read_bytes() == installed
    invoke("init", *agent, "--project", "--apply")
    current = json.loads(local.read_bytes())
    assert len(current["hooks"]["PostToolUse"]) == 2
    current["permissions"]["deny"] = ["WebSearch"]
    local.write_text(json.dumps(current))
    assert "Preview only" in invoke("uninstall", *agent)
    invoke("uninstall", *agent, "--apply")
    initial["permissions"]["deny"] = ["WebSearch"]
    assert json.loads(local.read_bytes()) == initial
    assert "not installed" in invoke("uninstall", *agent, "--apply")

    invoke("init", *agent, "--project", "--advisory", "--apply")
    assert "model-facing advice enabled" in invoke("status", *agent)
    invoke("init", *agent, "--project", "--apply")
    assert "record-only live audit" in invoke("status", *agent)
    modified = json.loads(local.read_bytes())
    modified["hooks"]["PostToolUse"][-1]["hooks"][0]["timeout"] = 10
    local.write_text(json.dumps(modified))
    before = local.read_bytes()
    assert "Modified" in invoke("uninstall", *agent, "--apply", code=1)
    assert local.read_bytes() == before


def test_antigravity_workspace_hooks_lifecycle_reinstall_and_uninstall(pi, tmp_path, monkeypatch):
    executable = Path(os.environ["PATH"]) / "agy"
    executable.touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "kestrel.verify.json").touch()
    hooks_file = tmp_path / ".agents" / "hooks.json"
    hooks_file.parent.mkdir()
    existing = {
        "user-linter": {
            "PostToolUse": [
                {"matcher": "run_command", "hooks": [{"type": "command", "command": "echo lint"}]}
            ]
        }
    }
    hooks_file.write_text(json.dumps(existing))
    before = hooks_file.read_bytes()
    agent = ("--agent", "antigravity")

    assert "requires --project" in invoke("init", *agent, "--apply", code=1)
    assert "Preview only" in invoke("init", *agent, "--project")
    assert hooks_file.read_bytes() == before
    assert "not installed" in invoke("status", *agent)

    # Install record-only (PostToolUse only, no PreInvocation).
    assert "installed" in invoke("init", *agent, "--project", "--apply")
    assert "up to date (record-only live audit)" in invoke("status", *agent)
    installed = json.loads(hooks_file.read_text())
    assert installed["user-linter"] == existing["user-linter"]
    assert set(installed["kestrel-verification"]) == {"PostToolUse"}
    mtime = hooks_file.stat().st_mtime_ns
    assert "up to date" in invoke("init", *agent, "--project", "--apply")
    assert hooks_file.stat().st_mtime_ns == mtime

    # Upgrade to advisory (adds flat PreInvocation handler list per Antigravity hooks.json spec).
    assert "installed" in invoke("init", *agent, "--project", "--advisory", "--apply")
    assert "model-facing advice enabled" in invoke("status", *agent)
    advisory_cfg = json.loads(hooks_file.read_text())
    pre = advisory_cfg["kestrel-verification"]["PreInvocation"]
    assert isinstance(pre, list) and len(pre) == 1 and "matcher" not in pre[0]
    assert pre[0]["type"] == "command"

    # Reinstall back to record-only removes PreInvocation.
    assert "installed" in invoke("init", *agent, "--project", "--apply")
    assert "record-only live audit" in invoke("status", *agent)
    assert "PreInvocation" not in json.loads(hooks_file.read_text())["kestrel-verification"]

    # Uninstall preview + apply preserves unrelated hooks.
    assert "Preview only" in invoke("uninstall", *agent)
    assert "kestrel-verification" in json.loads(hooks_file.read_text())
    assert "removed" in invoke("uninstall", *agent, "--apply")
    assert json.loads(hooks_file.read_text()) == existing
    assert "not installed" in invoke("uninstall", *agent, "--apply")

    # Reinstall after uninstall succeeds cleanly.
    assert "installed" in invoke("init", *agent, "--project", "--apply")
    assert "up to date (record-only live audit)" in invoke("status", *agent)

    # Modified hook is refused and preserved untouched.
    tampered = json.loads(hooks_file.read_text())
    tampered["kestrel-verification"]["PostToolUse"][0]["hooks"][0]["timeout"] = 99
    hooks_file.write_text(json.dumps(tampered))
    tampered_bytes = hooks_file.read_bytes()
    assert "Modified" in invoke("uninstall", *agent, "--apply", code=1)
    assert hooks_file.read_bytes() == tampered_bytes


@pytest.mark.parametrize("owned_first", [False, True])
def test_conflict_including_subsequent_edits_is_preserved(pi, owned_first):
    target = pi / "extensions" / "futurehouse-kestrel.ts"
    if owned_first:
        invoke("init", "--apply")
        edited = target.read_bytes() + b"// a user edit\n"
    else:
        target.parent.mkdir(parents=True)
        edited = b"user-owned configuration"
    target.write_bytes(edited)
    for args in (("init", "--apply"), ("status",), ("uninstall", "--apply")):
        assert "Unmanaged or modified" in invoke(*args, code=1)
        assert target.read_bytes() == edited


def test_symlink_is_not_adopted(pi, tmp_path):
    invoke("init", "--apply")
    target = pi / "extensions" / "futurehouse-kestrel.ts"
    moved = target.rename(tmp_path / "moved.ts")
    target.symlink_to(moved)
    assert "non-regular" in invoke("uninstall", "--apply", code=1)
    assert target.is_symlink() and moved.is_file()


def test_failed_first_install_leaves_unrelated_configuration_intact(pi, monkeypatch):
    pi.mkdir(parents=True)
    settings = pi / "settings.json"
    settings.write_bytes(b"{malformed agent settings")

    def fail(*_):
        raise PermissionError("simulated publish failure")

    with monkeypatch.context() as patch:
        patch.setattr(installation.os, "link", fail)
        assert "simulated publish failure" in invoke("init", "--apply", code=1)
    assert list((pi / "extensions").iterdir()) == []
    invoke("init", "--apply")
    assert settings.read_bytes() == b"{malformed agent settings"


def test_upgrade_preserves_previous_installation_on_failure(pi, tmp_path, monkeypatch):
    invoke("init", "--apply")
    target = pi / "extensions" / "futurehouse-kestrel.ts"
    first = target.read_bytes()
    new_bundle = tmp_path / "pi.ts"
    new_bundle.write_bytes(b"export default function () {}\n")
    monkeypatch.setattr(installation, "_PI_EXTENSION", new_bundle)
    assert "differs from bundled version" in invoke("status")
    assert "Update" in invoke("init")
    assert target.read_bytes() == first

    def fail(*_):
        raise PermissionError("simulated replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail)
        assert "simulated replace failure" in invoke("init", "--apply", code=1)
    assert list(target.parent.iterdir()) == [target]
    assert target.read_bytes() == first
    invoke("init", "--apply")
    assert target.read_bytes().endswith(new_bundle.read_bytes())
    assert "up to date" in invoke("status")


def test_pi_upgrade_warns_and_preserves_project_approval(pi, tmp_path, monkeypatch):
    manifest = tmp_path / "kestrel.verify.json"
    manifest.touch()
    monkeypatch.chdir(tmp_path)
    target = pi / "extensions" / "futurehouse-kestrel.ts"
    target.parent.mkdir(parents=True)
    old_body = f"const kestrelApprovedProjects = {json.dumps([str(manifest)])};\n".encode()
    target.write_bytes(installation._managed_extension(old_body + b"// old advisory bundle\n"))
    before = target.read_bytes()
    assert "may send advice" in invoke("status")
    assert "Preview only" in invoke("init")
    assert target.read_bytes() == before
    invoke("init", "--apply")
    assert "up to date" in invoke("status")
    assert "Project instrumentation approval: approved" in invoke("status")
    assert target.read_bytes() != before


def test_project_discovery_prefers_closest_manifest_without_crossing_git_boundary(
    pi, tmp_path, monkeypatch
):
    manifest_name = "kestrel.verify.json"
    standalone = tmp_path / "study"
    nested = standalone / "notes" / "figures"
    nested.mkdir(parents=True)
    assert installation.discover_project(nested) is None
    outer_manifest = standalone / manifest_name
    outer_manifest.touch()
    assert installation.discover_project(nested) == outer_manifest
    inner_manifest = nested.parent / manifest_name
    inner_manifest.touch()
    monkeypatch.chdir(nested)
    assert str(inner_manifest) in invoke("status")

    worktree = nested / "worktree"
    child = worktree / "src"
    child.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: /external/.git/worktrees/research\n")
    assert installation.discover_project(child) is None
    worktree_manifest = worktree / manifest_name
    worktree_manifest.touch()
    assert installation.discover_project(child) == worktree_manifest

    repository = nested / "repo"
    (repository / ".git").mkdir(parents=True)
    assert installation.discover_project(repository) is None
    home = pi.parents[1]
    child = home / "nested"
    child.mkdir()
    (home.parent / manifest_name).touch()
    assert installation.discover_project(child) is None


@pytest.mark.skipif(not os.environ.get("KESTREL_TEST_PI"), reason="requires opt-in and Pi 1.8")
def test_pi_auto_discovers_and_unloads_managed_extension(tmp_path, monkeypatch):
    executable = shutil.which("pi")
    assert executable, "Install Pi before enabling KESTREL_TEST_PI"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    monkeypatch.chdir(tmp_path)

    def help_text():
        return subprocess.run(
            [executable, "--offline", "--help"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout

    assert "--kestrel-project" not in help_text()
    invoke("init", "--apply")
    assert "--kestrel-project" in help_text()
    invoke("uninstall", "--apply")
    assert "--kestrel-project" not in help_text()


def test_claude_uninstall_removes_only_what_the_install_created(pi, tmp_path, monkeypatch):
    (Path(os.environ["PATH"]) / "claude").touch(mode=0o755)
    study = tmp_path / "study"
    study.mkdir()
    monkeypatch.chdir(study)
    manifest = study / "kestrel.verify.json"
    manifest.touch()
    agent = ("--agent", "claude-code")
    local = study / ".claude" / "settings.local.json"
    for _ in range(2):  # A reinstall after removal behaves like the first install.
        invoke("init", *agent, "--project", "--apply")
        installed = local.read_bytes()
        invoke("init", *agent, "--project", "--apply")
        assert local.read_bytes() == installed
        assert "Preview only" in invoke("uninstall", *agent)
        assert local.read_bytes() == installed
        invoke("uninstall", *agent, "--apply")
        assert list(study.iterdir()) == [manifest]

    invoke("init", *agent, "--project", "--apply")
    shared = local.with_name("settings.json")
    shared.write_text("{}")
    invoke("uninstall", *agent, "--apply")
    assert not local.exists() and shared.read_text() == "{}"

    rule = {"permissions": {"allow": ["Edit(/confirmation.json)"]}}
    local.write_text(json.dumps(rule))
    invoke("init", *agent, "--project", "--apply")
    assert json.loads(local.read_bytes())["permissions"] == rule["permissions"]
    invoke("uninstall", *agent, "--apply")
    assert json.loads(local.read_bytes()) == rule


def test_claude_startup_draft_and_live_audit_are_separate_modes(pi, tmp_path, monkeypatch):
    from kestrel.integrations.command_hooks import protocol_draft_hook

    (Path(os.environ["PATH"]) / "claude").touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    manifest = tmp_path / "kestrel.verify.json"
    local = tmp_path / ".claude" / "settings.local.json"
    local.parent.mkdir()
    user_hook = {"matcher": "startup", "hooks": [{"type": "command", "command": "echo user"}]}
    local.write_text(json.dumps({"hooks": {"SessionStart": [user_hook]}}))
    agent = ("--agent", "claude-code")

    invoke("init", *agent, "--draft-protocol", "--apply")
    hooks = json.loads(local.read_bytes())["hooks"]
    assert hooks["SessionStart"][0] == user_hook and "PostToolUse" not in hooks
    assert "--draft-protocol" in hooks["SessionStart"][1]["hooks"][0]["command"]
    assert "protocol drafting" in invoke("status", *agent)

    event = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(tmp_path)}
    result = protocol_draft_hook(json.dumps(event).encode(), manifest)
    assert result["kestrel.protocol_start/v1"] == "draft_requested"
    assert "ask the scientist to approve" in result["hookSpecificOutput"]["additionalContext"]
    assert not manifest.exists()
    assert protocol_draft_hook(json.dumps({**event, "cwd": "/outside"}).encode(), manifest) == {}

    manifest.write_text("{}")
    assert protocol_draft_hook(json.dumps(event).encode(), manifest) == {}
    invoke("init", *agent, "--project", "--apply")
    hooks = json.loads(local.read_bytes())["hooks"]
    assert hooks["SessionStart"] == [user_hook] and len(hooks["PostToolUse"]) == 1
    invoke("uninstall", *agent, "--apply")
    assert json.loads(local.read_bytes())["hooks"] == {"SessionStart": [user_hook]}


def test_claude_audits_can_bind_a_headless_protocol_approval(pi, tmp_path, monkeypatch):
    from kestrel.integrations.command_hooks import feedback_hook
    from kestrel.verification.run import app as protocol_app
    from kestrel.verification.run import project_version

    (Path(os.environ["PATH"]) / "claude").touch(mode=0o755)
    study = tmp_path / "study"
    study.mkdir()
    monkeypatch.chdir(study)
    manifest = study / "kestrel.verify.json"
    manifest.write_text(json.dumps({
        "schema_version": "kestrel.verification_project/v1",
        "objective": "Verify a literal quote.",
        "protocol": {"id": "quote", "version": 1, "requirements": [{
            "id": "quote", "applies_to": "quote", "obligation": "Find the quote in the source.",
            "verifier": "exact_quote/v1", "level": "required",
        }]},
        "outputs": ["quote.json"],
        "subjects": [{"id": "quote", "kind": "quote", "evidence": {
            "citation": "quote.json", "source": "source.txt",
        }}],
    }))
    quote = study / "quote.json"
    quote.write_text('{"quote":"example"}')
    (study / "source.txt").write_text("An example.")
    approval = tmp_path / "approval.json"
    _, version = project_version(manifest)
    result = CliRunner().invoke(protocol_app, [
        "approve", str(approval), "--project", str(manifest),
        "--reviewed-digest", version.project_sha256, "--by", "Test operator",
    ])
    assert result.exit_code == 0, result.output
    agent = ("--agent", "claude-code")
    assert "installed" in invoke(
        "init", *agent, "--project", "--approval", str(approval), "--apply"
    )
    assert "installed" in invoke("init", *agent, "--project", "--advisory", "--apply")
    settings = json.loads((study / ".claude/settings.local.json").read_text())
    command = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    assert "--approval" in command and str(approval) in command and "--mode advisory" in command

    event = json.dumps({
        "hook_event_name": "PostToolUse", "session_id": "approved-trial", "tool_name": "Write",
        "cwd": str(study), "tool_input": {"file_path": str(quote)}, "tool_use_id": "write",
    }).encode()
    checked, _ = feedback_hook(event, manifest, harness="claude-code", approval=approval)
    assert checked.audit.findings[0].status == "passed"
    assert checked.audit.protocol_sha256 == version.protocol_sha256

    # Even equivalent JSON bytes need a fresh approval.
    manifest.write_text(manifest.read_text() + "\n")
    blocked, advice = feedback_hook(
        event, manifest, harness="claude-code", approval=approval, advisory=True
    )
    assert blocked.audit is None and blocked.monitor_reason == "protocol_approval_mismatch"
    assert "audit skipped" in advice["hookSpecificOutput"]["additionalContext"]
    assert "Protocol drift" in invoke("status", *agent, code=1)


@pytest.mark.parametrize(
    ("agent", "executable", "settings", "event", "flags"),
    [
        ("codex", "codex", ".codex/hooks.json", "PostToolUse", ()),
        ("gemini", "gemini", ".gemini/settings.json", "AfterTool", ("--advisory",)),
    ],
)
def test_hook_harness_lifecycle_preserves_other_hooks(
    pi, tmp_path, monkeypatch, agent, executable, settings, event, flags
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "kestrel.verify.json").touch()
    args = ("--agent", agent, "--project", *flags)
    assert "not found on PATH" in invoke("init", *args, code=1)
    (Path(os.environ["PATH"]) / executable).touch(mode=0o755)
    target = tmp_path / settings
    target.parent.mkdir()
    other = {"matcher": "^shell$", "hooks": [{"type": "command", "command": "echo fixture"}]}
    initial = {"theme": "dark", "hooks": {event: [other]}}
    target.write_text(json.dumps(initial))
    assert "not installed" in invoke("status", "--agent", agent)
    assert "Preview only" in invoke("init", *args)
    assert json.loads(target.read_bytes()) == initial
    assert "installed" in invoke("init", *args, "--apply")
    installed = target.read_bytes()
    groups = json.loads(installed)["hooks"][event]
    assert groups[0] == other and len(groups) == 2
    assert f"--harness {agent}" in groups[1]["hooks"][0]["command"]
    mode = "advice enabled" if flags else "record-only"
    assert mode in invoke("status", "--agent", agent)
    assert "up to date" in invoke("init", *args, "--apply")
    assert target.read_bytes() == installed

    invoke("uninstall", "--agent", agent, "--apply")
    assert json.loads(target.read_bytes()) == initial
    assert "not installed" in invoke("uninstall", "--agent", agent, "--apply")

    invoke("init", *args, "--apply")
    modified = json.loads(target.read_bytes())
    modified["hooks"][event][-1]["hooks"][0]["command"] += " --extra"
    target.write_text(json.dumps(modified))
    before = target.read_bytes()
    assert "Modified" in invoke("uninstall", "--agent", agent, "--apply", code=1)
    assert "Modified" in invoke("init", *args, "--apply", code=1)
    assert target.read_bytes() == before

    target.write_text('{"hooks": {} // comment\n}')
    assert "plain JSON" in invoke("init", *args, code=1)


def test_gemini_requires_advisory_and_opencode_rejects_it(pi, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "kestrel.verify.json").touch()
    assert "requires --advisory" in invoke("init", "--agent", "gemini", "--project", code=1)
    assert "KESTREL_ADVISORY" in invoke(
        "init", "--agent", "opencode", "--project", "--advisory", code=1
    )
    assert not (tmp_path / ".gemini").exists() and not (tmp_path / "opencode.json").exists()


def test_opencode_plugin_entry_lifecycle(pi, tmp_path, monkeypatch):
    (Path(os.environ["PATH"]) / "opencode").touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    manifest = tmp_path / "kestrel.verify.json"
    manifest.touch()
    target = tmp_path / "opencode.json"
    manual = "file:///old/site-packages/kestrel/integrations/opencode.ts"
    initial = {"model": "fixture", "plugin": ["other-plugin", manual]}
    target.write_text(json.dumps(initial))
    agent = ("--agent", "opencode")
    output = invoke("init", *agent, "--project")
    assert "Preview only" in output and manual in output
    assert json.loads(target.read_bytes()) == initial
    output = invoke("init", *agent, "--project", "--apply")
    assert f"KESTREL_PROJECT={manifest}" in output
    plugins = json.loads(target.read_bytes())["plugin"]
    assert plugins[:2] == initial["plugin"] and plugins[2].startswith("file://")
    installed = target.read_bytes()
    assert "up to date" in invoke("init", *agent, "--project", "--apply")
    assert target.read_bytes() == installed
    assert "OpenCode plugin: installed" in invoke("status", *agent)
    invoke("uninstall", *agent, "--apply")
    assert json.loads(target.read_bytes()) == initial
    assert "not installed" in invoke("uninstall", *agent, "--apply")
