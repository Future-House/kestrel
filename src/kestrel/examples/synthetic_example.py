"""Standalone offline synthetic-fixture generator and checker example (no network/API)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from kestrel.synthetic.builder import GenerationContext
from kestrel.synthetic.models import (
    CheckVerdict,
    GeneratedCandidate,
    GeneratorProvenance,
    SyntheticTargetCase,
)


def generate_offline_fixture(
    target_case: SyntheticTargetCase, ctx: GenerationContext
) -> GeneratedCandidate:
    """Deterministic offline generator producing a multi-file fixture from a target case."""
    answer = str(target_case.target["answer"])
    defect = str(target_case.params.get("inject_defect", ""))
    prompt_text = f"synthetic-prompt:{ctx.spec_id}:{target_case.item_id}"
    prompt_hash = "sha256:" + hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()

    if defect == "leak_answer":
        evidence = f"The measurement shows {answer} (verbatim answer leaked)."
    elif defect == "contradict_target":
        evidence = "Measurement indicates opposite_signal rather than the requested target."
    else:
        signal = str(target_case.target.get("signal", "signal-A"))
        evidence = f"Observed indicator: {signal} under condition {target_case.expected_behavior}."

    summary_file = f"item: {target_case.item_id}\nevidence: {evidence}\n"
    return GeneratedCandidate(
        item_id=target_case.item_id,
        row={
            "id": target_case.item_id,
            "evidence": evidence,
            "answer": answer,
            "edge_cases": list(target_case.edge_cases),
        },
        files={"summary.txt": summary_file},
        provenance=GeneratorProvenance(
            model="offline-template-v1",
            prompt_id="example.synthetic.v1",
            prompt_sha256=prompt_hash,
            seed=ctx.seed,
            uses_paid_api=False,
        ),
    )


def generate_simulated_paid_fixture(
    target_case: SyntheticTargetCase, ctx: GenerationContext
) -> GeneratedCandidate:
    """Offline mock of a paid-API generator that logs cost through ``ctx.budget``."""
    cost = float(target_case.params.get("mock_cost_usd", 0.25))
    remaining_s = ctx.budget.require_paid_api(estimated_cost_usd=cost)
    ctx.budget.record_usage(
        cost_usd=cost,
        model="mock-paid-model-v1",
        prompt_id="example.paid.v1",
        uses_paid_api=True,
    )
    cand = generate_offline_fixture(target_case, ctx)
    return cand.model_copy(
        update={
            "provenance": cand.provenance.model_copy(
                update={
                    "model": "mock-paid-model-v1",
                    "prompt_id": "example.paid.v1",
                    "cost_usd": cost,
                    "input_tokens": 64,
                    "output_tokens": 32,
                    "uses_paid_api": True,
                    "metadata": {"remaining_wall_s_before_call": round(remaining_s or 0.0, 3)},
                }
            )
        }
    )


def check_offline_fixture(
    target_case: SyntheticTargetCase,
    candidate: GeneratedCandidate,
    bundle_dir: Path | None,
) -> CheckVerdict:
    """Independent deterministic checker verifying entailment and flagging defects/leakage."""
    answer = str(target_case.target["answer"])
    signal = str(target_case.target.get("signal", "signal-A"))
    evidence = str(candidate.row.get("evidence", ""))
    leakage: list[str] = []
    defects: list[str] = []

    if answer.casefold() in evidence.casefold() and len(answer) >= 4:
        leakage.append("target_answer_in_evidence")
    entails = signal in evidence
    if not entails:
        defects.append("missing_required_signal")
    if bundle_dir is None or not (bundle_dir / "summary.txt").is_file():
        defects.append("missing_summary_bundle_file")

    checker_model = (
        str(target_case.params["mock_checker_model"])
        if "mock_checker_model" in target_case.params
        else "independent-rule-checker-v1"
    )
    passed = entails and not leakage and not defects
    return CheckVerdict(
        passed=passed,
        entails_target=entails,
        leakage_flags=leakage,
        defect_flags=defects,
        checker_model=checker_model,
        checker_version="1.0",
        detail="verified entailment" if passed else "failed independent checks",
    )
