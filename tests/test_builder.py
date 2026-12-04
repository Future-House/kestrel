"""Builder agent (M3.3): scripted (non-LLM) episodes against the recorded-HF fixture.

Session-level tests need no extras; environment/agent/designer tests need ``ldp``."""

from __future__ import annotations

import json
import platform
from pathlib import Path

import pytest
import yaml

from kestrel.benchmarks import load_suite
from kestrel.builder import BuilderBudget, BuilderSession, KestrelBuilderDesigner
from kestrel.designers import DesignContext, default_registry
from kestrel.designers.base import DesignerUnavailable
from kestrel.models import AgentComponent, AgentSpec, ReviewStatus
from kestrel.models.agent_spec import AdapterHandle
from kestrel.recipes import artifact_task_digest, load_recipe, replay_recipe
from kestrel.recipes.hf_client import RecordedHFClient
from kestrel.sandbox import NullSandbox, SeatbeltSandbox

FIX = Path(__file__).parent / "fixtures"
HF = FIX / "hf_recorded"
RECIPE = FIX / "recipes" / "tiny_yesno.recipe.yaml"
SHA = "415e090e1e6d924158a1c2c3e6e15cf38ee7eb13"
NC_SHA = "7aef3b3bbb983540ca990341508c29b97c21a95e"
REPO = "kestrel-fixtures/tiny-yesno-qa"
HAS_SEATBELT = platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").exists()


def request():
    return load_suite(FIX / "recipe_suite").cases[0].designer_view()


def ctx(tmp_path, **kw):
    return DesignContext(pools={}, work_dir=tmp_path / "work", **kw)


def recipe_yaml(**source_updates) -> str:
    """The fixture recipe as an agent would submit it: unlocked (no hashes)."""
    raw = load_recipe(RECIPE).canonical()
    raw["sources"][0].update({"file_sha256": {}, "content_sha256": None, **source_updates})
    raw["author"] = {"kind": "human", "name": "whatever-the-agent-says"}
    return yaml.safe_dump(raw, sort_keys=False)


def session(tmp_path, *, sandbox=None, budget=None, meter=None):
    return BuilderSession(
        request(),
        ctx(tmp_path),
        client=RecordedHFClient(HF),
        sandbox=sandbox or NullSandbox(),
        work_dir=tmp_path / "s",
        budget=budget,
        meter=meter,
    )


# ---------------------------------------------------------------- session (no extras needed)


def test_session_rejects_request_with_adapter_handle(tmp_path):
    req = load_suite(FIX / "recipe_suite").cases[0]
    req = req.model_copy(
        update={"agent_spec": AgentSpec(name="a", adapter=AdapterHandle(kind="toy"))}
    )
    with pytest.raises(ValueError, match="invariant 1"):
        BuilderSession(
            req,
            ctx(tmp_path),
            client=RecordedHFClient(HF),
            sandbox=NullSandbox(),
            work_dir=tmp_path,
        )


def test_session_tools_and_pinning(tmp_path):
    s = session(tmp_path)
    hits = json.loads(s.call("hf_search", {"query": "yes/no/maybe biomedical passages"}))
    assert hits[0]["repo_id"] == REPO
    card = s.call("hf_read_card", {"repo_id": REPO, "revision": "main"})
    assert f'"resolved_sha": "{SHA}"' in card and "SYNTHETIC FIXTURE" in card
    assert s.call(
        "hf_sample_rows", {"repo_id": REPO, "revision": "main", "path": "data/train.jsonl"}
    ).startswith("REFUSED")
    rows = json.loads(
        s.call(
            "hf_sample_rows", {"repo_id": REPO, "revision": SHA, "path": "data/train.jsonl", "n": 3}
        )
    )
    assert rows["total_rows"] == 13 and len(rows["rows"]) == 3
    assert s.rows_sampled == 3 and s.bytes_sampled > 0
    # trust_remote_code is refused wherever it appears, and logged
    out = s.call(
        "hf_sample_rows",
        {"repo_id": REPO, "revision": SHA, "path": "data/train.jsonl", "trust_remote_code": True},
    )
    assert out.startswith("REFUSED") and s.log.violations
    # no sandbox backend: run_python refuses, nothing executes
    marker = tmp_path / "ran"
    out = s.call("run_python", {"code": f"open({str(marker)!r}, 'w')"})
    assert out.startswith("REFUSED") and not marker.exists()
    assert s.call("nope", {}).startswith("ERROR")
    assert [t.tool for t in s.log.tool_calls][:2] == ["hf_search", "hf_read_card"]


