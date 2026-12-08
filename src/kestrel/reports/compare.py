"""Head-to-head A/B comparison report and deterministic publication figures.

Schema: ``kestrel.ab_comparison/v1``.

Keeps Kestrel core strictly domain-agnostic: arms are compared by observed item sets,
optional working-anchor agreement (explicitly distinguished from primary-source ground
truth), deterministic check pass rates, optional blinded adjudication support rates with
95% Wilson score confidence intervals, and cost/yield/elapsed-time accounting that never
coerces unposted spend to zero.
"""

from __future__ import annotations

import json
import math
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel

COMPARISON_SCHEMA_VERSION = "kestrel.ab_comparison/v1"
WILSON_Z_95 = 1.959963984540054

# Colorblind-safe Okabe-Ito palette matching kestrel.reports.cost and repeatability_overlap.
_ARM_A_COLOR = "#0072B2"
_ARM_B_COLOR = "#D55E00"
_SHARED_COLOR = "#009E73"
_MUTED_TEXT = "#555555"
_GRID_COLOR = "#DDDDDD"

SpendBound = Literal["lower_bound", "upper_bound", "exact", "unknown"]


def wilson_interval(
    supported: int, total: int, *, z: float = WILSON_Z_95
) -> tuple[float | None, float | None, float | None]:
    """Return ``(rate, ci_low, ci_high)`` using the Wilson score interval.

    Returns ``(None, None, None)`` when ``total == 0``.
    """
    if total < 0 or supported < 0 or supported > total:
        raise ValueError(f"Invalid blinded audit counts: supported={supported}, total={total}")
    if total == 0:
        return None, None, None
    p = supported / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    lo = 0.0 if supported == 0 else max(0.0, center - half)
    hi = 1.0 if supported == total else min(1.0, center + half)
    return p, lo, hi


class OverlapMetrics(StrictModel):
    arm_a_only: int = Field(ge=0)
    shared: int = Field(ge=0)
    arm_b_only: int = Field(ge=0)
    arm_a_total: int = Field(ge=0)
    arm_b_total: int = Field(ge=0)
    union: int = Field(ge=0)
    jaccard: float | None = Field(default=None, ge=0.0, le=1.0)
    overlap_concordance: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Szymkiewicz-Simpson overlap coefficient: shared / min(|A|, |B|).",
    )


class WorkingAnchorAgreement(StrictModel):
    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    recall: float | None = Field(default=None, ge=0.0, le=1.0)
    precision: float | None = Field(default=None, ge=0.0, le=1.0)
    f1: float | None = Field(default=None, ge=0.0, le=1.0)
    jaccard: float | None = Field(default=None, ge=0.0, le=1.0)
    overlap_concordance: float | None = Field(default=None, ge=0.0, le=1.0)


class WorkingAnchorSection(StrictModel):
    label: str = "Working anchor"
    n_anchor_items: int = Field(ge=0)
    arm_a: WorkingAnchorAgreement
    arm_b: WorkingAnchorAgreement
    caveat: str = (
        "Working-anchor agreement measures concordance with a reference item set, "
        "not primary-source ground truth."
    )


class CheckCount(StrictModel):
    n_passed: int = Field(ge=0)
    n_total: int = Field(ge=0)
    pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_counts(self) -> CheckCount:
        if self.n_passed > self.n_total:
            raise ValueError(f"n_passed ({self.n_passed}) cannot exceed n_total ({self.n_total})")
        return self


class DeterministicCheckRow(StrictModel):
    check_name: str
    arm_a: CheckCount
    arm_b: CheckCount


class BlindedStratumEstimate(StrictModel):
    n_supported: int = Field(ge=0)
    n_audited: int = Field(ge=0)
    support_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    ci_low: float | None = Field(default=None, ge=0.0, le=1.0)
    ci_high: float | None = Field(default=None, ge=0.0, le=1.0)
    ci_level: float = 0.95

    @model_validator(mode="after")
    def _validate_counts(self) -> BlindedStratumEstimate:
        if self.n_supported > self.n_audited:
            raise ValueError(
                f"n_supported ({self.n_supported}) cannot exceed n_audited ({self.n_audited})"
            )
        return self


class BlindedStratumComparison(StrictModel):
    arm_a: BlindedStratumEstimate
    arm_b: BlindedStratumEstimate


class BlindedAuditSection(StrictModel):
    overall: BlindedStratumComparison
    arm_unique: BlindedStratumComparison | None = None
    caveat: str = (
        "Blinded primary-source adjudication support rates with 95% Wilson score "
        "confidence intervals."
    )


class ArmCostSummary(StrictModel):
    posted_usd: float | None = Field(default=None, ge=0.0)
    usage_posted: bool = False
    spend_bound: SpendBound = "unknown"
    multi_turn: bool | None = None
    n_turns: int | None = Field(default=None, ge=0)
    child_usage_status: str | None = None
    child_sessions_usage_complete: bool | None = None
    elapsed_s: float | None = Field(default=None, ge=0.0)
    yield_count: int | None = Field(default=None, ge=0)
    yield_label: str = "Distinct items"
    usd_per_item: float | None = Field(default=None, ge=0.0)
    run_status: str | None = None
    caveats: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _enforce_unposted_spend(self) -> ArmCostSummary:
        if not self.usage_posted and self.posted_usd is not None:
            raise ValueError("posted_usd must be null when usage_posted is False")
        if self.usage_posted and self.posted_usd is None:
            raise ValueError("posted_usd is required when usage_posted is True")
        return self


class ArmSummary(StrictModel):
    arm_id: str
    label: str
    source_path: str | None = None
    n_items: int | None = Field(default=None, ge=0)
    cost: ArmCostSummary


class FigureRecord(StrictModel):
    stem: str
    svg: str
    png: str
    caption: str


class ComparisonReport(StrictModel):
    schema_version: Literal["kestrel.ab_comparison/v1"] = COMPARISON_SCHEMA_VERSION
    study_title: str = "Head-to-head arm comparison"
    arm_a: ArmSummary
    arm_b: ArmSummary
    overlap: OverlapMetrics | None = None
    working_anchor: WorkingAnchorSection | None = None
    deterministic_checks: list[DeterministicCheckRow] = Field(default_factory=list)
    blinded_audit: BlindedAuditSection | None = None
    figures: list[FigureRecord] = Field(default_factory=list)
    rendering: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)


