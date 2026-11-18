"""Contract test: the API validates what `run_bench` actually writes today.

If this fails after a backend change, the run.json envelope in `kestrel.api.schemas` (and the
UI's zod schemas in `ui/src/data`) need updating: that is the point of the test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.api.store import RunStore
from kestrel.bench import run_bench

SUITE = Path(__file__).resolve().parents[2] / "src" / "kestrel" / "examples" / "design_bench"


@pytest.fixture(scope="module")
def real_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    runs = tmp_path_factory.mktemp("runs")
    run_bench(SUITE, case_ids=["dev-expdesign-controls"], runs_dir=runs, run_id="contract")
    return runs


def test_api_reads_real_run(real_run: Path) -> None:
    store = RunStore(real_run)
    [summary] = store.list_runs()
    assert summary.error is None
    run = store.run("contract").data
    for o in run["outcomes"]:
        if o["artifact_path"]:
            case_id, name = Path(o["artifact_path"]).parent.name, Path(o["artifact_path"]).stem
            assert store.artifact("contract", case_id, name).data["case_id"] == case_id
    assert store.report("contract").data.startswith("# ")
    assert run["schema_version"] == "kestrel.bench_run/v3"
    assert run["caveats"] and run["inputs"]["cases"].keys() == {"dev-expdesign-controls"}
    for f in [run["inputs"]["suite_manifest"], *run["inputs"]["cases"].values()]:
        assert (real_run / "contract" / f["path"]).is_file()
    n_manifests = 0
    for case_id, per_designer in run["detections"].items():
        for designer, dets in per_designer.items():
            loaded = store.agent_runs("contract", case_id, designer).data
            n_manifests += 1
            ran = {d["variant_id"] for d in dets if d["outcome"] != "error"}
            assert set(loaded["variants"]) == ran  # ids round-trip, ':' included
    assert n_manifests > 0
