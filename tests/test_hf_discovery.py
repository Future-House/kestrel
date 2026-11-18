"""Deterministic Hub discovery, against a recorded snapshot of real Hub *metadata*.

``tests/fixtures/hf_metadata_snapshot`` holds card-level metadata (no data files) fetched on
2026-11-17 for public datasets: the rows a live ``list_datasets(filter=..., expand=...)`` returned
for the GEO-metadata demo plan, plus a few cards. It is real Hub metadata, not synthetic.
"""

from __future__ import annotations

import itertools
import json
import random
from pathlib import Path

import pytest

from kestrel.benchmarks import load_suite
from kestrel.designers.base import DesignContext
from kestrel.recipes import hf_discovery as hd
from kestrel.recipes.hf_client import RecordedHFClient

ROOT = Path(__file__).parents[1]
SNAP = ROOT / "tests" / "fixtures" / "hf_metadata_snapshot"
GEO_SUITE = ROOT / "src" / "kestrel" / "examples" / "builder_demo_geo"
ATLANTIS = "chumphati/Atlantis_Human_SRA_RNA-seq_Metadata_Atlas"
ALLOW = ["Apache-2.0", "CC-BY-4.0", "CC0-1.0", "MIT"]


def cands() -> list[hd.Candidate]:
    return [
        hd.Candidate.model_validate(c) for c in json.loads((SNAP / "candidates.json").read_text())
    ]


def policy() -> hd.DiscoveryPolicy:
    return hd.DiscoveryPolicy(license_allowlist=ALLOW)


def test_normalize_license_handles_hub_quirks():
    assert hd.normalize_license("CC-BY-4.0") == "cc-by-4.0"
    assert hd.normalize_license(["mit"]) == "mit"
    assert hd.normalize_license(["unknown"]) is None  # the Hub's list-valued 'unknown'
    assert hd.normalize_license("other") is None
    assert hd.normalize_license(["mit", "apache-2.0"]) is None  # ambiguous: not usable
    assert hd.normalize_license(None) is None


def test_prefilter_funnel_is_counted_monotone_and_explains_drops():
    kept, stages = hd.prefilter(cands(), policy())
    assert stages[0].name == "candidates" and stages[0].remaining == len(cands())
    rem = [s.remaining for s in stages]
    assert rem == sorted(rem, reverse=True) and rem[-1] == len(kept)
    for prev, st in itertools.pairwise(stages):
        assert prev.remaining - st.remaining == st.dropped
    assert any(s.name == "license on allowlist" and s.dropped > 0 for s in stages)
    assert all(hd.normalize_license(c.license) in {a.lower() for a in ALLOW} for c in kept)
    assert not any(c.gated or c.disabled for c in kept)


def test_atlantis_is_dropped_by_size_not_by_judgment():
    """1M-row LLM-annotated atlas: a size bound removes it before any model sees it."""
    ids = {c.repo_id for c in cands()}
    assert ATLANTIS in ids
    kept, stages = hd.prefilter(cands(), policy())
    assert ATLANTIS not in {c.repo_id for c in kept}
    size_stage = next(s for s in stages if s.name.startswith("size"))
    assert size_stage.dropped >= 1


def test_prefilter_and_rank_are_deterministic_and_order_independent():
    terms = ["metadata", "cell", "tissue", "geo", "expression"]
    a = hd.rank(hd.prefilter(cands(), policy())[0], terms)
    shuffled = cands()
    random.Random(7).shuffle(shuffled)
    b = hd.rank(hd.prefilter(shuffled, policy())[0], terms)
    assert [(c.repo_id, s) for c, s, _ in a] == [(c.repo_id, s) for c, s, _ in b]
    assert a and a[0][1] >= a[-1][1]


def test_geo_means_geo_the_omnibus_not_generative_engine_optimization():
    """Quirk: the Hub tag/word 'geo' mostly means GEO = generative engine optimization (SEO)."""
    spam = [
        c
        for c in cands()
        if c.repo_id in {"epicchi2103/geo-ptbr", "313Automations/geo-checklist-ai-search"}
    ]
    assert spam, "snapshot should contain GEO-as-SEO rows"
    for c in spam:
        assert hd.score_candidate(c, ["geo"])[0] <= 0  # 'geo' needs a genomics companion word
    omni = hd.Candidate(
        repo_id="x/geo-series-metadata", tags=["biology"], description="GEO series sample metadata"
    )
    assert hd.score_candidate(omni, ["geo"])[0] > 0


def test_rank_uses_whole_words_and_demotes_generic_and_non_text():
    sub = hd.Candidate(repo_id="a/geometry3k", description="geometry problems")
    assert hd.score_candidate(sub, ["geo"])[0] == 0  # substring 'geo' no longer matches
    gen = hd.Candidate(repo_id="a/b", description="a sample of things")
    spec = hd.Candidate(repo_id="a/b", description="tissue annotations")
    assert hd.score_candidate(gen, ["sample"])[0] < hd.score_candidate(spec, ["tissue"])[0]
    img = hd.Candidate(repo_id="a/tissue-slides", tags=["modality:image"], description="tissue")
    txt = hd.Candidate(repo_id="a/tissue-notes", tags=["modality:text"], description="tissue")
    assert hd.score_candidate(img, ["tissue"])[0] < hd.score_candidate(txt, ["tissue"])[0]


