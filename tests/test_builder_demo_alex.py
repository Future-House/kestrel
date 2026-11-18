"""Simulated gene→phenotype builder demo: files load; no network, no names, no fellow data."""

from __future__ import annotations

import re
from pathlib import Path

from kestrel.benchmarks import load_suite
from kestrel.models import DataProvenance
from kestrel.recipes import hf_discovery as hd

ROOT = Path(__file__).parents[1]
ALEX = ROOT / "src" / "kestrel" / "examples" / "builder_demo_alex"
# Internal identifiers that must not leak into the simulated case (generic demo only).
# "fellow" is allowed only in the maintainer disclaimer that this is not a fellow request.
FORBIDDEN = re.compile(r"starr|alexander|kosmos|philine|\$\d", re.I)


def test_alex_request_is_public_dataset_simulated_and_generic():
    s = load_suite(ALEX)
    (case,) = s.cases
    assert case.case_id == "gene-phenotype-claims"
    assert case.provenance.kind == DataProvenance.PUBLIC_DATASET
    assert s.manifest.provenance == DataProvenance.PUBLIC_DATASET
    notes = case.provenance.notes.casefold()
    assert "simulated" in notes
    assert "not a request from" in notes
    case_text = (ALEX / "cases" / "gene-phenotype-claims.yaml").read_text()
    blob = case_text + (ALEX / "suite.yaml").read_text()
    assert not FORBIDDEN.search(blob)
    assert "direction" in case.intent.casefold()
    assert "species" in case.intent.casefold()
    ids = {c.id for c in case.required_capabilities}
    assert {"claim_extraction", "species_context", "provenance", "abstention"} <= ids


def test_alex_plan_is_structured_and_small():
    req = load_suite(ALEX).cases[0]
    domains, tasks = hd.suggest_plan(req.domain, req.area, req.intent)
    assert "biomedical" in domains
    assert tasks  # extract/claim language should map to Hub task categories
    plan = hd.plan_filters(domains, tasks)
    assert 1 <= len(plan) <= 25
    terms = hd.intent_terms(req.intent)
    assert {"gene", "phenotype", "direction", "species", "perturbation"} <= set(terms)
    assert "agent" not in terms
    assert not {"memorized", "famous", "provided", "inflate", "coverage"} & set(terms)