def _clean_items(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("items must be a list of non-empty strings")
    out: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        text = str(entry).strip()
        if not text:
            continue
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _finite_nonneg(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite non-negative number or null")
    val = float(value)
    if not math.isfinite(val) or val < 0:
        raise ValueError(f"{name} must be a finite non-negative number or null")
    return val


def _extract_monitor_cost(monitor: dict[str, Any]) -> dict[str, Any]:
    spend = monitor.get("spend") if isinstance(monitor.get("spend"), dict) else {}
    usage_posted = bool(spend.get("usage_posted"))
    raw_posted = spend.get("posted_total_usd") if usage_posted else None
    posted_usd = _finite_nonneg(raw_posted, "posted_total_usd") if usage_posted else None
    if posted_usd is None:
        usage_posted = False

    if not usage_posted:
        spend_bound: SpendBound = "unknown"
    elif spend.get("posted_usd_is_lower_bound", monitor.get("posted_usd_is_lower_bound", True)):
        spend_bound = "lower_bound"
    else:
        spend_bound = "exact"

    segments = monitor.get("segments")
    n_turns = len(segments) if isinstance(segments, list) and segments else None
    multi_turn = (n_turns > 1) if n_turns is not None else None

    return {
        "posted_usd": posted_usd,
        "usage_posted": usage_posted,
        "spend_bound": spend_bound,
        "multi_turn": multi_turn,
        "n_turns": n_turns,
        "child_usage_status": spend.get("child_usage_status"),
        "child_sessions_usage_complete": spend.get("child_sessions_usage_complete"),
        "elapsed_s": _finite_nonneg(monitor.get("elapsed_s"), "elapsed_s"),
        "run_status": monitor.get("monitor_status"),
    }


def _load_json_dict(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read JSON file {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return payload


def _parse_items_file(path: Path) -> list[str]:
    if path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return _clean_items(raw)
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            return _clean_items(raw["items"])
        raise ValueError(f"Expected JSON list or object with 'items' in {path}")
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    return _clean_items([line for line in lines if line and not line.startswith("#")])


def _parse_checks(raw: Any) -> dict[str, tuple[int, int]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("deterministic_checks must be a mapping of check_name -> counts")
    out: dict[str, tuple[int, int]] = {}
    for name, value in raw.items():
        if not isinstance(value, dict):
            raise ValueError(f"Check {name!r} must map to an object with n_passed and n_total")
        n_passed = value.get("n_passed", value.get("passed"))
        n_total = value.get("n_total", value.get("total"))
        if isinstance(n_passed, bool) or isinstance(n_total, bool):
            raise ValueError(f"Check {name!r} counts must be integers")
        if not isinstance(n_passed, int) or not isinstance(n_total, int):
            raise ValueError(f"Check {name!r} requires integer n_passed and n_total")
        if n_passed < 0 or n_total < 0 or n_passed > n_total:
            raise ValueError(f"Check {name!r} has invalid counts: {n_passed}/{n_total}")
        out[str(name)] = (n_passed, n_total)
    return out


def _build_cost_caveats(
    *,
    usage_posted: bool,
    spend_bound: SpendBound,
    multi_turn: bool | None,
    n_turns: int | None,
    child_usage_status: str | None,
    child_sessions_usage_complete: bool | None,
    run_status: str | None,
    extra_caveats: list[str],
) -> list[str]:
    caveats: list[str] = []
    if not usage_posted:
        caveats.append("Spend unposted; omitted from cost plot (never coerced to $0).")
    elif spend_bound == "lower_bound":
        caveats.append("Posted USD is a lower bound.")
    elif spend_bound == "upper_bound":
        caveats.append("Posted USD is an upper bound.")
    if child_usage_status == "unknown" or child_sessions_usage_complete is False:
        caveats.append("Child-session usage is incomplete or unknown.")
    if multi_turn:
        turns_note = f" ({n_turns} turns)" if n_turns else ""
        caveats.append(f"Multi-turn session spend{turns_note}.")
    if run_status and run_status not in {"complete", "completed", "ok", "succeeded"}:
        caveats.append(f"Run status: {run_status}.")
    for note in extra_caveats:
        text = str(note).strip()
        if text and text not in caveats:
            caveats.append(text)
    return caveats


def load_arm_input(path: Path, *, arm_id: str, label_override: str | None = None) -> dict[str, Any]:
    """Load one arm from a JSON file or a Kestrel run directory."""
    if not path.exists():
        raise ValueError(f"Arm input path does not exist: {path}")

    raw: dict[str, Any] = {}
    items: list[str] | None = None
    checks: dict[str, tuple[int, int]] = {}
    cost_fields: dict[str, Any] = {}

    if path.is_dir():
        monitor_path = path / "monitor.json"
        if monitor_path.is_file():
            cost_fields.update(_extract_monitor_cost(_load_json_dict(monitor_path)))
        for candidate in ("arm.json", "summary.json"):
            cand_path = path / candidate
            if cand_path.is_file():
                raw = _load_json_dict(cand_path)
                break
        if "items" in raw and raw["items"] is not None:
            items = _clean_items(raw["items"])
        else:
            for item_file in ("items.json", "items.txt"):
                if (path / item_file).is_file():
                    items = _parse_items_file(path / item_file)
                    break
        if "deterministic_checks" in raw:
            checks = _parse_checks(raw["deterministic_checks"])
        elif (path / "checks.json").is_file():
            checks = _parse_checks(_load_json_dict(path / "checks.json"))
    else:
        raw = _load_json_dict(path)
        if "items" in raw and raw["items"] is not None:
            items = _clean_items(raw["items"])
        if "deterministic_checks" in raw:
            checks = _parse_checks(raw["deterministic_checks"])

    # Merge explicit cost/spend fields from raw JSON (if present) over monitor.json defaults.
    spend_obj = raw.get("spend") if isinstance(raw.get("spend"), dict) else {}
    if "usage_posted" in spend_obj or "posted_total_usd" in spend_obj:
        cost_fields.update(_extract_monitor_cost({"spend": spend_obj, **raw}))
    if "posted_usd" in raw or "usage_posted" in raw:
        usage_posted = bool(raw.get("usage_posted", raw.get("posted_usd") is not None))
        posted_usd = _finite_nonneg(raw.get("posted_usd"), "posted_usd") if usage_posted else None
        if posted_usd is None:
            usage_posted = False
        cost_fields["usage_posted"] = usage_posted
        cost_fields["posted_usd"] = posted_usd
    if "spend_bound" in raw and raw["spend_bound"] is not None:
        cost_fields["spend_bound"] = raw["spend_bound"]
    elif not cost_fields.get("usage_posted"):
        cost_fields["spend_bound"] = "unknown"
    elif "spend_bound" not in cost_fields:
        cost_fields["spend_bound"] = "lower_bound"

    for key in (
        "multi_turn",
        "n_turns",
        "child_usage_status",
        "child_sessions_usage_complete",
        "run_status",
    ):
        if key in raw and raw[key] is not None:
            cost_fields[key] = raw[key]
    if "elapsed_s" in raw and raw["elapsed_s"] is not None:
        cost_fields["elapsed_s"] = _finite_nonneg(raw["elapsed_s"], "elapsed_s")

    yield_count = raw.get("yield_count")
    if yield_count is None and items is not None:
        yield_count = len(items)
    yield_label = str(raw.get("yield_label") or "Distinct items")

    usage_posted = bool(cost_fields.get("usage_posted", False))
    posted_usd = cost_fields.get("posted_usd") if usage_posted else None
    spend_bound: SpendBound = cost_fields.get(
        "spend_bound", "unknown" if not usage_posted else "lower_bound"
    )
    usd_per_item = (
        posted_usd / yield_count
        if usage_posted
        and posted_usd is not None
        and isinstance(yield_count, int)
        and yield_count > 0
        else None
    )
    extra_caveats = raw.get("caveats") if isinstance(raw.get("caveats"), list) else []
    caveats = _build_cost_caveats(
        usage_posted=usage_posted,
        spend_bound=spend_bound,
        multi_turn=cost_fields.get("multi_turn"),
        n_turns=cost_fields.get("n_turns"),
        child_usage_status=cost_fields.get("child_usage_status"),
        child_sessions_usage_complete=cost_fields.get("child_sessions_usage_complete"),
        run_status=cost_fields.get("run_status"),
        extra_caveats=extra_caveats,
    )

    label = label_override or str(raw.get("label") or path.stem)
    cost = ArmCostSummary(
        posted_usd=posted_usd,
        usage_posted=usage_posted,
        spend_bound=spend_bound,
        multi_turn=cost_fields.get("multi_turn"),
        n_turns=cost_fields.get("n_turns"),
        child_usage_status=cost_fields.get("child_usage_status"),
        child_sessions_usage_complete=cost_fields.get("child_sessions_usage_complete"),
        elapsed_s=cost_fields.get("elapsed_s"),
        yield_count=yield_count,
        yield_label=yield_label,
        usd_per_item=usd_per_item,
        run_status=cost_fields.get("run_status"),
        caveats=caveats,
    )
    return {
        "arm_id": arm_id,
        "label": label,
        "source_path": str(path),
        "items": items,
        "checks": checks,
        "cost": cost,
    }


def _compute_overlap(items_a: list[str], items_b: list[str]) -> OverlapMetrics:
    set_a, set_b = set(items_a), set(items_b)
    shared = len(set_a & set_b)
    union = len(set_a | set_b)
    min_size = min(len(set_a), len(set_b))
    return OverlapMetrics(
        arm_a_only=len(set_a - set_b),
        shared=shared,
        arm_b_only=len(set_b - set_a),
        arm_a_total=len(set_a),
        arm_b_total=len(set_b),
        union=union,
        jaccard=(shared / union) if union > 0 else None,
        overlap_concordance=(shared / min_size) if min_size > 0 else None,
    )


def _compute_anchor_agreement(items: list[str], anchor: set[str]) -> WorkingAnchorAgreement:
    obs = set(items)
    tp = len(obs & anchor)
    fp = len(obs - anchor)
    fn = len(anchor - obs)
    recall = (tp / len(anchor)) if anchor else None
    precision = (tp / len(obs)) if obs else None
    if recall is not None and precision is not None:
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    else:
        f1 = None
    union = len(obs | anchor)
    min_size = min(len(obs), len(anchor))
    return WorkingAnchorAgreement(
        tp=tp,
        fp=fp,
        fn=fn,
        recall=recall,
        precision=precision,
        f1=f1,
        jaccard=(tp / union) if union > 0 else None,
        overlap_concordance=(tp / min_size) if min_size > 0 else None,
    )


def _parse_stratum_counts(raw: dict[str, Any]) -> BlindedStratumEstimate:
    supported = raw.get("n_supported", raw.get("supported"))
    audited = raw.get("n_audited", raw.get("total"))
    if isinstance(supported, bool) or isinstance(audited, bool):
        raise ValueError("Blinded audit counts must be integers")
    if not isinstance(supported, int) or not isinstance(audited, int):
        raise ValueError(
            "Blinded audit stratum requires integer n_supported/supported and n_audited/total"
        )
    rate, lo, hi = wilson_interval(supported, audited)
    return BlindedStratumEstimate(
        n_supported=supported,
        n_audited=audited,
        support_rate=rate,
        ci_low=lo,
        ci_high=hi,
    )


def load_blinded_audit(path: Path) -> BlindedAuditSection:
    """Load blinded adjudication counts from a JSON file and compute 95% Wilson CIs."""
    payload = _load_json_dict(path)
    if "records" in payload and isinstance(payload["records"], list):
        overall_counts = {"arm_a": [0, 0], "arm_b": [0, 0]}
        unique_counts = {"arm_a": [0, 0], "arm_b": [0, 0]}
        saw_unique = False
        for rec in payload["records"]:
            if not isinstance(rec, dict):
                raise ValueError("Each blinded audit record must be a JSON object")
            arm = rec.get("arm")
            if arm not in ("arm_a", "arm_b"):
                raise ValueError(
                    f"Blinded audit record arm must be 'arm_a' or 'arm_b', got {arm!r}"
                )
            supported = bool(rec.get("supported"))
            overall_counts[arm][1] += 1
            if supported:
                overall_counts[arm][0] += 1
            if rec.get("arm_unique") or rec.get("unique"):
                saw_unique = True
                unique_counts[arm][1] += 1
                if supported:
                    unique_counts[arm][0] += 1
        overall = BlindedStratumComparison(
            arm_a=_parse_stratum_counts(
                {"n_supported": overall_counts["arm_a"][0], "n_audited": overall_counts["arm_a"][1]}
            ),
            arm_b=_parse_stratum_counts(
                {"n_supported": overall_counts["arm_b"][0], "n_audited": overall_counts["arm_b"][1]}
            ),
        )
        arm_unique = (
            BlindedStratumComparison(
                arm_a=_parse_stratum_counts(
                    {
                        "n_supported": unique_counts["arm_a"][0],
                        "n_audited": unique_counts["arm_a"][1],
                    }
                ),
                arm_b=_parse_stratum_counts(
                    {
                        "n_supported": unique_counts["arm_b"][0],
                        "n_audited": unique_counts["arm_b"][1],
                    }
                ),
            )
            if saw_unique
            else None
        )
        return BlindedAuditSection(
            overall=overall,
            arm_unique=arm_unique,
            caveat=str(
                payload.get("caveat")
                or (
                    "Blinded primary-source adjudication support rates with "
                    "95% Wilson score confidence intervals."
                )
            ),
        )

    if "overall" not in payload or not isinstance(payload["overall"], dict):
        raise ValueError(f"Blinded audit JSON {path} requires 'overall' or 'records'")
    overall_raw = payload["overall"]
    overall = BlindedStratumComparison(
        arm_a=_parse_stratum_counts(overall_raw["arm_a"]),
        arm_b=_parse_stratum_counts(overall_raw["arm_b"]),
    )
    arm_unique = None
    if payload.get("arm_unique") is not None:
        uniq_raw = payload["arm_unique"]
        arm_unique = BlindedStratumComparison(
            arm_a=_parse_stratum_counts(uniq_raw["arm_a"]),
            arm_b=_parse_stratum_counts(uniq_raw["arm_b"]),
        )
    return BlindedAuditSection(
        overall=overall,
        arm_unique=arm_unique,
        caveat=str(
            payload.get("caveat")
            or (
                "Blinded primary-source adjudication support rates with "
                "95% Wilson score confidence intervals."
            )
        ),
    )


def build_comparison(
    *,
    arm_a_path: Path,
    arm_b_path: Path,
    label_a: str | None = None,
    label_b: str | None = None,
    anchor_path: Path | None = None,
    audit_path: Path | None = None,
    study_title: str | None = None,
) -> ComparisonReport:
    """Build a canonical ``kestrel.ab_comparison/v1`` report from two arm inputs."""
    a = load_arm_input(arm_a_path, arm_id="arm_a", label_override=label_a)
    b = load_arm_input(arm_b_path, arm_id="arm_b", label_override=label_b)

    overlap: OverlapMetrics | None = None
    if a["items"] is not None and b["items"] is not None:
        overlap = _compute_overlap(a["items"], b["items"])

    working_anchor: WorkingAnchorSection | None = None
    if anchor_path is not None:
        if a["items"] is None or b["items"] is None:
            raise ValueError("--anchor requires both arms to supply item lists")
        anchor_label = anchor_path.stem
        if anchor_path.suffix.lower() == ".json":
            raw_anchor = json.loads(anchor_path.read_text(encoding="utf-8"))
            if isinstance(raw_anchor, dict) and raw_anchor.get("label"):
                anchor_label = str(raw_anchor["label"])
        anchor_items = _parse_items_file(anchor_path)
        anchor_set = set(anchor_items)
        working_anchor = WorkingAnchorSection(
            label=anchor_label,
            n_anchor_items=len(anchor_set),
            arm_a=_compute_anchor_agreement(a["items"], anchor_set),
            arm_b=_compute_anchor_agreement(b["items"], anchor_set),
        )

    check_names = list(dict.fromkeys([*a["checks"].keys(), *b["checks"].keys()]))
    deterministic_checks: list[DeterministicCheckRow] = []
    for name in check_names:
        pa, ta = a["checks"].get(name, (0, 0))
        pb, tb = b["checks"].get(name, (0, 0))
        deterministic_checks.append(
            DeterministicCheckRow(
                check_name=name,
                arm_a=CheckCount(n_passed=pa, n_total=ta, pass_rate=(pa / ta) if ta > 0 else None),
                arm_b=CheckCount(n_passed=pb, n_total=tb, pass_rate=(pb / tb) if tb > 0 else None),
            )
        )

    blinded_audit = load_blinded_audit(audit_path) if audit_path is not None else None

    return ComparisonReport(
        study_title=study_title or f"{a['label']} vs {b['label']}",
        arm_a=ArmSummary(
            arm_id="arm_a",
            label=a["label"],
            source_path=a["source_path"],
            n_items=len(a["items"]) if a["items"] is not None else None,
            cost=a["cost"],
        ),
        arm_b=ArmSummary(
            arm_id="arm_b",
            label=b["label"],
            source_path=b["source_path"],
            n_items=len(b["items"]) if b["items"] is not None else None,
            cost=b["cost"],
        ),
        overlap=overlap,
        working_anchor=working_anchor,
        deterministic_checks=deterministic_checks,
        blinded_audit=blinded_audit,
    )


def _panel_tag(ax: Any, tag: str) -> None:
    ax.text(
        -0.08,
        1.05,
        tag,
        transform=ax.transAxes,
        fontsize=11,
        fontweight="bold",
        va="bottom",
        ha="left",
    )


def _render_overlap_and_anchor(rep: ComparisonReport, out_dir: Path) -> FigureRecord | None:
    if rep.overlap is None and rep.working_anchor is None:
        return None
    from matplotlib.figure import Figure

    from kestrel.reports.figures import DOUBLE_COLUMN_WIDTH, publication_style, save_figure

    stem = "overlap_and_anchor"
    has_anchor = rep.working_anchor is not None
    with publication_style():
        if has_anchor and rep.overlap is not None:
            fig = Figure(figsize=(DOUBLE_COLUMN_WIDTH, 3.4), layout="constrained")
            ax_ov, ax_an = fig.subplots(1, 2, gridspec_kw={"width_ratios": [1.0, 1.35]})
            _panel_tag(ax_ov, "a")
            _panel_tag(ax_an, "b")
        elif rep.overlap is not None:
            fig = Figure(figsize=(DOUBLE_COLUMN_WIDTH, 2.2), layout="constrained")
            ax_ov = fig.subplots(1, 1)
            ax_an = None
        else:
            fig = Figure(figsize=(DOUBLE_COLUMN_WIDTH, 3.2), layout="constrained")
            ax_ov = None
            ax_an = fig.subplots(1, 1)

        if ax_ov is not None and rep.overlap is not None:
            ov = rep.overlap
            segs = [
                (f"{rep.arm_a.label} only", ov.arm_a_only, _ARM_A_COLOR),
                ("Shared", ov.shared, _SHARED_COLOR),
                (f"{rep.arm_b.label} only", ov.arm_b_only, _ARM_B_COLOR),
            ]
            left = 0
            for label, count, color in segs:
                if count > 0:
                    ax_ov.barh([0], [count], left=[left], color=color, height=0.45, label=label)
                    if ov.union > 0 and count / ov.union >= 0.12:
                        ax_ov.text(
                            left + count / 2,
                            0,
                            str(count),
                            ha="center",
                            va="center",
                            color="white",
                            fontsize=9,
                            fontweight="bold",
                        )
                    left += count
                else:
                    ax_ov.barh([0], [0], left=[left], color=color, height=0.45, label=label)
            ax_ov.set_yticks([0], ["Union"])
            ax_ov.set_ylim(-0.65, 0.75)
            ax_ov.set_xlim(0, max(1, ov.union) * 1.08)
            ax_ov.set_xlabel("Distinct items")
            ax_ov.grid(axis="x", color=_GRID_COLOR, linewidth=0.5)
            ax_ov.set_axisbelow(True)
            ax_ov.legend(
                loc="upper center", bbox_to_anchor=(0.5, 1.02), ncol=1, frameon=False, fontsize=8
            )
            summary_parts = []
            if ov.jaccard is not None:
                summary_parts.append(f"Jaccard = {ov.jaccard:.2f}")
            if ov.overlap_concordance is not None:
                summary_parts.append(f"Overlap = {ov.overlap_concordance:.2f}")
            if summary_parts:
                ax_ov.text(
                    0.5,
                    -0.46,
                    ", ".join(summary_parts),
                    transform=ax_ov.get_xaxis_transform(),
                    ha="center",
                    va="top",
                    fontsize=8.5,
                    color=_MUTED_TEXT,
                )

        if ax_an is not None and rep.working_anchor is not None:
            wa = rep.working_anchor
            metric_specs = [
                ("Recall", wa.arm_a.recall, wa.arm_b.recall),
                ("Precision", wa.arm_a.precision, wa.arm_b.precision),
                ("F1", wa.arm_a.f1, wa.arm_b.f1),
                ("Jaccard", wa.arm_a.jaccard, wa.arm_b.jaccard),
                ("Overlap coeff.", wa.arm_a.overlap_concordance, wa.arm_b.overlap_concordance),
            ]
            y_pos = list(range(len(metric_specs)))
            h = 0.34
            for i, (_mname, va, vb) in enumerate(metric_specs):
                if va is not None:
                    ax_an.barh(
                        i - h / 2,
                        va * 100.0,
                        height=h,
                        color=_ARM_A_COLOR,
                        label=rep.arm_a.label if i == 0 else None,
                    )
                    ax_an.text(
                        va * 100.0 + 1.5, i - h / 2, f"{va * 100:.1f}%", va="center", fontsize=8
                    )
                if vb is not None:
                    ax_an.barh(
                        i + h / 2,
                        vb * 100.0,
                        height=h,
                        color=_ARM_B_COLOR,
                        label=rep.arm_b.label if i == 0 else None,
                    )
                    ax_an.text(
                        vb * 100.0 + 1.5, i + h / 2, f"{vb * 100:.1f}%", va="center", fontsize=8
                    )
            ax_an.set_yticks(y_pos, [m[0] for m in metric_specs])
            ax_an.set_ylim(len(metric_specs) - 0.5, -0.5)
            ax_an.set_xlim(0, 118)
            ax_an.set_xlabel("Working-anchor agreement (%)")
            ax_an.grid(axis="x", color=_GRID_COLOR, linewidth=0.5)
            ax_an.set_axisbelow(True)
            ax_an.legend(loc="lower right", frameon=False, fontsize=8)

        save_figure(fig, out_dir / stem)

    caption = f"Set overlap between {rep.arm_a.label} and {rep.arm_b.label}" + (
        f" (panel a) and working-anchor agreement against {rep.working_anchor.label} "
        f"(n={rep.working_anchor.n_anchor_items}, panel b). Working-anchor agreement is not "
        "primary-source ground truth."
        if rep.working_anchor is not None
        else "."
    )
    return FigureRecord(stem=stem, svg=f"{stem}.svg", png=f"{stem}.png", caption=caption)


def _render_deterministic_checks(rep: ComparisonReport, out_dir: Path) -> FigureRecord | None:
    if not rep.deterministic_checks:
        return None
    from matplotlib.figure import Figure

    from kestrel.reports.figures import DOUBLE_COLUMN_WIDTH, publication_style, save_figure

    stem = "deterministic_checks"
    rows = rep.deterministic_checks
    with publication_style():
        fig = Figure(
            figsize=(DOUBLE_COLUMN_WIDTH, max(2.4, 0.55 * len(rows) + 1.0)),
            layout="constrained",
        )
        ax = fig.subplots(1, 1)
        h = 0.34
        for i, row in enumerate(rows):
            if row.arm_a.pass_rate is not None:
                pct_a = row.arm_a.pass_rate * 100.0
                ax.barh(
                    i - h / 2,
                    pct_a,
                    height=h,
                    color=_ARM_A_COLOR,
                    label=rep.arm_a.label if i == 0 else None,
                )
                ax.text(
                    pct_a + 1.5,
                    i - h / 2,
                    f"{pct_a:.1f}% ({row.arm_a.n_passed}/{row.arm_a.n_total})",
                    va="center",
                    fontsize=8,
                )
            else:
                ax.text(2.0, i - h / 2, "N/A (0/0)", va="center", fontsize=8, color=_MUTED_TEXT)
            if row.arm_b.pass_rate is not None:
                pct_b = row.arm_b.pass_rate * 100.0
                ax.barh(
                    i + h / 2,
                    pct_b,
                    height=h,
                    color=_ARM_B_COLOR,
                    label=rep.arm_b.label if i == 0 else None,
                )
                ax.text(
                    pct_b + 1.5,
                    i + h / 2,
                    f"{pct_b:.1f}% ({row.arm_b.n_passed}/{row.arm_b.n_total})",
                    va="center",
                    fontsize=8,
                )
            else:
                ax.text(2.0, i + h / 2, "N/A (0/0)", va="center", fontsize=8, color=_MUTED_TEXT)

        ax.set_yticks(range(len(rows)), [r.check_name for r in rows])
        ax.set_ylim(len(rows) - 0.5, -0.5)
        ax.set_xlim(0, 128)
        ax.set_xlabel("Deterministic check pass rate (%)")
        ax.grid(axis="x", color=_GRID_COLOR, linewidth=0.5)
        ax.set_axisbelow(True)
        ax.legend(loc="lower right", frameon=False, fontsize=8.5)
        save_figure(fig, out_dir / stem)

    return FigureRecord(
        stem=stem,
        svg=f"{stem}.svg",
        png=f"{stem}.png",
        caption=(
            f"Deterministic verification and QC pass rates for {rep.arm_a.label} and "
            f"{rep.arm_b.label}. Labels show pass percentage and passed/total counts."
        ),
    )


def _render_blinded_support(rep: ComparisonReport, out_dir: Path) -> FigureRecord | None:
    if rep.blinded_audit is None:
        return None
    from matplotlib.figure import Figure

    from kestrel.reports.figures import DOUBLE_COLUMN_WIDTH, publication_style, save_figure

    stem = "blinded_support"
    ba = rep.blinded_audit
    strata: list[tuple[str, BlindedStratumComparison]] = [("Overall", ba.overall)]
    if ba.arm_unique is not None:
        strata.append(("Arm-unique", ba.arm_unique))

    with publication_style():
        fig = Figure(
            figsize=(DOUBLE_COLUMN_WIDTH, max(2.3, 0.9 * len(strata) + 1.1)),
            layout="constrained",
        )
        ax = fig.subplots(1, 1)
        offsets = (-0.16, 0.16)
        for i, (_sname, comp) in enumerate(strata):
            for idx, (arm_label, est, color) in enumerate(
                [
                    (rep.arm_a.label, comp.arm_a, _ARM_A_COLOR),
                    (rep.arm_b.label, comp.arm_b, _ARM_B_COLOR),
                ]
            ):
                y = i + offsets[idx]
                if (
                    est.support_rate is not None
                    and est.ci_low is not None
                    and est.ci_high is not None
                ):
                    rate = est.support_rate * 100.0
                    lo = est.ci_low * 100.0
                    hi = est.ci_high * 100.0
                    ax.errorbar(
                        rate,
                        y,
                        xerr=[[rate - lo], [hi - rate]],
                        fmt="o",
                        color=color,
                        ecolor=color,
                        elinewidth=1.4,
                        capsize=3.5,
                        markersize=5.5,
                        label=arm_label if i == 0 else None,
                    )
                    ax.text(
                        min(hi + 2.0, 102.0),
                        y,
                        f"{rate:.1f}% [{lo:.1f}, {hi:.1f}] ({est.n_supported}/{est.n_audited})",
                        va="center",
                        fontsize=8,
                    )
                else:
                    ax.text(
                        2.0,
                        y,
                        f"{arm_label}: unmeasured (0/0)",
                        va="center",
                        fontsize=8,
                        color=_MUTED_TEXT,
                    )

        ax.set_yticks(range(len(strata)), [s[0] for s in strata])
        ax.set_ylim(len(strata) - 0.5, -0.5)
        ax.set_xlim(0, 148)
        ax.set_xticks([0, 20, 40, 60, 80, 100])
        ax.set_xlabel("Blinded support rate (%) with 95% Wilson CI")
        ax.grid(axis="x", color=_GRID_COLOR, linewidth=0.5)
        ax.set_axisbelow(True)
        ax.legend(loc="lower right", frameon=False, fontsize=8.5)
        save_figure(fig, out_dir / stem)

    return FigureRecord(
        stem=stem,
        svg=f"{stem}.svg",
        png=f"{stem}.png",
        caption=(
            f"Blinded primary-source adjudication support rates for {rep.arm_a.label} and "
            f"{rep.arm_b.label} with 95% Wilson score confidence intervals."
        ),
    )


def _bound_tag(cost: ArmCostSummary) -> str:
    if not cost.usage_posted or cost.posted_usd is None:
        return "unposted"
    parts = []
    if cost.spend_bound == "lower_bound":
        parts.append("lower bound")
    elif cost.spend_bound == "upper_bound":
        parts.append("upper bound")
    if cost.multi_turn:
        parts.append(f"{cost.n_turns} turns" if cost.n_turns else "multi-turn")
    if cost.child_usage_status == "unknown" or cost.child_sessions_usage_complete is False:
        parts.append("child usage incomplete")
    return ", ".join(parts)


def _render_cost_and_yield(rep: ComparisonReport, out_dir: Path) -> FigureRecord | None:
    arms = [rep.arm_a, rep.arm_b]
    has_any = any(
        a.cost.usage_posted or a.cost.elapsed_s is not None or a.cost.yield_count is not None
        for a in arms
    )
    if not has_any:
        return None
    from matplotlib.figure import Figure

    from kestrel.reports.figures import DOUBLE_COLUMN_WIDTH, publication_style, save_figure

    stem = "cost_and_yield"
    colors = [_ARM_A_COLOR, _ARM_B_COLOR]
    with publication_style():
        fig = Figure(figsize=(DOUBLE_COLUMN_WIDTH, 2.7), layout="constrained")
        ax_cost, ax_time = fig.subplots(1, 2, sharey=True)
        _panel_tag(ax_cost, "a")
        _panel_tag(ax_time, "b")

        posted_vals = [
            a.cost.posted_usd for a in arms if a.cost.usage_posted and a.cost.posted_usd is not None
        ]
        max_usd = max(posted_vals, default=0.0)
        ax_cost.set_xlim(0, max(1.0, max_usd * 1.45) if max_usd > 0 else 1.0)
        for i, arm in enumerate(arms):
            if arm.cost.usage_posted and arm.cost.posted_usd is not None:
                usd = arm.cost.posted_usd
                if usd > 0:
                    ax_cost.barh(i, usd, height=0.45, color=colors[i])
                else:
                    ax_cost.plot(0, i, "o", color=colors[i], markersize=5, clip_on=False)
                tag = _bound_tag(arm.cost)
                yield_str = (
                    f", {arm.cost.yield_count} items" if arm.cost.yield_count is not None else ""
                )
                suffix = (
                    f" ({tag}{yield_str})"
                    if tag
                    else (
                        f" ({arm.cost.yield_count} items)"
                        if arm.cost.yield_count is not None
                        else ""
                    )
                )
                prefix = (
                    ">="
                    if arm.cost.spend_bound == "lower_bound"
                    else ("<=" if arm.cost.spend_bound == "upper_bound" else "")
                )
                ax_cost.text(
                    usd + (max_usd * 0.03 if max_usd > 0 else 0.04),
                    i,
                    f"{prefix}${usd:,.2f}{suffix}",
                    va="center",
                    fontsize=8,
                )
            else:
                # Never plot unposted spend as $0: place an explicit text callout with no bar.
                yield_str = (
                    f" ({arm.cost.yield_count} items)" if arm.cost.yield_count is not None else ""
                )
                ax_cost.text(
                    0.05,
                    i,
                    f"Unposted spend{yield_str}",
                    transform=ax_cost.get_yaxis_transform(),
                    va="center",
                    fontsize=8.5,
                    style="italic",
                    color=_MUTED_TEXT,
                )

        ax_cost.set_yticks([0, 1], [a.label for a in arms])
        ax_cost.set_ylim(1.5, -0.5)
        ax_cost.set_xlabel("Posted USD (unposted omitted)")
        ax_cost.grid(axis="x", color=_GRID_COLOR, linewidth=0.5)
        ax_cost.set_axisbelow(True)

        elapsed_vals = [a.cost.elapsed_s for a in arms if a.cost.elapsed_s is not None]
        use_minutes = bool(elapsed_vals and max(elapsed_vals) >= 120.0)
        scale = 60.0 if use_minutes else 1.0
        unit = "min" if use_minutes else "s"
        max_t = max((v / scale for v in elapsed_vals), default=0.0)
        ax_time.set_xlim(0, max(1.0, max_t * 1.35) if max_t > 0 else 1.0)
        for i, arm in enumerate(arms):
            if arm.cost.elapsed_s is not None:
                val = arm.cost.elapsed_s / scale
                if val > 0:
                    ax_time.barh(i, val, height=0.45, color=colors[i])
                else:
                    ax_time.plot(0, i, "o", color=colors[i], markersize=5, clip_on=False)
                ax_time.text(
                    val + (max_t * 0.03 if max_t > 0 else 0.04),
                    i,
                    f"{val:.1f} {unit}",
                    va="center",
                    fontsize=8,
                )
            else:
                ax_time.text(
                    0.05,
                    i,
                    "Elapsed time unavailable",
                    transform=ax_time.get_yaxis_transform(),
                    va="center",
                    fontsize=8.5,
                    style="italic",
                    color=_MUTED_TEXT,
                )
        ax_time.set_xlabel(f"Elapsed time ({unit})")
        ax_time.grid(axis="x", color=_GRID_COLOR, linewidth=0.5)
        ax_time.set_axisbelow(True)

        save_figure(fig, out_dir / stem)

    return FigureRecord(
        stem=stem,
        svg=f"{stem}.svg",
        png=f"{stem}.png",
        caption=(
            f"Posted spend with yield counts (panel a) and elapsed time (panel b) for "
            f"{rep.arm_a.label} and {rep.arm_b.label}. Unposted spend is never plotted at $0; "
            "lower-bound, upper-bound, multi-turn, and incomplete child-usage caveats are marked."
        ),
    )


def _fmt_pct(value: float | None) -> str:
    return f"{value * 100:.1f}%" if value is not None else "N/A"


def _fmt_usd(cost: ArmCostSummary) -> str:
    if not cost.usage_posted or cost.posted_usd is None:
        return "Unposted"
    prefix = (
        ">="
        if cost.spend_bound == "lower_bound"
        else ("<=" if cost.spend_bound == "upper_bound" else "")
    )
    return f"{prefix}${cost.posted_usd:,.2f}"


def _fmt_elapsed(elapsed_s: float | None) -> str:
    if elapsed_s is None:
        return "Unavailable"
    if elapsed_s >= 120.0:
        return f"{elapsed_s / 60.0:.1f} min ({elapsed_s:.0f} s)"
    return f"{elapsed_s:.1f} s"


def render_markdown(rep: ComparisonReport) -> str:
    """Render concise Markdown summary with tables, caveats, and figure links."""
    a_lbl, b_lbl = rep.arm_a.label, rep.arm_b.label
    lines: list[str] = [
        f"# {rep.study_title}",
        "",
        f"Schema: `{rep.schema_version}`. Arms: **{a_lbl}** vs **{b_lbl}**.",
        "",
    ]

    if rep.overlap is not None:
        ov = rep.overlap
        lines += [
            "## Set overlap",
            "",
            f"| Metric | {a_lbl} | Shared | {b_lbl} | Union | Jaccard | Overlap concordance |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| Distinct items | {ov.arm_a_total} ({ov.arm_a_only} unique) | {ov.shared} | "
            f"{ov.arm_b_total} ({ov.arm_b_only} unique) | {ov.union} | "
            f"{_fmt_pct(ov.jaccard)} | {_fmt_pct(ov.overlap_concordance)} |",
            "",
        ]

    if rep.working_anchor is not None:
        wa = rep.working_anchor
        lines += [
            f"## Working-anchor agreement ({wa.label}, n={wa.n_anchor_items})",
            "",
            f"> {wa.caveat}",
            "",
            "| Arm | TP | FP | FN | Recall | Precision | F1 | Jaccard | Overlap concordance |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| {a_lbl} | {wa.arm_a.tp} | {wa.arm_a.fp} | {wa.arm_a.fn} | "
            f"{_fmt_pct(wa.arm_a.recall)} | {_fmt_pct(wa.arm_a.precision)} | "
            f"{_fmt_pct(wa.arm_a.f1)} | {_fmt_pct(wa.arm_a.jaccard)} | "
            f"{_fmt_pct(wa.arm_a.overlap_concordance)} |",
            f"| {b_lbl} | {wa.arm_b.tp} | {wa.arm_b.fp} | {wa.arm_b.fn} | "
            f"{_fmt_pct(wa.arm_b.recall)} | {_fmt_pct(wa.arm_b.precision)} | "
            f"{_fmt_pct(wa.arm_b.f1)} | {_fmt_pct(wa.arm_b.jaccard)} | "
            f"{_fmt_pct(wa.arm_b.overlap_concordance)} |",
            "",
        ]

    if rep.deterministic_checks:
        lines += [
            "## Deterministic verification and QC pass rates",
            "",
            f"| Check | {a_lbl} | {b_lbl} |",
            "| --- | --- | --- |",
        ]
        for row in rep.deterministic_checks:
            ca = f"{_fmt_pct(row.arm_a.pass_rate)} ({row.arm_a.n_passed}/{row.arm_a.n_total})"
            cb = f"{_fmt_pct(row.arm_b.pass_rate)} ({row.arm_b.n_passed}/{row.arm_b.n_total})"
            lines.append(f"| {row.check_name} | {ca} | {cb} |")
        lines.append("")

    if rep.blinded_audit is not None:
        ba = rep.blinded_audit
        lines += [
            "## Blinded primary-source adjudication (95% Wilson CI)",
            "",
            f"> {ba.caveat}",
            "",
            f"| Stratum | {a_lbl} | {b_lbl} |",
            "| --- | --- | --- |",
        ]

        def _fmt_est(est: BlindedStratumEstimate) -> str:
            if est.support_rate is None or est.ci_low is None or est.ci_high is None:
                return f"Unmeasured ({est.n_supported}/{est.n_audited})"
            return (
                f"{est.support_rate * 100:.1f}% "
                f"[{est.ci_low * 100:.1f}%, {est.ci_high * 100:.1f}%] "
                f"({est.n_supported}/{est.n_audited})"
            )

        lines.append(f"| Overall | {_fmt_est(ba.overall.arm_a)} | {_fmt_est(ba.overall.arm_b)} |")
        if ba.arm_unique is not None:
            ua = _fmt_est(ba.arm_unique.arm_a)
            ub = _fmt_est(ba.arm_unique.arm_b)
            lines.append(f"| Arm-unique | {ua} | {ub} |")
        lines.append("")
    else:
        lines += [
            "## Blinded primary-source adjudication",
            "",
            "No blinded adjudication audit input was supplied for this comparison.",
            "",
        ]

    lines += [
        "## Cost, yield, and elapsed time",
        "",
        "| Arm | Posted spend | Spend bound | Yield | USD / item | Elapsed time | Caveats |",
        "| --- | --- | --- | ---: | ---: | --- | --- |",
    ]
    for arm in (rep.arm_a, rep.arm_b):
        c = arm.cost
        yield_str = str(c.yield_count) if c.yield_count is not None else "N/A"
        upi = f"${c.usd_per_item:,.3f}" if c.usd_per_item is not None else "N/A"
        cav = "; ".join(c.caveats) if c.caveats else "None"
        lines.append(
            f"| {arm.label} | {_fmt_usd(c)} | {c.spend_bound} | {yield_str} | "
            f"{upi} | {_fmt_elapsed(c.elapsed_s)} | {cav} |"
        )
    lines.append("")

    if rep.figures:
        lines += ["## Figures", ""]
        for fig in rep.figures:
            lines += [
                f"![{fig.stem}]({fig.svg})",
                "",
                f"[{fig.svg}]({fig.svg}) ([PNG]({fig.png})). {fig.caption}",
                "",
            ]

    lines += ["Source data: [comparison.json](comparison.json).", ""]
    return "\n".join(lines)


def write_comparison_report(
    rep: ComparisonReport,
    out: Path,
    *,
    render_figures: bool = True,
) -> Path:
    """Write ``comparison.json``, ``report.md``, and deterministic ``*.svg``/``*.png`` figures."""
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output directory already exists: {out}")
    out.mkdir(parents=True, exist_ok=False)

    figures: list[FigureRecord] = []
    rendering: dict[str, Any] = {}
    if render_figures:
        from kestrel.reports.figures import renderer_versions

        rendering = renderer_versions()
        for renderer in (
            _render_overlap_and_anchor,
            _render_deterministic_checks,
            _render_blinded_support,
            _render_cost_and_yield,
        ):
            rec = renderer(rep, out)
            if rec is not None:
                figures.append(rec)

    final_rep = rep.model_copy(update={"figures": figures, "rendering": rendering, "outputs": {}})
    md_path = out / "report.md"
    md_path.write_text(render_markdown(final_rep), encoding="utf-8")

    output_files: list[Path] = [md_path]
    for fig in figures:
        output_files.append(out / fig.svg)
        output_files.append(out / fig.png)
    outputs = {p.name: sha256(p.read_bytes()).hexdigest() for p in output_files}
    final_rep = final_rep.model_copy(update={"outputs": outputs})

    json_path = out / "comparison.json"
    json_path.write_text(final_rep.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return out


def report(
    out: Path,
    *,
    input_json: Path | None = None,
    arm_a: Path | None = None,
    arm_b: Path | None = None,
    label_a: str | None = None,
    label_b: str | None = None,
    anchor: Path | None = None,
    audit: Path | None = None,
    study_title: str | None = None,
    render_figures: bool = True,
) -> Path:
    """Single-command entrypoint: build (or load canonical) comparison and write outputs."""
    if input_json is not None:
        if any(x is not None for x in (arm_a, arm_b, anchor, audit)):
            raise ValueError("Do not combine --input with --arm-a, --arm-b, --anchor, or --audit")
        rep = ComparisonReport.model_validate_json(input_json.read_bytes())
        if study_title:
            rep = rep.model_copy(update={"study_title": study_title})
        if label_a:
            rep = rep.model_copy(update={"arm_a": rep.arm_a.model_copy(update={"label": label_a})})
        if label_b:
            rep = rep.model_copy(update={"arm_b": rep.arm_b.model_copy(update={"label": label_b})})
    else:
        if arm_a is None or arm_b is None:
            raise ValueError("Provide either --input or both --arm-a and --arm-b")
        rep = build_comparison(
            arm_a_path=arm_a,
            arm_b_path=arm_b,
            label_a=label_a,
            label_b=label_b,
            anchor_path=anchor,
            audit_path=audit,
            study_title=study_title,
        )
    return write_comparison_report(rep, out, render_figures=render_figures)
