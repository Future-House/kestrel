"""Report observed costs for caller-attributed execution IDs in saved usage responses."""

from __future__ import annotations

import csv
import io
import json
import math
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

_COLUMNS = ("case", "step", "execution_id")


def _assignments(source: bytes) -> dict[tuple[str, str], set[str]]:
    groups: dict[tuple[str, str], set[str]] = {}
    for line, row in enumerate(csv.reader(io.StringIO(source.decode("utf-8-sig"))), 1):
        if line == 1:
            if tuple(row) != _COLUMNS:
                raise ValueError("Expected assignments CSV header: case,step,execution_id")
            continue
        if len(row) != 3 or not all(value.strip() for value in row[:2]):
            raise ValueError(f"Expected case, step, and optional execution_id on line {line}")
        case, step, execution_id = (value.strip() for value in row)
        ids = groups.setdefault((case, step), set())
        if execution_id:
            ids.add(execution_id)
    if not groups:
        raise ValueError("The assignments CSV must declare at least one case and step")
    return groups


def _observations(files: list[Path], ids: set[str]) -> tuple[dict, dict]:
    amounts: dict[str, set[Decimal]] = defaultdict(set)
    hashes = {}
    for path in files:
        data = path.read_bytes()
        hashes[path.name] = sha256(data).hexdigest()
        payload = json.loads(data, parse_float=Decimal)
        if not isinstance(payload, dict) or not isinstance(payload.get("executions"), list):
            raise ValueError(f"Expected an executions list in {path}")
        for row in payload["executions"]:
            if not isinstance(row, dict) or not isinstance(row.get("execution_id"), str):
                raise ValueError(f"Expected an execution_id in {path}")
            key = row["execution_id"]
            value = row.get("cost_usd")
            if key not in ids or value is None:
                continue
            if type(value) not in (int, Decimal) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Expected a finite, non-negative execution cost_usd in {path}")
            amounts[key].add(Decimal(value))
    return amounts, hashes


def _table(groups: dict, amounts: dict) -> list[dict]:
    shared = {
        key
        for key, count in Counter(k for ids in groups.values() for k in ids).items()
        if count > 1
    }
    rows = []
    for (case, step), ids in groups.items():
        exclusive = ids - shared
        priced = [
            next(iter(amounts[key])) for key in sorted(exclusive) if len(amounts.get(key, ())) == 1
        ]
        rows.append(
            {
                "case": case,
                "step": step,
                "linked_executions": len(ids),
                "priced_executions": len(priced),
                "missing_usage": sum(key not in amounts for key in exclusive),
                "conflicting_usage": sum(len(amounts.get(key, ())) > 1 for key in exclusive),
                "shared_executions": len(ids & shared),
                "observed_usd": format(sum(priced), "f") if priced else None,
            }
        )
    return rows


def render_costs(rows: list[dict], path: Path) -> dict:
    """Render PNG and SVG cost bars from measured rows, without reading receipts."""
    import matplotlib as mpl
    from matplotlib import style
    from matplotlib.figure import Figure

    from kestrel.reports.repeatability_figures import STYLE, _save, versions

    cases: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        cases[row["case"]].append(row)
    with mpl.rc_context(rc=mpl.rcParamsDefault), style.context(str(STYLE)):
        fig = Figure(
            figsize=(7, max(2.25, 0.45 * len(rows) + 0.65 * len(cases) + 0.55)),
            layout="constrained",
        )
        axes = fig.subplots(len(cases), 1, sharex=True, squeeze=False).ravel()
        upper = max((float(row["observed_usd"] or 0) for row in rows), default=0)
        for ax, (case, group) in zip(axes, cases.items(), strict=True):
            if len(cases) > 1:
                ax.set_title(case, loc="left")
            ax.set_yticks(range(len(group)), [row["step"] for row in group])
            ax.set_ylim(len(group) - 0.5, -0.5)
            ax.set_xlim(0, upper * 1.07 if upper else 1)
            ax.grid(axis="x", color="#DDDDDD", linewidth=0.5)
            ax.set_axisbelow(True)
            for i, row in enumerate(group):
                priced, linked = row["priced_executions"], row["linked_executions"]
                label = f"{priced}/{linked} priced" if linked else "No linked IDs"
                if priced:
                    usd = float(row["observed_usd"])
                    if usd:
                        ax.barh(i, usd, color="#0072B2", height=0.55)
                    else:
                        ax.plot(0, i, "o", color="#0072B2", markersize=4, clip_on=False)
                    label = f"${usd:,.2f} ({label})"
                ax.text(
                    1.03,
                    i,
                    label,
                    transform=ax.get_yaxis_transform(),
                    va="center",
                    fontsize=9,
                )
        axes[-1].set_xlabel("Provider-observed USD")
        _save(fig, path)
    return {**versions(), "style_sha256": sha256(STYLE.read_bytes()).hexdigest()}


def _write_caption(rows: list[dict], path: Path) -> None:
    cases = ", ".join(dict.fromkeys(row["case"] for row in rows))
    path.write_text(
        f"![Observed LLM costs and pricing coverage by step](costs.svg)\n\n"
        f"Provider-observed LLM USD for {cases}. Bars sum priced linked executions; "
        "the labels give priced and linked counts. An unpriced step has no cost value. "
        "Linked executions are execution IDs explicitly assigned to a step. The figure "
        "only covers those IDs, so a subtotal may not cover the entire run. "
        "[Source table](costs.csv).\n",
        encoding="utf-8",
    )


def measure_costs(assignments: bytes, receipts: list[Path]) -> tuple[list[dict], dict]:
    """Measure explicitly assigned executions and return cost rows and receipt hashes."""
    groups = _assignments(assignments)
    amounts, hashes = _observations(receipts, set().union(*groups.values()))
    return _table(groups, amounts), hashes


def report(assignments: Path, usage_dir: Path, out: Path) -> Path:
    """Write the cost table, figure, caption, and source checksums."""
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output directory already exists: {out}")
    data = assignments.read_bytes()
    files = sorted(path for path in usage_dir.glob("*.json") if path.is_file())
    if not files:
        raise ValueError("Usage directory must contain saved per-execution usage JSON files")
    rows, hashes = measure_costs(data, files)
    out.mkdir(parents=True, exist_ok=False)
    table, image = out / "costs.csv", out / "costs.svg"
    with table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    rendering = render_costs(rows, image)
    caption = out / "report.md"
    _write_caption(rows, caption)
    manifest = {
        "schema_version": "kestrel.cost_report/v1",
        "assignments_sha256": sha256(data).hexdigest(),
        "usage_files": hashes,
        "rendering": rendering,
        "outputs": {
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in (table, image, image.with_suffix(".png"), caption)
        },
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return out
