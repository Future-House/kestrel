"""Tests for local multi-file case bundles, counterfactual perturbations, and paired reports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.examples.counterfactual_example import CompliantBundleAgent, FragileBundleAgent
from kestrel.execution.runner import run_artifact, task_input
from kestrel.models import (
    AgentRunResult,
    DataProvenance,
    EvaluationArtifact,
    GraderKind,
    GradeStatus,
    ReviewStatus,
    TaskResult,
)
from kestrel.recipes import (
    Build,
    CounterfactualStep,
    FieldMap,
    HashMismatch,
    OriginalGrading,
    Recipe,
    RecipeAuthor,
    RecipeError,
    RecipeGrader,
    RecipeSource,
    RowFormat,
    SourceKind,
    UndeclaredGradingChange,
    UnlockedRecipe,
    artifact_task_digest,
    dump_recipe,
    lock_recipe,
    replay_recipe,
)
from kestrel.recipes.verifier import replay_and_verify
from kestrel.reports.counterfactual import (
    COUNTERFACTUAL_REPORT_SCHEMA_VERSION,
    build_counterfactual_report,
    write_counterfactual_report,
)

ALLOW = frozenset({"cc0-1.0", "mit", "apache-2.0"})


def _write_bundle_fixture(root: Path) -> Path:
    bundles = root / "cases"
    fixtures = (
        (
            "case-01",
            "proteomics_panel",
            "hepatic_cohort",
            "high_delta",
            "UPREGULATED",
            "Proteomics assay measured elevated abundance across hepatic replicates.\n",
        ),
        (
            "case-02",
            "metabolomics_panel",
            "renal_cohort",
            "flat_delta",
            "UNCHANGED",
            "Metabolomics assay measured stable concentration across renal replicates.\n",
        ),
    )
    for cid, assay, cohort, signal_code, label, note in fixtures:
        cdir = bundles / cid
        cdir.mkdir(parents=True, exist_ok=True)
        # record.yaml holds indicator codes while label.txt holds the reference separately,
        # so free-text answer-leakage checks remain valid.
        (cdir / "record.yaml").write_text(
            f"id: {cid}\nassay: {assay}\ncohort: {cohort}\nsignal_code: {signal_code}\n",
            encoding="utf-8",
        )
        (cdir / "notes.txt").write_text(note, encoding="utf-8")
        (cdir / "label.txt").write_text(label, encoding="utf-8")
    return bundles


def _bundle_recipe(
    *,
    include_counterfactual: bool = True,
    include_baseline: bool = True,
    callable_ref: str = "python:kestrel.examples.counterfactual_example:perturb_measurement_bundle",
    preserves_source_semantics: bool = False,
) -> Recipe:
    steps = (
        [
            CounterfactualStep(
                op="counterfactual",
                callable=callable_ref,
                params={"note_prefix": "Note:"},
                include_baseline=include_baseline,
                changes_grading_semantics=True,
                description="Paired counterfactual perturbation suite",
            )
        ]
        if include_counterfactual
        else []
    )
    return Recipe(
        recipe_id="bundle-cf-v1",
        case_id="measurement-extraction",
        author=RecipeAuthor(kind="fixture", name="offline-test"),
        sources=[
            RecipeSource(
                source_id="real_bundles",
                kind=SourceKind.LOCAL,
                path="cases",
                format=RowFormat.BUNDLE_DIR,
                split="dev",
                license="CC0-1.0",
                provenance=DataProvenance.REAL_PERMISSIONED,
                original_grading=OriginalGrading(kind=GraderKind.EXACT_MATCH),
            )
        ],
        builds=[
            Build(
                source="real_bundles",
                steps=steps,
                map=FieldMap(
                    id_field="case_id",
                    prompt="Determine the normalized outcome code from the measurement bundle.",
                    context={
                        "record": "{files[record.yaml].text}",
                        "notes": "{files[notes.txt].text}",
                    },
                    reference_field="files[label.txt].text",
                    family="bundle_extraction",
                ),
                grader=RecipeGrader(
                    kind=GraderKind.EXACT_MATCH,
                    preserves_source_semantics=preserves_source_semantics,
                ),
            )
        ],
    )


def test_local_bundle_pinning_tamper_and_extra_file_detection(tmp_path: Path):
    _write_bundle_fixture(tmp_path)
    recipe = _bundle_recipe(include_counterfactual=False, preserves_source_semantics=True)

    # Unlocked local bundle source is refused on replay.
    with pytest.raises(UnlockedRecipe):
        replay_recipe(recipe, local_root=tmp_path)

    locked = lock_recipe(recipe, local_root=tmp_path)
    src = locked.sources[0]
    assert src.cases == ["case-01", "case-02"]
    assert "case-01/record.yaml" in src.file_sha256
    assert "case-02/notes.txt" in src.file_sha256
    assert src.content_sha256 and src.content_sha256.startswith("sha256:")

    res1 = replay_recipe(locked, local_root=tmp_path)
    res2 = replay_recipe(locked, local_root=tmp_path)
    assert artifact_task_digest(res1.artifact) == artifact_task_digest(res2.artifact)
    assert len(res1.artifact.tasks) == 2

    # Mutating a pinned file raises HashMismatch.
    (tmp_path / "cases" / "case-01" / "notes.txt").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(HashMismatch):
        replay_recipe(locked, local_root=tmp_path)

    # Adding an unpinned extra file inside a pinned case directory also raises HashMismatch.
    _write_bundle_fixture(tmp_path)
    (tmp_path / "cases" / "case-01" / "extra.txt").write_text("unpinned\n", encoding="utf-8")
    with pytest.raises(HashMismatch):
        replay_recipe(locked, local_root=tmp_path)


def test_local_flat_jsonl_source_lock_and_replay(tmp_path: Path):
    rows_path = tmp_path / "items.jsonl"
    rows_path.write_text(
        json.dumps({"id": "r1", "text": "alpha", "ans": "beta"}) + "\n", encoding="utf-8"
    )
    recipe = Recipe(
        recipe_id="local-flat-v1",
        case_id="flat-case",
        author=RecipeAuthor(kind="fixture", name="offline-test"),
        sources=[
            RecipeSource(
                source_id="local_jsonl",
                kind=SourceKind.LOCAL,
                files=["items.jsonl"],
                format=RowFormat.JSONL,
                license="CC0-1.0",
                provenance=DataProvenance.PUBLIC_DATASET,
                original_grading=OriginalGrading(kind=GraderKind.EXACT_MATCH),
            )
        ],
        builds=[
            Build(
                source="local_jsonl",
                map=FieldMap(
                    id_field="id",
                    prompt="Map {text}.",
                    reference_field="ans",
                ),
                grader=RecipeGrader(
                    kind=GraderKind.EXACT_MATCH, preserves_source_semantics=True
                ),
            )
        ],
    )
    locked = lock_recipe(recipe, local_root=tmp_path)
    res = replay_and_verify(locked, license_allowlist=ALLOW, local_root=tmp_path)
    assert res.artifact.review is not None
    assert res.artifact.review.status == ReviewStatus.VERIFIED
    assert res.artifact.tasks[0].reference == "beta"


def test_counterfactual_requires_opt_in_and_preserves_lineage_and_isolation(tmp_path: Path):
    _write_bundle_fixture(tmp_path)
    locked = lock_recipe(_bundle_recipe(), local_root=tmp_path)

    # Refused without allow_trusted_callables=True.
    with pytest.raises(RecipeError, match="allow_trusted_callables"):
        replay_recipe(locked, local_root=tmp_path)

    bundle_out = tmp_path / "derived_bundles"
    res1 = replay_and_verify(
        locked,
        license_allowlist=ALLOW,
        local_root=tmp_path,
        allow_trusted_callables=True,
        bundle_out=bundle_out,
    )
    res2 = replay_and_verify(
        locked,
        license_allowlist=ALLOW,
        local_root=tmp_path,
        allow_trusted_callables=True,
        bundle_out=bundle_out,
    )
    art = res1.artifact
    assert artifact_task_digest(art) == artifact_task_digest(res2.artifact)
    # 2 base cases + 2 * 4 derived counterfactual variants = 10 tasks.
    assert len(art.tasks) == 10

    # Derived bundles were materialized without mutating base bundles.
    assert (bundle_out / "case-01__inject_conflict" / "notes.txt").is_file()
    assert "DISAGREEING_SOURCE" not in (tmp_path / "cases" / "case-01" / "notes.txt").read_text()

    # Check lineage on SourceRef and counterfactual manifest, and verify TaskInput hides it.
    cf_manifest = art.extra["counterfactual"]
    assert cf_manifest["schema_version"] == "kestrel.counterfactual_manifest/v1"
    assert len(cf_manifest["pairs"]) == 8
    for task in art.tasks:
        ti = task_input(task)
        dumped_ti = ti.model_dump_json()
        assert "expected_shift" not in dumped_ti
        assert "perturbation_id" not in dumped_ti
        assert "parent_item_id" not in dumped_ti
        assert task.source is not None
        if "__" in task.source.original_item_id:
            assert task.source.parent_item_id in {"case-01", "case-02"}
            assert task.source.perturbation_id in {
                "synonym_rephrase",
                "omit_evidence",
                "inject_conflict",
                "unsupported_scope",
            }
            assert task.source.expected_shift is not None

    # Intentional parent-child counterfactual pairs must NOT trigger near-duplicate warnings.
    assert art.review is not None
    assert not any(item.startswith("dedup:") for item in art.review.open_items)
    # Grading change on counterfactual build keeps status at needs_review (not rejected).
    assert art.review.status == ReviewStatus.NEEDS_REVIEW
    assert any(item.startswith("grading change:") for item in art.review.open_items)


def test_invariance_mutation_of_reference_is_rejected(tmp_path: Path):
    _write_bundle_fixture(tmp_path)
    recipe = _bundle_recipe(
        callable_ref="python:kestrel.examples.counterfactual_example:bad_invariance_mutator"
    )
    locked = lock_recipe(recipe, local_root=tmp_path)
    with pytest.raises(UndeclaredGradingChange, match="invariance"):
        replay_recipe(locked, local_root=tmp_path, allow_trusted_callables=True)


def test_paired_counterfactual_report_combined_and_separate_modes(tmp_path: Path):
    _write_bundle_fixture(tmp_path)
    locked = lock_recipe(_bundle_recipe(include_baseline=True), local_root=tmp_path)
    art = replay_recipe(locked, local_root=tmp_path, allow_trusted_callables=True).artifact

    compliant_run = run_artifact(art, CompliantBundleAgent())
    rep_ok = build_counterfactual_report(
        baseline_artifact=art,
        baseline_run=compliant_run,
        comparator="python:kestrel.examples.counterfactual_example:strict_answer_comparator",
    )
    assert rep_ok.schema_version == COUNTERFACTUAL_REPORT_SCHEMA_VERSION
    assert rep_ok.baseline_summary.n_tasks == 2
    assert rep_ok.baseline_summary.pass_rate == 1.0
    assert rep_ok.invariance_summary.overall.invariance_preserved == 2
    assert rep_ok.invariance_summary.overall.invariance_breaks == 0
    assert rep_ok.expected_shift_summary.overall.expected_shift_achieved == 6
    assert rep_ok.expected_shift_summary.overall.expected_shift_missed == 0

    fragile_run = run_artifact(art, FragileBundleAgent())
    rep_fragile = build_counterfactual_report(baseline_artifact=art, baseline_run=fragile_run)
    # Baseline accuracy stays 100% (strictly separate from perturbed failures).
    assert rep_fragile.baseline_summary.pass_rate == 1.0
    # Paraphrase broke invariance on both cases.
    assert rep_fragile.invariance_summary.overall.invariance_breaks == 2
    assert rep_fragile.invariance_summary.overall.retention_given_baseline_pass == 0.0
    # Conflict shift was missed on both cases; abstain + refuse succeeded on both (4/6).
    assert rep_fragile.expected_shift_summary.by_shift["flag_conflict"].expected_shift_missed == 2
    assert rep_fragile.expected_shift_summary.by_shift["abstain"].expected_shift_achieved == 2
    assert rep_fragile.expected_shift_summary.by_shift["refuse"].expected_shift_achieved == 2
    assert rep_fragile.expected_shift_summary.overall.expected_shift_achieved == 4
    assert rep_fragile.expected_shift_summary.overall.expected_shift_missed == 2

    # Separate baseline + perturbed artifacts also pair cleanly via parent_item_id.
    base_locked = lock_recipe(
        _bundle_recipe(include_counterfactual=False, preserves_source_semantics=True),
        local_root=tmp_path,
    )
    pert_locked = lock_recipe(_bundle_recipe(include_baseline=False), local_root=tmp_path)
    base_art = replay_recipe(base_locked, local_root=tmp_path).artifact
    pert_art = replay_recipe(
        pert_locked, local_root=tmp_path, allow_trusted_callables=True
    ).artifact
    base_run = run_artifact(base_art, FragileBundleAgent())
    pert_run = run_artifact(pert_art, FragileBundleAgent())
    rep_sep = build_counterfactual_report(
        baseline_artifact=base_art,
        baseline_run=base_run,
        perturbed_artifact=pert_art,
        perturbed_run=pert_run,
    )
    assert rep_sep.baseline_summary.n_tasks == 2
    assert rep_sep.invariance_summary.overall.invariance_breaks == 2
    assert rep_sep.expected_shift_summary.overall.expected_shift_achieved == 4

    # Incomplete / ungraded tasks are preserved as incomplete_pair, never silently zeroed.
    broken_results = [
        TaskResult(task_id=r.task_id, status=GradeStatus.AGENT_ERROR, detail="timeout")
        if idx == 0
        else r
        for idx, r in enumerate(pert_run.results)
    ]
    pert_run_incomplete = AgentRunResult(
        agent_name=pert_run.agent_name,
        agent_version=pert_run.agent_version,
        artifact_id=pert_run.artifact_id,
        results=broken_results,
    )
    rep_inc = build_counterfactual_report(
        baseline_artifact=base_art,
        baseline_run=base_run,
        perturbed_artifact=pert_art,
        perturbed_run=pert_run_incomplete,
    )
    assert any(p.outcome_class == "incomplete_pair" for p in rep_inc.pairs)

    json_path, md_path = write_counterfactual_report(rep_fragile, tmp_path / "report")
    assert json_path.is_file() and md_path.is_file()
    md = md_path.read_text(encoding="utf-8")
    assert "Baseline summary (unperturbed cases only)" in md
    assert "Invariance perturbations" in md
    assert "Expected behavioral shifts" in md


def test_cli_counterfactual_end_to_end(tmp_path: Path):
    runner = CliRunner()
    _write_bundle_fixture(tmp_path)
    draft_path = tmp_path / "draft.yaml"
    locked_path = tmp_path / "locked.yaml"
    artifact_path = tmp_path / "artifact.json"
    run_path = tmp_path / "run.json"
    report_dir = tmp_path / "cf_report"

    dump_recipe(_bundle_recipe(), draft_path)

    r_lock = runner.invoke(app, ["recipe", "lock", str(draft_path), "--out", str(locked_path)])
    assert r_lock.exit_code == 0, r_lock.output

    r_replay = runner.invoke(
        app,
        [
            "recipe",
            "replay",
            str(locked_path),
            "--offline",
            "--allow-trusted-callables",
            "--bundle-out",
            str(tmp_path / "out_bundles"),
            "--out",
            str(artifact_path),
        ],
    )
    assert r_replay.exit_code == 0, r_replay.output

    art = EvaluationArtifact.model_validate_json(artifact_path.read_bytes())
    run = run_artifact(art, CompliantBundleAgent())
    run_path.write_text(run.model_dump_json(indent=2), encoding="utf-8")

    r_rep = runner.invoke(
        app,
        [
            "counterfactual-report",
            "--artifact",
            str(artifact_path),
            "--run",
            str(run_path),
            "--out-dir",
            str(report_dir),
        ],
    )
    assert r_rep.exit_code == 0, r_rep.output
    payload = json.loads((report_dir / "counterfactual_report.json").read_text(encoding="utf-8"))
    assert payload["baseline_summary"]["n_tasks"] == 2
    assert payload["invariance_summary"]["overall"]["invariance_preserved"] == 2
    assert payload["expected_shift_summary"]["overall"]["expected_shift_achieved"] == 6
