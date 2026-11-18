"""Render a human-readable Markdown report from ``run.json``. Per-dimension, no single score."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from kestrel.models.run import migrate_run

__all__ = ["migrate_run", "render", "write_report"]

DIMENSION_ORDER = [
    "construct_validity",
    "diagnostic_sensitivity",
    "integrity",
    "executability",
    "reproducibility",
    "researcher_efficiency",
    "resource_use",
]


def _fmt(m: dict[str, Any]) -> str:
    if m["status"] == "computed":
        v = m["value"]
        return f"{v:.3g}" if isinstance(v, float) else str(v)
    return {"not_applicable": "n/a", "missing_label": "—label", "error": "ERR"}.get(
        m["status"], m["status"]
    )


def _f2(x: float | None) -> str:
    return f"{x:.2f}" if x is not None else "—"


def _arrow(m: dict[str, Any]) -> str:
    return {True: " ↑", False: " ↓"}.get(m.get("higher_is_better"), "")


def render(run: dict[str, Any]) -> str:
    run = migrate_run(run)
    s = run["suite"]
    out: list[str] = [f"# Kestrel Design Bench run `{run['run_id']}`", ""]
    if s["provenance"] == "synthetic_fixture":
        out += [
            "> **Synthetic fixture suite.** Cases, task pools, the toy agent, and mutations were "
            "written by Kestrel maintainers to test infrastructure. Numbers below are NOT research "
            "results and say nothing about real agents or real evaluation-design systems.",
            "",
        ]
    env = run["environment"]
    out += [
        f"- Suite: `{s['suite_id']}` v{s['version']} ({s['provenance']}), "
        f"fingerprint `{s['fingerprint'][:19]}…`",
        f"- Created: {run['created']}",
        f"- Kestrel {env['kestrel_version']}, Python {env['python']}, {env['platform']}",
        f"- Seed: {run['config']['seed']}; split: {run['config']['split']}; "
        f"paid API allowed: {run['config']['allow_paid_api']}",
        f"- Agent under test: {s['agent']}; detection threshold: {s['detection_threshold']}",
    ]
    vs = s.get("variant_set")
    if vs:
        out.append(
            f"- Variants: {len(s.get('variants', []))} approved from `{vs['path']}` "
            f"({vs['manual_interventions']} logged manual interventions by "
            f"{', '.join(vs['actors']) or 'nobody'})"
        )
    cfg = run["config"]
    if cfg.get("metric_profile"):
        mp = cfg["metric_profile"]
        out.append(f"- Metric profile: `{mp['name']}` ({mp['hash']})")
    if cfg.get("preregistration"):
        pr = cfg["preregistration"]
        out.append(f"- Pre-registration: `{pr['study_id']}` ({pr['lock_hash']})")
    out += [
        "",
        "## Designer availability",
        "",
        "Unsupported designers are recorded, never silently dropped.",
        "",
        "| designer | kind | supported | unsupported | failed | reasons |",
        "|---|---|---|---|---|---|",
    ]
    by_b: dict[str, list[dict]] = defaultdict(list)
    for o in run["outcomes"]:
        by_b[o["designer"]].append(o)
    info = run["config"].get("designer_info", {})
    for b, os_ in by_b.items():
        n = {
            st: sum(o["status"] == st for o in os_) for st in ("supported", "unsupported", "failed")
        }
        reasons = sorted({(o["reason"] or "").replace("|", "/") for o in os_ if o["reason"]})
        rtext = "<br>".join(reasons[:3]) + (
            f" (+{len(reasons) - 3} more)" if len(reasons) > 3 else ""
        )
        kind = info.get(b, {}).get("kind", "")
        out.append(
            f"| {b} | {kind} | {n['supported']} | {n['unsupported']} | {n['failed']} | {rtext} |"
        )

    # Cross-case summary: mean of computed values per metric x designer, with n.
    agg: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    meta: dict[str, dict] = {}
    designers: list[str] = []
    for per_b in run["metrics"].values():
        for b, ms in per_b.items():
            if b not in designers:
                designers.append(b)
            for m in ms:
                meta[m["metric_id"]] = m
                if m["status"] == "computed":
                    agg[m["metric_id"]][b].append(m["value"])
    out += [
        "",
        "## Summary across cases (mean of computed values; n = cases computed)",
        "",
        "Legend: ↑ higher is better, ↓ lower is better; `n/a` not applicable; `—label` "
        "awaiting expert label. In brackets: tier (core / request / user) and method "
        "(obj = objective, heur = heuristic, exp = expert). `resource_use` is the "
        "agent-under-test's tokens/cost/time and is not a quality score.",
        "",
    ]
    abbrev = {"objective": "obj", "heuristic": "heur", "expert": "exp", "llm_judge": "llm"}
    for dim in DIMENSION_ORDER:
        mids = [mid for mid, m in meta.items() if m["dimension"] == dim]
        if not mids:
            continue
        out += [
            f"### {dim.replace('_', ' ').title()}",
            "",
            "| metric | " + " | ".join(designers) + " |",
            "|---|" + "---|" * len(designers),
        ]
        for mid in mids:
            cells = []
            for b in designers:
                vals = agg[mid].get(b, [])
                cells.append(f"{sum(vals) / len(vals):.3g} (n={len(vals)})" if vals else "—")
            method = abbrev.get(meta[mid]["method"], meta[mid]["method"])
            tier = meta[mid].get("tier", "core")
            label = f"`{mid}`{_arrow(meta[mid])} [{tier}/{method}]"
            out.append(f"| {label} | " + " | ".join(cells) + " |")
        out.append("")

    out += ["## Per-case results", ""]
    for case_id, per_b in run["metrics"].items():
        c = s["cases"][case_id]
        out += [
            f"### `{case_id}` ({c['area']}, {c['split']})",
            "",
            "| metric | " + " | ".join(per_b) + " |",
            "|---|" + "---|" * len(per_b),
        ]
        rows = defaultdict(dict)
        for b, ms in per_b.items():
            for m in ms:
                rows[m["metric_id"]][b] = m
        for mid, cells in rows.items():
            out.append(
                f"| `{mid}` | "
                + " | ".join(_fmt(cells[b]) if b in cells else "" for b in per_b)
                + " |"
            )
        out.append("")
        for b, dets in run["detections"].get(case_id, {}).items():
            out += [
                f"Variant testing — `{b}` (effect = variant - reference):",
                "",
                "| variant | kind | split | expected | relevant | n | ref | variant | effect "
                "| 95% CI | p (2-sided) | outcome |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|",
            ]
            for d in dets:
                ci = f"[{d['ci95'][0]:.2f}, {d['ci95'][1]:.2f}]" if d.get("ci95") else "—"
                p = f"{d['p_value']:.3g}" if d.get("p_value") is not None else "—"
                cap = d.get("expected_capability")
                exp = d["expected_direction"] + (f" {cap}" if cap else "")
                outcome = d["outcome"] + (f" ({d['error']})" if d.get("error") else "")
                out.append(
                    f"| {d['variant_id']} | {d['kind']} | {d['split']} | {exp} | {d['relevant']} "
                    f"| {d['n_paired_tasks']} | {_f2(d['reference_mean'])} | "
                    f"{_f2(d['variant_mean'])} | {_f2(d['effect'])} | {ci} | {p} | {outcome} |"
                )
            out.append("")
        for b, a in run.get("aggregates", {}).get(case_id, {}).items():
            out.append(
                f"Aggregate (`{run['config']['aggregation']['name']}`) for `{b}`: {a['value']} "
                f"(missing: {a['missing']})"
            )
    out += ["## Caveats", ""]
    out += [f"- {c['text']}" for c in run.get("caveats", [])] or ["- None recorded."]
    out.append("")
    return "\n".join(out)


def write_report(run_dir: Path) -> Path:
    run = json.loads((run_dir / "run.json").read_text())
    p = run_dir / "report.md"
    p.write_text(render(run), encoding="utf-8")
    return p
