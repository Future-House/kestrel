"""Frozen pair registration, eligibility rubric, and coverage accounting."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from kestrel.models.common import StrictModel
from kestrel.reviews.models import Criterion, Identifier, Instructions, Rubric, digest

PAIR_KIND = "registered_comparison_pair"
Hash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


def _unmodified(value: str) -> str:
    if value != value.strip():
        raise ValueError("pair identifiers and normalized identities cannot have outer whitespace")
    return value


PairKey = Annotated[
    str, StringConstraints(min_length=1, max_length=4000), AfterValidator(_unmodified)
]


class Pair(StrictModel):
    reference_id: PairKey
    candidate_id: PairKey
    coverage_group: PairKey
    reference_identity: PairKey | None
    candidate_identity: PairKey | None

    @property
    def identity(self) -> str:
        if self.reference_identity is None or self.candidate_identity is None:
            return "unresolved"
        return "match" if self.reference_identity == self.candidate_identity else "different"


class ComparabilityGate(StrictModel):
    schema_version: Literal["kestrel.comparability_gate/v1"]
    join_rule: Instructions
    identity_rule: Instructions
    scoring_unit: Literal["pair"]
    coverage_unit: Instructions
    eligibility_criteria: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)
    ]
    minimum_usable_coverage: int = Field(strict=True, ge=1)
    input_sha256: dict[Instructions, Hash] = Field(min_length=1)
    pairs: dict[Identifier, Pair]

    @model_validator(mode="after")
    def distinct_pairs(self):
        if len({(p.reference_id, p.candidate_id) for p in self.pairs.values()}) != len(self.pairs):
            raise ValueError("register each distinct reference/candidate pair exactly once")
        return self


def has_gate(comparison) -> bool:
    return isinstance(comparison, dict) and "gate" in comparison


def registered_gate(comparison) -> ComparabilityGate | None:
    if not has_gate(comparison):
        return None
    if comparison.get("schema_version") != "kestrel.frozen_comparison/v1":
        raise ValueError("comparability gate requires a frozen comparison")
    if "rubric" in comparison:
        raise ValueError("a registered gate supplies separate rubrics; omit comparison.rubric")
    return ComparabilityGate.model_validate(comparison["gate"])


ELIGIBILITY_COMMENT = (
    "Write the comment as three lines: 'Reference: <verbatim excerpt>', "
    "'Candidate: <verbatim excerpt>', and 'Rationale: <why the excerpts support this label>'."
)


def comparison_rubric(gate: ComparabilityGate, study: str, actor: str, *, outcomes: bool) -> Rubric:
    if outcomes:
        criterion = Criterion(
            id="outcome",
            instructions=(
                "Compare outcomes only for the confirmed contrast. Assume the reference statement; "
                "do not assess its truth or infer an outcome from silence. An explicit null needs "
                "affirmative wording supporting no change or effect; non-significance alone is "
                "insufficient. Describe the evidence and account for reversed comparison order."
            ),
            scale_type="nominal",
            scale={
                "agree": "Both report compatible outcomes, neither an explicit null.",
                "agree_explicit_null": "Both explicitly report a compatible null outcome.",
                "disagree": "Both report incompatible outcomes, neither an explicit null.",
                "disagree_explicit_null": "The outcomes differ and one is an explicit null.",
                "silent": "At least one side does not report an outcome for this contrast.",
                "unclear": "Reported outcomes cannot be interpreted reliably.",
            },
            require_comment=True,
            allow_not_applicable=False,
        )
    else:
        criterion = Criterion(
            id="eligibility",
            instructions=(
                "Assess only whether the two statements concern the same interpretable contrast. "
                "Ignore outcome direction and whether an outcome is reported. Use only supplied "
                "evidence; matching identities or citations alone are insufficient. "
                + ELIGIBILITY_COMMENT
                + " Study criteria: "
                + gate.eligibility_criteria
            ),
            scale_type="nominal",
            scale={
                "same_contrast": "Both statements establish the same interpretable contrast.",
                "different_contrast": "The statements establish different contrasts.",
                "underdescribed": "A required contrast element is absent from the frozen evidence.",
                "unresolved": "The available text is ambiguous; scientist resolution is needed.",
            },
            require_comment=True,
            allow_not_applicable=False,
        )
    version = digest([gate.model_dump(mode="json"), actor, criterion.model_dump(mode="json")])
    return Rubric(
        study_id=study,
        version=f"{criterion.id}-{version[7:31]}",
        status="approved",
        approved_by=actor,
        criteria=[criterion],
    )


def evidence_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for part in value.values():
            yield from evidence_strings(part)
    elif isinstance(value, list):
        for part in value:
            yield from evidence_strings(part)


def eligibility_excerpts(comment: str, reference: str, candidate) -> dict[str, str]:
    lines = comment.splitlines()
    prefixes = ("Reference:", "Candidate:", "Rationale:")
    if len(lines) != 3 or any(
        not line.startswith(p) for line, p in zip(lines, prefixes, strict=True)
    ):
        raise ValueError(ELIGIBILITY_COMMENT)
    ref, claim, rationale = (
        line[len(p) :].strip() for line, p in zip(lines, prefixes, strict=True)
    )
    if not ref or ref not in reference:
        raise ValueError("Reference excerpt was not found in the frozen reference statement.")
    if not claim or not any(claim in text for text in evidence_strings(candidate)):
        raise ValueError("Candidate excerpt was not found in the frozen candidate evidence.")
    if not rationale:
        raise ValueError("Eligibility requires a rationale for the contrast label.")
    return {"reference": ref, "candidate": claim}


def coverage_report(gate: ComparabilityGate, rows: dict[str, dict], *, human: bool) -> dict:
    pairs = {}
    counts: Counter = Counter()
    confirmed, possible = set(), set()
    for key, pair in sorted(gate.pairs.items()):
        row = rows.get(key, {})
        review = row.get("status")
        label = row.get("score") if review == "scored" else None
        identity = pair.identity
        if identity == "different":
            status = "different_contrast"
        elif identity == "unresolved":
            status = "unresolved_mapping"
        elif review == "error":
            status = "failed_review"
        elif human and label:
            status = label
        else:
            status = "pending_confirmation" if label else "pending_review"
        counts[("identity", identity)] += 1
        counts[("status", status)] += 1
        if status == "same_contrast":
            confirmed.add(pair.coverage_group)
        if status not in {"different_contrast", "underdescribed"}:
            possible.add(pair.coverage_group)
        pairs[key] = {
            **pair.model_dump(mode="json"),
            "identity_status": identity,
            "eligibility_status": status,
            "review_status": review,
            "review_label": label,
        }
    minimum = gate.minimum_usable_coverage
    return {
        "status": "ready"
        if len(confirmed) >= minimum
        else ("blocked" if len(possible) < minimum else "pending"),
        "schema_version": "kestrel.comparison_coverage/v1",
        "scoring_unit": gate.scoring_unit,
        "coverage_unit": gate.coverage_unit,
        "minimum_usable_coverage": minimum,
        "joined_candidates": len(pairs),
        "resolved_identity_matches": counts["identity", "match"],
        "known_different_contrasts": counts["status", "different_contrast"],
        "underdescribed_contrasts": counts["status", "underdescribed"],
        "unresolved_mappings": counts["identity", "unresolved"],
        "pending_eligibility_reviews": sum(
            counts["status", s] for s in ("pending_review", "pending_confirmation", "unresolved")
        ),
        "failed_eligibility_reviews": counts["status", "failed_review"],
        "confirmed_comparable_pairs": counts["status", "same_contrast"],
        "confirmed_coverage": len(confirmed),
        "optimistic_upper_bound": len(possible),
        "confirmed_groups": sorted(confirmed),
        "possible_groups": sorted(possible),
        "pairs": pairs,
    }


def outcome_report(rows: list[dict]) -> dict:
    counts = Counter(r["score"] for r in rows if r["status"] == "scored")
    agree = counts["agree"] + counts["agree_explicit_null"]
    denominator = agree + counts["disagree"] + counts["disagree_explicit_null"]
    return {
        "scoring_denominator": denominator,
        "agreement": agree / denominator if denominator else None,
        "missing_outcomes": counts["silent"]
        + counts["unclear"]
        + sum(r["status"] == "missing" for r in rows),
        "score_counts": dict(counts),
    }
