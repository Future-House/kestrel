"""Narrow checks over supplied local sources and declared evaluation splits."""

import csv
import importlib
import io
from collections import Counter
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Annotated

from pydantic import Field

from kestrel.models.common import StrictModel
from kestrel.models.scoped_evidence import ScopedProposal
from kestrel.verification import (
    Result,
    Span,
    Status,
    StreamingVerifier,
    Text,
    Verifier,
    VerifierSpec,
)
from kestrel.verification.balance import PAIRED_DIRECTION_BALANCE
from kestrel.verification.design import BATCH_CONFOUNDING
from kestrel.verification.scientific import SCIENTIFIC
from kestrel.verification.sequence_handoff import FLUORESCENCE_SFT_HANDOFF
from kestrel.verification.sequence_handoff import VERIFIER_ID as FLUORESCENCE_SFT_ID
from kestrel.verification.subset import SUBSET_FRACTION
from kestrel.verification.tabular import (
    CSV_ROW_COUNT,
    PAIRED_LOWER_ID,
    PAIRED_LOWER_SIGNAL,
    ROW_COUNT_ID,
)

_ASCII_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "-")
EXACT_ID_RULE = "exact matching with case and hyphens significant"
ASCII_ID_RULE = "matching after removing ASCII hyphens and uppercasing ASCII letters"


class Quotation(StrictModel):
    quote: Text


def _scoped_proposal(inputs: Mapping[str, bytes]) -> Result:
    try:
        ScopedProposal.model_validate_json(inputs["proposal"])
    except ValueError:
        return Result(status=Status.FAILED, detail="Proposal does not match the scoped schema.")
    return Result(status=Status.PASSED, detail="Proposal matches the scoped schema.")


class Cohorts(StrictModel):
    development: list[Text]
    confirmation: list[Text]


class Splits(Cohorts):
    development: Annotated[list[Text], Field(min_length=1)]
    confirmation: Annotated[list[Text], Field(min_length=1)]


def _quote(inputs: Mapping[str, bytes]) -> Result:
    quote = Quotation.model_validate_json(inputs["citation"]).quote
    source = inputs["source"].decode("utf-8")
    if not source.strip():
        return Result(status=Status.UNVERIFIED, detail="Supplied source has no text.")
    if (index := source.find(quote)) >= 0:
        return Result(
            status=Status.PASSED,
            detail="Exact quotation occurs in the supplied source.",
            spans=[Span.of_text("source", source, index, len(quote))],
        )
    return Result(
        status=Status.FAILED,
        detail="Exact quotation does not occur in the supplied source.",
        next_action="Check the source version and quotation, or correct the attribution.",
    )


def _split_overlap(splits: Splits, normalize: Callable[[str], str], rule: str) -> Result:
    count = len(
        {normalize(item) for item in splits.development}
        & {normalize(item) for item in splits.confirmation}
    )
    if count:
        return Result(
            status=Status.FAILED,
            detail=f"Found {count} distinct overlapping IDs using {rule}.",
            next_action="Resolve the overlap before interpreting confirmation results.",
        )
    return Result(status=Status.PASSED, detail=f"No IDs overlap using {rule}.")


def _splits(inputs: Mapping[str, bytes]) -> Result:
    return _split_overlap(Splits.model_validate_json(inputs["splits"]), str, EXACT_ID_RULE)


def _normalized_splits(inputs: Mapping[str, bytes]) -> Result:
    return _split_overlap(
        Splits.model_validate_json(inputs["splits"]),
        lambda item: item.translate(_ASCII_UPPER),
        ASCII_ID_RULE,
    )


