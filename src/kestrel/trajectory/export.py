"""Local-only export scope and evidence addresses for Raven."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from kestrel.integrations.kosmos_logs import CAPTURE_SCHEMA
from kestrel.models.common import StrictModel
from kestrel.models.evidence import Digest, Text
from kestrel.trajectory.atif import (
    ATIF_VERSION,
    Anchor,
    Projection,
    SourceLink,
    digest_json,
    load_trace_export,
    project_trace,
)


class Excerpt(StrictModel):
    file: Text
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class ExportScope(StrictModel):
    schema_version: Literal["kestrel.raven_sources/v1"] = "kestrel.raven_sources/v1"
    input_sha256: Digest
    session_id: Text
    parent_session_id: str | None = None
    native_pi_session: str | None = None
    child_session_ids: list[str] = Field(default_factory=list)
    omitted_child_session_ids: list[str] = Field(default_factory=list)
    records: dict[str, Digest]
    selection: dict
    anchors: dict[int, Anchor] = Field(default_factory=dict)
    sources: tuple[SourceLink, ...] = ()
    limitations: tuple[str, ...]

    def projection(self, state: dict) -> Projection:
        if digest_json(state) != self.input_sha256:
            raise ValueError("local source map belongs to a different ATIF input")
        return Projection(state, self.anchors, self.limitations, self.sources)


def file_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _finish(
    state: dict,
    selection: dict,
    base: Path,
    sources: list[SourceLink],
    **scope_fields,
) -> tuple[dict, ExportScope]:
    for excerpt in map(Excerpt.model_validate, selection.get("excerpts", [])):
        path = (base / excerpt.file).resolve(strict=True)
        if not path.is_file():
            raise ValueError("artifact excerpt source must be a regular file")
        data = path.read_bytes()
        contents = data.decode()
        if not 0 <= excerpt.start < excerpt.end <= len(contents):
            raise ValueError("artifact excerpt range is outside the source")
        steps = state["steps"]
        sources.append(
            SourceLink(
                path=["steps", len(steps), "message"],
                file=str(path),
                sha256=file_digest(data),
                start=excerpt.start,
                end=excerpt.end,
            )
        )
        steps.append(
            {
                "step_id": len(steps) + 1,
                "source": "system",
                "message": contents[excerpt.start : excerpt.end],
            }
        )
    return state, ExportScope(
        input_sha256=digest_json(state),
        selection=selection,
        sources=tuple(sources),
        **scope_fields,
    )


def export_pi(directory: Path, selection: dict, base: Path) -> tuple[dict, ExportScope]:
    if selection.keys() - {"tip_ref", "blocks", "excerpts"}:
        raise ValueError("unknown Pi selection fields")
    research, trace = load_trace_export(directory)
    projection = project_trace(
        research,
        trace,
        tip_ref=selection["tip_ref"],
        selected_blocks={(ref, index) for ref, index in selection["blocks"]},
    )
    trace_path = directory / "trace.json"
    source = next(item for item in research["sources"] if item["session_id"] == trace["session_id"])
    block_paths = {
        (event["observation_ref"], block["index"]): ["events", index, "text_blocks", pos, "text"]
        for index, event in enumerate(trace["events"])
        for pos, block in enumerate(event["text_blocks"] or [])
    }
    trace_sha = file_digest(trace_path.read_bytes())
    links = [
        SourceLink(
            path=["steps", index, "message"],
            file=str(trace_path),
            sha256=trace_sha,
            source_path=block_paths[(anchor.observation_ref, anchor.block_index)],
            observation_ref=anchor.observation_ref,
        )
        for index, anchor in projection.anchors.items()
    ]
    return _finish(
        projection.state,
        selection,
        base,
        links,
        session_id=trace["session_id"],
        native_pi_session=source["source_path"],
        records={
            str(directory / "research.json"): file_digest(
                (directory / "research.json").read_bytes()
            ),
            str(trace_path): trace_sha,
            source["source_path"]: "sha256:" + trace["source_prefix_sha256"],
        },
        anchors=projection.anchors,
        limitations=(
            "Pi includes selected visible text blocks on one saved branch and explicit excerpts.",
            "Pi tool arguments, results, reasoning, and other branches are omitted.",
        ),
    )


def export_kosmos(directory: Path, selection: dict, base: Path) -> tuple[dict, ExportScope]:
    if selection.keys() - {"messages", "child_id", "excerpts"}:
        raise ValueError("unknown Kosmos selection fields")
    manifest_path = directory / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    capture_schema = manifest.get("capture_schema")
    if capture_schema not in {None, CAPTURE_SCHEMA}:
        raise ValueError("expected a Kestrel Kosmos conversation capture")
    parent = manifest["session_id"]
    children = sorted(set(manifest.get("linked_child_session_ids", [])))
    child = selection.get("child_id")
    if child is not None:
        if (
            capture_schema != CAPTURE_SCHEMA
            or child not in children
            or Path(child).name != child
            or child in {".", ".."}
        ):
            raise ValueError("child is outside the saved parent ledger")
        path = directory / "child_sessions" / f"{child}.conversation.json"
    else:
        path = directory / "conversation.json"
    if not path.is_file():
        raise ValueError("saved conversation is unavailable for the selected session")
    data = path.read_bytes()
    conversation = json.loads(data)
    session = child or parent
    if conversation.get("session_id", parent if child is None else None) != session:
        raise ValueError("conversation identity differs from the selected session")
    if conversation.get("has_more") or conversation.get("continuation_cursor"):
        raise ValueError("saved conversation is incomplete")
    messages = conversation["messages"]
    indices = selection["messages"]
    if (
        not indices
        or any(type(i) is not int or not 0 <= i < len(messages) for i in indices)
        or indices != sorted(set(indices))
    ):
        raise ValueError("select unique available conversation indices in chronological order")

    steps, sources = [], []
    checksum = file_digest(data)
    call_ids = set()

    def link(target, source, *, decode_json=False):
        sources.append(
            SourceLink(
                path=target,
                file=str(path),
                sha256=checksum,
                source_path=source,
                decode_json=decode_json,
            )
        )

    for index in indices:
        message = messages[index]
        role, content = message["role"], message.get("content")
        src = ["messages", index]
        if role == "tool":
            result_id = message.get("tool_call_id")
            current = steps[-1] if steps else {}
            if not isinstance(content, str) or result_id not in {
                call["tool_call_id"] for call in current.get("tool_calls", [])
            }:
                raise ValueError(
                    "tool result needs text and an immediately preceding selected call"
                )
            results = current.setdefault("observation", {"results": []})["results"]
            link(
                ["steps", len(steps) - 1, "observation", "results", len(results), "content"],
                [*src, "content"],
            )
            results.append({"source_call_id": result_id, "content": content})
            continue
        if role not in {"user", "assistant", "system"} or (
            content is not None and not isinstance(content, str)
        ):
            raise ValueError("selected Kosmos message has an unsupported role or content")
        target = ["steps", len(steps)]
        step = {
            "step_id": len(steps) + 1,
            "source": "agent" if role == "assistant" else role,
            "message": content or "",
        }
        if content is not None:
            link([*target, "message"], [*src, "content"])
        calls = message.get("tool_calls") or []
        for pos, call in enumerate(calls):
            key = call.get("id")
            function = call.get("function", call)
            args = function.get("arguments")
            encoded = isinstance(args, str)
            if encoded:
                args = json.loads(args)
            name = function.get("name")
            if (
                role != "assistant"
                or not isinstance(key, str)
                or not key
                or key in call_ids
                or not isinstance(args, dict)
                or not isinstance(name, str)
                or not name
            ):
                raise ValueError("selected tool call needs a unique ID, name, and object arguments")
            call_ids.add(key)
            src_call = [*src, "tool_calls", pos]
            if "function" in call:
                src_call.append("function")
            for outgoing, incoming in (("arguments", "arguments"), ("function_name", "name")):
                link(
                    [*target, "tool_calls", pos, outgoing],
                    [*src_call, incoming],
                    decode_json=encoded and incoming == "arguments",
                )
            step.setdefault("tool_calls", []).append(
                {"tool_call_id": key, "function_name": name, "arguments": args}
            )
        steps.append(step)
    if not steps:
        raise ValueError("select at least one conversation message")
    return _finish(
        {
            "schema_version": ATIF_VERSION,
            "agent": {"name": "kosmos", "version": "unknown"},
            "steps": steps,
        },
        selection,
        base,
        sources,
        session_id=session,
        parent_session_id=parent if child else None,
        child_session_ids=children if child is None else [],
        omitted_child_session_ids=children if child is None else [],
        records={str(manifest_path): file_digest(manifest_bytes), str(path): checksum},
        limitations=(
            "Includes selected Kosmos messages, matched tool calls/results, and explicit excerpts.",
            "Child conversations are separate inputs. Usage, tasks and reasoning are omitted.",
            *(() if capture_schema else ("This legacy capture has no verified child ledger.",)),
        ),
    )
