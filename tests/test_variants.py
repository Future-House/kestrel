import shutil

import pytest
import yaml

from kestrel.benchmarks import load_agent_spec, load_suite
from kestrel.designers import ComposerV0Designer
from kestrel.execution import run_artifact
from kestrel.models import EvaluationArtifact, GenerationRecord, Split
from kestrel.mutations import BUILTIN_MUTATIONS, ToyScienceAgent, toy_agent_spec
from kestrel.variants import (
    Direction,
    ExpectedEffect,
    OperationAction,
    UnloggedApprovalError,
    Variant,
    VariantKind,
    VariantNotApplicable,
    VariantOperation,
    VariantStatus,
    apply_variant,
    detect_variants,
    load_variant_set,
    propose_variants,
    review,
    save_variant_set,
    set_status,
    sign_flip_p_value,
)
from kestrel.variants.approval import read_log
from kestrel.variants.detection import classify
from tests.conftest import SUITE_DIR, case


def _artifact(pool, item_ids):
    items = {i.item_id: i for i in pool.items}
    return EvaluationArtifact(
        case_id="test",
        tasks=[pool.item_to_task(items[i]) for i in item_ids],
        sources=[pool.to_source()],
        generation=GenerationRecord(designer="test", designer_version="0"),
    )


def _v(id, kind, op, direction, cap=None, split="dev", **kw):
    return Variant(
        id=id,
        kind=kind,
        description=id,
        operation=VariantOperation(**op),
        expected_effect=ExpectedEffect(capability=cap, direction=direction),
        split=split,
        targets=[cap] if cap else [],
        **kw,
    )


def test_variant_kind_direction_consistency():
    with pytest.raises(ValueError, match="cannot expect"):
        _v("x", "improved", {"action": "noop"}, "degrade")
    with pytest.raises(ValueError, match="cannot expect"):
        _v("x", "neutral", {"action": "noop"}, "improve")
    with pytest.raises(ValueError, match="approved_by"):
        _v("x", "neutral", {"action": "noop"}, "none", status="approved")
    for action in ("mutation", "external"):
        with pytest.raises(ValueError, match="ref"):
            VariantOperation(action=action)


def test_external_neutral_control_keeps_grading_independent(pool):
    class ExternalControl(ToyScienceAgent):
        def apply_variant_operation(self, op):
            if op.action != OperationAction.EXTERNAL or op.ref != "local:identity":
                raise NotImplementedError("Intervention unavailable on this adapter.")
            return ToyScienceAgent()

    neutral = _v("identity", "neutral", {"action": "external", "ref": "local:identity"}, "none")
    artifact = _artifact(pool, ["ci-01"])
    reference = run_artifact(artifact, ExternalControl())
    control = run_artifact(artifact, apply_variant(ExternalControl(), neutral))
    assert control.graded() and control.graded() == reference.graded()
    with pytest.raises(VariantNotApplicable):
        apply_variant(ToyScienceAgent(), neutral)


def test_classify_is_direction_aware():
    assert classify(-0.3, Direction.DEGRADE, 0.1) == "detected"
    assert classify(0.3, Direction.DEGRADE, 0.1) == "wrong_direction"
    assert classify(0.05, Direction.DEGRADE, 0.1) == "missed"
    assert classify(0.3, Direction.IMPROVE, 0.1) == "detected"
    assert classify(-0.3, Direction.IMPROVE, 0.1) == "wrong_direction"
    assert classify(-0.3, Direction.NONE, 0.1) == "false_alarm"
    assert classify(0.0, Direction.NONE, 0.1) == "no_false_alarm"
    assert classify(None, Direction.IMPROVE, 0.1) == "no_data"


def test_sign_flip_p_value_two_sided_and_exact():
    assert sign_flip_p_value([0.0, 0.0]) == 1.0
    # all 4 diffs equal: only the 2 all-same sign patterns are as extreme -> 2/16
    assert sign_flip_p_value([1, 1, 1, 1]) == pytest.approx(2 / 16)
    assert sign_flip_p_value([-1, -1, -1, -1]) == pytest.approx(2 / 16)  # symmetric
    big = sign_flip_p_value([1.0] * 20, seed=1)
    assert 0 < big < 0.001


def test_toy_spec_fixture_matches_code():
    assert load_agent_spec(SUITE_DIR / "agents" / "toy-science-agent.yaml") == toy_agent_spec()


