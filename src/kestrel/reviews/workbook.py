"""Macro-free Excel export and bounded workbook parsing."""

from __future__ import annotations

import re
from io import BytesIO
from itertools import islice
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from kestrel.reviews.evidence import ReviewError
from kestrel.reviews.models import MAX_ROWS, Rubric, digest, encoded, review_rows, reviewer_metadata

try:
    from openpyxl import DEFUSEDXML, Workbook, load_workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
    from openpyxl.utils.exceptions import InvalidFileException
    from openpyxl.worksheet.hyperlink import Hyperlink
except ModuleNotFoundError as exc:
    if exc.name != "openpyxl":
        raise
    raise ReviewError("Workbook processing requires the fhkestrel[review] extra.") from exc

MAX_WORKBOOK = 12 * 1024 * 1024
MAX_SHEET_TEXT_BYTES = 16 * 1024 * 1024
_SCHEMA = "kestrel.review_workbook/v1"
_HEADERS = ("Item", "Criterion", "Score", "Comment")
_PREVIEW_CHARS = 2500
_ILLEGAL = re.compile(r"[\ud800-\udfff\ufffe\uffff]")


def _text(text: str, limit: int = 16000) -> str:
    text = ILLEGAL_CHARACTERS_RE.sub(lambda m: repr(m[0])[1:-1], text)
    text = _ILLEGAL.sub(lambda m: repr(m[0])[1:-1], text)
    return text if len(text) <= limit else text[:limit] + " … (see full evidence file)"


def _row(sheet, values):
    cells = [Cell(sheet, value=_text(v) if isinstance(v, str) else v) for v in values]
    for cell in cells:
        if isinstance(cell.value, str):
            cell.data_type = "s"  # Never let cell text become a formula or Excel error.
    sheet.append(cells)
    return cells


def _metadata(manifest):
    rubric = manifest["rubric"]
    return [
        ("Workbook schema", _SCHEMA),
        ("Package ID", manifest["export_id"]),
        ("Study", rubric["study_id"]),
        ("Rubric version", rubric["version"]),
        ("Rubric SHA-256", digest(rubric)),
        ("Rubric status", rubric["status"]),
        ("Approved by", rubric["approved_by"]),
        ("Mode", manifest["mode"]),
        ("Exported at (UTC)", manifest["exported_at"]),
    ]


def _rubric_rows(rubric):
    yield ("Criterion", "Instructions", "Scale type", "Code", "Meaning")
    for c in rubric.criteria:
        options = sorted(c.scale.items())
        if c.allow_missing:
            options.append(("missing", "Evidence is unavailable or insufficient."))
        if c.allow_not_applicable:
            options.append(("not_applicable", "This criterion does not apply to this item."))
        for code, meaning in options:
            yield (c.id, c.instructions, c.scale_type, code, meaning)


