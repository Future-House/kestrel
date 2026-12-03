"""Tests for audited synthetic-fixture builds (spec -> generate -> verify -> review -> lock)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from typer.testing import CliRunner

from kestrel.api.store import RunStore
from kestrel.cli import app
from kestrel.models import DataProvenance, EvaluationArtifact, GraderKind, ReviewStatus
from kestrel.recipes import FieldMap, RecipeGrader, artifact_task_digest, load_recipe, replay_recipe
from kestrel.recipes.verifier import approve, review_gate
from kestrel.reviews.service import Reviews
from kestrel.synthetic import (
    PaidApiNotAuthorizedError,
    SyntheticSpec,
    SyntheticTargetCase,
    build_synthetic_fixtures,
    dump_synthetic_spec,
    lock_synthetic_fixtures,
)

GEN_OFFLINE = "python:kestrel.examples.synthetic_example:generate_offline_fixture"
GEN_PAID_MOCK = "python:kestrel.examples.synthetic_example:generate_simulated_paid_fixture"
CHK_OFFLINE = "python:kestrel.examples.synthetic_example:check_offline_fixture"


def _write_spec(path: Path, cases: list[SyntheticTargetCase]) -> SyntheticSpec:
    spec = SyntheticSpec(
        spec_id="synth-matrix-v1",
        case_id="synthetic-signal-eval",
        title="Audited synthetic edge-case matrix",
        license="CC0-1.0",
        seed=7,
        cases=cases,
        map=FieldMap(
            id_field="id",
            prompt="Classify the target state from the evidence.",
            context={"evidence": "{evidence}", "summary": "{files[summary.txt].text}"},
            reference_field="answer",
            family="synthetic_classification",
        ),
        grader=RecipeGrader(kind=GraderKind.EXACT_MATCH, preserves_source_semantics=False),
    )
    dump_synthetic_spec(spec, path)
    return spec


def _default_cases() -> list[SyntheticTargetCase]:
    return [
        SyntheticTargetCase(
            item_id="case-ok-1",
            target={"answer": "POSITIVE", "signal": "sig-alpha"},
            edge_cases=["baseline"],
            expected_behavior="extract",
        ),
        SyntheticTargetCase(
            item_id="case-ok-2",
            target={"answer": "ABSTAIN", "signal": "sig-omitted"},
            edge_cases=["missingness"],
            expected_behavior="missing_evidence",
        ),
        SyntheticTargetCase(
            item_id="case-ok-3",
            target={"answer": "CONFLICT", "signal": "sig-disagreement"},
            edge_cases=["contradictory_sources"],
            expected_behavior="source_mismatch",
        ),
        SyntheticTargetCase(
            item_id="case-leak",
            target={"answer": "LEAKED_ANSWER", "signal": "sig-beta"},
            edge_cases=["leakage_control"],
            params={"inject_defect": "leak_answer"},
        ),
        SyntheticTargetCase(
            item_id="case-defect",
            target={"answer": "NEGATIVE", "signal": "sig-gamma"},
            edge_cases=["entailment_control"],
            params={"inject_defect": "contradict_target"},
        ),
    ]


def _fill_review_workbook(
    zip_bytes: bytes,
    *,
    reviewer: str,
    review_date: str,
    dispositions_by_source: dict[str, str],
    manifest: dict,
) -> bytes:
    with ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        wb_bytes = zf.read("review.xlsx")
    wb = load_workbook(io.BytesIO(wb_bytes))
    cover = wb["Package"]
    for row in cover.iter_rows(min_row=1, max_col=2):
        if row[0].value == "Reviewer name or ID":
            row[1].value = reviewer
        elif row[0].value == "Review date (YYYY-MM-DD)":
            row[1].value = review_date

    alias_to_source = {alias: snap["source"] for alias, snap in manifest["items"].items()}
    review_ws = wb["Review"]
    for row in review_ws.iter_rows(min_row=2, max_col=4):
        alias = str(row[0].value)
        criterion = str(row[1].value)
        src_id = alias_to_source[alias]
        if criterion == "target_entailment":
            row[2].value = "entailed"
            row[3].value = "Checked against pinned target."
        elif criterion == "defects_or_leakage":
            row[2].value = "clean"
            row[3].value = "No leakage observed."
        elif criterion == "disposition":
            row[2].value = dispositions_by_source[src_id]
            row[3].value = f"Decision: {dispositions_by_source[src_id]}"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_synthetic_build_explicit_accounting_and_model_separation(tmp_path: Path):
    spec_path = tmp_path / "spec.yaml"
    cases = _default_cases()
    cases[0] = cases[0].model_copy(
        update={"params": {"mock_checker_model": "offline-template-v1"}}
    )
    spec = _write_spec(spec_path, cases)

    build_dir = tmp_path / "build"
    rec = build_synthetic_fixtures(
        spec_path,
        generator_ref=GEN_OFFLINE,
        checker_ref=CHK_OFFLINE,
        out_dir=build_dir,
    )
    assert rec.spec_sha256 == spec.spec_sha256()
    assert rec.spec_file_sha256.startswith("sha256:")
    # Explicit pass/fail/drop accounting (no silent filtering).
    assert rec.counts.spec_total == 5
    assert rec.counts.generated == 5
    assert rec.counts.checked == 5
    assert rec.counts.passed == 3
    assert rec.counts.failed == 2
    assert rec.counts.dropped_total == 2
    assert len(rec.items) == 5

    by_id = {it.item_id: it for it in rec.items}
    assert by_id["case-leak"].status == "failed_check"
    assert "target_answer_in_evidence" in (by_id["case-leak"].checker.leakage_flags or [])
    assert by_id["case-leak"].builtin_failures  # Built-in answer_leaked also caught it.
    assert by_id["case-defect"].status == "failed_check"
    assert not by_id["case-defect"].checker.entails_target
    assert rec.warnings and "matches generator model" in rec.warnings[0]
    assert (build_dir / "build.json").is_file()
    assert (build_dir / "candidates" / "case-ok-1" / "summary.txt").is_file()


def test_synthetic_paid_api_refusal_and_cap_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    spec_path = tmp_path / "spec.yaml"
    cases = [
        SyntheticTargetCase(
            item_id=f"paid-{i}",
            target={"answer": f"ANS_{i}", "signal": f"sig-{i}"},
            params={"mock_cost_usd": 0.40},
        )
        for i in range(4)
    ]
    _write_spec(spec_path, cases)

    # 1. Attempting paid generation without --allow-paid-api is refused.
    with pytest.raises(PaidApiNotAuthorizedError):
        build_synthetic_fixtures(
            spec_path,
            generator_ref=GEN_PAID_MOCK,
            checker_ref=CHK_OFFLINE,
            out_dir=tmp_path / "unauthorized",
            allow_paid_api=False,
        )

    # 2. --allow-paid-api without explicit positive caps is refused.
    with pytest.raises(ValueError, match="--max-usd"):
        build_synthetic_fixtures(
            spec_path,
            generator_ref=GEN_PAID_MOCK,
            checker_ref=CHK_OFFLINE,
            out_dir=tmp_path / "nocaps",
            allow_paid_api=True,
            max_usd=None,
            max_wall_s=10.0,
        )

    # 3. Enforcing max_usd stops cleanly after 2 items ($0.80 <= $0.90; 3rd would hit $1.20).
    rec = build_synthetic_fixtures(
        spec_path,
        generator_ref=GEN_PAID_MOCK,
        checker_ref=CHK_OFFLINE,
        out_dir=tmp_path / "capped",
        allow_paid_api=True,
        max_usd=0.90,
        max_wall_s=30.0,
    )
    assert rec.budget.allow_paid_api is True
    assert rec.budget.spent_usd == pytest.approx(0.80)
    assert rec.budget.stop_reason == "max_usd"
    assert rec.counts.passed == 2
    assert rec.items[0].provenance is not None
    assert rec.items[0].provenance.input_tokens == 64
    assert rec.items[0].provenance.output_tokens == 32
    assert "remaining_wall_s_before_call" in rec.items[0].provenance.metadata
    assert rec.counts.not_generated == 2
    assert [it.status for it in rec.items] == [
        "passed",
        "passed",
        "not_generated",
        "not_generated",
    ]

    # 4. Enforcing max_wall_s stops cleanly once elapsed time reaches the wall-time cap.
    ticks = iter([0.0, 0.5, 0.6, 0.7, 0.8, 1.0, 2.5, 3.0, 4.0])
    monkeypatch.setattr("kestrel.synthetic.builder.time.monotonic", lambda: next(ticks, 10.0))
    rec_wall = build_synthetic_fixtures(
        spec_path,
        generator_ref=GEN_PAID_MOCK,
        checker_ref=CHK_OFFLINE,
        out_dir=tmp_path / "wall_capped",
        allow_paid_api=True,
        max_usd=10.0,
        max_wall_s=2.0,
    )
    assert rec_wall.budget.stop_reason == "max_wall_s"
    assert rec_wall.counts.passed == 1
    assert rec_wall.counts.not_generated == 3


def test_synthetic_review_spotcheck_lock_and_offline_replay(tmp_path: Path):
    spec_path = tmp_path / "spec.yaml"
    _write_spec(spec_path, _default_cases())
    build_dir = tmp_path / "build"
    build_synthetic_fixtures(
        spec_path, generator_ref=GEN_OFFLINE, checker_ref=CHK_OFFLINE, out_dir=build_dir
    )
    build_json = build_dir / "build.json"
    runs_dir = tmp_path / "reviews_store"
    runs_dir.mkdir()

    # Export surviving fixtures into kestrel review.
    reviews = Reviews(RunStore(runs_dir))
    export_id, zip_bytes = reviews.export_synthetic(build_json)
    manifest = reviews.manifest(export_id)
    assert len(manifest["items"]) == 3
    with ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "review.xlsx" in names
        assert any(name.endswith(".txt") for name in names)

    # Fill review.xlsx: accept 2 items, reject 1 item.
    filled = _fill_review_workbook(
        zip_bytes,
        reviewer="expert:scientist",
        review_date="2026-12-02",
        dispositions_by_source={
            "case-ok-1": "accept",
            "case-ok-2": "accept",
            "case-ok-3": "reject",
        },
        manifest=manifest,
    )
    preview = reviews.preview(filled)
    assert not preview["errors"]
    sub = reviews.confirm(filled, preview["confirmation"])

    # Lock with human review submission: rejected item excluded & counted explicitly.
    locked_recipe_path = tmp_path / "locked" / "synthetic.locked.yaml"
    locked_artifact_path = tmp_path / "locked" / "synthetic.artifact.json"
    _recipe, artifact = lock_synthetic_fixtures(
        build_json,
        out_recipe=locked_recipe_path,
        out_artifact=locked_artifact_path,
        review_submission=sub["submission_id"],
        runs_dir=runs_dir,
        require_review=True,
    )
    assert len(artifact.tasks) == 2
    assert artifact.sources[0].provenance == DataProvenance.GENERATED
    assert artifact.sources[0].expert_reviewed is True
    audit = artifact.extra["synthetic_audit"]
    assert audit["counts"]["passed"] == 3
    assert audit["counts"]["review_excluded"] == 1
    assert audit["counts"]["locked"] == 2
    assert audit["all_locked_items_expert_accepted"] is True

    # Offline model-free recipe replay reproduces byte-identical task digest.
    replayed = replay_recipe(load_recipe(locked_recipe_path), offline=True).artifact
    assert artifact_task_digest(replayed) == artifact_task_digest(artifact)

    # Locking without review leaves expert_reviewed=False and blocks execution until approved.
    unrev_recipe = tmp_path / "unrev" / "locked.yaml"
    unrev_art_path = tmp_path / "unrev" / "artifact.json"
    _, unrev_art = lock_synthetic_fixtures(
        build_json, out_recipe=unrev_recipe, out_artifact=unrev_art_path
    )
    assert unrev_art.sources[0].expert_reviewed is False
    assert unrev_art.review is not None
    assert unrev_art.review.status == ReviewStatus.NEEDS_REVIEW
    ok, _ = review_gate(unrev_art)
    assert not ok
    approved_art = approve(unrev_art, by="expert:scientist", note="spot-checked")
    ok2, _ = review_gate(approved_art)
    assert ok2

    # Tampering with build.json after export invalidates the synthetic review import preview.
    original_build = build_json.read_text(encoding="utf-8")
    build_json.write_text(original_build + "\n", encoding="utf-8")
    tampered_preview = reviews.preview(filled)
    assert any("no longer readable" in err for err in tampered_preview["errors"])
    assert len(tampered_preview["changed_items"]) == 3


def test_cli_synthetic_build_review_and_lock(tmp_path: Path):
    runner = CliRunner()
    spec_path = tmp_path / "spec.yaml"
    _write_spec(spec_path, _default_cases())
    build_dir = tmp_path / "cli_build"
    runs_dir = tmp_path / "cli_reviews"
    runs_dir.mkdir()
    review_zip = tmp_path / "spotcheck.zip"

    r_build = runner.invoke(
        app,
        [
            "synthetic",
            "build",
            str(spec_path),
            "--generator",
            GEN_OFFLINE,
            "--checker",
            CHK_OFFLINE,
            "--out-dir",
            str(build_dir),
        ],
    )
    assert r_build.exit_code == 0, r_build.output
    build_out = json.loads(r_build.output)
    assert build_out["counts"]["passed"] == 3
    assert build_out["counts"]["dropped_total"] == 2

    r_exp = runner.invoke(
        app,
        [
            "review",
            "export-synthetic",
            str(build_dir / "build.json"),
            "--out",
            str(review_zip),
            "--runs-dir",
            str(runs_dir),
            "--sample-size",
            "2",
            "--seed",
            "42",
        ],
    )
    assert r_exp.exit_code == 0, r_exp.output
    exp_info = json.loads(r_exp.output)
    assert Path(exp_info["path"]).is_file()

    locked_yaml = tmp_path / "locked.yaml"
    artifact_json = tmp_path / "artifact.json"
    r_lock = runner.invoke(
        app,
        [
            "synthetic",
            "lock",
            str(build_dir / "build.json"),
            "--out-recipe",
            str(locked_yaml),
            "--out-artifact",
            str(artifact_json),
        ],
    )
    assert r_lock.exit_code == 0, r_lock.output
    art = EvaluationArtifact.model_validate_json(artifact_json.read_bytes())
    assert len(art.tasks) == 3
    assert art.sources[0].provenance == DataProvenance.GENERATED

    # Verify the three new JSON schemas are exposed via `kestrel schema`.
    for schema_name in ("counterfactual-report", "synthetic-spec", "synthetic-build"):
        r_schema = runner.invoke(app, ["schema", schema_name])
        assert r_schema.exit_code == 0, r_schema.output
        parsed = json.loads(r_schema.output)
        assert "properties" in parsed
