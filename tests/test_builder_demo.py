"""The M3.5 demo is prepared but not run: its files load, and nothing touches the network."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from kestrel.benchmarks import load_suite
from kestrel.models import DataProvenance
from kestrel.recipes import UnpinnedSourceError, load_recipe, replay_recipe

DEMO = Path(__file__).parents[1] / "src" / "kestrel" / "examples" / "builder_demo"


def test_demo_request_is_public_dataset_not_synthetic():
    s = load_suite(DEMO)
    (case,) = s.cases
    assert case.provenance.kind == DataProvenance.PUBLIC_DATASET
    assert s.manifest.provenance == DataProvenance.PUBLIC_DATASET


def test_draft_recipe_refuses_until_pinned(tmp_path):
    r = load_recipe(DEMO / "recipe.draft.yaml")
    assert r.sources[0].revision.startswith("<FILL")
    assert r.builds[0].map.options == ["yes", "no", "maybe"]
    assert r.builds[0].grader.preserves_source_semantics
    assert r.sources[0].original_grading.kind == r.builds[0].grader.kind
    assert "long_answer" not in str(r.builds[0].map.model_dump())  # conclusion withheld
    with pytest.raises(UnpinnedSourceError):
        replay_recipe(r, cache_dir=tmp_path)


def test_step1_script_refuses_without_approval(capsys):
    spec = importlib.util.spec_from_file_location("step1", DEMO / "step1_pin_source.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main([]) == 1
    assert "Refusing" in capsys.readouterr().err
