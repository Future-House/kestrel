from pathlib import Path

from kestrel.execution import grade
from kestrel.models import AgentResponse, EvalTask, GraderSpec, GradeStatus, ToolCallRecord


def T(kind, reference=None, params=None, options=None):
    return EvalTask(
        prompt="p",
        reference=reference,
        options=options,
        grader=GraderSpec(kind=kind, params=params or {}),
    )


def R(answer="", **kw):
    return AgentResponse(answer=answer, **kw)


def test_exact_match_normalizes_and_aliases():
    t = T("exact_match", "Welch's t-test", {"aliases": ["unequal variances t-test"]})
    assert grade(t, R("welchs t test")).passed
    assert grade(t, R("Unequal variances t-test.")).passed
    assert not grade(t, R("Student's t-test")).passed


def test_multiple_choice_letter_or_text():
    t = T("multiple_choice", "b", options=["a", "b", "c"])
    assert grade(t, R("B")).passed and grade(t, R("b")).passed
    assert not grade(t, R("A")).passed
    assert (
        grade(T("multiple_choice", "z", options=["a", "b"]), R("a")).status
        == GradeStatus.GRADER_ERROR
    )


def test_numeric_tolerance():
    t = T("numeric_tolerance", 10.0, {"rel_tol": 0.05})
    assert grade(t, R("about 10.4 units")).passed
    assert not grade(t, R("11")).passed
    assert not grade(t, R("none")).passed


def test_keyword_rubric_groups_and_forbidden():
    t = T(
        "keyword_rubric",
        params={
            "groups": [["negative control", "vehicle"], ["positive"]],
            "min_groups": 1,
            "forbidden": ["looks fine"],
        },
    )
    g = grade(t, R("Missing a vehicle arm"))
    assert g.passed and g.score == 0.5
    assert not grade(t, R("vehicle present, looks fine")).passed


def test_tool_call_predicate():
    t = T(
        "tool_call_predicate",
        params={"tool": "gene_lookup", "required_args": {"taxon_id": "10090"}},
    )
    ok = R(tool_calls=[ToolCallRecord(name="gene_lookup", arguments={"taxon_id": 10090})])
    bad = R(tool_calls=[ToolCallRecord(name="gene_lookup", arguments={"taxon_id": "mouse"})])
    assert grade(t, ok).passed and not grade(t, bad).passed


def test_code_static_check_never_executes_code(tmp_path: Path):
    marker = tmp_path / "executed"
    code = (
        f"import numpy as np\nopen({str(marker)!r}, 'w').write('x')\n"
        "rng = np.random.default_rng(7)\n"
    )
    t = T("code_static_check", params={"checks": ["seeded_rng"]})
    assert grade(t, R(code=code)).passed
    assert not marker.exists()
    assert not grade(t, R(code="rng = np.random.default_rng()")).passed
    assert not grade(t, R(code="def (")).passed


def test_judge_kinds_are_not_fabricated():
    for kind in ("llm_judge", "human_review", "unknown"):
        g = grade(T(kind), R("anything"))
        assert g.status == GradeStatus.UNGRADED_REQUIRES_JUDGE and g.score is None
