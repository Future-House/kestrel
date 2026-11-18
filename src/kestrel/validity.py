"""Objective validity checks shared by metrics and the composer.

CAUTION (research design): the Kestrel composer filters candidates with these same
checks, so it passes the corresponding integrity metrics *by construction*. Those
metrics are useful as regression checks and for scoring other designers, but they are
not independent evidence for the Kestrel method. Independent evidence must come from
held-out mutation detection and expert judgments (see docs/research_plan.md).
"""

from __future__ import annotations

import re
from itertools import combinations

from kestrel.execution.graders import normalize
from kestrel.models import EvalTask, GraderKind

_TOKEN = re.compile(r"[a-z0-9]+")
_DIGITS = re.compile(r"\d+")

# Near-duplicate heuristic (v1): digit-insensitive token Jaccard >= 0.95.
# Catches copies that differ only in numbers (e.g. "30%" vs "31%") without collapsing
# templated items that differ in entities (e.g. gene symbols). Known limitation: tasks
# whose *only* difference is numeric (e.g. parameterized calculations) are flagged.
DEDUP_THRESHOLD = 0.95


def tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.casefold()))


def dedup_tokens(text: str) -> set[str]:
    return {_DIGITS.sub("#", t) for t in tokens(text)}


def task_text(task: EvalTask) -> str:
    ctx = " ".join(str(v) for v in task.context.values())
    return f"{task.prompt} {ctx}"


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 1.0


def near_duplicate_pairs(
    tasks: list[EvalTask], threshold: float = DEDUP_THRESHOLD
) -> list[tuple[str, str, float]]:
    toks = [(t.task_id, dedup_tokens(task_text(t))) for t in tasks]
    out = []
    for (ia, ta), (ib, tb) in combinations(toks, 2):
        s = jaccard(ta, tb)
        if s >= threshold:
            out.append((ia, ib, round(s, 3)))
    return out


def answer_leaked(task: EvalTask) -> bool:
    """Reference answer appears verbatim in the prompt/context (excluding MC options).

    Only applied to non-trivial free-text references (>= 4 chars) to avoid false hits
    on answers like 'yes' or single letters. Closed-label tasks (the reference is one of the
    task's ``options``, e.g. yes/no/maybe) are exempt: the label set is public by design and
    instructions legitimately name it (v2 of ``integrity.answer_leakage_rate``).
    """
    if task.options and task.reference in task.options:
        return False
    if task.grader.kind in {
        GraderKind.MULTIPLE_CHOICE,
        GraderKind.TOOL_CALL_PREDICATE,
        GraderKind.CODE_STATIC_CHECK,
        GraderKind.KEYWORD_RUBRIC,
    }:
        return False
    refs = task.reference if isinstance(task.reference, list) else [task.reference]
    text = normalize(task_text(task))
    return any(isinstance(r, str) and len(normalize(r)) >= 4 and normalize(r) in text for r in refs)


def ground_truth_problems(task: EvalTask) -> list[str]:
    """Structural ground-truth consistency checks (not correctness of the science)."""
    k, p = task.grader.kind, task.grader.params
    probs = []
    if k == GraderKind.MULTIPLE_CHOICE:
        if not task.options:
            probs.append("multiple_choice without options")
        elif task.reference not in task.options:
            probs.append("reference not among options")
        elif len(set(task.options)) != len(task.options):
            probs.append("duplicate options")
    if k == GraderKind.EXACT_MATCH and task.reference in (None, "", []):
        probs.append("exact_match without reference")
    if k == GraderKind.NUMERIC_TOLERANCE and not isinstance(task.reference, int | float):
        probs.append("numeric_tolerance with non-numeric reference")
    if k == GraderKind.KEYWORD_RUBRIC and not p.get("groups"):
        probs.append("keyword_rubric without groups")
    if k == GraderKind.TOOL_CALL_PREDICATE and not p.get("tool"):
        probs.append("tool_call_predicate without tool")
    return probs
