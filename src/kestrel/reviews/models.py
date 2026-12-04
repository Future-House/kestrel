"""Study rubrics and criterion responses shared by human and model judges."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints, model_serializer, model_validator

from kestrel.api.files import sha256_bytes
from kestrel.api.paths import check_id
from kestrel.models.common import StrictModel

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
Instructions = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]
Mode = Literal["lite", "verbose"]
MAX_ROWS = 20_000


def encoded(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()


def digest(value) -> str:
    return sha256_bytes(encoded(value))


def read_json(data: bytes | str):
    def pairs(entries):
        result = {}
        for key, value in entries:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(_):
        raise ValueError("non-finite JSON number")

    return json.loads(data, object_pairs_hook=pairs, parse_constant=invalid)


class Criterion(StrictModel):
    id: Identifier
    instructions: Instructions
    scale_type: Literal["nominal", "ordinal"]
    scale: dict[str, Instructions] = Field(min_length=2, max_length=30)
    allow_missing: bool = True
    allow_not_applicable: bool = True
    require_comment: bool = False

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        # Keep existing rubric digests and replay prompts stable.
        if not self.require_comment:
            data.pop("require_comment", None)
        return data

    @model_validator(mode="after")
    def check_scale(self):
        for score in self.scale:
            if (
                not score
                or not score.isprintable()
                or score != score.strip()
                or len(score) > 80
                or score.startswith("=")
            ):
                raise ValueError("score codes must be printable text without padding or formulas")
            if score in {"missing", "not_applicable"}:
                raise ValueError("missing and not_applicable are reserved score codes")
        return self

    def response(self, score: str | None) -> str:
        if score in self.scale:
            return "scored"
        if score == "missing" and self.allow_missing:
            return "missing"
        if score == "not_applicable" and self.allow_not_applicable:
            return "not_applicable"
        raise ValueError("score is not an allowed code for this criterion")


class Rubric(StrictModel):
    schema_version: Literal["kestrel.rubric/v1"] = "kestrel.rubric/v1"
    study_id: Identifier
    version: Identifier
    status: Literal["draft", "approved"] = "draft"
    approved_by: Instructions | None = None
    criteria: list[Criterion] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_approval(self):
        if (self.status == "approved") != (self.approved_by is not None):
            raise ValueError(
                "approved_by is required for approved rubrics and forbidden for drafts"
            )
        if len({c.id for c in self.criteria}) != len(self.criteria):
            raise ValueError("criterion IDs must be unique")
        return self


def reviewer_metadata(reviewer, reviewed_at) -> tuple[str, str]:
    if not isinstance(reviewer, str) or not 1 <= len(reviewer.strip()) <= 160:
        raise ValueError("reviewer name or ID must be text (1 to 160 characters)")
    if isinstance(reviewed_at, datetime) and reviewed_at.time() == datetime.min.time():
        reviewed_at = reviewed_at.date()
    if isinstance(reviewed_at, date) and not isinstance(reviewed_at, datetime):
        return reviewer.strip(), reviewed_at.isoformat()
    if isinstance(reviewed_at, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", reviewed_at):
        try:
            return reviewer.strip(), date.fromisoformat(reviewed_at).isoformat()
        except ValueError:
            pass
    raise ValueError("review date must be a valid date (YYYY-MM-DD)")


def _scalar(value):
    return value if isinstance(value, str) or value is None else str(value)


def review_rows(rubric: Rubric, items, responses) -> list[dict]:
    """Validate editable responses from either surface, including omitted rows."""
    criteria = {c.id: c for c in rubric.criteria}
    rows = {}
    for item, criterion, score, comment, errors in responses:
        key = item, criterion
        if item not in items or criterion not in criteria:
            raise ValueError("unknown item or criterion in review response")
        if key in rows:
            raise ValueError("duplicate item and criterion in review response")
        errors = list(errors)
        if comment is not None and not isinstance(comment, str):
            errors.append("Comment must be text.")
        raw_score = score
        if type(score) in (int, float) and float(score).is_integer():
            score = str(int(score))
        status = "unanswered"
        if score is not None:
            try:
                status = criteria[criterion].response(score if isinstance(score, str) else None)
            except ValueError as exc:
                errors.append(str(exc))
        if status == "scored" and criteria[criterion].require_comment and (
            not isinstance(comment, str) or not comment.strip() or len(comment) > 4000
        ):
            errors.append("A scored result requires a rationale of 1 to 4,000 characters.")
        rows[key] = {
            "status": "error" if errors else status,
            "score": score if status == "scored" and not errors else None,
            "raw_score": _scalar(raw_score),
            "comment": _scalar(comment),
            "errors": errors,
        }
    for item in items:
        for criterion in criteria:
            rows.setdefault(
                (item, criterion),
                dict(status="row_missing", score=None, raw_score=None, comment=None, errors=[]),
            )
    return [
        {"item": item, "criterion": criterion, **row}
        for (item, criterion), row in sorted(rows.items())
    ]


def default_rubric(mode: Mode) -> Rubric:
    """Provide a versioned draft when no registered study rubric is selected."""
    if mode == "verbose":
        criterion = Criterion(
            id="trace",
            instructions="Describe the record and note any issue or missing evidence.",
            scale_type="nominal",
            scale={"no_issue": "No issue identified in this record", "issue": "Issue identified"},
        )
    else:
        criterion = Criterion(
            id="quality",
            instructions="Use the evidence to assess how well the output addresses the task.",
            scale_type="ordinal",
            scale={
                "0": "Does not address the task",
                "1": "Partly addresses the task",
                "2": "Addresses the task",
            },
        )
    return Rubric(
        study_id="kestrel-default-review", version=f"{mode}-draft-v1", criteria=[criterion]
    )


def _relative_path(path: str) -> str:
    for part in path.split("/"):
        check_id(part, "relative evidence path segment")
    return path


RelativePath = Annotated[str, StringConstraints(max_length=1000), AfterValidator(_relative_path)]


class Artifact(StrictModel):
    path: RelativePath
    label: Instructions


class ReviewableOutput(Artifact):
    """An explicitly designated human-reviewable deliverable, never inferred from handoffs."""

    context: Instructions
    inputs: list[Artifact] = Field(default_factory=list, max_length=50)


class EvidenceSelection(StrictModel):
    stage_outputs: list[ReviewableOutput] = Field(default_factory=list, max_length=100)
    final_outputs: list[ReviewableOutput] = Field(default_factory=list, max_length=100)
    task_artifact: RelativePath | None = None

    @model_validator(mode="after")
    def check_unique_outputs(self):
        paths = [x.path for x in [*self.stage_outputs, *self.final_outputs]]
        if len(paths) != len(set(paths)):
            raise ValueError("declared output paths must be unique")
        return self