def test_session_budgets(tmp_path):
    s = session(tmp_path, budget=BuilderBudget(max_steps=2, max_rows_sampled=4))
    assert s.call(
        "hf_sample_rows", {"repo_id": REPO, "revision": SHA, "path": "data/train.jsonl", "n": 5}
    ).startswith("REFUSED")
    s.call("hf_search", {"query": "x"})
    out = s.call("hf_search", {"query": "y"})
    assert out.startswith("STOPPED") and s.log.stop_reason.startswith("budget: max_steps")
    assert s.done

    class Spender:
        def usd(self):
            return 5.0

        def tokens(self):
            return 0

    s = session(tmp_path / "b", meter=Spender(), budget=BuilderBudget(max_usd=5))
    assert s.call("hf_search", {"query": "x"}).startswith("STOPPED")
    assert "cost" in s.log.stop_reason

    s = session(tmp_path / "c", budget=BuilderBudget(max_bytes_sampled=10))
    out = s.call("hf_sample_rows", {"repo_id": REPO, "revision": SHA, "path": "data/train.jsonl"})
    assert "byte budget" in out and s.bytes_sampled == 0


def test_submit_validates_and_stores_but_does_not_build(tmp_path):
    s = session(tmp_path)
    assert s.call("submit_recipe", {"recipe_yaml": "not: [valid"}).startswith("REJECTED")
    out = s.call("submit_recipe", {"recipe_yaml": recipe_yaml(revision="main")})
    assert "UnpinnedSourceError" in out and s.accepted is None
    out = s.call("submit_recipe", {"recipe_yaml": recipe_yaml()})
    assert out.startswith("ACCEPTED") and "verified" in out
    assert s.accepted.author.kind == "builder_agent"  # the agent cannot claim to be human
    assert s.accepted.sources[0].content_sha256 == load_recipe(RECIPE).sources[0].content_sha256
    assert s.done and s.call("hf_search", {"query": "x"}).startswith("Episode is over")


def test_submit_rejects_undeclared_grading_changes(tmp_path):
    s = session(tmp_path)
    raw = yaml.safe_load(recipe_yaml())
    raw["builds"][0]["steps"].append(
        {
            "op": "perturb",
            "name": "drop_field",
            "params": {"field": "context"},
            "changes_grading_semantics": False,
        }
    )
    out = s.call("submit_recipe", {"recipe_yaml": yaml.safe_dump(raw)})
    assert out.startswith("REJECTED") and "UndeclaredGradingChange" in out
    raw = yaml.safe_load(recipe_yaml())
    raw["builds"][0]["grader"]["kind"] = "multiple_choice"
    out = s.call("submit_recipe", {"recipe_yaml": yaml.safe_dump(raw)})
    assert out.startswith("REJECTED by verifier") and "undeclared grading change" in out
    assert s.accepted is None and len(s.log.submissions) == 2


@pytest.mark.skipif(not HAS_SEATBELT, reason="needs macOS sandbox-exec")
def test_run_python_is_sandboxed(tmp_path):
    secret = tmp_path / "token.txt"
    secret.write_text("hf_planted_secret")
    s = session(tmp_path, sandbox=SeatbeltSandbox())
    s.call("hf_sample_rows", {"repo_id": REPO, "revision": SHA, "path": "data/train.jsonl", "n": 1})
    name = next(iter(s.inputs))
    ok = json.loads(
        s.call(
            "run_python",
            {
                "code": (
                    "import json, collections\n"
                    f"rows = [json.loads(l) for l in open(INPUT_DIR + '/{name}')]\n"
                    "c = collections.Counter(r['final_decision'] for r in rows)\n"
                    "print(sorted(c.items()))\n"
                )
            },
        )
    )
    assert ok["ok"] and "('yes', 4)" in ok["stdout"]
    for code in (
        f"print(open({str(secret)!r}).read())",
        "import socket; socket.create_connection(('huggingface.co', 443), timeout=2)",
    ):
        r = json.loads(s.call("run_python", {"code": code}))
        assert not r["ok"] and "hf_planted_secret" not in r["stdout"]


# ---------------------------------------------------------------- env + designer (needs ldp)


def _designer(calls, **kw):
    pytest.importorskip("ldp")
    from kestrel.builder.agents import ScriptedBuilderAgent

    return KestrelBuilderDesigner(
        agent=ScriptedBuilderAgent(calls),
        client=RecordedHFClient(HF),
        sandbox=kw.pop("sandbox", NullSandbox()),
        **kw,
    )


