import importlib.util
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/biology_revision"


@pytest.fixture
def review_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLE))
    import receipt
    import score

    return receipt, score


def test_native_receipt_scores_and_preserves_distinct_source_versions(review_modules):
    receipt, scoring = review_modules
    dossier = receipt.load("dossier.json")
    result = receipt.make_receipt(dossier, receipt.load("review.json"))
    snapshots = result["snapshots"]
    revision = result["revisions"][0]
    assert revision["changed_conclusions"] == ["tray_leaves"]
    assert set(revision["removed_source_versions"]) == {"paper_v1"}
    assert set(revision["added_source_versions"]) == {"paper_v2"}
    assert snapshots["corrected"] == snapshots["no_change"]
    assert (
        snapshots["original"]["active_versions"]["paper_v1"]
        != (snapshots["corrected"]["active_versions"]["paper_v2"])
    )
    assert snapshots["conflict"]["assessments"]["field_leaves"]["out_of_scope_versions"]
    assert scoring.score(snapshots, receipt.load("freeze.json"), dossier) == {
        "correct_revisions": 2,
        "false_revisions": 0,
        "correct_abstentions": 6,
        "spurious_abstentions": 0,
        "exact_version_attributions": 15,
        "group_count_agreements": 15,
        "correct_directions": 15,
    }


def test_source_gate_rejects_tampering_and_missing_then_recovers(review_modules, tmp_path):
    receipt, _ = review_modules
    sources = receipt.load("dossier.json")["sources"]
    project = receipt.stage_sources(tmp_path, sources)
    text_path = tmp_path / "paper_v2.txt"
    original = text_path.read_bytes()
    text_path.write_bytes(original + b" Changed after pinning.")
    with pytest.raises(ValueError, match="paper_v2/source-identity=failed"):
        receipt.verified_sources(project, tmp_path)
    text_path.unlink()
    with pytest.raises(ValueError, match="paper_v2/source-identity=unverified"):
        receipt.verified_sources(project, tmp_path)
    text_path.write_bytes(original)
    _, versions = receipt.verified_sources(project, tmp_path)
    assert versions["paper_v2"] == receipt.digest(original)


def test_magpie_preserves_assessments_and_reports_dependencies(review_modules):
    if importlib.util.find_spec("magpie") is None:
        pytest.skip("optional Magpie checkout unavailable")
    receipt, _ = review_modules
    inputs = receipt.load("dossier.json"), receipt.load("review.json")
    native = receipt.make_receipt(*inputs)
    typed = receipt.make_receipt(*inputs, use_magpie=True)
    assert typed["snapshots"] == native["snapshots"]
    correction = typed["revisions"][0]["magpie_dependency_analysis"]
    assert "tray_leaves" in correction["affected_spaces"]
    assert "tray_height" in correction["unaffected_spaces"]
    assert typed["revisions"][1]["magpie_dependency_analysis"]["affected_spaces"] == ()
