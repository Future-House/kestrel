"""Replay the public development comparison as a local Inspect AI evaluation."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Literal

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, mean, scorer
from inspect_ai.solver import solver

ROOT = Path(__file__).resolve().parent


@solver
def replay_outcome():
    async def solve(state, generate):
        recorded = state.metadata["recorded_outcome"]
        state.output = ModelOutput.from_content("mockllm/model", json.dumps(recorded))
        return state

    return solve


@scorer(metrics={"answered": [mean()], "abstained": [mean()]})
def compare_outcome():
    async def score(state, target):
        outcome = json.loads(state.output.completion)
        answer = outcome.get("judgment")
        answered = answer in {"supported", "contradicted", "insufficient"}
        abstained = answer == "insufficient" or outcome["status"] == "abstained"
        return Score(
            value={
                "answered": int(answered),
                "abstained": int(abstained),
                "judgment_correct": int(answer == target.text) if answered else None,
                "reference_step_coverage": outcome.get("reference_step_coverage"),
            },
            answer=answer,
            explanation=outcome["status"],
            metadata=outcome,
        )

    return score


@task
def raven_public_dev(
    comparison: str,
    arm: Literal["deterministic", "lexical", "raven"] = "deterministic",
):
    """Report one recorded arm using the frozen ATIF, rubrics, and separate targets."""
    comparison_data = json.loads(Path(comparison).read_bytes())
    if comparison_data["schema_version"] != "kestrel.raven_public_dev/v1":
        raise ValueError("expected a Kestrel public development comparison")
    cases_bytes = (ROOT / "cases.json").read_bytes()
    references_bytes = (ROOT / "references.json").read_bytes()
    for name, data in (("inputs", cases_bytes), ("references", references_bytes)):
        if comparison_data[f"{name}_sha256"] != "sha256:" + sha256(data).hexdigest():
            raise ValueError(f"comparison uses different {name}")
    outcomes = {row["id"]: row[arm] for row in comparison_data["runs"]}
    cases = json.loads(cases_bytes)
    references = json.loads(references_bytes)
    return Task(
        name=f"raven_public_dev_{arm}",
        model="mockllm/model",
        dataset=[
            Sample(
                id=case["id"],
                input=json.dumps({"state": case["atif"], "question": case["question"]}),
                target=references[case["id"]]["judgment"],
                metadata={
                    "group": case["group"],
                    "split": case["split"],
                    "recorded_outcome": outcomes[case["id"]],
                },
            )
            for case in cases
        ],
        solver=replay_outcome(),
        scorer=compare_outcome(),
    )
