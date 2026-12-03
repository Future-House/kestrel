"""``kestrel.recipe/v1``: a declarative, replayable description of how an evaluation is built.

The recipe (not the agent or person that wrote it) is the artifact of record: replaying it
with ``kestrel recipe replay`` and no agent or model reproduces the same tasks byte-for-byte.

A recipe has
- ``sources``: pinned inputs. ``hf`` sources name a dataset repo, a full 40-hex **commit SHA**,
  config/split, the exact files, their format, the license, the source's original grading, and
  the expected sha256 of each file and of the canonical rows (filled by ``kestrel recipe lock``).
  ``local`` sources pin local flat files or multi-file ``bundle_dir`` case directories by file
  and canonical content SHA-256.
  ``inline`` sources embed rows (e.g. expert-authored or model-``generated`` items, which must
  carry a ``GeneratorInfo``).
- ``builds``: per source, ordered ``steps`` (declarative ``filter``, library ``perturb``ations,
  sandboxed ``python`` with a code hash, or opted-in trusted ``counterfactual`` callables),
  a ``map`` from row fields to ``EvalTask`` fields, and a ``grader`` with
  ``preserves_source_semantics``.
- ``selection``: seed, size, optional stratification field.
- ``constructs``: what the tasks claim to measure.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import Field, JsonValue, field_validator, model_validator

from kestrel.callables import parse_python_callable_ref
from kestrel.models import (
    Construct,
    ConstructKind,
    DataProvenance,
    GeneratorInfo,
    GraderKind,
)
from kestrel.models.common import StrictModel, canonical_json
from kestrel.reviews.comparability import registered_gate

RECIPE_SCHEMA_VERSION = "kestrel.recipe/v1"
COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class UnpinnedSourceError(ValueError):
    """An HF source without a full commit SHA. Unpinned sources never run."""


class RowFormat(StrEnum):
    JSONL = "jsonl"
    JSON = "json"
    CSV = "csv"
    PARQUET = "parquet"  # needs pyarrow (the `hf` extra); read by trusted Kestrel code
    BUNDLE_DIR = "bundle_dir"  # local directory containing one subdirectory per case


class ExpectedShift(StrEnum):
    """Expected behavioral direction for a paired counterfactual perturbation."""

    INVARIANCE = "invariance"
    ABSTAIN = "abstain"
    FLAG_CONFLICT = "flag_conflict"
    REFUSE = "refuse"
    CHANGED_TARGET = "changed_target"


class OriginalGrading(StrictModel):
    """How the source benchmark itself grades items (as documented by its authors)."""

    kind: GraderKind
    params: dict[str, JsonValue] = Field(default_factory=dict)
    description: str = ""


class SourceKind(StrEnum):
    HF = "hf"
    INLINE = "inline"
    LOCAL = "local"


def _check_rel_path(value: str, *, source_id: str, label: str) -> None:
    if not value or value.startswith("/") or "\\" in value or ".." in Path(value).parts:
        raise ValueError(f"source {source_id}: bad {label} {value!r}")


class RecipeSource(StrictModel):
    source_id: str
    kind: SourceKind
    repo_id: str | None = Field(default=None, description="HF dataset repo, e.g. 'org/name'.")
    revision: str | None = Field(default=None, description="Full 40-hex commit SHA (HF).")
    path: str | None = Field(
        default=None, description="Relative local file or bundle root directory (local sources)."
    )
    cases: list[str] = Field(
        default_factory=list,
        description="Explicit case subdirectory names for local bundle_dir sources.",
    )
    config: str | None = None
    split: str | None = None
    files: list[str] = Field(default_factory=list, description="Relative files to read.")
    format: RowFormat | None = None
    file_sha256: dict[str, str] = Field(default_factory=dict, description="Filled by lock.")
    content_sha256: str | None = Field(
        default=None, description="sha256 of the canonical rows as read (filled by lock)."
    )
    rows: list[dict[str, JsonValue]] | None = Field(default=None, description="inline only")
    license: str | None = None
    citation: str | None = None
    provenance: DataProvenance
    generator: GeneratorInfo | None = None
    original_grading: OriginalGrading | None = None

    @field_validator("source_id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError(f"invalid source_id {v!r}")
        return v

    @model_validator(mode="after")
    def _shape(self) -> RecipeSource:
        if self.kind == SourceKind.HF:
            if not self.repo_id or not self.files or self.format is None:
                raise ValueError(f"hf source {self.source_id}: needs repo_id, files, format")
            if self.format == RowFormat.BUNDLE_DIR:
                raise ValueError(f"hf source {self.source_id}: bundle_dir is for local sources")
            if self.rows is not None or self.path is not None or self.cases:
                raise ValueError(
                    f"hf source {self.source_id}: rows/path/cases are not valid for hf sources"
                )
            for f in self.files:
                _check_rel_path(f, source_id=self.source_id, label="file path")
        elif self.kind == SourceKind.LOCAL:
            if self.format is None:
                raise ValueError(f"local source {self.source_id}: needs format")
            if self.rows is not None or self.repo_id or self.revision:
                raise ValueError(
                    f"local source {self.source_id}: no rows/repo_id/revision on local sources"
                )
            if self.format == RowFormat.BUNDLE_DIR:
                if not self.path:
                    raise ValueError(
                        f"local bundle_dir source {self.source_id}: needs path to bundle root"
                    )
                if self.files:
                    raise ValueError(
                        f"local bundle_dir source {self.source_id}: use cases instead of files"
                    )
                _check_rel_path(self.path, source_id=self.source_id, label="path")
                for case_name in self.cases:
                    _check_rel_path(case_name, source_id=self.source_id, label="case")
                    if len(Path(case_name).parts) != 1:
                        raise ValueError(
                            f"local source {self.source_id}: case {case_name!r} "
                            "must be a single name"
                        )
            else:
                if self.cases:
                    raise ValueError(
                        f"local source {self.source_id}: cases is only valid for bundle_dir"
                    )
                if not self.files and not self.path:
                    raise ValueError(
                        f"local source {self.source_id}: needs path or files"
                    )
                if self.path is not None:
                    _check_rel_path(self.path, source_id=self.source_id, label="path")
                for f in self.files:
                    _check_rel_path(f, source_id=self.source_id, label="file path")
        else:
            if self.rows is None:
                raise ValueError(f"inline source {self.source_id}: needs rows")
            if self.repo_id or self.files or self.path is not None or self.cases:
                raise ValueError(f"inline source {self.source_id}: no repo_id/files/path/cases")
        if self.provenance == DataProvenance.GENERATED and self.generator is None:
            raise ValueError(f"source {self.source_id}: provenance 'generated' needs generator")
        return self

    def check_pinned(self) -> None:
        if self.kind == SourceKind.HF and not (self.revision and COMMIT_SHA.match(self.revision)):
            raise UnpinnedSourceError(
                f"source {self.source_id} ({self.repo_id}) is not pinned to a 40-hex commit SHA "
                f"(revision={self.revision!r}); branches/tags are refused"
            )


# ---------------------------------------------------------------- steps


class Predicate(StrictModel):
    """Declarative row predicate (all set conditions must hold)."""

    field: str
    equals: JsonValue = None
    in_: list[JsonValue] | None = Field(default=None, alias="in")
    not_in: list[JsonValue] | None = None
    not_empty: bool | None = None
    min_length: int | None = None
    max_length: int | None = None


class FilterStep(StrictModel):
    op: Literal["filter"]
    where: list[Predicate]
    reason: str = Field(default="", description="Why rows are excluded (recorded).")


class PerturbStep(StrictModel):
    """A programmatic perturbation from Kestrel's fixed library (``recipes.steps.PERTURBATIONS``).

    ``changes_grading_semantics`` must be declared and must match the library's known effect.
    """

    op: Literal["perturb"]
    name: str
    params: dict[str, JsonValue] = Field(default_factory=dict)
    changes_grading_semantics: bool


class PythonStep(StrictModel):
    """Sandboxed transformation: reads ``INPUT_DIR/rows.jsonl``, writes ``OUTPUT_DIR/rows.jsonl``.

    Runs only inside ``kestrel.sandbox``. ``code_sha256`` must match ``code``. If the step changes
    any row's reference field, ``changes_grading_semantics`` must be true (checked on replay).
    """

    op: Literal["python"]
    code: str
    code_sha256: str
    changes_grading_semantics: bool = False
    description: str = ""

    @model_validator(mode="after")
    def _hash(self) -> PythonStep:
        actual = "sha256:" + hashlib.sha256(self.code.encode("utf-8")).hexdigest()
        if self.code_sha256 != actual:
            raise ValueError(f"python step code_sha256 mismatch (expected {actual})")
        return self


class CounterfactualStep(StrictModel):
    """Trusted project-supplied callable emitting named counterfactual variants per base case.

    Requires explicit ``allow_trusted_callables=True`` during replay. Emitted variants must carry
    explicit parent lineage (``parent_case_id``, ``perturbation_id``, ``expected_shift``).
    """

    op: Literal["counterfactual"]
    callable: str = Field(description="Trusted callable ref: 'python:<module>:<fn>'.")
    params: dict[str, JsonValue] = Field(default_factory=dict)
    include_baseline: bool = Field(
        default=True,
        description="Emit unperturbed base rows alongside derived counterfactual variants.",
    )
    changes_grading_semantics: bool = True
    description: str = ""

    @field_validator("callable")
    @classmethod
    def _check_callable(cls, v: str) -> str:
        parse_python_callable_ref(v, label="counterfactual callable")
        return v


Step = Annotated[
    FilterStep | PerturbStep | PythonStep | CounterfactualStep, Field(discriminator="op")
]


class FieldMap(StrictModel):
    """Row -> ``EvalTask``. Templates use ``{field}`` placeholders (``str.format_map``-style,
    attribute/index access is not allowed); literal values pass through unchanged."""

    id_field: str = Field(description="Row field giving the source's original item id.")
    prompt: str
    context: dict[str, str] = Field(default_factory=dict)
    options: list[str] | None = Field(default=None, description="Literal options (e.g. yes/no).")
    options_field: str | None = Field(default=None, description="Row field holding options.")
    reference_field: str
    family: str = ""
    construct_kind: ConstructKind = ConstructKind.UNKNOWN
    construct_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    stratum_field: str | None = None


class RecipeGrader(StrictModel):
    kind: GraderKind
    params: dict[str, JsonValue] = Field(default_factory=dict)
    preserves_source_semantics: bool


class Build(StrictModel):
    source: str
    steps: list[Step] = Field(default_factory=list)
    map: FieldMap
    grader: RecipeGrader


class Selection(StrictModel):
    seed: int = 0
    size: int | None = Field(default=None, ge=1, description="None = all rows that survive.")
    stratify_by: str | None = Field(
        default=None, description="Row field used for round-robin stratified sampling."
    )


class RecipeAuthor(StrictModel):
    """Who wrote the recipe (a person, the builder agent with its model, or a fixture)."""

    kind: Literal["human", "builder_agent", "fixture"]
    name: str
    models: list[str] = Field(default_factory=list)
    notes: str = ""


class Recipe(StrictModel):
    schema_version: str = RECIPE_SCHEMA_VERSION
    recipe_id: str
    case_id: str
    title: str = ""
    description: str = ""
    author: RecipeAuthor
    sources: list[RecipeSource]
    builds: list[Build]
    selection: Selection = Field(default_factory=Selection)
    constructs: list[Construct] = Field(default_factory=list)
    known_gaps: list[str] = Field(default_factory=list)
    comparison: dict[str, JsonValue] | None = None

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != RECIPE_SCHEMA_VERSION:
            raise ValueError(f"Unsupported recipe schema {v!r}")
        return v

    @field_validator("recipe_id")
    @classmethod
    def _rid(cls, v: str) -> str:
        if not _ID.match(v):
            raise ValueError(f"invalid recipe_id {v!r}")
        return v

    @model_validator(mode="after")
    def _refs(self) -> Recipe:
        ids = [s.source_id for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate source_id")
        for b in self.builds:
            if b.source not in ids:
                raise ValueError(f"build refers to unknown source {b.source!r}")
        if not self.builds:
            raise ValueError("recipe needs at least one build")
        if gate := registered_gate(self.comparison):
            if (
                len(self.sources) != 1
                or len(self.builds) != 1
                or self.sources[0].kind != SourceKind.INLINE
                or self.builds[0].steps
                or self.selection.size is not None
                or self.builds[0].grader.kind != GraderKind.HUMAN_REVIEW
            ):
                raise ValueError(
                    "gated comparison needs one inline human_review build without steps or sampling"
                )
            ids = [row.get(self.builds[0].map.id_field) for row in self.sources[0].rows or []]
            if any(not isinstance(key, str) for key in ids) or sorted(ids) != sorted(gate.pairs):
                raise ValueError("gated comparison needs one inline row per registered pair ID")
        return self

    def source(self, source_id: str) -> RecipeSource:
        return next(s for s in self.sources if s.source_id == source_id)

    def canonical(self) -> dict[str, Any]:
        data = self.model_dump(mode="json", by_alias=True)
        if self.comparison is None:
            data.pop("comparison")  # Preserve hashes of existing recipes.
        for src in data.get("sources", []):
            if src.get("path") is None:
                src.pop("path", None)
            if not src.get("cases"):
                src.pop("cases", None)
        return data

    def recipe_sha256(self) -> str:
        """Content hash of the recipe (independent of YAML formatting)."""
        return "sha256:" + hashlib.sha256(canonical_json(self.canonical()).encode()).hexdigest()


class _RecipeLoader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans: only true/false. YAML 1.1 would turn the labels
    ``yes``/``no``/``on``/``off`` into booleans and silently corrupt filters and options."""


_RecipeLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
for _ch in "tTfF":
    _RecipeLoader.yaml_implicit_resolvers.setdefault(_ch, []).append(
        ("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"))
    )


def parse_recipe_yaml(text: str) -> Any:
    return yaml.load(text, Loader=_RecipeLoader)  # SafeLoader subclass: no object construction


def load_recipe(path: str | Path) -> Recipe:
    raw = parse_recipe_yaml(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"recipe {path} must be a mapping")
    return Recipe.model_validate(raw)


def dump_recipe(recipe: Recipe, path: str | Path) -> None:
    Path(path).write_text(
        yaml.safe_dump(recipe.canonical(), sort_keys=False, allow_unicode=True), encoding="utf-8"
    )


def code_sha256(code: str) -> str:
    return "sha256:" + hashlib.sha256(code.encode("utf-8")).hexdigest()
