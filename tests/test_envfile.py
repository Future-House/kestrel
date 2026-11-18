"""``.env`` loading: names only in assertions; no real credentials."""

from __future__ import annotations

import os

from kestrel.envfile import apply_env_file, find_env_file, load_kestrel_env, parse_env_text


def test_parse_skips_comments_empty_and_export():
    parsed = parse_env_text(
        "# comment\n"
        "\n"
        "export KESTREL_TEST_A=one\n"
        "KESTREL_TEST_B='two'\n"
        'KESTREL_TEST_C="three"\n'
        "KESTREL_TEST_D=four # trailing\n"
        "not a line\n"
        "KESTREL_TEST_EMPTY=\n"
    )
    assert parsed["KESTREL_TEST_A"] == "one"
    assert parsed["KESTREL_TEST_B"] == "two"
    assert parsed["KESTREL_TEST_C"] == "three"
    assert parsed["KESTREL_TEST_D"] == "four"
    assert parsed["KESTREL_TEST_EMPTY"] == ""


def test_apply_does_not_override_or_set_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("KESTREL_TEST_KEEP", "already")
    monkeypatch.delenv("KESTREL_TEST_NEW", raising=False)
    monkeypatch.delenv("KESTREL_TEST_BLANK", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "KESTREL_TEST_KEEP=fromfile\nKESTREL_TEST_NEW=added\nKESTREL_TEST_BLANK=\n",
        encoding="utf-8",
    )
    names = apply_env_file(path)
    assert "KESTREL_TEST_NEW" in names
    assert "KESTREL_TEST_KEEP" not in names
    assert "KESTREL_TEST_BLANK" not in names
    assert os.environ["KESTREL_TEST_KEEP"] == "already"
    assert os.environ["KESTREL_TEST_NEW"] == "added"
    assert "KESTREL_TEST_BLANK" not in os.environ


def test_find_walks_up_but_not_past_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("KESTREL_TEST_X=1\n", encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_env_file(nested) == env.resolve()


def test_load_force_from_start(tmp_path, monkeypatch):
    monkeypatch.delenv("KESTREL_TEST_LIVE", raising=False)
    monkeypatch.delenv("KESTREL_DOTENV", raising=False)
    (tmp_path / ".env").write_text("KESTREL_TEST_LIVE=yes\n", encoding="utf-8")
    path = load_kestrel_env(start=tmp_path, force=True)
    assert path == (tmp_path / ".env").resolve()
    assert os.environ["KESTREL_TEST_LIVE"] == "yes"


def test_skip_dotenv_env_var(tmp_path, monkeypatch):
    monkeypatch.setenv("KESTREL_SKIP_DOTENV", "1")
    monkeypatch.delenv("KESTREL_TEST_SKIPPED", raising=False)
    (tmp_path / ".env").write_text("KESTREL_TEST_SKIPPED=nope\n", encoding="utf-8")
    assert load_kestrel_env(start=tmp_path, force=False) is None
    assert "KESTREL_TEST_SKIPPED" not in os.environ


def test_explicit_kestrel_dotenv_path(tmp_path, monkeypatch):
    custom = tmp_path / "secrets.env"
    custom.write_text("KESTREL_TEST_CUSTOM=ok\n", encoding="utf-8")
    monkeypatch.setenv("KESTREL_DOTENV", str(custom))
    monkeypatch.delenv("KESTREL_TEST_CUSTOM", raising=False)
    load_kestrel_env(start=tmp_path, force=True)
    assert os.environ["KESTREL_TEST_CUSTOM"] == "ok"


def test_cli_callback_does_not_load_under_pytest(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from kestrel.cli import app

    monkeypatch.delenv("KESTREL_TEST_CLI", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("KESTREL_TEST_CLI=should-not-load\n", encoding="utf-8")
    r = CliRunner().invoke(app, ["version"])
    assert r.exit_code == 0
    assert "KESTREL_TEST_CLI" not in os.environ
