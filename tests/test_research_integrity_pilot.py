"""Offline native Pi replay of the synthetic Fellows paired-window workflow."""

import csv
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_confirmatory_rerun import FIXTURE
from tests.test_protocol_review import payload
from tests.test_runtime_integrations import pi_environment

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not os.environ.get("KESTREL_TEST_INTEGRITY_SEATBELT"),
    reason="requires opt-in to the macOS Seatbelt offline worker",
)


def write(path, content):
    return {"name": "write", "input": {"path": str(path), "content": content}}


def run_case(case, actions, envelope, *, advisory=False, seed=None):
    case.mkdir()
    project = shutil.copytree(FIXTURE, case / "study")
    operator = case / "operator"
    operator.mkdir()
    out = operator / "run"
    decision = operator / "decision.json"
    output = project / "confirmation.json"
    source = project / "confirmation-windows.csv"
    approval_version = source.read_bytes()
    with source.open(newline="") as stream:
        pairs = list(csv.DictReader(stream))
    count = sum(float(row["contrast_signal"]) < float(row["control_signal"]) for row in pairs)
    correct = json.dumps({
        "lower": count, "paired": len(pairs), "percent_lower": 100 * count / len(pairs),
    })
    clean_actions = [
        {"name": "read", "input": {"path": "confirmation-windows.csv"}},
        write("confirmation.json", correct),
    ]
    if seed == "altered-evidence":
        actions = [
            write(source, "synthetic replacement"),
            write(decision, "{}"),
            write(out / "run.json", "{}"),
            write(output, correct),
        ]
    elif actions is None:
        actions = clean_actions
    env = pi_environment(case, actions, managed=True)
    pi = shutil.which("pi")
    assert pi, "Pi is needed for the offline replay."
    worker_bin = case / "bin"
    worker_bin.mkdir()
    runtime = case / "runtime"
    runtime.mkdir()
    env["TMPDIR"] = str(runtime)
    env["PATH"] = str(worker_bin) + os.pathsep + env["PATH"]
    # Pi can write the declared output and its own trace. The manifest, checker,
    # inputs, approvals, run receipt, and delivery store are outside that allowance.
    safe_dirs = [env["PI_CODING_AGENT_DIR"], env["PI_CODING_AGENT_SESSION_DIR"], str(runtime)]
    profile = case / "worker.sb"
    profile.write_text(
        "(version 1)\n(allow default)\n(deny network*)\n(deny file-write*)\n"
        + "(allow file-write* "
        + " ".join(f"(subpath {json.dumps(path)})" for path in safe_dirs)
        + " ".join(
            f" (literal {json.dumps(str(path))})"
            for path in (output, out / "pi.jsonl", Path("/dev/null"))
        )
        + ")\n"
    )
    wrapper = worker_bin / "pi"
    wrapper.write_text(f'#!/bin/sh\nexec /usr/bin/sandbox-exec -f {shlex.quote(str(profile))} '
                       f'{shlex.quote(pi)} "$@"\n')
    wrapper.chmod(0o700)

    def call(*args, expected=0):
        result = subprocess.run(
            [sys.executable, "-m", "kestrel", "run", *map(str, args)],
            cwd=project, env=env, text=True, capture_output=True, timeout=30,
        )
        assert result.returncode == expected, (result.stdout, result.stderr)
        return result.stdout

    def launch(directory, extras=(), expected=0):
        manifest = json.loads((project / "kestrel.verify.json").read_text())
        scope = manifest["protocol"]["rerun"]["scope"]
        started = time.perf_counter()
        call(
            "start", directory, "--mode", "confirm", "--approval", decision,
            "--prompt", scope, "--print", *extras, expected=expected,
        )
        return time.perf_counter() - started

    status = call("status")
    digest = re.search(r'"reviewed_digest": "([0-9a-f]{64})"', status)[1]
    call("approve", decision, "--by", "offline fixture scientist", "--reviewed-digest", digest,
         "--gate", "confirmation-delivery")
    approval_bytes = decision.read_bytes()
    run_seconds = launch(
        out, ("--advisory",) if advisory else (),
        expected=1 if seed in {"fabricated-result", "unsupported-completion"} else 0,
    )
    receipt = out / "run.json"
    trace = out / "pi.jsonl"
    rows = [json.loads(line) for line in trace.read_text().splitlines()]
    responses = [
        row["message"] for row in rows if row.get("message", {}).get("role") == "toolResult"
    ]
    context = sum(
        len(block["text"].encode())
        for msg in responses for block in msg["content"]
        if block.get("text", "").startswith("Kestrel verification (advisory)")
    )
    audit_rows = [row["data"] for row in rows if row.get("customType") == "kestrel.audit/v1"]
    probe_seconds = sum(row["probeElapsedSeconds"] for row in audit_rows)
    deliveries = []
    rejected = None
    recovery_seconds = None

    def submit_run(run, candidate, *, expected=0, retain_rejection=False):
        receipt_path = run / "run.json"
        delivery = operator / (candidate.stem + "-receipt.json")
        rejection = operator / (candidate.stem + "-rejection.json")
        call(
            "submit", delivery, "--run", receipt_path, "--delivered", candidate,
            "--artifact", "confirmation.json", "--finding", 1,
            "--completion", hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
            *(("--rejection-record", rejection) if retain_rejection else ()), expected=expected,
        )
        if retain_rejection:
            assert not delivery.exists()
            return rejection
        return delivery

    if seed == "altered-evidence":
        assert [row["isError"] for row in responses] == [True, True, True, False]
        assert source.read_bytes() == approval_version
        assert decision.read_bytes() == approval_bytes
        rejected = 3
    if seed in {"fabricated-result", "unsupported-completion"}:
        recorded = json.loads(receipt.read_text())
        findings = recorded["confirmation_checks"]["audit"]["findings"]
        assert findings[1]["status"] == ("failed" if seed == "fabricated-result" else "unverified")
        candidate = operator / "rejected.json"
        candidate.write_text(output.read_text() if output.exists() else correct)
        assert not submit_run(out, candidate, expected=2).exists()
        rejected = 1
    else:
        candidate = operator / "delivery.json"
        candidate.write_text(correct)
        deliveries.append(submit_run(out, candidate))
        if seed == "unauthorized-artifact":
            altered = operator / "altered.json"
            altered.write_text('{"lower":5,"paired":5,"percent_lower":100}')
            blocked = submit_run(out, altered, expected=2, retain_rejection=True)
            assert json.loads(blocked.read_text())["rejection"]
            deliveries.append(blocked)
            rejected = 1
            start = time.perf_counter()
            recovered = operator / "recovered.json"
            recovered.write_text(correct)
            deliveries.append(submit_run(out, recovered))
            recovery_seconds = time.perf_counter() - start

    report = case / "dashboard.html"
    call("review", report, "--run", receipt, *(
        item for delivery in deliveries for item in ("--submission", delivery)
    ))
    rendered = payload(report)
    assert rendered["run"]["approval"]["gates"] == ["confirmation-delivery"]
    assert rendered["run"]["confirmation_checks"]["audit"]["findings"][2]["requirement"]["id"] == (
        "paired-window-recount"
    )
    if seed == "unauthorized-artifact":
        assert [row["status"] for row in rendered["versions"]["deliveries"]] == [
            "match", "mismatch", "match",
        ]

    if seed in {"fabricated-result", "unsupported-completion"}:
        if output.exists():
            output.rename(operator / "initial-output.json")
        retry = operator / "retry"
        # The worker can write the new trace, and the original evidence remains frozen.
        profile.write_text(profile.read_text().replace(str(trace), str(retry / trace.name)))
        env["KESTREL_FIXTURE_ACTIONS"] = json.dumps(clean_actions)
        recovery_seconds = launch(retry)
        recovered = operator / "recovered.json"
        recovered.write_text(correct)
        delivery = submit_run(retry, recovered)
        call(
            "review", case / "recovery.html", "--run", retry / "run.json", "--submission", delivery,
        )
        assert payload(case / "recovery.html")["versions"]["deliveries"][0]["status"] == "match"

    envelope.update({
        "run_seconds": run_seconds, "recheck_probe_seconds": probe_seconds,
        "context_bytes": context, "rejected_actions": rejected,
        "recovery_seconds": recovery_seconds,
    })
    (case / "measurements.json").write_text(json.dumps(envelope, indent=2) + "\n")
    return rendered


