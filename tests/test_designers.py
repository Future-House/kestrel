import json

import pytest

from kestrel.composer import ComposerPolicy
from kestrel.designers import (
    BenchmarkAgentDesigner,
    ComposerV0Designer,
    DesignerUnavailable,
    DeterministicTemplateDesigner,
    ExpertImportDesigner,
    GenericLLMDesigner,
    ReplayLLMClient,
    benchmark_agent_user_query,
    default_registry,
)
from kestrel.designers.generic_llm import build_prompt, prompt_sha
from kestrel.models import ConstructKind, GraderKind, Split
from tests.conftest import FIXTURES, case


def _items(art):
    return {t.source.original_item_id for t in art.tasks}


def test_template_is_naive(suite, ctx):
    art = DeterministicTemplateDesigner().design(case(suite, "dev-lit-evidence"), ctx)
    ids = _items(art)
    assert "fr-01" in ids  # recall item tagged with a reasoning capability
    assert {"cv-01", "cv-01b"} <= ids  # near-duplicates kept
    assert art.selection.method == "tag_match_first_k"


def test_composer_applies_each_validity_constraint(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    art = ComposerV0Designer().design(req, ctx)
    ids = _items(art)
    assert not ids & {"fr-01", "fr-03", "lr-06", "mech-01"}
    assert len(ids & {"cv-01", "cv-01b"}) == 1
    assert all(t.split == Split.DEV for t in art.tasks)
    assert all(t.construct_kind != ConstructKind.FACTUAL_RECALL for t in art.tasks)
    assert all(t.grader.kind not in {GraderKind.LLM_JUDGE} for t in art.tasks)
    reasons = {e["reason"].split(":")[0] for e in art.selection.excluded}
    assert {
        "license not allowlisted",
        "split mismatch",
        "factual-recall item for non-recall capability",
        "grader not offline-executable",
        "near-duplicate",
    } <= reasons
    assert art.selection.seed == ctx.seed


def test_composer_excludes_leaked_answer(suite, ctx):
    art = ComposerV0Designer().design(case(suite, "dev-expdesign-controls"), ctx)
    assert "st-06" not in _items(art)
    assert any(e["reason"].startswith("reference answer leaked") for e in art.selection.excluded)


def test_composer_is_deterministic_and_seed_sensitive(suite, ctx):
    req = case(suite, "heldout-lit-mechanism")
    a = ComposerV0Designer().design(req, ctx)
    b = ComposerV0Designer().design(req, ctx)
    assert [t.task_id for t in a.tasks] == [t.task_id for t in b.tasks]
    assert a.artifact_id == b.artifact_id


def test_composer_ablation_flags(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    loose = ComposerPolicy(
        require_known_license=False,
        exclude_recall_for_reasoning=False,
        enforce_split=False,
        dedup_threshold=None,
        require_offline_grader=False,
    )
    art = ComposerV0Designer(loose, name="composer-ablated").design(req, ctx)
    assert art.generation.designer == "composer-ablated"
    assert len(art.tasks) == req.target_num_tasks


def test_composer_reports_uncoverable_capability(suite, ctx):
    art = ComposerV0Designer().design(case(suite, "heldout-multiagent-review"), ctx)
    assert any("multi_agent_delegation" in g for g in art.known_gaps)


def test_expert_import(suite, ctx):
    b = ExpertImportDesigner()
    req = case(suite, "dev-expdesign-controls")
    assert b.check_case(req, ctx).available
    art = b.design(req, ctx)
    assert _items(art) == {"ci-01", "ci-02", "ci-03", "st-01", "st-02"}
    assert art.generation.manual_interventions == 1
    other = case(suite, "dev-lit-evidence")
    assert not b.check_case(other, ctx).available
    with pytest.raises(DesignerUnavailable):
        b.design(other, ctx)


def test_benchmark_agent_unavailable_without_import_and_imports_when_present(suite, ctx):
    b = BenchmarkAgentDesigner()
    req = case(suite, "dev-lit-evidence")
    av = b.check_case(req, ctx)
    assert not av.available and "paid LLM" in av.reason
    ctx.imports_dir = FIXTURES
    art = b.design(req, ctx)
    assert len(art.tasks) == 2
    assert all(t.grader.kind == GraderKind.UNKNOWN for t in art.tasks)
    assert all(s.revision is None and s.license is None for s in art.sources)
    assert art.tasks[0].options == ["entailment", "contradiction", "neutral"]


def test_benchmark_agent_query_translation(suite):
    q = benchmark_agent_user_query(case(suite, "dev-lit-evidence"))
    assert set(q) == {"id", "description", "target_size"}
    assert "evidence_verification" in q["description"] and q["target_size"] == 8


def test_unsupported_systems_are_explicit(ctx):
    reg = default_registry()
    for name in ("autoscibench", "evalbuilder", "generic-llm"):
        av = reg[name].availability(ctx)
        assert not av.available and av.reason


def test_generic_llm_with_replay(suite, ctx, tmp_path):
    req = case(suite, "dev-lit-evidence")
    prompt = build_prompt(req, ctx)
    resp = {
        "constructs": [
            {
                "id": "k1",
                "name": "evidence",
                "description": "",
                "capability_ids": ["evidence_verification"],
            }
        ],
        "selected": [
            {"pool_item": "synthetic-science/cv-02", "construct_ids": ["k1"]},
            {"pool_item": "synthetic-science/does-not-exist", "construct_ids": ["k1"]},
        ],
        "known_gaps": [],
    }
    (tmp_path / f"{prompt_sha(prompt)}.txt").write_text("Sure!\n" + json.dumps(resp))
    b = GenericLLMDesigner(ReplayLLMClient(tmp_path))
    art = b.design(req, ctx)
    assert _items(art) == {"cv-02"}
    assert any("does-not-exist" in g for g in art.known_gaps)
    assert art.generation.prompt_ids == ["generic-llm-select/v1"]
    assert art.extra["prompt_sha256"] == prompt_sha(prompt)


def test_live_llm_requires_opt_in(ctx):
    class Fake:
        model, sampling = "fake", {}

        def complete(self, prompt):
            raise AssertionError("must not be called")

    b = GenericLLMDesigner(Fake(), live=True)
    assert not b.availability(ctx).available
