"""Record project-scoped Antigravity handoff audits with optional user-only warnings."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field

from kestrel.integrations.advice import advisory_text
from kestrel.integrations.claude_handoff import save_receipt
from kestrel.models.common import StrictModel
from kestrel.verification import Audit, Project, Status, audit
from kestrel.verification.builtins import BUILTINS

HANDOFF_SCHEMA = "kestrel.antigravity_handoff/v1"
_INCOMPLETE = "Kestrel verification incomplete."
_PRODUCTS: dict[str, Literal["antigravity-app", "antigravity-cli", "antigravity-ide"]] = {
    "antigravity": "antigravity-app",
    "antigravity-cli": "antigravity-cli",
    "antigravity-ide": "antigravity-ide",
}

Surface = Literal["antigravity-app", "antigravity-cli", "antigravity-ide", "unknown"]
VerificationState = Literal["complete", "incomplete"]
DeliveryState = Literal[
    "not_needed", "pending_user_markdown", "kestrel_notification", "unavailable"
]


class HandoffReceipt(StrictModel):
    schema_version: Literal["kestrel.antigravity_handoff/v1"] = HANDOFF_SCHEMA
    conversation: str
    surface: Surface
    source: Literal["stop_hook", "operator_audit"]
    execution_num: int | None = Field(default=None, ge=0)
    termination_reason: str | None = None
    recorded_at: str
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    audit_path: str | None = None
    audit: Audit | None = None
    verification_state: VerificationState
    incomplete_reason: str | None = None
    warning: str | None = None
    advice: str | None = None
    delivery: DeliveryState


def detect_surface(transcript_path: object, conversation: str) -> tuple[Surface, Path | None]:
    """Identify the Antigravity product surface and native transcript path when trusted."""
    if not isinstance(transcript_path, str) or not transcript_path:
        return "unknown", None
    transcript = Path(transcript_path)
    if not transcript.is_absolute() or transcript.name not in {
        "transcript.jsonl",
        "transcript_full.jsonl",
    }:
        return "unknown", None
    home = Path.home()
    for product, surface in _PRODUCTS.items():
        expected = (
            home / ".gemini" / product / "brain" / conversation / ".system_generated" / "logs"
        )
        if transcript.parent == expected:
            return surface, transcript
    return "unknown", None


def _native_receipt_dir(transcript: Path | None, root: Path) -> Path | None:
    if transcript is None:
        return None
    receipts = transcript.with_name("transcript.kestrel")
    if receipts.is_symlink() or receipts.parent.is_symlink():
        return None
    resolved_abs = Path(os.path.abspath(receipts))
    if resolved_abs.is_relative_to(root):
        return None
    receipts.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not stat.S_ISDIR(receipts.lstat().st_mode) or receipts.resolve() != receipts:
        return None
    return receipts


def _state_root() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser()
    return base / "kestrel" / "antigravity-handoffs"


def _audit_fingerprint(result: Audit) -> str:
    payload = result.model_dump(mode="json", exclude={"elapsed_seconds"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _error_fingerprint(conversation: str, reason: str, manifest_sha256: str) -> str:
    payload = {
        "conversation": conversation,
        "incomplete_reason": reason,
        "manifest_sha256": manifest_sha256,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _record_notification(receipt: HandoffReceipt) -> None:
    """Append a deduplicated Kestrel-owned notification record when a warning exists."""
    if not receipt.warning:
        return
    state = _state_root()
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    marker_dir = state / ".notified"
    marker_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    marker = marker_dir / f"{receipt.conversation}-{receipt.fingerprint}.json"
    try:
        with marker.open("x", encoding="utf-8") as stream:
            stream.write(receipt.recorded_at)
    except FileExistsError:
        return
    entry = {
        "recorded_at": receipt.recorded_at,
        "conversation": receipt.conversation,
        "surface": receipt.surface,
        "source": receipt.source,
        "verification_state": receipt.verification_state,
        "incomplete_reason": receipt.incomplete_reason,
        "fingerprint": receipt.fingerprint,
        "audit_path": receipt.audit_path,
        "warning": receipt.warning,
    }
    with (state / "notifications.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")


def _write_bound_receipt(receipts_dir: Path | None, receipt: HandoffReceipt) -> Path | None:
    if receipts_dir is None:
        return None
    target = receipts_dir / f"handoff-{receipt.fingerprint}.json"
    if target.exists():
        return target
    save_receipt(target, receipt.model_dump(mode="json"))
    return target


def _evaluate_handoff(
    *,
    manifest: Path,
    expected_sha256: str | None,
    approval: Path | None,
    conversation: str,
    surface: Surface,
    source: Literal["stop_hook", "operator_audit"],
    execution_num: int | None,
    termination_reason: str | None,
    receipts_dir: Path | None,
    advisory: bool,
) -> HandoffReceipt:
    now = datetime.now(UTC).isoformat()
    actual_sha256 = "0" * 64
    result: Audit | None = None
    audit_path: Path | None = None
    incomplete_reason: str | None = None
    warning: str | None = None
    advice: str | None = None

    try:
        if manifest.resolve() != manifest:
            raise ValueError("The handoff manifest path changed.")
        data = manifest.read_bytes()
        actual_sha256 = hashlib.sha256(data).hexdigest()
        if expected_sha256 is not None and actual_sha256 != expected_sha256:
            incomplete_reason = "manifest_changed"
            warning = f"{_INCOMPLETE} Reapprove the changed project manifest."
        else:
            project = Project.model_validate_json(data)
            if approval is not None:
                from kestrel.verification.run import check_approval, project_version

                _, version = project_version(manifest)
                check_approval(approval, manifest, version)
                if manifest.read_bytes() != data:
                    raise ValueError("The approved handoff manifest changed during capture.")
            if not project.outputs:
                incomplete_reason = "no_declared_outputs"
                warning = f"{_INCOMPLETE} No project outputs are declared."
            else:
                result = audit(project, manifest.parent, BUILTINS)
    except (OSError, RuntimeError, ValueError):
        if incomplete_reason is None:
            incomplete_reason = "approval_mismatch" if approval is not None else "audit_unavailable"
            warning = f"{_INCOMPLETE} Kestrel could not record the handoff audit."

    if result is not None:
        fingerprint = _audit_fingerprint(result)
        workspace = hashlib.sha256(os.fsencode(manifest.parent)).hexdigest()
        directory = _state_root() / workspace / conversation
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        audit_path = directory / f"{fingerprint}.json"
        if not audit_path.exists():
            save_receipt(audit_path, result.model_dump(mode="json"))

        failed = sum(finding.status == Status.FAILED for finding in result.findings)
        unresolved = sum(
            not finding.status.resolves_requirement and finding.status != Status.FAILED
            for finding in result.findings
        )
        if failed:
            warning = (
                f"Kestrel flagged {failed} handoff check(s) on {surface}. "
                f"Evidence: {audit_path}"
            )
        elif unresolved:
            incomplete_reason = "unresolved_findings"
            warning = (
                f"{_INCOMPLETE} {unresolved} unresolved check(s) on {surface}. "
                f"Evidence: {audit_path}"
            )
        if advisory:
            advice = advisory_text(result)
    else:
        fingerprint = _error_fingerprint(
            conversation, incomplete_reason or "audit_unavailable", actual_sha256
        )

    if receipts_dir is None and incomplete_reason is None:
        incomplete_reason = "missing_local_transcript"
        if warning is None:
            warning = (
                f"{_INCOMPLETE} Local Antigravity transcript binding was unavailable. "
                f"Evidence: {audit_path}"
            )

    verification_state: VerificationState = (
        "incomplete" if incomplete_reason is not None else "complete"
    )
    if warning is None:
        delivery: DeliveryState = "not_needed"
    elif source == "stop_hook" and receipts_dir is not None:
        delivery = "pending_user_markdown"
    else:
        delivery = "kestrel_notification"

    receipt = HandoffReceipt(
        conversation=conversation,
        surface=surface,
        source=source,
        execution_num=execution_num,
        termination_reason=termination_reason,
        recorded_at=now,
        manifest_sha256=actual_sha256,
        fingerprint=fingerprint,
        audit_path=str(audit_path) if audit_path is not None else None,
        audit=result,
        verification_state=verification_state,
        incomplete_reason=incomplete_reason,
        warning=warning,
        advice=advice,
        delivery=delivery,
    )
    _write_bound_receipt(receipts_dir, receipt)
    _record_notification(receipt)
    return receipt


def stop_handoff_hook(
    event: dict,
    manifest: Path,
    expected_sha256: str,
    approval: Path | None,
    receipts_override: Path | None = None,
    *,
    advisory: bool = False,
) -> dict:
    """Audit declared outputs at Antigravity Stop without steering the model.

    Antigravity Stop hooks accept only ``decision`` and ``reason``; returning
    ``decision: "continue"`` injects ``reason`` into the model and forces
    another turn. This hook records Kestrel-controlled receipts and a
    Kestrel-owned notification while always returning ``{}`` so it stays
    passive and never blocks or steers completion.
    """
    if event.get("hookEventName") != "Stop":
        return {}
    from kestrel.integrations.antigravity_session import _workspace_trusted

    root = manifest.parent
    if manifest.resolve() != manifest:
        return {}
    if _workspace_trusted(root, event) is None:
        return {}
    raw_conv = event.get("conversationId")
    if not isinstance(raw_conv, str):
        return {}
    try:
        if str(UUID(raw_conv)) != raw_conv:
            return {}
    except ValueError:
        return {}
    if event.get("rootConversationId") not in {None, "", raw_conv}:
        return {}

    surface, transcript = detect_surface(event.get("transcriptPath"), raw_conv)
    if receipts_override is not None:
        if (
            receipts_override.resolve() != receipts_override
            or receipts_override.is_relative_to(root)
            or not receipts_override.is_dir()
        ):
            return {}
        receipts_dir: Path | None = receipts_override
    else:
        receipts_dir = _native_receipt_dir(transcript, root)

    exec_num = event.get("executionNum")
    execution_num = exec_num if type(exec_num) is int and exec_num >= 0 else None
    term = event.get("terminationReason")
    termination_reason = term if isinstance(term, str) and term else None

    _evaluate_handoff(
        manifest=manifest,
        expected_sha256=expected_sha256,
        approval=approval,
        conversation=raw_conv,
        surface=surface,
        source="stop_hook",
        execution_num=execution_num,
        termination_reason=termination_reason,
        receipts_dir=receipts_dir,
        advisory=advisory,
    )
    return {}


def pending_handoff_steps(
    receipts: Path,
    conversation: str,
    *,
    advisory: bool = False,
) -> list[dict]:
    """Emit user-only markdown warnings (and opt-in model advice) for handoff receipts."""
    steps: list[dict] = []
    for path in sorted(receipts.glob("handoff-*.json")):
        if path.is_symlink():
            continue
        item = HandoffReceipt.model_validate_json(path.read_bytes())
        if item.conversation != conversation:
            continue
        if item.warning:
            warned = path.with_suffix(".warned")
            try:
                with warned.open("x", encoding="utf-8") as stream:
                    stream.write(datetime.now(UTC).isoformat())
            except FileExistsError:
                pass
            else:
                steps.append(
                    {
                        "systemMessage": {
                            "systemMessage": "",
                            "metadata": {
                                "source": "kestrel",
                                "kind": "handoff_warning",
                                "fingerprint": item.fingerprint,
                                "user_markdown": item.warning,
                            },
                        }
                    }
                )
        if advisory and item.advice:
            issued = path.with_suffix(".issued")
            try:
                with issued.open("x", encoding="utf-8") as stream:
                    stream.write(datetime.now(UTC).isoformat())
            except FileExistsError:
                pass
            else:
                steps.append(
                    {
                        "systemMessage": {
                            "systemMessage": item.advice,
                            "metadata": {
                                "source": "kestrel",
                                "kind": "handoff_advisory",
                                "fingerprint": item.fingerprint,
                            },
                        }
                    }
                )
    return steps


def operator_handoff_audit(
    manifest: Path,
    *,
    approval: Path | None = None,
    transcript: Path | None = None,
    conversation: str | None = None,
    surface: Surface | None = None,
    receipts_override: Path | None = None,
) -> HandoffReceipt:
    """Run an operator-side completion audit when a harness surface cannot emit Stop."""
    resolved_manifest = manifest.resolve()
    resolved_surface: Surface = surface or "unknown"
    resolved_conversation = conversation
    receipts_dir: Path | None = receipts_override

    if transcript is not None:
        resolved_transcript = transcript.resolve()
        folder = resolved_transcript.parent
        if folder.name == "logs" and folder.parent.name == ".system_generated":
            folder = folder.parent.parent
        if resolved_conversation is None:
            resolved_conversation = folder.name
        detected_surface, trusted_transcript = detect_surface(
            str(resolved_transcript), resolved_conversation
        )
        if surface is None:
            resolved_surface = detected_surface
        if receipts_dir is None:
            receipts_dir = _native_receipt_dir(trusted_transcript, resolved_manifest.parent)

    if resolved_conversation is None:
        resolved_conversation = "operator-" + hashlib.sha256(
            os.fsencode(resolved_manifest)
        ).hexdigest()[:16]

    return _evaluate_handoff(
        manifest=resolved_manifest,
        expected_sha256=None,
        approval=approval,
        conversation=resolved_conversation,
        surface=resolved_surface,
        source="operator_audit",
        execution_num=None,
        termination_reason="OPERATOR_AUDIT",
        receipts_dir=receipts_dir,
        advisory=False,
    )


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        description="Run an operator-side Antigravity handoff audit and record a receipt."
    )
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--approval", type=Path, default=None)
    parser.add_argument("--transcript", type=Path, default=None)
    parser.add_argument("--conversation", default=None)
    parser.add_argument(
        "--surface",
        choices=("antigravity-app", "antigravity-cli", "antigravity-ide", "unknown"),
        default=None,
    )
    parser.add_argument("--receipts", type=Path, default=None)
    options = parser.parse_args()
    receipt = operator_handoff_audit(
        options.project,
        approval=options.approval,
        transcript=options.transcript,
        conversation=options.conversation,
        surface=options.surface,
        receipts_override=options.receipts,
    )
    print(receipt.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
