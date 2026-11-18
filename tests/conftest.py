from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.benchmarks import Suite, load_suite
from kestrel.designers import DesignContext

ROOT = Path(__file__).resolve().parents[1]
SUITE_DIR = ROOT / "src" / "kestrel" / "examples" / "design_bench"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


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


@pytest.fixture(autouse=True)
def _isolated_user_state(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Never read or write the real ~/.kestrel/config.yaml; never inherit an agent session."""
    monkeypatch.setenv("KESTREL_CONFIG", str(tmp_path_factory.mktemp("cfg") / "config.yaml"))
    monkeypatch.delenv("KESTREL_AGENT_SESSION", raising=False)
