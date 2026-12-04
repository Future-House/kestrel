"""Deterministic verifier for recipe-built artifacts, and the scientist review gate.

``verify_replay`` inspects a replayed artifact, its recipe, and the replay report and returns a
``ReviewRecord``:

- ``failed_checks`` (hard failures) -> ``rejected``. A human cannot approve these; the recipe
  must be fixed. Examples: schema problems, unpinned sources, unknown license, recipe hash
  mismatch, a grader that claims to preserve the source's grading while the recipe changes it
  or no original grading is documented, broken ground-truth structure, verbatim answer leakage,
  missing source split.
- ``open_items`` (need a named scientist) -> ``needs_review``: license not on the allowlist, any
  declared grading change, ``generated`` sources, builds that dropped more than
  ``max_drop_fraction`` of source rows, near-duplicate tasks.
- neither -> ``verified``.

The gate (``review_gate``) decides whether ``bench``/``run-agent`` may execute an artifact:
artifacts without a review record (non-recipe designers) run as before; ``verified`` runs;
``approved`` runs only if an ``expert:<handle>`` decision covers exactly the current open items
and task digest; everything else is blocked. Kestrel never creates approvals itself.

Shares checks with ``kestrel.validity`` and the integrity metrics, so recipe-built artifacts pass
those metrics by construction: they are regression checks, not evidence (research_plan §5).
"""

from __future__ import annotations

import re
from pathlib import Path

from kestrel.execution.graders import grade_exact
from kestrel.models import (
    AgentResponse,
    DataProvenance,
    EvalTask,
    EvaluationArtifact,
    GraderKind,
    ManualIntervention,
    ReviewRecord,
    ReviewStatus,
)
from kestrel.recipes.models import COMMIT_SHA, Recipe, SourceKind
from kestrel.recipes.replay import ReplayReport, artifact_task_digest
from kestrel.reviews.comparability import has_gate
from kestrel.validity import answer_leaked, ground_truth_problems, near_duplicate_pairs

VERIFIER_VERSION = "kestrel.recipe_verifier/v1"
DEFAULT_MAX_DROP_FRACTION = 0.5
EXPERT_ACTOR = re.compile(r"^expert:[A-Za-z0-9][A-Za-z0-9._-]*$")


def normalize_license(lic: str | None) -> str | None:
    return lic.strip().casefold() if isinstance(lic, str) and lic.strip() else None


def _is_intentional_counterfactual_pair(a: EvalTask | None, b: EvalTask | None) -> bool:
    """True when two tasks are an intentional parent-child or distinct-perturbation sibling pair."""
    if a is None or b is None or a.source is None or b.source is None:
        return False
    if a.source.source_id != b.source.source_id:
        return False
    sa, sb = a.source, b.source
    # Parent-child counterfactual pair
    if sa.parent_item_id == sb.original_item_id and sa.perturbation_id:
        return True
    if sb.parent_item_id == sa.original_item_id and sb.perturbation_id:
        return True
    # Distinct counterfactual perturbations derived from the same base parent case
    return bool(
        sa.parent_item_id
        and sa.parent_item_id == sb.parent_item_id
        and sa.perturbation_id
        and sb.perturbation_id
        and sa.perturbation_id != sb.perturbation_id
    )


