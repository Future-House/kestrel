"""Record a project-scoped Claude Code handoff without sending advice to the model."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from kestrel.verification import Project, Status, audit
from kestrel.verification.builtins import BUILTINS

_INCOMPLETE = "Kestrel verification incomplete."


def handoff_hook(raw: bytes, manifest: Path, expected_sha256: str, approval: Path | None) -> dict:
    event = json.loads(raw)
    if not isinstance(event, dict) or event.get("hook_event_name") != "Stop":
        return {}
    try:
        session = UUID(event["session_id"])
        cwd = Path(event["cwd"])
        if not cwd.is_absolute() or not cwd.resolve().is_relative_to(manifest.parent):
            return {}
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RuntimeError):
        return {}

    try:
        if manifest.resolve() != manifest:
            raise ValueError("The handoff manifest path changed.")
        data = manifest.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            return {"systemMessage": f"{_INCOMPLETE} Reapprove the changed project manifest."}
        project = Project.model_validate_json(data)
        if approval is not None:
            from kestrel.verification.run import check_approval, project_version

            _, version = project_version(manifest)
            check_approval(approval, manifest, version)
            if manifest.read_bytes() != data:
                raise ValueError("The approved handoff manifest changed during capture.")
        if not project.outputs:
            return {"systemMessage": f"{_INCOMPLETE} No project outputs are declared."}

        result = audit(project, manifest.parent, BUILTINS)
        receipt = result.model_dump(mode="json")
        # Elapsed time varies between retries for the same findings and captured evidence.
        fingerprint = hashlib.sha256(
            json.dumps(result.model_dump(mode="json", exclude={"elapsed_seconds"}), sort_keys=True)
            .encode()
        ).hexdigest()
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser()
        workspace = hashlib.sha256(os.fsencode(manifest.parent)).hexdigest()
        directory = state / "kestrel" / "claude-handoffs" / workspace / str(session)
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = directory / f"{fingerprint}.json"
        if path.exists():
            return {}
        save_receipt(path, receipt)
    except (OSError, RuntimeError, ValueError):
        return {"systemMessage": f"{_INCOMPLETE} Kestrel could not record the handoff audit."}

    failed = sum(finding.status == Status.FAILED for finding in result.findings)
    incomplete = sum(
        not finding.status.resolves_requirement and finding.status != Status.FAILED
        for finding in result.findings
    )
    if failed:
        return {"systemMessage": f"Kestrel flagged {failed} handoff check(s). Evidence: {path}"}
    if incomplete:
        return {
            "systemMessage": f"{_INCOMPLETE} {incomplete} unresolved check(s). Evidence: {path}"
        }
    return {}


def save_receipt(path: Path, receipt: dict) -> None:
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        staging = Path(stream.name)
        try:
            json.dump(receipt, stream, indent=2)
            stream.write("\n")
            stream.close()
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)
