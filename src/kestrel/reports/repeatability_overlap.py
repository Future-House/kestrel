"""Describe overlap and recurrence in observed term sets."""

from collections import Counter
from html import escape
from pathlib import Path
from textwrap import fill

import matplotlib as mpl
from matplotlib import style
from matplotlib.figure import Figure
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator

from kestrel.reports.repeatability_figures import _GREY, STYLE, _save

_SEGMENTS = ("left_only", "shared", "right_only")
_COLORS = ("#CCAC62", "#0072B2", "#A891C5")


def _sets(run: dict) -> dict[str, set[str]]:
    return {k: set(v) for k, v in (run["observation"] or {}).get("sets", {}).items()}


def _models(run: dict) -> set[str]:
    usage = run["usage"]
    return {row["model"] for row in usage["by_model"] or [] if row.get("model")} or (
        {usage["model"]} if usage["model"] else set()
    )


def _pair_status(left: dict, right: dict, expected: dict) -> str:
    if any(
        r["handoff_status"] != "available" or r["status"] == "incomplete" for r in (left, right)
    ):
        return "handoff unavailable or incomplete"
    a, b = left["uploaded_sha256"], right["uploaded_sha256"]
    if any(a[k] != b[k] for k in a.keys() & b.keys()) or any(
        value != expected[k] for hashes in (a, b) for k, value in hashes.items() if k in expected
    ):
        return "uploaded input mismatch"
    for key in ("job_name", "deployment_revision"):
        if left[key] and right[key] and left[key] != right[key]:
            return key.replace("_", " ") + " mismatch"
    a_models, b_models = _models(left), _models(right)
    if a_models and b_models and a_models != b_models:
        return "reported model mismatch"
    return "evaluable"


def _counts(a: set[str], b: set[str]) -> dict:
    shared, union = len(a & b), len(a | b)
    return {
        "left_only": len(a) - shared,
        "shared": shared,
        "right_only": len(b) - shared,
        "jaccard": shared / union if union else None,
    }


def _data(runs: list, pairs: list, fields: dict, case) -> tuple[dict, dict]:
    sets = {r["replicate"]: _sets(r) for r in runs}
    sizes = [
        {"attempt": i, "fields": {k: len(s[k]) if k in s else None for k in fields}}
        for i, s in sets.items()
    ]
    pair_data = []
    by_rep = {r["replicate"]: r for r in runs}
    available_pairs = {(p["left"], p["right"]) for p in pairs}
    if case.display_pairs is not None and (
        len(set(case.display_pairs)) != len(case.display_pairs)
        or set(case.display_pairs) - available_pairs
    ):
        raise ValueError(f"Display pairs must be unique indexed pairs for {case.label}")
    for pair in pairs:
        i, j = pair["left"], pair["right"]
        a, b = sets[i], sets[j]
        status = _pair_status(by_rep[i], by_rep[j], case.expected_upload_sha256)
        pair_data.append(
            {
                "left": i,
                "right": j,
                "displayed": case.display_pairs is None or (i, j) in case.display_pairs,
                "status": status,
                "fields": {
                    k: _counts(a[k], b[k]) if status == "evaluable" and k in a and k in b else None
                    for k in fields
                },
            }
        )
    frequencies = {k: Counter(t for s in sets.values() for t in s.get(k, ())) for k in fields}
    measured = {k: sum(k in s for s in sets.values()) for k in fields}
    recurrence = {}
    term_rows = {}
    for k, freq in frequencies.items():
        bins = Counter(freq.values())
        recurrence[k] = [bins[i] for i in range(1, measured[k] + 1)]
        term_rows[k] = [
            (t, n, [None if k not in s else t in s[k] for s in sets.values()])
            for t, n in sorted(freq.items())
        ]
    return {"sizes": sizes, "pairs": pair_data, "recurrence": recurrence}, term_rows