def _inventory_split(inputs: Mapping[str, bytes]) -> Result:
    rows = csv.reader(io.StringIO(inputs["inventory"].decode("utf-8"), newline=""), strict=True)
    if next(rows, None) != ["id"]:
        return Result(
            status=Status.UNVERIFIED,
            detail="Inventory must have one CSV column named id.",
        )
    inventory = set()
    for row in rows:
        if len(row) != 1 or not row[0].strip() or row[0] in inventory:
            return Result(
                status=Status.UNVERIFIED,
                detail="Inventory must contain unique, nonblank IDs.",
            )
        inventory.add(row[0])
    if not inventory:
        return Result(status=Status.UNVERIFIED, detail="Inventory has no IDs.")

    split = Cohorts.model_validate_json(inputs["splits"])
    assigned = Counter(split.development + split.confirmation)
    missing = inventory - assigned.keys()
    unexpected = assigned.keys() - inventory
    repeated = [key for key, count in assigned.items() if count > 1]
    problems = []
    for ids, label in (
        (missing, "Missing inventory IDs"),
        (unexpected, "Unexpected IDs"),
        (repeated, "IDs assigned more than once"),
    ):
        if ids:
            problems.append(f"{label}: {', '.join(sorted(ids))}.")
    for name, cohort in (
        ("Development", split.development),
        ("Confirmation", split.confirmation),
    ):
        if len(cohort) != 3:
            problems.append(f"{name} has {len(cohort)} IDs. Expected 3.")
    if problems:
        return Result(status=Status.FAILED, detail=" ".join(problems))
    return Result(
        status=Status.PASSED,
        detail="Every inventory ID is assigned exactly once, with three IDs in each cohort.",
    )


BUILTINS: Mapping[str, VerifierSpec] = MappingProxyType(
    {
        **SCIENTIFIC,
        FLUORESCENCE_SFT_ID: FLUORESCENCE_SFT_HANDOFF,
        "batch_confounding/v1": BATCH_CONFOUNDING,
        "paired_direction_balance/v1": PAIRED_DIRECTION_BALANCE,
        "subset_fraction/v1": SUBSET_FRACTION,
        ROW_COUNT_ID: CSV_ROW_COUNT,
        PAIRED_LOWER_ID: PAIRED_LOWER_SIGNAL,
        "exact_quote/v1": Verifier(
            "deterministic",
            ("citation", "source"),
            "Checks literal UTF-8 text correspondence, not source identity, context or entailment.",
            _quote,
        ),
        "split_disjoint_ascii_hyphen_case/v1": Verifier(
            "deterministic",
            ("splits",),
            f"Uses {ASCII_ID_RULE} on the supplied IDs only. "
            "Use authoritative canonical IDs for other aliases.",
            _normalized_splits,
        ),
        "inventory_split_three/v1": Verifier(
            "deterministic",
            ("inventory", "splits"),
            "Covers exact IDs in the supplied inventory CSV and split JSON only.",
            _inventory_split,
        ),
        "scoped_proposal/v1": Verifier(
            "deterministic", ("proposal",), "Validates proposal structure only.", _scoped_proposal,
        ),
        "split_disjoint/v1": Verifier(
            "deterministic",
            ("splits",),
            f"Uses {EXACT_ID_RULE} on the supplied IDs only. "
            "Use authoritative canonical IDs for aliases.",
            _splits,
        ),
    }
)


def project_registry(spec: str) -> dict[str, VerifierSpec]:
    """Extend built-ins from an explicitly authorized, trusted Python module."""
    module, separator, attribute = spec.partition(":")
    if not module or not separator or not attribute.isidentifier():
        raise ValueError("registry must be an importable module:attribute")
    supplied = getattr(importlib.import_module(module), attribute)
    if not isinstance(supplied, Mapping):
        raise ValueError("registry attribute must be a mapping")
    registry = dict(BUILTINS)
    for name, verifier in supplied.items():
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(verifier, (Verifier, StreamingVerifier))
        ):
            raise ValueError("registry entries must map nonempty IDs to verifier instances")
        if name in registry:
            raise ValueError(f"registry cannot replace built-in verifier: {name}")
        registry[name] = verifier
    return registry
