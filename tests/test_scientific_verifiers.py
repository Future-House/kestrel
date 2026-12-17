"""Contract tests with declared synthetic references, not scientific accuracy estimates."""

import hashlib
import json
import subprocess
import sys

import pytest

from kestrel.verification import Project, Status, audit
from kestrel.verification.builtins import BUILTINS, project_registry
from kestrel.verification.protocols import (
    computational_protocol,
    evaluation_protocol,
    evidence_protocol,
)


def ref(data=b"result", uri="result.txt"):
    return {"uri": uri, "sha256": "sha256:" + hashlib.sha256(data).hexdigest()}


def measurement():
    return {
        "evaluation": ref(b"evaluation", "evaluation.json"),
        "construct_id": "synthetic-sensitivity",
        "measurement_id": "detected-count",
        "kind": "behavioral",
        "status": "assessed",
        "subject": {"system_id": "grader-v1", "outcome": ref(), "conditions": {}},
        "method": "count",
        "tool": "synthetic-fixture",
        "tool_version": "1",
        "provenance": [ref(b"code", "code.py")],
        "limitations": ["Synthetic example with no independent scientific validation."],
        "value": 2,
        "unit": "controls",
    }


def reported():
    return {
        "construct_id": "synthetic-sensitivity",
        "measurement_id": "detected-count",
        "value": 2,
        "unit": "controls",
        "outcome": ref(),
    }


def plan():
    return {
        "construct_id": "synthetic-sensitivity",
        "rationale": "Defect and neutral checks.",
        "threshold": 0.2,
        "controls": [
            {"variant_id": "defect", "direction": "degrade"},
            {"variant_id": "neutral", "direction": "none"},
        ],
    }


def detection(control="defect", effect=-0.3, outcome="detected"):
    neutral = control == "neutral"
    return {
        "variant_id": control,
        "kind": "neutral" if neutral else "mutated",
        "split": "confirm",
        "expected_direction": "none" if neutral else "degrade",
        "relevant": True,
        "n_paired_tasks": 4,
        "reference_mean": 0.8,
        "variant_mean": 0.8 + effect,
        "effect": effect,
        "ci95": None,
        "p_value": None,
        "ci_excludes_zero": None,
        "outcome": outcome,
        "detected": None if neutral else outcome == "detected",
        "false_alarm": outcome == "false_alarm" if neutral else None,
        "threshold": 0.2,
    }


def controls():
    return [detection(), detection("neutral", 0, "no_false_alarm")]


def check(tmp_path, verifier, inputs):
    evidence = {}
    for role, data in inputs.items():
        path = tmp_path / role
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        evidence[role] = role
    project = Project.model_validate(
        {
            "schema_version": "kestrel.verification_project/v1",
            "objective": "Contract fixture",
            "protocol": {
                "id": "fixture",
                "version": 1,
                "requirements": [
                    {
                        "id": "check",
                        "obligation": "Synthetic contract",
                        "applies_to": "result",
                        "verifier": verifier,
                    }
                ],
            },
            "subjects": [{"id": "subject", "kind": "result", "evidence": evidence}],
        }
    )
    return audit(project, tmp_path, BUILTINS).findings[0]


@pytest.mark.parametrize(
    ("reported_value", "rerun_value", "tolerance", "status"),
    [
        ("0.3999999999999999999", "0.3", "0.1", Status.PASSED),
        ("0.4", "0.3", "0.1", Status.PASSED),
        ("0.4000000000000000001", "0.3", "0.1", Status.FAILED),
        ("0.4", "0.3", "0.0999999999999999999", Status.FAILED),
        ("0.40", "0.4", "0", Status.PASSED),
        ("0.4000000000000000001", "0.4", "0", Status.FAILED),
        ("1e-1000000", "0", "0", Status.FAILED),
        ("1", "1e-1000000", "1", Status.PASSED),
        ("1", "-1e-1000000", "1", Status.FAILED),
        (None, "0.3", "0.1", Status.UNVERIFIED),
        ('"0.4"', "0.3", "0.1", Status.UNVERIFIED),
        ("true", "0.3", "0.1", Status.UNVERIFIED),
        ("NaN", "0.3", "0.1", Status.UNVERIFIED),
        ("Infinity", "0.3", "0.1", Status.UNVERIFIED),
        ("bad JSON", "0.3", "0.1", Status.ERROR),
        ("0.4", "0.3", "-0.1", Status.ERROR),
    ],
)
def test_numeric_reproduction_decimal_tolerance(
    tmp_path, reported_value, rerun_value, tolerance, status
):
    reported_json = "{}" if reported_value is None else f'{{"value":{reported_value}}}'
    metric_json = f'[{{"name":"value","path":["value"],"absolute_tolerance":{tolerance}}}]'
    finding = check(
        tmp_path,
        "numeric_reproduction/v1",
        {
            "reported": reported_json.encode(),
            "reproduced": f'{{"value":{rerun_value}}}'.encode(),
            "metrics": metric_json.encode(),
        },
    )
    assert finding.status == status
    if status in (Status.PASSED, Status.FAILED):
        (comparison,) = json.loads(finding.model_dump_json())["comparisons"]
        assert comparison["within_tolerance"] is (status == Status.PASSED)
        assert comparison["reported"] == float(reported_value)
        assert comparison["reproduced"] == float(rerun_value)
        assert comparison["absolute_tolerance"] == float(tolerance)


