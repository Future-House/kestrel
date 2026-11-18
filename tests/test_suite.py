import shutil

import pytest
import yaml

from kestrel.benchmarks import load_suite
from kestrel.models import DataProvenance, Split
from tests.conftest import SUITE_DIR


def test_fixture_suite_loads_and_is_labelled_synthetic(suite):
    assert suite.manifest.provenance == DataProvenance.SYNTHETIC_FIXTURE
    assert all(c.provenance.kind == DataProvenance.SYNTHETIC_FIXTURE for c in suite.cases)
    assert {c.area for c in suite.cases} == {
        "literature_reasoning",
        "experimental_design",
        "coding_data_analysis",
        "tool_use",
        "multi_agent_workflow",
    }
    assert suite.select("dev") and suite.select("heldout")
    assert all(c.split == Split.HELDOUT for c in suite.select("heldout"))


def test_pool_revision_is_content_hash(pool):
    assert pool.revision.startswith("sha256:") and len(pool.revision) == 71
    assert pool.license == "CC0-1.0"


def test_unknown_case_id_raises(suite):
    with pytest.raises(KeyError):
        suite.select(case_ids=["nope"])


def test_synthetic_suite_rejects_mislabelled_real_case(tmp_path):
    dst = tmp_path / "suite"
    shutil.copytree(SUITE_DIR, dst)
    p = dst / "cases" / "dev-lit-evidence.yaml"
    raw = yaml.safe_load(p.read_text())
    raw["provenance"]["kind"] = "real_permissioned"
    p.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="non-synthetic"):
        load_suite(dst)


def test_fingerprint_changes_with_content(tmp_path, suite):
    dst = tmp_path / "suite"
    shutil.copytree(SUITE_DIR, dst)
    assert load_suite(dst).fingerprint() == suite.fingerprint()
    (dst / "cases" / "dev-lit-evidence.yaml").write_text(
        (dst / "cases" / "dev-lit-evidence.yaml")
        .read_text()
        .replace("target_num_tasks: 8", "target_num_tasks: 7")
    )
    assert load_suite(dst).fingerprint() != suite.fingerprint()


def test_real_suite_rejects_synthetic_fixture_case(tmp_path):
    dst = tmp_path / "suite"
    shutil.copytree(SUITE_DIR, dst)
    m = dst / "suite.yaml"
    m.write_text(
        m.read_text().replace("provenance: synthetic_fixture", "provenance: real_permissioned")
    )
    with pytest.raises(ValueError, match="fixtures must never be mixed"):
        load_suite(dst)


def test_deprecated_manifest_keys_still_load(tmp_path):
    dst = tmp_path / "suite"
    shutil.copytree(SUITE_DIR, dst)
    m = dst / "suite.yaml"
    text = m.read_text().replace("designers:", "baselines:")
    text = text.replace(
        "variants_file: variants/toy-science-agent.variants.yaml",
        "mutations:\n  - {id: noop_control, split: dev}",
    )
    m.write_text(text)
    with pytest.warns(DeprecationWarning):
        s = load_suite(dst)
    assert s.manifest.designers and [v.id for v in s.variants()] == ["noop_control"]


def test_cases_get_suite_agent_spec(suite):
    assert all(c.agent_spec and c.agent_spec.name == "toy-science-agent" for c in suite.cases)
