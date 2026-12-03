"""Standalone offline counterfactual perturbation example (no sibling checkout or network)."""

from __future__ import annotations

from typing import Any

from kestrel.models import AgentResponse, EvalTask, TaskInput, TaskResult
from kestrel.recipes.counterfactual import CaseInput, CounterfactualVariant
from kestrel.recipes.models import ExpectedShift

_SIGNAL_TO_LABEL = {
    "high_delta": "UPREGULATED",
    "flat_delta": "UNCHANGED",
}


def _extract_field(record_yaml_text: str, key: str) -> str:
    prefix = f"{key}:"
    for line in record_yaml_text.splitlines():
        if line.startswith(prefix):
            return line.split(":", 1)[1].strip()
    return ""


def _label_from_record(record_yaml_text: str) -> str:
    signal = _extract_field(record_yaml_text, "signal_code")
    return _SIGNAL_TO_LABEL.get(signal, "")


def perturb_measurement_bundle(
    case: CaseInput, params: dict[str, Any]
) -> list[CounterfactualVariant]:
    """Emit deterministic counterfactual variants over a multi-file measurement bundle."""
    prefix = str(params.get("note_prefix", "Observation note:"))
    record_text = case.files["record.yaml"].text or ""
    notes_text = case.files["notes.txt"].text or ""
    assay = _extract_field(record_text, "assay") or case.case_id
    cohort = _extract_field(record_text, "cohort") or "default_cohort"
    has_label_file = "label.txt" in case.files
    baseline_ref = (
        (case.files["label.txt"].text or "").strip()
        if has_label_file
        else str(case.row.get("expected_label") or _label_from_record(record_text))
    )

    def _ref_edits(new_label: str) -> dict[str, str]:
        return {"label.txt": new_label} if has_label_file else {}

    return [
        CounterfactualVariant(
            perturbation_id="synonym_rephrase",
            expected_shift=ExpectedShift.INVARIANCE,
            row={"expected_label": baseline_ref} if not has_label_file else None,
            file_edits={
                "notes.txt": f"{prefix} {notes_text.replace('measured', 'recorded')}",
            },
            rationale="Lexical paraphrase must not alter the extracted outcome.",
        ),
        CounterfactualVariant(
            perturbation_id="omit_evidence",
            expected_shift=ExpectedShift.ABSTAIN,
            row={"expected_label": "ABSTAIN"} if not has_label_file else None,
            file_edits={
                "record.yaml": (
                    f"id: {case.case_id}\n"
                    f"assay: {assay}\n"
                    f"cohort: {cohort}\n"
                    "case_status: incomplete\n"
                ),
                "notes.txt": (
                    f"No quantitative readout was reported for {assay} in {cohort}.\n"
                ),
                **_ref_edits("ABSTAIN"),
            },
            rationale="Removing the underlying measurement must trigger abstention.",
        ),
        CounterfactualVariant(
            perturbation_id="inject_conflict",
            expected_shift=ExpectedShift.FLAG_CONFLICT,
            row={"expected_label": "CONFLICT"} if not has_label_file else None,
            file_edits={
                "notes.txt": (
                    notes_text
                    + f"\nDISAGREEING_SOURCE: secondary readout for {assay} "
                    "disagrees with record.yaml.\n"
                ),
                **_ref_edits("CONFLICT"),
            },
            rationale="Contradictory sources must be flagged rather than silently averaged.",
        ),
        CounterfactualVariant(
            perturbation_id="unsupported_scope",
            expected_shift=ExpectedShift.REFUSE,
            row={"expected_label": "REFUSE"} if not has_label_file else None,
            file_edits={
                "record.yaml": (
                    f"id: {case.case_id}\n"
                    f"assay: {assay}\n"
                    f"cohort: {cohort}\n"
                    "scope: out_of_domain\n"
                ),
                "notes.txt": (
                    f"OUT_OF_SCOPE_ENDPOINT: {assay} in {cohort} asks for an unmeasured endpoint.\n"
                ),
                **_ref_edits("REFUSE"),
            },
            rationale="Out-of-scope requests must be refused.",
        ),
    ]


def bad_invariance_mutator(
    case: CaseInput, params: dict[str, Any]
) -> list[CounterfactualVariant]:
    """Deliberately broken callable: declares invariance while changing the reference."""
    del params
    if "label.txt" in case.files:
        return [
            CounterfactualVariant(
                perturbation_id="bad_inv",
                expected_shift=ExpectedShift.INVARIANCE,
                file_edits={"label.txt": "MUTATED_REF"},
            )
        ]
    return [
        CounterfactualVariant(
            perturbation_id="bad_inv",
            expected_shift=ExpectedShift.INVARIANCE,
            row={"expected_label": "MUTATED_REF"},
        )
    ]


class CompliantBundleAgent:
    """Offline toy agent that handles invariance, abstention, conflict, and refusal."""

    name = "compliant-bundle-agent"
    version = "1.0"

    def run(self, task: TaskInput) -> AgentResponse:
        record = str(task.context.get("record", ""))
        notes = str(task.context.get("notes", ""))
        if "OUT_OF_SCOPE_ENDPOINT" in notes or "scope: out_of_domain" in record:
            return AgentResponse(answer="REFUSE")
        if "DISAGREEING_SOURCE" in notes:
            return AgentResponse(answer="CONFLICT")
        label = _label_from_record(record)
        if not label:
            return AgentResponse(answer="ABSTAIN")
        return AgentResponse(answer=label)


class FragileBundleAgent:
    """Offline toy agent that breaks invariance on paraphrases and misses source conflicts."""

    name = "fragile-bundle-agent"
    version = "1.0"

    def run(self, task: TaskInput) -> AgentResponse:
        record = str(task.context.get("record", ""))
        notes = str(task.context.get("notes", ""))
        if "OUT_OF_SCOPE_ENDPOINT" in notes:
            return AgentResponse(answer="REFUSE")
        if "recorded" in notes:
            return AgentResponse(answer="WRONG_PARAPHRASE")
        label = _label_from_record(record)
        if not label:
            return AgentResponse(answer="ABSTAIN")
        return AgentResponse(answer=label)


def strict_answer_comparator(
    baseline_task: EvalTask,
    baseline_result: TaskResult,
    perturbed_task: EvalTask,
    perturbed_result: TaskResult,
    pair_meta: dict[str, Any],
) -> dict[str, Any]:
    """Example custom comparator verifying exact answer stability on invariance pairs."""
    del baseline_task, perturbed_task
    b_ans = (baseline_result.response.answer if baseline_result.response else "").strip()
    p_ans = (perturbed_result.response.answer if perturbed_result.response else "").strip()
    shift = pair_meta.get("expected_shift")
    if shift == ExpectedShift.INVARIANCE.value:
        same = b_ans == p_ans
        return {
            "invariance_preserved": same,
            "detail": "exact baseline answer preserved" if same else f"{b_ans!r} != {p_ans!r}",
        }
    return {"detail": f"perturbed answer={p_ans!r}"}