def verify_replay(
    artifact: EvaluationArtifact,
    recipe: Recipe,
    report: ReplayReport,
    *,
    license_allowlist: frozenset[str] | set[str],
    max_drop_fraction: float = DEFAULT_MAX_DROP_FRACTION,
) -> ReviewRecord:
    failed: list[str] = []
    open_items: list[str] = []
    allow = {normalize_license(x) for x in license_allowlist}

    # -- schema / identity
    if has_gate(recipe.comparison):
        open_items.append("comparability: approve the frozen inputs and feasibility rules")
    elif not artifact.tasks:
        failed.append("schema: artifact has no tasks")
    if artifact.recipe is None or artifact.recipe.sha256 != recipe.recipe_sha256():
        failed.append("recipe: artifact.recipe.sha256 does not match the recipe")

    # -- sources: pins, license, split, provenance
    for s in recipe.sources:
        if s.kind == SourceKind.HF:
            if not (s.revision and COMMIT_SHA.match(s.revision)):
                failed.append(f"pin: source {s.source_id} not pinned to a commit SHA")
            if not s.split:
                failed.append(f"split: source {s.source_id} does not record its split")
            if not s.content_sha256 or not s.file_sha256:
                failed.append(f"pin: source {s.source_id} has no recorded hashes (unlocked)")
        elif s.kind == SourceKind.LOCAL and (not s.content_sha256 or not s.file_sha256):
            failed.append(f"pin: source {s.source_id} has no recorded hashes (unlocked)")
        lic = normalize_license(s.license)
        if lic is None:
            failed.append(f"license: source {s.source_id} has no license")
        elif lic not in allow:
            open_items.append(f"license: {s.source_id} is {s.license!r}, not on the allowlist")
        if s.provenance == DataProvenance.GENERATED:
            open_items.append(f"generated: source {s.source_id} is model-generated; expert review")

    # -- grading semantics
    for b in recipe.builds:
        src = recipe.source(b.source)
        changing = [
            getattr(st, "name", st.op)
            for st in b.steps
            if getattr(st, "changes_grading_semantics", False)
        ]
        og = src.original_grading
        if b.grader.preserves_source_semantics:
            if og is None:
                failed.append(
                    f"grading: build on {b.source} claims preserves_source_semantics but the "
                    "source's original grading is not documented"
                )
            elif og.kind != b.grader.kind or (og.params or {}) != (b.grader.params or {}):
                failed.append(
                    f"grading: build on {b.source} claims to preserve {og.kind} grading but uses "
                    f"{b.grader.kind} {b.grader.params} (undeclared grading change)"
                )
            if changing:
                failed.append(
                    f"grading: build on {b.source} claims preserves_source_semantics but steps "
                    f"change grading semantics: {changing}"
                )
        else:
            open_items.append(
                f"grading change: build on {b.source} does not preserve the source's grading"
                + (f" (steps: {changing})" if changing else "")
            )

    # -- per-task structure (shared with validity metrics)
    by_id = {t.task_id: t for t in artifact.tasks}
    for t in artifact.tasks:
        if probs := ground_truth_problems(t):
            failed.append(f"ground_truth: {t.task_id}: {'; '.join(probs)}")
        # Unlike multiple_choice, exact_match does not translate positions or letter labels.
        # Use the same normalization and aliases as execution to test the declared answer set.
        if (
            t.grader.kind == GraderKind.EXACT_MATCH
            and t.options is not None
            and not any(grade_exact(t, AgentResponse(answer=o)).passed for o in t.options)
        ):
            failed.append(f"ground_truth: {t.task_id}: exact_match accepts none of the options")
        if answer_leaked(t):
            failed.append(f"leakage: {t.task_id}: reference appears verbatim in prompt/context")
    pairs = [
        p
        for p in near_duplicate_pairs(artifact.tasks)
        if not _is_intentional_counterfactual_pair(by_id.get(p[0]), by_id.get(p[1]))
    ]
    if pairs:
        open_items.append(f"dedup: {len(pairs)} near-duplicate task pair(s), e.g. {pairs[0][:2]}")

    # -- row loss
    for b in report.builds:
        if b["dropped_fraction"] > max_drop_fraction:
            open_items.append(
                f"rows: build on {b['source']} dropped {b['dropped_fraction']:.0%} of source rows "
                f"(> {max_drop_fraction:.0%})"
            )

    status = (
        ReviewStatus.REJECTED
        if failed
        else (ReviewStatus.NEEDS_REVIEW if open_items else ReviewStatus.VERIFIED)
    )
    return ReviewRecord(
        status=status,
        verifier_version=VERIFIER_VERSION,
        failed_checks=sorted(set(failed)),
        open_items=sorted(set(open_items)),
    )


# ---------------------------------------------------------------- review gate


class ReviewGateError(ValueError):
    pass


def review_gate(
    artifact: EvaluationArtifact, *, for_comparison_review: bool = False
) -> tuple[bool, str]:
    """Check recipe approval; gated comparisons can only execute through expert review."""
    gated = has_gate(artifact.extra.get("comparison"))
    if gated and not for_comparison_review:
        return False, "registered comparison: use coverage and expert review, not agent execution"
    r = artifact.review
    if gated and (r is None or r.status != ReviewStatus.APPROVED or artifact.recipe is None):
        return False, "registered comparison needs scientist approval of frozen inputs and rules"
    if r is None:
        return True, "no review record (not recipe-built)"
    if r.failed_checks:
        return False, f"review gate: verifier failed checks {r.failed_checks[:3]}"
    if r.status == ReviewStatus.VERIFIED:
        if r.open_items:
            return False, "review gate: status 'verified' but open items exist"
        return True, "verified: no open review items"
    if r.status == ReviewStatus.APPROVED:
        digest = artifact_task_digest(artifact)
        for d in reversed(r.decisions):
            if d.action == "approve_review":
                ok = (
                    EXPERT_ACTOR.match(d.actor)
                    and sorted(d.details.get("open_items") or []) == sorted(r.open_items)
                    and d.details.get("task_digest") == digest
                    and (not gated or d.details.get("recipe_sha256") == artifact.recipe.sha256)
                )
                if ok:
                    return True, f"approved by {d.actor}"
                return False, "review gate: approval does not cover current tasks/open items"
        return False, "review gate: status 'approved' without an approve_review decision"
    return False, f"review gate: status '{r.status}' (open items: {len(r.open_items)})"


