"""`python -m kestrel.api` argument handling: loopback-only binding."""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.api.__main__ import parse_args


def test_defaults_bind_loopback() -> None:
    args = parse_args(["--runs-dir", "x"])
    assert args.host == "127.0.0.1"
    assert args.runs_dir == Path("x")


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com", ""])
def test_refuses_non_loopback(host: str) -> None:
    with pytest.raises(SystemExit):
        parse_args(["--host", host])


@pytest.mark.parametrize("origin", ["http://evil.example:5173", "https://127.0.0.1.evil.io:1"])
def test_refuses_non_loopback_origin(origin: str) -> None:
    with pytest.raises(SystemExit):
        parse_args(["--dev-origin", origin])


def test_uvicorn_config_binds_loopback(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    from kestrel.api.__main__ import build_config

    cfg = build_config(parse_args(["--runs-dir", str(tmp_path), "--port", "9999"]))
    assert (cfg.host, cfg.port) == ("127.0.0.1", 9999)
    assert cfg.server_header is False
