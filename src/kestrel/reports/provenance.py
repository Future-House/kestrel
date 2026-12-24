"""Local scientific records and reviewable exports over common observations.

This is a derived projection, not an observation writer or a research state store.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import stat
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import Field, StringConstraints, model_validator

from kestrel.models.common import StrictModel
from kestrel.models.evidence import EvidenceRef
from kestrel.models.observation import Observation, ObservedSession
from kestrel.reports.study import _new_directory
from kestrel.reports.trajectory import summarize_session

METHOD = "kestrel.reports.provenance/build_research_record/v1"
LIMITATIONS = [
    "Only saved observations across all recorded branches are represented; "
    "capture completeness is unknown.",
    "Missing outcomes and resource measurements remain unavailable, not zero.",
    "Sequence does not establish causation, intent, or hidden model reasoning.",
    "Verification findings are recorded assessments, not independent scientific validation.",
    "Hashes identify bytes but do not preserve them or grant access.",
    "No inferred hypotheses, scientific conclusions, or researcher contributions are generated.",
]


class ResearchNote(StrictModel):
    """Caller-owned scientific annotation; persist through the caller's existing records.

    Notes never become direct observations. External evidence is referenced, not fetched.
    """

    id: str = Field(min_length=1)
    kind: Literal[
        "objective",
        "hypothesis",
        "design",
        "outcome",
        "decision",
        "negative_result",
        "intervention",
        "uncertainty",
        "protocol_deviation",
    ]
    origin: Literal["human_annotation", "agent_reported", "model_assisted"]
    text: str = Field(min_length=1)
    observation_refs: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    revises: str | None = None
    method: str | None = None
    functional_features: (
        list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] | None
    ) = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _coded_approach(self) -> ResearchNote:
        if self.functional_features is not None:
            if (
                self.kind != "design"
                or not self.method
                or not self.method.strip()
                or not self.observation_refs
                or not self.evidence
            ):
                raise ValueError("coded designs require a method, observations, and evidence")
            if len(set(self.functional_features)) != len(self.functional_features):
                raise ValueError("duplicate functional feature")
        return self


def observation_ref(
    session_id: str, observation_id: str, *, source_format: str = "pi_session/v3"
) -> str:
    """Stable native identity, scoped to the source format and session, not its path."""
    namespace = "pi-session" if source_format == "pi_session/v3" else quote(source_format, safe="")
    return f"{namespace}:{quote(session_id, safe='')}/observation/{quote(observation_id, safe='')}"


def _sessions(sessions: Sequence[ObservedSession]) -> list[ObservedSession]:
    unique = {}
    for session in sessions:
        previous = unique.get(session.session_id)
        if previous is not None:
            if previous != replace(session, source_path=previous.source_path):
                raise ValueError("supply one snapshot per native session; conflicting snapshots")
            continue
        unique[session.session_id] = session
    return sorted(unique.values(), key=lambda s: (s.source_format, s.session_id))


def build_research_record(
    sessions: Sequence[ObservedSession],
    *,
    notes: Sequence[ResearchNote] = (),
) -> dict:
    """Deterministically project selected snapshots; no cross-session accounting sum.

    Per-session resource measurements are supplied unchanged by the accounting layer.
    Notes and revisions are explicit caller assertions, not inferred from event order.
    """
    sources, observations, findings, summaries = [], [], [], []
    for session in _sessions(sessions):
        publication = summarize_session(session)
        sources.append(
            {
                "session_id": session.session_id,
                "source_path": session.source_path,
                "retention": "external_source_not_copied",
                "availability": "not_checked",
                **({"parent_session_id": session.parent_session_id}
                   if session.parent_session_id else {}),
                **publication.model_dump(mode="json", exclude={"summary"}),
            }
        )
        refs = []
        seen = {}
        for obs in session.observations:
            ref = observation_ref(session.session_id, obs.id, source_format=session.source_format)
            if ref in seen:
                if seen[ref] != obs:
                    raise ValueError("conflicting observation identity")
                raise ValueError("expected deduplicated common observations")
            seen[ref] = obs
            refs.append(ref)
            observations.append(
                {
                    "ref": ref,
                    **obs.model_dump(
                        mode="json",
                        exclude={
                            key for key in (
                                "tool_calls", "advisory", "workspace_path", "tool_command",
                                "tool_path", "tool_exit_code", "model_telemetry", "tool_denial",
                            )
                            if getattr(obs, key) is None
                        },
                    ),
                }
            )
            if obs.audit is None:
                continue
            audit = obs.audit
            for index, finding in enumerate(audit.findings):
                findings.append(
                    {
                        "ref": f"{ref}/finding/{index}",
                        "observation_ref": ref,
                        "origin": "kestrel_reported",
                        "protocol": {
                            "id": audit.protocol_id,
                            "version": audit.protocol_version,
                            "sha256": audit.protocol_sha256,
                        },
                        **finding.model_dump(mode="json"),
                    }
                )
        summaries.append(
            {
                "session_id": session.session_id,
                "method": "kestrel.usage.trajectory.summarize_pi_observations",
                "observation_refs": refs,
                "summary": publication.summary.model_dump(mode="json"),
            }
        )
    valid_refs = {obs["ref"] for obs in observations}
    note_ids = set()
    for note in notes:
        if note.id in note_ids:
            raise ValueError("duplicate scientific note ID")
        if note.revises is not None and note.revises not in note_ids:
            raise ValueError("a revision must reference an earlier supplied note")
        if not set(note.observation_refs) <= valid_refs:
            raise ValueError("scientific note references an unavailable observation")
        if note.origin == "model_assisted" and not note.method:
            raise ValueError("model-assisted notes require a declared method")
        note_ids.add(note.id)
    formats = {s["source_format"] for s in sources}
    limitations = list(LIMITATIONS)
    if "codex_rollout/v1" in formats:
        limitations.append(
            "Codex ancestor rollouts are not read; assistant counts refer to saved responses."
        )
    if "claude_jsonl/v1" in formats:
        limitations.append(
            "Claude summaries cover one saved thread each; subagents are separate and forks can "
            "repeat parent history."
        )
    if "gemini_jsonl/v1" in formats:
        limitations.append(
            "Gemini summaries cover saved main-session JSONL, including rows retained after rewind."
        )
    return {
        "schema_version": "kestrel.research_record/v1",
        "method": METHOD,
        "sources": sources,
        "observations": observations,
        "findings": findings,
        "notes": [
            note.model_dump(
                mode="json",
                exclude={"functional_features"} if note.functional_features is None else None,
            )
            for note in notes
        ],
        "summaries": summaries,
        "limitations": limitations,
    }


def reproduce_research_record(record: dict) -> dict:
    """Rebuild scientific records and summaries from a retained private projection.

    This does not validate the original log or reconstruct omitted message bodies.
    Artifact preservation receipts are separate from the deterministic projection.
    """
    if (
        record.get("schema_version") != "kestrel.research_record/v1"
        or record.get("method") != METHOD
    ):
        raise ValueError("unsupported research record or analysis method")
    observations = [
        Observation.model_validate({k: v for k, v in obs.items() if k != "ref"})
        for obs in record["observations"]
    ]
    indexed = dict(zip((obs["ref"] for obs in record["observations"]), observations, strict=True))
    if len(indexed) != len(observations):
        raise ValueError("duplicate retained observation reference")
    summaries = {s["session_id"]: s for s in record["summaries"]}
    sessions = []
    used = set()
    for source in record["sources"]:
        refs = summaries[source["session_id"]]["observation_refs"]
        selected = [indexed[ref] for ref in refs]
        if any(
            observation_ref(source["session_id"], obs.id, source_format=source["source_format"])
            != ref
            for ref, obs in zip(refs, selected, strict=True)
        ):
            raise ValueError("observation reference does not match its session")
        if used.intersection(refs):
            raise ValueError("observation used by multiple sessions")
        used.update(refs)
        sessions.append(
            ObservedSession(
                source_format=source["source_format"],
                session_id=source["session_id"],
                source_path=source["source_path"],
                source_prefix_sha256=source["source_prefix_sha256"],
                complete_lines=source["complete_lines"],
                ignored_partial_tail=source["ignored_partial_tail"],
                observations=selected,
            )
        )
    if used != set(indexed):
        raise ValueError("unattributed retained observations")
    return build_research_record(
        sessions,
        notes=[ResearchNote.model_validate(note) for note in record["notes"]],
    )


def read_record_bytes(session: ObservedSession, ref: str) -> bytes:
    """Resolve exact recorded bytes locally, rejecting missing or changed source lines."""
    obs = next(
        (
            o
            for o in session.observations
            if observation_ref(session.session_id, o.id, source_format=session.source_format) == ref
        ),
        None,
    )
    if obs is None:
        raise ValueError("unknown observation reference")
    with Path(session.source_path).open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if line == obs.record.line:
                if hashlib.sha256(raw).hexdigest() != obs.record.sha256:
                    raise ValueError("source record changed")
                return raw
    raise ValueError("source record is unavailable")


def _preserve(
    record: dict, root: Path | None, paths: Sequence[str], out: Path, max_bytes: int
) -> list[dict]:
    """Copy only explicitly selected, assessed versions into the private export."""
    selected = set(paths)
    assessed = {
        (e["path"], e["sha256"])
        for finding in record["findings"]
        for e in finding["evidence"].values()
        if e["state"] == "read" and e["path"] is not None and e["sha256"] is not None
    }
    if selected - {name for name, _ in assessed}:
        raise ValueError("preservation allowlist contains an unassessed path")
    if selected and root is None:
        raise ValueError("preservation requires an explicit artifact root")
    if max_bytes < 0:
        raise ValueError("max_artifact_bytes must be nonnegative")
    root = root.resolve() if root is not None else None
    artifacts = []
    remaining = max_bytes
    for name, expected in sorted(assessed):
        entry = {"path": name, "sha256": expected, "state": "not_requested", "preserved": None}
        artifacts.append(entry)
        if name not in selected:
            continue
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("artifact paths must stay within the explicit root")
        source = (root / relative).resolve()
        if not source.is_relative_to(root):
            raise ValueError("artifact resolves outside the explicit root")
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ValueError("invalid assessed artifact SHA-256")
        target = out / "artifacts" / expected
        if target.is_file():
            entry.update(state="preserved", preserved=f"artifacts/{expected}")
            continue
        try:
            if not stat.S_ISREG(source.stat().st_mode):
                entry["state"] = "unavailable"
                continue
            with source.open("rb") as stream:
                data = stream.read(remaining + 1)
        except FileNotFoundError:
            entry["state"] = "missing"
            continue
        except OSError:
            entry["state"] = "unavailable"
            continue
        if len(data) > remaining:
            entry["state"] = "size_limit"
            continue
        if hashlib.sha256(data).hexdigest() != expected:
            entry["state"] = "version_unavailable"
            continue
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(data)
        remaining -= len(data)
        entry.update(state="preserved", preserved=f"artifacts/{expected}")
    return artifacts


def write_research_export(
    sessions: Sequence[ObservedSession],
    destination: Path,
    *,
    notes: Sequence[ResearchNote] = (),
    private: bool = False,
    artifact_root: Path | None = None,
    preserve_paths: Sequence[str] = (),
    max_artifact_bytes: int = 1_048_576,
    trace: dict | None = None,
    trajectory_html: bool = False,
    astra: bool = False,
) -> Path:
    """Atomically publish a new local directory; never overwrite or upload.

    Aggregate output is default. Private output additionally contains linked records,
    caller annotations and optionally allowlisted artifact bytes or selected trace text.
    Set astra=True to index the aggregate files as ASTRA 0.1.0 inputs.
    No raw log is copied. Use a controlled, gitignored destination.
    """
    if (preserve_paths or trace is not None or trajectory_html) and not private:
        raise ValueError("artifact, trace, or trajectory output requires private=True")
    if astra and (private or notes):
        raise ValueError("ASTRA export requires an aggregate report without notes")
    sessions = _sessions(sessions)
    record = build_research_record(sessions, notes=notes)
    with _new_directory(destination) as out:
        out.chmod(0o700)
        publication = {
            "schema_version": "kestrel.research_publication/v1",
            "method": METHOD,
            "sessions": [summarize_session(s).model_dump(mode="json") for s in sessions],
            "limitations": record["limitations"],
        }
        (out / "publication.json").write_text(
            json.dumps(publication, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        with (out / "summary.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(
                [
                    "source_prefix_sha256",
                    "assistant_messages",
                    "tool_results",
                    "tool_failures",
                    "tool_results_without_outcome",
                    "assistant_messages_without_cost",
                ]
            )
            for session in publication["sessions"]:
                summary = session["summary"]
                writer.writerow(
                    [
                        session["source_prefix_sha256"],
                        *[
                            summary[key]
                            for key in (
                                "assistant_messages",
                                "tool_results",
                                "tool_failures",
                                "tool_results_without_outcome",
                                "assistant_messages_without_cost",
                            )
                        ],
                    ]
                )
        (out / "methods.md").write_text(
            "# Research methods disclosure draft\n\n"
            "Review this draft and the aggregates before publication. "
            "Selected saved sessions were projected with `" + METHOD + "`. "
            "The observation unit is a deduplicated saved record. "
            "Each CSV row is one selected session snapshot, "
            "identified by its complete-prefix SHA-256. "
            "`publication.json` supplies per-session accounting, cost basis and coverage. "
            "Resource values describe the accounting layer's captured scope; "
            "sessions are not summed. "
            "Model and tool identities require a separate researcher-reviewed disclosure.\n\n"
            + "\n".join(f"- {text}" for text in publication["limitations"])
            + "\n",
            encoding="utf-8",
        )
        if private:
            record["artifacts"] = _preserve(
                record,
                artifact_root,
                preserve_paths,
                out,
                max_artifact_bytes,
            )
            (out / "research.json").write_text(
                json.dumps(record, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        if trajectory_html:
            from kestrel.reports.trajectory_html import render_trajectory_html

            (out / "trajectory.html").write_text(render_trajectory_html(record), encoding="utf-8")
        if trace is not None:
            (out / "trace.json").write_text(
                json.dumps(trace, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        if astra:
            (out / "astra.yaml").write_text(
                'spec_version: "0.1.0"\n'
                "label: Kestrel research observation supplement\n"
                "description: Aggregate disclosures from selected saved research sessions.\n"
                "inputs:\n"
                "  publication:\n"
                "    label: Accounting and coverage\n"
                "    path: publication.json\n"
                "  summary:\n"
                "    label: Saved activity counts\n"
                "    path: summary.csv\n"
                "  methods:\n"
                "    label: Methods disclosure draft\n"
                "    path: methods.md\n",
                encoding="utf-8",
            )
        files = sorted(p for p in out.rglob("*") if p.is_file())
        (out / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "kestrel.research_export/v1",
                    "private": private,
                    **(
                        {"trace_scope": {k: v for k, v in trace.items() if k != "events"}}
                        if trace is not None
                        else {}
                    ),
                    "files": {
                        p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in files
                    },
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    return destination
