import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel import installation
from kestrel.integrations import git_trailers


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key, value in {
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "study"
    root.mkdir()
    git(root, "init", "-q")
    monkeypatch.chdir(root)
    return root


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


def invoke(*args, code=0):
    result = CliRunner().invoke(installation.app, list(args))
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def commit(root, name):
    (root / name).write_text(name)
    git(root, "add", name)
    git(root, "commit", "-q", "-m", f"add {name}")
    return git(root, "log", "-1", "--format=%B")


def test_trailer_hook_chains_previous_hook_and_uninstall_restores_it(repo):
    hooks = repo / ".git" / "hooks"
    previous = hooks / "prepare-commit-msg"
    previous.write_text('#!/bin/sh\necho "previous hook ran" >> "$1"\n')
    previous.chmod(0o755)
    original = previous.read_bytes()

    assert "Preview only" in invoke("init", "--commit-trailers")
    assert previous.read_bytes() == original
    assert "installed" in invoke("init", "--commit-trailers", "--apply")
    assert "up to date" in invoke("init", "--commit-trailers", "--apply")
    assert "up to date" in invoke("status", "--commit-trailers")

    outside = commit(repo, "outside.txt")
    assert "previous hook ran" in outside and "Kestrel-Session" not in outside

    git_trailers.record_active_session(repo, "claude-code", "session-a")
    git_trailers.record_active_session(repo, "codex", "bad id\nKestrel-Session: forged")
    inside = commit(repo, "inside.txt")
    assert "previous hook ran" in inside
    assert inside.count("Kestrel-Session") == 1 and "Kestrel-Session: session-a" in inside

    invoke("uninstall", "--commit-trailers", "--apply")
    assert previous.read_bytes() == original
    assert not (hooks / "prepare-commit-msg.kestrel-previous").exists()
    assert not (repo / ".git" / "kestrel").exists()
    assert "not installed" in invoke("status", "--commit-trailers")
    assert "Kestrel-Session" not in commit(repo, "after.txt")


def test_hooks_path_stale_markers_and_failures_never_block(repo):
    custom = repo / "custom-hooks"
    git(repo, "config", "core.hooksPath", "custom-hooks")
    invoke("init", "--commit-trailers", "--apply")
    hook = custom / "prepare-commit-msg"
    assert hook.is_file() and not (repo / ".git" / "hooks" / "prepare-commit-msg").exists()

    sessions = repo / ".git" / "kestrel" / "sessions"
    stale = datetime.now(UTC) - git_trailers.ACTIVE_WINDOW - timedelta(minutes=1)
    (sessions / "old.json").write_text(json.dumps(
        {"harness": "claude-code", "session_id": "old", "seen_at": stale.isoformat()}
    ))
    (sessions / "broken.json").write_text("{not json")
    assert "Kestrel-Session" not in commit(repo, "stale.txt")

    invoke("uninstall", "--commit-trailers", "--apply")
    assert not hook.exists()


def test_failing_previous_hook_still_blocks_and_tracked_hook_is_refused(repo):
    hooks = repo / ".git" / "hooks"
    previous = hooks / "prepare-commit-msg"
    previous.write_text("#!/bin/sh\nexit 3\n")
    previous.chmod(0o755)
    invoke("init", "--commit-trailers", "--apply")
    (repo / "a.txt").write_text("a")
    git(repo, "add", "a.txt")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-q", "-m", "blocked by the previous hook")
    invoke("uninstall", "--commit-trailers", "--apply")

    tracked = repo / ".githooks"
    tracked.mkdir()
    (tracked / "prepare-commit-msg").write_text("#!/bin/sh\n")
    git(repo, "add", ".githooks")
    git(repo, "config", "core.hooksPath", ".githooks")
    assert "version-controlled" in invoke("init", "--commit-trailers", "--apply", code=1)


def test_live_hook_records_session_only_after_opt_in(repo):
    manifest = repo / "kestrel.verify.json"
    manifest.write_text("{}")
    event = json.dumps({
        "hook_event_name": "PostToolUse", "session_id": "live-1", "tool_name": "Bash",
        "tool_use_id": "t1", "cwd": str(repo),
    })
    command = [sys.executable, "-m", "kestrel.integrations.command_hooks",
               "--harness", "claude-code", "--project", str(manifest)]

    def deliver():
        result = subprocess.run(command, input=event, capture_output=True, text=True, check=True)
        assert json.loads(result.stdout) == {}

    deliver()
    assert git_trailers.active_sessions(repo) == []
    invoke("init", "--commit-trailers", "--apply")
    deliver()
    assert git_trailers.active_sessions(repo) == ["live-1"]


def finding(ref, status, at, session="s1", requirement="r1"):
    return (
        {"ref": f"{ref}/finding/0", "observation_ref": ref, "status": status,
         "protocol": {"sha256": "p"}, "subject_id": "source", "requirement": {"id": requirement}},
        {"ref": ref, "recorded_at": at},
        session,
    )


def test_commit_findings_reports_failures_open_at_commit_time(repo):
    git_trailers.manage("install", repo, apply=True)
    git(repo, "commit", "-q", "--allow-empty", "-m", "untracked work")
    git_trailers.record_active_session(repo, "claude-code", "s1")
    commit(repo, "one.txt")
    committed = datetime.fromisoformat(git(repo, "log", "-1", "--format=%cI").strip())
    before = (committed - timedelta(minutes=5)).isoformat()
    after = (committed + timedelta(minutes=5)).isoformat()
    rows = [
        finding("a", "failed", before),
        finding("b", "passed", after),
        finding("c", "failed", before, requirement="r2"),
        finding("d", "passed", before, requirement="r2"),
        finding("e", "failed", None, requirement="r3"),
        finding("f", "failed", before, session="other"),
    ]
    record = {
        "findings": [row[0] for row in rows],
        "observations": [row[1] for row in rows],
        "summaries": [
            {"session_id": s, "observation_refs": [r[1]["ref"] for r in rows if r[2] == s]}
            for s in ("s1", "other")
        ],
        "sources": [{"session_id": "s1"}, {"session_id": "other"}],
    }
    linked = git_trailers.commit_findings(record, repo, "HEAD")
    assert len(linked) == 1
    [entry] = linked
    assert entry["sessions"] == ["s1"] and entry["missing_sessions"] == []
    assert entry["open_failures"] == ["a/finding/0"]
    assert entry["unordered_findings"] == ["e/finding/0"]
    assert "not proof" in entry["relation"]

    record["sources"] = [{"session_id": "other"}]
    assert git_trailers.commit_findings(record, repo, "HEAD")[0]["missing_sessions"] == ["s1"]
    with pytest.raises(subprocess.CalledProcessError):
        git_trailers.commit_findings(record, repo, "no-such-revision")


def test_manage_refuses_orphaned_saved_hook(repo):
    hooks = repo / ".git" / "hooks"
    (hooks / "prepare-commit-msg.kestrel-previous").write_text("#!/bin/sh\n")
    with pytest.raises(ValueError, match="without the managed hook"):
        git_trailers.manage("install", repo, apply=True)
    assert not (hooks / "prepare-commit-msg").exists()
    assert Path(hooks / "prepare-commit-msg.kestrel-previous").exists()
