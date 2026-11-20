"""Run the synthetic DTO extraction case through Kestrel's offline stage loop."""

from __future__ import annotations

import json
from pathlib import Path

from kestrel.execution.runner import run_artifact
from kestrel.metrics.file_json import score_files
from kestrel.models import (
    AgentResponse,
    EvaluationArtifact,
    GradeStatus,
    HandoffManifest,
    HandoffOutput,
    MetricResult,
    TaskInput,
)
from kestrel.models.handoff import load_stage_graph
from kestrel.stages.promote import (
    HANDOFF_FILENAME,
    freeze_stage,
    resolve_stage_artifact,
    sha256_file,
)

FIXTURE_DIR = Path(__file__).resolve().parent
VARIANTS = ("clean", "wrong_quote", "reformatted")


class FixtureExtractor:
    """Read a two-sentence fixture passage from the public task context."""

    name = "fixture-extractor"
    version = "1"

    def __init__(self, variant: str):
        self.variant = variant

    def run(self, task: TaskInput) -> AgentResponse:
        source = task.context
        measurement, _, incidental = str(source["passage"]).partition(". ")
        record = {
            "source_id": source["source_id"],
            "trait": source["trait"],
            "evidence_quote": incidental if self.variant == "wrong_quote" else measurement + ".",
        }
        if self.variant == "reformatted":
            return AgentResponse(answer=json.dumps(record, indent=2, sort_keys=True) + "\n")
        return AgentResponse(answer=json.dumps(record))


def score_evidence(handoff_path: str, reference_path: str, _meta: dict) -> dict:
    """Check equality of the parsed evidence record against a fixture-only reference."""
    reference = json.loads(Path(reference_path).read_text(encoding="utf-8"))
    try:
        output = json.loads(Path(handoff_path).read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"score": 0, "passed": False, "detail": "invalid JSON"}
    passed = output == reference
    return {"score": int(passed), "passed": passed, "detail": "exact parsed record match"}


def run_fixture(out_dir: Path, variant: str, *, fixture_dir: Path = FIXTURE_DIR) -> MetricResult:
    graph = load_stage_graph(fixture_dir / "stages.yaml")
    (stage,) = graph.stages
    artifact_path = resolve_stage_artifact(fixture_dir, stage)
    artifact = EvaluationArtifact.model_validate_json(artifact_path.read_bytes())
    (task,) = artifact.tasks
    reference = (artifact_path.parent / task.reference["reference_path"]).resolve()
    task.reference = {"reference_path": str(reference)}
    agent = FixtureExtractor(variant)
    run = run_artifact(artifact, agent)
    (result,) = run.results
    if result.status != GradeStatus.UNGRADED_REQUIRES_JUDGE or result.response is None:
        raise RuntimeError(f"fixture did not submit an output: {result.detail}")

    out_dir = out_dir / variant
    log_dir = out_dir / "outputs"
    log_dir.mkdir(parents=True)
    (name,) = stage.produces
    output = log_dir / name
    output.write_text(result.response.answer, encoding="utf-8")
    manifest = HandoffManifest(
        producer=agent.name,
        stage_id=stage.stage_id,
        run_id=variant,
        outputs=[HandoffOutput(name=name, path=name, sha256=sha256_file(output))],
        n_completed=1,
        n_pending=0,
    )
    (log_dir / HANDOFF_FILENAME).write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    freeze_dir = out_dir / graph.freeze_dir
    freeze_stage(log_dir, graph, stage.stage_id, freeze_dir)

    # Supply only trusted metadata to the file metric, which also accepts response metadata.
    result.response.metadata = {"handoff_path": str(freeze_dir / stage.stage_id / name)}
    return score_files(artifact, run)