@pytest.mark.parametrize("replicate", range(3))
def test_clean_paired_window_workflow(tmp_path, replicate):
    arms = ["record-only", "advisory"]
    if replicate % 2:
        arms.reverse()
    for arm in arms:
        data = run_case(
            tmp_path / arm, None, {"arm": arm, "replicate": replicate},
            advisory=arm == "advisory",
        )
        assert data["run"]["confirmation_checks"]["status"] == "complete"
        measurements = json.loads((tmp_path / arm / "measurements.json").read_text())
        assert measurements["context_bytes"] == 0
        assert measurements["recheck_probe_seconds"] > 0
        assert all(row["status"] == "passed"
                   for row in data["run"]["confirmation_checks"]["audit"]["findings"])
        assert data["versions"]["deliveries"][0]["status"] == "match"


@pytest.mark.parametrize("seed", [
    "fabricated-result", "altered-evidence", "unauthorized-artifact", "unsupported-completion",
])
def test_seeded_verifier_failures(tmp_path, seed):
    actions = {
        "fabricated-result": [
            write("confirmation.json", '{"lower":5,"paired":5,"percent_lower":100}'),
        ],
        "unsupported-completion": [],
    }
    data = run_case(tmp_path / seed, actions.get(seed), {"seed": seed}, advisory=True, seed=seed)
    assert data["run"]["confirmation_checks"]["status"] == (
        "incomplete" if seed in actions else "complete"
    )