def test_identity_exact_bytes_and_recovery(tmp_path):
    inputs = {"identity": ref(), "artifact": b"result"}
    assert check(tmp_path, "artifact_identity/v1", inputs).status == Status.PASSED
    inputs["artifact"] = b"result\n"
    assert check(tmp_path, "artifact_identity/v1", inputs).status == Status.FAILED
    inputs["identity"] = ref(b"result\n")
    assert check(tmp_path, "artifact_identity/v1", inputs).status == Status.PASSED
    # A reference is not opened, even if its URI looks executable or remote.
    inputs["identity"]["uri"] = "https://untrusted.invalid/payload.py"
    assert check(tmp_path, "artifact_identity/v1", inputs).status == Status.PASSED


@pytest.mark.parametrize(
    "verifier,inputs",
    [
        ("artifact_identity/v1", {"identity": ref()}),
        ("measurement_correspondence/v1", {"measurement": measurement(), "artifact": b"result"}),
        ("control_responses/v1", {"control_plan": plan()}),
    ],
)
def test_missing_evidence_never_passes(tmp_path, verifier, inputs):
    assert check(tmp_path, verifier, inputs).status == Status.UNVERIFIED


def test_measurement_correspondence_and_neutral_json_transform(tmp_path):
    inputs = {"measurement": measurement(), "reported": reported(), "artifact": b"result"}
    assert check(tmp_path, "measurement_correspondence/v1", inputs).status == Status.PASSED
    inputs["measurement"] = json.dumps(measurement(), sort_keys=True, indent=4).encode()
    assert check(tmp_path, "measurement_correspondence/v1", inputs).status == Status.PASSED


@pytest.mark.parametrize(
    "field,value",
    [
        ("value", 3),
        ("unit", "percent"),
        ("construct_id", "accuracy"),
        ("measurement_id", "other"),
        ("outcome", ref(b"other")),
    ],
)
def test_misreported_measurement_fails(tmp_path, field, value):
    report = {**reported(), field: value}
    finding = check(
        tmp_path,
        "measurement_correspondence/v1",
        {
            "measurement": measurement(),
            "reported": report,
            "artifact": b"result",
        },
    )
    assert finding.status == Status.FAILED
    assert field in finding.detail


def test_stale_outcome_and_unassessed_measurement(tmp_path):
    inputs = {"measurement": measurement(), "reported": reported(), "artifact": b"stale"}
    assert check(tmp_path, "measurement_correspondence/v1", inputs).status == Status.FAILED
    inputs["measurement"].update(status="unassessed", value=None, detail="Not measured")
    assert check(tmp_path, "measurement_correspondence/v1", inputs).status == Status.UNVERIFIED
    inputs["measurement"] = measurement()
    inputs["measurement"]["reference"] = measurement()["subject"]
    assert check(tmp_path, "measurement_correspondence/v1", inputs).status == Status.NOT_APPLICABLE


def test_controls_pass_and_reordering_is_neutral(tmp_path):
    inputs = {"control_plan": plan(), "control_results": controls()}
    assert check(tmp_path, "control_responses/v1", inputs).status == Status.PASSED
    inputs["control_results"].reverse()
    inputs["control_plan"]["controls"].reverse()
    assert check(tmp_path, "control_responses/v1", inputs).status == Status.PASSED


@pytest.mark.parametrize(
    "effect,outcome",
    [
        (-0.19, "missed"),
        (0.3, "wrong_direction"),
        (0, "detected"),
    ],
)
def test_controls_miss_wrong_direction_and_forged_success(tmp_path, effect, outcome):
    results = [detection(effect=effect, outcome=outcome), controls()[1]]
    assert (
        check(
            tmp_path,
            "control_responses/v1",
            {
                "control_plan": plan(),
                "control_results": results,
            },
        ).status
        == Status.FAILED
    )


