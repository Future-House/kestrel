"""Public CLI demonstrations with fictional, explicitly bounded research evidence."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.verification import Project, audit
from kestrel.verification.builtins import project_registry
from kestrel.verification.protocols import computational_protocol
from tests.test_scientific_verifiers import measurement, ref, reported

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "scientific_verification"


def run_builtin(project):
    result = CliRunner().invoke(app, ["verify", "audit", str(project), "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)["findings"]


def test_evaluation_example_defects_missing_execution_failure_and_recovery(tmp_path):
    root = shutil.copytree(EXAMPLES, tmp_path / "evaluation")
    project = root / "evaluation.json"
    assert [f["status"] for f in run_builtin(project)] == ["passed", "passed"]
    results = root / "control_results.json"
    records = json.loads(results.read_bytes())
    # A grader that ignores a meaningful defect fails, even if it declares success.
    records[0].update(effect=0, variant_mean=0.8)
    results.write_text(json.dumps(records))
    assert [f["status"] for f in run_builtin(project)] == ["passed", "failed"]
    results.unlink()
    assert run_builtin(project)[1]["status"] == "unverified"
    results.mkdir()
    assert run_builtin(project)[1]["status"] == "error"
    results.rmdir()
    shutil.copyfile(EXAMPLES / results.name, results)
    assert [f["status"] for f in run_builtin(project)] == ["passed", "passed"]


def test_species_scope_ambiguity_and_causal_overclaim(tmp_path, monkeypatch):
    root = shutil.copytree(EXAMPLES, tmp_path / "study")
    monkeypatch.syspath_prepend(str(root))
    registry = project_registry("project_verifiers:REGISTRY")
    project = Project.model_validate_json((root / "species_scope.json").read_bytes())

    def statuses():
        return [f.status.value for f in audit(project, root, registry).findings]

    assert statuses() == ["passed", "passed"]
    claim = json.loads((root / "claim.json").read_bytes())
    claim["taxon_id"] = "NCBITaxon:9606"
    (root / "claim.json").write_text(json.dumps(claim))
    assert statuses() == ["passed", "failed"]
    claim["taxon_id"] = "NCBITaxon:10090"
    claim["relationship"] = "causes_increased"
    (root / "claim.json").write_text(json.dumps(claim))
    # Explicit counterexample: quotation and species matches do not establish support.
    assert statuses() == ["passed", "passed"]
    annotation = root / "source_context.json"
    data = json.loads(annotation.read_bytes())
    data["scope"] = "ambiguous"
    annotation.write_text(json.dumps(data))
    assert statuses() == ["passed", "requires_review"]
    annotation.unlink()
    assert statuses() == ["passed", "unverified"]
    shutil.copyfile(EXAMPLES / annotation.name, annotation)
    assert statuses() == ["passed", "passed"]


def test_computational_protocol_through_public_cli(tmp_path):
    protocol = computational_protocol()
    project = Project.model_validate(
        {
            "schema_version": "kestrel.verification_project/v1",
            "objective": "Report a measurement",
            "protocol": protocol.model_dump(),
            "subjects": [
                {
                    "id": "result",
                    "kind": "reported-result",
                    "evidence": {
                        "identity": "identity.json",
                        "artifact": "outcome.txt",
                        "measurement": "measurement.json",
                        "reported": "reported.json",
                    },
                }
            ],
        }
    )
    path = tmp_path / "project.json"
    path.write_text(project.model_dump_json())
    (tmp_path / "identity.json").write_text(json.dumps(ref()))
    (tmp_path / "outcome.txt").write_bytes(b"result")
    (tmp_path / "measurement.json").write_text(json.dumps(measurement()))
    (tmp_path / "reported.json").write_text(json.dumps(reported()))
    assert [f["status"] for f in run_builtin(path)] == ["passed", "passed"]
    (tmp_path / "outcome.txt").write_bytes(b"changed result")
    assert [f["status"] for f in run_builtin(path)] == ["failed", "failed"]
    (tmp_path / "outcome.txt").write_bytes(b"result")
    assert [f["status"] for f in run_builtin(path)] == ["passed", "passed"]


def test_species_scope_cli_loads_an_explicit_registry():
    import os

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "kestrel",
            "audit",
            str(EXAMPLES / "species_scope.json"),
            "--json",
            "--registry",
            "project_verifiers:REGISTRY",
        ],
        env={**os.environ, "PYTHONPATH": str(EXAMPLES)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert [f["status"] for f in json.loads(result.stdout)["findings"]] == ["passed", "passed"]
