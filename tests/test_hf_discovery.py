"""Deterministic Hub discovery using synthetic card metadata."""

from __future__ import annotations

import itertools
import random

from kestrel.benchmarks.suite import load_suite
from kestrel.models import DesignRequest
from kestrel.recipes import hf_discovery as hd
from tests.conftest import FIXTURES

MATCH = "fixtures/geo-series"
OVERSIZE = "fixtures/metadata-atlas"
SCRIPT_ONLY = "fixtures/entity-annotations"
CARD = "A large language model generated the standardized metadata."
ALLOW = ["Apache-2.0", "CC-BY-4.0", "CC0-1.0", "MIT"]


def metadata_request() -> DesignRequest:
    return (
        load_suite(FIXTURES / "recipe_suite")
        .cases[0]
        .designer_view()
        .model_copy(
            update={
                "domain": "genomics",
                "area": "metadata extraction",
                "intent": (
                    "Extract GEO tissue, organism, and assay metadata from sample descriptions."
                ),
            }
        )
    )


def cands() -> list[hd.Candidate]:
    def candidate(repo_id, description, **overrides):
        return hd.Candidate.model_validate(
            {
                "repo_id": repo_id,
                "description": description,
                "tags": ["genomics", "task_categories:token-classification", "format:parquet"],
                "downloads": 10,
                "license": "mit",
                **overrides,
            }
        )

    return [
        candidate(MATCH, "GEO series tissue and expression metadata"),
        candidate("fixtures/assay-notes", "Assay metadata"),
        candidate(
            OVERSIZE,
            "Sample metadata",
            tags=[
                "genomics",
                "task_categories:token-classification",
                "size_categories:1M<n<10M",
            ],
        ),
        candidate("fixtures/restricted", "Tissue annotations", license="restricted"),
        candidate("fixtures/gated", "Tissue annotations", gated=True),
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


def test_oversize_candidate_is_dropped_by_size():
    kept, stages = hd.prefilter(cands(), policy())
    assert OVERSIZE not in {c.repo_id for c in kept}
    size_stage = next(s for s in stages if s.name.startswith("size"))
    assert size_stage.examples == [OVERSIZE]


def test_prefilter_and_rank_are_deterministic_and_order_independent():
    terms = ["metadata", "cell", "tissue", "geo", "expression"]
    a = hd.rank(hd.prefilter(cands(), policy())[0], terms)
    shuffled = cands()
    random.Random(7).shuffle(shuffled)
    b = hd.rank(hd.prefilter(shuffled, policy())[0], terms)
    assert [(c.repo_id, s) for c, s, _ in a] == [(c.repo_id, s) for c, s, _ in b]
    assert a and a[0][1] >= a[-1][1]


def test_geo_means_geo_the_omnibus_not_generative_engine_optimization():
    search = hd.Candidate(
        repo_id="fixtures/geo-checklist", description="GEO: generative engine optimization"
    )
    assert hd.score_candidate(search, ["geo"])[0] <= 0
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
    req = metadata_request()
    domains, tasks = hd.suggest_plan(req.domain, req.area, req.intent)
    assert domains[0] == "genomics" and "token-classification" in tasks
    plan = hd.plan_filters(domains, tasks)
    assert len(plan) == len(domains) * len(tasks) <= 25
    assert plan[0] == ["genomics", f"task_categories:{tasks[0]}"]
    terms = hd.intent_terms(req.intent)
    assert {"geo", "tissue", "organism", "assay"} <= set(terms)
    assert "agent" not in terms and len(terms) <= 40


def test_card_flags_find_model_generated_labels_with_evidence():
    flags = {f["flag"]: f for f in hd.card_flags(CARD)}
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
