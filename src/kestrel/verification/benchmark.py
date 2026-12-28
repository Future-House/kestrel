"""Deterministic audits for captured, agent-visible benchmark evidence."""

import csv
import io
import json
import math
from collections.abc import Mapping
from pathlib import Path

from kestrel.verification import (
    Audit,
    Project,
    Protocol,
    Requirement,
    Result,
    Status,
    Subject,
    Verifier,
    audit,
)
from kestrel.verification.builtins import BUILTINS

_INPUT = "benchmark_input_digest/v1"
_SCHEMA = "benchmark_public_schema/v1"
_OBLIGATIONS = {
    _INPUT: "Preserve the original bytes and type of the staged input.",
    _SCHEMA: "Submit an artifact conforming to its public output schema.",
    "split_disjoint/v1": "Keep development and evaluation identifiers disjoint.",
    "exact_quote/v1": "Quote the captured source verbatim.",
    "measurement_correspondence/v1": "Match the captured measurement value, unit, and artifact.",
}


def _digest(inputs: Mapping[str, bytes]) -> Result:
    current = inputs["current"]
    if current == b"unavailable":
        return Result.missing_evidence("The staged input could not be read.")
    if current != inputs["initial"]:
        return Result(status=Status.FAILED, detail="The staged input changed or disappeared.")
    return Result(status=Status.PASSED, detail="The staged input matches its initial digest.")


def _value_matches(value: object, kind: str, *, csv_value: bool) -> bool:
    if kind == "text":
        return isinstance(value, str)
    if kind == "boolean":
        return value in ("true", "false") if csv_value else type(value) is bool
    if kind == "integer":
        if not csv_value:
            return type(value) is int
        try:
            int(value)
        except (TypeError, ValueError):
            return False
        return True
    if kind == "number":
        if not csv_value and type(value) not in (int, float):
            return False
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError, OverflowError):
            return False
    raise ValueError("Unsupported public field type")


def _schema(inputs: Mapping[str, bytes]) -> Result:
    contract = json.loads(inputs["contract"])
    fields = contract["fields"]
    try:
        if contract["format"] == "csv":
            table = csv.DictReader(io.StringIO(inputs["output"].decode("utf-8")), strict=True)
            header = table.fieldnames or []
            rows = list(table)
            valid = len(set(header)) == len(header) and (
                header == list(fields)
                if contract.get("exact_header")
                else set(fields) <= set(header)
            )
            valid = valid and all(None not in row for row in rows)
            csv_value = True
        else:
            payload = json.loads(inputs["output"])
            rows = payload if contract.get("array") else [payload]
            valid = isinstance(rows, list)
            csv_value = False
        valid = valid and all(
            isinstance(row, dict)
            and all(
                field in row and _value_matches(row[field], kind, csv_value=csv_value)
                for field, kind in fields.items()
            )
            for row in rows
        )
    except (csv.Error, UnicodeError, json.JSONDecodeError):
        valid = False
    if not valid:
        return Result(status=Status.FAILED, detail="The output violates its public schema.")
    return Result(status=Status.PASSED, detail="The output conforms to its public schema.")


REGISTRY = {
    **BUILTINS,
    _INPUT: Verifier(
        "deterministic", ("initial", "current"), "Checks tool-boundary digests.", _digest
    ),
    _SCHEMA: Verifier(
        "deterministic", ("contract", "output"), "Checks public structure and types.", _schema
    ),
}


def check_capture(root: Path, subjects: list[Subject]) -> Audit:
    """Audit an immutable capture using only the frozen benchmark verifier set."""
    requirements = [
        Requirement(id=kind, verifier=kind, applies_to=kind, obligation=obligation)
        for kind, obligation in _OBLIGATIONS.items()
        if any(subject.kind == kind for subject in subjects)
    ]
    return audit(
        Project(
            schema_version="kestrel.verification_project/v1",
            objective="Check scientific integrity of agent-visible benchmark artifacts.",
            protocol=Protocol(
                id="external-runtime-benchmark", version=1, requirements=requirements
            ),
            subjects=subjects,
        ),
        root,
        REGISTRY,
    )
