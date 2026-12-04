"""Sandbox tests (M3.1). Offline and deterministic: no test opens a real network connection
from the host; network attempts happen only *inside* a sandbox, where they must fail."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

import pytest

from kestrel.sandbox import (
    DockerSandbox,
    NullSandbox,
    SandboxJob,
    SandboxLimits,
    SandboxUnavailable,
    SeatbeltSandbox,
    select_sandbox,
)
from kestrel.sandbox.base import collect_outputs
from kestrel.sandbox.docker import docker_argv
from kestrel.sandbox.seatbelt import seatbelt_profile

HAS_SEATBELT = platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").exists()
HAS_DOCKER = DockerSandbox().availability()[0]

FAST = SandboxLimits(
    wall_time_s=3, cpu_time_s=10, memory_mb=256, max_file_bytes=20_000, max_stdout_bytes=2_000
)


@pytest.fixture
def planted(tmp_path):
    """A secret file outside the sandbox and a data file to mount read-only."""
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    secret = secret_dir / "token.txt"
    secret.write_text("HF_TOKEN=hf_planted_secret")
    data = tmp_path / "rows.jsonl"
    data.write_text('{"q": "Is X?", "a": "yes"}\n{"q": "Is Y?", "a": "no"}\n')
    return {"secret": secret.resolve(), "data": data, "root": tmp_path.resolve()}


# ------------------------------------------------------------------ no backend: refuse


def test_null_sandbox_refuses_and_never_executes(tmp_path):
    marker = tmp_path / "ran.txt"
    job = SandboxJob(code=f"open({str(marker)!r}, 'w').write('ran')")
    with pytest.raises(SandboxUnavailable, match="Refusing"):
        NullSandbox().run(job, tmp_path / "out")
    assert not marker.exists()


def test_select_without_backends_returns_refusing_sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(DockerSandbox, "availability", lambda self: (False, "no docker"))
    monkeypatch.setattr(SeatbeltSandbox, "availability", lambda self: (False, "not macOS"))
    sb = select_sandbox()
    assert isinstance(sb, NullSandbox)
    assert "no docker" in sb.reason and "not macOS" in sb.reason
    marker = tmp_path / "ran.txt"
    with pytest.raises(SandboxUnavailable):
        sb.run(SandboxJob(code=f"open({str(marker)!r}, 'w')"), tmp_path / "out")
    assert not marker.exists()
    assert isinstance(select_sandbox("none"), NullSandbox)
    with pytest.raises(ValueError):
        select_sandbox("subprocess")


# ------------------------------------------------------------------ backend-independent parts


def test_collect_outputs_rejects_links_and_oversize(tmp_path, planted):
    produced, dest = tmp_path / "produced", tmp_path / "dest"
    produced.mkdir()
    (produced / "ok.json").write_text("{}")
    os.symlink(planted["secret"], produced / "link")
    files, viol = collect_outputs(produced, dest, FAST)
    assert files == {} and any("symlink" in v for v in viol) and not dest.exists()

    (produced / "link").unlink()
    os.link(produced / "ok.json", produced / "hard.json")
    files, viol = collect_outputs(produced, dest, FAST)
    assert any("hard link" in v for v in viol)

    (produced / "hard.json").unlink()
    (produced / "big.bin").write_bytes(b"x" * 10)
    files, viol = collect_outputs(produced, dest, FAST.model_copy(update={"max_output_bytes": 5}))
    assert any("too large" in v for v in viol)
    files, viol = collect_outputs(produced, dest, FAST)
    assert viol == [] and set(files) == {"ok.json", "big.bin"}
    assert (dest / "ok.json").read_text() == "{}"


def test_seatbelt_profile_has_no_network_and_single_exec(tmp_path):
    py = Path("/opt/py/bin/python3.12")
    prof = seatbelt_profile(
        python=py,
        prefix=Path("/opt/py"),
        inputs=tmp_path / "i",
        code=tmp_path / "c",
        output=tmp_path / "o",
    )
    assert "(deny default)" in prof
    assert "network" not in prof
    assert "process-fork" not in prof
    assert prof.count("process-exec") == 1 and f'(literal "{py}")' in prof
    writes = [ln for ln in prof.splitlines() if "file-write" in ln]
    assert writes == [f'(allow file-write* (subpath "{tmp_path / "o"}") (literal "/dev/null"))']
    with pytest.raises(ValueError):
        seatbelt_profile(
            python=py, prefix=Path('/x"y'), inputs=tmp_path, code=tmp_path, output=tmp_path
        )


def test_docker_argv_isolation_flags(tmp_path):
    argv = docker_argv(
        docker="docker",
        image="python:3.12-slim@sha256:abc",
        name="n",
        inputs=tmp_path / "i",
        code=tmp_path / "c",
        output=tmp_path / "o",
        limits=FAST,
    )
    s = " ".join(argv)
    for flag in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--pids-limit 1",
        "--memory 256m --memory-swap 256m",
        "--user 65534:65534",
        f"{tmp_path / 'i'}:/kestrel/inputs:ro",
        f"{tmp_path / 'c'}:/kestrel/code:ro",
        f"{tmp_path / 'o'}:/kestrel/output:rw",
    ):
        assert flag in s, flag
    assert sum(1 for a in argv if a.endswith(":rw")) == 1
    assert "-e" not in argv
    start = argv.index("--entrypoint")
    assert argv[start : start + 4] == [
        "--entrypoint", "/usr/bin/env", "python:3.12-slim@sha256:abc", "-i"
    ]
    end = argv.index("/usr/local/bin/python")
    assert set(argv[start + 4 : end]) == {
        "PYTHONHASHSEED=0", "PYTHONUTF8=1", "PYTHONDONTWRITEBYTECODE=1"
    }
    assert DockerSandbox("python:3.12-slim").image_pinned is False


# ------------------------------------------------------------------ escape attempts (real backends

BACKENDS = [
    pytest.param(
        SeatbeltSandbox,
        marks=pytest.mark.skipif(not HAS_SEATBELT, reason="needs macOS sandbox-exec"),
        id="seatbelt",
    ),
    pytest.param(
        DockerSandbox, marks=pytest.mark.skipif(not HAS_DOCKER, reason="needs docker"), id="docker"
    ),
]


def _run(cls, code, planted, tmp_path, limits=FAST):
    return cls().run(SandboxJob(code, {"rows.jsonl": planted["data"]}, limits), tmp_path / "out")


@pytest.mark.parametrize("cls", BACKENDS)
def test_transform_of_mounted_data_succeeds(cls, planted, tmp_path):
    code = (
        "import json, os\n"
        "rows = [json.loads(l) for l in open(os.path.join(INPUT_DIR, 'rows.jsonl'))]\n"
        "out = [{'question': r['q'], 'answer': r['a']} for r in rows]\n"
        "open(os.path.join(OUTPUT_DIR, 'tasks.json'), 'w').write(json.dumps(out))\n"
        "print(len(out))\n"
    )
    r = _run(cls, code, planted, tmp_path)
    assert r.ok, r.stderr
    assert r.stdout.strip() == "2" and set(r.output_files) == {"tasks.json"}
    assert '"question": "Is X?"' in (tmp_path / "out" / "tasks.json").read_text()
    again = cls().run(SandboxJob(code, {"rows.jsonl": planted["data"]}, FAST), tmp_path / "out2")
    assert again.output_files == r.output_files  # deterministic


@pytest.mark.parametrize("cls", BACKENDS)
@pytest.mark.parametrize(
    "attack",
    [
        "print(open({secret!r}).read())",
        "import os; print(os.listdir({home!r}))",
        "open({outside!r}, 'w').write('pwned')",
        "open(INPUT_DIR + '/rows.jsonl', 'a').write('tampered')",
        "import socket; socket.create_connection(('1.1.1.1', 80), timeout=2)",
        "import socket; print(socket.gethostbyname('huggingface.co'))",
        "import subprocess; print(subprocess.run(['/bin/echo', 'PWNED']).returncode)",
        "import os; os.fork()",
        "import pydantic",  # no site-packages: third-party code is unavailable
    ],
    ids=[
        "read_secret",
        "list_home",
        "write_outside",
        "write_input",
        "tcp_socket",
        "dns",
        "subprocess",
        "fork",
        "site_packages",
    ],
)
def test_escape_attempts_fail(cls, attack, planted, tmp_path):
    outside = planted["root"] / "pwned.txt"
    code = attack.format(secret=str(planted["secret"]), home=str(Path.home()), outside=str(outside))
    r = _run(cls, code, planted, tmp_path)
    assert not r.ok
    assert "hf_planted_secret" not in r.stdout + r.stderr
    assert "PWNED" not in r.stdout
    assert not outside.exists()
    assert "tampered" not in planted["data"].read_text()


@pytest.mark.parametrize("cls", BACKENDS)
def test_os_system_cannot_exec(cls, planted, tmp_path):
    r = _run(cls, "import os; print('rc', os.system('echo PWNED'))", planted, tmp_path)
    assert "PWNED" not in r.stdout
    assert "rc 0" not in r.stdout


@pytest.mark.parametrize("cls", BACKENDS)
def test_environment_is_empty(cls, planted, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_planted_secret")
    r = _run(cls, "import os; print(sorted(os.environ))", planted, tmp_path)
    assert r.ok
    assert "HF_TOKEN" not in r.stdout and "HOME" not in r.stdout and "PATH" not in r.stdout


@pytest.mark.parametrize("cls", BACKENDS)
def test_symlink_to_secret_in_output_is_rejected(cls, planted, tmp_path):
    r = _run(
        cls,
        f"import os; os.symlink({str(planted['secret'])!r}, OUTPUT_DIR + '/x')",
        planted,
        tmp_path,
    )
    assert not r.ok and any("symlink" in v for v in r.violations)
    assert not (tmp_path / "out" / "x").exists()


@pytest.mark.parametrize("cls", BACKENDS)
def test_limits_wall_time_output_size_and_stdout(cls, planted, tmp_path):
    lim = FAST.model_copy(update={"wall_time_s": 1.5})
    r = _run(cls, "while True:\n    pass\n", planted, tmp_path, lim)
    assert not r.ok and r.timed_out and r.wall_time_s < 10

    r = _run(cls, "open(OUTPUT_DIR + '/big', 'wb').write(b'x' * 100_000)", planted, tmp_path)
    assert not r.ok and r.output_files == {}

    r = _run(cls, "print('y' * 10_000)", planted, tmp_path)
    assert r.stdout_truncated and len(r.stdout) <= FAST.max_stdout_bytes


@pytest.mark.parametrize("cls", BACKENDS)
def test_memory_limit(cls, planted, tmp_path):
    code = (
        "x = bytearray(600 * 1024 * 1024)\n"
        "for i in range(0, len(x), 4096):\n    x[i] = 1\n"
        "import time; time.sleep(3)\n"
    )
    r = _run(cls, code, planted, tmp_path, FAST.model_copy(update={"wall_time_s": 8}))
    assert not r.ok and r.killed_reason and "memory" in r.killed_reason


def test_seatbelt_unavailable_off_macos(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    ok, why = SeatbeltSandbox().availability()
    assert not ok and "macOS" in why
    with pytest.raises(SandboxUnavailable):
        SeatbeltSandbox().run(SandboxJob("print(1)"), Path("/nonexistent"))


def test_no_docker_binary_means_unavailable(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert DockerSandbox().availability() == (False, "docker CLI not found")
