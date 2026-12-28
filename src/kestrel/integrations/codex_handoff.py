"""Verify the declared deliverables at a local Codex Stop boundary."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field

from kestrel.integrations.claude_handoff import save_receipt
from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation, RecordRef
from kestrel.verification import Audit, Project, Status, audit
from kestrel.verification.builtins import BUILTINS

_INCOMPLETE = "Kestrel verification incomplete."


class Boundary(StrictModel):
    session_id: str
    turn_id: str
    manifest: str
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rollout_header_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class HandoffReceipt(StrictModel):
    schema_version: Literal["kestrel.codex_handoff/v1"] = "kestrel.codex_handoff/v1"
    boundary: Boundary
    stop_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    audit: Audit | None = None
    error: str | None = None


def validate_outputs(project: Project) -> None:
    from kestrel.verification.run import artifact_path

    outputs = project.outputs or []
    covered = {
        subject.evidence[role]
        for subject in project.subjects
        for requirement in project.protocol.requirements
        if requirement.applies_to == subject.kind
        for role in BUILTINS[requirement.verifier].roles
        if role in subject.evidence
    }
    if (
        not outputs or len(set(outputs)) != len(outputs) or set(outputs) - covered
        or any((p := artifact_path(name)) is None or p.as_posix() != name for name in outputs)
    ):
        raise ValueError("Handoff outputs must be distinct workspace files used by a verifier.")


def _id(value: str) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("Expected native Codex identity.")
    return value


def _registered(manifest: Path, digest: str, approval: Path | None, *,
                expect: bool, advisory: bool) -> bool:
    from kestrel.installation import (
        _CODEX_EXPECT_MARKER,
        _HANDOFF_MARKERS,
        _managed_hook,
        _pinned_handoff_group,
        _read_settings,
    )

    target = manifest.parent / ".codex/hooks.json"
    _, settings = _read_settings(target)
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        return False
    event = "UserPromptSubmit" if expect else "Stop"
    marker = _CODEX_EXPECT_MARKER if expect else _HANDOFF_MARKERS["codex"]
    owned = _managed_hook(hooks, target, marker)
    return bool(owned and owned[0] == event and hooks[event][owned[1]] == _pinned_handoff_group(
        "codex", manifest, digest, approval, expect=expect, advisory=advisory,
    ))


def _directory(rollout: Path) -> Path:
    return rollout.with_suffix(".kestrel") / "handoffs"


def _turn_path(rollout: Path, turn: str, suffix: str) -> Path:
    path = _directory(rollout) / f"{_id(turn)}.{suffix}.json"
    if path.resolve() != path:
        raise ValueError("Expected a local handoff receipt.")
    return path


def _local_boundary(
    event: dict, manifest: Path, pin: str, *, expect: bool,
) -> tuple[Path, Boundary]:
    from kestrel.integrations.codex_session import (
        _DESKTOP_180,
        _desktop_rollout_alias,
        _paginated,
        _record,
    )

    session, turn = _id(event.get("session_id")), _id(event.get("turn_id"))
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    rollout = Path(event["transcript_path"])
    if (
        not rollout.is_absolute() or rollout.resolve() != rollout
        or not rollout.is_relative_to(home / "sessions")
        or not rollout.name.startswith("rollout-") or rollout.suffix != ".jsonl"
        or not rollout.is_file()
    ):
        raise ValueError("Expected a local Codex rollout.")
    with rollout.open("rb") as stream:
        first = stream.readline()
        kind, meta, _ = _record(first)
        if (
            not first.endswith(b"\n") or meta.get("cli_version") != _DESKTOP_180
            or not Path(meta["cwd"]).is_absolute()
            or Path(meta["cwd"]).resolve() != Path(event["cwd"]).resolve()
            or not (
                _paginated(kind, meta, session)
                or (
                    _desktop_rollout_alias(rollout, kind, meta)
                    and session in {meta["id"], meta["session_id"]}
                )
            )
        ):
            raise ValueError("Expected the matching local Codex session header.")
        if not expect:
            active = False
            for raw in stream:
                if not raw.endswith(b"\n"):
                    break
                kind, payload, _ = _record(raw)
                if kind != "event_msg" or payload.get("turn_id") != turn:
                    continue
                if payload.get("type") == "task_started" and payload.get("root_turn_id") == turn:
                    active = True
                if payload.get("type") in {"task_complete", "turn_aborted"}:
                    raise ValueError("The Codex turn has already ended.")
            if not active:
                raise ValueError("Expected the active root Codex turn.")
    return rollout, Boundary(
        session_id=session, turn_id=turn, manifest=str(manifest), manifest_sha256=pin,
        rollout_header_sha256=hashlib.sha256(first).hexdigest(),
    )


def _project(manifest: Path, pin: str, approval: Path | None) -> Project:
    if manifest.resolve() != manifest or not manifest.is_file():
        raise ValueError("The project manifest is unavailable.")
    data = manifest.read_bytes()
    if hashlib.sha256(data).hexdigest() != pin:
        raise ValueError("Reapprove the changed project manifest.")
    if approval is not None:
        from kestrel.verification.run import check_approval, project_version

        _, version = project_version(manifest)
        check_approval(approval, manifest, version)
        if manifest.read_bytes() != data:
            raise ValueError("The approved manifest changed during capture.")
    project = Project.model_validate_json(data)
    validate_outputs(project)
    return project


def _incomplete(result: Audit) -> bool:
    return any(
        (not f.status.resolves_requirement and f.status != Status.FAILED)
        or any(e.state != "read" or not e.sha256 for e in f.evidence.values())
        for f in result.findings
    ) or not result.findings


def _notification(rollout: Path, receipt: HandoffReceipt, *, advisory: bool) -> dict:
    result = receipt.audit
    failed = sum(f.status == Status.FAILED for f in result.findings) if result else 0
    incomplete = result is None or _incomplete(result)
    if not failed and not incomplete:
        return {}
    message = (
        f"Kestrel confirmed {failed} handoff integrity violation(s)." if failed else ""
    )
    if incomplete:
        message = f"{message} {_INCOMPLETE}".strip()
    message += " See the Kestrel run review for this Codex rollout."
    fingerprint = hashlib.sha256(json.dumps({
        "manifest": receipt.boundary.manifest_sha256,
        "error": receipt.error,
        "audit": result.model_dump(mode="json", exclude={"elapsed_seconds"}) if result else None,
    }, sort_keys=True).encode()).hexdigest()
    claim = _directory(rollout) / f"notice-{fingerprint}"
    with claim.open("xb"):
        pass
    output = {"systemMessage": message}
    if advisory and failed:
        output.update(decision="block", reason=(
            "Kestrel found a handoff integrity violation. Review the current audit against the "
            "approved manifest and address any confirmed data loss before reporting completion."
        ))
    return output


def handoff_hook(raw: bytes, manifest: Path, pin: str, approval: Path | None,
                 *, advisory: bool = False) -> dict:
    from kestrel.installation import discover_project

    try:
        event = json.loads(raw)
        if not isinstance(event, dict) or event.get("hook_event_name") not in {
            "UserPromptSubmit", "Stop",
        }:
            return {}
        cwd = Path(event["cwd"])
        if not manifest.is_absolute() or not cwd.is_absolute():
            return {}
        cwd = cwd.resolve()
        if not cwd.is_relative_to(manifest.parent):
            return {}
        if cwd != manifest.parent and discover_project(cwd) != manifest:
            return {}
        expect = event["hook_event_name"] == "UserPromptSubmit"
        if not _registered(manifest, pin, approval, expect=expect, advisory=advisory):
            return {}
        rollout, boundary = _local_boundary(event, manifest, pin, expect=expect)
        path = _turn_path(rollout, boundary.turn_id, "expected" if expect else "stop")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if expect:
            save_receipt(path, boundary.model_dump(mode="json"))
            return {}
        receipt = HandoffReceipt(boundary=boundary, stop_sha256=hashlib.sha256(raw).hexdigest())
        try:
            project = _project(manifest, pin, approval)
            receipt.audit = audit(project, manifest.parent, BUILTINS)
            if hashlib.sha256(manifest.read_bytes()).hexdigest() != pin:
                raise ValueError("The pinned manifest changed during capture.")
        except (OSError, RuntimeError, ValueError, KeyError):
            receipt.audit = None
            receipt.error = "handoff_audit_unavailable"
        save_receipt(path, receipt.model_dump(mode="json"))
        try:
            return _notification(
                rollout, receipt, advisory=advisory and event.get("stop_hook_active") is False,
            )
        except FileExistsError:
            return {}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return {"systemMessage": f"{_INCOMPLETE} The local handoff could not be recorded."}


def review_handoff(
    rollout: Path, *, session_ids: set[str], header_sha256: str, turn: str,
    workspace: str | None, record: RecordRef, timestamp: str | None,
) -> Observation | None:
    """Join receipts to a native completed turn; a saved Stop is not delivery proof."""
    try:
        expected_path = _turn_path(rollout, turn, "expected")
        stop_path = _turn_path(rollout, turn, "stop")
        expected = (
            Boundary.model_validate_json(expected_path.read_bytes()) if expected_path.is_file()
            else None
        )
        receipt = (
            HandoffReceipt.model_validate_json(stop_path.read_bytes()) if stop_path.is_file()
            else None
        )
        if expected is None and receipt is None:
            return None
        boundary = expected or receipt.boundary
        if (
            boundary.session_id not in session_ids
            or boundary.rollout_header_sha256 != header_sha256 or boundary.turn_id != turn
            or workspace is None
            or not Path(workspace).is_relative_to(Path(boundary.manifest).parent)
            or (receipt is not None and receipt.boundary != boundary)
        ):
            raise ValueError("The handoff receipt does not match the native turn.")
        result = receipt.audit if receipt and not receipt.error else None
    except (OSError, ValueError, RuntimeError):
        result = None
    incomplete = result is None or _incomplete(result)
    return Observation(
        id=f"codex-handoff:{turn}", parent_id=None, record=record, kind="verification",
        origin="kestrel_reported", recorded_at=timestamp, audit=result,
        monitor_outcome="unavailable" if incomplete else "checked",
        monitor_reason=(
            "codex_handoff_receipt_missing" if result is None else
            "codex_handoff_evidence_missing" if incomplete else None
        ),
    )
