"""Workspace routes (registered only when the server runs with ``--workspace``)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from kestrel.api.jobs import JobManager
from kestrel.api.service import VALIDATE_KINDS, Invalid, WorkspaceService


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposeBody(_Body):
    suite: str


class EditBody(_Body):
    path: str
    expected_sha256: str
    id: str
    changes: dict[str, Any] = Field(min_length=1)


class IdsBody(_Body):
    path: str
    expected_sha256: str
    ids: list[str]


class PathShaBody(_Body):
    path: str
    expected_sha256: str


class SeenBody(_Body):
    path: str
    sha256: str


class ValidateBody(_Body):
    kind: str
    text: str = Field(max_length=2_000_000)


def register_workspace_routes(app: FastAPI, svc: WorkspaceService) -> None:
    @app.get("/api/workspace")
    def workspace_overview() -> dict[str, Any]:
        return svc.overview()

    @app.get("/api/workspace/doc")
    def workspace_doc(path: str) -> dict[str, Any]:
        return svc.doc(path)

    @app.get("/api/workspace/variants")
    def workspace_variants(path: str, view: str = "full") -> dict[str, Any]:
        if view not in ("full", "design"):
            raise Invalid(["view must be 'full' or 'design'"])
        return svc.variants_view(path, design=view == "design")

    @app.get("/api/workspace/history")
    def workspace_history(path: str) -> dict[str, Any]:
        return {"path": path, "entries": svc.history_for(path)}

    @app.get("/api/workspace/history/object")
    def workspace_history_object(path: str, sha256: str) -> dict[str, Any]:
        return svc.history_object(path, sha256)

    @app.get("/api/workspace/history/baseline")
    def workspace_history_baseline(path: str, label: str) -> dict[str, Any]:
        return svc.baseline(path, label)

    @app.post("/api/workspace/history/seen")
    def workspace_mark_seen(body: SeenBody) -> dict[str, Any]:
        return svc.mark_seen(body.path, body.sha256)

    @app.post("/api/workspace/validate")
    def workspace_validate(body: ValidateBody) -> dict[str, Any]:
        from kestrel.api.service import validate_text

        if body.kind not in VALIDATE_KINDS:
            raise Invalid([f"kind must be one of {VALIDATE_KINDS}"])
        errors, _ = validate_text(body.kind, body.text)
        return {"kind": body.kind, "ok": not errors, "errors": errors}

    @app.post("/api/workspace/variants/propose")
    def variants_propose(body: ProposeBody) -> dict[str, Any]:
        return svc.propose(body.suite)

    @app.post("/api/workspace/variants/edit")
    def variants_edit(body: EditBody) -> dict[str, Any]:
        return svc.edit_variant(body.path, body.expected_sha256, body.id, body.changes)

    @app.post("/api/workspace/variants/approve")
    def variants_approve(body: IdsBody) -> dict[str, Any]:
        return svc.approve(body.path, body.expected_sha256, body.ids)

    @app.post("/api/workspace/variants/reject")
    def variants_reject(body: IdsBody) -> dict[str, Any]:
        return svc.reject(body.path, body.expected_sha256, body.ids)

    @app.post("/api/workspace/variants/review")
    def variants_review(body: PathShaBody) -> dict[str, Any]:
        return svc.review(body.path, body.expected_sha256)


class LaunchBody(_Body):
    suite: str
    designers: list[str] = Field(min_length=1)
    split: str = "all"
    run_id: str | None = None
    prereg: str | None = None


def register_job_routes(app: FastAPI, jobs: JobManager) -> None:
    from kestrel.api.jobs import JobError

    @app.exception_handler(JobError)
    async def _job_error(_: Any, exc: JobError) -> JSONResponse:
        body = {"error": exc.code, "detail": str(exc)}
        if exc.status == 422:
            body = {"error": "validation_failed", "detail": str(exc), "errors": [str(exc)]}
        return JSONResponse(body, status_code=exc.status)

    @app.get("/api/workspace/preflight")
    def preflight(
        suite: str, designer: Annotated[list[str] | None, Query()] = None
    ) -> dict[str, Any]:
        return jobs.preflight(suite, designer)

    @app.get("/api/workspace/jobs")
    def list_jobs() -> dict[str, Any]:
        return {"jobs": [jobs.json(j) for j in jobs.all_jobs()]}

    @app.get("/api/workspace/jobs/{run_id}")
    def get_job(run_id: str) -> dict[str, Any]:
        return jobs.json(jobs.status(run_id))

    @app.get("/api/workspace/jobs/{run_id}/log")
    def get_log(run_id: str, tail: int = 16384) -> dict[str, Any]:
        return jobs.log_tail(run_id, tail)

    @app.post("/api/workspace/jobs")
    def launch(body: LaunchBody) -> dict[str, Any]:
        st = jobs.launch(
            body.suite,
            body.designers,
            split=body.split,
            run_id=body.run_id,
            prereg=body.prereg,
        )
        return jobs.json(st)

    @app.post("/api/workspace/jobs/{run_id}/cancel")
    def cancel(run_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return jobs.json(jobs.cancel(run_id))
