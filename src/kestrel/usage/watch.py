"""Budget observation for an agent-under-test. This is not a hard cap.

Polling a usage endpoint cannot preempt an in-flight model call. Crossing a threshold
emits ``alert`` or ``stop_requested``. ``stopped`` is recorded only when the caller
supplies independent confirmation. Kosmos/Edison adapters also POST ``cancel_task``
when their own USD/wall cap trips; that still cannot abort an in-flight token stream.
When ``child_cost`` is present it is compared to the same USD thresholds separately
(not added to the parent).
"""

from __future__ import annotations

import os
from enum import StrEnum
from typing import Any

from pydantic import Field

from kestrel.models.common import StrictModel
from kestrel.models.usage import UsageSnapshot
from kestrel.usage.aggregate import token_subtotal


class WatchStatus(StrEnum):
    OBSERVING = "observing"
    ALERT = "alert"
    STOP_REQUESTED = "stop_requested"
    STOP_UNCONFIRMED = "stop_unconfirmed"
    STOPPED = "stopped"


DEFAULT_PAID_AUT_MAX_USD = 5.0
ENV_AUT_MAX_USD = "KESTREL_AUT_MAX_USD"
ENV_AUT_MAX_WALL_S = "KESTREL_AUT_MAX_WALL_S"


def resolve_aut_usd_cap(explicit: float | None = None) -> float | None:
    """CLI/kwargs win, then ``KESTREL_AUT_MAX_USD``. ``None`` means unset (not zero)."""
    if explicit is not None:
        return explicit
    raw = os.environ.get(ENV_AUT_MAX_USD)
    if raw is None or not str(raw).strip():
        return None
    return float(raw)


def resolve_aut_max_wall_s(explicit: float | None = None) -> float | None:
    if explicit is not None:
        return explicit
    raw = os.environ.get(ENV_AUT_MAX_WALL_S)
    if raw is None or not str(raw).strip():
        return None
    return float(raw)


def budget_from_caps(
    *,
    max_usd: float | None = None,
    max_wall_s: float | None = None,
    max_tokens: int | None = None,
) -> BudgetThresholds | None:
    if max_usd is None and max_wall_s is None and max_tokens is None:
        return None
    return BudgetThresholds(max_usd=max_usd, max_wall_s=max_wall_s, max_tokens=max_tokens)


def apply_paid_aut_defaults(kwargs: dict[str, Any], *, allow_paid: bool) -> dict[str, Any]:
    """Safety default for live Edison/Kosmos: cap spend unless the caller set one.

    Tests that pass a fake ``client`` skip this. ``usd_cap=None`` cannot mean unlimited on
    the paid path; omit the key or set a number. Wall timeout is optional backup because
    provider usage often stays zero until the job finishes.
    """
    out = dict(kwargs)
    if not allow_paid:
        return out
    if "usd_cap" not in out or out["usd_cap"] is None:
        cap = resolve_aut_usd_cap(None)
        out["usd_cap"] = DEFAULT_PAID_AUT_MAX_USD if cap is None else cap
    wall = resolve_aut_max_wall_s(out.get("timeout_s"))
    if wall is not None and "timeout_s" not in kwargs:
        out["timeout_s"] = wall
    return out


class BudgetThresholds(StrictModel):
    """Soft limits compared against a snapshot. None means that dimension is not watched."""

    max_usd: float | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=0)
    max_wall_s: float | None = Field(default=None, ge=0)
    alert_usd: float | None = Field(default=None, ge=0)
    alert_tokens: int | None = Field(default=None, ge=0)
    alert_wall_s: float | None = Field(default=None, ge=0)


class WatchDecision(StrictModel):
    status: WatchStatus
    reasons: list[str] = Field(default_factory=list)
    overshoot: bool = Field(
        default=False,
        description="True when the snapshot already exceeds a hard threshold (polling lag).",
    )
    missing: list[str] = Field(
        default_factory=list,
        description="Threshold dimensions that could not be evaluated because usage is missing.",
    )


def evaluate_budget(
    snapshot: UsageSnapshot | None,
    thresholds: BudgetThresholds,
    *,
    stop_confirmed: bool = False,
    stop_was_requested: bool = False,
) -> WatchDecision:
    """Compare one snapshot to thresholds. Missing counts are not treated as zero.

    ``stop_confirmed`` must come from the caller (process exit, provider status). This
    function never claims a provider cancelled the job.
    """
    if stop_confirmed:
        return WatchDecision(status=WatchStatus.STOPPED, reasons=["caller confirmed stop"])
    if snapshot is None:
        missing = ["snapshot"]
        if stop_was_requested:
            return WatchDecision(
                status=WatchStatus.STOP_UNCONFIRMED,
                reasons=["stop requested but no later snapshot"],
                missing=missing,
            )
        return WatchDecision(
            status=WatchStatus.OBSERVING,
            reasons=["no usage snapshot; thresholds not evaluated"],
            missing=missing,
        )

    reasons: list[str] = []
    alerts: list[str] = []
    missing: list[str] = []
    tokens = token_subtotal(snapshot.tokens)
    usd = snapshot.cost.amount if snapshot.cost is not None else None
    child_usd = snapshot.child_cost.amount if snapshot.child_cost is not None else None
    wall = snapshot.elapsed_seconds

    def _check(value, alert, hard, name: str) -> None:
        if hard is None and alert is None:
            return
        if value is None:
            missing.append(name)
            return
        if hard is not None and value > hard:
            reasons.append(f"{name} {value} > {hard}")
        elif alert is not None and value > alert:
            alerts.append(f"{name} {value} > alert {alert}")

    _check(usd, thresholds.alert_usd, thresholds.max_usd, "usd")
    if snapshot.child_cost is not None:
        _check(child_usd, thresholds.alert_usd, thresholds.max_usd, "child_usd")
    _check(tokens, thresholds.alert_tokens, thresholds.max_tokens, "tokens")
    _check(wall, thresholds.alert_wall_s, thresholds.max_wall_s, "wall_s")

    if reasons:
        status = WatchStatus.STOP_REQUESTED
        if stop_was_requested:
            status = WatchStatus.STOP_UNCONFIRMED
        return WatchDecision(
            status=status,
            reasons=reasons,
            overshoot=True,
            missing=missing,
        )
    if stop_was_requested:
        return WatchDecision(
            status=WatchStatus.STOP_UNCONFIRMED,
            reasons=["stop requested; not confirmed stopped"],
            missing=missing,
        )
    if alerts:
        return WatchDecision(status=WatchStatus.ALERT, reasons=alerts, missing=missing)
    return WatchDecision(status=WatchStatus.OBSERVING, missing=missing)
