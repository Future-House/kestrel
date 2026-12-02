"""Workspace layout, rules, and CLI (base install; no web framework needed)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.api.config import ConfigError, get_value, read_actor, set_value
from kestrel.api.paths import UnsafePath
from kestrel.api.workspace import (
    Workspace,
    WorkspaceError,
    init_workspace,
    kestrel_checkout_root,
    save_chat_upload,
)
from kestrel.cli import app

from .conftest import FIXTURE_SUITE

runner = CliRunner()


def test_init_layout(tmp_path: Path) -> None:
    root = init_workspace(tmp_path / "w", name="mine")
    for sub in (
        "suites",
        "profiles",
        "preregistrations",
        "results",
        "uploads",
        ".kestrel/history",
        ".kestrel/chat",
    ):
        assert (root / sub).is_dir()
    assert (root / ".gitignore").read_text().splitlines()[-1] == "*"
    ws = Workspace(root)
    assert ws.manifest.name == "mine" and ws.manifest.schema_version == "kestrel.workspace/v1"
    with pytest.raises(WorkspaceError, match="already a workspace"):
        init_workspace(root)


def test_save_chat_upload_sanitizes_and_dedupes(tmp_path: Path) -> None:
    root = init_workspace(tmp_path / "w")
    p = save_chat_upload(root, "My notes (1).md", b"one")
    assert p == root / "uploads" / "My-notes-1.md"
    assert p.read_bytes() == b"one"
    q = save_chat_upload(root, "My notes (1).md", b"two")
    assert q.name == "My-notes-1-2.md"
    with pytest.raises(WorkspaceError, match="exceeds"):
        save_chat_upload(root, "big.bin", b"x" * (4 * 1024 * 1024 + 1))


def test_init_refuses_nonempty_dir(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "f.txt").write_text("hi")
    with pytest.raises(WorkspaceError, match="not empty"):
        init_workspace(tmp_path / "x")


def _fake_checkout(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    (root / "src" / "kestrel").mkdir(parents=True)
    (root / "src" / "kestrel" / "__init__.py").write_text("")
    return root


def test_checkout_default_workspace_uses_checkout_runs(tmp_path: Path) -> None:
    repo = _fake_checkout(tmp_path / "kestrel")
    root = init_workspace(repo / ".kestrel" / "workspace")
    assert kestrel_checkout_root(root) == repo.resolve()
    assert Workspace(root).runs_dir == repo.resolve() / "results"
    assert (root / ".gitignore").read_text().splitlines()[-1] == "*"
    other = init_workspace(repo / "other-workspace")
    assert Workspace(other).runs_dir == other / "results"
    (other / "results").rename(other / "runs")
    assert Workspace(other).runs_dir == other / "runs"


def test_other_git_repos_are_not_kestrel_checkouts(tmp_path: Path) -> None:
    (tmp_path / "other" / ".git").mkdir(parents=True)
    assert kestrel_checkout_root(tmp_path / "other" / "ws") is None


def test_serve_accepts_workspace_in_checkout(tmp_path: Path) -> None:
    from kestrel.api.__main__ import parse_args

    repo = _fake_checkout(tmp_path / "kestrel")
    assert parse_args(["--workspace", str(repo / "ws")]).workspace == repo / "ws"


def test_new_suite_copies_and_never_overwrites(workspace_dir: Path) -> None:
    ws = Workspace(workspace_dir)
    assert (workspace_dir / "suites/bench/suite.yaml").is_file()
    assert (
        workspace_dir / "suites/bench/variants/toy-science-agent.variants.yaml.log.jsonl"
    ).is_file()
    assert not list((workspace_dir / "suites/bench").rglob("__pycache__"))
    with pytest.raises(WorkspaceError, match="already exists"):
        ws.new_suite(FIXTURE_SUITE, "bench")
    with pytest.raises(WorkspaceError):
        ws.new_suite(FIXTURE_SUITE, "../evil")
    ov = ws.overview()
    suite = ov["suites"][0]
    assert suite["provenance"] == "synthetic_fixture"  # fixture label survives the copy
    assert len(suite["cases"]) == 6
    assert suite["variant_sets"] == ["suites/bench/variants/toy-science-agent.variants.yaml"]


def test_resolve_rejects_traversal_hidden_and_outside_areas(workspace_dir: Path) -> None:
    ws = Workspace(workspace_dir)
    for bad in [
        "../x",
        "suites/../../x",
        "/etc/passwd",
        ".kestrel/audit.jsonl",
        "runs/a/run.json",
        "suites//bench",
        "suites/bench/..",
        "suites\\bench",
        "",
    ]:
        with pytest.raises(UnsafePath):
            ws.resolve(bad)
    assert ws.resolve("suites/bench/suite.yaml").is_file()


def test_symlink_escape_rejected(workspace_dir: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.yaml").write_text("a: 1")
    (workspace_dir / "suites" / "link.yaml").symlink_to(tmp_path / "secret.yaml")
    with pytest.raises(UnsafePath):
        Workspace(workspace_dir).resolve("suites/link.yaml")


def test_workspace_cli(tmp_path: Path) -> None:
    w = tmp_path / "cliws"
    r = runner.invoke(app, ["workspace", "init", str(w)])
    assert r.exit_code == 0, r.output
    r = runner.invoke(
        app, ["workspace", "new-suite", "--from", str(FIXTURE_SUITE), "--workspace", str(w)]
    )
    assert r.exit_code == 0, r.output
    assert (w / "suites" / "evaluation-design-regression" / "suite.yaml").is_file()
    r = runner.invoke(app, ["workspace", "list", str(w)])
    assert r.exit_code == 0 and "evaluation-design-regression" in r.output
    assert "synthetic_fixture" in r.output
    r = runner.invoke(
        app, ["workspace", "new-suite", "--from", str(FIXTURE_SUITE), "--workspace", str(w)]
    )
    assert r.exit_code == 1 and "already exists" in r.output


def test_config_roundtrip_and_validation() -> None:
    assert read_actor() is None
    with pytest.raises(ConfigError):
        set_value("actor", "somebody")  # must be expert:<handle>
    with pytest.raises(ConfigError):
        set_value("password", "x")
    set_value("actor", "expert:ada")
    assert get_value("actor") == read_actor() == "expert:ada"


def test_config_cli() -> None:
    assert runner.invoke(app, ["config", "get", "actor"]).exit_code == 1  # unset, never defaulted
    assert runner.invoke(app, ["config", "set", "actor", "nope"]).exit_code != 0
    assert runner.invoke(app, ["config", "set", "actor", "expert:grace"]).exit_code == 0
    r = runner.invoke(app, ["config", "get", "actor"])
    assert r.output.strip() == "expert:grace"
