"""Paired counterfactual perturbations via trusted ``python:<module>:<fn>`` callables."""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import Field, JsonValue, field_validator

from kestrel.callables import load_python_callable
from kestrel.models.common import StrictModel, canonical_json
from kestrel.recipes.bundles import bundle_digest, materialize_variant_bundle, resolve_local_path
from kestrel.recipes.models import CounterfactualStep, ExpectedShift
from kestrel.recipes.steps import RecipeError, Row, UndeclaredGradingChange, get_field

COUNTERFACTUAL_MANIFEST_VERSION = "kestrel.counterfactual_manifest/v1"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class BundleFile(StrictModel):
    relpath: str
    sha256: str
    bytes: int
    text: str | None = None


@dataclass(frozen=True)
class CaseInput:
    """Read-only base case passed to a project-supplied counterfactual callable."""

    case_id: str
    row: dict[str, Any]
    bundle_dir: Path | None = None
    files: dict[str, BundleFile] = field(default_factory=dict)


class CounterfactualVariant(StrictModel):
    """One named counterfactual variant emitted by a deterministic project callable."""

    perturbation_id: str
    expected_shift: ExpectedShift
    variant_id: str | None = None
    row: dict[str, Any] | None = None
    replace_row: bool = False
    file_edits: dict[str, str | bytes | None] = Field(default_factory=dict)
    rationale: str = ""
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("perturbation_id")
    @classmethod
    def _check_perturbation_id(cls, v: str) -> str:
        if not _SLUG.match(v):
            raise ValueError(f"invalid perturbation_id {v!r}")
        return v

    @field_validator("variant_id")
    @classmethod
    def _check_variant_id(cls, v: str | None) -> str | None:
        if v is not None and not _SLUG.match(v):
            raise ValueError(f"invalid variant_id {v!r}")
        return v


class RowLineage(StrictModel):
    """Parent lineage for a derived counterfactual row."""

    variant_item_id: str
    parent_item_id: str
    perturbation_id: str
    expected_shift: ExpectedShift
    rationale: str = ""
    bundle_relpath: str | None = None
    bundle_sha256: str | None = None
    file_sha256: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class CounterfactualPairRecord(StrictModel):
    """Task-level pairing between a perturbed task and its unperturbed baseline."""

    variant_task_id: str
    baseline_task_id: str | None = None
    variant_item_id: str
    parent_case_id: str
    perturbation_id: str
    expected_shift: ExpectedShift
    rationale: str = ""
    bundle_relpath: str | None = None
    bundle_sha256: str | None = None
    file_sha256: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class CounterfactualManifest(StrictModel):
    """Versioned counterfactual pairing manifest stored in ``artifact.extra['counterfactual']``."""

    schema_version: str = COUNTERFACTUAL_MANIFEST_VERSION
    callable: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    include_baseline: bool = True
    baseline_task_ids: dict[str, str] = Field(default_factory=dict)
    pairs: list[CounterfactualPairRecord] = Field(default_factory=list)


def _bundle_files_from_row(row: Row) -> dict[str, BundleFile]:
    raw = row.get("files")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, BundleFile] = {}
    for k, v in raw.items():
        if isinstance(v, dict) and "relpath" in v and "sha256" in v and "bytes" in v:
            out[str(k)] = BundleFile.model_validate(v)
    return out


def _coerce_variant(raw: CounterfactualVariant | dict[str, Any]) -> CounterfactualVariant:
    if isinstance(raw, CounterfactualVariant):
        return raw
    if isinstance(raw, dict):
        return CounterfactualVariant.model_validate(raw)
    raise RecipeError(
        "counterfactual callable must yield CounterfactualVariant or dict, "
        f"got {type(raw).__name__}"
    )


