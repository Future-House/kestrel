"""Deterministic graders. No grader executes agent-produced code.

Graders that need a model or a human (``llm_judge``, ``human_review``) return
``UNGRADED_REQUIRES_JUDGE`` instead of a guessed score.
"""

from __future__ import annotations

import ast
import re
import string
from collections.abc import Callable
from dataclasses import dataclass

from kestrel.models import AgentResponse, EvalTask, GraderKind, GradeStatus


@dataclass(frozen=True)
class Grade:
    status: GradeStatus
    score: float | None = None
    passed: bool | None = None
    detail: str = ""


GraderFn = Callable[[EvalTask, AgentResponse], Grade]

_SEPARATORS = str.maketrans({c: " " for c in "-_/\u2013\u2014"})  # incl. en/em dash
_PUNCT = str.maketrans("", "", string.punctuation)


def normalize(text: str) -> str:
    """Casefold; hyphen/slash -> space; drop other punctuation; collapse whitespace."""
    return " ".join(str(text).casefold().translate(_SEPARATORS).translate(_PUNCT).split())


def _acceptable(reference: object, params: dict) -> list[str]:
    refs = reference if isinstance(reference, list) else [reference]
    refs = [*refs, *params.get("aliases", [])]
    return [normalize(r) for r in refs if r is not None]


def _binary(ok: bool, detail: str = "") -> Grade:
    return Grade(GradeStatus.GRADED, 1.0 if ok else 0.0, ok, detail)


def grade_exact(task: EvalTask, resp: AgentResponse) -> Grade:
    ok = normalize(resp.answer) in _acceptable(task.reference, task.grader.params)
    return _binary(ok)


def grade_multiple_choice(task: EvalTask, resp: AgentResponse) -> Grade:
    if not task.options or task.reference not in task.options:
        return Grade(GradeStatus.GRADER_ERROR, detail="reference not among options")
    letters = string.ascii_uppercase[: len(task.options)]
    ans = resp.answer.strip()
    if len(ans) == 1 and ans.upper() in letters:
        chosen = task.options[letters.index(ans.upper())]
    else:
        matches = [o for o in task.options if normalize(o) == normalize(ans)]
        chosen = matches[0] if matches else None
    return _binary(chosen == task.reference, f"chosen={chosen!r}")


_NUM = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


def grade_numeric(task: EvalTask, resp: AgentResponse) -> Grade:
    m = _NUM.search(resp.answer.replace(",", ""))
    if m is None or not isinstance(task.reference, int | float):
        return _binary(False, "no numeric answer" if m is None else "non-numeric reference")
    val, ref = float(m.group()), float(task.reference)
    abs_tol = float(task.grader.params.get("abs_tol", 0.0))
    rel_tol = float(task.grader.params.get("rel_tol", 0.0))
    ok = abs(val - ref) <= max(abs_tol, rel_tol * abs(ref))
    return _binary(ok, f"value={val}")


def grade_keyword_rubric(task: EvalTask, resp: AgentResponse) -> Grade:
    """Each group is a list of synonyms; a group is satisfied if any synonym appears."""
    groups = task.grader.params.get("groups") or []
    if not groups:
        return Grade(GradeStatus.GRADER_ERROR, detail="no rubric groups")
    text = normalize(resp.answer)
    hits = [any(normalize(k) in text for k in g) for g in groups]
    forbidden = [k for k in task.grader.params.get("forbidden", []) if normalize(k) in text]
    min_groups = int(task.grader.params.get("min_groups", len(groups)))
    score = sum(hits) / len(groups)
    passed = sum(hits) >= min_groups and not forbidden
    return Grade(GradeStatus.GRADED, score if not forbidden else 0.0, passed, f"hits={hits}")


def grade_tool_call(task: EvalTask, resp: AgentResponse) -> Grade:
    p = task.grader.params
    want = p.get("tool")
    required = p.get("required_args") or {}
    for call in resp.tool_calls:
        if call.name != want:
            continue
        if all(normalize(call.arguments.get(k, "")) == normalize(v) for k, v in required.items()):
            return _binary(True, f"matched call to {want}")
    return _binary(False, f"no call to {want} with {required}")


_SEED_FUNCS = {"seed", "default_rng", "manual_seed", "RandomState", "set_seed"}


def _has_seeded_rng(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            if name in _SEED_FUNCS:
                args = [*node.args, *(k.value for k in node.keywords)]
                if any(isinstance(a, ast.Constant) and isinstance(a.value, int) for a in args):
                    return True
    return False


_STATIC_CHECKS: dict[str, Callable[[ast.AST], bool]] = {"seeded_rng": _has_seeded_rng}


def grade_code_static(task: EvalTask, resp: AgentResponse) -> Grade:
    """Static (AST-only) checks on agent-produced code; the code is never executed."""
    if not resp.code:
        return _binary(False, "no code returned")
    try:
        tree = ast.parse(resp.code)
    except SyntaxError as exc:
        return _binary(False, f"syntax error: {exc.msg}")
    checks = task.grader.params.get("checks") or []
    unknown = [c for c in checks if c not in _STATIC_CHECKS]
    if unknown or not checks:
        return Grade(GradeStatus.GRADER_ERROR, detail=f"unknown/empty checks: {unknown}")
    hits = [_STATIC_CHECKS[c](tree) for c in checks]
    return Grade(
        GradeStatus.GRADED,
        sum(hits) / len(hits),
        all(hits),
        f"checks={dict(zip(checks, hits, strict=True))}",
    )


def _requires_judge(task: EvalTask, resp: AgentResponse) -> Grade:
    return Grade(GradeStatus.UNGRADED_REQUIRES_JUDGE, detail=f"grader kind {task.grader.kind}")


GRADERS: dict[GraderKind, GraderFn] = {
    GraderKind.EXACT_MATCH: grade_exact,
    GraderKind.MULTIPLE_CHOICE: grade_multiple_choice,
    GraderKind.NUMERIC_TOLERANCE: grade_numeric,
    GraderKind.KEYWORD_RUBRIC: grade_keyword_rubric,
    GraderKind.TOOL_CALL_PREDICATE: grade_tool_call,
    GraderKind.CODE_STATIC_CHECK: grade_code_static,
    GraderKind.LLM_JUDGE: _requires_judge,
    GraderKind.HUMAN_REVIEW: _requires_judge,
    GraderKind.UNKNOWN: _requires_judge,
}

OFFLINE_GRADER_KINDS = frozenset(
    k
    for k in GraderKind
    if k not in {GraderKind.LLM_JUDGE, GraderKind.HUMAN_REVIEW, GraderKind.UNKNOWN}
)

# Required params per grader kind (used by executability checks).
REQUIRED_PARAMS: dict[GraderKind, tuple[str, ...]] = {
    GraderKind.KEYWORD_RUBRIC: ("groups",),
    GraderKind.TOOL_CALL_PREDICATE: ("tool",),
    GraderKind.CODE_STATIC_CHECK: ("checks",),
}


def grade(task: EvalTask, resp: AgentResponse) -> Grade:
    try:
        return GRADERS[task.grader.kind](task, resp)
    except Exception as exc:  # grader bugs must not crash a whole run
        return Grade(GradeStatus.GRADER_ERROR, detail=f"{type(exc).__name__}: {exc}")
