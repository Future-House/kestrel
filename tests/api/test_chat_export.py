from __future__ import annotations

from kestrel.api.chat.export import format_chat_export, persist_chat_session


def test_export_joins_deltas_until_assistant_message(tmp_path) -> None:
    events = [
        {"type": "user_message", "text": "hello"},
        {"type": "assistant_delta", "message_id": "m1", "text": "Hel"},
        {"type": "assistant_delta", "message_id": "m1", "text": "lo"},
        {"type": "assistant_message", "message_id": "m1", "text": "Hello!"},
        {"type": "turn_end", "reason": "complete"},
    ]
    text = format_chat_export(session_id="s-1", engine="replay", mode="design", events=events)
    assert "session_id: s-1" in text
    assert "engine: replay" in text
    assert "You: hello" in text
    assert "Assistant: Hello!" in text
    assert "Assistant: Hello" not in text.split("Assistant: Hello!")[0]
    assert "Turn end: complete" in text
    assert "--- kestrel.chat/v1 ---" in text
    assert '"type":"user_message"' in text
    dest = persist_chat_session(
        tmp_path, session_id="s-1", engine="replay", mode="design", events=events
    )
    assert dest is not None and dest.read_text(encoding="utf-8") == text
    empty = persist_chat_session(
        tmp_path, session_id="s-empty", engine="replay", mode="design", events=[]
    )
    assert empty is None
