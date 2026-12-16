"""Private, standalone review of protocol-scoped Pi runs."""

import base64
import hashlib
import json
import re
from importlib.resources import files
from pathlib import Path

from pydantic import Field

from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.common import StrictModel
from kestrel.reports.provenance import build_research_record
from kestrel.verification.run import Run


class Stage(StrictModel):
    name: str = Field(min_length=1)
    sessions: list[str] = Field(min_length=1)


class Entry(StrictModel):
    session_id: str
    observation_id: str


class Worker(StrictModel):
    parent: Entry
    child_session_id: str
    label: str | None = Field(default=None, min_length=1)


class Handoff(StrictModel):
    sender: Entry
    receiver: Entry
    artifact: str = Field(min_length=1)


class Submission(StrictModel):
    source: Entry
    measurement: str = Field(min_length=1)


class Layout(StrictModel):
    stages: list[Stage] = Field(default_factory=list)
    workers: list[Worker] = Field(default_factory=list)
    handoffs: list[Handoff] = Field(default_factory=list)
    submissions: list[Submission] = Field(default_factory=list)


def write_review(
    out: Path,
    *,
    run: Path | None = None,
    sessions: list[Path] | None = None,
    layout: Path | None = None,
    label: str | None = None,
) -> None:
    receipt = Run.model_validate_json(run.read_bytes()) if run else None
    paths = list(sessions or [])
    missing_root = False
    if run:
        root = run.with_name("pi.jsonl")
        if root.is_file():
            paths.insert(0, root)
        else:
            missing_root = True
    if not paths and not run:
        raise ValueError("Supply a run receipt or at least one Pi session.")
    indexed = [read_pi_session(path) for path in dict.fromkeys(p.resolve() for p in paths)]
    record = build_research_record(indexed)
    links = {
        (session.session_id, obs.id): obs for session in indexed for obs in session.observations
    }
    raw = {}
    for session in indexed:
        observations = {obs.record.line: obs for obs in session.observations}
        with Path(session.source_path).open("rb") as stream:
            for line, data in enumerate(stream, 1):
                if line > session.complete_lines:
                    break
                if obs := observations.get(line):
                    if hashlib.sha256(data).hexdigest() != obs.record.sha256:
                        raise ValueError("Pi record changed during export")
                    raw.setdefault(session.session_id, {})[obs.id] = data.decode("utf-8")
        if len(raw.get(session.session_id, {})) != len(observations):
            raise ValueError("Pi records disappeared during export")
    index = Layout.model_validate_json(layout.read_bytes()) if layout else Layout()
    children = {worker.child_session_id: worker.parent.session_id for worker in index.workers}
    if len(children) != len(index.workers):
        raise ValueError("Each worker session can have only one recorded parent")
    for child in children:
        seen = {child}
        parent = children.get(child)
        while parent in children:
            if parent in seen:
                raise ValueError("Worker relationships contain a cycle")
            seen.add(parent)
            parent = children[parent]
    endpoints = (
        [worker.parent for worker in index.workers]
        + [
            endpoint
            for handoff in index.handoffs
            for endpoint in (handoff.sender, handoff.receiver)
        ]
        + [submission.source for submission in index.submissions]
    )
    if any((entry.session_id, entry.observation_id) not in links for entry in endpoints):
        raise ValueError("Stage index refers to an unavailable Pi observation")
    available = {session.session_id for session in indexed}
    known = available | children.keys()
    assigned = [session for stage in index.stages for session in stage.sessions]
    if len(assigned) != len(set(assigned)) or not set(assigned) <= known:
        raise ValueError(
            "Stage sessions must be unique and identified by a trace or worker relationship"
        )
    remaining = sorted(known - set(assigned))
    if remaining:
        index.stages.append(
            Stage(
                name="Pi session" if len(known) == 1 else "Other recorded sessions",
                sessions=remaining,
            )
        )
    assets = files("kestrel.reports").joinpath("review_assets")
    payload = {
        "run": receipt.model_dump(mode="json") if receipt else None,
        "label": label,
        "missing_root": missing_root,
        "record": record,
        "raw": raw,
        "index": index.model_dump(mode="json"),
    }
    # JSON stays inert, including if a trace contains closing script tags.
    replacements = {
        "DATA": json.dumps(payload).replace("<", "\\u003c"),
        "D3": assets.joinpath("d3-hierarchy.min.js")
        .read_text(encoding="utf-8")
        .split("//# sourceMappingURL")[0],
        "CSS": assets.joinpath("review.css").read_text(encoding="utf-8"),
        "JS": assets.joinpath("review.js").read_text(encoding="utf-8"),
        "WORDMARK": base64.b64encode(assets.joinpath("futurehouse.svg").read_bytes()).decode(),
    }
    template = assets.joinpath("review.html").read_text(encoding="utf-8")
    html = re.sub(r"@@([A-Z0-9]+)@@", lambda match: replacements[match[1]], template)
    with out.open("x", encoding="utf-8") as stream:
        stream.write(html)
