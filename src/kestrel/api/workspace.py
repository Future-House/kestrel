"""Kestrel workspaces: a real directory holding a scientist's suites, profiles, runs, history.

Layout (``kestrel workspace init``)::

    <workspace>/
      workspace.yaml          # kestrel.workspace/v1: name, created
      .gitignore              # '*'  (workspaces may hold real, permissioned data)
      AGENTS.md               # instructions for a coding agent working here (chat engine)
      suites/<suite_id>/      # suite.yaml, cases/, agents/, variants/, pools/, experts/
      profiles/  preregistrations/
      results/<run_id>/       # immutable run records (+ status.json for background jobs)
      uploads/                # scientist-attached files for workspace chat
      .kestrel/history/       # content-addressed snapshots (see kestrel.api.history)
      .kestrel/chat/          # archived chat exports (not readable by the assistant)

Workspaces may contain private data and are gitignored on creation. Fixture suites are copied in
(copy-on-edit), never edited in place. Base-install only.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, ValidationError

from kestrel import RESULTS_DIR
from kestrel.api.files import atomic_write_bytes, atomic_write_text
from kestrel.api.paths import SAFE_ID, UnsafePath, check_id, resolve_inside
from kestrel.models.common import StrictModel

WORKSPACE_SCHEMA_VERSION = "kestrel.workspace/v1"
MANIFEST_NAME = "workspace.yaml"
DEFAULT_WORKSPACE = Path(".kestrel/workspace")
SUBDIRS = (
    "suites",
    "profiles",
    "preregistrations",
    RESULTS_DIR,
    "uploads",
    ".kestrel/history",
    ".kestrel/chat",
)
UPLOADS_DIR = "uploads"
MAX_CHAT_UPLOAD_BYTES = 4 * 1024 * 1024
# Top-level directories whose files the API may read through the workspace file endpoints.
READABLE_TOP = ("suites", "profiles", "preregistrations", "proposals", "uploads")
_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


class WorkspaceError(ValueError):
    """Workspace misuse (reported by the CLI and as HTTP 4xx by the API)."""


class WorkspaceManifest(StrictModel):
    schema_version: str = WORKSPACE_SCHEMA_VERSION
    name: str
    created: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).isoformat())


def kestrel_checkout_root(path: str | Path) -> Path | None:
    """The Kestrel git checkout containing ``path`` (or None).

    A checkout is an ancestor that has ``.git`` and either ``src/kestrel/__init__.py`` or a
    pyproject.toml naming the ``fhkestrel`` distribution.
    """
    p = Path(path).expanduser().resolve()
    for cand in (p, *p.parents):
        if not (cand / ".git").exists():
            continue
        if (cand / "src" / "kestrel" / "__init__.py").is_file():
            return cand
        pp = cand / "pyproject.toml"
        if pp.is_file() and 'name = "fhkestrel"' in pp.read_text(encoding="utf-8", errors="ignore"):
            return cand
    return None


def workspace_agents_md() -> str:
    from importlib import resources

    return (
        resources.files("kestrel.api.chat")
        .joinpath("pi_assets/AGENTS.workspace.md")
        .read_text(encoding="utf-8")
    )


def init_workspace(path: str | Path, name: str | None = None) -> Path:
    root = Path(path).expanduser().resolve()
    if (root / MANIFEST_NAME).exists():
        raise WorkspaceError(f"{root} is already a workspace")
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise WorkspaceError(f"{root} exists and is not empty")
    root.mkdir(parents=True, exist_ok=True)
    for sub in SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    manifest = WorkspaceManifest(name=name or root.name)
    atomic_write_text(
        root / MANIFEST_NAME, yaml.safe_dump(manifest.model_dump(mode="json"), sort_keys=False)
    )
    atomic_write_text(
        root / ".gitignore",
        "# Workspaces may contain real, permissioned data: never commit them.\n*\n",
    )
    # instructions for any coding agent started in this directory (the chat engine uses it)
    atomic_write_text(root / "AGENTS.md", workspace_agents_md())
    return root


def sanitize_upload_name(name: str) -> str:
    """Basename that ``check_id`` accepts; never a path."""
    raw = Path(str(name).replace("\\", "/")).name.strip()
    if not raw or raw in {".", ".."}:
        raise WorkspaceError("invalid upload name")
    stem, ext = Path(raw).stem, Path(raw).suffix.lower().lstrip(".")

    def clean(part: str) -> str:
        chars = [ch if re.match(r"[A-Za-z0-9._-]", ch) else "-" for ch in part]
        return re.sub(r"-{2,}", "-", "".join(chars)).strip(".-")

    stem_c = clean(stem) or "file"
    if not stem_c[0].isalnum():
        stem_c = f"f{stem_c}"
    ext_c = clean(ext)
    out = f"{stem_c}.{ext_c}" if ext_c else stem_c
    if len(out) > 200:
        keep = 200 - (len(ext_c) + 1 if ext_c else 0)
        out = f"{stem_c[:keep]}.{ext_c}" if ext_c else stem_c[:200]
    if not SAFE_ID.fullmatch(out) or ".." in out:
        raise WorkspaceError("invalid upload name")
    return out


def save_chat_upload(root: str | Path, filename: str, data: bytes) -> Path:
    """Write ``data`` under ``<workspace>/uploads/``. Existing workspaces get the directory."""
    if len(data) > MAX_CHAT_UPLOAD_BYTES:
        raise WorkspaceError(
            f"upload exceeds {MAX_CHAT_UPLOAD_BYTES} bytes ({len(data)} bytes given)"
        )
    ws = Path(root).resolve()
    dest_dir = resolve_inside(ws, UPLOADS_DIR)
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = sanitize_upload_name(filename)
    stem, suffix = Path(name).stem, Path(name).suffix
    dest = resolve_inside(ws, UPLOADS_DIR, name)
    n = 2
    while dest.exists():
        dest = resolve_inside(ws, UPLOADS_DIR, f"{stem}-{n}{suffix}")
        n += 1
        if n > 10_000:
            raise WorkspaceError("too many uploads with this name")
    atomic_write_bytes(dest, data)
    return dest


@dataclass(frozen=True)
class SuiteOverview:
    suite_id: str  # directory name
    error: str | None = None
    manifest_suite_id: str | None = None
    version: str | None = None
    provenance: str | None = None
    description: str = ""
    cases: tuple[dict[str, Any], ...] = ()
    variant_sets: tuple[str, ...] = ()  # workspace-relative paths
    agent_spec: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "dir": self.suite_id,
            "error": self.error,
            "suite_id": self.manifest_suite_id,
            "version": self.version,
            "provenance": self.provenance,
            "description": self.description,
            "cases": list(self.cases),
            "variant_sets": list(self.variant_sets),
            "agent_spec": self.agent_spec,
        }


class Workspace:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        mp = self.root / MANIFEST_NAME
        if not mp.is_file():
            raise WorkspaceError(
                f"{self.root} is not a Kestrel workspace (no {MANIFEST_NAME}); "
                f"create one with `kestrel workspace init {self.root}`"
            )
        try:
            self.manifest = WorkspaceManifest.model_validate(
                yaml.safe_load(mp.read_text(encoding="utf-8"))
            )
        except (ValidationError, yaml.YAMLError) as exc:
            raise WorkspaceError(f"{mp}: invalid workspace manifest: {exc}") from None
        if self.manifest.schema_version != WORKSPACE_SCHEMA_VERSION:
            raise WorkspaceError(f"unsupported workspace schema {self.manifest.schema_version!r}")

    # ------------------------------------------------------------------ paths
    @property
    def runs_dir(self) -> Path:
        checkout = kestrel_checkout_root(self.root)
        root = (
            checkout
            if checkout is not None and self.root == checkout / DEFAULT_WORKSPACE
            else self.root
        )
        results = root / RESULTS_DIR
        legacy = root / "runs"
        return legacy if not results.exists() and legacy.is_dir() else results

    @property
    def kestrel_dir(self) -> Path:
        return self.root / ".kestrel"

    def resolve(self, rel: str, *, top: tuple[str, ...] = READABLE_TOP) -> Path:
        """A workspace-relative POSIX path -> absolute path strictly inside the workspace.

        Every segment must be a safe id (no hidden dirs, no ``..``); the first segment must be in
        ``top``; symlinks may not lead out of the workspace.
        """
        parts = rel.split("/")
        if not rel or "" in parts or "\\" in rel:
            raise UnsafePath("invalid path")
        for s in parts:
            check_id(s, "path segment")
        if parts[0] not in top:
            raise UnsafePath("path not in a readable workspace area")
        target = self.root.joinpath(*parts).resolve()
        if not target.is_relative_to(self.root):
            raise UnsafePath("path escapes workspace")
        return target

    def rel(self, p: Path) -> str:
        return p.resolve().relative_to(self.root).as_posix()

    # ------------------------------------------------------------------ suites
    def suite_dirs(self) -> list[Path]:
        d = self.root / "suites"
        if not d.is_dir():
            return []
        return sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith("."))

    def new_suite(self, source: str | Path, name: str | None = None) -> Path:
        src = Path(source).expanduser().resolve()
        manifest = src / "suite.yaml"
        if not manifest.is_file():
            raise WorkspaceError(f"{src} has no suite.yaml")
        raw = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        dest_name = name or str(raw.get("suite_id", src.name))
        try:
            check_id(dest_name, "suite name")
        except UnsafePath:
            raise WorkspaceError(f"invalid suite name {dest_name!r}") from None
        dest = self.root / "suites" / dest_name
        if dest.exists():
            raise WorkspaceError(f"{dest} already exists (suites are copied, never overwritten)")
        shutil.copytree(src, dest, ignore=_COPY_IGNORE)
        return dest

    def suite_overview(self, suite_dir: Path) -> SuiteOverview:
        from kestrel.benchmarks import load_suite

        name = suite_dir.name
        try:
            s = load_suite(suite_dir)
        except Exception as exc:  # broken suites are shown with their error, never hidden
            return SuiteOverview(suite_id=name, error=f"{type(exc).__name__}: {exc}")
        m = s.manifest
        vsets = sorted(
            self.rel(p)
            for p in (suite_dir / "variants").glob("*.y*ml")
            if p.is_file() and not p.name.endswith(".log.jsonl")
        )
        spec = self.rel(suite_dir / m.agent.spec) if m.agent and m.agent.spec else None
        cases = tuple(
            {
                "case_id": c.case_id,
                "split": str(c.split),
                "area": c.area,
                "domain": c.domain,
                "path": self.rel(s.case_files[c.case_id]),
            }
            for c in s.cases
        )
        return SuiteOverview(
            suite_id=name,
            manifest_suite_id=m.suite_id,
            version=m.version,
            provenance=str(m.provenance),
            description=m.description,
            cases=cases,
            variant_sets=tuple(vsets),
            agent_spec=spec,
        )

    def overview(self) -> dict[str, Any]:
        return {
            "name": self.manifest.name,
            "schema_version": self.manifest.schema_version,
            "created": self.manifest.created,
            "suites": [self.suite_overview(d).to_json() for d in self.suite_dirs()],
        }

    def run_count(self) -> int:
        d = self.runs_dir
        return sum(1 for p in d.iterdir() if p.is_dir()) if d.is_dir() else 0