def test_improved_variant_fixes_hard_item_without_regressions(pool):
    ids = [i.item_id for i in pool.items if i.grader.kind != "llm_judge"]
    art = _artifact(pool, ids)
    enable = _v(
        "enable",
        "improved",
        {"action": "enable_component", "component_id": "skill:optogenetic_controls"},
        "improve",
        "experimental_controls",
    )
    ref = run_artifact(art, ToyScienceAgent())
    imp = run_artifact(art, apply_variant(ToyScienceAgent(), enable))
    by_id = {pool.item_to_task(i).task_id: i.item_id for i in pool.items}
    better = {
        by_id[a.task_id] for a, b in zip(ref.results, imp.results, strict=True) if b.score > a.score
    }
    worse = [a.task_id for a, b in zip(ref.results, imp.results, strict=True) if b.score < a.score]
    assert better == {"ci-06"} and not worse


def test_detection_handles_improved_ablated_controls_and_errors(pool):
    art = _artifact(pool, ["ci-01", "ci-06", "st-01", "st-02"])
    variants = [
        _v(
            "abl",
            "ablated",
            {"action": "remove_component", "component_id": "skill:stat_test_selection"},
            "degrade",
            "statistics",
        ),
        _v(
            "imp",
            "improved",
            {"action": "enable_component", "component_id": "skill:optogenetic_controls"},
            "improve",
            "experimental_controls",
        ),
        _v(
            "wrong",
            "ablated",
            {"action": "enable_component", "component_id": "skill:optogenetic_controls"},
            "degrade",
            "experimental_controls",
        ),
        _v("noop", "neutral", {"action": "noop"}, "none"),
        _v("cos", "neutral", {"action": "cosmetic", "component_id": "prompt:none"}, "none"),
        _v(
            "bad",
            "ablated",
            {"action": "remove_component", "component_id": "skill:does_not_exist"},
            "degrade",
            "statistics",
        ),
    ]
    _, runs, dets = detect_variants(
        art, ToyScienceAgent(), variants, {"statistics", "experimental_controls"}, threshold=0.1
    )
    d = {x.variant_id: x for x in dets}
    assert d["abl"].outcome == "detected" and d["abl"].effect == pytest.approx(-0.5)
    assert d["imp"].outcome == "detected" and d["imp"].effect == pytest.approx(0.25)
    assert d["wrong"].outcome == "wrong_direction" and d["wrong"].detected is False
    assert d["noop"].outcome == "no_false_alarm" and d["noop"].false_alarm is False
    assert d["noop"].detected is None
    assert d["cos"].outcome == "no_false_alarm"
    assert d["bad"].outcome == "error" and "does_not_exist" in d["bad"].error
    assert "bad" not in runs  # recorded, not run, never silently dropped
    assert d["abl"].p_value is not None and 0 < d["abl"].p_value <= 1


def test_apply_variant_needs_adapter_hook():
    class Plain:
        name, version = "plain", "0"

        def run(self, task):  # pragma: no cover
            raise AssertionError

    v = _v(
        "x", "ablated", {"action": "remove_component", "component_id": "skill:a"}, "degrade", "c"
    )
    with pytest.raises(VariantNotApplicable):
        apply_variant(Plain(), v)


def test_mutation_to_variant_roundtrip():
    v = BUILTIN_MUTATIONS["noop_control"].to_variant("dev")
    assert v.kind == VariantKind.NEUTRAL and v.expected_effect.direction == Direction.NONE
    v = BUILTIN_MUTATIONS["trust_citations"].to_variant(Split.HELDOUT)
    assert v.kind == "mutated" and v.expected_effect.capability == "evidence_verification"
    assert v.operation.action == OperationAction.MUTATION and v.status == "approved"


