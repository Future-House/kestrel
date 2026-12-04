"""Narrow checks over supplied local sources and declared evaluation splits."""

import importlib
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated

from pydantic import Field

from kestrel.models.common import StrictModel
from kestrel.verification import Result, Status, Text, Verifier
from kestrel.verification.scientific import SCIENTIFIC


class Quotation(StrictModel):
    quote: Text


class Splits(StrictModel):
    development: Annotated[list[Text], Field(min_length=1)]
    confirmation: Annotated[list[Text], Field(min_length=1)]


def _quote(inputs: Mapping[str, bytes]) -> Result:
    quote = Quotation.model_validate_json(inputs["citation"]).quote
    source = inputs["source"].decode("utf-8")
    if not source.strip():
        return Result(status=Status.UNVERIFIED, detail="Supplied source has no text.")
    if quote in source:
        return Result(status=Status.PASSED, detail="Exact quotation occurs in the supplied source.")
    return Result(
        status=Status.FAILED,
        detail="Exact quotation does not occur in the supplied source.",
        next_action="Check the source version and quotation, or correct the attribution.",
    )


def _splits(inputs: Mapping[str, bytes]) -> Result:
    splits = Splits.model_validate_json(inputs["splits"])
    count = len(set(splits.development) & set(splits.confirmation))
    if count:
        return Result(
            status=Status.FAILED,
            detail=f"{count} distinct IDs occur in both declared splits.",
            next_action="Resolve the overlap before interpreting confirmation results.",
        )
    return Result(status=Status.PASSED, detail="No exact IDs occur in both declared splits.")


BUILTINS: Mapping[str, Verifier] = MappingProxyType(
    {
        **SCIENTIFIC,
        "exact_quote/v1": Verifier(
            "deterministic",
            ("citation", "source"),
            "Checks literal UTF-8 text correspondence, not source identity, context or entailment.",
            _quote,
        ),
        "split_disjoint/v1": Verifier(
            "deterministic",
            ("splits",),
            "Checks supplied IDs only; excludes aliases, near duplicates, exposure and access.",
            _splits,
        ),
    }
)


def project_registry(spec: str) -> dict[str, Verifier]:
    """Extend built-ins from an explicitly authorized, trusted Python module."""
    module, separator, attribute = spec.partition(":")
    if not module or not separator or not attribute.isidentifier():
        raise ValueError("registry must be an importable module:attribute")
    supplied = getattr(importlib.import_module(module), attribute)
    if not isinstance(supplied, Mapping):
        raise ValueError("registry attribute must be a mapping")
    registry = dict(BUILTINS)
    for name, verifier in supplied.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(verifier, Verifier):
            raise ValueError("registry entries must map nonempty IDs to Verifier instances")
        if name in registry:
            raise ValueError(f"registry cannot replace built-in verifier: {name}")
        registry[name] = verifier
    return registry