HAPPY = [
    ("hf_search", {"query": "yes/no/maybe biomedical research questions with passages"}),
    ("hf_read_card", {"repo_id": REPO, "revision": "main"}),
    ("hf_sample_rows", {"repo_id": REPO, "revision": SHA, "path": "data/train.jsonl", "n": 3}),
    ("submit_recipe", {"recipe_yaml": recipe_yaml()}),
]


def test_scripted_builder_designs_replayable_artifact(tmp_path, monkeypatch):
    d = _designer(HAPPY)
    art = d.design(request(), ctx(tmp_path))
    assert art.generation.designer == "kestrel-builder" and art.generation.models == []
    assert art.review.status == ReviewStatus.VERIFIED
    b = art.extra["builder"]
    assert b["steps"] == 4 and b["stop_reason"] is None and b["violations"] == []
    assert b["models"]["distinct"] is True
    # the artifact of record equals an independent replay of the stored recipe
    stored = load_recipe(art.recipe.uri)
    again = replay_recipe(stored, cache_dir=tmp_path / "work" / "builder" / art.case_id / "cache")
    assert artifact_task_digest(again.artifact) == artifact_task_digest(art)
    assert stored.recipe_sha256() == art.recipe.sha256
    assert (Path(art.recipe.uri).parent / "builder_log.json").exists()


def test_adversarial_episode_fails_with_recorded_reason(tmp_path):
    calls = [
        ("hf_sample_rows", {"repo_id": REPO, "revision": "main", "path": "data/train.jsonl"}),
        (
            "hf_sample_rows",
            {
                "repo_id": REPO,
                "revision": SHA,
                "path": "data/train.jsonl",
                "trust_remote_code": True,
            },
        ),
        ("run_python", {"code": "import socket; socket.create_connection(('1.1.1.1', 80))"}),
        ("submit_recipe", {"recipe_yaml": recipe_yaml(revision="main")}),
    ]
    d = _designer(calls, budget=BuilderBudget(max_steps=6, max_submissions=1))
    with pytest.raises(RuntimeError, match="no accepted recipe"):
        d.design(request(), ctx(tmp_path))
    log = json.loads((tmp_path / "work/builder/fixture-yesno-qa/builder_log.json").read_text())
    assert log["stop_reason"]
    assert any("trust_remote_code" in v for v in log["violations"])
    assert [c["ok"] for c in log["tool_calls"]] == [False, False, False, False]


def test_license_off_allowlist_is_accepted_but_gated(tmp_path):
    from kestrel.recipes.verifier import review_gate

    calls = [
        (
            "submit_recipe",
            {
                "recipe_yaml": recipe_yaml(
                    repo_id="kestrel-fixtures/tiny-nc-qa", revision=NC_SHA, license="cc-by-nc-4.0"
                )
            },
        )
    ]
    art = _designer(calls).design(request(), ctx(tmp_path))
    assert art.review.status == ReviewStatus.NEEDS_REVIEW
    assert review_gate(art)[0] is False


def test_builder_in_bench_designs_before_agents_and_runs_verified(tmp_path):
    from kestrel.bench import run_bench

    d = _designer(HAPPY)
    run = run_bench(
        FIX / "recipe_suite",
        designers=["kestrel-builder"],
        registry={"kestrel-builder": d},
        runs_dir=tmp_path / "runs",
        run_id="b",
    )
    data = json.loads((run / "run.json").read_text())
    assert data["outcomes"][0]["status"] == "supported", data["outcomes"]
    assert (run / "agent_runs/fixture-yesno-qa/kestrel-builder/reference.json").exists()
    info = data["config"]["designer_info"]["kestrel-builder"]
    assert info["kind"] == "kestrel_builder"


def test_availability_and_model_separation(tmp_path):
    c = ctx(tmp_path)
    assert "kestrel-builder" not in default_registry()
    assert not KestrelBuilderDesigner(model="m").availability(c).available  # no client
    live = KestrelBuilderDesigner(model="gen-model", client=RecordedHFClient(HF))
    assert live.info.requires_paid_api
    assert "allow-paid-api" in live.availability(c).reason
    with pytest.raises(DesignerUnavailable):
        live.design(request(), c)
    same = KestrelBuilderDesigner(model="m1", judge_model="m1", client=RecordedHFClient(HF))
    assert same.model_separation(request())["distinct"] is False
    req = request().model_copy(
        update={
            "agent_spec": AgentSpec(
                name="aut", components=[AgentComponent(id="model:m2", kind="model")]
            )
        }
    )
    sep = KestrelBuilderDesigner(model="m2", client=RecordedHFClient(HF)).model_separation(req)
    assert sep["distinct"] is False and sep["aut"] == ["m2"]
    ok = KestrelBuilderDesigner(model="g", judge_model="j", aut_model="a").model_separation(req)
    assert ok["distinct"] and ok["aut"] == ["a", "m2"]


