"""Measurement controls for a synthetic evidence extraction stage."""

import json

import pytest
from examples.evidence_extraction import FIXTURE_DIR, FixtureExtractor, run_fixture

from kestrel.execution.runner import task_input
from kestrel.models import EvaluationArtifact, HandoffManifest, MetricStatus
from kestrel.stages.promote import HANDOFF_FILENAME, sha256_file


def test_evidence_extraction_controls(tmp_path):
    outputs = {}
    for variant, expected in (("clean", 1), ("wrong_quote", 0), ("reformatted", 1)):
        result = run_fixture(tmp_path, variant)
        assert result.metric_id == "file.json_score"
        assert result.status == MetricStatus.COMPUTED
        assert result.value == expected, variant
        assert result.evidence["passed"] is bool(expected)

        frozen = tmp_path / variant / "data/handoff_freeze/extract_evidence"
        manifest = HandoffManifest.model_validate_json((frozen / HANDOFF_FILENAME).read_bytes())
        (entry,) = manifest.outputs
        assert entry.name == "evidence.json"
        assert entry.sha256 == sha256_file(frozen / entry.name)
        outputs[variant] = (frozen / entry.name).read_text()

    clean = json.loads(outputs["clean"])
    assert json.loads(outputs["wrong_quote"]) == {
        **clean,
        "evidence_quote": "The plots were labeled with wooden markers.",
    }
    assert json.loads(outputs["reformatted"]) == clean
    assert outputs["clean"] != outputs["reformatted"]


def test_hidden_reference_changes_only_trusted_score(tmp_path, monkeypatch):
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    for name in ("stages.yaml", "extraction.artifact.json", "reference.json"):
        (fixture / name).write_bytes((FIXTURE_DIR / name).read_bytes())
    seen = []
    original_run = FixtureExtractor.run

    def record_input(self, task):
        response = original_run(self, task)
        seen.append((task.model_dump(), response.answer))
        return response

    monkeypatch.setattr(FixtureExtractor, "run", record_input)
    clean = run_fixture(tmp_path / "original", "clean", fixture_dir=fixture)
    reference_file = fixture / "reference.json"
    reference = json.loads(reference_file.read_bytes())
    reference["evidence_quote"] = "hidden-reference-canary"
    reference_file.write_text(json.dumps(reference))
    changed = run_fixture(tmp_path / "changed", "clean", fixture_dir=fixture)

    assert clean.value == 1 and changed.value == 0
    (first, first_answer), (second, second_answer) = seen
    assert first == second and first_answer == second_answer
    assert set(first["context"]) == {"source_id", "trait", "passage"}
    assert "reference.json" not in json.dumps(first)
    assert "hidden-reference-canary" not in json.dumps(first)
    assert first.keys().isdisjoint({"reference", "grader"})


async def test_aviary_exposes_only_the_public_extraction_task():
    aviary = pytest.importorskip("aviary.core")
    from kestrel.integrations.aviary_env import KestrelTaskEnv

    artifact = EvaluationArtifact.model_validate_json(
        (FIXTURE_DIR / "extraction.artifact.json").read_bytes()
    )
    (task,) = artifact.tasks
    env = KestrelTaskEnv(task_input(task))
    messages, tools = await env.reset()
    assert task.context["passage"] in messages[0].content
    exposed = json.dumps([x.model_dump() for x in [*messages, *tools]])
    assert "reference.json" not in exposed
    assert "score_evidence" not in exposed

    response = FixtureExtractor("clean").run(env.task)
    call = aviary.ToolCall.from_name("submit_answer", answer=response.answer)
    _, _, done, _ = await env.step(aviary.ToolRequestMessage(tool_calls=[call]))
    assert done and env.state.to_response().answer == response.answer
