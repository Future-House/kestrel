"""Explicit local retention of selected saved message content alongside a private report."""

import hashlib
import json
import os
from pathlib import Path

from kestrel.integrations.pi_session import read_pi_trace
from kestrel.reports.provenance import observation_ref, write_research_export
from kestrel.reports.study import digest

TRACE_SCHEMA = "kestrel.research_trace/v1"
SNAPSHOT_LIMIT = 32


def _check_snapshot(path: Path, scope: dict) -> None:
    manifest = path / "manifest.json"
    if path.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("existing trace snapshot is not a complete report")
    data = json.loads(manifest.read_bytes())
    expected = {"publication.json", "summary.csv", "methods.md", "research.json", "trace.json"}
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict) or files.keys() != expected:
        raise ValueError("existing trace snapshot has an invalid file inventory")
    if data.get("trace_scope") != scope:
        raise ValueError("existing trace snapshot does not match the selected scope")
    for name, sha256 in files.items():
        file = path / name
        if file.is_symlink() or not file.is_file() or digest(file) != sha256:
            raise ValueError(f"existing trace snapshot failed integrity check: {name}")


def trace_report(
    source: Path,
    project: Path,
    roles: list[str],
    *,
    out: Path | None,
    archive: Path | None,
    session_id: str | None,
    preview: bool,
) -> dict:
    if (out is not None and archive is not None) or (
        out is None and archive is None and not preview
    ):
        raise ValueError("choose --out or --archive, or use --preview without a destination")
    if archive is not None:
        if not session_id:
            raise ValueError(
                "--archive requires --trace-session-id from an authorized session preview"
            )
        if archive.is_symlink() or not archive.is_dir():
            raise ValueError("--archive must be an existing controlled directory, not a symlink")
        if os.name == "posix" and archive.stat().st_mode & 0o077:
            raise ValueError("--archive must not be accessible to group or other users (chmod 700)")
    session, content = read_pi_trace(source, project, roles)
    if session_id is not None and session_id != session.session_id:
        raise ValueError("native session ID differs from --trace-session-id")

    scope = {
        "schema_version": TRACE_SCHEMA,
        "roles": sorted(set(roles)),
        "source_format": session.source_format,
        "session_id": session.session_id,
        "source_prefix_sha256": session.source_prefix_sha256,
        "complete_lines": session.complete_lines,
        "ignored_partial_tail": session.ignored_partial_tail,
    }
    dest = out
    if archive is not None:
        key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        dest = archive / f"trace-{key}"
    status = "preview"
    if dest is not None and archive is not None and (dest.exists() or dest.is_symlink()):
        _check_snapshot(dest, scope)
        status = "unchanged"
    elif not preview and dest is not None:
        if archive is not None and sum(1 for _ in archive.glob("trace-*")) >= SNAPSHOT_LIMIT:
            raise ValueError(
                f"archive has {SNAPSHOT_LIMIT} snapshots; move or rotate reviewed revisions"
            )
        events = [
            {
                "observation_ref": observation_ref(
                    session.session_id, obs.id, source_format=session.source_format
                ),
                "record": obs.record.model_dump(mode="json"),
                **content[obs.id],
            }
            for obs in session.observations
            if obs.id in content
        ]
        write_research_export([session], dest, private=True, trace={**scope, "events": events})
        status = "exported"
    return {
        **scope,
        "source_path": session.source_path,
        "destination": str(dest.absolute()) if dest is not None else None,
        "selected_messages": len(content),
        "status": status,
    }
