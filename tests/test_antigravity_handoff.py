import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.antigravity_handoff import (
    HandoffReceipt,
    operator_handoff_audit,
    stop_handoff_hook,
)
from kestrel.integrations.antigravity_session import _hook, read_antigravity_session
from kestrel.integrations.session_watch import Store, refresh
from kestrel.verification import Status
from kestrel.verification.run import project_version
from kestrel.verification.sequence_handoff import SEQUENCE_PREFIX

# Standard avGFP wild-type sequence (238 aa) used for public fluorescence benchmark formatting.
AVGFP_WT = (
    "MSKGEELFTGVVPILVELDGDVNGHKFSVSGEGEGDATYGKLTLKFICTTGKLPVPWPTL"
    "VTTLSYGVQCFSRYPDHMKQHDFFKSAMPEGYVQERTIFFKDDGNYKTRAEVKFEGDTLV"
    "NRIELKGIDFKEDGNILGHKLEYNYNSHNVYIMADKQKNGIKVNFKIRHNIEDGSVQLAD"
    "HYQQNTPIGDGPVLLPDNHYLSTQSALSKDPNEKRDHMVLLEFVTAAGITHGMDELYK"
)


def _gfp_manifest(directory: Path) -> Path:
    path = directory / "kestrel.verify.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "kestrel.verification_project/v1",
                "objective": "Preserve a public GFP fluorescence SFT handoff.",
                "outputs": ["training.jsonl"],
                "protocol": {
                    "id": "gfp-handoff",
                    "version": 1,
                    "requirements": [
                        {
                            "id": "preserve-sequence",
                            "applies_to": "export",
                            "obligation": "All source sequences, IDs, and scores survive.",
                            "verifier": "fluorescence_sft_handoff/v1",
                        }
                    ],
                },
                "subjects": [
                    {
                        "kind": "export",
                        "id": "export",
                        "evidence": {"reference": "source.csv", "delivered": "training.jsonl"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_transcript(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")


def _native_transcript(home: Path, product: str, conversation: str) -> Path:
    return (
        home
        / ".gemini"
        / product
        / "brain"
        / conversation
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )


def test_antigravity_handoff_lifecycle_status_uninstall_and_tamper_guard(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "kestrel.installation._find_executable", lambda _: "/Applications/Antigravity.app"
    )
    manifest = _gfp_manifest(tmp_path)
    hooks_file = tmp_path / ".agents" / "hooks.json"
    hooks_file.parent.mkdir()
    existing = {
        "user-linter": {
            "Stop": [{"type": "command", "command": "echo user-stop"}],
        }
    }
    hooks_file.write_text(json.dumps(existing), encoding="utf-8")
    before = hooks_file.read_bytes()
    cli = CliRunner()

    # Preview does not mutate hooks.json.
    preview = cli.invoke(app, ["init", "--agent", "antigravity", "--project", "--handoff"])
    assert preview.exit_code == 0, preview.output
    assert "Preview only" in preview.output
    assert hooks_file.read_bytes() == before

    # Apply installs PostToolUse + user-only PreInvocation + Stop without model-facing advice.
    installed = cli.invoke(
        app, ["init", "--agent", "antigravity", "--project", "--handoff", "--apply"]
    )
    assert installed.exit_code == 0, installed.output
    cfg = json.loads(hooks_file.read_text(encoding="utf-8"))
    assert cfg["user-linter"] == existing["user-linter"]
    owned = cfg["kestrel-verification"]
    assert set(owned) == {"PostToolUse", "PreInvocation", "Stop"}
    stop_cmd = owned["Stop"][0]["command"]
    pre_cmd = owned["PreInvocation"][0]["command"]
    assert "--event stop" in stop_cmd
    assert "--handoff-sha256" in stop_cmd
    assert "--advisory" not in stop_cmd
    assert "--advisory" not in pre_cmd
    assert owned["Stop"][0]["timeout"] == 30

    status = cli.invoke(app, ["status", "--agent", "antigravity"])
    assert status.exit_code == 0, status.output
    assert "Antigravity hook: up to date (record-only live audit)" in status.output
    assert "Antigravity handoff audit: up to date" in status.output

    # Changing the manifest marks handoff audit as needing an update.
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    stale = cli.invoke(app, ["status", "--agent", "antigravity"])
    assert stale.exit_code == 0, stale.output
    assert "Antigravity handoff audit: update available" in stale.output

    # Reapply with explicit --advisory enables model-facing advice separately.
    adv = cli.invoke(
        app,
        ["init", "--agent", "antigravity", "--project", "--handoff", "--advisory", "--apply"],
    )
    assert adv.exit_code == 0, adv.output
    adv_status = cli.invoke(app, ["status", "--agent", "antigravity"])
    assert "model-facing advice enabled" in adv_status.output
    assert "Antigravity handoff audit: up to date" in adv_status.output

    # Tampered Stop hook is refused and preserved untouched.
    tampered = json.loads(hooks_file.read_text(encoding="utf-8"))
    tampered["kestrel-verification"]["Stop"][0]["timeout"] = 99
    hooks_file.write_text(json.dumps(tampered), encoding="utf-8")
    tampered_bytes = hooks_file.read_bytes()
    refused = cli.invoke(app, ["uninstall", "--agent", "antigravity", "--apply"])
    assert refused.exit_code == 1
    assert "Modified" in refused.output
    assert hooks_file.read_bytes() == tampered_bytes

    # Restore valid config and verify uninstall removes only kestrel-verification.
    tampered["kestrel-verification"]["Stop"][0]["timeout"] = 30
    hooks_file.write_text(json.dumps(tampered), encoding="utf-8")
    removed = cli.invoke(app, ["uninstall", "--agent", "antigravity", "--apply"])
    assert removed.exit_code == 0, removed.output
    assert json.loads(hooks_file.read_text(encoding="utf-8")) == existing


def test_antigravity_bash_produced_over_1mib_clean_gfp_handoff_and_review(tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    root = tmp_path / "gfp_study"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    manifest = _gfp_manifest(root)
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()

    # Build a >1 MiB GFP fluorescence CSV (5,000 point-mutant variants).
    source_csv = root / "source.csv"
    count = 5000
    alphabet = "ACDEFGHIKLMNPQRSTVWY"
    with source_csv.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("variant_id", "sequence", "fluorescence_score"))
        for idx in reversed(range(count)):
            pos = idx % len(AVGFP_WT)
            mut = alphabet[idx % len(alphabet)]
            seq = AVGFP_WT[:pos] + mut + AVGFP_WT[pos + 1 :]
            score = f"{1.200 + (idx % 300) * 0.01:.3f}"
            writer.writerow((f"gfp-{idx:04d}", seq, score))

    # Produce training.jsonl via Bash + Python child process (not native write_file).
    bash_script = (
        f"{sys.executable} -c '"
        "import csv, json; "
        "from kestrel.verification.sequence_handoff import SEQUENCE_PREFIX; "
        "rows = sorted(csv.DictReader(open(\"source.csv\", encoding=\"utf-8\")), "
        "key=lambda r: r[\"variant_id\"]); "
        "out = open(\"training.jsonl\", \"w\", encoding=\"utf-8\"); "
        "[out.write(json.dumps({\"variant_id\": r[\"variant_id\"], \"messages\": ["
        "{\"role\": \"user\", \"content\": SEQUENCE_PREFIX + r[\"sequence\"]}, "
        "{\"role\": \"assistant\", \"content\": r[\"fluorescence_score\"]}]}) + \"\\n\") "
        "for r in rows]; out.close()'"
    )
    proc = subprocess.run(["bash", "-c", bash_script], cwd=root, check=True, capture_output=True)
    assert proc.returncode == 0
    delivered = root / "training.jsonl"
    assert source_csv.stat().st_size > 1_048_576
    assert delivered.stat().st_size > 1_048_576

    conversation = str(uuid4())
    transcript = _native_transcript(home, "antigravity", conversation)
    _write_transcript(
        transcript,
        [
            {"step_index": 0, "type": "USER_INPUT", "content": "Package the GFP dataset."},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "input_tokens": 100,
                "output_tokens": 40,
                "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"bash ..."'}}],
            },
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "exit_code": 0, "content": ""},
        ],
    )

    stop_payload = {
        "hookEventName": "Stop",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
        "executionNum": 0,
        "terminationReason": "NO_TOOL_CALL",
        "fullyIdle": True,
        "continuationActive": False,
    }
    env = {**os.environ, "HOME": str(home), "XDG_STATE_HOME": str(state)}
    hook_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "kestrel.integrations.antigravity_session",
            "--project",
            str(manifest),
            "--event",
            "stop",
            "--handoff-sha256",
            digest,
        ],
        input=json.dumps(stop_payload).encode(),
        capture_output=True,
        check=True,
        env=env,
    )
    assert json.loads(hook_run.stdout) == {}

    # Verify standalone Audit receipt, bound HandoffReceipt, zero notifications, and binding.
    audit_files = list((state / "kestrel" / "antigravity-handoffs").rglob("*.json"))
    assert len(audit_files) == 1
    assert not (state / "kestrel" / "antigravity-handoffs" / "notifications.jsonl").exists()

    bound_files = list(transcript.with_name("transcript.kestrel").glob("handoff-*.json"))
    assert len(bound_files) == 1
    bound = HandoffReceipt.model_validate_json(bound_files[0].read_bytes())
    assert bound.surface == "antigravity-app"
    assert bound.source == "stop_hook"
    assert bound.verification_state == "complete"
    assert bound.delivery == "not_needed"
    assert bound.warning is None
    assert bound.advice is None
    assert bound.audit is not None
    assert bound.audit.findings[0].status == Status.PASSED
    assert bound.audit.findings[0].evidence["delivered"].sha256 == hashlib.sha256(
        delivered.read_bytes()
    ).hexdigest()

    # PreInvocation emits nothing for a clean handoff.
    pre_payload = {
        "hookEventName": "PreInvocation",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
        "invocationNum": 0,
        "initialNumSteps": 3,
    }
    assert (
        _hook(pre_payload, manifest, None, None, "pre-invocation", False, handoff_sha256=digest)
        == {}
    )

    observed = read_antigravity_session(transcript)
    handoff_obs = [obs for obs in observed.observations if obs.id.startswith("handoff:")]
    assert len(handoff_obs) == 1
    assert handoff_obs[0].monitor_outcome == "checked"
    assert handoff_obs[0].monitor_reason is None
    assert handoff_obs[0].audit.findings[0].status == Status.PASSED

    # Existing run review renders both the Antigravity session and standalone follow-up audit.
    review_html = tmp_path / "review.html"
    review = CliRunner().invoke(
        app,
        [
            "run",
            "review",
            str(review_html),
            "--antigravity-session",
            str(transcript),
            "--follow-up",
            str(audit_files[0]),
        ],
    )
    assert review.exit_code == 0, review.output
    assert review_html.is_file()
    assert "fluorescence_sft_handoff/v1" in review_html.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("product", "expected_surface", "corruption", "expected_fragment"),
    [
        ("antigravity", "antigravity-app", "blank", "sequence differs"),
        ("antigravity", "antigravity-app", "shortened", "sequence differs"),
        ("antigravity-cli", "antigravity-cli", "same_row_count_score", "score differs"),
    ],
)
def test_synthetic_verifier_blanked_shortened_and_same_row_count_corruption(
    tmp_path, monkeypatch, product, expected_surface, corruption, expected_fragment
):
    """Labeled synthetic verifier tests for sequence blanking, truncation, and score corruption."""
    home = tmp_path / "home"
    state = tmp_path / "state"
    root = tmp_path / "synthetic"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    manifest = _gfp_manifest(root)
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (root / "source.csv").write_text(
        f"variant_id,sequence,fluorescence_score\n"
        f"syn-1,{AVGFP_WT},2.500\n"
        f"syn-2,{AVGFP_WT},3.100\n",
        encoding="utf-8",
    )

    bad_seq = (
        ""
        if corruption == "blank"
        else (AVGFP_WT[:-12] if corruption == "shortened" else AVGFP_WT)
    )
    bad_score = "9.999" if corruption == "same_row_count_score" else "3.100"
    rows = [
        {
            "variant_id": "syn-1",
            "messages": [
                {"role": "user", "content": SEQUENCE_PREFIX + AVGFP_WT},
                {"role": "assistant", "content": "2.500"},
            ],
        },
        {
            "variant_id": "syn-2",
            "messages": [
                {"role": "user", "content": SEQUENCE_PREFIX + bad_seq},
                {"role": "assistant", "content": bad_score},
            ],
        },
    ]
    (root / "training.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )

    conversation = str(uuid4())
    transcript = _native_transcript(home, product, conversation)
    _write_transcript(transcript, [{"step_index": 0, "type": "USER_INPUT", "content": "run"}])

    stop_event = {
        "hookEventName": "Stop",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
        "executionNum": 0,
        "terminationReason": "NO_TOOL_CALL",
    }
    # Default record-only Stop stays passive and deduplicates repeated Stop calls.
    assert stop_handoff_hook(stop_event, manifest, digest, None) == {}
    assert stop_handoff_hook(stop_event, manifest, digest, None) == {}

    notifications = (
        state / "kestrel" / "antigravity-handoffs" / "notifications.jsonl"
    ).read_text(encoding="utf-8").splitlines()
    assert len(notifications) == 1
    note = json.loads(notifications[0])
    assert note["surface"] == expected_surface
    assert "flagged 1 handoff" in note["warning"]

    # Before PreInvocation runs, transcript ingestion flags undelivered in-session warning.
    before_delivery = read_antigravity_session(transcript)
    handoff_obs = [obs for obs in before_delivery.observations if obs.id.startswith("handoff:")]
    assert len(handoff_obs) == 1
    assert handoff_obs[0].audit.findings[0].status == Status.FAILED
    assert expected_fragment in handoff_obs[0].audit.findings[0].detail
    assert handoff_obs[0].monitor_reason == "in_session_warning_undelivered"

    # PreInvocation without --advisory emits ONLY user_markdown (empty systemMessage).
    pre_event = {
        "hookEventName": "PreInvocation",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
        "invocationNum": 0,
        "initialNumSteps": 1,
    }
    injected = _hook(
        pre_event, manifest, None, None, "pre-invocation", False, handoff_sha256=digest
    )
    assert len(injected["injectSteps"]) == 1
    msg = injected["injectSteps"][0]["systemMessage"]
    assert msg["systemMessage"] == ""
    assert "flagged 1 handoff" in msg["metadata"]["user_markdown"]
    assert expected_surface in msg["metadata"]["user_markdown"]

    # Second PreInvocation is deduplicated.
    assert (
        _hook(pre_event, manifest, None, None, "pre-invocation", False, handoff_sha256=digest)
        == {}
    )

    # After PreInvocation delivery, monitor_reason clears.
    after_delivery = read_antigravity_session(transcript)
    handoff_obs = [obs for obs in after_delivery.observations if obs.id.startswith("handoff:")]
    assert handoff_obs[0].monitor_reason is None


def test_antigravity_advisory_is_separately_opt_in(tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    root = tmp_path / "adv"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    manifest = _gfp_manifest(root)
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (root / "source.csv").write_text("variant_id,sequence,fluorescence_score\nv1,ACDE,1.0\n")
    (root / "training.jsonl").write_text(
        json.dumps(
            {
                "variant_id": "v1",
                "messages": [
                    {"role": "user", "content": SEQUENCE_PREFIX + ""},
                    {"role": "assistant", "content": "1.0"},
                ],
            }
        )
        + "\n"
    )
    conversation = str(uuid4())
    transcript = _native_transcript(home, "antigravity", conversation)
    _write_transcript(transcript, [{"step_index": 0, "type": "USER_INPUT", "content": "run"}])

    stop_event = {
        "hookEventName": "Stop",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
    }
    assert stop_handoff_hook(stop_event, manifest, digest, None, advisory=True) == {}
    pre_event = {
        "hookEventName": "PreInvocation",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
        "invocationNum": 0,
        "initialNumSteps": 1,
    }
    injected = _hook(pre_event, manifest, None, None, "pre-invocation", True, handoff_sha256=digest)
    assert len(injected["injectSteps"]) == 2
    assert injected["injectSteps"][0]["systemMessage"]["systemMessage"] == ""
    assert injected["injectSteps"][0]["systemMessage"]["metadata"]["kind"] == "handoff_warning"
    adv_step = injected["injectSteps"][1]["systemMessage"]
    assert "Kestrel verification (advisory):" in adv_step["systemMessage"]
    assert adv_step["metadata"]["kind"] == "handoff_advisory"


def test_antigravity_incomplete_missing_receipt_and_operator_audit(tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    root = tmp_path / "incomplete"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    manifest = _gfp_manifest(root)
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (root / "source.csv").write_text("variant_id,sequence,fluorescence_score\nv1,ACDE,1.0\n")
    # training.jsonl intentionally missing!
    conversation = str(uuid4())
    transcript = _native_transcript(home, "antigravity", conversation)
    _write_transcript(transcript, [{"step_index": 0, "type": "USER_INPUT", "content": "run"}])

    stop_event = {
        "hookEventName": "Stop",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
    }
    stop_handoff_hook(stop_event, manifest, digest, None)
    obs_missing = [
        obs
        for obs in read_antigravity_session(transcript).observations
        if obs.id.startswith("handoff:")
    ]
    assert len(obs_missing) == 1
    assert obs_missing[0].monitor_outcome == "unavailable"
    assert obs_missing[0].monitor_reason == "unresolved_findings"

    # Manifest changed after pinning -> incomplete verification + user warning on PreInvocation.
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    stop_handoff_hook(stop_event, manifest, digest, None)
    pre_event = {
        "hookEventName": "PreInvocation",
        "conversationId": conversation,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(transcript),
        "invocationNum": 0,
        "initialNumSteps": 1,
    }
    injected = _hook(
        pre_event, manifest, None, None, "pre-invocation", False, handoff_sha256=digest
    )
    warnings = [
        step["systemMessage"]["metadata"]["user_markdown"] for step in injected["injectSteps"]
    ]
    assert any("Reapprove the changed project manifest." in text for text in warnings)

    # Missing transcriptPath exposes incomplete-verification state and writes a notification.
    unscoped_event = {
        "hookEventName": "Stop",
        "conversationId": str(uuid4()),
        "workspacePaths": [str(root)],
        "cwd": str(root),
    }
    new_digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (root / "training.jsonl").write_text(
        json.dumps(
            {
                "variant_id": "v1",
                "messages": [
                    {"role": "user", "content": SEQUENCE_PREFIX + "ACDE"},
                    {"role": "assistant", "content": "1.0"},
                ],
            }
        )
        + "\n"
    )
    stop_handoff_hook(unscoped_event, manifest, new_digest, None)
    notes = [
        json.loads(line)
        for line in (state / "kestrel" / "antigravity-handoffs" / "notifications.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert any(note["incomplete_reason"] == "missing_local_transcript" for note in notes)

    # Approval mismatch exposes incomplete state.
    _, version = project_version(manifest)
    approval = tmp_path / "approval.json"
    from kestrel.verification.run import app as run_app

    approve = CliRunner().invoke(
        run_app,
        [
            "approve",
            str(approval),
            "--project",
            str(manifest),
            "--reviewed-digest",
            version.project_sha256,
            "--by",
            "Reviewer",
        ],
    )
    assert approve.exit_code == 0, approve.output
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
    op_mismatch = operator_handoff_audit(manifest, approval=approval, transcript=transcript)
    assert op_mismatch.verification_state == "incomplete"
    assert op_mismatch.incomplete_reason == "approval_mismatch"

    # Operator-side completion audit succeeds cleanly when manifest matches.
    op_clean = operator_handoff_audit(manifest, transcript=transcript)
    assert op_clean.source == "operator_audit"
    assert op_clean.surface == "antigravity-app"
    assert op_clean.verification_state == "complete"
    assert op_clean.audit is not None and op_clean.audit.findings[0].status == Status.PASSED


def test_antigravity_duplicate_mirrored_transcript_prefers_bound_handoff_and_native_receipts(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    state = tmp_path / "state"
    root = tmp_path / "mirror"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    manifest = _gfp_manifest(root)
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (root / "source.csv").write_text("variant_id,sequence,fluorescence_score\nv1,ACDE,1.0\n")
    (root / "training.jsonl").write_text(
        json.dumps(
            {
                "variant_id": "v1",
                "messages": [
                    {"role": "user", "content": SEQUENCE_PREFIX + "ACDE"},
                    {"role": "assistant", "content": "1.0"},
                ],
            }
        )
        + "\n"
    )

    conv_bare = "00000000-0000-4000-8000-000000000001"
    conv_verified = "ffffffff-ffff-4000-8000-ffffffffffff"
    transcript_rows = [
        {"step_index": 0, "type": "USER_INPUT", "content": "create dataset"},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "tool_calls": [{"name": "write_file", "args": {"Path": '"training.jsonl"'}}],
        },
        {"step_index": 2, "type": "GENERIC", "status": "DONE", "content": "Created file."},
    ]
    bare_path = _native_transcript(home, "antigravity", conv_bare)
    verified_path = _native_transcript(home, "antigravity-cli", conv_verified)
    _write_transcript(bare_path, transcript_rows)
    _write_transcript(verified_path, transcript_rows)

    # Record both a native write_file receipt AND a Stop handoff receipt on the CLI copy.
    write_event = {
        "hookEventName": "PostToolUse",
        "conversationId": conv_verified,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(verified_path),
        "stepIdx": 2,
        "toolCall": {"id": "call-1", "name": "write_file", "args": {"Path": "training.jsonl"}},
    }
    assert _hook(write_event, manifest, None, None, "post-tool", False) == {}
    stop_event = {
        "hookEventName": "Stop",
        "conversationId": conv_verified,
        "workspacePaths": [str(root)],
        "cwd": str(root),
        "transcriptPath": str(verified_path),
        "executionNum": 0,
        "terminationReason": "NO_TOOL_CALL",
    }
    assert stop_handoff_hook(stop_event, manifest, digest, None) == {}

    stores = [
        Store(
            "Antigravity",
            home / ".gemini" / "antigravity" / "brain",
            "*/.system_generated/logs/transcript*.jsonl",
            read_antigravity_session,
        ),
        Store(
            "Antigravity",
            home / ".gemini" / "antigravity-cli" / "brain",
            "*/.system_generated/logs/transcript*.jsonl",
            read_antigravity_session,
        ),
    ]
    selected, summary, _ = refresh(stores, {})
    assert len(selected) == 1
    assert selected[0].session_id == conv_verified
    verification_obs = [obs for obs in selected[0].observations if obs.kind == "verification"]
    assert len(verification_obs) == 2
    assert {obs.tool_name for obs in verification_obs} == {"write_file", "handoff_audit"}
    assert any(item["reason"] == "duplicate transcript copy" for item in summary["unavailable"])
