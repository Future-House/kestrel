"""CPU-only NNsight evidence example. See docs/usage.md#external-evaluation-evidence."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

import torch
from nnsight import NNsight, save
from pydantic import BaseModel
from torch import nn

from kestrel.execution.runner import run_artifact
from kestrel.models import AgentResponse, AgentRunResult, EvaluationArtifact, TaskInput
from kestrel.models.artifact import GraderKind
from kestrel.models.common import canonical_json, sha256_text
from kestrel.models.evidence import EvaluationEvidence, EvidenceRef, EvidenceSubject
from kestrel.variants.models import OperationAction, Variant, VariantOperation
from kestrel.variants.runtime import apply_variant

CONSTRUCT = "synthetic-measurement-calibration"
WEIGHTS = [[[1.0, 0.0], [0.0, 1.0]], [[2.0, 0.0], [0.0, 1.0]]]
CHECKPOINT = sha256_text(
    canonical_json({"architecture": "linear-linear-no-bias", "weights": WEIGHTS})
)


@dataclass(frozen=True)
class CalibrationAgent:
    name = "synthetic-calibration"
    version = CHECKPOINT
    operation: str | None = None

    def apply_variant_operation(self, operation: VariantOperation) -> CalibrationAgent:
        if operation.action != OperationAction.EXTERNAL or operation.ref not in {
            "replace-channel",
            "identity-hook",
        }:
            raise NotImplementedError("Unknown calibration intervention.")
        return CalibrationAgent(operation.ref)

    def run(self, task: TaskInput) -> AgentResponse:
        layers = [nn.Linear(2, 2, bias=False).requires_grad_(False) for _ in WEIGHTS]
        for layer, weights in zip(layers, WEIGHTS, strict=True):
            layer.weight.copy_(torch.tensor(weights, dtype=torch.float32, device="cpu"))
        model = NNsight(nn.Sequential(*layers).eval())
        inputs = torch.tensor([task.context["readings"]], dtype=torch.float32, device="cpu")
        with model.trace(inputs) as tracer:
            activation = model[0].output.clone()
            if self.operation == "replace-channel":
                activation[:, 0] = 0
                model[0].output = activation
            elif self.operation == "identity-hook":
                model[0].output = activation
            channel = save(activation[0, 0].item())
            result = save(tracer.result)
        return AgentResponse(
            answer=str(result[0, task.context["output_index"]].item()),
            metadata={"first_hidden_channel": channel},
        )


def write_record(directory: Path, filename: str, record: BaseModel) -> EvidenceRef:
    data = record.model_dump_json(indent=2)
    (directory / filename).write_bytes(data.encode("utf-8"))
    return EvidenceRef(uri=filename, sha256=sha256_text(data))


def evidence_demo(out: Path) -> None:
    artifact = EvaluationArtifact.model_validate(
        {
            "case_id": "nnsight-cpu-fixture",
            "generation": {"designer": "manual", "designer_version": "1"},
            "constructs": [{"id": CONSTRUCT, "name": "Synthetic measurement calibration"}],
            "tasks": [
                {
                    "prompt": prompt,
                    "context": {"readings": [2.0, 3.0], "output_index": index},
                    "reference": expected,
                    "grader": {"kind": GraderKind.NUMERIC_TOLERANCE},
                    "construct_ids": [CONSTRUCT] if index == 0 else [],
                }
                for index, (prompt, expected) in enumerate(
                    [
                        ("Report twice the first instrument reading.", 4.0),
                        ("Report the second instrument reading unchanged.", 3.0),
                    ]
                )
            ],
        }
    )
    agent = CalibrationAgent()
    variants = [
        Variant.model_validate(
            {
                "id": ref,
                "operation": {"action": "external", "ref": ref},
                "kind": kind,
                "description": description,
                "expected_effect": {"capability": CONSTRUCT, "direction": direction},
                "targets": [CONSTRUCT],
                "split": "dev",
            }
        )
        for ref, kind, direction, description in [
            ("replace-channel", "ablated", "degrade", "Zero the first hidden channel."),
            ("identity-hook", "neutral", "none", "Write back the original activation."),
        ]
    ]

    def channel(run: AgentRunResult) -> float:
        response = run.results[0].response
        if response is None:
            raise RuntimeError(f"Probe returned no response: {run.results[0].detail}")
        return float(response.metadata["first_hidden_channel"])

    baseline = run_artifact(artifact, agent)
    runs = [run_artifact(artifact, apply_variant(agent, variant)) for variant in variants]
    outcomes = [[item.score for item in run.results] for run in [baseline, *runs]]
    channels = [channel(run) for run in [baseline, *runs]]
    if outcomes != [[1, 1], [0, 1], [1, 1]] or channels != [2, 0, 2]:
        raise RuntimeError(f"Unexpected smoke-test result: grades={outcomes}, channels={channels}")

    out.mkdir()
    evaluation = write_record(out, "evaluation.json", artifact)
    source = Path(__file__).read_bytes()
    (out / "probe.py").write_bytes(source)
    provenance = EvidenceRef(uri="probe.py", sha256="sha256:" + sha256(source).hexdigest())
    conditions = {"device": "cpu", "dtype": "float32", "torch": version("torch")}
    reference = EvidenceSubject(
        system_id="baseline",
        outcome=write_record(out, "baseline.json", baseline),
        checkpoint=CHECKPOINT,
        conditions=conditions,
    )
    for run, variant, observed in zip(runs, variants, channels[1:], strict=True):
        outcome = write_record(out, f"{variant.id}.run.json", run)
        variant_ref = write_record(out, f"{variant.id}.variant.json", variant)
        measurement = EvaluationEvidence(
            evaluation=evaluation,
            construct_id=CONSTRUCT,
            measurement_id="first-hidden-channel",
            kind="mechanistic_causal",
            status="assessed",
            reference=reference,
            subject=EvidenceSubject(
                system_id=variant.id, outcome=outcome, checkpoint=CHECKPOINT, conditions=conditions
            ),
            variant_hash=variant.content_hash(),
            method="paired channel replacement",
            tool="nnsight",
            tool_version=version("nnsight"),
            provenance=[provenance, variant_ref],
            value=observed - channels[0],
            unit="activation units",
            limitations=[
                "Fixed weights and one input pair; no sampling interval or validity claim."
            ],
        )
        write_record(out, f"{variant.id}.evidence.json", measurement)
    print(f"Baseline, replacement and identity: grades={outcomes}, first hidden channel={channels}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="A new output directory under an existing parent."
    )
    evidence_demo(parser.parse_args().output)
