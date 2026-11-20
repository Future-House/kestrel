"""Sync JSONL writer for AUT child spans. No model calls, no network."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kestrel.models.child_span import ChildSpan, SpanVocab, child_span_from_mapping
from kestrel.usage.spans import unique_spans

SPANS_FILENAME = "spans.jsonl"


class SpanLog:
    """Append ``kestrel.child_span/v1`` records to a JSONL file.

    Default filename is ``spans.jsonl`` under the gitignored Kosmos complete-log dir.
    """

    def __init__(self, path: Path | str, *, vocab: SpanVocab | None = None):
        self.path = Path(path)
        self.vocab = vocab

    @classmethod
    def in_log_dir(cls, dest: Path | str, *, vocab: SpanVocab | None = None) -> SpanLog:
        return cls(Path(dest) / SPANS_FILENAME, vocab=vocab)

    def has(self, execution_id: str) -> bool:
        return execution_id in unique_spans(self.load())

    def append(
        self,
        span: ChildSpan | dict[str, Any],
        *,
        if_absent: bool = False,
    ) -> ChildSpan:
        record = child_span_from_mapping(span, vocab=self.vocab)
        if if_absent and self.has(record.execution_id):
            return unique_spans(self.load())[record.execution_id]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(record.model_dump_json() + "\n")
        return record

    def load(self) -> list[ChildSpan]:
        if not self.path.is_file():
            return []
        out: list[ChildSpan] = []
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            text = raw.strip()
            if not text:
                continue
            out.append(child_span_from_mapping(json.loads(text), vocab=self.vocab))
        return out

    def ingest_jsonl(self, path: Path | str, *, role_source: str | None = None) -> int:
        """Merge another JSONL of child spans (submitter / prompt-addendum ledger)."""
        src = Path(path)
        if not src.is_file():
            return 0
        n = 0
        for raw in src.read_text(encoding="utf-8").splitlines():
            text = raw.strip()
            if not text:
                continue
            payload = json.loads(text)
            if role_source and isinstance(payload, dict):
                attrs = dict(payload.get("attrs") or {})
                attrs.setdefault("role_source", role_source)
                payload = {**payload, "attrs": attrs}
            self.append(payload)
            n += 1
        return n

    def compact(self) -> list[ChildSpan]:
        """Rewrite the file last-wins unique by ``execution_id``."""
        ordered = list(unique_spans(self.load()).values())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as fh:
            for span in ordered:
                fh.write(span.model_dump_json() + "\n")
        return ordered


def copy_spans(
    src: SpanLog | Iterable[ChildSpan],
    dest_dir: Path | str,
    *,
    vocab: SpanVocab | None = None,
) -> SpanLog:
    log = SpanLog.in_log_dir(dest_dir, vocab=vocab)
    records = src.load() if isinstance(src, SpanLog) else list(src)
    for span in unique_spans(records).values():
        log.append(span)
    log.compact()
    return log
