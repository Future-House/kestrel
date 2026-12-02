"""Recipes, replay, verifier, and review gate (M3.2/M3.4). Offline: the recorded-HF fixture
(``tests/fixtures/hf_recorded``, synthetic) stands in for the Hub."""

from __future__ import annotations

import json
import platform
import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.metrics import MetricContext, compute_metrics
from kestrel.metrics.builtin import RecipeReplayReproducible
from kestrel.models import DesignOutcome, DesignStatus, MetricStatus, ReviewStatus
from kestrel.recipes import (
    HashMismatch,
    PerturbStep,
    PythonStep,
    RecipeError,
    SourceNotCached,
    UndeclaredGradingChange,
    UnlockedRecipe,
    UnpinnedSourceError,
    artifact_task_digest,
    code_sha256,
    dump_recipe,
    load_recipe,
    lock_recipe,
    replay_recipe,
)
from kestrel.recipes.hf_client import RecordedHFClient, host_allowed
from kestrel.recipes.verifier import (
    ReviewGateError,
    approve,
    check_replay,
    reject,
    replay_and_verify,
    review_gate,
    write_artifact,
)
from kestrel.sandbox import NullSandbox, SandboxUnavailable

FIX = Path(__file__).parent / "fixtures"
HF = FIX / "hf_recorded"
RECIPE = FIX / "recipes" / "tiny_yesno.recipe.yaml"
ALLOW = frozenset({"CC0-1.0", "CC-BY-4.0", "MIT", "Apache-2.0"})
HAS_SEATBELT = platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").exists()
NC_SHA = "7aef3b3bbb983540ca990341508c29b97c21a95e"


@pytest.fixture
def cache(tmp_path):
    """A source cache filled from the recorded fixture (the only 'fetch' in tests)."""
    c = tmp_path / "cache"
    lock_recipe(load_recipe(RECIPE), cache_dir=c, client=RecordedHFClient(HF), offline=False)
    return c


def _recipe(**updates):
    r = load_recipe(RECIPE)
    return r.model_copy(update=updates) if updates else r


def _with_build(r, **build_updates):
    b = r.builds[0].model_copy(update=build_updates)
    return r.model_copy(update={"builds": [b]})


def _with_source(r, **src_updates):
    s = r.sources[0].model_copy(update=src_updates)
    return r.model_copy(update={"sources": [s]})


# ---------------------------------------------------------------- replay


