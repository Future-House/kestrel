"""Native JSON and workbook reviews behind the local API write guard."""

from __future__ import annotations

import binascii
from base64 import b64decode
from getpass import getuser
from io import BytesIO
from shutil import copyfileobj
from typing import Annotated, TypeVar
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Request, Response
from pydantic import Field, StringConstraints, ValidationError
from starlette.concurrency import run_in_threadpool

from kestrel.api.service import ServiceError
from kestrel.models.common import StrictModel
from kestrel.reviews.evidence import ReviewError
from kestrel.reviews.models import (
    EvidenceSelection,
    Identifier,
    Mode,
    Rubric,
    default_rubric,
    read_json,
)
from kestrel.reviews.service import Reviews
from kestrel.reviews.workbook import MAX_ROWS, MAX_WORKBOOK

_MAX_BODY = 4 * ((MAX_WORKBOOK + 2) // 3) + 1024
Body = TypeVar("Body", bound=StrictModel)


class Export(StrictModel):
    rubric: Rubric | None = None
    mode: Mode = "lite"
    include_verbose: bool = False
    selection: EvidenceSelection = Field(default_factory=EvidenceSelection)
    allow_draft: bool = False
    allow_html: bool = False


class WorkbookUpload(StrictModel):
    workbook: str

    def data(self) -> bytes:
        try:
            return b64decode(self.workbook, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ServiceError("workbook must be base64-encoded XLSX bytes") from exc


ConfirmationToken = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
ReviewId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class Confirmation(WorkbookUpload):
    confirmation: ConfirmationToken


class OpenReview(StrictModel):
    mode: Mode = "lite"
    rubric: tuple[Identifier, Identifier] | None = None
    selection: EvidenceSelection = Field(default_factory=EvidenceSelection)
    allow_html: bool = False


ItemAlias = Annotated[str, StringConstraints(pattern=r"^I[0-9]{4}$")]
Comment = Annotated[str, StringConstraints(max_length=16000)]


class ResponseRow(StrictModel):
    item: ItemAlias
    criterion: Identifier
    score: Annotated[str, StringConstraints(max_length=1000)] | None = None
    comment: Comment | None = None


class NativeReview(StrictModel):
    review_id: ReviewId
    review_date: str
    rows: list[ResponseRow] = Field(default_factory=list, max_length=MAX_ROWS)
    item_comments: dict[ItemAlias, Comment] = Field(default_factory=dict, max_length=MAX_ROWS)


class NativeConfirmation(NativeReview):
    confirmation: ConfirmationToken


async def _body(request: Request, cls: type[Body], limit: int = _MAX_BODY) -> Body:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise ServiceError("review request exceeds the body size limit")
        body.extend(chunk)
    try:
        return cls.model_validate(read_json(bytes(body)))
    except ValidationError as exc:
        errors = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:20]]
        raise ServiceError("invalid review request: " + "; ".join(errors)) from None
    except (ValueError, RecursionError):
        raise ServiceError("invalid JSON review request") from None


def _export_bundle(reviews: Reviews, run_id: str, body: Export) -> tuple[str, bytes]:
    if body.include_verbose and body.mode != "lite":
        raise ReviewError("include_verbose applies to a lite export")

    def build(mode: Mode):
        return reviews.export(
            run_id,
            mode,
            body.rubric or default_rubric(mode),
            body.selection,
            allow_draft=body.rubric is None or body.allow_draft,
            allow_html=body.allow_html,
        )

    key, lite = build(body.mode)
    if not body.include_verbose:
        return key, lite
    _, verbose = build("verbose")
    output = BytesIO(lite)
    with ZipFile(output, "a", ZIP_DEFLATED) as bundle, ZipFile(BytesIO(verbose)) as trace:
        for name in trace.namelist():
            with trace.open(name) as source, bundle.open(f"verbose/{name}", "w") as target:
                copyfileobj(source, target)
    return key, output.getvalue()