def _decide(artifact: EvaluationArtifact, by: str, action: str, note: str) -> EvaluationArtifact:
    from kestrel.agent_session import refuse_in_agent_session

    refuse_in_agent_session(action.replace("_review", " review"))
    if not EXPERT_ACTOR.match(by):
        raise ReviewGateError(f"--by must look like 'expert:<handle>', got {by!r}")
    r = artifact.review
    if r is None:
        raise ReviewGateError("artifact has no review record; replay its recipe first")
    if action == "approve_review":
        if r.failed_checks:
            raise ReviewGateError(
                f"cannot approve: verifier failed checks {r.failed_checks}; fix the recipe"
            )
        if r.status != ReviewStatus.NEEDS_REVIEW:
            raise ReviewGateError(f"nothing to approve: status is '{r.status}'")
        new_status = ReviewStatus.APPROVED
    else:
        new_status = ReviewStatus.REJECTED
    decision = ManualIntervention(
        actor=by,
        action=action,
        target=artifact.artifact_id,
        details={
            "open_items": list(r.open_items),
            "task_digest": artifact_task_digest(artifact),
            "recipe_sha256": artifact.recipe.sha256 if artifact.recipe else None,
            "note": note,
        },
    )
    review = r.model_copy(update={"status": new_status, "decisions": [*r.decisions, decision]})
    return artifact.model_copy(update={"review": review})


def approve(artifact: EvaluationArtifact, by: str, note: str = "") -> EvaluationArtifact:
    return _decide(artifact, by, "approve_review", note)


def reject(artifact: EvaluationArtifact, by: str, note: str = "") -> EvaluationArtifact:
    return _decide(artifact, by, "reject_review", note)


def write_artifact(artifact: EvaluationArtifact, path: str | Path) -> None:
    Path(path).write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")


def replay_and_verify(
    recipe: Recipe,
    *,
    license_allowlist: frozenset[str] | set[str],
    cache_dir: str | Path = ".kestrel/cache",
    client=None,
    offline: bool = True,
    sandbox=None,
    recipe_uri: str | None = None,
    max_drop_fraction: float = DEFAULT_MAX_DROP_FRACTION,
    local_root: str | Path | None = None,
    allow_trusted_callables: bool = False,
    bundle_out: str | Path | None = None,
):
    """Replay (``replay_recipe``) then attach the verifier's ``ReviewRecord``."""
    from kestrel.recipes.replay import replay_recipe

    res = replay_recipe(
        recipe,
        cache_dir=cache_dir,
        client=client,
        offline=offline,
        sandbox=sandbox,
        recipe_uri=recipe_uri,
        local_root=local_root,
        allow_trusted_callables=allow_trusted_callables,
        bundle_out=bundle_out,
    )
    review = verify_replay(
        res.artifact,
        recipe,
        res.report,
        license_allowlist=license_allowlist,
        max_drop_fraction=max_drop_fraction,
    )
    res.artifact = res.artifact.model_copy(update={"review": review})
    return res


def check_replay(
    artifact: EvaluationArtifact,
    *,
    cache_dir: str | Path,
    base_dir: str | Path | None = None,
    allow_trusted_callables: bool = False,
) -> dict:
    """Re-replay the artifact's recipe offline and compare. Never fabricates a value:

    - no recipe -> ``{"status": "not_applicable"}``;
    - recipe file missing / hash differs / sources not cached -> ``{"status": "error"}``;
    - otherwise ``{"status": "computed", "reproducible": bool}`` (row-hash mismatch counts as
      not reproducible)."""
    from kestrel.recipes.models import load_recipe
    from kestrel.recipes.replay import HashMismatch, SourceNotCached, replay_recipe
    from kestrel.recipes.steps import RecipeError

    if artifact.recipe is None:
        return {"status": "not_applicable", "detail": "artifact has no recipe"}
    if not artifact.recipe.uri:
        return {"status": "error", "detail": "recipe has no uri; cannot replay"}
    p = Path(artifact.recipe.uri)
    if not p.is_absolute() and base_dir is not None:
        p = Path(base_dir) / p
    if not p.exists():
        return {"status": "error", "detail": f"recipe file not found: {p}"}
    recipe = load_recipe(p)
    if recipe.recipe_sha256() != artifact.recipe.sha256:
        return {"status": "error", "detail": "recipe file differs from artifact.recipe.sha256"}
    try:
        again = replay_recipe(
            recipe,
            cache_dir=cache_dir,
            offline=True,
            local_root=p.parent,
            allow_trusted_callables=allow_trusted_callables,
        ).artifact
    except HashMismatch as exc:
        return {"status": "computed", "reproducible": False, "detail": str(exc)}
    except (SourceNotCached, RecipeError, OSError) as exc:
        return {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}
    same = artifact_task_digest(again) == artifact_task_digest(artifact)
    return {
        "status": "computed",
        "reproducible": same,
        "detail": "replayed tasks and source pins identical" if same else "replay differs",
    }