def package(manifest, items, rubric: Rubric) -> tuple[bytes, str]:
    wb = Workbook()
    cover = wb.active
    cover.title = "Package"
    for row in _metadata(manifest):
        _row(cover, row)
    _row(cover, ("Reviewer name or ID", None))[1].number_format = "@"
    _row(cover, ("Review date (YYYY-MM-DD)", None))
    _row(cover, ("Instructions", "Extract the whole ZIP before opening review.xlsx."))
    _row(cover, ("Instructions", "Enter scores and comments on Review, then return review.xlsx."))
    _row(cover, ("Instructions", "Use Rubric score codes exactly. Blank scores are incomplete."))
    cover.column_dimensions["A"].width = 27
    cover.column_dimensions["B"].width = 88
    reviews = wb.create_sheet("Review")
    criteria = wb.create_sheet("Rubric")
    evidence = wb.create_sheet("Evidence")
    for sheet in (reviews, criteria, evidence):
        sheet.freeze_panes = "B2"
        sheet.column_dimensions["A"].width = 18
        sheet.column_dimensions["B"].width = 35
        sheet.column_dimensions["C"].width = 32
        sheet.column_dimensions["D"].width = 68
    criteria.column_dimensions["E"].width = 55
    evidence.column_dimensions["E"].width = 75
    _row(reviews, _HEADERS)
    for row in _rubric_rows(rubric):
        _row(criteria, row)
    _row(evidence, ("Item", "Kind", "Evidence or artifact", "Preview", "Availability"))
    allow_html = bool(manifest.get("allow_html", False))
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        if "coverage" in manifest:
            archive.writestr("coverage.json", encoded(manifest["coverage"]))
        for alias, item in items.items():
            target = f"evidence/{alias}.json"
            archive.writestr(target, encoded(item.body()))
            preview = encoded({"context": item.context, "output": item.output}).decode()
            _, _, link, *_ = _row(
                evidence,
                (
                    alias,
                    item.kind,
                    target,
                    _text(preview, _PREVIEW_CHARS),
                    " ".join(item.notes) or "Recorded",
                ),
            )
            link.hyperlink = target
            item_row = link.row
            for i, file in enumerate(item.files, 1):
                relative = f"evidence/{alias}-{i}{file.download_suffix(allow_html=allow_html)}"
                if file.data is not None:
                    archive.writestr(relative, file.data)
                _, _, link, *_ = _row(
                    evidence,
                    (
                        alias,
                        file.label,
                        relative if file.data is not None else None,
                        None,
                        "Recorded" if file.data is not None else "Unavailable",
                    ),
                )
                if file.data is not None:
                    link.hyperlink = relative
            for criterion in rubric.criteria:
                cell, _, score, comment = _row(reviews, (alias, criterion.id, None, None))
                cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'Evidence'!A{item_row}")
                score.number_format = comment.number_format = "@"
        reviews.auto_filter.ref = reviews.dimensions
        for sheet in (criteria, evidence):
            _check_cells(sheet.values)
        xlsx = BytesIO()
        wb.save(xlsx)
        workbook = xlsx.getvalue()
        _check_zip(workbook)
        archive.writestr("review.xlsx", workbook)
    return output.getvalue(), digest(list(evidence.values))


def _check_zip(data):
    if not data or len(data) > MAX_WORKBOOK:
        raise ReviewError("workbook is empty or exceeds the 12 MiB limit")
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        names = set()
        if len(entries) > 512 or sum(e.file_size for e in entries) > 64 * 1024 * 1024:
            raise ReviewError("workbook ZIP exceeds its expanded size or entry limit")
        for entry in entries:
            name = entry.filename
            if (
                name.startswith("/")
                or "\\" in name
                or ":" in name
                or any(p in {"", ".", ".."} for p in name.rstrip("/").split("/"))
                or name.casefold() in names
                or entry.flag_bits & 1
                or entry.external_attr >> 28 == 0xA
                or "vbaproject" in name.casefold()
            ):
                raise ReviewError("unsafe, duplicate, encrypted, or macro-enabled workbook entry")
            names.add(name.casefold())
        if "xl/workbook.xml" not in names:
            raise ReviewError("upload review.xlsx, not the enclosing ZIP")
        content_types = archive.read("[Content_Types].xml").lower()
        if b"macroenabled" in content_types or b"macrosheet" in content_types:
            raise ReviewError("macro-enabled workbooks are not supported")


def _values(row):
    if any(cell.data_type in {"f", "e"} for cell in row):
        raise ReviewError("formula or error cell in workbook identifiers or metadata")
    return tuple(cell.value for cell in row)


def _bounded_rows(rows, values):
    total = 0
    for i, row in enumerate(rows, 1):
        if i > MAX_ROWS + 1:
            raise ReviewError("workbook has too many rows")
        for value in values(row):
            if isinstance(value, str):
                if len(value) > 32767 or len(value.encode("utf-16-le")) > 2 * 32767:
                    raise ReviewError("workbook exceeds Excel's cell text limit")
                total += len(value.encode())
                if total > MAX_SHEET_TEXT_BYTES:
                    raise ReviewError("workbook exceeds the worksheet text limit")
        yield i, row