def _term_table(path: Path, label: str, runs: list, data: dict, terms: dict, fields: dict) -> None:
    label = escape(label)
    lines = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        f"<title>{label}: exact term presence</title>",
        "<style>body{font:1rem system-ui;margin:2rem}table{border-collapse:collapse}"
        "th,td{padding:.35rem .6rem;text-align:left;border-bottom:1px solid #ccc}"
        "tbody tr:nth-child(even){background:#f3f5f7}</style>",
        f"<h1>{label}: exact term presence</h1>",
        "<p>Use the browser Find command to search all terms. An unavailable field is not "
        "an observed absence. The frequency denominator is the number of observed handoffs "
        "for that field.</p>",
    ]
    for k, title in fields.items():
        n = len(data["recurrence"][k])
        lines.append(f"<h2>{escape(title)} ({n}/{len(runs)} available)</h2>")
        if not terms[k]:
            lines.append("<p>No observed terms.</p>")
            continue
        header = "".join(
            f'<th scope="col">{r["replicate"]} '
            f"({escape(r['handoff_status'].replace('_', ' '))})</th>"
            for r in runs
        )
        lines.append(
            '<table><thead><tr><th scope="col">Term</th><th scope="col">Frequency</th>'
            f"{header}</tr></thead><tbody>"
        )
        for term, count, present in terms[k]:
            cells = "".join(
                f"<td>{'unavailable' if v is None else 'present' if v else 'absent'}</td>"
                for v in present
            )
            lines.append(f"<tr><td>{escape(term)}</td><td>{count}/{n}</td>{cells}</tr>")
        lines.append("</tbody></table>")
    path.write_text("\n".join([*lines, "</html>", ""]), encoding="utf-8")


def _overlap(path: Path, data: dict, runs: list, fields: dict) -> None:
    shown = [p for p in data["pairs"] if p["displayed"]]
    nfields = len(fields)
    fig = Figure(
        figsize=(3.6 + 2.6 * len(shown), max(3.2, max(0.7, 0.18 * len(runs)) * nfields + 1.8)),
        layout="constrained",
    )
    ax, *others = fig.subplots(1, len(shown) + 1, sharey=True, squeeze=False)[0]
    max_size = max((n or 0 for s in data["sizes"] for n in s["fields"].values()), default=0)
    for r, row in enumerate(data["sizes"]):
        for y, value in enumerate(row["fields"].values()):
            if value is not None:
                offset = (r - (len(runs) - 1) / 2) * 0.76 / len(runs)
                ax.text(
                    value,
                    y + offset,
                    str(row["attempt"]),
                    va="center",
                    ha="center",
                    color="white",
                    fontsize=7,
                    bbox={"boxstyle": "circle,pad=0.08", "fc": "#245673", "ec": "none"},
                )
    ax.set(
        yticks=range(nfields),
        yticklabels=[fill(s, 22) for s in fields.values()],
        ylim=(nfields - 0.5, -0.5),
        xlim=(-1, max(3, max_size) * 1.08),
        xlabel="Distinct terms",
    )
    max_union = max(
        (sum(v[k] for k in _SEGMENTS) for p in shown for v in p["fields"].values() if v), default=1
    )
    max_union = max(1, max_union)
    for pair_ax, p in zip(others, shown, strict=True):
        pair_ax.set_title(f"{p['left']} vs {p['right']}")
        pair_ax.set(xlabel="Terms in union", xlim=(0, max_union * 1.31))
        for y, counts in enumerate(p["fields"].values()):
            if counts is None:
                pair_ax.text(0, y, "Unscored", va="center", color="#555555", fontsize=8)
                continue
            left = 0
            for seg, color in zip(_SEGMENTS, _COLORS, strict=True):
                value = counts[seg]
                pair_ax.barh(y, value, left=left, height=0.65, color=color, zorder=3)
                if value >= max_union * 0.08:
                    pair_ax.text(
                        left + value / 2,
                        y,
                        str(value),
                        ha="center",
                        va="center",
                        fontsize=8,
                        color="white" if seg == "shared" else "#202020",
                    )
                left += value
            j = counts["jaccard"]
            pair_ax.text(
                left + max_union * 0.025,
                y,
                "J=N/A" if j is None else f"J={j:.2f}",
                va="center",
                fontsize=8,
            )
    for axis in (ax, *others):
        axis.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
        axis.set_axisbelow(True)
        axis.grid(axis="x", color=_GREY)
    if shown:
        fig.legend(
            [Patch(color=c) for c in _COLORS],
            ["A only", "Shared", "B only"],
            loc="outside lower center",
            ncol=3,
        )
    _save(fig, path)


