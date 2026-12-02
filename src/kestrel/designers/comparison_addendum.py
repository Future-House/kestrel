"""Scientist-confirmed lookup evidence kept separate from the design decision."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from kestrel.agent_session import refuse_in_agent_session
from kestrel.designers.comparison import Text, _check_proposal
from kestrel.designers.comparison_review import read_records
from kestrel.models import ManualIntervention
from kestrel.models.common import StrictModel
from kestrel.recipes.verifier import EXPERT_ACTOR


class SearchIndex(StrictModel):
    name: Text
    version: Text


class LookupSource(StrictModel):
    id_or_url: Text
    locator: Text
    excerpt: str | None = Field(default=None, min_length=1, max_length=4000)
    excerpt_reuse_basis: Text | None = None

    @model_validator(mode="after")
    def check_excerpt(self):
        if self.excerpt is not None and (not self.excerpt.strip() or not self.excerpt_reuse_basis):
            raise ValueError("a verbatim excerpt needs a reuse basis")
        return self


class Lookup(StrictModel):
    question: Text
    query: Text | None = None
    index: SearchIndex | None = None
    retrieval_date: date
    source: LookupSource | None = None
    outcome: Literal["supports", "contradicts", "mixed", "inconclusive", "failed"]
    agent_interpretation: Text
    unresolved: Text

    @model_validator(mode="after")
    def check_evidence(self):
        if self.query is None and self.index is None:
            raise ValueError("record the actual query or the name and version of the index")
        if self.source is None and self.outcome not in {"failed", "inconclusive"}:
            raise ValueError("a consequential finding needs a source and locator")
        return self


class AddendumDraft(StrictModel):
    schema_version: Literal["kestrel.comparison_addendum_draft/v1"]
    proposal_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    lookups: list[Lookup] = Field(min_length=1, max_length=50)


class Disposition(StrEnum):
    INTERPRETATION_ONLY = "interpretation-only"
    REVISION_NEEDED = "revision-needed"
    UNRESOLVED = "unresolved"


class ConfirmedAddendum(StrictModel):
    schema_version: Literal["kestrel.comparison_addendum/v1"] = "kestrel.comparison_addendum/v1"
    draft: AddendumDraft
    scientist_confirmation: ManualIntervention


def confirm_addendum(
    directory: Path,
    draft_path: Path,
    *,
    expected: str,
    by: str,
    disposition: Disposition,
    note: str,
    relied_on: list[int],
) -> ConfirmedAddendum:
    refuse_in_agent_session("confirm comparison review evidence")
    discovery, proposal = read_records(directory)
    _check_proposal(discovery, proposal, allow_abstention=True)
    draft = AddendumDraft.model_validate_json(draft_path.read_bytes())
    if expected != proposal.sha256() or draft.proposal_digest != expected:
        raise ValueError("the current proposal, --expect, and draft must share the exact digest")
    if not EXPERT_ACTOR.fullmatch(by) or not note.strip():
        raise ValueError("confirmation needs expert:<handle> and a scientist's note")
    if len(relied_on) != len(set(relied_on)) or any(
        i < 1 or i > len(draft.lookups) for i in relied_on
    ):
        raise ValueError("--relied-on must identify distinct 1-based lookup numbers")
    return ConfirmedAddendum(
        draft=draft,
        scientist_confirmation=ManualIntervention(
            actor=by,
            action="confirm_comparison_addendum",
            target=expected,
            details={"disposition": disposition.value, "note": note, "relied_on": relied_on},
        ),
    )
