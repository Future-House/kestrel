"""`python -m kestrel.api` argument handling: loopback-only binding."""

from __future__ import annotations

import json
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest

from kestrel.api.__main__ import parse_args


def test_defaults_bind_loopback() -> None:
    assert parse_args([]).runs_dir == Path("results")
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
    assert cfg.timeout_graceful_shutdown == 5


def test_sigint_closes_open_event_streams(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    httpx = pytest.importorskip("httpx")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "kestrel.api", "--runs-dir", str(tmp_path), "--port", str(port),
         "--chat", "replay", "--allow-writes"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                with urlopen(f"{base}/api/session", timeout=1) as response:
                    token = json.load(response)["csrf_token"]
                break
            except URLError:
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
        with httpx.Client(base_url=base, timeout=3) as client:
            response = client.post(
                "/api/chat/sessions", json={"mode": "design"},
                headers={"X-Kestrel-Token": token},
            )
            response.raise_for_status()
            session_id = response.json()["session_id"]
            with client.stream("GET", "/api/events") as events, client.stream(
                "GET", f"/api/chat/sessions/{session_id}/events"
            ) as chat:
                assert events.status_code == chat.status_code == 200
                proc.send_signal(signal.SIGINT)
                # Both streams should end before the five-second fallback timeout.
                assert proc.wait(timeout=4) in (0, -signal.SIGINT)
                assert list(events.iter_bytes())
                list(chat.iter_bytes())
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
