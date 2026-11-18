"""Callable variant workflow: propose / edit / approve / reject / review, each returning the
updated ``VariantSet``. The CLI (``kestrel variants ...``) and the local API call exactly these
functions, so validation, the intervention log, locks, and the agent-session refusal are one code
path (no parallel writer).

Scientific actions (edit, approve, reject, review) need a named actor and are refused in agent
sessions. ``propose_to_file`` is not a scientific approval: it only writes ``status: proposed``
and is allowed for agents.

Editing semantics: changing the scientific content of an *approved* variant (split, expected
effect, targets, ...) invalidates its approval: it returns to ``proposed`` and must be approved
again. The edit is logged as ``edit_variant`` by the editing actor.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from kestrel.agent_session import refuse_in_agent_session
from kestrel.api.files import path_lock
from kestrel.api.history import HistoryStore, find_workspace_root, record_approved_snapshot
from kestrel.models import AgentSpec, ManualIntervention, Split
from kestrel.variants import approval
from kestrel.variants.models import (
    _ALLOWED_DIRECTIONS,
    Direction,
    ExpectedEffect,
    Variant,
    VariantKind,
    VariantSet,
    VariantStatus,
)

# Public, JSON-friendly copy of the per-kind rule the model enforces.
ALLOWED_DIRECTIONS: dict[str, list[str]] = {
    k.value: sorted(d.value for d in dirs) for k, dirs in _ALLOWED_DIRECTIONS.items()
}

EDITABLE_FIELDS = ("split", "expected_effect", "targets", "description", "rationale")


class VariantEditError(ValueError):
    """Edit rejected; ``issues`` lists every problem (never just the first)."""

    def __init__(self, issues: list[str]) -> None:
        super().__init__("; ".join(issues))
        self.issues = issues


def issues_from(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors()]


def read_variant_set(
    path: str | Path,
) -> tuple[VariantSet, list[ManualIntervention], list[ManualIntervention]]:
    """(variant set, intervention log, pending = file changes not yet in the log)."""
    vs = approval.load_variant_set(path, require_logged=False)
    log = approval.read_log(path)
    return vs, log, approval.pending_interventions(vs, log, actor="?")


class UnreviewedChangesError(ValueError):
    """The file has changes (hand/agent edits) that no one has logged yet."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__(
            f"unreviewed changes to {ids}: review the diff and log them first "
            "(`kestrel variants review <file> --by <you>`)"
        )
        self.ids = ids


def _require_reviewed(path: str | Path) -> None:
    ids = pending_ids(path)
    if ids:
        raise UnreviewedChangesError(ids)


def pending_ids(path: str | Path) -> list[str]:
    """Variant ids whose current state differs from the log (hand/agent edits to review)."""
    vs = approval.load_variant_set(path, require_logged=False)
    log = approval.read_log(path)
    return sorted({e.target for e in approval.pending_interventions(vs, log, actor="?")})


def design_view(vs: VariantSet) -> VariantSet:
    """Dev-only projection for design mode: held-out variants removed entirely.

    Held-out variants must never reach whoever designs the evaluation (AGENTS.md invariant 1/9).
    The projection also drops the approval-log-derived hints and says so in ``notes``.
    """
    dev = [v for v in vs.variants if v.split != Split.HELDOUT]
    return vs.model_copy(
        update={
            "variants": dev,
            "notes": "DESIGN VIEW: dev variants only; held-out variants are withheld. "
            + (vs.notes if "held" not in vs.notes.lower() else ""),
        }
    )


def propose_to_file(
    out: str | Path,
    spec: AgentSpec,
    capabilities: Iterable[str],
    *,
    mutations: Iterable[Any] = (),
    force: bool = False,
) -> VariantSet:
    """Deterministic proposal (no model) written as ``status: proposed``. Not a scientific
    approval, so agents may call it. Refuses to overwrite unless ``force``."""
    from kestrel.variants.proposer import propose_variants

    out = Path(out)
    if force:
        refuse_in_agent_session("variants propose --force")  # would discard recorded approvals
    with path_lock(out):
        if out.exists() and not force:
            raise FileExistsError(f"{out} exists (approval edits would be lost)")
        vs = propose_variants(spec, capabilities, mutations=mutations)
        approval.save_variant_set(vs, out)
    ws = find_workspace_root(out)
    if ws is not None:
        HistoryStore(ws).record(out.resolve().relative_to(ws).as_posix(), out.read_bytes(), "cli")
    return vs


def propose_for_inputs(
    out: str | Path,
    *,
    suite_dir: str | Path | None = None,
    spec_path: str | Path | None = None,
    case_ids: list[str] | None = None,
    capabilities: Iterable[str] = (),
    mutation_refs: list[str] | None = None,
    force: bool = False,
) -> VariantSet:
    """What ``kestrel variants propose`` does: spec (+ suite cases' capabilities) -> proposal."""
    from kestrel.benchmarks import load_agent_spec, load_suite
    from kestrel.mutations import BUILTIN_MUTATIONS, resolve_mutation

    caps: set[str] = set(capabilities)
    agent_spec = load_agent_spec(spec_path) if spec_path else None
    if suite_dir:
        s = load_suite(suite_dir)
        agent_spec = agent_spec or s.agent_spec
        for c in s.select(case_ids=case_ids):
            caps |= c.capability_tags()
    if agent_spec is None:
        raise ValueError("need an AgentSpec (spec path, or a suite whose agent declares one)")
    if mutation_refs:
        catalogue = [resolve_mutation(m) for m in mutation_refs]
    elif agent_spec.adapter and agent_spec.adapter.kind == "toy":
        catalogue = list(BUILTIN_MUTATIONS.values())
    else:
        catalogue = []
    return propose_to_file(out, agent_spec, caps, mutations=catalogue, force=force)


