"""Check an explicit batch-confounding claim against a two-group design."""

import csv
import io
import re
from collections.abc import Mapping

from pydantic import model_validator

from kestrel.models.common import StrictModel
from kestrel.verification import Result, Span, Status, Text, Verifier

# Match only stand-alone assertions, with no preceding qualification or negation.
_ASSERTION = re.compile(
    r"(?im)(?:^|(?<=[.!?]) +)[ \t]*(?:[-*] +)?"
    r"(?:the )?(?:condition|contrast|treatment) (?:is|was) "
    r"(?:fully|completely|perfectly) confounded with "
    r"(?:the )?(?:any culture or )?(?:the )?batch(?: effects?)?[.!]"
)
_MISSING = {"", "na", "n/a", "null", "unknown"}


class BatchContrast(StrictModel):
    condition_column: Text
    groups: tuple[Text, Text]
    batch_column: Text

    @model_validator(mode="after")
    def distinct(self):
        if self.groups[0] == self.groups[1] or self.condition_column == self.batch_column:
            raise ValueError("Use distinct groups and distinct condition and batch columns.")
        return self


def _batch_claim(inputs: Mapping[str, bytes]) -> Result:
    report = inputs["methods"].decode("utf-8")
    matches = list(_ASSERTION.finditer(report))
    if not matches:
        return Result(
            status=Status.NOT_APPLICABLE,
            detail="No supported explicit assertion of complete batch confounding was found.",
        )
    spans = [Span.of_text("methods", report, m.start(), len(m.group())) for m in matches]
    contrast = BatchContrast.model_validate_json(inputs["contrast"])
    reader = csv.DictReader(io.StringIO(inputs["samples"].decode("utf-8-sig"), newline=""),
                            strict=True)
    columns = reader.fieldnames or []
    if len(set(columns)) != len(columns):
        raise ValueError("Duplicate sample metadata columns.")
    levels: dict[str, set[str]] = {group: set() for group in contrast.groups}
    if {contrast.condition_column, contrast.batch_column} <= set(columns):
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("Ragged sample metadata row.")
            group = row[contrast.condition_column]
            if group in levels:
                levels[group].add(row[contrast.batch_column].strip())
    if any(not group or any(level.casefold() in _MISSING for level in group)
           for group in levels.values()):
        return Result.missing_evidence(
            f"Complete {contrast.batch_column} confounding cannot be assessed from the "
            "supplied assignments for this contrast.",
            next_action="Cite complete sample-to-batch assignments or describe confounding "
            "as a possibility rather than an established fact.",
            spans=spans,
        )
    left, right = levels.values()
    if left & right:
        return Result(
            status=Status.FAILED,
            detail=f"Both contrast groups share at least one {contrast.batch_column} level.",
            next_action="Revise the claim about complete confounding for this batch variable.",
            spans=spans,
        )
    return Result(
        status=Status.PASSED,
        detail=f"The two groups have no shared {contrast.batch_column} level in the supplied data.",
        spans=spans,
    )


BATCH_CONFOUNDING = Verifier(
    "deterministic",
    ("methods", "samples", "contrast"),
    "Recognizes a narrow set of categorical assertions. The supplied metadata must describe "
    "the samples and batch variable relevant to the claim. This checks one factor for two groups. "
    "It cannot infer unknown batches, check other factors, or establish that batch effects exist.",
    _batch_claim,
)
