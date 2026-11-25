"""FastAPI app: read-only endpoints over a Kestrel runs directory, plus the built UI bundle;
with ``--workspace`` also workspace reads, SSE events, and (only with ``--allow-writes``) writes.

Security posture (local tool, but browsers are a shared attack surface):

- Bound to loopback only (enforced in ``kestrel.api.__main__``).
- ``Host`` header must be a loopback name (blocks DNS-rebinding attacks from web pages).
- CORS allows only the configured dev origin(s); no credentials.
- Read-only by default. Non-GET requests need ``--allow-writes`` AND a JSON body AND a
  same-origin/dev ``Origin`` (when sent) AND the per-process token in ``X-Kestrel-Token``
  (obtained from ``GET /api/session``, which cross-origin pages cannot read).
- No CDN assets: FastAPI's Swagger/ReDoc pages (which load from a CDN) are disabled.
- Strict CSP on every response; the UI loads only same-origin scripts, styles, and fonts.
- Guards that matter scientifically (validation, logging, sha256 concurrency, actor, agent-session
  refusal) live in the backend functions behind the routes, not here.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from kestrel import __version__
from kestrel.api.events import EventBus, WorkspaceWatcher, next_event
from kestrel.api.paths import UnsafePath, check_id
from kestrel.api.protocol import api_event_adapter
from kestrel.api.routes_reviews import routes as review_routes
from kestrel.api.run_review import batch_group, batch_results, kosmos_records, run_review
from kestrel.api.schemas import API_VERSION, SUPPORTED_RUN_SCHEMAS
from kestrel.api.service import ServiceError, WorkspaceService
from kestrel.api.store import NotFound, RunStore, SchemaDrift
from kestrel.api.usage import UsageStore
from kestrel.api.workspace import Workspace, WorkspaceError
from kestrel.integrations.trajectory_history import read_history_page
from kestrel.models.common import ARTIFACT_SCHEMA_VERSION
from kestrel.models.run import AGENT_RUNS_MANIFEST_SCHEMA_VERSION
from kestrel.reviews.service import Reviews

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
DEFAULT_DEV_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
TOKEN_HEADER = "x-kestrel-token"


@dataclass(frozen=True)
class Settings:
    runs_dir: Path | None = None
    ui_dir: Path | None = None
    dev_origins: tuple[str, ...] = field(default=DEFAULT_DEV_ORIGINS)
    workspace: Path | None = None  # default checkout workspace uses the checkout's runs/
    allow_writes: bool = False
    actor: str | None = None  # read once at startup from ~/.kestrel/config.yaml
    csrf_token: str | None = None  # default: random per process
    chat: str | None = None  # None | "replay" | "ldp" | "pi"
    allow_chat: bool = False  # live chat (model tokens) only with this explicit flag
    chat_replay_dir: Path | None = None
    chat_replay_delay_ms: int = 0
    watch_poll_s: float = 0.7
    heartbeat_s: float = 15.0
    kosmos_logs_dir: Path | None = None


def _now() -> str:
    import datetime as dt

    return dt.datetime.now(dt.UTC).isoformat()


def _sse(data: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def create_app(settings: Settings) -> FastAPI:
    ws: Workspace | None = None
    if settings.workspace is not None:
        try:
            ws = Workspace(settings.workspace)
        except WorkspaceError as exc:
            raise SystemExit(f"error: {exc}") from None
    if settings.allow_writes and ws is None and settings.chat is None:
        raise SystemExit("error: --allow-writes needs --workspace or --chat")
    runs_dir = ws.runs_dir if ws else settings.runs_dir
    if runs_dir is None:
        raise SystemExit("error: need --runs-dir or --workspace")
    token = settings.csrf_token or secrets.token_urlsafe(32)
    bus = EventBus()
    watcher: WorkspaceWatcher | None = None
    svc: WorkspaceService | None = None
    if ws is not None:
        from kestrel.api.history import HistoryStore

        watcher = WorkspaceWatcher(ws, bus, HistoryStore(ws.root), poll_s=settings.watch_poll_s)
        watcher.scan_once()  # prime: only changes after startup produce events
        svc = WorkspaceService(
            ws,
            actor=settings.actor,
            allow_writes=settings.allow_writes,
            mark_api_write=watcher.mark_api_write,
            write_section=watcher.write_section,
        )

    chat_mgr = None
    if settings.chat is not None:
        from kestrel.api.chat.manager import ChatManager

        chat_mgr = ChatManager(settings, ws.root if ws else Path.cwd().resolve())

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if watcher is not None:
            watcher.start()
        try:
            yield
        finally:
            if chat_mgr is not None:
                await chat_mgr.close_all()
            if watcher is not None:
                watcher.stop()

    shutdown_event = asyncio.Event()
    store = RunStore(runs_dir)
    usage = UsageStore(store, settings.kosmos_logs_dir or store.root)
    app = FastAPI(
        lifespan=lifespan,
        title="Kestrel local API",
        version=API_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOOPBACK_HOSTS))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.dev_origins),
        allow_methods=["GET", "POST"] if settings.allow_writes else ["GET"],
        allow_headers=["Content-Type", "X-Kestrel-Token"] if settings.allow_writes else [],
        allow_credentials=False,
    )
    app.state.shutdown_event = shutdown_event
    app.state.settings = settings
    app.state.workspace = ws
    app.state.service = svc
    app.state.watcher = watcher
    app.state.bus = bus
    app.state.csrf_token = token

    def _origin_ok(request: Request) -> bool:
        origin = request.headers.get("origin")
        if origin is None:
            return True  # non-browser client; the token is still required
        return origin in settings.dev_origins or origin == f"http://{request.headers.get('host')}"

    @app.middleware("http")
    async def _write_guard(request: Request, call_next: Any) -> Any:
        path = request.url.path
        if request.method in SAFE_METHODS or not path.startswith("/api/"):
            return await call_next(request)
        # validate-without-write is a POST only so it carries the token; it needs no write mode.
        read_only_post = path == "/api/workspace/validate"
        if not settings.allow_writes and not read_only_post:
            return JSONResponse(
                {"error": "writes_disabled", "detail": "server started without --allow-writes"},
                status_code=405,
                headers={"Allow": "GET, HEAD, OPTIONS"},
            )
        if request.method not in ("POST",):
            return JSONResponse({"error": "method_not_allowed"}, status_code=405)
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return JSONResponse(
                {"error": "unsupported_media_type", "detail": "JSON bodies only"}, status_code=415
            )
        if not _origin_ok(request):
            return JSONResponse({"error": "bad_origin", "detail": "origin not allowed"}, 403)
        sent = request.headers.get(TOKEN_HEADER, "")
        if not hmac.compare_digest(sent.encode(), token.encode()):
            return JSONResponse(
                {"error": "bad_token", "detail": "missing or wrong X-Kestrel-Token"},
                status_code=403,
            )
        return await call_next(request)

    @app.middleware("http")
    async def _headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _bad_body(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            f"{'.'.join(map(str, e['loc'][1:])) or '<body>'}: {e['msg']}" for e in exc.errors()
        ]
        return JSONResponse(
            {"error": "validation_failed", "detail": "invalid request body", "errors": errors},
            status_code=422,
        )

    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"error": "not_found", "detail": "not found"}, status_code=404)

    @app.exception_handler(SchemaDrift)
    async def _drift(_: Request, exc: SchemaDrift) -> JSONResponse:
        return JSONResponse(
            {
                "error": "schema_validation_failed",
                "file": exc.file,
                "schema_version": exc.schema_version,
                "errors": exc.errors[:200],
            },
            status_code=422,
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "api_version": API_VERSION,
            "kestrel_version": __version__,
            "read_only": not settings.allow_writes,
            "workspace": ws.manifest.name if ws else None,
            "actor_configured": settings.actor is not None,
            "chat": settings.chat,
            "runs_dir_name": store.root.name,
            "runs_dir_exists": store.root.is_dir(),
            "supported_schemas": {
                "run": list(SUPPORTED_RUN_SCHEMAS),
                "artifact": [ARTIFACT_SCHEMA_VERSION],
                "agent_runs_manifest": [AGENT_RUNS_MANIFEST_SCHEMA_VERSION],
            },
        }

    @app.get("/api/runs")
    def list_runs(catalog: bool = False) -> dict[str, Any]:
        return {
            "api_version": API_VERSION,
            "runs": [
                r.model_dump(mode="json") for r in store.list_runs() if not catalog or not r.error
            ],
        }

    @app.get("/api/run-catalog")
    def run_catalog() -> dict[str, Any]:
        batches = list(batch_results(store.root))
        if usage.harvest_root is not None and usage.harvest_root != store.root:
            batches.extend(batch_results(usage.harvest_root))
        counts = Counter(key for key, _, _, _ in batches)
        records = list(kosmos_records(store.root))
        indexed = {
            r["batch_result"] for _, r in records if isinstance(r.get("batch_result"), str)
        }
        return {
            "runs": [
                {"run_id": r.run_id, "label": r.run_id, "kind": "benchmark"}
                for r in store.list_runs()
                if not r.error
            ]
            + [
                {
                    "run_id": key,
                    "label": Path(path).stem,
                    "kind": "batch result",
                    "group": batch_group(key, item.case_id),
                }
                for key, path, item, _ in batches
                if counts[key] == 1 and path not in indexed
            ]
            + [
                {
                    "run_id": r["run_id"],
                    "label": f"{r['collection_mode']} · {directory.name[:8]}",
                    "kind": "provider run",
                    "group": "/".join(directory.relative_to(store.root).parts[1:4]),
                }
                for directory, r in records
            ],
        }

    @app.get("/api/runs/{run_id}/review")
    def review(run_id: str) -> dict[str, Any]:
        try:
            return run_review(store, run_id, usage.harvest_root)
        except SchemaDrift as exc:
            raise SchemaDrift(exc.file, ["run record failed validation"]) from None

    app.include_router(review_routes(Reviews(store, usage.harvest_root), actor=settings.actor))

    @app.get("/api/runs/{run_id}/trajectory-history/{trajectory_id}")
    def trajectory_history(
        run_id: str,
        trajectory_id: str,
        offset: int = Query(0, ge=0, le=100_000),
        limit: int = Query(10, ge=1, le=25),
    ) -> dict[str, Any]:
        try:
            check_id(trajectory_id, "trajectory id")
        except UnsafePath:
            raise NotFound(trajectory_id) from None
        records = list(kosmos_records(store.root, run_id))
        if len(records) != 1:
            raise NotFound(run_id)
        directory, _ = records[0]
        path = directory / "provider" / "trajectories" / f"{trajectory_id}.history.json"
        if path.resolve() != path or not path.is_file():
            raise NotFound(trajectory_id)
        try:
            return read_history_page(path, offset=offset, limit=limit)
        except (OSError, ValueError, RecursionError):
            raise SchemaDrift(path.name, ["Trajectory history could not be read"]) from None

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        loaded = store.run(run_id)
        return {"api_version": API_VERSION, "path": loaded.path, "run": loaded.data}

    @app.get("/api/runs/{run_id}/report", response_class=PlainTextResponse)
    def get_report(run_id: str) -> PlainTextResponse:
        loaded = store.report(run_id)
        return PlainTextResponse(loaded.data, media_type="text/markdown; charset=utf-8")

    @app.get("/api/runs/{run_id}/artifacts/{case_id}/{designer}")
    def get_artifact(run_id: str, case_id: str, designer: str) -> dict[str, Any]:
        loaded = store.artifact(run_id, case_id, designer)
        return {
            "api_version": API_VERSION,
            "path": loaded.path,
            "artifact": loaded.data,
            "semantic_errors": loaded.semantic_errors,
        }

    @app.get("/api/runs/{run_id}/agent_runs/{case_id}/{designer}")
    def get_agent_runs(run_id: str, case_id: str, designer: str) -> dict[str, Any]:
        loaded = store.agent_runs(run_id, case_id, designer)
        return {"api_version": API_VERSION, "path": loaded.path, **loaded.data}

    @app.get("/api/usage")
    def list_usage() -> dict[str, Any]:
        return {"api_version": API_VERSION, **usage.index()}

    @app.get("/api/usage/harvest")
    def harvest_usage(key: str) -> dict[str, Any]:
        return {"api_version": API_VERSION, **usage.harvest(key)}

    @app.get("/api/usage/bench/{run_id}")
    def bench_usage(run_id: str) -> dict[str, Any]:
        return {"api_version": API_VERSION, **usage.bench(run_id)}

    @app.get("/api/session")
    def session() -> dict[str, Any]:
        """Per-process CSRF token + capabilities. Cross-origin pages cannot read this response."""
        return {
            "api_version": API_VERSION,
            "csrf_token": token,
            "writes_allowed": settings.allow_writes,
            "workspace": ws.manifest.name if ws else (Path.cwd().name if chat_mgr else None),
            "actor": settings.actor,
            "actor_help": None
            if settings.actor
            else "Run `kestrel config set actor expert:<handle>` and restart the server.",
            "chat": {
                "engine": settings.chat,
                "live_allowed": settings.allow_chat,
            },
        }

    @app.get("/api/events")
    async def events(
        request: Request, limit: int | None = None, max_seconds: float | None = None
    ) -> StreamingResponse:
        """SSE: file_changed / job_status / heartbeat. ``limit``/``max_seconds`` end the stream
        early (curl, tests); browsers use neither."""
        q = bus.subscribe()

        async def gen():
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max_seconds if max_seconds else None
            sent = 0
            try:
                while True:
                    if sent == 0:
                        ev: dict[str, Any] = {"type": "heartbeat", "ts": _now()}
                    else:
                        wait = settings.heartbeat_s
                        if deadline is not None:
                            wait = max(0.01, min(wait, deadline - loop.time()))
                        try:
                            ev = await next_event(q, shutdown_event, wait)
                            if ev is None:
                                return
                        except TimeoutError:
                            if deadline is not None and loop.time() >= deadline:
                                return
                            ev = {"type": "heartbeat", "ts": _now()}
                    api_event_adapter.validate_python(ev)  # never emit off-protocol events
                    yield _sse(ev)
                    sent += 1
                    if limit is not None and sent >= limit:
                        return
                    if await request.is_disconnected():
                        return
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    if chat_mgr is not None:
        from kestrel.api.routes_chat import register_chat_routes

        register_chat_routes(app, chat_mgr)
        app.state.chat = chat_mgr

    if svc is not None:
        from kestrel.api.jobs import JobManager
        from kestrel.api.routes_workspace import register_job_routes, register_workspace_routes

        register_workspace_routes(app, svc)
        jobs = JobManager(ws)
        register_job_routes(app, jobs)
        app.state.jobs = jobs

    @app.get("/api/{rest:path}")
    def api_unknown(rest: str) -> JSONResponse:
        return JSONResponse({"error": "not_found", "detail": "unknown endpoint"}, status_code=404)

    if settings.ui_dir is not None and (settings.ui_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=settings.ui_dir, html=True), name="ui")
    else:

        @app.get("/")
        def no_ui() -> PlainTextResponse:
            return PlainTextResponse(
                "Kestrel API is running (read-only). No built UI found: run `npm run build` in "
                "ui/ and pass --ui-dir ui/dist, or use the Vite dev server.\n"
            )

    return app