def approve_variants(
    path: str | Path,
    actor: str,
    ids: Iterable[str] | None = None,
    *,
    require_reviewed: bool = False,
) -> VariantSet:
    """``require_reviewed`` (the API sets it) refuses when unlogged edits exist, so a person's
    approval is never silently stamped over someone else's unseen changes."""
    refuse_in_agent_session("variants approve")
    if require_reviewed:
        _require_reviewed(path)
    approval.set_status(path, actor, VariantStatus.APPROVED, list(ids) if ids else None)
    return approval.load_variant_set(path, require_logged=True)


def reject_variants(
    path: str | Path, actor: str, ids: Iterable[str], *, require_reviewed: bool = False
) -> VariantSet:
    refuse_in_agent_session("variants reject")
    if require_reviewed:
        _require_reviewed(path)
    approval.set_status(path, actor, VariantStatus.REJECTED, list(ids))
    return approval.load_variant_set(path, require_logged=True)


def review_variants(path: str | Path, actor: str) -> VariantSet:
    """Log hand/agent edits as ``actor``. An approved variant whose scientific content changed
    since its logged approval returns to ``proposed``: the old approval never covered the new
    content, and the edit must not be logged under the original approver's name."""
    refuse_in_agent_session("variants review")
    with path_lock(path):
        vs = approval.load_variant_set(path, require_logged=False)
        last = {e.target: e.details for e in approval.read_log(path)}
        stale = {
            v.id
            for v in vs.variants
            if v.status == VariantStatus.APPROVED
            and (prev := last.get(v.id)) is not None
            and prev.get("status") == "approved"
            and prev.get("content_hash") != v.content_hash()
        }
        if stale:
            vs = vs.model_copy(
                update={
                    "variants": [
                        v.model_copy(update={"status": VariantStatus.PROPOSED, "approved_by": None})
                        if v.id in stale
                        else v
                        for v in vs.variants
                    ]
                }
            )
            approval.save_variant_set(vs, path)
        approval.review(path, actor)
    return approval.load_variant_set(path, require_logged=True)


def edit_variant(
    path: str | Path,
    actor: str,
    variant_id: str,
    changes: Mapping[str, Any],
    *,
    require_reviewed: bool = False,
) -> VariantSet:
    """Edit split / expected_effect / targets / description / rationale of one variant.

    Validates the whole result with the backend models (every issue reported). Logged as
    ``edit_variant`` by ``actor``; an approved variant becomes ``proposed`` again.
    """
    refuse_in_agent_session("variants edit")
    unknown = sorted(set(changes) - set(EDITABLE_FIELDS))
    if unknown:
        raise VariantEditError([f"field(s) not editable: {unknown}; editable: {EDITABLE_FIELDS}"])
    if require_reviewed:
        _require_reviewed(path)
    with path_lock(path):
        vs = approval.load_variant_set(path, require_logged=False)
        current = vs.by_id().get(variant_id)
        if current is None:
            raise KeyError(f"unknown variant id: {variant_id}")
        data = current.model_dump(mode="json")
        data.update({k: v for k, v in changes.items()})
        try:
            new = Variant.model_validate(data)
        except ValidationError as exc:
            issues = issues_from(exc)
            # Field errors stop pydantic before cross-field checks run: revert the bad fields and
            # validate again so the scientist sees every problem at once, not one per attempt.
            bad = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
            retry = {k: v for k, v in data.items() if k not in bad}
            retry.update({k: v for k, v in current.model_dump(mode="json").items() if k in bad})
            try:
                Variant.model_validate(retry)
            except ValidationError as exc2:
                issues += [i for i in issues_from(exc2) if i not in issues]
            raise VariantEditError(issues) from None
        if new.content_hash() != current.content_hash():
            if new.status == VariantStatus.APPROVED:
                new = new.model_copy(update={"status": VariantStatus.PROPOSED, "approved_by": None})
            vs = vs.model_copy(
                update={"variants": [new if v.id == variant_id else v for v in vs.variants]}
            )
            approval.save_variant_set(vs, path)
            approval.append_log(
                path, approval.pending_interventions(vs, approval.read_log(path), actor)
            )
    ws = find_workspace_root(path)
    if ws is not None:
        HistoryStore(ws).record(
            Path(path).resolve().relative_to(ws).as_posix(), Path(path).read_bytes(), actor
        )
    return approval.load_variant_set(path, require_logged=False)


__all__ = [
    "ALLOWED_DIRECTIONS",
    "EDITABLE_FIELDS",
    "Direction",
    "ExpectedEffect",
    "UnreviewedChangesError",
    "VariantEditError",
    "VariantKind",
    "approve_variants",
    "design_view",
    "edit_variant",
    "pending_ids",
    "propose_for_inputs",
    "propose_to_file",
    "read_variant_set",
    "record_approved_snapshot",
    "reject_variants",
    "review_variants",
]