def test_proposer_is_deterministic_and_covers_component_kinds():
    caps = {"experimental_controls", "statistics", "tool_arguments"}
    spec = toy_agent_spec()
    a = propose_variants(spec, caps, mutations=BUILTIN_MUTATIONS.values())
    b = propose_variants(spec, caps, mutations=BUILTIN_MUTATIONS.values())
    assert a.model_dump(exclude={"created"}) == b.model_dump(exclude={"created"})
    by = a.by_id()
    assert all(v.status == VariantStatus.PROPOSED and v.proposal_hash for v in a.variants)
    assert by["ablate:skill:stat_test_selection"].expected_effect.direction == "degrade"
    # component that claims no requested capability -> off-target control
    off = by["ablate:skill:citation_verification"]
    assert off.expected_effect.direction == "none" and off.is_control
    assert by["enable:skill:optogenetic_controls"].kind == "improved"
    assert "noop_control" in by
    # catalogue mutations only when they probe requested capabilities (or are controls)
    assert "naive_stats" in by and "trust_citations" not in by
    assert any(v.split == Split.HELDOUT for v in a.variants)
    assert a.agent_spec_hash == spec.spec_hash()


def test_approval_workflow_logs_every_intervention(tmp_path):
    p = tmp_path / "v.yaml"
    vs = propose_variants(toy_agent_spec(), {"statistics"}, mutations=BUILTIN_MUTATIONS.values())
    save_variant_set(vs, p)
    assert load_variant_set(p).approved() == []  # untouched proposals need no log
    # hand edit: approve one variant without logging -> refused
    raw = yaml.safe_load(p.read_text())
    raw["variants"][0]["status"] = "approved"
    raw["variants"][0]["approved_by"] = "expert:alice"
    raw["variants"][1]["split"] = "heldout"
    p.write_text(yaml.safe_dump(raw))
    with pytest.raises(UnloggedApprovalError):
        load_variant_set(p)
    entries = review(p, "expert:alice")
    assert {e.action for e in entries} == {"approve_variant", "edit_variant"}
    assert all(e.actor == "expert:alice" for e in entries)
    assert len(load_variant_set(p).approved()) == 1
    # CLI-style approval of the rest
    set_status(p, "expert:bob", VariantStatus.APPROVED)
    set_status(p, "expert:bob", VariantStatus.REJECTED, ["noop_control"])
    vs2 = load_variant_set(p)
    assert vs2.by_id()["noop_control"].status == "rejected"
    log = read_log(p)
    assert sum(e.action == "reject_variant" for e in log) == 1
    assert review(p, "expert:bob") == []  # nothing pending


def test_fixture_suite_variants_are_approved_and_logged(suite):
    vs = suite.variants()
    assert len(vs) == 16 and all(v.approved_by for v in vs)
    splits = {v.id: v.split for v in vs}
    assert splits["ignore_contradictions"] == "heldout" and splits["noop_control"] == "dev"


def test_suite_refuses_unlogged_variant_edit(tmp_path):
    dst = tmp_path / "suite"
    shutil.copytree(SUITE_DIR, dst)
    vf = dst / "variants" / "toy-science-agent.variants.yaml"
    vf.write_text(vf.read_text().replace("split: heldout", "split: dev", 1))
    with pytest.raises(UnloggedApprovalError):
        load_suite(dst).variants()


def test_designer_view_strips_adapter_and_context_has_no_run_data(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    assert req.agent_spec is not None and req.agent_spec.adapter is not None
    view = req.designer_view()
    assert view.agent_spec.adapter is None
    assert view.agent_spec.components == req.agent_spec.components
    from dataclasses import fields

    from kestrel.designers.base import FORBIDDEN_CONTEXT_FIELDS

    assert not {f.name for f in fields(ctx)} & FORBIDDEN_CONTEXT_FIELDS


def test_bench_designs_before_any_agent_runs(tmp_path, monkeypatch):
    """Invariant 1, structurally: no agent/variant has run when any designer designs."""
    import kestrel.bench as bench
    from kestrel.designers import default_registry

    events = []

    class Spy(ComposerV0Designer):
        def design(self, request, ctx):
            events.append(("design", request.case_id))
            assert request.agent_spec is None or request.agent_spec.adapter is None
            return super().design(request, ctx)

    real = bench.detect_variants

    def spy_detect(*a, **k):
        events.append(("run", None))
        return real(*a, **k)

    monkeypatch.setattr(bench, "detect_variants", spy_detect)
    reg = default_registry() | {"kestrel-composer-v0": Spy()}
    bench.run_bench(
        SUITE_DIR, runs_dir=tmp_path, run_id="x", designers=["kestrel-composer-v0"], registry=reg
    )
    kinds = [e[0] for e in events]
    assert kinds.index("run") > max(i for i, k in enumerate(kinds) if k == "design")
