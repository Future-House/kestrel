"""Variant approval files and the append-only intervention log.

Workflow::

    kestrel variants propose ... --out variants.yaml     # status: proposed
    # scientist edits variants.yaml (splits, expected effects, rejects some) ...
    kestrel variants approve variants.yaml --by expert:<handle> [--id X ...]
    # or, after hand-editing status/approved_by:  kestrel variants review variants.yaml --by ...

Every approval, rejection, or content edit is appended to ``<file>.log.jsonl`` as a
``ManualIntervention``. ``load_variant_set(..., require_logged=True)`` refuses files whose
current state is not reflected in the log, so no approval can bypass the record.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

import yaml

from kestrel.agent_session import refuse_in_agent_session
from kestrel.api.files import atomic_write_text, path_lock
from kestrel.api.history import record_approved_snapshot
from kestrel.models import ManualIntervention
from kestrel.variants.models import Variant, VariantSet, VariantStatus

HEADER = (
    "# Kestrel variant approval file. Edit freely: split, expected_effect, targets, status.\n"
    "# Only variants with status 'approved' (and a named approved_by) are run.\n"
    "# After editing, run `kestrel variants review <file> --by <you>` to log your changes.\n"
)


class UnloggedApprovalError(ValueError):
    pass


def log_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + ".log.jsonl")


def save_variant_set(vs: VariantSet, path: str | Path) -> Path:
    p = Path(path)
    body = yaml.safe_dump(vs.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    atomic_write_text(p, HEADER + body)  # atomic: readers never see a half-written approval file
    return p


def read_log(path: str | Path) -> list[ManualIntervention]:
    lp = log_path(path)
    if not lp.exists():
        return []
    return [
        ManualIntervention.model_validate_json(line)
        for line in lp.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _state(v: Variant) -> dict:
    return {
        "status": v.status.value,
        "approved_by": v.approved_by,
        "content_hash": v.content_hash(),
    }


def pending_interventions(vs: VariantSet, log: list[ManualIntervention], actor: str | None = None):
    """Interventions implied by the file's current state that the log does not yet record."""
    last: dict[str, dict] = {}
    for e in log:
        last[e.target] = {k: e.details.get(k) for k in ("status", "approved_by", "content_hash")}
    out = []
    for v in vs.variants:
        state = _state(v)
        untouched = v.status == VariantStatus.PROPOSED and state["content_hash"] == v.proposal_hash
        if untouched and v.id not in last:
            continue
        if last.get(v.id) == state:
            continue
        prev = last.get(v.id)
        if v.status == VariantStatus.APPROVED and (prev is None or prev["status"] != "approved"):
            action = "approve_variant"
        elif v.status == VariantStatus.REJECTED and (prev is None or prev["status"] != "rejected"):
            action = "reject_variant"
        else:
            action = "edit_variant"
        who = v.approved_by if v.status == VariantStatus.APPROVED else actor
        if not who:
            raise UnloggedApprovalError(f"{v.id}: an actor is needed to log '{action}' (use --by)")
        edited = v.proposal_hash is not None and state["content_hash"] != v.proposal_hash
        out.append(
            ManualIntervention(
                actor=who,
                action=action,
                target=v.id,
                details={**state, "edited_after_proposal": edited},
            )
        )
    return out


def append_log(path: str | Path, entries: Iterable[ManualIntervention]) -> int:
    entries = list(entries)
    if entries:
        with log_path(path).open("a", encoding="utf-8") as fh:
            for e in entries:
                fh.write(e.model_dump_json() + "\n")
    return len(entries)


def load_variant_set(path: str | Path, *, require_logged: bool = True) -> VariantSet:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    vs = VariantSet.model_validate(raw)
    if require_logged:
        try:
            pending = pending_interventions(vs, read_log(path), actor="?")
        except UnloggedApprovalError as exc:
            raise UnloggedApprovalError(str(exc)) from exc
        if pending:
            ids = sorted({p.target for p in pending})
            raise UnloggedApprovalError(
                f"{path}: changes not in the intervention log for {ids}; "
                f"run `kestrel variants review {path} --by <you>`"
            )
    return vs


def review(path: str | Path, actor: str) -> list[ManualIntervention]:
    """Log all unlogged changes in a hand-edited approval file (scientific; humans only)."""
    refuse_in_agent_session("variants review")
    with path_lock(path):
        vs = load_variant_set(path, require_logged=False)
        entries = pending_interventions(vs, read_log(path), actor=actor)
        append_log(path, entries)
    record_approved_snapshot(path, actor)
    return entries


def set_status(
    path: str | Path,
    actor: str,
    status: VariantStatus,
    ids: Iterable[str] | None = None,
) -> list[ManualIntervention]:
    """Approve/reject variants (all proposed ones if ``ids`` is None) and log it.

    Scientific approval: refused in agent sessions (``KESTREL_AGENT_SESSION=1``).
    """
    refuse_in_agent_session(f"variants {status.value}")
    with path_lock(path):
        entries = _set_status_locked(path, actor, status, ids)
    record_approved_snapshot(path, actor)
    return entries


def _set_status_locked(
    path: str | Path, actor: str, status: VariantStatus, ids: Iterable[str] | None
) -> list[ManualIntervention]:
    vs = load_variant_set(path, require_logged=False)
    wanted = set(ids) if ids is not None else None
    known = {v.id for v in vs.variants}
    if wanted and (unknown := wanted - known):
        raise KeyError(f"unknown variant ids: {sorted(unknown)}")
    new = []
    for v in vs.variants:
        hit = v.id in wanted if wanted is not None else v.status == VariantStatus.PROPOSED
        if hit:
            v = v.model_copy(
                update={
                    "status": status,
                    "approved_by": actor if status == VariantStatus.APPROVED else None,
                }
            )
        new.append(v)
    vs = vs.model_copy(update={"variants": new})
    save_variant_set(vs, path)
    entries = pending_interventions(vs, read_log(path), actor=actor)
    append_log(path, entries)
    return entries


def intervention_summary(path: str | Path) -> dict:
    log = read_log(path)
    counts: dict[str, int] = {}
    for e in log:
        counts[e.action] = counts.get(e.action, 0) + 1
    return {
        "log": str(log_path(path)),
        "manual_interventions": len(log),
        "by_action": counts,
        "actors": sorted({e.actor for e in log}),
    }


def dump_json(vs: VariantSet) -> str:
    return json.dumps(vs.model_dump(mode="json"), indent=2)
