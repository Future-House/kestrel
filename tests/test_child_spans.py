"""Child-span schema, unique-id join, SpanLog, fake Kosmos complete_log. No Edison, no network."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.runner import run_artifact
from kestrel.integrations.kosmos import (
    KOSMOS_SPAN_ROLES,
    kosmos_test_artifact,
    parse_child_span_header,
)
from kestrel.models.child_span import (
    CHILD_SPAN_SCHEMA_VERSION,
    ChildSpan,
    SpanVocab,
    child_span_from_mapping,
)
from kestrel.usage.span_log import SPANS_FILENAME, SpanLog
from kestrel.usage.spans import join_spans_to_usage
from tests.test_kosmos_logs import (
    CHILD,
    EXTRA,
    FILE_ID,
    PROJECT,
    SESSION,
    DumpNS,
    FakeKosmos,
    _agent,
)

PARENT = SESSION
EXTRACT = "11111111-1111-1111-1111-111111111111"
VERIFY = "22222222-2222-2222-2222-222222222222"
UNKNOWN_SPAN = "33333333-3333-3333-3333-333333333333"
UNLABELED = "44444444-4444-4444-4444-444444444444"
SIBLING_PARENT = "55555555-5555-5555-5555-555555555555"


def _ex(eid, *, etype="trajectory", usd=0.0, agent="fixture-worker"):
    return DumpNS(
        execution_id=eid,
        execution_type=etype,
        agent=agent,
        cost_usd=usd,
        input_token_count=1,
        completion_token_count=0,
        by_model=[],
    )


def test_child_span_roundtrip_and_rejects_extra_and_non_scalars():
    span = ChildSpan(
        execution_id=EXTRACT,
        parent_id=PARENT,
        role="extract",
        unit_id="cand-1",
        outcome="ok",
        t_dispatch="2026-11-17T00:00:00+00:00",
        attrs={"pass_number": 5, "e7_round": 0, "prompt_sha256": "abc"},
    )
    again = ChildSpan.model_validate_json(span.model_dump_json())
    assert again == span
    assert again.schema_version == CHILD_SPAN_SCHEMA_VERSION
    with pytest.raises(ValidationError):
        ChildSpan.model_validate(span.model_dump(mode="json") | {"pass_5": True})
    with pytest.raises(ValidationError):
        ChildSpan(
            execution_id=EXTRACT,
            role="extract",
            attrs={"nested": {"no": 1}},
        )


def test_span_vocab_coerces_out_of_vocab_role_not_crash():
    vocab = SpanVocab(roles=list(KOSMOS_SPAN_ROLES))
    span = child_span_from_mapping(
        {"execution_id": EXTRACT, "role": "generation_tasks"},
        vocab=vocab,
    )
    assert span.role == "unknown"
    assert span.attrs.get("role_original") == "generation_tasks"
    kept = child_span_from_mapping({"execution_id": EXTRACT, "role": "verify"}, vocab=vocab)
    assert kept.role == "verify"


def test_join_coverage_and_empty_spans_honest_zero():
    rows = [
        _ex(PARENT, etype="session", usd=0.10, agent="aries"),
        _ex(EXTRACT, usd=1.00),
        _ex(VERIFY, usd=0.50),
        _ex(UNKNOWN_SPAN, usd=0.20),
        _ex(UNLABELED, usd=0.25),
    ]
    spans = [
        ChildSpan(execution_id=EXTRACT, parent_id=PARENT, role="extract"),
        ChildSpan(execution_id=VERIFY, parent_id=PARENT, role="verify"),
        ChildSpan(execution_id=UNKNOWN_SPAN, parent_id=PARENT, role="unknown"),
    ]
    report = join_spans_to_usage(spans, rows, parent_id=PARENT)
    assert report.n_spans == 3
    assert report.n_executions == 4
    assert report.n_labeled == 3
    assert report.n_unlabeled == 1
    assert report.usd_labeled == pytest.approx(1.70)
    assert report.usd_unlabeled == pytest.approx(0.25)
    assert report.coverage_usd == pytest.approx(1.70 / 1.95)
    by = {r.role: r for r in report.by_role}
    assert by["extract"].n == 1 and by["extract"].usd == pytest.approx(1.0)
    assert by["verify"].n == 1 and by["verify"].usd == pytest.approx(0.5)
    assert by["unknown"].n == 2 and by["unknown"].usd == pytest.approx(0.45)

    empty = join_spans_to_usage([], rows, parent_id=PARENT)
    assert empty.n_spans == 0
    assert empty.n_executions == 4
    assert empty.n_labeled == 0
    assert empty.usd_labeled == 0.0
    assert empty.usd_unlabeled == pytest.approx(1.95)
    assert empty.coverage_usd == 0.0


def test_join_sibling_overlap_ignores_subagent_and_missing_usage_is_null():
    session_a = DumpNS(
        execution_id=PARENT,
        cost_usd=0.1,
        subagent_cost_usd=9.99,
        executions=[
            _ex(PARENT, etype="session", usd=0.10, agent="aries"),
            _ex(EXTRACT, usd=1.00),
            _ex(VERIFY, usd=0.50),
        ],
    )
    session_b = DumpNS(
        execution_id=SIBLING_PARENT,
        cost_usd=0.2,
        subagent_cost_usd=9.99,
        executions=[
            _ex(SIBLING_PARENT, etype="session", usd=0.20, agent="aries"),
            _ex(EXTRACT, usd=1.00),
            _ex(UNLABELED, usd=0.25),
        ],
    )
    spans = [
        ChildSpan(execution_id=EXTRACT, role="extract"),
        ChildSpan(execution_id=VERIFY, role="verify"),
    ]
    report = join_spans_to_usage(spans, [session_a, session_b])
    assert report.n_executions == 3
    assert report.usd_labeled == pytest.approx(1.50)
    assert report.usd_unlabeled == pytest.approx(0.25)
    assert 9.99 not in (report.usd_labeled, report.usd_unlabeled)
    assert SIBLING_PARENT in report.parent_ids

    missing = join_spans_to_usage(spans, None)
    assert missing.n_spans == 2
    assert missing.n_executions == 0
    assert missing.usd_labeled is None
    assert missing.usd_unlabeled is None
    assert missing.coverage_usd is None

    partial = join_spans_to_usage(
        spans,
        [_ex(EXTRACT, usd=1.00), _ex(VERIFY, usd=None)],
    )
    assert partial.usd_labeled is None
    assert partial.coverage_usd is None


def test_span_log_append_and_compact(tmp_path):
    log = SpanLog.in_log_dir(tmp_path, vocab=SpanVocab(roles=["extract", "verify"]))
    log.append({"execution_id": EXTRACT, "role": "extract"})
    log.append({"execution_id": EXTRACT, "role": "weird_pass"})
    compacted = log.compact()
    assert len(compacted) == 1
    assert compacted[0].role == "unknown"
    assert compacted[0].attrs.get("role_original") == "weird_pass"
    lines = (tmp_path / SPANS_FILENAME).read_text().strip().splitlines()
    assert len(lines) == 1


class FakeKosmosTree(FakeKosmos):
    def get_job_event_usage(self, execution_id, execution_type):
        self.usage_calls.append((str(execution_id), str(execution_type)))
        rows = [
            _ex(SESSION, etype="session", usd=0.10, agent="aries"),
            _ex(EXTRACT, usd=1.00),
            _ex(VERIFY, usd=0.50),
            _ex(UNKNOWN_SPAN, usd=0.20),
            _ex(UNLABELED, usd=0.25),
            _ex(CHILD, usd=0.05),
        ]
        return DumpNS(
            execution_id=SESSION,
            execution_type="session",
            input_token_count=10,
            completion_token_count=2,
            cost_usd=0.10,
            subagent_input_token_count=99,
            subagent_completion_token_count=99,
            subagent_cost_usd=9.99,
            executions=rows,
        )

    def get_task(self, task_id=None, **kwargs):
        tid = str(task_id)
        if tid in {SESSION, UNLABELED}:
            from tests.test_kosmos_logs import Http404

            raise Http404()
        return super().get_task(task_id=task_id, **kwargs)


def test_fake_kosmos_complete_log_spans_and_coverage(tmp_path, capsys):
    dest = tmp_path / "kosmos_logs" / "fake-span-1"
    fake = FakeKosmosTree()
    agent = _agent(
        fake,
        tmp_path,
        complete_log_dir=dest,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="persona-1",
    )
    agent.emit_span(
        {
            "execution_id": EXTRACT,
            "parent_id": SESSION,
            "role": "extract",
            "unit_id": "src-1",
            "attrs": {"pass_number": 1},
        }
    )
    agent.emit_span(
        {"execution_id": VERIFY, "parent_id": SESSION, "role": "verify", "outcome": "ok"}
    )
    agent.emit_span({"execution_id": UNKNOWN_SPAN, "parent_id": SESSION, "role": "unknown"})
    run = run_artifact(
        kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="fake-span-1"
    )
    assert fake.sends == 1
    assert (dest / SPANS_FILENAME).is_file()
    man = agent.last_manifest
    assert man is not None
    cs = man["child_spans"]
    assert "query" not in man
    assert "prompt" not in str(cs)
    spans = SpanLog.in_log_dir(dest).load()
    roles = {s.execution_id: s.role for s in spans}
    assert roles[EXTRACT] == "extract"
    assert roles[VERIFY] == "verify"
    assert roles[UNKNOWN_SPAN] == "unknown"
    assert UNLABELED not in roles
    assert cs["n_labeled"] == 1  # only CHILD is both observed and project-listed
    assert cs["n_unlabeled"] == 0
    report = join_spans_to_usage(
        SpanLog.in_log_dir(dest).compact(),
        (man.get("cost_usd") or {}).get("executions"),
        parent_id=SESSION,
    )
    print(
        "fake_kosmos_child_spans "
        f"n_spans={report.n_spans} n_executions={report.n_executions} "
        f"n_labeled={report.n_labeled} n_unlabeled={report.n_unlabeled} "
        f"usd_labeled={report.usd_labeled} usd_unlabeled={report.usd_unlabeled} "
        f"coverage_usd={report.coverage_usd} "
        f"roles={ {r.role: {'n': r.n, 'usd': r.usd} for r in report.by_role} }"
    )
    captured = capsys.readouterr()
    assert "n_spans=" in captured.out
    assert CHILD in roles and roles[CHILD] == "unknown"
    assert report.usd_labeled == pytest.approx(1.75)
    assert report.usd_unlabeled == pytest.approx(0.25)
    assert report.coverage_usd == pytest.approx(1.75 / 2.00)
    assert 9.99 not in (report.usd_labeled, report.usd_unlabeled)
    assert run.usage is not None
    assert run.usage.cost.amount == pytest.approx(0.15)


def test_harvest_does_not_invent_spans(tmp_path):
    from kestrel.integrations.kosmos_logs import harvest_kosmos_session

    dest = tmp_path / "h"
    harvest_kosmos_session(FakeKosmos(), dest, session_id=SESSION, project_id=PROJECT, run_id="h")
    assert not (dest / SPANS_FILENAME).exists()
    man = (dest / "manifest.json").read_text()
    assert "child_spans" not in man
    assert "pass_5" not in man


def test_agent_spec_span_vocab_survives_designer_view():
    from kestrel.models import AdapterHandle, AgentSpec

    spec = AgentSpec(
        name="kosmos",
        span_vocab=SpanVocab(roles=list(KOSMOS_SPAN_ROLES)),
        adapter=AdapterHandle(kind="kosmos"),
    )
    view = spec.designer_view()
    assert view.adapter is None
    assert view.span_vocab is not None
    assert "extract" in view.span_vocab.roles


def test_schema_cli_child_span():
    r = CliRunner().invoke(app, ["schema", "child-span"])
    assert r.exit_code == 0
    assert CHILD_SPAN_SCHEMA_VERSION in r.stdout
    assert "execution_id" in r.stdout
    assert "pass_5" not in r.stdout


def test_query_omits_attachment_paths():
    from kestrel.integrations.edison import render_edison_query
    from kestrel.models import TaskInput

    ti = TaskInput(
        task_id="t1",
        prompt="hello",
        context={
            "note": "keep-me",
            "attachments": [{"path": "/secret/paper.pdf", "name": "paper.pdf"}],
        },
    )
    q = render_edison_query(ti)
    assert "hello" in q
    assert "keep-me" in q
    assert "paper.pdf" not in q
    assert "/secret/" not in q


def test_unique_known_usd_trips_cap_on_many_small_children(tmp_path):
    from kestrel.usage.spans import unique_known_usd

    kids = [_ex(f"c{i:04d}-aaaa-aaaa-aaaa-aaaaaaaaaaaa", usd=0.04) for i in range(5)]
    usage = DumpNS(
        execution_id=SESSION,
        cost_usd=0.01,
        subagent_cost_usd=0.01,
        executions=[_ex(SESSION, etype="session", usd=0.01, agent="aries"), *kids],
    )
    assert unique_known_usd(usage) == pytest.approx(0.21)
    assert unique_known_usd(usage, execution_ids={SESSION}) == pytest.approx(0.01)
    fake = FakeKosmos()
    fake.get_job_event_usage = lambda *a, **k: usage
    fake.get_tasks = lambda **kw: [
        {"id": child.execution_id, "status": "in progress"} for child in kids
    ]
    agent = _agent(fake, tmp_path, min_runtime_s=0)
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="many")
    assert run.usage.cost.amount == pytest.approx(0.21)
    assert fake.cancels == []
    assert fake.interrupts == []


def test_attachments_uploaded_and_passed_to_send(tmp_path):
    blob = tmp_path / "schema.json"
    blob.write_text('{"type":"object"}', encoding="utf-8")
    fake = FakeKosmos()
    agent = _agent(
        fake,
        tmp_path,
        attachments=[{"path": blob, "name": "kosmos_schema.json"}],
        project_id=PROJECT,
        persona_id="persona-1",
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="att")
    assert fake.uploads == [
        {"name": "kosmos_schema.json", "path": str(blob), "project_id": PROJECT}
    ]
    assert fake.last_storage_ids == ["ds-1"]
    assert fake.sends == 1


def test_ingest_kestrel_spans_jsonl_prompt_addendum(tmp_path):
    dest = tmp_path / "addendum"
    dest.mkdir()
    (dest / "kestrel_spans.jsonl").write_text(
        ChildSpan(execution_id=CHILD, parent_id=SESSION, role="extract").model_dump_json() + "\n",
        encoding="utf-8",
    )
    fake = FakeKosmos()
    agent = _agent(fake, tmp_path, complete_log_dir=dest, project_id=PROJECT, persona_id="p")
    agent.last_session_id = SESSION
    agent.complete_log(dest)
    roles = {s.execution_id: s.role for s in SpanLog.in_log_dir(dest).load()}
    assert roles.get(CHILD) == "extract"


def test_structured_send_message_role_without_query_parse(tmp_path):
    class RoleSend(FakeKosmos):
        def get_conversation(self, session_id, limit=50):
            conv = super().get_conversation(session_id, limit=limit)
            conv.messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "name": "send_message",
                            "arguments": {
                                "role": "verify",
                                "execution_id": CHILD,
                                "text": "DO-NOT-USE-AS-ROLE",
                            },
                        }
                    ],
                }
            )
            return conv

    fake = RoleSend()
    agent = _agent(
        fake,
        tmp_path,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="role")
    log_dir = tmp_path / "role"
    roles = {s.execution_id: s.role for s in SpanLog.in_log_dir(log_dir).load()}
    assert roles.get(CHILD) == "verify"
    dumped = (log_dir / SPANS_FILENAME).read_text()
    assert "DO-NOT-USE-AS-ROLE" not in dumped


def test_cli_probe_artifact_review_gate_and_relative_attachment(tmp_path, monkeypatch):
    from kestrel.integrations import kosmos
    from kestrel.integrations.kosmos import (
        KOSMOS_PROBE_ATTACHMENT_NAME,
        kosmos_cli_probe_artifact,
        kosmos_probe_artifact_path,
        kosmos_probe_attachment_path,
    )
    from kestrel.models.validate import validate_artifact_file
    from kestrel.recipes.verifier import review_gate

    monkeypatch.setattr(kosmos, "kosmos_probe_dir", lambda: tmp_path)
    blob = kosmos_probe_attachment_path()
    if not blob.is_file():
        blob.write_text('{"probe": true}\n', encoding="utf-8")
    art = kosmos_cli_probe_artifact()
    assert art.review is None
    assert "kestrel.child_span role=verify" in art.tasks[0].prompt
    ok, why = review_gate(art)
    assert ok, why
    kosmos_probe_artifact_path().write_text(art.model_dump_json(indent=2) + "\n", encoding="utf-8")
    loaded, errors = validate_artifact_file(kosmos_probe_artifact_path())
    assert errors == [] and loaded is not None
    assert loaded.review is None
    att = loaded.tasks[0].context["attachments"][0]
    assert att["name"] == KOSMOS_PROBE_ATTACHMENT_NAME
    assert att["path"] == "probe.json"
    assert Path(att["path"]).is_absolute() is False


def test_task_context_attachments_upload_and_omit_paths(tmp_path):
    from kestrel.execution.runner import task_input
    from kestrel.integrations.edison import render_edison_query
    from kestrel.integrations.kosmos import kosmos_cli_probe_artifact

    blob = tmp_path / "probe.json"
    blob.write_text('{"probe": true}\n', encoding="utf-8")
    fake = FakeKosmos()
    agent = _agent(
        fake,
        tmp_path,
        attachment_bases=[blob.parent],
        project_id=PROJECT,
        persona_id="p",
    )
    art = kosmos_cli_probe_artifact()
    query = render_edison_query(task_input(art.tasks[0]))
    assert str(blob) not in query
    assert "probe.json" not in query
    assert "/fixtures/" not in query
    run_artifact(art, agent, complete_log_root=tmp_path, run_id="ctx-att")
    assert fake.uploads and fake.uploads[0]["name"] == "kestrel_probe.json"
    assert fake.last_storage_ids == ["ds-1"]
    man = agent.last_manifest
    assert man is not None
    send = man.get("send") or {}
    assert send.get("n_attachments") >= 1
    assert send.get("query_contains_attachment_path") is False
    assert SESSION not in (fake.cancels or [])


def test_harvested_kestrel_spans_jsonl_is_ingested(tmp_path):
    class LedgerFiles(FakeKosmos):
        def search_data_storage(self, criteria=None, limit=10, offset=0, **kwargs):
            self.search_calls.append({"criteria": criteria, "offset": offset, "limit": limit})
            if offset:
                return []
            return [
                {
                    "data_storage": {"id": FILE_ID, "name": "kestrel_spans.jsonl"},
                    "score": 1.0,
                }
            ]

        def get_data_storage_entry(self, data_storage_id, **kwargs):
            return DumpNS(
                data_storage=DumpNS(id=str(data_storage_id), name="kestrel_spans.jsonl"),
                content=ChildSpan(
                    execution_id=CHILD, parent_id=SESSION, role="extract"
                ).model_dump_json()
                + "\n",
            )

    dest = tmp_path / "ledger"
    fake = LedgerFiles()
    agent = _agent(fake, tmp_path, complete_log_dir=dest, project_id=PROJECT, persona_id="p")
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="ledger")
    roles = {s.execution_id: s.role for s in SpanLog.in_log_dir(dest).load()}
    assert roles.get(CHILD) == "extract"


def test_span_addendum_sends_once_when_unnamed(tmp_path):
    from kestrel.integrations.kosmos import KOSMOS_SPAN_LEDGER_ADDENDUM

    class SendNoHeader(FakeKosmos):
        def get_conversation(self, session_id, limit=50):
            conv = super().get_conversation(session_id, limit=limit)
            conv.messages.append(_header_conv("confirm 323 with no machine header"))
            return conv

    fake = SendNoHeader()
    agent = _agent(
        fake,
        tmp_path,
        span_addendum=True,
        cancel_when_child_appears=True,
        min_runtime_s=0,
        project_id=PROJECT,
        persona_id="p",
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="add")
    assert fake.sends == 2
    assert fake.last_message == KOSMOS_SPAN_LEDGER_ADDENDUM
    assert fake.last_session_kw is not None
    assert CHILD in fake.cancels or EXTRA in fake.cancels
    assert SESSION not in fake.cancels


def test_span_addendum_skipped_when_structured_role(tmp_path):
    class RoleSend(FakeKosmos):
        def get_conversation(self, session_id, limit=50):
            conv = super().get_conversation(session_id, limit=limit)
            conv.messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "name": "send_message",
                            "arguments": {"role": "verify", "execution_id": CHILD},
                        }
                    ],
                }
            )
            return conv

    fake = RoleSend()
    agent = _agent(
        fake,
        tmp_path,
        span_addendum=True,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        cancel_when_child_appears=True,
        min_runtime_s=0,
        project_id=PROJECT,
        persona_id="p",
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="add-named")
    assert fake.sends == 1


def test_parse_child_span_header_first_line_only_ignores_body_and_query():
    body = (
        "kestrel.child_span role=verify execution_id="
        f"{CHILD} unit_id=toy\n"
        "extract this paper and run deep_dive on genomes. query=paperqa"
    )
    parsed = parse_child_span_header(body)
    assert parsed is not None
    assert parsed["role"] == "verify"
    assert parsed["execution_id"] == CHILD
    assert parsed["unit_id"] == "toy"
    assert parse_child_span_header("please confirm 323\nkestrel.child_span role=extract\n") is None
    assert parse_child_span_header("extract this paper") is None
    assert parse_child_span_header("") is None
    assert parse_child_span_header(None) is None
    # Tight first-line pattern: trailing science on the same line is not a header.
    assert parse_child_span_header("kestrel.child_span role=verify The product is 323") is None


def _header_conv(display_text, *, extra_args=None):
    args = {"channel": "agent", "wait": True, "display_text": display_text}
    if extra_args:
        args.update(extra_args)
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"name": "send_message", "arguments": args}],
    }


class HeaderKosmos(FakeKosmos):
    def __init__(self, display_text, **kw):
        super().__init__(**kw)
        self._display_text = display_text

    def get_conversation(self, session_id, limit=50):
        conv = super().get_conversation(session_id, limit=limit)
        conv.messages.append(_header_conv(self._display_text))
        return conv


def test_display_text_header_names_one_child_without_reading_body(tmp_path):
    text = (
        "kestrel.child_span role=verify\n"
        "The product is 323. DO-NOT-USE-AS-ROLE extract paperqa deep_dive"
    )
    fake = HeaderKosmos(text)
    agent = _agent(
        fake,
        tmp_path,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
        cancel_when_child_appears=True,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="hdr")
    dest = tmp_path / "hdr"
    spans = SpanLog.in_log_dir(dest).load()
    roles = {s.execution_id: s for s in spans}
    assert CHILD in roles
    assert roles[CHILD].role == "verify"
    assert roles[CHILD].attrs.get("role_source") == "display_text_header"
    assert roles[CHILD].attrs.get("role_join") == "pending_one_child"
    dumped = (dest / SPANS_FILENAME).read_text()
    assert "DO-NOT-USE-AS-ROLE" not in dumped
    assert "extract this" not in dumped
    cs = (agent.last_manifest or {}).get("child_spans") or {}
    assert cs.get("n_named") >= 1
    assert cs.get("named_role_pass") is True
    assert CHILD in fake.cancels
    assert SESSION not in fake.cancels


def test_display_text_header_does_not_read_query(tmp_path):
    class QueryTrap(FakeKosmos):
        def get_conversation(self, session_id, limit=50):
            conv = super().get_conversation(session_id, limit=limit)
            conv.messages.append(
                _header_conv(
                    "please confirm 323",
                    extra_args={"query": "role=extract paperqa deep_dive"},
                )
            )
            return conv

    fake = QueryTrap()
    agent = _agent(
        fake,
        tmp_path,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="qtrap")
    roles = {s.execution_id: s.role for s in SpanLog.in_log_dir(tmp_path / "qtrap").load()}
    assert roles.get(CHILD) == "unknown"
    cs = (agent.last_manifest or {}).get("child_spans") or {}
    assert cs.get("n_named", 0) == 0
    assert cs.get("named_role_pass") is False


def test_two_new_children_do_not_guess_pending_role(tmp_path):
    class TwoKids(HeaderKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            rows = [
                _ex(SESSION, etype="session", usd=0.10, agent="aries"),
                _ex(CHILD, usd=0.05),
                _ex(EXTRA, usd=0.05),
            ]
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                cost_usd=0.10,
                subagent_cost_usd=9.99,
                executions=rows,
            )

    fake = TwoKids("kestrel.child_span role=verify\nconfirm 323")
    agent = _agent(
        fake,
        tmp_path,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
        cancel_when_child_appears=True,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="two")
    roles = {s.execution_id: s.role for s in SpanLog.in_log_dir(tmp_path / "two").load()}
    assert roles.get(CHILD) == "unknown"
    assert roles.get(EXTRA) == "unknown"
    cs = (agent.last_manifest or {}).get("child_spans") or {}
    assert cs.get("n_named", 0) == 0
    assert cs.get("named_role_pass") is False
    assert 9.99 not in (
        cs.get("usd_labeled"),
        cs.get("usd_unlabeled"),
    )


def test_header_with_execution_id_does_not_need_pending_join(tmp_path):
    fake = HeaderKosmos(f"kestrel.child_span role=verify execution_id={CHILD}\nconfirm 323")
    agent = _agent(
        fake,
        tmp_path,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="hdr-id")
    loaded = SpanLog.in_log_dir(tmp_path / "hdr-id").load()
    span = next(s for s in loaded if s.execution_id == CHILD)
    assert span.role == "verify"
    assert span.attrs.get("role_source") == "display_text_header"
    assert span.attrs.get("role_join") is None


def test_ledger_last_wins_over_python_unknown(tmp_path):
    dest = tmp_path / "lw"
    dest.mkdir()
    (dest / "kestrel_spans.jsonl").write_text(
        ChildSpan(execution_id=CHILD, parent_id=SESSION, role="extract").model_dump_json() + "\n",
        encoding="utf-8",
    )
    fake = FakeKosmos()
    agent = _agent(
        fake,
        tmp_path,
        complete_log_dir=dest,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="lw")
    span = next(s for s in SpanLog.in_log_dir(dest).compact() if s.execution_id == CHILD)
    assert span.role == "extract"
    assert span.attrs.get("role_source") == "kestrel_spans.jsonl"
    cs = (agent.last_manifest or {}).get("child_spans") or {}
    assert cs.get("n_named") >= 1
    assert cs.get("named_role_pass") is True


def test_out_of_vocab_header_stays_unknown_with_original(tmp_path):
    fake = HeaderKosmos("kestrel.child_span role=generation_tasks\nconfirm 323")
    agent = _agent(
        fake,
        tmp_path,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
        min_runtime_s=0,
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="oov")
    span = next(s for s in SpanLog.in_log_dir(tmp_path / "oov").load() if s.execution_id == CHILD)
    assert span.role == "unknown"
    assert span.attrs.get("role_original") == "generation_tasks"


def test_harvest_applies_display_text_header_when_loop_never_saw_child(tmp_path):
    dest = tmp_path / "lag-header"
    dest.mkdir()
    fake = HeaderKosmos(
        "kestrel.child_span role=verify\nconfirm 323",
        extra_task=False,
        missing_child=True,
    )
    agent = _agent(
        fake,
        tmp_path,
        complete_log_dir=dest,
        span_vocab=list(KOSMOS_SPAN_ROLES),
        project_id=PROJECT,
        persona_id="p",
    )
    agent.last_session_id = SESSION
    agent.complete_log(dest)
    span = next(s for s in SpanLog.in_log_dir(dest).compact() if s.execution_id == CHILD)
    assert span.role == "verify"
    assert span.attrs.get("role_source") == "display_text_header"
    cs = (agent.last_manifest or {}).get("child_spans") or {}
    assert cs.get("named_role_pass") is True


def test_kosmos_test_prompt_requires_display_text_header():
    prompt = kosmos_test_artifact().tasks[0].prompt
    assert "kestrel.child_span role=verify" in prompt
    assert "17 * 19" in prompt or "17*19" in prompt
    assert "/Users/" not in prompt
    assert "data/" not in prompt


def test_max_children_cancels(tmp_path):
    fake = FakeKosmos()
    agent = _agent(
        fake,
        tmp_path,
        max_children=1,
        min_runtime_s=0,
        project_id=PROJECT,
        persona_id="p",
    )
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="mc")
    assert CHILD in fake.cancels