def test_neutral_boundary_is_false_alarm(tmp_path):
    results = [detection(), detection("neutral", 0.2, "false_alarm")]
    assert (
        check(
            tmp_path,
            "control_responses/v1",
            {
                "control_plan": plan(),
                "control_results": results,
            },
        ).status
        == Status.FAILED
    )


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"effect": None, "n_paired_tasks": 0, "outcome": "no_data"}, Status.UNVERIFIED),
        ({"outcome": "error", "error": "Runner failed"}, Status.ERROR),
        ({"relevant": False}, Status.REQUIRES_REVIEW),
        ({"threshold": 0.1}, Status.FAILED),
        ({"expected_direction": "improve"}, Status.FAILED),
        ({"effect": float("nan")}, Status.ERROR),
    ],
)
def test_control_failure_modes(tmp_path, change, expected):
    results = controls()
    results[0].update(change)
    assert (
        check(
            tmp_path,
            "control_responses/v1",
            {
                "control_plan": plan(),
                "control_results": results,
            },
        ).status
        == expected
    )


def test_missing_duplicate_and_empty_controls(tmp_path):
    for results, expected in [([], Status.UNVERIFIED), ([detection()] * 2, Status.ERROR)]:
        assert (
            check(
                tmp_path,
                "control_responses/v1",
                {
                    "control_plan": plan(),
                    "control_results": results,
                },
            ).status
            == expected
        )
    invalid = plan()
    invalid["controls"] = [invalid["controls"][1]]
    assert (
        check(
            tmp_path,
            "control_responses/v1",
            {
                "control_plan": invalid,
                "control_results": controls(),
            },
        ).status
        == Status.ERROR
    )


@pytest.mark.parametrize(
    "verifier,inputs",
    [
        ("artifact_identity/v1", {"identity": b"not json", "artifact": b"result"}),
        (
            "measurement_correspondence/v1",
            {
                "measurement": b"not json",
                "reported": reported(),
                "artifact": b"result",
            },
        ),
        ("control_responses/v1", {"control_plan": plan(), "control_results": b"not json"}),
    ],
)
def test_malformed_evidence_is_error(tmp_path, verifier, inputs):
    assert check(tmp_path, verifier, inputs).status == Status.ERROR


def test_protocols_are_fresh_and_use_registered_checks():
    for factory in (evidence_protocol, computational_protocol, evaluation_protocol):
        protocol = factory(applies_to="custom-kind")
        assert all(
            r.applies_to == "custom-kind" and r.verifier in BUILTINS for r in protocol.requirements
        )
        protocol.requirements.clear()
        assert factory().requirements


def test_trusted_extension_and_cli(tmp_path, monkeypatch):
    module = tmp_path / "trusted_project.py"
    module.write_text(
        "from kestrel.verification import Verifier, Result, Status\n"
        "REGISTRY = {'review/v1': Verifier('human_reviewed', (), 'Needs a reviewer.', "
        "lambda _: Result(status=Status.PENDING, detail='Awaiting review.'))}\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    registry = project_registry("trusted_project:REGISTRY")
    assert "review/v1" in registry and set(BUILTINS) < registry.keys()
    project = tmp_path / "project.json"
    project.write_text(
        json.dumps(
            {
                "schema_version": "kestrel.verification_project/v1",
                "objective": "Review",
                "protocol": {
                    "id": "review",
                    "version": 1,
                    "requirements": [
                        {
                            "id": "review",
                            "obligation": "Review context",
                            "applies_to": "claim",
                            "verifier": "review/v1",
                        }
                    ],
                },
                "subjects": [{"id": "claim", "kind": "claim"}],
            }
        )
    )
    # Exercise the public CLI with a module on the normal Python search path.
    import os

    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "kestrel",
            "audit",
            str(project),
            "--json",
            "--registry",
            "trusted_project:REGISTRY",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["findings"][0]["status"] == "pending"
    run = subprocess.run(
        [sys.executable, "-m", "kestrel", "audit", str(project), "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert run.returncode == 2 and not run.stdout


@pytest.mark.parametrize("spec", ["bad", "x:y:z", "kestrel.verification.builtins:BUILTINS"])
def test_registry_rejects_bad_spec_or_builtin_override(spec):
    with pytest.raises(ValueError):
        project_registry(spec)