def run_counterfactual_step(
    step: CounterfactualStep,
    rows: list[Row],
    *,
    id_field: str,
    reference_field: str,
    allow_trusted_callables: bool = False,
    bundle_root: Path | None = None,
    bundle_out: Path | None = None,
) -> tuple[list[Row], dict[str, RowLineage], dict[str, Any]]:
    """Run a trusted counterfactual callable and validate explicit parent lineage."""
    if not allow_trusted_callables:
        raise RecipeError(
            "counterfactual step uses a trusted python callable; pass "
            "allow_trusted_callables=True (--allow-trusted-callables) to execute"
        )
    if "." in id_field or "[" in id_field:
        raise RecipeError(f"counterfactual step requires a top-level id_field, got {id_field!r}")

    fn = load_python_callable(step.callable, label="counterfactual callable")
    base_ids: list[str] = []
    seen_base: set[str] = set()
    for row in rows:
        cid = get_field(row, id_field)
        if cid is None or str(cid) == "":
            raise RecipeError(f"counterfactual step: base row missing {id_field!r}")
        cid_s = str(cid)
        if cid_s in seen_base:
            raise RecipeError(f"counterfactual step: duplicate base case id {cid_s!r}")
        seen_base.add(cid_s)
        base_ids.append(cid_s)

    out_rows: list[Row] = []
    lineage: dict[str, RowLineage] = {}
    seen_ids: set[str] = set()
    shift_counts: dict[str, int] = {}
    changed_ref_count = 0

    if step.include_baseline:
        for row, cid in zip(rows, base_ids, strict=True):
            out_rows.append(copy.deepcopy(row))
            seen_ids.add(cid)

    for row, cid in zip(rows, base_ids, strict=True):
        bundle_dir: Path | None = None
        if bundle_root is not None and isinstance(row.get("bundle_relpath"), str):
            bundle_dir = resolve_local_path(
                bundle_root, row["bundle_relpath"], label="base case bundle"
            )
        case_input = CaseInput(
            case_id=cid,
            row=copy.deepcopy(row),
            bundle_dir=bundle_dir,
            files=_bundle_files_from_row(row),
        )
        emitted = fn(case_input, dict(step.params))
        if not isinstance(emitted, Iterable) or isinstance(emitted, str | bytes | dict):
            raise RecipeError(
                f"counterfactual callable {step.callable!r} must return an iterable of variants"
            )
        variants = [_coerce_variant(item) for item in emitted]
        variants.sort(key=lambda v: (v.perturbation_id, v.variant_id or ""))

        base_ref = canonical_json(get_field(row, reference_field))
        base_files = row.get("files") if isinstance(row.get("files"), dict) else {}

        for variant in variants:
            variant_id = variant.variant_id or f"{cid}__{variant.perturbation_id}"
            if variant_id in seen_base or variant_id in seen_ids:
                raise RecipeError(
                    f"counterfactual variant id {variant_id!r} collides with an existing item id"
                )
            seen_ids.add(variant_id)

            if variant.row is None:
                new_row: Row = copy.deepcopy(row)
            elif variant.replace_row:
                new_row = copy.deepcopy(variant.row)
            else:
                new_row = {**copy.deepcopy(row), **copy.deepcopy(variant.row)}
            new_row[id_field] = variant_id

            bundle_relpath: str | None = None
            b_sha: str | None = None
            f_hashes: dict[str, str] = {}
            if variant.file_edits or base_files:
                dest = (bundle_out / variant_id) if bundle_out is not None else None
                new_files = materialize_variant_bundle(
                    base_bundle_dir=bundle_dir,
                    base_files=base_files,
                    file_edits=variant.file_edits,
                    dest_dir=dest,
                )
                b_sha = bundle_digest(new_files)
                bundle_relpath = variant_id
                new_row["files"] = new_files
                new_row["bundle_relpath"] = bundle_relpath
                new_row["bundle_sha256"] = b_sha
                f_hashes = {k: str(v["sha256"]) for k, v in sorted(new_files.items())}

            new_ref = canonical_json(get_field(new_row, reference_field))
            ref_changed = new_ref != base_ref
            if ref_changed:
                changed_ref_count += 1
                if variant.expected_shift == ExpectedShift.INVARIANCE:
                    raise UndeclaredGradingChange(
                        f"counterfactual variant {variant_id!r} declared "
                        "expected_shift='invariance' "
                        f"but changed reference field {reference_field!r}"
                    )
                if not step.changes_grading_semantics:
                    raise UndeclaredGradingChange(
                        f"counterfactual variant {variant_id!r} changed reference field "
                        f"{reference_field!r} without declaring changes_grading_semantics: true"
                    )

            out_rows.append(new_row)
            shift_key = variant.expected_shift.value
            shift_counts[shift_key] = shift_counts.get(shift_key, 0) + 1
            lineage[variant_id] = RowLineage(
                variant_item_id=variant_id,
                parent_item_id=cid,
                perturbation_id=variant.perturbation_id,
                expected_shift=variant.expected_shift,
                rationale=variant.rationale,
                bundle_relpath=bundle_relpath,
                bundle_sha256=b_sha,
                file_sha256=f_hashes,
                metadata=dict(variant.metadata),
            )

    record = {
        "op": "counterfactual",
        "callable": step.callable,
        "include_baseline": step.include_baseline,
        "base_cases": len(base_ids),
        "variants_emitted": len(lineage),
        "expected_shifts": dict(sorted(shift_counts.items())),
        "changed_reference": changed_ref_count,
    }
    return out_rows, lineage, record
