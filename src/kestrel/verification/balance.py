"""Check a selected claim of directional balance after equal allocation of ties."""

import csv
import io
from collections.abc import Mapping
from typing import Annotated

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel
from kestrel.verification import NumericComparison, Result, Span, Status, Text, Verifier


class BalanceClaim(StrictModel):
    """A reviewer binds a specific claim and threshold to a named result row."""

    claim: Text
    row_column: Text
    row_value: Text
    lower_column: Text
    higher_column: Text
    tie_column: Text
    total_column: Text
    tolerance_pp: Annotated[int, Field(strict=True, ge=0, lt=50)]

    @property
    def count_columns(self) -> tuple[str, str, str, str]:
        return self.lower_column, self.higher_column, self.tie_column, self.total_column

    @model_validator(mode="after")
    def distinct_columns(self):
        if len({self.row_column, *self.count_columns}) != 5:
            raise ValueError("The row key and four count columns must be distinct.")
        return self


def _read_counts(table: bytes, binding: BalanceClaim) -> tuple[int, int, int, int]:
    reader = csv.DictReader(io.StringIO(table.decode("utf-8-sig"), newline=""), strict=True)
    header = reader.fieldnames or []
    required = {binding.row_column, *binding.count_columns}
    if len(set(header)) != len(header) or not required <= set(header):
        raise ValueError("Expected a unique header with the row key and four count columns.")
    matches = []
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Expected rectangular count evidence.")
        if row[binding.row_column] == binding.row_value:
            matches.append(row)
    if len(matches) != 1:
        raise ValueError("The selected row must occur exactly once.")
    fields = [matches[0][column].strip() for column in binding.count_columns]
    if any(not value.isascii() or not value.isdecimal() for value in fields):
        raise ValueError("Count fields must be nonnegative integers.")
    lower, higher, ties, total = map(int, fields)
    if total == 0 or lower + higher + ties != total:
        raise ValueError("A positive total must equal lower plus higher plus ties.")
    return lower, higher, ties, total


def _balance_claim(inputs: Mapping[str, bytes]) -> Result:
    binding = BalanceClaim.model_validate_json(inputs["binding"])
    report = inputs["report"].decode("utf-8")
    start = report.find(binding.claim)
    if start < 0:
        return Result(
            status=Status.NOT_APPLICABLE,
            detail="The selected claim is absent from the captured report.",
        )
    if report.find(binding.claim, start + 1) >= 0:
        return Result.missing_evidence("The selected claim must occur exactly once in the report.")
    span = Span.of_text("report", report, start, len(binding.claim))
    try:
        lower, higher, ties, total = _read_counts(inputs["table"], binding)
    except (ValueError, csv.Error) as exc:
        return Result.missing_evidence(str(exc), spans=[span])

    # Use doubled counts for exact arithmetic even when the number of ties is odd.
    lower_share = 50 * (2 * lower + ties) / total
    higher_share = 50 * (2 * higher + ties) / total
    within_tolerance = 50 * abs(lower - higher) <= binding.tolerance_pp * total
    detail = (
        f"{binding.row_value}: {lower:,} lower, {higher:,} higher and {ties:,} tied "
        f"out of {total:,}. Equal allocation gives {lower_share:.2f}% lower and "
        f"{higher_share:.2f}% higher. The balance criterion is within "
        f"{binding.tolerance_pp} percentage points of 50%."
    )
    return Result(
        status=Status.PASSED if within_tolerance else Status.FAILED,
        detail=detail,
        next_action=None if within_tolerance else "Report the reproduced directional shares.",
        comparisons=[
            NumericComparison(
                name="Lower share after equal tie allocation (%)",
                reported=50,
                reproduced=lower_share,
                absolute_tolerance=binding.tolerance_pp,
                within_tolerance=within_tolerance,
            ),
        ],
        spans=[span],
    )


PAIRED_DIRECTION_BALANCE = Verifier(
    "deterministic",
    ("report", "table", "binding"),
    "Checks a reviewer-selected assertion of balance after equal tie allocation against one "
    "configured table row and threshold. The reviewer binds the exact wording and counts. "
    "The check covers the selected arithmetic. Claim discovery, validation of the count method, "
    "and biological interpretation need separate evidence.",
    _balance_claim,
)
