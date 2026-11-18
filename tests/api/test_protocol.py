"""Protocol specs as code: strict models, discriminated unions, JSON Schema via the CLI."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from kestrel.api.protocol import (
    chat_event_adapter,
    client_message_adapter,
)
from kestrel.cli import app

runner = CliRunner()
BASE = {"protocol": "kestrel.chat/v1", "session_id": "s1", "seq": 0, "ts": "2026-01-01T00:00:00Z"}


def test_every_chat_event_type_validates() -> None:
    samples = [
        {"type": "user_message", "turn_id": "t1", "text": "hi"},
        {"type": "assistant_delta", "turn_id": "t1", "message_id": "m1", "text": "he"},
        {"type": "assistant_message", "turn_id": "t1", "message_id": "m1", "text": "hello"},
        {
            "type": "tool_call",
            "turn_id": "t1",
            "id": "c1",
            "name": "read",
            "args_summary": "a",
            "state": "done",
            "result_summary": "ok",
        },
        {
            "type": "permission_request",
            "turn_id": "t1",
            "id": "p1",
            "kind": "write",
            "summary": "write x",
            "cost": {"description": "none", "estimate_usd": None},
        },
        {"type": "files_touched", "turn_id": "t1", "paths": ["suites/a/x.yaml"]},
        {"type": "error", "turn_id": None, "code": "boom", "message": "m"},
        {"type": "turn_end", "turn_id": "t1", "reason": "complete"},
    ]
    for s in samples:
        ev = chat_event_adapter.validate_python({**BASE, **s})
        assert ev.type == s["type"]


def test_no_chat_event_for_scientific_approvals() -> None:
    schema = json.loads(runner.invoke(app, ["schema", "chat-events"]).output)
    text = json.dumps(schema).lower()
    assert "approve_variant" not in text and "lock" not in text
    types = set(_enum_values(schema, "type"))
    assert types >= {
        "user_message",
        "permission_request",
        "turn_end",
        "cancel",
        "permission_response",
    }
    assert not any("approv" in t or "scientific" in t for t in types)
    with pytest.raises(ValidationError):
        chat_event_adapter.validate_python({**BASE, "type": "variant_approved", "turn_id": "t"})


def _enum_values(schema: dict, key: str) -> list[str]:
    out: list[str] = []
    for d in schema.get("$defs", {}).values():
        const = d.get("properties", {}).get(key, {}).get("const")
        if const:
            out.append(const)
    return out


def test_strict_and_bounded() -> None:
    with pytest.raises(ValidationError):
        chat_event_adapter.validate_python(
            {**BASE, "type": "turn_end", "turn_id": "t", "reason": "complete", "x": 1}
        )
    with pytest.raises(ValidationError):
        chat_event_adapter.validate_python(
            {**BASE, "seq": -1, "type": "turn_end", "turn_id": "t", "reason": "complete"}
        )
    with pytest.raises(ValidationError):
        chat_event_adapter.validate_python(
            {
                **BASE,
                "type": "permission_request",
                "turn_id": "t",
                "id": "p",
                "kind": "approve",
                "summary": "",
            }
        )


def test_client_messages() -> None:
    assert client_message_adapter.validate_python({"type": "user_message", "text": "x"})
    assert client_message_adapter.validate_python(
        {"type": "permission_response", "id": "p", "decision": "deny"}
    )
    assert client_message_adapter.validate_python({"type": "cancel"})
    for bad in [
        {"type": "user_message", "text": ""},
        {"type": "permission_response", "id": "p", "decision": "maybe"},
        {"type": "approve_variant", "id": "x"},
    ]:
        with pytest.raises(ValidationError):
            client_message_adapter.validate_python(bad)


def test_schema_commands() -> None:
    for kind in ("chat-events", "api-events", "agent-spec"):
        r = runner.invoke(app, ["schema", kind])
        assert r.exit_code == 0, r.output
        assert json.loads(r.output)["title"]
