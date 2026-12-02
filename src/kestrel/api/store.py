"""Read-only access to the run directory layout written by ``kestrel bench run``.

Layout (see ``kestrel.bench``)::

    <runs_dir>/<run_id>/run.json
    <runs_dir>/<run_id>/report.md
    <runs_dir>/<run_id>/artifacts/<case_id>/<designer>.json
    <runs_dir>/<run_id>/agent_runs/<case_id>/<designer>/manifest.json (+ files it names)

This module has no web-framework dependency so it can be tested and reused without the
``api`` extra. It never writes.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from kestrel.api.paths import UnsafePath, check_id, resolve_inside
from kestrel.api.schemas import (
    AgentRunsManifest,
    BenchRun,
    RunHead,
    RunSummary,
    check_run_schema,
)
from kestrel.models import AgentRunResult, Split
from kestrel.models.run import migrate_run
from kestrel.models.validate import validate_artifact_json

MAX_FILE_BYTES = 64 * 1024 * 1024


class NotFound(LookupError):
    """Requested run/file does not exist (or the request was unsafe)."""


@dataclass
class SchemaDrift(Exception):
    """A file exists but does not match the schema this Kestrel version reads."""

    file: str
    errors: list[str]
    schema_version: str | None = None

    def __str__(self) -> str:
        return f"{self.file}: {len(self.errors)} schema error(s)"


@dataclass
class Loaded:
    path: str  # relative to the runs dir, POSIX style
    data: Any
    semantic_errors: list[str] = field(default_factory=list)


def _errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors()]


class RunStore:
    def __init__(self, runs_dir: str | Path) -> None:
        self.root = Path(runs_dir).resolve()

    # ------------------------------------------------------------------ helpers
    def _file(self, *segments: str) -> Path:
        try:
            p = resolve_inside(self.root, *segments)
        except UnsafePath as exc:
            raise NotFound(str(exc)) from None
        if p != self.root.joinpath(*segments) or not p.is_file():
            raise NotFound("/".join(segments))
        if p.stat().st_size > MAX_FILE_BYTES:
            raise SchemaDrift("/".join(segments), [f"file larger than {MAX_FILE_BYTES} bytes"])
        return p

    def _rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def _read_json(self, p: Path) -> Any:
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SchemaDrift(self._rel(p), [f"not valid JSON: {exc}"]) from None

    @staticmethod
    def _ids(*pairs: tuple[str, str]) -> None:
        try:
            for value, what in pairs:
                check_id(value, what)
        except UnsafePath as exc:
            raise NotFound(str(exc)) from None

    # ------------------------------------------------------------------ queries
    def list_runs(self) -> list[RunSummary]:
        """Every run directory, newest first. Broken runs are listed with an error, not hidden."""
        if not self.root.is_dir():
            return []
        out: list[RunSummary] = []
        for d in sorted(self.root.iterdir()):
            if not d.is_dir() or d.is_symlink() or not d.name or not _safe(d.name):
                continue
            if d.name in {"projects", "batches", "kosmos"} and not (d / "run.json").is_file():
                continue  # Acquisition catalogs are indexed separately from benchmark runs.
            out.append(self._summary(d))
        return sorted(out, key=lambda s: (s.created or "", s.run_id), reverse=True)

    def _summary(self, d: Path) -> RunSummary:
        try:
            p = self._file(d.name, "run.json")
            raw = self._read_json(p)
            head = RunHead.model_validate(raw)
            if head.run_id != d.name:
                return RunSummary(run_id=d.name, error="run identity does not match directory")
        except NotFound:
            return RunSummary(run_id=d.name, error="no run.json (incomplete or not a run)")
        except (OSError, RuntimeError):
            return RunSummary(run_id=d.name, error="could not read run.json")
        except SchemaDrift as exc:
            return RunSummary(run_id=d.name, error="; ".join(exc.errors))
        except ValidationError as exc:
            sv = raw.get("schema_version") if isinstance(raw, dict) else None
            return RunSummary(run_id=d.name, schema_version=sv, error="; ".join(_errors(exc)[:5]))
        splits = [c.split for c in head.suite.cases.values()]
        return RunSummary(
            run_id=d.name,
            schema_version=head.schema_version,
            created=head.created,
            suite_id=head.suite.suite_id,
            suite_version=head.suite.version,
            provenance=head.suite.provenance,
            n_cases=len(splits),
            n_dev_cases=splits.count(Split.DEV),
            n_heldout_cases=splits.count(Split.HELDOUT),
            designers=head.config.designers,
            has_aggregation=head.config.aggregation is not None,
        )

    def run(self, run_id: str) -> Loaded:
        self._ids((run_id, "run id"))
        p = self._file(run_id, "run.json")
        raw = self._read_json(p)
        sv = raw.get("schema_version") if isinstance(raw, dict) else None
        try:
            check_run_schema(raw)
            run = BenchRun.model_validate(migrate_run(raw))
        except ValueError as exc:  # pydantic ValidationError is a ValueError
            errors = _errors(exc) if isinstance(exc, ValidationError) else [str(exc)]
            raise SchemaDrift(self._rel(p), errors, sv) from None
        return Loaded(self._rel(p), run.model_dump(mode="json"))

    def report(self, run_id: str) -> Loaded:
        self._ids((run_id, "run id"))
        p = self._file(run_id, "report.md")
        return Loaded(self._rel(p), p.read_text(encoding="utf-8"))

    def artifact(self, run_id: str, case_id: str, designer: str) -> Loaded:
        self._ids((run_id, "run id"), (case_id, "case id"), (designer, "designer"))
        p = self._file(run_id, "artifacts", case_id, f"{designer}.json")
        text = p.read_text(encoding="utf-8")
        art, errors = validate_artifact_json(text)
        if art is None:
            sv = None
            with contextlib.suppress(json.JSONDecodeError, AttributeError):
                sv = json.loads(text).get("schema_version")
            raise SchemaDrift(self._rel(p), errors, sv)
        return Loaded(self._rel(p), art.model_dump(mode="json"), semantic_errors=errors)

    def agent_runs(self, run_id: str, case_id: str, designer: str) -> Loaded:
        """Manifest + reference and variant AgentRunResults for one (case, designer)."""
        self._ids((run_id, "run id"), (case_id, "case id"), (designer, "designer"))
        mp = self._file(run_id, "agent_runs", case_id, designer, "manifest.json")
        raw = self._read_json(mp)
        try:
            manifest = AgentRunsManifest.model_validate(raw)
        except ValidationError as exc:
            sv = raw.get("schema_version") if isinstance(raw, dict) else None
            raise SchemaDrift(self._rel(mp), _errors(exc), sv) from None
        if (manifest.case_id, manifest.designer) != (case_id, designer):
            raise SchemaDrift(self._rel(mp), ["manifest case_id/designer do not match its path"])

        def load(name: str) -> dict[str, Any]:
            # File names come from the file, not the client: validate them the same way.
            if not _safe(name) or not name.endswith(".json"):
                raise SchemaDrift(self._rel(mp), [f"unsafe file name in manifest: {name!r}"])
            try:
                p = self._file(run_id, "agent_runs", case_id, designer, name)
            except NotFound:
                raise SchemaDrift(
                    self._rel(mp), [f"manifest names a missing file: {name}"]
                ) from None
            run_raw = self._read_json(p)
            try:
                return AgentRunResult.model_validate(run_raw).model_dump(mode="json")
            except ValidationError as exc:
                raise SchemaDrift(self._rel(p), _errors(exc)) from None

        return Loaded(
            self._rel(mp),
            {
                "manifest": manifest.model_dump(mode="json"),
                "reference": load(manifest.reference),
                "variants": {vid: load(name) for vid, name in manifest.variants.items()},
            },
        )


def _safe(name: str) -> bool:
    try:
        check_id(name, "run id")
    except UnsafePath:
        return False
    return True