def test_starter_recipe_quickstart(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        return result.output

    run("recipe", "starter")
    starter = Path("starter.yaml")
    edited = starter.read_bytes() + b"\n# Local edit\n"
    starter.write_bytes(edited)
    result = runner.invoke(app, ["recipe", "starter"])
    assert result.exit_code != 0
    assert "already exists" in result.output
    assert starter.read_bytes() == edited

    run("recipe", "lock", "starter.yaml", "--offline", "--out", "locked.yaml")
    run("recipe", "replay", "locked.yaml", "--offline", "--out", "artifact.json")
    review = run("review", "show", "artifact.json")
    assert "status: verified" in review
    assert "runnable: yes" in review

    run("run-agent", "--artifact", "artifact.json", "--agent", "toy", "--out", "result.json")
    result_json = json.loads(Path("result.json").read_bytes())
    assert result_json["status"] == "complete"
    (grade,) = result_json["results"]
    assert grade["response"]["answer"] == "contradicted"
    assert grade["status"] == "graded"
    assert grade["score"] == 1.0
    assert grade["passed"] is True


def test_replay_twice_is_byte_identical(cache, tmp_path):
    a = replay_recipe(load_recipe(RECIPE), cache_dir=cache, offline=True)
    b = replay_recipe(load_recipe(RECIPE), cache_dir=cache, offline=True)
    assert a.artifact.model_dump_json() == b.artifact.model_dump_json()
    art = a.artifact
    assert len(art.tasks) == 9
    assert sorted(t.reference for t in art.tasks) == ["maybe"] * 3 + ["no"] * 3 + ["yes"] * 3
    assert art.recipe.sha256 == load_recipe(RECIPE).recipe_sha256()
    src = art.sources[0]
    assert src.kind == "hf" and re.fullmatch(r"[0-9a-f]{40}", src.revision)
    assert src.content_sha256 == load_recipe(RECIPE).sources[0].content_sha256
    assert all(t.grader.preserves_source_semantics for t in art.tasks)
    reasons = {e["reason"] for e in art.selection.excluded}
    assert "filter[0]: label must be one of yes/no/maybe" in reasons and "not sampled" in reasons
    assert art.generation.models == []  # replay calls no model
    # CLI round trip produces the same tasks
    out1, out2 = tmp_path / "a1.json", tmp_path / "a2.json"
    for out in (out1, out2):
        r = CliRunner().invoke(
            app,
            [
                "recipe",
                "replay",
                str(RECIPE),
                "--out",
                str(out),
                "--cache",
                str(cache),
                "--offline",
            ],
        )
        assert r.exit_code == 0, r.output
    assert out1.read_bytes() == out2.read_bytes()
    assert "review: verified" in r.output


def test_unpinned_revision_refuses_before_fetching(tmp_path):
    client = RecordedHFClient(HF)
    r = _with_source(_recipe(), revision="main")
    with pytest.raises(UnpinnedSourceError):
        replay_recipe(r, cache_dir=tmp_path, client=client, offline=False)
    with pytest.raises(UnpinnedSourceError):
        lock_recipe(r, cache_dir=tmp_path, client=client, offline=False)
    assert client.calls == []


def test_offline_without_cache_fails_loudly(tmp_path):
    with pytest.raises(SourceNotCached):
        replay_recipe(_recipe(), cache_dir=tmp_path / "empty", offline=True)


def test_tampered_cache_and_unlocked_recipe(cache):
    f = next(cache.rglob("train.jsonl"))
    f.write_text(f.read_text().replace('"yes"', '"no"', 1))
    with pytest.raises(HashMismatch):
        replay_recipe(_recipe(), cache_dir=cache, offline=True)
    unlocked = _with_source(_recipe(), file_sha256={}, content_sha256=None)
    with pytest.raises(UnlockedRecipe):
        replay_recipe(unlocked, cache_dir=cache, offline=True)


def test_yaml_one_point_one_booleans_are_not_coerced():
    r = load_recipe(RECIPE)
    assert r.builds[0].map.options == ["yes", "no", "maybe"]
    assert r.builds[0].steps[0].where[0].in_ == ["yes", "no", "maybe"]


def test_perturbation_must_declare_its_semantic_effect(cache):
    r = _recipe()
    bad = _with_build(
        r,
        steps=[
            *r.builds[0].steps,
            PerturbStep(
                op="perturb",
                name="drop_field",
                params={"field": "context"},
                changes_grading_semantics=False,
            ),
        ],
    )
    with pytest.raises(UndeclaredGradingChange):
        replay_recipe(bad, cache_dir=cache, offline=True)


def test_python_step_never_runs_without_sandbox(cache):
    code = "open(OUTPUT_DIR + '/rows.jsonl', 'w').write(open(INPUT_DIR + '/rows.jsonl').read())\n"
    r = _with_build(
        _recipe(),
        steps=[PythonStep(op="python", code=code, code_sha256=code_sha256(code))],
    )
    with pytest.raises(SandboxUnavailable):
        replay_recipe(r, cache_dir=cache, offline=True, sandbox=NullSandbox())


def test_python_step_code_hash_is_checked():
    with pytest.raises(ValueError, match="code_sha256"):
        PythonStep(op="python", code="print(1)", code_sha256="sha256:" + "0" * 64)


@pytest.mark.skipif(not HAS_SEATBELT, reason="needs macOS sandbox-exec")
def test_python_step_in_sandbox_and_undeclared_label_rewrite(cache):
    from kestrel.sandbox import SeatbeltSandbox

    upper = (
        "import json\n"
        "rows = [json.loads(l) for l in open(INPUT_DIR + '/rows.jsonl')]\n"
        "with open(OUTPUT_DIR + '/rows.jsonl', 'w') as f:\n"
        "    for r in rows:\n"
        "        r['question'] = r['question'].upper()\n"
        "        f.write(json.dumps(r) + '\\n')\n"
    )
    r = _with_build(
        _recipe(),
        steps=[PythonStep(op="python", code=upper, code_sha256=code_sha256(upper))],
    )
    res = replay_recipe(r, cache_dir=cache, offline=True, sandbox=SeatbeltSandbox())
    questions = [t.prompt.split("Question: ", 1)[1] for t in res.artifact.tasks]
    assert all(q == q.upper() for q in questions)
    assert res.report.sandbox_backends == ["seatbelt"]
    flip = upper.replace(
        "r['question'].upper()", "r['question']\n        r['final_decision'] = 'yes'"
    )
    r = _with_build(
        _recipe(), steps=[PythonStep(op="python", code=flip, code_sha256=code_sha256(flip))]
    )
    with pytest.raises(UndeclaredGradingChange):
        replay_recipe(r, cache_dir=cache, offline=True, sandbox=SeatbeltSandbox())
    net = "import socket; socket.create_connection(('huggingface.co', 443), timeout=2)\n"
    r = _with_build(
        _recipe(), steps=[PythonStep(op="python", code=net, code_sha256=code_sha256(net))]
    )
    with pytest.raises(RecipeError, match="sandbox"):
        replay_recipe(r, cache_dir=cache, offline=True, sandbox=SeatbeltSandbox())


# ---------------------------------------------------------------- verifier + review gate


def test_verifier_verified_for_allowlisted_preserved_recipe(cache):
    art = replay_and_verify(load_recipe(RECIPE), license_allowlist=ALLOW, cache_dir=cache).artifact
    assert art.review.status == ReviewStatus.VERIFIED
    assert art.review.failed_checks == [] and art.review.open_items == []
    assert review_gate(art) == (True, "verified: no open review items")


def _nc_recipe(cache):
    client = RecordedHFClient(HF)
    r = _with_source(
        _recipe(),
        repo_id="kestrel-fixtures/tiny-nc-qa",
        revision=NC_SHA,
        license="cc-by-nc-4.0",
        file_sha256={},
        content_sha256=None,
    )
    r = r.model_copy(update={"selection": r.selection.model_copy(update={"size": 6})})
    return lock_recipe(r, cache_dir=cache, client=client, offline=False)


def test_license_off_allowlist_needs_review_then_approval(cache):
    art = replay_and_verify(_nc_recipe(cache), license_allowlist=ALLOW, cache_dir=cache).artifact
    assert art.review.status == ReviewStatus.NEEDS_REVIEW
    assert any("cc-by-nc-4.0" in x for x in art.review.open_items)
    assert review_gate(art)[0] is False
    with pytest.raises(ReviewGateError, match="expert:"):
        approve(art, "kestrel")  # never an automated approval
    ok = approve(art, "expert:alice", "NC is fine for internal evaluation")
    assert ok.review.status == ReviewStatus.APPROVED
    assert ok.review.decisions[-1].actor == "expert:alice"
    assert review_gate(ok) == (True, "approved by expert:alice")
    # Editing tasks after approval invalidates it.
    tampered = ok.model_copy(update={"tasks": ok.tasks[:-1]})
    assert review_gate(tampered)[0] is False
    # Hand-setting status without a decision does not pass the gate.
    forged = art.model_copy(
        update={"review": art.review.model_copy(update={"status": ReviewStatus.APPROVED})}
    )
    assert review_gate(forged)[0] is False
    rej = reject(art, "expert:bob", "license unsuitable")
    assert rej.review.status == ReviewStatus.REJECTED and review_gate(rej)[0] is False
    with pytest.raises(ReviewGateError):
        approve(rej, "expert:alice")


def test_grading_change_is_gated_or_rejected(cache):
    drop = PerturbStep(
        op="perturb",
        name="drop_field",
        params={"field": "context"},
        changes_grading_semantics=True,
    )
    r = _recipe()
    declared = _with_build(
        r,
        steps=[*r.builds[0].steps, drop],
        grader=r.builds[0].grader.model_copy(update={"preserves_source_semantics": False}),
    )
    art = replay_and_verify(declared, license_allowlist=ALLOW, cache_dir=cache).artifact
    assert art.review.status == ReviewStatus.NEEDS_REVIEW
    assert any(x.startswith("grading change") for x in art.review.open_items)
    assert all(t.source.transformations[-1].changes_grading_semantics for t in art.tasks)

    claims_preserved = _with_build(r, steps=[*r.builds[0].steps, drop])
    art = replay_and_verify(claims_preserved, license_allowlist=ALLOW, cache_dir=cache).artifact
    assert art.review.status == ReviewStatus.REJECTED
    with pytest.raises(ReviewGateError):
        approve(art, "expert:alice")

    other_grader = _with_build(
        r, grader=r.builds[0].grader.model_copy(update={"kind": "multiple_choice"})
    )
    art = replay_and_verify(other_grader, license_allowlist=ALLOW, cache_dir=cache).artifact
    assert any("undeclared grading change" in x for x in art.review.failed_checks)


def test_generated_source_and_row_loss_need_review(cache):
    r = _recipe()
    gen = r.model_copy(
        update={
            "sources": [
                r.sources[0].model_copy(
                    update={
                        "kind": "inline",
                        "repo_id": None,
                        "revision": None,
                        "files": [],
                        "format": None,
                        "file_sha256": {},
                        "content_sha256": None,
                        "provenance": "generated",
                        "generator": {"model": "model-x", "prompt_id": "p1"},
                        "rows": [
                            {
                                "pubid": i,
                                "question": f"Generated question {i} about Z{i}?",
                                "context": {"contexts": [f"passage {i}"]},
                                "final_decision": "yes",
                            }
                            for i in range(4)
                        ],
                    }
                )
            ],
            "selection": r.selection.model_copy(update={"size": None, "stratify_by": None}),
        }
    )
    art = replay_and_verify(gen, license_allowlist=ALLOW, cache_dir=cache).artifact
    assert any(x.startswith("generated") for x in art.review.open_items)
    assert art.sources[0].expert_reviewed is False

    strict = _with_build(
        r,
        steps=[
            r.builds[0]
            .steps[0]
            .model_copy(
                update={
                    "where": [r.builds[0].steps[0].where[0].model_copy(update={"in_": ["yes"]})]
                }
            )
        ],
    )
    art = replay_and_verify(strict, license_allowlist=ALLOW, cache_dir=cache).artifact
    assert any(x.startswith("rows:") for x in art.review.open_items)


def test_recipe_hash_mismatch_is_rejected(cache):
    res = replay_and_verify(load_recipe(RECIPE), license_allowlist=ALLOW, cache_dir=cache)
    from kestrel.recipes.verifier import verify_replay

    other = _recipe(title="edited after replay")
    rv = verify_replay(res.artifact, other, res.report, license_allowlist=ALLOW)
    assert rv.status == ReviewStatus.REJECTED
    assert any(x.startswith("recipe:") for x in rv.failed_checks)


# ---------------------------------------------------------------- metric


def test_recipe_replay_metric(cache, tmp_path):
    recipe_path = tmp_path / "r.yaml"
    shutil.copy(RECIPE, recipe_path)
    art = replay_recipe(
        load_recipe(recipe_path), cache_dir=cache, offline=True, recipe_uri=str(recipe_path)
    ).artifact
    from kestrel.benchmarks import load_suite

    req = load_suite(FIX / "recipe_suite").cases[0]
    out = DesignOutcome(designer="x", case_id=req.case_id, status=DesignStatus.SUPPORTED)
    m = RecipeReplayReproducible()

    def value(a, rr):
        return compute_metrics(
            MetricContext(request=req, outcome=out, artifact=a, recipe_replay=rr), [m]
        )[0]

    r = value(art, check_replay(art, cache_dir=cache))
    assert r.status == MetricStatus.COMPUTED and r.value == 1.0
    assert value(art, None).status == MetricStatus.NOT_APPLICABLE
    no_recipe = art.model_copy(update={"recipe": None})
    assert value(no_recipe, check_replay(no_recipe, cache_dir=cache)).status == (
        MetricStatus.NOT_APPLICABLE
    )
    edited = art.model_copy(update={"tasks": art.tasks[:-1]})
    assert value(edited, check_replay(edited, cache_dir=cache)).value == 0.0
    assert value(art, check_replay(art, cache_dir=tmp_path / "nocache")).status == (
        MetricStatus.ERROR
    )
    f = next(cache.rglob("train.jsonl"))
    f.write_text(f.read_text() + "\n")
    assert value(art, check_replay(art, cache_dir=cache)).value == 0.0


# ---------------------------------------------------------------- bench gate + CLI


def _import_dir(tmp_path, art, recipe_path):
    d = tmp_path / "imports" / "recipe" / art.case_id
    d.mkdir(parents=True)
    write_artifact(art, d / "artifact.json")
    return tmp_path / "imports"


def test_bench_blocks_unapproved_and_runs_approved(cache, tmp_path):
    from kestrel.bench import run_bench

    recipe_path = tmp_path / "nc.recipe.yaml"
    dump_recipe(_nc_recipe(cache), recipe_path)
    res = replay_and_verify(
        load_recipe(recipe_path),
        license_allowlist=ALLOW,
        cache_dir=cache,
        recipe_uri=str(recipe_path),
    )
    imports = _import_dir(tmp_path, res.artifact, recipe_path)
    art_file = imports / "recipe" / res.artifact.case_id / "artifact.json"

    run = run_bench(
        FIX / "recipe_suite",
        runs_dir=tmp_path / "runs",
        run_id="gated",
        imports_dir=imports,
        hf_cache_dir=cache,
    )
    data = json.loads((run / "run.json").read_text())
    (o,) = data["outcomes"]
    assert o["status"] == "supported" and "review gate" in o["reason"]
    assert not (run / "agent_runs").exists()
    assert any(c["id"] == "review-gate" for c in data["caveats"])
    ms = {m["metric_id"]: m for m in data["metrics"]["fixture-yesno-qa"]["recipe-import"]}
    assert ms["repro.recipe_replay_reproducible"]["value"] == 1.0
    assert ms["exec.reference_run_graded_rate"]["status"] == "not_applicable"
    r = CliRunner().invoke(app, ["run-agent", "--artifact", str(art_file)])
    assert r.exit_code == 1 and "Refusing" in r.output

    r = CliRunner().invoke(app, ["review", "approve", str(art_file), "--by", "kestrel-bot"])
    assert r.exit_code == 1
    r = CliRunner().invoke(
        app, ["review", "approve", str(art_file), "--by", "expert:alice", "--note", "fixture"]
    )
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(app, ["review", "show", str(art_file)])
    assert "runnable: yes" in r.output and "approve_review by expert:alice" in r.output

    run = run_bench(
        FIX / "recipe_suite",
        runs_dir=tmp_path / "runs",
        run_id="approved",
        imports_dir=imports,
        hf_cache_dir=cache,
    )
    data = json.loads((run / "run.json").read_text())
    assert data["outcomes"][0]["reason"] == ""
    assert (run / "agent_runs" / "fixture-yesno-qa" / "recipe-import" / "reference.json").exists()


def test_cli_schema_inspect_and_lock(tmp_path, cache):
    r = CliRunner().invoke(app, ["schema", "recipe"])
    assert r.exit_code == 0 and "recipe_id" in r.output
    r = CliRunner().invoke(app, ["inspect", str(RECIPE)])
    assert r.exit_code == 0 and "tiny-yesno-v1" in r.output
    unlocked = tmp_path / "u.yaml"
    dump_recipe(_with_source(_recipe(), file_sha256={}, content_sha256=None), unlocked)
    r = CliRunner().invoke(
        app,
        [
            "recipe",
            "lock",
            str(unlocked),
            "--out",
            str(tmp_path / "l.yaml"),
            "--hf-fixture",
            str(HF),
            "--cache",
            str(tmp_path / "c"),
        ],
    )
    assert r.exit_code == 0, r.output
    assert load_recipe(tmp_path / "l.yaml").recipe_sha256() == load_recipe(RECIPE).recipe_sha256()


# ---------------------------------------------------------------- HF safety


def test_no_remote_code_paths_in_source():
    src = Path(__file__).parents[1] / "src" / "kestrel"
    for p in src.rglob("*.py"):
        text = p.read_text()
        assert not re.search(r"trust_remote_code\s*=\s*True", text), p
        assert not re.search(r"^\s*(import datasets|from datasets import)", text, re.M), p
        assert "load_dataset(" not in text, p


def test_hf_loader_refuses_remote_code_and_unpinned(tmp_path):
    from kestrel.datasets.hf import load_hf_pool
    from kestrel.recipes import RowFormat

    kw = dict(
        path="data/train.jsonl",
        fmt=RowFormat.JSONL,
        to_item=lambda r, i: None,
        client=RecordedHFClient(HF),
        cache_dir=tmp_path,
    )
    with pytest.raises(ValueError, match="trust_remote_code"):
        load_hf_pool(
            "kestrel-fixtures/tiny-yesno-qa",
            revision="415e090e1e6d924158a1c2c3e6e15cf38ee7eb13",
            trust_remote_code=True,
            **kw,
        )
    with pytest.raises(UnpinnedSourceError):
        load_hf_pool("kestrel-fixtures/tiny-yesno-qa", revision="main", **kw)
    pool = load_hf_pool(
        "kestrel-fixtures/tiny-yesno-qa", revision="415e090e1e6d924158a1c2c3e6e15cf38ee7eb13", **kw
    )
    assert pool.items == [] and pool.revision.startswith("415e")


def test_host_allowlist():
    assert host_allowed("huggingface.co", ("huggingface.co",))
    assert not host_allowed("evil.example", ("huggingface.co", "cdn-lfs*.huggingface.co"))
    assert host_allowed("cdn-lfs-us-1.huggingface.co", ("cdn-lfs*.huggingface.co",))
    assert not host_allowed("huggingface.co.evil.example", ("huggingface.co",))


def test_recorded_client_search_and_card():
    c = RecordedHFClient(HF)
    hits = c.search("yes/no/maybe biomedical passages")
    assert hits[0].repo_id == "kestrel-fixtures/tiny-yesno-qa"
    assert "SYNTHETIC FIXTURE" in c.card("kestrel-fixtures/tiny-yesno-qa", "main")
    assert c.info("kestrel-fixtures/tiny-yesno-qa", "main").sha.startswith("415e")
    with pytest.raises(UnpinnedSourceError):
        c.download("kestrel-fixtures/tiny-yesno-qa", "main", "data/train.jsonl", Path("/tmp"))
    assert artifact_task_digest  # imported API surface


def test_card_data_object_is_converted():
    """Regression: the live Hub returns a CardData object, not a dict."""
    pytest.importorskip("huggingface_hub")
    from huggingface_hub.repocard_data import DatasetCardData

    from kestrel.recipes.hf_client import _card_dict

    assert _card_dict(DatasetCardData(license="mit"))["license"] == "mit"
    assert _card_dict(None) == {}


def test_hf_cdn_subdomains_allowed_others_blocked():
    from kestrel.recipes.hf_client import DEFAULT_HOST_ALLOWLIST as A
    from kestrel.recipes.hf_client import host_allowed

    assert host_allowed("us.aws.cdn.hf.co", A)
    assert not host_allowed("cdn.hf.co.evil.com", A)
    assert not host_allowed("evil.com", A)
    assert not host_allowed("evilcdn.hf.co", A)
