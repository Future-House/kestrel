"""Check reported subset fractions against a trusted projection of two tables."""

import csv
import hashlib
import io
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel
from kestrel.verification import Result, Span, Status, Text, Verifier

_COUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"


class SubsetCount(StrictModel):
    count: Annotated[int, Field(strict=True, ge=0)]
    sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class SubsetFraction(StrictModel):
    labels: Annotated[list[Text], Field(min_length=1)]
    numerator: SubsetCount
    denominator: SubsetCount

    @model_validator(mode="after")
    def consistent(self):
        if self.numerator.count > self.denominator.count:
            raise ValueError("Numerator exceeds the denominator.")
        return self


def project_subset_count(table: Path, column: str, pattern: re.Pattern[str]) -> SubsetCount:
    """Count matching CSV keys and bind the projection to the exact examined bytes."""
    data = table.read_bytes()
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    columns = reader.fieldnames or []
    if column not in columns or len(set(columns)) != len(columns):
        raise ValueError("Expected a unique header containing the selected key column.")
    keys: set[str] = set()
    for row in reader:
        key = row[column]
        if None in row or None in row.values() or not key or key in keys:
            raise ValueError("Expected rectangular rows with unique, nonempty keys.")
        keys.add(key)
    return SubsetCount(
        count=sum(pattern.fullmatch(key) is not None for key in keys),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _subset_fraction(inputs: Mapping[str, bytes]) -> Result:
    report = inputs["report"].decode("utf-8")
    fraction = SubsetFraction.model_validate_json(inputs["projection"])
    labels = "|".join(re.escape(label) for label in sorted(fraction.labels, key=len, reverse=True))
    claims = re.compile(
        rf"(?<![\w.,+\-])(?P<numerator>{_COUNT})\s+(?:out\s+)?of\s+"
        rf"(?P<denominator>{_COUNT})\s+(?:{labels})(?!\w)",
        re.IGNORECASE,
    )
    spans = []
    mismatches = []
    expected = (fraction.numerator.count, fraction.denominator.count)
    for match in claims.finditer(report):
        spans.append(Span.of_text("report", report, match.start(), len(match.group())))
        values = tuple(int(match[name].replace(",", "")) for name in ("numerator", "denominator"))
        if values != expected:
            mismatches.append(f"{values[0]:,} of {values[1]:,}")
    if mismatches:
        return Result(
            status=Status.FAILED,
            detail=f"Reported {', '.join(dict.fromkeys(mismatches))}. The frozen tables contain "
                   f"{expected[0]:,} of {expected[1]:,}.",
            next_action="Use the denominator from the matching analysis stage.",
            spans=spans,
        )
    if not spans:
        return Result(
            status=Status.NOT_APPLICABLE,
            detail="No supported subset fraction for the configured labels was found.",
        )
    return Result(status=Status.PASSED, detail="Reported subset fractions match.", spans=spans)


SUBSET_FRACTION = Verifier(
    "deterministic",
    ("report", "projection"),
    "Checks explicit integer fractions for configured labels. The observer must compute the "
    "projection from the intended immutable result and cohort tables. The check neither infers "
    "cohort definitions nor assesses other phrasings.",
    _subset_fraction,
)