def _recurrence(path: Path, data: dict, indexed: int, fields: dict) -> None:
    fig = Figure(figsize=(7.2, max(2.7, 0.44 * len(fields) + 1.8)), layout="constrained")
    ax = fig.subplots()
    bins = data["recurrence"]
    largest = max((len(row) for row in bins.values()), default=0)
    colors = mpl.colormaps["Blues"].resampled(max(largest, 2) + 3)(range(2, largest + 2))
    for y, counts in enumerate(bins.values()):
        left = 0
        for i, count in enumerate(counts):
            if count:
                ax.barh(y, count, left=left, color=colors[i], height=0.68, zorder=3)
            left += count
        if not counts:
            ax.text(0, y, "Unobserved", va="center", fontsize=8)
    ax.set(
        yticks=range(len(fields)),
        ylim=(len(fields) - 0.5, -0.5),
        xlabel="Distinct terms",
        yticklabels=[f"{fields[k]}  ({len(bins[k])}/{indexed} available)" for k in fields],
    )
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_axisbelow(True)
    ax.grid(axis="x", color=_GREY)
    if largest:
        fig.legend(
            [Patch(color=c) for c in colors],
            list(range(1, largest + 1)),
            title="Handoffs containing term",
            loc="outside lower center",
            ncol=min(largest, 8),
        )
    _save(fig, path)


def render(out: Path, config, runs: list, pairs: list, summary: dict, slug_for) -> tuple[dict, str]:
    data, lines = (
        {},
        [
            f"# {config.title}",
            "",
            config.method,
            "",
            config.limits,
            "",
            "[Attempts and usage](runs.json) "
            "· [Overlap counts and coverage bins](set-overlap.json) "
            "· [All-pairs equality and input checks](pairs.json) "
            "· [Frequency data](frequencies.json) · [Pins](manifest.json)",
        ],
    )
    with mpl.rc_context(rc=mpl.rcParamsDefault), style.context(str(STYLE)):
        for key, item in summary.items():
            rr = [r for r in runs if r["case"] == key]
            pp = [p for p in pairs if p["case"] == key]
            case = config.cases[key]
            d, terms = _data(rr, pp, config.metrics, case)
            data[key] = d
            slug = slug_for(key)
            overlap, recurrence, terms_file = (
                f"{p}--{slug}.{ext}"
                for p, ext in (
                    ("set-overlap", "svg"),
                    ("term-recurrence", "svg"),
                    ("term-presence", "html"),
                )
            )
            _overlap(out / overlap, d, rr, config.metrics)
            _recurrence(out / recurrence, d, len(rr), config.metrics)
            _term_table(out / terms_file, case.label, rr, d, terms, config.metrics)
            shown = [p for p in d["pairs"] if p["displayed"]]
            evaluable = [p for p in d["pairs"] if all(v is not None for v in p["fields"].values())]
            displayed_evaluable = sum(p["displayed"] for p in evaluable)
            available = item["handoffs"].get("available", 0)
            lines.extend(
                [
                    "",
                    f"## {case.label}",
                    "",
                    f"{available} / {len(rr)} indexed handoffs available. "
                    f"{displayed_evaluable} / {len(shown)} displayed pairs evaluable; "
                    f"{len(evaluable)} / {len(pp)} indexed pairs evaluable overall.",
                    "",
                    f"![Distinct term counts and overlap by field]({overlap})",
                    "",
                    "In the left panel, numbered dots show distinct literal strings by attempt. "
                    "See the attempt table for handoff status. Pair bars show "
                    "A-only, shared, and B-only counts. Jaccard divides shared terms by the union "
                    "and is undefined for an empty union. Unscored pairs have no bar; overlapping "
                    "pairs in the supplement are descriptive.",
                    "",
                ]
            )
            for p in shown:
                if p["status"] != "evaluable":
                    lines.extend([f"Pair {p['left']} vs {p['right']}: {p['status']}.", ""])
            lines.extend(
                [
                    f"![Counts of terms by recurrence]({recurrence})",
                    "",
                    "Each segment counts terms observed in exactly the indicated number of "
                    "handoffs. The denominator for recurrence excludes unobserved handoffs.",
                    "",
                    f"[Full searchable term-by-attempt table]({terms_file}).",
                ]
            )
    return data, "\n".join(lines) + "\n"
