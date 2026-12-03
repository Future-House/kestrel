"""Row readers, declarative filters, the perturbation library, templates, and the sandboxed
python step. Everything here except ``run_python_step`` is pure, trusted Kestrel code."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kestrel.models.common import canonical_json
from kestrel.recipes.models import Predicate, PythonStep, RowFormat

Row = dict[str, Any]


class RecipeError(ValueError):
    """The recipe cannot be replayed as written (fails loudly; nothing is guessed)."""


class UndeclaredGradingChange(RecipeError):
    pass


# ---------------------------------------------------------------- reading


def read_rows(path: Path, fmt: RowFormat) -> list[Row]:
    if fmt == RowFormat.JSONL:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(ln) for ln in lines if ln.strip()]
    if fmt == RowFormat.JSON:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            data = data["rows"]
        if not isinstance(data, list):
            raise RecipeError(f"{path.name}: JSON must be a list of rows")
        return data
    if fmt == RowFormat.CSV:
        return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))
    if fmt == RowFormat.PARQUET:
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:
            raise ImportError("Reading parquet needs the 'hf' extra (pyarrow)") from exc
        return pq.read_table(path).to_pylist()
    raise RecipeError(f"unsupported format {fmt}")


def rows_sha256(rows: list[Row]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- field access + templates

_PATH = re.compile(
    r"^[A-Za-z0-9_]+(?:\[[A-Za-z0-9._/-]+\])*(?:\.[A-Za-z0-9_]+(?:\[[A-Za-z0-9._/-]+\])*)*$"
)
_PATH_TOKEN = re.compile(r"([A-Za-z0-9_]+)|\[([A-Za-z0-9._/-]+)\]")
_PLACEHOLDER = re.compile(r"\{\{|\}\}|\{([^{}]*)\}")


def _path_parts(path: str) -> list[str]:
    if not _PATH.match(path):
        raise RecipeError(f"invalid field path {path!r}")
    parts: list[str] = []
    for m in _PATH_TOKEN.finditer(path):
        part = m.group(1) if m.group(1) is not None else m.group(2)
        if ".." in part:
            raise RecipeError(f"invalid field path {path!r}")
        parts.append(part)
    return parts


def get_field(row: Row, path: str) -> Any:
    """Key lookup into dicts/lists (``context.contexts`` or ``files[a.yaml].text``).

    No attribute access and no calls.
    """
    cur: Any = row
    for part in _path_parts(path):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        return "\n\n".join(_text(x) for x in v)
    if isinstance(v, dict):
        return canonical_json(v)
    return str(v)


def render(template: str, row: Row) -> str:
    """``{field.path}`` placeholders; ``{{``/``}}`` are literal braces; lists join by blank line."""

    def sub(m: re.Match) -> str:
        if m.group(0) == "{{":
            return "{"
        if m.group(0) == "}}":
            return "}"
        return _text(get_field(row, m.group(1).strip()))

    return _PLACEHOLDER.sub(sub, template)


def template_fields(template: str) -> list[str]:
    return [m.group(1).strip() for m in _PLACEHOLDER.finditer(template) if m.group(1)]


# ---------------------------------------------------------------- filters


def predicate_holds(p: Predicate, row: Row) -> bool:
    v = get_field(row, p.field)
    if p.equals is not None and v != p.equals:
        return False
    if p.in_ is not None and v not in p.in_:
        return False
    if p.not_in is not None and v in p.not_in:
        return False
    if p.not_empty and (v is None or v == "" or v == [] or v == {}):
        return False
    n = len(v) if isinstance(v, str | list) else None
    if p.min_length is not None and (n is None or n < p.min_length):
        return False
    return not (p.max_length is not None and (n is None or n > p.max_length))


# ---------------------------------------------------------------- perturbation library


@dataclass(frozen=True)
class Perturbation:
    name: str
    changes_grading_semantics: bool
    description: str
    fn: Callable[[Row, dict, str], Row]


def _shuffle_options(row: Row, params: dict, row_id: str) -> Row:
    field = str(params.get("field", "options"))
    opts = get_field(row, field)
    if not isinstance(opts, list):
        raise RecipeError(f"shuffle_options: {field!r} is not a list")
    if "." in field:
        raise RecipeError("shuffle_options: nested fields are not supported")
    new = list(opts)
    random.Random(f"{params.get('seed', 0)}:{row_id}").shuffle(new)
    return {**row, field: new}


def _drop_field(row: Row, params: dict, row_id: str) -> Row:
    field = str(params["field"])
    if "." in field:
        raise RecipeError("drop_field: nested fields are not supported")
    return {k: v for k, v in row.items() if k != field}


def _rename_field(row: Row, params: dict, row_id: str) -> Row:
    src, dst = str(params["field"]), str(params["to"])
    if src not in row:
        return row
    out = {k: v for k, v in row.items() if k != src}
    out[dst] = row[src]
    return out


# Known semantic effect of each perturbation. A recipe must declare the same value.
PERTURBATIONS: dict[str, Perturbation] = {
    p.name: p
    for p in (
        Perturbation(
            "shuffle_options",
            False,
            "Deterministically reorder a list-valued options field (reference is by text).",
            _shuffle_options,
        ),
        Perturbation(
            "drop_field",
            True,
            "Remove a row field (e.g. the evidence passage); the original answer may no longer "
            "be derivable from the task, so grading semantics change.",
            _drop_field,
        ),
        Perturbation("rename_field", False, "Rename a row field.", _rename_field),
    )
}


# ---------------------------------------------------------------- sandboxed python step


def run_python_step(
    step: PythonStep, rows: list[Row], *, sandbox, id_field: str
) -> tuple[list[Row], dict]:
    """Run a recipe ``python`` step in the sandbox (never in-process). Returns rows + a record."""
    from kestrel.sandbox import SandboxJob, SandboxLimits

    with tempfile.TemporaryDirectory(prefix="kestrel-pystep-") as td:
        tdp = Path(td)
        inp = tdp / "rows.jsonl"
        inp.write_text("".join(canonical_json(r) + "\n" for r in rows), encoding="utf-8")
        res = sandbox.run(
            SandboxJob(code=step.code, inputs={"rows.jsonl": inp}, limits=SandboxLimits()),
            tdp / "out",
        )
        if not res.ok:
            raise RecipeError(
                f"python step failed in sandbox ({res.backend}): rc={res.returncode} "
                f"killed={res.killed_reason} violations={res.violations} "
                f"stderr={res.stderr[-500:]!r}"
            )
        outp = tdp / "out" / "rows.jsonl"
        if not outp.exists():
            raise RecipeError("python step wrote no OUTPUT_DIR/rows.jsonl")
        new_rows = read_rows(outp, RowFormat.JSONL)
    before = {str(get_field(r, id_field)) for r in rows}
    added = [
        str(get_field(r, id_field)) for r in new_rows if str(get_field(r, id_field)) not in before
    ]
    if added:
        raise RecipeError(
            f"python step introduced rows not in the source ({len(added)}, e.g. {added[:3]}); "
            "recipes derive tasks from source rows only"
        )
    return new_rows, {
        "op": "python",
        "code_sha256": step.code_sha256,
        "sandbox_backend": res.backend,
    }