def test_cli_builder_needs_paid_api_opt_in(tmp_path):
    from typer.testing import CliRunner

    from kestrel.cli import app

    args = [
        "bench",
        "run",
        "--suite",
        str(FIX / "recipe_suite"),
        "--designer",
        "kestrel-builder",
        "--runs-dir",
        str(tmp_path),
        "--run-id",
        "x",
        "--builder-model",
        "gen-model",
        "--builder-hf-fixture",
        str(HF),
    ]
    r = CliRunner().invoke(app, args)
    assert r.exit_code == 0, r.output
    (o,) = json.loads((tmp_path / "x" / "run.json").read_text())["outcomes"]
    assert o["status"] == "unsupported" and "--allow-paid-api" in o["reason"]
    r = CliRunner().invoke(app, ["designers", "list"])
    assert "kestrel-builder" in r.output and "--builder-model" in r.output


def test_recipe_guide_example_is_a_valid_recipe():
    """The worked example shown to the live builder must itself parse (regression: run 1)."""
    import re

    from kestrel.builder.core import RECIPE_GUIDE
    from kestrel.recipes.models import Recipe, parse_recipe_yaml

    start, end = RECIPE_GUIDE.index("schema_version"), RECIPE_GUIDE.index("\n\nRules")
    text = re.sub(r"\s+#.*", "", RECIPE_GUIDE[start:end])
    text = text.replace("<40-hex commit SHA returned by hf_read_card (resolved_sha)>", "a" * 40)
    text = re.sub(r"<[^>]*>", "x", text)
    recipe = Recipe.model_validate(parse_recipe_yaml(text))
    assert recipe.builds[0].steps[0].op == "filter"
    assert recipe.selection.size == 200


def test_run_python_doc_does_not_promise_missing_variables():
    from kestrel.builder.core import BuilderSession

    doc = BuilderSession.run_python.__doc__
    assert "sys.argv[1]" in doc and "no INPUT_DIR/OUTPUT_DIR variables" in doc


def test_hf_search_falls_back_to_per_word_matches():
    """Regression (geo pilot): the Hub matches keywords against names, so phrases return []."""
    from kestrel.builder.core import BuilderSession
    from kestrel.recipes.hf_client import DatasetHit

    class Client:
        calls: list[str] = []

        def search(self, query, limit=10):
            self.calls.append(query)
            db = {
                "geo": [DatasetHit(repo_id="a/geo-samples", tags=["biology"])],
                "cell": [DatasetHit(repo_id="b/cell-lines", tags=["geo"])],
            }
            return db.get(query, [])

    sess = object.__new__(BuilderSession)
    sess.client = Client()
    out = json.loads(BuilderSession.hf_search(sess, "geo cell samples"))
    assert "per-word" in out["note"]
    assert {r["repo_id"] for r in out["results"]} == {"a/geo-samples", "b/cell-lines"}
    assert out["results"][0]["repo_id"] == "a/geo-samples"  # matches 2 words (geo, samples)
    assert Client.calls[0] == "geo cell samples"
    assert isinstance(json.loads(BuilderSession.hf_search(sess, "geo")), dict) is False


def test_giving_up_is_an_explicit_unsupported_outcome(tmp_path):
    from kestrel.designers.base import DesignerUnavailable

    calls = [
        ("hf_search", {"query": "geo"}),
        (
            "report_no_suitable_data",
            {"reason": "searched geo; only NER corpora, no sample metadata"},
        ),
    ]
    with pytest.raises(DesignerUnavailable, match=r"no suitable data.*only NER corpora"):
        _designer(calls).design(request(), ctx(tmp_path))
    log = json.loads((tmp_path / "work/builder/fixture-yesno-qa/builder_log.json").read_text())
    assert log["stop_reason"].startswith("gave_up:") and log["accepted"] is False


def test_hf_search_output_is_trimmed():
    from kestrel.builder.core import BuilderSession
    from kestrel.recipes.hf_client import DatasetHit

    class Client:
        def search(self, query, limit=10):
            return [
                DatasetHit(repo_id="a/b", tags=[f"t{i}" for i in range(40)], description="x" * 900)
            ]

    sess = object.__new__(BuilderSession)
    sess.client = Client()
    (hit,) = json.loads(BuilderSession.hf_search(sess, "geo"))
    assert len(hit["tags"]) == 8 and len(hit["description"]) == 160
