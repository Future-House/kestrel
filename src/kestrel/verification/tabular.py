"""Independently recompute measurements on captured tables."""

import csv
import io
import json
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path

from kestrel.verification import (
    Audit,
    Evidence,
    Project,
    Protocol,
    Requirement,
    Result,
    Status,
    Subject,
    Verifier,
    _audit,
    _capture_file,
)
from kestrel.verification.scientific import _numeric_reproduction

ROW_COUNT_ID = "csv_row_count/v1"


def _row_count(inputs: Mapping[str, bytes]) -> Result:
    try:
        profile = json.loads(inputs["profile"])
        reported = profile.get("n_rows") if isinstance(profile, dict) else None
        if type(reported) is not int or reported < 0:
            return Result(
                status=Status.UNVERIFIED,
                detail="The profile needs a nonnegative integer n_rows claim.",
            )
        rows = csv.reader(io.StringIO(inputs["table"].decode("utf-8-sig"), newline=""), strict=True)
        header = next(rows, [])
        if not header or not all(field.strip() for field in header):
            raise ValueError("invalid header")
        if len(set(header)) != len(header):
            raise ValueError("invalid header")
        reproduced = 0
        for row in rows:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError("row width differs from the header")
            reproduced += 1
    except (ValueError, csv.Error, RecursionError):
        return Result(
            status=Status.UNVERIFIED,
            detail="Expected a JSON profile and a rectangular UTF-8 CSV with a unique header.",
        )
    if reported != reproduced:
        return Result(
            status=Status.FAILED,
            detail=f"Profile reports {reported} rows. The supplied CSV contains {reproduced} rows.",
            next_action="Correct n_rows for the supplied CSV and rerun in a new directory.",
        )
    return Result(status=Status.PASSED, detail=f"Profile and CSV agree on {reproduced} rows.")


CSV_ROW_COUNT = Verifier(
    "deterministic",
    ("table", "profile"),
    "Counts CSV records after the header, skipping blank lines. This checks the whole supplied "
    "table only. Pipeline evidence records attachments and frozen outputs. Reads by the analysis "
    "code, variants, and narrative claims are outside capture.",
    _row_count,
)


def audit_stage_row_count(
    subject_id: str,
    table: Path,
    table_digest: str,
    profile: Path | None,
    profile_digest: str | None,
) -> Audit:
    """Assess only evidence whose captured bytes agree with runner-observed digests."""
    versions = {"table": (table, table_digest)}
    if profile is not None and profile_digest is not None:
        versions["profile"] = (profile, profile_digest)
    project = Project(
        schema_version="kestrel.verification_project/v1",
        objective="Check the row count in the stage handoff against the supplied table.",
        protocol=Protocol(
            id="stage-csv-row-count",
            version=1,
            requirements=[
                Requirement(
                    id="row-count",
                    applies_to="table-profile",
                    obligation="The reported n_rows must equal the CSV data row count exactly.",
                    verifier=ROW_COUNT_ID,
                    level="recommended",
                )
            ],
        ),
        subjects=[
            Subject(id=subject_id, kind="table-profile", evidence={role: role for role in versions})
        ],
    )

    def capture(role: str) -> tuple[Evidence, bytes]:
        path, expected = versions[role]
        version, data = _capture_file(path, str(path))
        if version.state == "read" and f"sha256:{version.sha256}" != expected:
            version.state = "unavailable"
            version.detail = f"Captured version differs from runner-observed {expected}."
            return version, b""
        return version, data

    return _audit(project, project.subjects, {ROW_COUNT_ID: CSV_ROW_COUNT}, capture)


PAIRED_LOWER_ID = "paired_lower_signal/v1"


def _paired_lower(inputs: Mapping[str, bytes]) -> Result:
    try:
        rows = csv.DictReader(
            io.StringIO(inputs["table"].decode("utf-8-sig"), newline=""), strict=True,
        )
        header = rows.fieldnames or []
        if len(set(header)) != len(header) or not {
            "window", "control_signal", "contrast_signal",
        } <= set(header):
            raise ValueError("Expected a unique header with window and both signal columns.")
        seen = set()
        lower = 0
        for row in rows:
            window = row["window"]
            if None in row or None in row.values() or not window.strip() or window in seen:
                raise ValueError("Expected rectangular rows with unique, nonblank window IDs.")
            seen.add(window)
            control, contrast = Decimal(row["control_signal"]), Decimal(row["contrast_signal"])
            if not control.is_finite() or not contrast.is_finite():
                raise ValueError("Expected finite paired signals.")
            lower += contrast < control
        if not seen:
            raise ValueError("Expected at least one paired window.")
    except (ValueError, InvalidOperation, csv.Error) as exc:
        return Result.missing_evidence(f"Cannot recompute paired signal. {exc}")
    return _numeric_reproduction({
        "reported": inputs["reported"],
        "reproduced": json.dumps({
            "lower": lower, "paired": len(seen), "percent_lower": 100 * lower / len(seen),
        }).encode(),
        "metrics": json.dumps([
            {"name": key, "path": [key], "absolute_tolerance": tolerance}
            for key, tolerance in (("lower", 0), ("paired", 0), ("percent_lower", 1e-9))
        ]).encode(),
    })


PAIRED_LOWER_SIGNAL = Verifier(
    "deterministic",
    ("reported", "table"),
    "Recomputes lower, paired, and percent_lower from the supplied paired-signal table. "
    "Ties remain in the denominator. It does not validate interval selection or gene regulation.",
    _paired_lower,
)