def routes(reviews: Reviews, *, actor: str | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/runs/{run_id}/expert-review")
    try:
        reviewer = (actor or getuser()).strip()[:160]
    except (OSError, KeyError):
        reviewer = ""

    def checked(fn, *args):
        try:
            return fn(*args)
        except ReviewError as exc:
            raise ServiceError(str(exc)) from None

    def native_check(run_id, body):
        return reviews.native_preview(
            run_id,
            body.review_id,
            reviewer,
            body.review_date,
            (
                (row.item, row.criterion, row.score or None, row.comment or None, [])
                for row in body.rows
            ),
            body.item_comments,
        )

    @router.get("/native/rubrics")
    def rubrics(run_id: str):
        return checked(reviews.approved_rubrics)

    @router.post("/native/open")
    async def open_review(run_id: str, request: Request):
        body = await _body(request, OpenReview, 2 * 1024 * 1024)
        return await run_in_threadpool(
            checked,
            lambda: reviews.open_review(
                run_id,
                body.mode,
                body.selection,
                body.rubric,
                allow_html=body.allow_html,
            ),
        )

    @router.get("/native/{review_id}/evidence/{item}")
    def evidence(run_id: str, review_id: ReviewId, item: str, artifact: int | None = None):
        data, filename = checked(reviews.evidence, run_id, review_id, item, artifact)
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        })

    @router.get("/native/{review_id}/entries/{item}")
    def entries(run_id: str, review_id: ReviewId, item: ItemAlias):
        return checked(reviews.item_entries, run_id, review_id, item)

    @router.post("/native/preview")
    async def native_preview(run_id: str, request: Request):
        body = await _body(request, NativeReview)
        preview = (await run_in_threadpool(checked, native_check, run_id, body))[0]
        return {k: v for k, v in preview.items() if k not in {"reviewer", "review_date"}}

    @router.post("/native/confirm")
    async def native_confirm(run_id: str, request: Request):
        body = await _body(request, NativeConfirmation)

        def save():
            return reviews.confirm_preview(native_check(run_id, body), body.confirmation)

        record = await run_in_threadpool(checked, save)
        return {key: record[key] for key in ("submission_id", "imported_at", "counts")}

    @router.get("/native/history")
    def history(run_id: str, mode: Mode = "lite"):
        return checked(reviews.human_history, run_id, mode)

    @router.get("/native/history/{submission_id}")
    def revision(run_id: str, submission_id: ReviewId, mode: Mode = "lite"):
        return checked(reviews.human_revision, run_id, mode, submission_id)

    @router.post("/export")
    async def export(run_id: str, request: Request):
        body = await _body(request, Export, 2 * 1024 * 1024)
        try:
            key, data = await run_in_threadpool(_export_bundle, reviews, run_id, body)
        except ReviewError as exc:
            raise ServiceError(str(exc)) from None
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="review-{key}.zip"',
            },
        )

    @router.post("/preview")
    async def preview(run_id: str, request: Request):
        body = await _body(request, WorkbookUpload)
        try:
            return await run_in_threadpool(lambda: reviews.preview(body.data(), run_id=run_id))
        except ReviewError as exc:
            raise ServiceError(str(exc)) from None

    @router.post("/confirm")
    async def confirm(run_id: str, request: Request):
        body = await _body(request, Confirmation)
        try:
            record = await run_in_threadpool(
                lambda: reviews.confirm(body.data(), body.confirmation, run_id=run_id)
            )
        except ReviewError as exc:
            raise ServiceError(str(exc)) from None
        return {key: record[key] for key in ("submission_id", "imported_at", "counts")}

    @router.get("/summary")
    def summary(run_id: str, study: str, version: str):
        try:
            return reviews.summary(study, version, run_id=run_id)
        except ReviewError as exc:
            raise ServiceError(str(exc)) from None

    return router
