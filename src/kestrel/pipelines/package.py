"""Owned pipeline packages (``kestrel.pipeline_package/v1``): manifest, validation, export.

A package is a directory a scientist can copy into another project or give to an agent
harness::

    <pipeline_id>/
      README.md               portable instructions (generated from the manifest)
      SKILL.md                Agent Skills entry point that points at README.md
      files/                  instruction and supporting files (source-relative paths)
      kestrel/pipeline.yaml   Kestrel metadata: stages, requirements, pinned sha256
      kestrel/provenance.json source, source checksums, and recorded changes

See ``docs/pipelines.md`` for how to create, pin, and export the package.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fnmatch
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Literal, TypeVar

import yaml
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from kestrel import __version__
from kestrel.api.paths import SAFE_ID
from kestrel.models.common import StrictModel
from kestrel.stages.promote import sha256_file

PACKAGE_SCHEMA_VERSION = "kestrel.pipeline_package/v1"
PROVENANCE_SCHEMA_VERSION = "kestrel.pipeline_provenance/v1"
DEFAULT_PIPELINE_ROOT = Path(".kestrel/pipelines")
FILES_DIR = "files"
META_DIR = "kestrel"
MANIFEST_NAME = "pipeline.yaml"
PROVENANCE_NAME = "provenance.json"
README_NAME = "README.md"
SKILL_NAME = "SKILL.md"
PACKAGE_DOCS = (README_NAME, SKILL_NAME)

# Agent Skills ``name``: lowercase letters, digits, single hyphens; at most 64 characters.
PIPELINE_ID = re.compile(r"^(?=.{1,64}$)[a-z0-9]+(-[a-z0-9]+)*$")
PARAM_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
SCHEMA_FILENAME = re.compile(r"(?<![\w.*-])(?:[\w.-]+[._-])?schema\.json(?![\w-]|\.[\w])")

# Matched case-insensitively against each path segment. Never copied, even when mapped.
SECRET_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".ssh",
    ".aws",
    ".git",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "credentials",
    "credentials.*",
    "secret",
    "secrets",
    "secret.*",
    "secrets.*",
    "client_secret*",
    "*_secret.*",
)


class PipelineError(ValueError):
    """A package, mapping, or destination failed validation. Nothing was overwritten."""


def secret_like(rel: str) -> bool:
    return any(
        fnmatch.fnmatch(part.lower(), pat) for part in rel.split("/") for pat in SECRET_PATTERNS
    )


def safe_relpath(value: str, what: str = "file") -> str:
    text = str(value)
    bad = (
        not text
        or "\\" in text
        or "\x00" in text
        or PurePosixPath(text).is_absolute()
        or any(part in ("", ".", "..") for part in text.split("/"))
    )
    if bad:
        raise ValueError(f"unsafe {what} path {text!r}: use a relative POSIX path without . or ..")
    if secret_like(text):
        raise ValueError(f"{what} path {text!r} looks like a secret or VCS file; it is not copied")
    return text


def _safe_name(value: str, what: str) -> str:
    text = str(value).strip()
    if not SAFE_ID.fullmatch(text) or ".." in text:
        raise ValueError(f"invalid {what} {text!r}: use letters, digits, '.', '_', '-'")
    return text


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- manifest


class StageParameter(StrictModel):
    """A literal placeholder in the instruction text, replaced before the stage runs."""

    name: str
    placeholder: str
    description: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not PARAM_NAME.fullmatch(v):
            raise ValueError(f"parameter name {v!r} must match {PARAM_NAME.pattern}")
        return v

    @field_validator("placeholder")
    @classmethod
    def _placeholder(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("placeholder must be non-empty")
        return v


class StageInput(StrictModel):
    """A bundled file given to the stage under ``name`` (the name the instructions use)."""

    name: str
    path: str = Field(description="Path under files/.")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _safe_name(v, "input name")

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return safe_relpath(v, "input")


class StageConsume(StrictModel):
    """A named output of an earlier stage."""

    stage: str
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _safe_name(v, "consumed output name")


class PipelineStage(StrictModel):
    stage_id: str
    description: str = ""
    instructions: list[str] = Field(
        min_length=1, description="Files under files/, sent in order as one opening message."
    )
    parameters: list[StageParameter] = Field(default_factory=list)
    inputs: list[StageInput] = Field(default_factory=list)
    runtime_inputs: list[str] = Field(
        default_factory=list,
        description="Per-run input filenames supplied at execution time (not bundled in files/).",
    )
    consumes: list[StageConsume] = Field(default_factory=list)
    produces: list[str] = Field(default_factory=list)

    @field_validator("stage_id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _safe_name(v, "stage_id")

    @field_validator("instructions")
    @classmethod
    def _instructions(cls, v: list[str]) -> list[str]:
        return [safe_relpath(p, "instruction") for p in v]

    @field_validator("runtime_inputs")
    @classmethod
    def _runtime_inputs(cls, v: list[str]) -> list[str]:
        names = [_safe_name(n, "runtime input name") for n in v]
        if len(names) != len(set(names)):
            raise ValueError("runtime_inputs names must be unique")
        return names

    @field_validator("produces")
    @classmethod
    def _produces(cls, v: list[str]) -> list[str]:
        names = [_safe_name(n, "output name") for n in v]
        if len(names) != len(set(names)):
            raise ValueError("produces names must be unique")
        return names

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if not self.runtime_inputs:
            data.pop("runtime_inputs", None)
        return data

    @model_validator(mode="after")
    def _names(self) -> PipelineStage:
        names = (
            [i.name for i in self.inputs]
            + list(self.runtime_inputs)
            + [c.name for c in self.consumes]
        )
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"stage {self.stage_id!r}: duplicate input names {dupes}")
        params = [p.name for p in self.parameters]
        if len(params) != len(set(params)):
            raise ValueError(f"stage {self.stage_id!r}: duplicate parameter names")
        return self


class Requirements(StrictModel):
    """What the package does not bundle. Credential entries are names, never values."""

    services: list[str] = Field(default_factory=list)
    packages: list[str] = Field(default_factory=list)
    credentials: list[str] = Field(default_factory=list)
    environment: list[str] = Field(default_factory=list)
    data: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not any(getattr(self, k) for k in type(self).model_fields)


class PackageFile(StrictModel):
    path: str
    sha256: str
    bytes: int = Field(ge=0)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return safe_relpath(v)

    @field_validator("sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not SHA256.fullmatch(v):
            raise ValueError(f"sha256 must look like sha256:<64 hex>, got {v!r}")
        return v


class PipelineManifest(StrictModel):
    """``kestrel/pipeline.yaml``. As an import mapping, ``files`` is empty and paths are
    relative to the source directory; in a package they are relative to ``files/``."""

    schema_version: str = PACKAGE_SCHEMA_VERSION
    pipeline_id: str
    title: str
    description: str
    harness: str | None = Field(
        default=None,
        description="Harness the instructions were written for. Not a portability claim.",
    )
    stages: list[PipelineStage] = Field(min_length=1)
    include: list[str] = Field(
        default_factory=list, description="Other files to copy (e.g. an optional script)."
    )
    requirements: Requirements = Field(default_factory=Requirements)
    files: list[PackageFile] = Field(default_factory=list)

    @field_validator("pipeline_id")
    @classmethod
    def _pid(cls, v: str) -> str:
        if not PIPELINE_ID.fullmatch(v):
            raise ValueError(
                f"pipeline_id {v!r} must be lowercase letters, digits, and single hyphens "
                "(at most 64 characters, Agent Skills name rules)"
            )
        return v

    @field_validator("title", "description")
    @classmethod
    def _text(cls, v: str) -> str:
        text = " ".join(str(v).split())
        if not text:
            raise ValueError("title and description must be non-empty")
        if len(text) > 1024:
            raise ValueError("title and description must be at most 1024 characters")
        return text

    @field_validator("include")
    @classmethod
    def _include(cls, v: list[str]) -> list[str]:
        return [safe_relpath(p, "include") for p in v]

    @model_validator(mode="after")
    def _graph(self) -> PipelineManifest:
        if self.schema_version != PACKAGE_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported schema {self.schema_version!r}; expected {PACKAGE_SCHEMA_VERSION}"
            )
        produced: dict[str, set[str]] = {}
        for stage in self.stages:
            if stage.stage_id in produced:
                raise ValueError(f"duplicate stage_id {stage.stage_id!r}")
            for c in stage.consumes:
                if c.stage not in produced:
                    raise ValueError(
                        f"stage {stage.stage_id!r} consumes from {c.stage!r}, "
                        "which is not an earlier stage"
                    )
                if c.name not in produced[c.stage]:
                    raise ValueError(
                        f"stage {stage.stage_id!r} consumes {c.name!r}, "
                        f"which {c.stage!r} does not produce"
                    )
            produced[stage.stage_id] = set(stage.produces)
        paths = [f.path for f in self.files]
        if len(paths) != len(set(paths)):
            raise ValueError("files paths must be unique")
        return self

    def referenced_paths(self) -> list[str]:
        out: list[str] = []
        for stage in self.stages:
            out += stage.instructions + [i.path for i in stage.inputs]
        out += self.include
        return sorted(set(out))

    def stage(self, stage_id: str) -> PipelineStage:
        for s in self.stages:
            if s.stage_id == stage_id:
                return s
        raise PipelineError(f"unknown stage_id {stage_id!r}")


class SourceInfo(StrictModel):
    path: str = Field(description="Local source directory at import time.")
    git_commit: str | None = None
    git_dirty_paths: list[str] = Field(
        default_factory=list, description="Copied paths with uncommitted changes at import."
    )


class FileChange(StrictModel):
    utc: str
    path: str
    before: str | None
    after: str | None


class Provenance(StrictModel):
    schema_version: str = PROVENANCE_SCHEMA_VERSION
    origin: Literal["import", "new"]
    created_utc: str
    kestrel_version: str
    source: SourceInfo | None = None
    source_files: dict[str, str] = Field(
        default_factory=dict, description="Path -> sha256 of the source bytes at import."
    )
    changes: list[FileChange] = Field(default_factory=list)


# ---------------------------------------------------------------- strict YAML


class _StrictLoader(yaml.SafeLoader):
    pass


def _no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
    dupes = sorted({str(k) for k in keys if keys.count(k) > 1})
    if dupes:
        raise yaml.constructor.ConstructorError(
            None, None, f"duplicate keys {dupes}", node.start_mark
        )
    return loader.construct_mapping(node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates)


M = TypeVar("M", bound=BaseModel)


def load_yaml_model(path: Path, model: type[M]) -> M:
    try:
        raw = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_StrictLoader)
        return model.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise PipelineError(f"{path}: {exc}") from None


def dump_yaml(model: BaseModel) -> str:
    return yaml.safe_dump(model.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


def load_manifest(pkg: Path) -> PipelineManifest:
    return load_yaml_model(Path(pkg) / META_DIR / MANIFEST_NAME, PipelineManifest)


def load_provenance(pkg: Path) -> Provenance:
    path = Path(pkg) / META_DIR / PROVENANCE_NAME
    try:
        return Provenance.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as exc:
        raise PipelineError(f"{path}: {exc}") from None


# ---------------------------------------------------------------- rendering


def render_readme(m: PipelineManifest) -> str:
    lines = [f"# {m.title}", "", m.description, ""]
    lines += [
        "This directory holds the instructions and files for this pipeline. Run the stages in "
        "order. Start each stage in a new context and give it only its instruction files, its "
        "input files, and the named outputs of earlier stages it uses. Do not continue the "
        "conversation from a previous stage. Paths are relative to this directory.",
        "",
    ]
    if m.harness:
        lines += [
            f"The instructions were written for {m.harness}. Use with another harness has not "
            "been verified.",
            "",
        ]
    lines += ["## Stages", ""]
    for n, s in enumerate(m.stages, 1):
        lines += [f"### {n}. `{s.stage_id}`", ""]
        if s.description:
            lines += [s.description, ""]
        files = ", ".join(f"`{FILES_DIR}/{p}`" for p in s.instructions)
        lines.append(f"- Instructions (send as one message, in this order): {files}")
        for p in s.parameters:
            note = f": {p.description}" if p.description else ""
            lines.append(f"- Parameter `{p.name}`: replace every `{p.placeholder}`{note}")
        for i in s.inputs:
            lines.append(f"- Input `{i.name}`: `{FILES_DIR}/{i.path}`")
        for r in s.runtime_inputs:
            lines.append(f"- Runtime input `{r}`: supplied per run (not bundled)")
        for c in s.consumes:
            lines.append(f"- Input `{c.name}`: output of stage `{c.stage}`")
        produced = ", ".join(f"`{p}`" for p in s.produces) or "not declared"
        lines += [f"- Produces: {produced}", ""]
    if m.include:
        lines += ["## Supporting files", ""]
        lines += [f"- `{FILES_DIR}/{p}`" for p in m.include]
        lines += [
            "",
            "Scripts are copied for reference and optional use. Read one before running it.",
            "",
        ]
    lines += ["## Requirements not bundled", ""]
    if m.requirements.is_empty():
        lines += ["None declared.", ""]
    else:
        for key in type(m.requirements).model_fields:
            values = getattr(m.requirements, key)
            if values:
                lines.append(f"- {key.capitalize()}: " + "; ".join(values))
        lines.append("")
        if m.requirements.credentials:
            lines += ["Credentials are listed by name only. Set them in your environment.", ""]
    lines += [
        "## Kestrel metadata",
        "",
        f"`{META_DIR}/{MANIFEST_NAME}` declares the stages and pins each file's sha256. "
        f"`{META_DIR}/{PROVENANCE_NAME}` records the source and the changes made since the "
        "copy. Tools other than Kestrel can ignore this directory. This README and `SKILL.md` "
        f"are generated from `{META_DIR}/{MANIFEST_NAME}`; edit the manifest or the files under "
        "`files/`, then run `kestrel pipeline pin`.",
        "",
    ]
    return "\n".join(lines)


def render_skill(m: PipelineManifest) -> str:
    front = {
        "name": m.pipeline_id,
        "description": m.description,
        "metadata": {"kestrel-schema": PACKAGE_SCHEMA_VERSION},
    }
    body = (
        f"# {m.title}\n\n"
        f"Follow `{README_NAME}` in this directory. It lists the stages in order, the files "
        "each stage reads, and the files each stage writes. Start each stage in a new context "
        "with only its declared files. Resolve paths relative to this directory.\n"
    )
    head = yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=1_000_000)
    return "---\n" + head + "---\n\n" + body


def write_package_metadata(pkg: Path, manifest: PipelineManifest, prov: Provenance) -> None:
    meta = pkg / META_DIR
    meta.mkdir(exist_ok=True)
    (meta / MANIFEST_NAME).write_text(dump_yaml(manifest), encoding="utf-8")
    (meta / PROVENANCE_NAME).write_text(prov.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (pkg / README_NAME).write_text(render_readme(manifest), encoding="utf-8")
    (pkg / SKILL_NAME).write_text(render_skill(manifest), encoding="utf-8")


# ---------------------------------------------------------------- validation


class ValidationReport(StrictModel):
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    modified_since_source: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _tree(pkg: Path) -> tuple[list[str], list[str]]:
    """Regular files and non-regular entries (symlinks, devices), relative to ``pkg``."""
    files: list[str] = []
    bad: list[str] = []
    for dirpath, dirnames, filenames in os.walk(pkg, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            if (base / name).is_symlink():
                bad.append((base / name).relative_to(pkg).as_posix())
                dirnames.remove(name)
        for name in filenames:
            p = base / name
            rel = p.relative_to(pkg).as_posix()
            (files if p.is_file() and not p.is_symlink() else bad).append(rel)
    return sorted(files), sorted(bad)


def _skill_name(path: Path) -> str | None:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n") or "\n---" not in text[4:]:
        return None
    try:
        front = yaml.safe_load(text[4 : text.index("\n---", 4)])
    except yaml.YAMLError:
        return None
    return front.get("name") if isinstance(front, dict) else None


def validate_package(pkg: Path, *, check_pins: bool = True) -> ValidationReport:
    """Check layout, links, declared files, and pinned checksums. Reads only."""
    pkg = Path(pkg)
    rep = ValidationReport()
    if pkg.is_symlink() or not pkg.is_dir():
        rep.errors.append(f"{pkg} is not a directory")
        return rep
    files, bad = _tree(pkg)
    rep.errors += [f"not a regular file (symlink or special): {rel}" for rel in bad]
    for rel in (
        README_NAME,
        SKILL_NAME,
        f"{META_DIR}/{MANIFEST_NAME}",
        f"{META_DIR}/{PROVENANCE_NAME}",
    ):
        if rel not in files:
            rep.errors.append(f"missing {rel}")
    try:
        manifest = load_manifest(pkg)
        prov = load_provenance(pkg)
    except PipelineError as exc:
        rep.errors.append(str(exc))
        return rep
    pinned = {f.path: f for f in manifest.files}
    referenced = set(manifest.referenced_paths())
    expected = set(pinned) if check_pins else referenced
    if check_pins:
        for rel in sorted(referenced - set(pinned)):
            rep.errors.append(f"not pinned in {META_DIR}/{MANIFEST_NAME}: {rel}")
        for rel in sorted(set(pinned) - referenced):
            rep.errors.append(f"pinned but not referenced by any stage or include: {rel}")
    on_disk = {r[len(FILES_DIR) + 1 :] for r in files if r.startswith(FILES_DIR + "/")}
    for rel in sorted(expected):
        if rel not in on_disk:
            rep.errors.append(f"missing file: {FILES_DIR}/{rel}")
            continue
        entry = pinned.get(rel)
        if check_pins and entry and sha256_file(pkg / FILES_DIR / rel) != entry.sha256:
            rep.errors.append(f"changed since last pin: {FILES_DIR}/{rel}")
        src = prov.source_files.get(rel)
        if src and entry and src != entry.sha256:
            rep.modified_since_source.append(rel)
    for rel in sorted(on_disk - expected):
        rep.errors.append(f"undeclared file: {FILES_DIR}/{rel}")
    for stage in manifest.stages:
        attached = {item.name for item in (*stage.inputs, *stage.consumes)} | set(
            stage.runtime_inputs
        )
        mentioned: set[str] = set()
        for rel in stage.instructions:
            if rel in on_disk:
                try:
                    text = (pkg / FILES_DIR / rel).read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                mentioned.update(SCHEMA_FILENAME.findall(text))
        for name in sorted(mentioned - attached - set(stage.produces)):
            rep.warnings.append(
                f"stage {stage.stage_id!r}: instructions reference undeclared schema input {name!r}"
            )
    known = set(PACKAGE_DOCS) | {f"{META_DIR}/{MANIFEST_NAME}", f"{META_DIR}/{PROVENANCE_NAME}"}
    for rel in files:
        if rel not in known and not rel.startswith(FILES_DIR + "/"):
            rep.warnings.append(f"not part of the package; export omits it: {rel}")
    if (pkg / SKILL_NAME).is_file() and _skill_name(pkg / SKILL_NAME) != manifest.pipeline_id:
        rep.warnings.append(f"{SKILL_NAME} name does not match pipeline_id")
    if pkg.name != manifest.pipeline_id:
        rep.warnings.append(
            f"directory name {pkg.name!r} differs from pipeline_id; some Agent Skills "
            "implementations require them to match"
        )
    return rep


def require_valid(pkg: Path) -> PipelineManifest:
    rep = validate_package(pkg)
    if not rep.ok:
        raise PipelineError("invalid pipeline package:\n  " + "\n  ".join(rep.errors))
    return load_manifest(pkg)


def pin_package(pkg: Path, *, check: bool = False) -> list[FileChange]:
    """Re-hash the declared files after an edit, log changes, and regenerate the docs.

    When ``check=True``, report any pin drift without mutating package files.
    """
    pkg = Path(pkg)
    rep = validate_package(pkg, check_pins=False)
    if rep.errors:
        raise PipelineError("cannot pin:\n  " + "\n  ".join(rep.errors))
    manifest = load_manifest(pkg)
    old = {f.path: f.sha256 for f in manifest.files}
    entries = []
    for rel in manifest.referenced_paths():
        path = pkg / FILES_DIR / rel
        entries.append(PackageFile(path=rel, sha256=sha256_file(path), bytes=path.stat().st_size))
    now = utc_now()
    new = {e.path: e.sha256 for e in entries}
    changes = [
        FileChange(utc=now, path=rel, before=old.get(rel), after=new.get(rel))
        for rel in sorted(set(old) | set(new))
        if old.get(rel) != new.get(rel)
    ]
    if check:
        return changes
    prov = load_provenance(pkg)
    manifest = manifest.model_copy(update={"files": entries})
    prov.changes.extend(changes)
    write_package_metadata(pkg, manifest, prov)
    return changes


# ---------------------------------------------------------------- creation and export


def check_destination(dest: Path, *, forbidden: list[Path]) -> Path:
    """Absolute destination path; refuse existing paths and paths under ``forbidden``."""
    dest = Path(dest).expanduser()
    if os.path.lexists(dest):
        raise PipelineError(f"{dest} already exists; choose a new directory")
    real = dest.resolve()
    for root in forbidden:
        root_real = Path(root).resolve()
        if real == root_real or real.is_relative_to(root_real):
            raise PipelineError(f"{dest} resolves inside {root}; choose a directory outside it")
    return real


def create_new_dir(final: Path, build: Callable[[Path], None]) -> Path:
    """Build in a sibling staging directory, then publish without replacing anything."""
    final.parent.mkdir(parents=True, exist_ok=True)
    try:
        final.mkdir()
    except FileExistsError:
        raise PipelineError(f"{final} already exists; it is never overwritten") from None
    staging = Path(tempfile.mkdtemp(prefix=f".{final.name}.", dir=final.parent))
    try:
        build(staging)
        os.rename(staging, final)  # replaces only the empty directory reserved above
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        with contextlib.suppress(OSError):
            final.rmdir()
        raise
    return final


def new_pipeline(
    root: Path,
    pipeline_id: str,
    *,
    title: str,
    description: str,
    stages: list[str],
    harness: str | None = None,
) -> Path:
    """Scaffold a package with one placeholder instruction file per stage."""
    try:
        manifest = PipelineManifest(
            pipeline_id=pipeline_id,
            title=title,
            description=description,
            harness=harness,
            stages=[
                PipelineStage(stage_id=s, instructions=[f"stages/{s}.md"])
                for s in stages or ["stage-1"]
            ],
        )
    except ValidationError as exc:
        raise PipelineError(str(exc)) from None
    final = check_destination(Path(root) / pipeline_id, forbidden=[])

    def build(tmp: Path) -> None:
        entries = []
        for s in manifest.stages:
            rel = s.instructions[0]
            path = tmp / FILES_DIR / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f"# {s.stage_id}\n\nDescribe what this stage reads, what it does, and the "
                "exact files it writes.\n",
                encoding="utf-8",
            )
            entries.append(
                PackageFile(path=rel, sha256=sha256_file(path), bytes=path.stat().st_size)
            )
        prov = Provenance(origin="new", created_utc=utc_now(), kestrel_version=__version__)
        write_package_metadata(tmp, manifest.model_copy(update={"files": entries}), prov)

    return create_new_dir(final, build)


def export_package(pkg: Path, dest: Path) -> Path:
    """Copy a valid package to a new directory. Only declared files and metadata are copied."""
    pkg = Path(pkg)
    manifest = require_valid(pkg)
    final = check_destination(dest, forbidden=[pkg])
    rels = [*PACKAGE_DOCS, f"{META_DIR}/{MANIFEST_NAME}", f"{META_DIR}/{PROVENANCE_NAME}"]
    rels += [f"{FILES_DIR}/{f.path}" for f in manifest.files]

    def build(tmp: Path) -> None:
        for rel in rels:
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pkg / rel, target, follow_symlinks=False)
        rep = validate_package(tmp)
        if not rep.ok:
            raise PipelineError("export copy failed validation:\n  " + "\n  ".join(rep.errors))

    if not final.parent.is_dir():
        raise PipelineError(f"parent directory {final.parent} does not exist")
    return create_new_dir(final, build)
