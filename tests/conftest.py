from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest

from kestrel.benchmarks import Suite, load_suite
from kestrel.designers import DesignContext

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SUITE_DIR = FIXTURES / "evaluation_design"


@pytest.fixture(scope="session")
def suite() -> Suite:
    return load_suite(SUITE_DIR)


@pytest.fixture
def ctx(suite: Suite, tmp_path: Path) -> DesignContext:
    return DesignContext(pools=suite.pools, work_dir=tmp_path, experts_dir=suite.experts_dir)


@pytest.fixture(scope="session")
def pool(suite: Suite):
    return suite.pools["synthetic-science"]


@pytest.fixture(scope="session")
def items(pool):
    return {i.item_id: i for i in pool.items}


def case(suite: Suite, case_id: str):
    return suite.select(case_ids=[case_id])[0]


@pytest.fixture
def acp_client():
    @contextmanager
    def launch(args, *, cwd, env, answer=None):
        with subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        ) as process:
            messages = queue.Queue()
            updates = []

            def receive():
                for line in process.stdout:
                    messages.put(json.loads(line))
                messages.put(None)

            threading.Thread(target=receive, daemon=True).start()

            def send(message):
                process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
                process.stdin.flush()

            def request(number, method, **params):
                send({"id": number, "method": method, "params": params})
                while True:
                    message = messages.get(timeout=25)
                    assert message is not None, f"ACP server exited during {method}"
                    if "id" in message and "method" in message:
                        assert answer is not None, message
                        send({"id": message["id"], "result": answer(message)})
                    elif message.get("id") == number:
                        assert "error" not in message, message
                        return message["result"]
                    else:
                        updates.append(message)

            try:
                yield request, updates
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)

    return launch


@pytest.fixture(autouse=True)
def _isolated_user_state(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Never read or write the real ~/.kestrel/config.yaml; never inherit an agent session."""
    monkeypatch.setenv("KESTREL_CONFIG", str(tmp_path_factory.mktemp("cfg") / "config.yaml"))
    monkeypatch.delenv("KESTREL_AGENT_SESSION", raising=False)
