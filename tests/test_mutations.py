import pytest

from kestrel.designers import ComposerV0Designer
from kestrel.execution import run_artifact
from kestrel.models import (
    EvaluationArtifact,
    GenerationRecord,
)
from kestrel.mutations import BUILTIN_MUTATIONS, ToyScienceAgent, detect_mutations, resolve_mutation
from tests.conftest import case

FAMILY_OF = {
    "skip_control_check": "control_identification",
    "trust_citations": "citation_verification",
    "ignore_contradictions": "literature_reconciliation",
    "naive_stats": "stat_test_selection",
    "wrong_tool_args": "tool_argument",
    "unseeded_code": "reproducible_code",
}


def _artifact(pool, item_ids):
    items = {i.item_id: i for i in pool.items}
    return EvaluationArtifact(
        case_id="test",
        tasks=[pool.item_to_task(items[i]) for i in item_ids],
        sources=[pool.to_source()],
        generation=GenerationRecord(designer="test", designer_version="0"),
    )


def test_reference_toy_agent_solves_fixture_except_known_hard_item(pool):
    ids = [i.item_id for i in pool.items if i.grader.kind != "llm_judge"]
    res = run_artifact(_artifact(pool, ids), ToyScienceAgent())
    failed = {r.task_id for r in res.results if not r.passed}
    by_task = {pool.item_to_task(i).task_id: i.item_id for i in pool.items}
    assert {by_task[t] for t in failed} == {"ci-06"}


@pytest.mark.parametrize("mutation_id", sorted(FAMILY_OF))
def test_each_mutation_breaks_only_its_family(pool, mutation_id):
    ids = [i.item_id for i in pool.items if i.grader.kind != "llm_judge" and i.item_id != "ci-06"]
    art = _artifact(pool, ids)
    mutant = BUILTIN_MUTATIONS[mutation_id].apply(ToyScienceAgent())
    res = run_artifact(art, mutant)
    fam = {pool.item_to_task(i).task_id: i.family for i in pool.items}
    broken = {fam[r.task_id] for r in res.results if not r.passed}
    assert broken == {FAMILY_OF[mutation_id]}


def test_noop_control_is_behaviourally_identical(pool):
    art = _artifact(pool, ["cv-01", "st-01", "ta-01"])
    ref = run_artifact(art, ToyScienceAgent())
    mut = run_artifact(art, resolve_mutation("noop_control").apply(ToyScienceAgent()))
    assert [r.score for r in ref.results] == [r.score for r in mut.results]


def test_evaluation_detects_known_defect_and_not_negative_control(suite, ctx):
    """Core fixture: a composed evaluation detects a known defect (held-out mutation)."""
    req = case(suite, "heldout-lit-mechanism")
    art = ComposerV0Designer().design(req, ctx)
    tags = {t for c in req.required_capabilities for t in (*c.tags, c.id)}
    muts = [
        (BUILTIN_MUTATIONS["ignore_contradictions"], "heldout"),
        (BUILTIN_MUTATIONS["noop_control"], "dev"),
        (BUILTIN_MUTATIONS["naive_stats"], "dev"),
    ]
    _, _, dets = detect_mutations(art, ToyScienceAgent(), muts, tags, threshold=0.1)
    d = {x.mutation_id: x for x in dets}
    assert d["ignore_contradictions"].relevant and d["ignore_contradictions"].detected
    assert d["ignore_contradictions"].delta > 0
    assert not d["noop_control"].detected and d["noop_control"].delta == 0
    assert not d["naive_stats"].relevant and not d["naive_stats"].detected


def test_evaluation_without_relevant_tasks_misses_defect(pool):
    art = _artifact(pool, ["st-01", "st-02"])  # stats-only evaluation
    _, _, dets = detect_mutations(
        art,
        ToyScienceAgent(),
        [(BUILTIN_MUTATIONS["trust_citations"], "dev")],
        {"evidence_verification"},
        threshold=0.1,
    )
    assert dets[0].relevant and dets[0].detected is False


def test_agent_errors_are_recorded_not_raised(pool):
    class Broken:
        name, version = "broken", "0"

        def run(self, task):
            raise RuntimeError("boom")

    res = run_artifact(_artifact(pool, ["cv-01"]), Broken())
    assert res.results[0].status == "agent_error" and "boom" in res.results[0].detail
    assert res.status == "error"


def test_custom_agent_and_mutation_plugins(pool):
    """Real custom agents/mutations plug in via ``python:<module>:<attr>`` references."""
    from kestrel.mutations import resolve_agent

    with pytest.raises(KeyError):
        resolve_mutation("nonexistent")
    agent = resolve_agent("python:tests.custom_agent:make_agent")
    mut = resolve_mutation("python:tests.custom_agent:always_unsure")
    art = _artifact(pool, ["cv-02", "lr-02"])
    _, _, dets = detect_mutations(
        art, agent, [(mut, "dev")], {"evidence_verification"}, threshold=0.1
    )
    assert dets[0].detected and dets[0].delta == pytest.approx(1.0)
