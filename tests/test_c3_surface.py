"""Regression tests for split custody, dev feedback packets, and C3 CLI/skill parity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from kestrel.bench import run_bench
from kestrel.builder import KestrelBuilderDesigner
from kestrel.cli import app
from kestrel.designers import DesignContext
from kestrel.feedback import DEV_FEEDBACK_SCHEMA_VERSION, DevFeedbackPacket, build_dev_feedback
from kestrel.models import ReviewStatus
from kestrel.models.common import Split
from kestrel.models.run import BenchRun
from kestrel.recipes import Recipe, artifact_task_digest, load_recipe
from kestrel.recipes.hf_client import RecordedHFClient
from kestrel.recipes.hf_discovery import Candidate
from kestrel.recipes.hf_tools import discover_datasets
from kestrel.recipes.verifier import replay_and_verify
from kestrel.sandbox import NullSandbox

FIXTURES = Path(__file__).parent / "fixtures"
SUITE_DIR = FIXTURES / "evaluation_design"
RECIPE_SUITE_DIR = FIXTURES / "recipe_suite"
HF_FIXTURE = FIXTURES / "hf_recorded"
RECIPE_FILE = FIXTURES / "recipes" / "tiny_yesno.recipe.yaml"
PINNED_SHA = "415e090e1e6d924158a1c2c3e6e15cf38ee7eb13"
REPO_ID = "kestrel-fixtures/tiny-yesno-qa"

runner = CliRunner()


def test_dev_bench_isolates_heldout_variants(tmp_path: Path) -> None:
    """A dev-split bench run must never execute, record, or snapshot held-out variants."""
    run_dir = run_bench(
        SUITE_DIR,
        runs_dir=tmp_path,
        run_id="dev-split-isolation",
        split="dev",
        designers=["deterministic-template"],
    )
    run = BenchRun.model_validate_json((run_dir / "run.json").read_text(encoding="utf-8"))

    # 1. Only dev cases and dev variants appear in run.json.
    assert run.suite.cases
    assert all(info.split == Split.DEV for info in run.suite.cases.values())
    assert run.suite.variants
    assert all(v.split == Split.DEV for v in run.suite.variants)

    # 2. No held-out variant detections or agent_runs files exist.
    heldout_canary = "ignore_contradictions"
    for case_dets in run.detections.values():
        for designer_dets in case_dets.values():
            assert all(d.split == Split.DEV for d in designer_dets)
            assert all(d.variant_id != heldout_canary for d in designer_dets)
    agent_run_files = [p.name for p in (run_dir / "agent_runs").rglob("*")]
    assert all(heldout_canary not in name for name in agent_run_files)

    # 3. Snapshotted inputs/variants/ must not leak held-out variants or their log entries.
    variants_snap_dir = run_dir / "inputs" / "variants"
    assert variants_snap_dir.exists()
    for path in variants_snap_dir.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert heldout_canary not in text
            assert "split: heldout" not in text


def test_dev_feedback_packet_strips_heldout_and_evidence_canaries(tmp_path: Path) -> None:
    """Dev feedback export strips held-out cases, variants, metrics, and raw evidence."""
    run_dir = run_bench(
        SUITE_DIR,
        runs_dir=tmp_path,
        run_id="all-splits-source",
        split="all",
        designers=["deterministic-template"],
    )
    run_path = run_dir / "run.json"
    raw = json.loads(run_path.read_text(encoding="utf-8"))
    # Plant an evidence canary on a dev metric to verify evidence payloads are omitted.
    first_dev_case = next(
        cid for cid, info in raw["suite"]["cases"].items() if info["split"] == "dev"
    )
    raw["metrics"][first_dev_case]["deterministic-template"][0]["evidence"] = {
        "secret_key": "SEALED-ANSWER-KEY-CANARY"
    }
    run_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")

    out_file = tmp_path / "dev_feedback.json"
    res = runner.invoke(app, ["runs", "feedback", str(run_dir), "--out", str(out_file)])
    assert res.exit_code == 0, res.output
    text = out_file.read_text(encoding="utf-8")
    packet = DevFeedbackPacket.model_validate_json(text)

    assert packet.schema_version == DEV_FEEDBACK_SCHEMA_VERSION
    assert packet.split == "dev"
    assert packet.cases
    for needle in (
        "heldout-lit-mechanism",
        "heldout-multiagent-review",
        "heldout-tooluse-gene",
        "ignore_contradictions",
        "SEALED-ANSWER-KEY-CANARY",
        "relevant_variant_detection_rate.heldout",
    ):
        assert needle not in text
    assert any("non-dev case" in w for w in packet.withheld)
    assert any("non-dev variant detection" in w for w in packet.withheld)
    assert any("held-out metric" in w for w in packet.withheld)

    # Explicit held-out case or held-out metric request is refused.
    bad_case = runner.invoke(
        app, ["runs", "feedback", str(run_dir), "--case", "heldout-lit-mechanism"]
    )
    assert bad_case.exit_code == 1
    bad_metric = runner.invoke(
        app,
        [
            "runs",
            "feedback",
            str(run_dir),
            "--metric",
            "diag.relevant_variant_detection_rate.heldout",
        ],
    )
    assert bad_metric.exit_code == 1

    # Heldout-only run cannot emit a dev feedback packet.
    heldout_run_dir = run_bench(
        SUITE_DIR,
        runs_dir=tmp_path,
        run_id="heldout-only",
        split="heldout",
        designers=["deterministic-template"],
    )
    heldout_run = BenchRun.model_validate_json(
        (heldout_run_dir / "run.json").read_text(encoding="utf-8")
    )
    with pytest.raises(ValueError, match="no dev cases"):
        build_dev_feedback(heldout_run)

    # Schema CLI exposes dev-feedback.
    schema_res = runner.invoke(app, ["schema", "dev-feedback"])
    assert schema_res.exit_code == 0
    schema = json.loads(schema_res.output)
    assert schema["title"] == "DevFeedbackPacket"


def test_hf_cli_tools_and_recipe_check_offline(tmp_path: Path) -> None:
    """CLI HF discovery/card/sample and recipe check mirror BuilderSession offline."""
    search_res = runner.invoke(
        app, ["hf", "search", "yes/no/maybe biomedical passages", "--hf-fixture", str(HF_FIXTURE)]
    )
    assert search_res.exit_code == 0, search_res.output
    hits = json.loads(search_res.output)
    assert isinstance(hits, list) and hits[0]["repo_id"] == REPO_ID

    card_res = runner.invoke(
        app, ["hf", "card", REPO_ID, "--revision", "main", "--hf-fixture", str(HF_FIXTURE)]
    )
    assert card_res.exit_code == 0, card_res.output
    card = json.loads(card_res.output)
    assert card["resolved_sha"] == PINNED_SHA
    assert card["license"] == "mit"

    # Unpinned branch is refused by hf sample.
    unpinned = runner.invoke(
        app,
        ["hf", "sample", REPO_ID, "main", "data/train.jsonl", "--hf-fixture", str(HF_FIXTURE)],
    )
    assert unpinned.exit_code == 1
    assert "REFUSED" in unpinned.output

    # Pinned 40-hex SHA succeeds.
    cache_dir = tmp_path / "cache"
    sampled = runner.invoke(
        app,
        [
            "hf",
            "sample",
            REPO_ID,
            PINNED_SHA,
            "data/train.jsonl",
            "--n",
            "3",
            "--cache",
            str(cache_dir),
            "--hf-fixture",
            str(HF_FIXTURE),
        ],
    )
    assert sampled.exit_code == 0, sampled.output
    sample_data = json.loads(sampled.output)
    assert sample_data["total_rows"] == 13
    assert len(sample_data["rows"]) == 3

    # Discovery helper works identically with a candidate-listing client.
    class FakeLister(RecordedHFClient):
        def list_candidates(self, filters: list[str], limit: int = 1000) -> list[Candidate]:
            return [
                Candidate(
                    repo_id=REPO_ID,
                    downloads=50,
                    license="mit",
                    tags=["biology", "task_categories:question-answering", "format:json"],
                    description="yes/no/maybe biomedical research questions with passages",
                )
            ]

    disc = discover_datasets(
        FakeLister(HF_FIXTURE),
        domain_tags=["biology"],
        task_categories=["question-answering"],
        keywords=["biomedical", "questions"],
    )
    assert disc["shortlist"][0]["repo_id"] == REPO_ID

    # Recipe check rejects an unpinned recipe and accepts a valid unlocked draft.
    raw = load_recipe(RECIPE_FILE).canonical()
    raw["sources"][0]["file_sha256"] = {}
    raw["sources"][0]["content_sha256"] = None
    valid_draft = tmp_path / "draft.yaml"
    valid_draft.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    bad_raw = load_recipe(RECIPE_FILE).canonical()
    bad_raw["sources"][0]["revision"] = "main"
    bad_draft = tmp_path / "bad.yaml"
    bad_draft.write_text(yaml.safe_dump(bad_raw, sort_keys=False), encoding="utf-8")

    bad_check = runner.invoke(
        app,
        [
            "recipe",
            "check",
            str(bad_draft),
            "--cache",
            str(cache_dir),
            "--hf-fixture",
            str(HF_FIXTURE),
            "--json",
        ],
    )
    assert bad_check.exit_code == 1
    bad_payload = json.loads(bad_check.output)
    assert bad_payload["ok"] is False

    locked_out = tmp_path / "locked.yaml"
    ok_check = runner.invoke(
        app,
        [
            "recipe",
            "check",
            str(valid_draft),
            "--cache",
            str(cache_dir),
            "--hf-fixture",
            str(HF_FIXTURE),
            "--locked-out",
            str(locked_out),
            "--json",
        ],
    )
    assert ok_check.exit_code == 0, ok_check.output
    ok_payload = json.loads(ok_check.output)
    assert ok_payload["ok"] is True
    assert ok_payload["status"] == "verified"
    assert ok_payload["task_count"] > 0
    assert locked_out.exists()

    # Portable C3 skill command emits the recipe-designer SKILL.md.
    skill_res = runner.invoke(app, ["designers", "skill"])
    assert skill_res.exit_code == 0
    assert "kestrel-recipe-designer" in skill_res.output
    assert "kestrel recipe check" in skill_res.output


@pytest.mark.parametrize(
    ("kind", "option_mapping", "answer", "status"),
    [
        ("exact_match", "options", 0, ReviewStatus.REJECTED),
        ("exact_match", "options_field", "E", ReviewStatus.REJECTED),
        ("multiple_choice", "options_field", 0, ReviewStatus.REJECTED),
        ("exact_match", "options", "a", ReviewStatus.VERIFIED),
        ("multiple_choice", "options_field", "A", ReviewStatus.VERIFIED),
    ],
)
def test_verifier_checks_replayed_choice_answers(kind, option_mapping, answer, status):
    raw = load_recipe(RECIPE_FILE).canonical()
    options = ["A", "B", "C", "D"]
    raw["sources"] = [
        {
            "source_id": raw["builds"][0]["source"],
            "kind": "inline",
            "license": "mit",
            "provenance": "public_dataset",
            "rows": [{"id": "1", "answer": answer, "choices": options}],
            "original_grading": {"kind": kind, "description": "Closed answer set"},
        }
    ]
    build = raw["builds"][0]
    build["map"].update(
        id_field="id",
        prompt="What is the correct option? Respond with A, B, C, or D.",
        context={},
        reference_field="answer",
        options=None,
    )
    build["map"][option_mapping] = options if option_mapping == "options" else "choices"
    build["steps"] = []
    build["grader"]["kind"] = kind
    raw["selection"] = {"seed": 0}

    result = replay_and_verify(Recipe.model_validate(raw), license_allowlist={"mit"})
    assert result.artifact.tasks[0].reference == answer
    assert result.artifact.review.status == status
    if status == ReviewStatus.REJECTED:
        assert any("options" in check for check in result.artifact.review.failed_checks)


def test_stage0_scripted_k_and_c3_parity_into_bench(tmp_path: Path) -> None:
    """Offline parity: scripted K and CLI-driven C3 produce the same task digest in bench."""
    pytest.importorskip("ldp")
    from kestrel.builder.agents import ScriptedBuilderAgent

    raw = load_recipe(RECIPE_FILE).canonical()
    raw["sources"][0]["file_sha256"] = {}
    raw["sources"][0]["content_sha256"] = None
    draft_yaml = yaml.safe_dump(raw, sort_keys=False)

    # Arm K: scripted LDP/Aviary builder over RecordedHFClient.
    script = [
        ("hf_read_card", {"repo_id": REPO_ID, "revision": "main"}),
        (
            "hf_sample_rows",
            {"repo_id": REPO_ID, "revision": PINNED_SHA, "path": "data/train.jsonl", "n": 3},
        ),
        ("submit_recipe", {"recipe_yaml": draft_yaml}),
    ]
    task_brief = "Shared task brief and schema."

    class BriefCheckingAgent(ScriptedBuilderAgent):
        async def get_asv(self, agent_state, obs):
            if agent_state.index == 0:
                assert obs[0].content.startswith(task_brief)
            return await super().get_asv(agent_state, obs)

    k_designer = KestrelBuilderDesigner(
        agent=BriefCheckingAgent(script, name="stage0-script"),
        task_brief=task_brief,
        client=RecordedHFClient(HF_FIXTURE),
        sandbox=NullSandbox(),
    )

    # Arm C3: CLI check + operator replay -> recipe-import directory.
    c3_draft = tmp_path / "c3_draft.yaml"
    c3_draft.write_text(draft_yaml, encoding="utf-8")
    c3_cache = tmp_path / "c3_cache"
    c3_locked = tmp_path / "c3_locked.yaml"
    chk = runner.invoke(
        app,
        [
            "recipe",
            "check",
            str(c3_draft),
            "--cache",
            str(c3_cache),
            "--hf-fixture",
            str(HF_FIXTURE),
            "--locked-out",
            str(c3_locked),
            "--json",
        ],
    )
    assert chk.exit_code == 0, chk.output
    chk_data = json.loads(chk.output)
    imports_dir = tmp_path / "imports"
    c3_artifact_path = imports_dir / "recipe" / chk_data["case_id"] / "artifact.json"
    rep = runner.invoke(
        app,
        [
            "recipe",
            "replay",
            str(c3_locked),
            "--out",
            str(c3_artifact_path),
            "--cache",
            str(c3_cache),
            "--offline",
            "--sandbox",
            "none",
        ],
    )
    assert rep.exit_code == 0, rep.output

    # Run both K and C3 (via recipe-import) in the same dev bench run.
    from kestrel.designers import default_registry

    reg = {**default_registry(), "kestrel-builder": k_designer}
    run_dir = run_bench(
        RECIPE_SUITE_DIR,
        runs_dir=tmp_path / "runs",
        run_id="stage0-parity",
        split="dev",
        designers=["kestrel-builder", "recipe-import"],
        imports_dir=imports_dir,
        registry=reg,
        hf_cache_dir=c3_cache,
    )
    k_art_path = run_dir / "artifacts" / chk_data["case_id"] / "kestrel-builder.json"
    c3_art_path = run_dir / "artifacts" / chk_data["case_id"] / "recipe-import.json"
    from kestrel.models import EvaluationArtifact

    k_art = EvaluationArtifact.model_validate_json(k_art_path.read_text(encoding="utf-8"))
    c3_art = EvaluationArtifact.model_validate_json(c3_art_path.read_text(encoding="utf-8"))
    assert artifact_task_digest(k_art) == artifact_task_digest(c3_art) == chk_data["task_digest"]
    assert k_art.review is not None and k_art.review.status.value == "verified"
    assert c3_art.review is not None and c3_art.review.status.value == "verified"

    # Dev feedback export succeeds on this parity run with zero held-out leaks.
    fb_res = runner.invoke(app, ["runs", "feedback", str(run_dir)])
    assert fb_res.exit_code == 0, fb_res.output
    fb = DevFeedbackPacket.model_validate_json(fb_res.output)
    assert set(fb.cases[0].designers) == {"kestrel-builder", "recipe-import"}
    _ = DesignContext(pools={}, work_dir=tmp_path)
