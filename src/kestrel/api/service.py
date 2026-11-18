"""Workspace operations behind the HTTP routes (framework-free, so they are unit-testable).

Every write goes through backend functions (``kestrel.variants.service`` -> ``approval``), never a
parallel YAML writer. This layer adds what a *server* needs on top: workspace path safety, sha256
optimistic concurrency (409), the actor from config (never defaulted), validation errors listing
every issue (422), an audit line per attempt, and attribution of writes to the event watcher.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from kestrel.agent_session import AgentSessionRefused
from kestrel.api.config import ACTOR_UNSET_HELP
from kestrel.api.files import path_lock, sha256_bytes
from kestrel.api.history import LABELS, HistoryStore
from kestrel.api.paths import UnsafePath
from kestrel.api.workspace import Workspace
from kestrel.variants import service as vsvc
from kestrel.variants.models import VariantSet

DOC_KINDS = ("suite", "request", "agent_spec", "variant_set", "profile", "prereg", "other")
VALIDATE_KINDS = tuple(k for k in DOC_KINDS if k != "other")
MAX_DOC_BYTES = 2 * 1024 * 1024


class ServiceError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.detail = detail
        self.extra = extra

    def body(self) -> dict[str, Any]:
        return {"error": self.code, "detail": self.detail, **self.extra}


class NotFoundError(ServiceError):
    status, code = 404, "not_found"


class Forbidden(ServiceError):
    status, code = 403, "forbidden"


class ActorRequired(Forbidden):
    code = "actor_not_configured"


class AgentSessionForbidden(Forbidden):
    code = "agent_session_refused"


class WritesDisabled(Forbidden):
    code = "writes_disabled"


class Conflict(ServiceError):
    status, code = 409, "conflict"


class Unreviewed(Conflict):
    code = "unreviewed_changes"


class Invalid(ServiceError):
    status, code = 422, "validation_failed"

    def __init__(self, errors: list[str], detail: str = "validation failed") -> None:
        super().__init__(detail, errors=errors)


def classify(rel: str) -> str:
    parts = rel.split("/")
    name = parts[-1]
    if parts[0] == "profiles":
        return "profile"
    if parts[0] == "preregistrations":
        return "prereg"
    if parts[0] == "suites" and len(parts) >= 3:
        if len(parts) == 3 and name in ("suite.yaml", "suite.yml"):
            return "suite"
        if parts[2] == "cases":
            return "request"
        if parts[2] == "agents":
            return "agent_spec"
        if parts[2] == "variants" and name.endswith((".yaml", ".yml")):
            return "variant_set"
    return "other"


def _issues(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors()]


def validate_text(kind: str, text: str) -> tuple[list[str], Any]:
    """Validate YAML/JSON text with the backend model for ``kind`` (every issue): (errors, json)."""
    from kestrel.benchmarks.suite import SuiteManifest
    from kestrel.metrics.profile import MetricProfile
    from kestrel.models import AgentSpec, DesignRequest
    from kestrel.prereg import Preregistration

    models: dict[str, Any] = {
        "suite": SuiteManifest,
        "request": DesignRequest,
        "agent_spec": AgentSpec,
        "variant_set": VariantSet,
        "profile": MetricProfile,
        "prereg": Preregistration,
    }
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [f"not valid YAML: {exc}"], None
    if kind not in models:
        return [], raw
    try:
        return [], models[kind].model_validate(raw).model_dump(mode="json")
    except ValidationError as exc:
        return _issues(exc), raw
    except ValueError as exc:
        return [str(exc)], raw


class WorkspaceService:
    def __init__(
        self,
        ws: Workspace,
        *,
        actor: str | None,
        allow_writes: bool,
        mark_api_write: Callable[..., None] | None = None,
        write_section: Callable[[], Any] | None = None,
    ) -> None:
        self.ws = ws
        self.actor = actor
        self.allow_writes = allow_writes
        self.history = HistoryStore(ws.root)
        self._mark = mark_api_write or (lambda *p: None)
        self._section = write_section or contextlib.nullcontext
        self.audit_path = ws.kestrel_dir / "audit.jsonl"

    # ------------------------------------------------------------------ helpers
    def _path(self, rel: str) -> Path:
        try:
            p = self.ws.resolve(rel)
        except UnsafePath:
            raise NotFoundError("not found") from None
        if not p.is_file():
            raise NotFoundError("not found")
        return p

    def _audit(self, action: str, rel: str, outcome: str, **extra: Any) -> None:
        rec = {
            "ts": dt.datetime.now(dt.UTC).isoformat(),
            "actor": self.actor,
            "action": action,
            "path": rel,
            "outcome": outcome,
            **extra,
        }
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")

    def _need_actor(self) -> str:
        if not self.actor:
            raise ActorRequired(ACTOR_UNSET_HELP)
        return self.actor

    def _check_sha(self, p: Path, rel: str, expected: str, action: str) -> str:
        cur = sha256_bytes(p.read_bytes())
        if cur != expected:
            self._audit(action, rel, "conflict", expected=expected, current=cur)
            raise Conflict(
                "the file changed since you loaded it",
                path=rel,
                expected_sha256=expected,
                current_sha256=cur,
            )
        return cur

    def _write_op(
        self,
        action: str,
        rel: str,
        expected: str,
        op: Callable[[Path, str], Any],
        *,
        scientific: bool = True,
    ) -> dict[str, Any]:
        """Run ``op(path, actor)`` under the path lock with sha compare-and-swap + audit."""
        actor = self._need_actor() if scientific else (self.actor or "api")
        p = self._path(rel)
        log = vsvc.approval.log_path(p)
        with path_lock(p), self._section():
            before = self._check_sha(p, rel, expected, action)
            try:
                op(p, actor)
            except AgentSessionRefused as exc:
                self._audit(action, rel, "refused_agent_session", sha_before=before)
                raise AgentSessionForbidden(str(exc)) from None
            except vsvc.VariantEditError as exc:
                self._audit(action, rel, "invalid", errors=exc.issues)
                raise Invalid(exc.issues) from None
            except vsvc.UnreviewedChangesError as exc:
                self._audit(action, rel, "unreviewed_changes", ids=exc.ids)
                raise Unreviewed(str(exc), ids=exc.ids) from None
            except KeyError as exc:
                raise Invalid([str(exc.args[0]) if exc.args else "unknown id"]) from None
            except ValidationError as exc:
                self._audit(action, rel, "invalid", errors=_issues(exc))
                raise Invalid(_issues(exc)) from None
            self._mark(p, log)
            after = sha256_bytes(p.read_bytes())
            self._audit(action, rel, "ok", sha_before=before, sha_after=after)
        return self.variants_view(rel)

    # ------------------------------------------------------------------ reads
    def overview(self) -> dict[str, Any]:
        o = self.ws.overview()
        o["runs"] = self.ws.run_count()
        o["recent_changes"] = [s.to_json() for s in self.history.recent(30)]
        return o

    def doc(self, rel: str) -> dict[str, Any]:
        p = self._path(rel)
        if p.stat().st_size > MAX_DOC_BYTES:
            raise Invalid([f"file larger than {MAX_DOC_BYTES} bytes"])
        data = p.read_bytes()
        sha = sha256_bytes(data)
        self.history.record(rel, data, by="observed")
        text = data.decode("utf-8", errors="replace")
        kind = classify(rel)
        errors, parsed = validate_text(kind, text)
        prev = self.history.previous(rel, sha)
        return {
            "path": rel,
            "sha256": sha,
            "kind": kind,
            "text": text,
            "parsed": parsed,
            "validation": {"ok": not errors, "errors": errors},
            "previous": prev.to_json() if prev else None,
        }

    def variants_view(self, rel: str, *, design: bool = False) -> dict[str, Any]:
        p = self._path(rel)
        data = p.read_bytes()
        self.history.record(rel, data, by="observed")
        try:
            vs, log, pending = vsvc.read_variant_set(p)
        except ValidationError as exc:
            raise Invalid(_issues(exc), "not a valid variant set") from None
        except (yaml.YAMLError, ValueError) as exc:
            raise Invalid([str(exc)], "not a valid variant set") from None
        if design:
            vs = vsvc.design_view(vs)
        heldout = sum(1 for v in vs.variants if str(v.split) == "heldout")
        return {
            "path": rel,
            "sha256": sha256_bytes(data),
            "variant_set": vs.model_dump(mode="json"),
            "log": [e.model_dump(mode="json") for e in log],
            "pending_unlogged": sorted({e.target for e in pending}),
            "allowed_directions": vsvc.ALLOWED_DIRECTIONS,
            "view": "design" if design else "full",
            "heldout_hidden_from_designers": True,
            "n_heldout": heldout,
            "actor": self.actor,
            "writes_allowed": self.allow_writes,
        }

    def history_for(self, rel: str) -> list[dict[str, Any]]:
        self._path(rel)
        return [s.to_json() for s in reversed(self.history.entries(rel))][:100]

    def history_object(self, rel: str, sha256: str) -> dict[str, Any]:
        self._path(rel)
        if not self.history.has(rel, sha256):
            raise NotFoundError("no such snapshot for this path")
        data = self.history.read(sha256)
        if data is None:
            raise NotFoundError("snapshot content missing")
        return {"path": rel, "sha256": sha256, "text": data.decode("utf-8", errors="replace")}

    def baseline(self, rel: str, label: str) -> dict[str, Any]:
        if label not in LABELS:
            raise Invalid([f"label must be one of {LABELS}"])
        self._path(rel)
        snap = self.history.baseline(rel, label)
        if snap is None:
            return {"path": rel, "label": label, "snapshot": None, "text": None}
        data = self.history.read(snap.sha256)
        return {
            "path": rel,
            "label": label,
            "snapshot": snap.to_json(),
            "text": data.decode("utf-8", errors="replace") if data is not None else None,
        }

    # ------------------------------------------------------------------ writes
    def mark_seen(self, rel: str, sha256: str) -> dict[str, Any]:
        """Record that the user has seen this version (the 'since last seen' baseline)."""
        p = self._path(rel)
        data = p.read_bytes()
        if sha256_bytes(data) != sha256:
            raise Conflict(
                "the file changed since you loaded it",
                path=rel,
                current_sha256=sha256_bytes(data),
                expected_sha256=sha256,
            )
        self.history.record(rel, data, by=self.actor or "api", label="seen")
        return {"path": rel, "sha256": sha256, "label": "seen"}

    def propose(self, suite_dir: str) -> dict[str, Any]:
        """Deterministic proposal from the suite's AgentSpec (no model). Never overwrites."""
        try:
            sdir = self.ws.resolve(f"suites/{suite_dir}")
        except UnsafePath:
            raise NotFoundError("not found") from None
        if not (sdir / "suite.yaml").is_file():
            raise NotFoundError("not found")
        from kestrel.benchmarks import load_suite

        try:
            suite = load_suite(sdir)
        except Exception as exc:
            raise Invalid([f"{type(exc).__name__}: {exc}"], "suite does not load") from None
        if suite.agent_spec is None:
            raise Invalid(["suite declares no AgentSpec (agent.spec in suite.yaml)"])
        out = sdir / "variants" / f"{suite.agent_spec.name}.variants.yaml"
        rel = self.ws.rel(out)
        try:
            with self._section():
                vsvc.propose_for_inputs(out, suite_dir=sdir)
                self._mark(out)
        except FileExistsError:
            self._audit("variants.propose", rel, "conflict_exists")
            raise Conflict(
                "a variant file already exists; proposals never overwrite", path=rel
            ) from None
        except AgentSessionRefused as exc:
            raise AgentSessionForbidden(str(exc)) from None
        self._audit("variants.propose", rel, "ok", sha_after=sha256_bytes(out.read_bytes()))
        return self.variants_view(rel)

    def edit_variant(
        self, rel: str, expected: str, variant_id: str, changes: dict[str, Any]
    ) -> dict[str, Any]:
        return self._write_op(
            "variants.edit",
            rel,
            expected,
            lambda p, actor: vsvc.edit_variant(
                p, actor, variant_id, changes, require_reviewed=True
            ),
        )

    def approve(self, rel: str, expected: str, ids: list[str]) -> dict[str, Any]:
        return self._ids_op("variants.approve", rel, expected, ids, vsvc.approve_variants)

    def reject(self, rel: str, expected: str, ids: list[str]) -> dict[str, Any]:
        return self._ids_op("variants.reject", rel, expected, ids, vsvc.reject_variants)

    def _ids_op(
        self, action: str, rel: str, expected: str, ids: list[str], fn: Any
    ) -> dict[str, Any]:
        if not ids:
            raise Invalid(["ids: select at least one variant (there is no implicit 'all')"])
        return self._write_op(
            action, rel, expected, lambda p, actor: fn(p, actor, ids, require_reviewed=True)
        )

    def review(self, rel: str, expected: str) -> dict[str, Any]:
        return self._write_op(
            "variants.review", rel, expected, lambda p, actor: vsvc.review_variants(p, actor)
        )