def test_plan_from_request_is_structured_and_small():
    req = load_suite(GEO_SUITE).cases[0]
    domains, tasks = hd.suggest_plan(req.domain, req.area, req.intent)
    assert domains[0] == "genomics" and "token-classification" in tasks
    plan = hd.plan_filters(domains, tasks)
    assert len(plan) == len(domains) * len(tasks) <= 25
    assert plan[0] == ["genomics", f"task_categories:{tasks[0]}"]
    terms = hd.intent_terms(req.intent)
    assert {"geo", "tissue", "organism", "assay"} <= set(terms)
    assert "agent" not in terms and len(terms) <= 40


def test_card_flags_find_model_generated_labels_with_evidence():
    card = SNAP / ATLANTIS.replace("/", "__")
    text = next(card.glob("*/README.md")).read_text()
    flags = {f["flag"]: f for f in hd.card_flags(text)}
    assert (
        "model_generated_labels" in flags
        and "language model" in flags["model_generated_labels"]["evidence"].lower()
    )
    assert "derived_values_only" in flags  # 'standardized metadata': no source text to extract
    assert hd.card_flags("Expert-annotated yes/no/maybe questions from PubMed abstracts.") == []


def test_file_flags_script_only_compressed_and_oversize():
    assert any(f.startswith("script_only") for f in hd.file_flags([("x.py", 10)], 100))
    assert any(
        f.startswith("main_data_compressed")
        for f in hd.file_flags([("d.csv.gz", 900), ("rules.json", 10)], 100)
    )
    assert any("over_byte_budget" in f for f in hd.file_flags([("d.parquet", 10**9)], 100))
    assert hd.file_flags([("d.parquet", 10)], 100) == []


# ---------------------------------------------------------------- tools on a recorded client


def _session(tmp_path):
    pytest.importorskip("pydantic")
    from kestrel.builder.core import BuilderSession
    from kestrel.sandbox import NullSandbox

    req = load_suite(GEO_SUITE).cases[0].designer_view()
    return BuilderSession(
        req,
        DesignContext(pools={}, work_dir=tmp_path),
        client=RecordedHFClient(SNAP),
        sandbox=NullSandbox(),
        work_dir=tmp_path / "s",
    )


def test_hf_discover_returns_funnel_and_a_ranked_shortlist(tmp_path):
    s = _session(tmp_path)
    raw = s.call("hf_discover", {})
    out = json.loads(raw)
    from kestrel.builder.core import MAX_RESULT_CHARS

    assert len(raw) <= MAX_RESULT_CHARS
    assert out["plan"]["filters"] and out["funnel"][0]["name"] == "candidates"
    ids = [c["repo_id"] for c in out["shortlist"]]
    assert ids and ATLANTIS not in ids
    assert any(i.startswith("OTAR3088/") for i in ids)
    assert all(c["license"] in {a.lower() for a in ALLOW} for c in out["shortlist"])
    assert s.call("hf_discover", {}) == s.call("hf_discover", {})  # deterministic


def test_tool_json_stays_valid_under_the_size_cap():
    from kestrel.builder.core import MAX_RESULT_CHARS, _tool_json

    fat = {
        "plan": {
            "filters": [["biology", "task_categories:question-answering"]] * 9,
            "keywords": ["x"] * 40,
        },
        "funnel": [{"name": "candidates", "remaining": 2000, "dropped": 0, "examples": ["a/b"] * 3}]
        * 9,
        "ranked_candidates": 15,
        "shortlist": [
            {
                "repo_id": f"owner/dataset-{i}",
                "license": "cc-by-4.0",
                "downloads": 10,
                "size": ["n<1K"],
                "tasks": ["question-answering"],
                "formats": ["parquet"],
                "matched": ["gene", "phenotype"],
                "description": "x" * 400,
            }
            for i in range(30)
        ],
        "next": "read the card",
    }
    raw = _tool_json(fat)
    parsed = json.loads(raw)
    assert len(raw) <= MAX_RESULT_CHARS
    assert parsed.get("truncated") is True
    assert isinstance(parsed["shortlist"], list)


def test_hf_read_card_flags_llm_labels_and_unreadable_layout(tmp_path):
    s = _session(tmp_path)
    out = s.call("hf_read_card", {"repo_id": ATLANTIS})
    head = json.loads(out.split("\n\n--- card ---")[0])
    assert any(f["flag"] == "model_generated_labels" for f in head["card_flags"])
    assert any(n.startswith("main_data_compressed") for n in head["file_notes"])


def test_hf_read_card_script_only_repo_offers_pinned_parquet_conversion(tmp_path):
    s = _session(tmp_path)
    head = json.loads(s.call("hf_read_card", {"repo_id": "bigbio/linnaeus"}).split("\n\n---")[0])
    assert any(n.startswith("script_only") for n in head["file_notes"])
    conv = head["parquet_conversion"]
    assert len(conv["resolved_sha"]) == 40 and conv["ref"] == "refs/convert/parquet"
    assert any(f["path"].endswith(".parquet") for f in conv["files"])
    assert "license" in conv["note"]