def _check_cells(rows):
    for _ in _bounded_rows(rows, tuple):
        pass


def _rows(sheet, columns):
    sheet.reset_dimensions()  # Excel's declared dimensions are not an input trust boundary.
    yield from _bounded_rows(sheet.iter_rows(max_col=columns), lambda r: (c.value for c in r))


def parse(data, get_manifest):
    """Read reviewer-editable cells; report row errors without dropping their values."""
    if not DEFUSEDXML:
        raise ReviewError("Workbook import requires defusedxml enabled by openpyxl.")
    try:
        _check_zip(data)
        wb = load_workbook(BytesIO(data), read_only=True, keep_links=False, data_only=False)
        try:
            return _parse(wb, get_manifest)
        finally:
            wb.close()
    except ReviewError:
        raise
    except (
        BadZipFile,
        InvalidFileException,
        OSError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
        AttributeError,
        IndexError,
        OverflowError,
        SyntaxError,
    ) as exc:
        raise ReviewError(f"malformed review workbook ({type(exc).__name__})") from None


def _parse(wb, get_manifest):
    if set(wb.sheetnames) != {"Package", "Rubric", "Evidence", "Review"}:
        raise ReviewError("expected Package, Rubric, Evidence, and Review worksheets")
    cover = _rows(wb["Package"], 2)
    metadata = [_values(row) for _, row in islice(cover, 9)]
    if len(metadata) != 9 or not isinstance(metadata[1][1], str):
        raise ReviewError("package identifiers missing")
    manifest = get_manifest(metadata[1][1])
    if metadata != _metadata(manifest):
        raise ReviewError("package or rubric identifiers do not match the local export")
    rubric = Rubric.model_validate(manifest["rubric"])
    expected = list(_rubric_rows(rubric))
    actual = [_values(r) for _, r in _rows(wb["Rubric"], 5) if any(c.value is not None for c in r)]
    expected = [tuple(_text(v) if isinstance(v, str) else v for v in r) for r in expected]
    if actual != expected:
        raise ReviewError("rubric sheet differs from the local export")
    evidence = [
        _values(r) for _, r in _rows(wb["Evidence"], 5) if any(c.value is not None for c in r)
    ]
    if digest(evidence) != manifest["evidence_sheet_sha256"]:
        raise ReviewError("evidence sheet differs from the local export")
    reviewer_row = next(cover, (0, ()))[1]
    date_row = next(cover, (0, ()))[1]
    if len(reviewer_row) != 2 or len(date_row) != 2:
        raise ReviewError("reviewer metadata rows missing")
    reviewer_label, reviewer = _values(reviewer_row)
    date_label, reviewed_at = _values(date_row)
    if (reviewer_label, date_label) != ("Reviewer name or ID", "Review date (YYYY-MM-DD)"):
        raise ReviewError("reviewer metadata labels changed")
    source = _rows(wb["Review"], 4)
    if _values(next(source, (0, ()))[1]) != _HEADERS:
        raise ReviewError("unexpected Review column headers")
    responses = []
    for _, cells in source:
        if all(cell.value is None for cell in cells):
            continue
        item, criterion = _values(cells[:2])
        score, comment = (cell.value for cell in cells[2:])
        errors = ["Formula or Excel error in score or comment."] if any(
            c.data_type in {"f", "e"} for c in cells[2:]
        ) else []
        responses.append((item, criterion, score, comment, errors))
    try:
        reviewer, reviewed_at = reviewer_metadata(reviewer, reviewed_at)
        rows = review_rows(rubric, manifest["items"], responses)
    except ValueError as exc:
        raise ReviewError(str(exc)) from exc
    return manifest, reviewer, reviewed_at, rows
