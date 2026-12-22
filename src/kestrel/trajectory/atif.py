"""Project reviewed saved messages to ATIF and resolve citations locally."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictInt, StrictStr, model_validator

from kestrel.integrations.pi_session import _visible_message
from kestrel.models.common import StrictModel, canonical_json, sha256_text
from kestrel.models.evidence import Digest, Text
from kestrel.models.observation import ObservedSession, RecordRef
from kestrel.reports.provenance import read_record_bytes
from kestrel.reports.trace import TRACE_SCHEMA

ATIF_VERSION = "ATIF-v1.8"
PathPart = StrictStr | StrictInt
BlockKey = tuple[str, int]


class Citation(StrictModel):
    path: list[PathPart] = Field(min_length=1)
    start: StrictInt | None = None
    end: StrictInt | None = None


def resolve_value(document, citation: Citation):
    """Resolve zero-based JSON paths and half-open Unicode code point ranges."""
    value = document
    for part in citation.path:
        if (isinstance(part, str) and isinstance(value, dict) and part in value) or (
            type(part) is int and isinstance(value, list) and 0 <= part < len(value)
        ):
            value = value[part]
        else:
            raise ValueError("citation path is unavailable")
    if citation.start is None and citation.end is None:
        return value
    if (
        not isinstance(value, str)
        or citation.start is None
        or citation.end is None
        or not 0 <= citation.start < citation.end <= len(value)
    ):
        raise ValueError("citation range is invalid")
    return value[citation.start : citation.end]


class Anchor(StrictModel):
    observation_ref: Text
    record: RecordRef
    block_index: int = Field(ge=0)
    text_sha256: Digest


class SourceLink(StrictModel):
    """Map an exported value to an exact value or text span in a local source."""

    path: list[PathPart] = Field(min_length=1)
    file: Text
    sha256: Digest
    source_path: list[PathPart] = Field(default_factory=list)
    line: int | None = Field(default=None, ge=1)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=1)
    observation_ref: str | None = None
    decode_json: bool = False

    def resolve(self, state: dict, citation: Citation):
        if citation.path[: len(self.path)] != self.path:
            raise ValueError("citation does not match the local evidence address")
        file = Path(self.file)
        if not file.is_file():
            raise ValueError("local evidence file is unavailable")
        if self.line is None:
            data = file.read_bytes()
        else:
            with file.open("rb") as stream:
                data = next((raw for index, raw in enumerate(stream, 1) if index == self.line), b"")
        if "sha256:" + hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError("local evidence no longer matches its digest")
        value = (
            resolve_value(json.loads(data), Citation(path=self.source_path))
            if (self.source_path)
            else data.decode()
        )
        if self.decode_json:
            value = json.loads(value)
        if self.start is not None or self.end is not None:
            if (
                not isinstance(value, str)
                or self.start is None
                or self.end is None
                or not 0 <= self.start < self.end <= len(value)
            ):
                raise ValueError("local evidence excerpt is outside the source")
            value = value[self.start : self.end]
        if canonical_json(value) != canonical_json(resolve_value(state, Citation(path=self.path))):
            raise ValueError("local evidence differs from the approved value")
        return resolve_value(
            {"value": value},
            Citation(
                path=["value", *citation.path[len(self.path) :]],
                start=citation.start,
                end=citation.end,
            ),
        )


class EvidenceLocation(StrictModel):
    citation: Citation
    anchor: Anchor | None = None
    source: SourceLink | None = None


@dataclass(frozen=True)
class Projection:
    state: dict
    # Keys are zero-based positions in state.steps. Local-only source map.
    anchors: dict[int, Anchor]
    limitations: tuple[str, ...]
    sources: tuple[SourceLink, ...] = ()

    def locate(self, citation: Citation) -> EvidenceLocation:
        path = citation.path
        if len(path) < 3 or path[0] != "steps" or type(path[1]) is not int:
            raise ValueError("citation is outside analyzed steps")
        resolve_value(self.state, citation)
        anchor = self.anchors.get(path[1])
        if path != ["steps", path[1], "message"]:
            anchor = None
        source = next((link for link in self.sources if path[: len(link.path)] == link.path), None)
        if (self.anchors or self.sources) and anchor is None and source is None:
            raise ValueError("citation does not map to reviewed source evidence")
        return EvidenceLocation(citation=citation, anchor=anchor, source=source)


def load_trace_export(directory: Path) -> tuple[dict, dict]:
    """Read the two projections from an existing private, checksummed trace export."""
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest.get("schema_version") != "kestrel.research_export/v1" or (
        manifest.get("private") is not True
    ):
        raise ValueError("expected a private research export")
    documents = []
    for name in ("research.json", "trace.json"):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing regular export file: {name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest.get("files", {}).get(name):
            raise ValueError(f"export digest does not match: {name}")
        documents.append(json.loads(data))
    research, trace = documents
    if {key: val for key, val in trace.items() if key != "events"} != manifest.get("trace_scope"):
        raise ValueError("export trace scope does not match")
    return research, trace


def resolve_native(session: ObservedSession, location: EvidenceLocation) -> str:
    """Read an anchored Pi block using the existing native source integrity check."""
    anchor = location.anchor
    if anchor is None or session.source_format != "pi_session/v3":
        raise ValueError("citation has no supported native observation anchor")
    data = read_record_bytes(session, anchor.observation_ref)
    if hashlib.sha256(data).hexdigest() != anchor.record.sha256:
        raise ValueError("native evidence differs from cited observation")
    entry = json.loads(data)
    event = _visible_message(entry, entry["message"]["role"])
    for block in event["text_blocks"] or []:
        if block["index"] == anchor.block_index:
            if sha256_text(block["text"]) != anchor.text_sha256:
                raise ValueError("native block differs from the projected text")
            return resolve_value(
                block,
                Citation(path=["text"], start=location.citation.start, end=location.citation.end),
            )
    raise ValueError("native text block is unavailable")


class TraceBlock(StrictModel):
    index: int = Field(ge=0, strict=True)
    text: str


def project_trace(
    research: dict,
    trace: dict,
    *,
    tip_ref: str,
    selected_blocks: set[BlockKey],
) -> Projection:
    """Project whole, individually reviewed blocks on one explicit saved path.

    Selection is the disclosure/redaction mechanism. Each selected block becomes
    one ATIF step so a text offset maps directly to the original text block.
    """
    if research.get("schema_version") != "kestrel.research_record/v1":
        raise ValueError("expected a Kestrel v1 research record")
    if trace.get("schema_version") != TRACE_SCHEMA:
        raise ValueError("expected a Kestrel v1 retained trace")
    identity = ("session_id", "source_format", "source_prefix_sha256")
    if not any(
        all(key in trace and source.get(key) == trace[key] for key in identity)
        for source in research["sources"]
    ):
        raise ValueError("retained trace and research snapshot differ")
    summary = next(s for s in research["summaries"] if s["session_id"] == trace["session_id"])
    refs = set(summary["observation_refs"])
    observations = {obs["ref"]: obs for obs in research["observations"] if obs["ref"] in refs}
    by_id = {obs["id"]: obs for obs in observations.values()}
    if len(observations) != len(summary["observation_refs"]) or len(by_id) != len(refs):
        raise ValueError("duplicate or missing session observations")
    path = []
    seen = set()
    current = observations.get(tip_ref)
    if current is None:
        raise ValueError("tip is outside the retained session")
    while current is not None:
        if current["id"] in seen:
            raise ValueError("observation ancestry contains a cycle")
        seen.add(current["id"])
        path.append(current)
        parent = current["parent_id"]
        if parent is not None and parent not in by_id:
            raise ValueError("observation ancestry is unavailable")
        current = by_id[parent] if parent is not None else None
    events = {event["observation_ref"]: event for event in trace["events"]}
    if len(events) != len(trace["events"]):
        raise ValueError("duplicate trace event")
    steps, anchors, included = [], {}, set()
    for obs in reversed(path):
        ref = obs["ref"]
        event = events.get(ref)
        if event is None:
            continue
        role = event["role"]
        if role not in {"user", "assistant"} or role != obs["kind"]:
            raise ValueError("trace role disagrees with research observation")
        if event["record"] != obs["record"]:
            raise ValueError("trace event does not match its observation")
        indices = set()
        for item in sorted(event["text_blocks"] or [], key=lambda block: block["index"]):
            block = TraceBlock.model_validate(item)
            if block.index in indices:
                raise ValueError("duplicate text block")
            indices.add(block.index)
            key = (ref, block.index)
            if key not in selected_blocks:
                continue
            included.add(key)
            anchors[len(steps)] = Anchor(
                observation_ref=ref,
                record=RecordRef.model_validate(obs["record"]),
                block_index=block.index,
                text_sha256=sha256_text(block.text),
            )
            steps.append(
                {
                    "step_id": len(steps) + 1,
                    "source": "user" if role == "user" else "agent",
                    "message": block.text,
                }
            )
    if included != selected_blocks or not steps or not any(s["message"].strip() for s in steps):
        raise ValueError("select available text blocks on the requested saved path")
    return Projection(
        {
            "schema_version": ATIF_VERSION,
            "agent": {"name": "pi", "version": "unknown"},
            "steps": steps,
        },
        anchors,
        (
            "Includes only reviewed visible text blocks on the selected saved path.",
            "Tool arguments, results, reasoning, sibling branches and artifacts were not supplied.",
        ),
    )


def digest_json(value) -> str:
    return sha256_text(canonical_json(value))


class Question(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    version: int = Field(ge=1)
    instructions: Text
    type: Literal["noul", "choice", "score"]
    criteria: dict[str, Text] | list[Text] | None = None

    @model_validator(mode="after")
    def check_criteria(self) -> "Question":
        criteria = self.criteria
        match self.type:
            case "noul":
                valid = criteria is None or (
                    isinstance(criteria, dict) and criteria.keys() == {"true", "false"}
                )
            case "choice":
                valid = isinstance(criteria, dict) and 2 <= len(criteria) <= 16 and all(criteria)
            case "score":
                valid = isinstance(criteria, list) and 2 <= len(criteria) <= 16
        if not valid:
            raise ValueError("criteria do not match the question type")
        return self
