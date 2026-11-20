"""Offline checks for the DTO splice-1 suite. No Edison client and no paid call."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import yaml

from kestrel.benchmarks.suite import load_suite
from kestrel.execution.runner import complete_log_run_id, task_input
from kestrel.execution.splice_freeze import prepare_log_for_promote
from kestrel.integrations.edison import render_edison_query
from kestrel.metrics.base import MetricContext
from kestrel.metrics.file_json import FileJsonScore, score_files
from kestrel.metrics.profile import MetricProfile
from kestrel.models import (
    AgentResponse,
    AgentRunResult,
    DesignOutcome,
    DesignStatus,
    GradeStatus,
    TaskResult,
)
from kestrel.models.validate import validate_artifact_file
from kestrel.recipes.verifier import review_gate
from kestrel.stages.promote import freeze_stage

SUITE = Path(__file__).resolve().parents[1] / "examples" / "dto_spliced_stages"
DTO = Path(__file__).resolve().parents[2] / "directed-trait-ontology"
PROMPT = DTO / "experiments" / "spliced_stages" / "prompts" / "splice_01_scope_init.md"
STAGE_FILES = (
    "dto_splice_handoff.json",
    "trait_scope_manifest.json",
    "coverage_initialized.json",
)
SOURCE_HANDOFF = "dto_splice_handoff.json"
STAGE_IDS = (
    "scope_init",
    "discovery_pass1",
    "reserve_blind",
    "structured_gaps",
    "gap_closure",
    "final_qc",
    "extension",
    "continuation",
)
STUB_MARKERS = ("Not specified for execution", "Splice 2 stub", "Splice 3 stub")


def test_suite_loads_without_approved_spend_or_variants() -> None:
    suite = load_suite(SUITE)
    assert suite.manifest.agent is not None
    assert suite.manifest.agent.kind == "kosmos"
    assert suite.manifest.agent.kwargs.get("usd_cap") is None
    assert suite.manifest.agent.kwargs.get("timeout_s") is None
    assert suite.manifest.variants == []
    assert suite.manifest.variants_file is None
    assert suite.manifest.epsilon == 0.0
    assert suite.stage_graph is not None
    assert suite.stage_graph.epsilon == 0.0
    assert [s.stage_id for s in suite.stage_graph.stages] == list(STAGE_IDS)
    splits = {c.case_id: c.split.value for c in suite.cases}
    assert splits["splice1-cerebellar-size"] == "dev"
    assert splits["splice1-ldl-levels"] == "dev"
    assert splits["splice2-ldl-levels"] == "dev"
    assert splits["splice1-lysosomal-acidification"] == "heldout"
    assert "splice2-lysosomal-acidification" not in splits
    profile = MetricProfile.load(SUITE / "profile.yaml")
    metrics = profile.build_metrics(suite.cases[0])
    assert any(m.id == "file.json_score" for m in metrics)
    knobs = yaml.safe_load((SUITE / "cost_knobs.yaml").read_text())
    assert knobs["kestrel_variants"] == "not_submitted"


def test_review_gate_and_query_omits_attachment_paths() -> None:
    path = SUITE / "splice1_cerebellar_size.artifact.json"
    art, errors = validate_artifact_file(path)
    assert errors == [] and art is not None
    assert art.review is None
    ok, why = review_gate(art)
    assert ok, why
    prompt = PROMPT.read_text(encoding="utf-8")
    assert art.tasks[0].prompt == prompt
    assert "e14c.data_storage.upload" in prompt
    assert "This session is unattended" in prompt
    assert "Pass 1" not in prompt
    assert "Pass 5" not in prompt
    assert "Phenotype_Centric" not in prompt
    names = [row["name"] for row in art.tasks[0].context["attachments"]]
    assert names == [
        "catalog_entry.json",
        "controlled_vocabulary.json",
        "covered_genes_starter.json",
        "handoff_schema_v1.json",
    ]
    query = render_edison_query(task_input(art.tasks[0]))
    assert "directed-trait-ontology" not in query
    assert "reference-runs" not in query
    assert "495ce875" not in query
    for row in art.tasks[0].context["attachments"]:
        assert row["path"] not in query
        assert Path(row["path"]).is_absolute() is False
        resolved = (path.parent / row["path"]).resolve()
        assert resolved.is_file(), row["name"]
    assert "edison_client" not in sys.modules


def test_later_splice_prompts_are_not_stubs_and_attachments_resolve() -> None:
    sys.path.insert(0, str(DTO))
    from experiments.spliced_stages.splice_spec import SPLICES, attachment_names

    for row in SPLICES:
        splice_id = str(row["splice_id"])
        prompt_path = DTO / "experiments" / "spliced_stages" / "prompts" / str(row["prompt"])
        prompt = prompt_path.read_text(encoding="utf-8")
        for marker in STUB_MARKERS:
            if splice_id != "scope_init":
                assert marker not in prompt
        assert "Do not reconstruct missing" in prompt
        assert "This session is unattended" in prompt
        assert "channel=app" in prompt
        assert "e14c.data_storage.upload" in prompt
        assert f"splice_id is {splice_id}" in prompt or splice_id == "scope_init"
        if splice_id != "scope_init":
            assert "checksum provenance, not missing attachments" in prompt
        for trait_id in ("cerebellar_size", "ldl_levels"):
            path = SUITE / f"splice{row['index']}_{trait_id}.artifact.json"
            art, errors = validate_artifact_file(path)
            assert errors == [] and art is not None, path.name
            assert art.tasks[0].prompt == prompt
            names = [item["name"] for item in art.tasks[0].context["attachments"]]
            assert names == list(attachment_names(splice_id))
            assert art.extra.get("complete_log_id") == "{splice_id}/{trait_id}/{utc}/{replicate}"
            assert art.extra.get("score_fn") == (
                "experiments.spliced_stages.grade_handoff:grade_from_paths"
            )
            assert art.extra.get("handoff_file") == "dto_splice_handoff.json"
            assert art.extra.get("freeze_files") == list(row["produces"])
            query = render_edison_query(task_input(art.tasks[0]))
            assert "directed-trait-ontology" not in query
            assert "experiments/spliced_stages" not in query
            for item in art.tasks[0].context["attachments"]:
                assert item["path"] not in query
                resolved = (path.parent / item["path"]).resolve()
                assert resolved.is_file(), f"{path.name}:{item['name']}"
            freeze = next(
                s for s in load_suite(SUITE).stage_graph.stages if s.stage_id == splice_id
            ).produces
            assert freeze == list(row["produces"])
    assert "edison_client" not in sys.modules


def test_paper_owner_arm_is_not_production_splice2() -> None:
    sys.path.insert(0, str(DTO))
    from experiments.spliced_stages.splice_spec import by_id

    prompt_path = (
        DTO
        / "experiments"
        / "spliced_stages"
        / "prompts"
        / "splice_02_discovery_pass1_paper_owner.md"
    )
    prompt = prompt_path.read_text(encoding="utf-8")
    assert "PAPER_OWNER_PACK_TARGET: 12" in prompt
    assert "ABSTRACT-FIRST" in prompt
    assert "6-10 search-Heron" in prompt
    assert "channel=app" in prompt
    assert "e14c.data_storage.upload" in prompt
    frozen = (
        DTO / "experiments" / "spliced_stages" / "prompts" / "splice_02_discovery_pass1.md"
    ).read_text(encoding="utf-8")
    assert frozen != prompt
    assert "Prefer 6-10 workers" in frozen
    path = SUITE / "splice2_paper_owner_cerebellar_size.artifact.json"
    art, errors = validate_artifact_file(path)
    assert errors == [] and art is not None
    assert art.tasks[0].prompt == prompt
    assert art.extra.get("complete_log_id") == (
        "discovery_pass1_paper_owner/{trait_id}/{utc}/{replicate}"
    )
    assert art.extra.get("arm") == "paper_owner_abstract_first"
    assert "discovery_pass1_paper_owner" not in by_id()
    stages = load_suite(SUITE).stage_graph.stages
    assert all(s.stage_id != "discovery_pass1_paper_owner" for s in stages)
    query = render_edison_query(task_input(art.tasks[0]))
    assert "directed-trait-ontology" not in query
    for item in art.tasks[0].context["attachments"]:
        resolved = (path.parent / item["path"]).resolve()
        assert resolved.is_file(), item["name"]
    assert "edison_client" not in sys.modules


def test_provenance_inputs_are_not_missing_attachments() -> None:
    sys.path.insert(0, str(DTO))
    from experiments.spliced_stages.splice_spec import (
        SPLICES,
        attachment_names,
        by_id,
    )

    names = list(attachment_names("discovery_pass1"))
    assert "coverage_initialized.json" in names
    assert "covered_genes_starter.json" in names
    assert "covered_genes_starter.json" not in by_id()["discovery_pass1"]["produces"]
    freeze = next(
        s for s in load_suite(SUITE).stage_graph.stages if s.stage_id == "discovery_pass1"
    )
    assert "covered_genes_starter.json" not in freeze.produces
    assert "covered_genes_starter.json" not in freeze.consumes
    starter = (
        "../../../directed-trait-ontology/kosmos_v21_harmonized_core_bundle/covered_genes.json"
    )
    splice1 = json.loads((SUITE / "splice1_cerebellar_size.artifact.json").read_text())
    splice1_starter = next(
        row["path"]
        for row in splice1["tasks"][0]["context"]["attachments"]
        if row["name"] == "covered_genes_starter.json"
    )
    assert splice1_starter == starter
    for trait_id in ("cerebellar_size", "ldl_levels"):
        art, errors = validate_artifact_file(SUITE / f"splice2_{trait_id}.artifact.json")
        assert errors == [] and art is not None
        attached = {row["name"]: row["path"] for row in art.tasks[0].context["attachments"]}
        assert attached["covered_genes_starter.json"] == starter
        assert list(attached) == names
    for row in SPLICES:
        if str(row["splice_id"]) == "scope_init":
            continue
        prompt = (
            DTO / "experiments" / "spliced_stages" / "prompts" / str(row["prompt"])
        ).read_text(encoding="utf-8")
        assert "checksum provenance, not missing attachments" in prompt
    assert "edison_client" not in sys.modules


def test_complete_log_run_id_uses_template_fields() -> None:
    path = SUITE / "splice1_cerebellar_size.artifact.json"
    art, errors = validate_artifact_file(path)
    assert errors == [] and art is not None
    when = dt.datetime(2026, 11, 18, 5, 11, 7, tzinfo=dt.UTC)
    rid = complete_log_run_id(art, now=when)
    assert rid == "scope_init/cerebellar_size/20261118T051107Z/r01"
    assert (
        complete_log_run_id(art, now=when, extra_fields={"replicate": "r02"})
        == "scope_init/cerebellar_size/20261118T051107Z/r02"
    )
    assert complete_log_run_id(explicit="my-project/stage/manual") == "my-project/stage/manual"
    art.extra = {}
    assert complete_log_run_id(art, now=when) == "splice1-cerebellar-size/20261118T051107Z"


def test_grader_metric_ignores_answer_text(tmp_path: Path) -> None:
    sys.path.insert(0, str(DTO))
    from experiments.spliced_stages.grade_handoff import vocabulary_sha256
    from experiments.spliced_stages.tests.test_grade_handoff import _candidate, _reference

    reference = _reference()
    handoff = _candidate()
    handoff_path = tmp_path / "dto_splice_handoff.json"
    reference_path = tmp_path / "reference.json"
    handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
    reference_path.write_text(json.dumps(reference), encoding="utf-8")
    assert vocabulary_sha256(handoff["vocabulary"]) == reference["vocabulary_sha256"]
    suite = load_suite(SUITE)
    run = AgentRunResult(
        agent_name="kosmos",
        agent_version="0",
        artifact_id="a-test",
        results=[
            TaskResult(
                task_id="t-test",
                status=GradeStatus.UNGRADED_REQUIRES_JUDGE,
                response=AgentResponse(
                    answer="a paper title and a quote that must not be scored",
                    metadata={
                        "handoff_path": str(handoff_path),
                        "reference_path": str(reference_path),
                        "score_fn": ("experiments.spliced_stages.grade_handoff:grade_from_paths"),
                    },
                ),
            )
        ],
    )
    outcome = DesignOutcome(
        designer="manual", case_id=suite.cases[0].case_id, status=DesignStatus.SUPPORTED
    )
    result = FileJsonScore().compute(
        MetricContext(request=suite.cases[0], outcome=outcome, artifact=None, reference_run=run)
    )
    assert result.value == 1.0
    blob = result.model_dump_json()
    assert "paper title" not in blob
    assert "alpha" not in blob
    assert "quote" not in blob


def test_score_files_resolves_relative_reference_from_artifact_dir(tmp_path: Path) -> None:
    sys.path.insert(0, str(DTO))
    from experiments.spliced_stages.grade_handoff import vocabulary_sha256
    from experiments.spliced_stages.tests.test_grade_handoff import _candidate, _reference

    art_dir = tmp_path / "examples" / "suite"
    art_dir.mkdir(parents=True)
    log = tmp_path / "log"
    log.mkdir()
    reference = _reference()
    handoff = _candidate()
    (log / "dto_splice_handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
    (art_dir / "reference.json").write_text(json.dumps(reference), encoding="utf-8")
    assert vocabulary_sha256(handoff["vocabulary"]) == reference["vocabulary_sha256"]
    art, errors = validate_artifact_file(SUITE / "splice1_cerebellar_size.artifact.json")
    assert errors == [] and art is not None
    art.extra = {
        **dict(art.extra or {}),
        "handoff_file": "dto_splice_handoff.json",
        "reference_path": "reference.json",
        "score_fn": "experiments.spliced_stages.grade_handoff:grade_from_paths",
    }
    run = AgentRunResult(
        agent_name="kosmos",
        agent_version="0",
        artifact_id="a-test",
        results=[
            TaskResult(
                task_id="t-test",
                status=GradeStatus.UNGRADED_REQUIRES_JUDGE,
                response=AgentResponse(
                    answer="",
                    metadata={"kosmos_log_dir": str(log)},
                ),
            )
        ],
    )
    scored = score_files(art, run, path_bases=(art_dir,))
    assert scored.value == 1.0


def test_prepare_log_then_freeze_stage_blocks_when_pending(tmp_path: Path) -> None:
    sys.path.insert(0, str(DTO))
    from experiments.spliced_stages.grade_handoff import sha256_bytes
    from experiments.spliced_stages.tests.test_grade_handoff import _candidate

    log = tmp_path / "log"
    entries = log / "files" / "project_entries"
    entries.mkdir(parents=True)
    scope = {"trait_id": "fixture_trait", "vocabulary_note": "not-a-paper"}
    coverage = {"state": "initialized", "genes": {}}
    scope_bytes = (json.dumps(scope) + "\n").encode()
    coverage_bytes = (json.dumps(coverage) + "\n").encode()
    dto = _candidate()
    dto["outputs"] = [
        {
            "name": "trait_scope_manifest.json",
            "sha256": sha256_bytes(scope_bytes),
            "role": "scope_manifest",
        },
        {
            "name": "coverage_initialized.json",
            "sha256": sha256_bytes(coverage_bytes),
            "role": "coverage_initialized",
        },
    ]

    def _entry(name: str, text: str) -> None:
        (entries / f"{name}.json").write_text(
            json.dumps({"data_storage": {"name": name, "content": text}}),
            encoding="utf-8",
        )

    _entry("dto_splice_handoff.json", json.dumps(dto) + "\n")
    _entry("trait_scope_manifest.json", scope_bytes.decode())
    _entry("coverage_initialized.json", coverage_bytes.decode())
    prepared = prepare_log_for_promote(log, names=STAGE_FILES, source_name=SOURCE_HANDOFF)
    assert prepared["complete"] is True
    assert "alpha" not in (log / "handoff.json").read_text()
    suite = load_suite(SUITE)
    frozen = freeze_stage(log, suite.stage_graph, "scope_init", tmp_path / "freeze")
    names = {item.name for item in frozen.outputs}
    assert names == {
        "dto_splice_handoff.json",
        "trait_scope_manifest.json",
        "coverage_initialized.json",
    }
    pending = json.loads((log / "dto_splice_handoff.json").read_text())
    pending["pending"] = ["pass_1"]
    (log / "dto_splice_handoff.json").write_text(json.dumps(pending), encoding="utf-8")
    (log / "handoff.json").unlink()
    blocked = prepare_log_for_promote(log, names=STAGE_FILES, source_name=SOURCE_HANDOFF)
    assert blocked["complete"] is False
    assert not (log / "handoff.json").exists()
    assert "edison_client" not in sys.modules
