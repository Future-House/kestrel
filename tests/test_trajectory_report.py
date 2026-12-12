import hashlib
import json
from html.parser import HTMLParser

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.reports.provenance import observation_ref, reproduce_research_record


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.links = []
        self.tags = set()
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if "href" in attrs:
            self.links.append(attrs["href"])


def test_private_trajectory_links_recorded_work_and_coded_approaches(tmp_path):
    source = tmp_path / "pi.jsonl"

    def entry(id, parent, role, **message):
        return {
            "id": id,
            "parentId": parent,
            "type": "message",
            "message": {"role": role, **message},
        }

    assistant = entry(
        "a",
        None,
        "assistant",
        usage={"input": 3, "output": 2, "totalTokens": 5},
        content=[
            {
                "type": "toolCall",
                "id": "call-1",
                "name": "subagent",
                "arguments": {"task": "SECRET"},
            },
            {"type": "toolCall", "id": "same", "name": "read"},
            {"type": "thinking", "thinking": "SECRET"},
        ],
    )
    records = [
        {"type": "session", "version": 3, "id": "session"},
        assistant,
        assistant,
        entry("r", "a", "toolResult", toolCallId="call-1", toolName="subagent", isError=True),
        entry("b", "a", "assistant", content=[{"type": "toolCall", "id": "same", "name": "read"}]),
        entry("s", "b", "toolResult", toolCallId="same", toolName="read", content="SECRET"),
    ]
    original = "".join(json.dumps(row) + "\n" for row in records).encode()
    source.write_bytes(original + b'{"partial":')
    notes = tmp_path / "notes.json"

    def design(id, observation, features, method="solver-codebook/v1"):
        return {
            "id": id,
            "kind": "design",
            "origin": "human_annotation",
            "text": "<script>note</script>",
            "method": method,
            "observation_refs": [observation_ref("session", observation)],
            "evidence": [{"uri": "urn:example:artifact", "sha256": "sha256:" + "a" * 64}],
            "functional_features": features,
        }

    annotations = [
        design("analytic", "r", ["closed-form", "linear"]),
        design("numeric", "s", ["iteration", "linear"]),
        design("other", "s", ["linear"], "other-codebook/v1"),
    ]
    notes.write_text(json.dumps(annotations))
    runner = CliRunner()
    out = tmp_path / "report"

    def report(*args):
        return runner.invoke(app, ["report", str(source), "--out", str(out), *args])

    assert report("--trajectory-html").exit_code == 2
    assert not out.exists()
    assert report("--private", "--notes", str(notes)).exit_code == 0
    assert not (out / "trajectory.html").exists()
    assert not (out / "trace.json").exists()
    assert "functional_features" not in (out / "publication.json").read_text()
    notes.write_text(json.dumps([design("bad", "missing", ["linear"])]))
    out = tmp_path / "timeline"
    assert report("--private", "--trajectory-html", "--notes", str(notes)).exit_code == 2
    assert not out.exists()
    assert source.read_bytes() == original + b'{"partial":'
    notes.write_text(json.dumps(annotations))
    result = report("--private", "--trajectory-html", "--notes", str(notes))
    assert result.exit_code == 0, result.output
    html = (out / "trajectory.html").read_text()
    page = Page(html)
    assert len(page.ids) == len(set(page.ids))
    assert page.links and all(link[1:] in page.ids for link in page.links)
    assert "script" not in page.tags and "SECRET" not in html
    assert "&lt;script&gt;note&lt;/script&gt;" in html
    assert "0.333" in html and "0.500" not in html
    assert "ambiguous call ID" in html and "2 recorded children" in html
    assert '<a href="#observation-0">saved call record</a>' in html
    assert html.count(">saved call record</a>") == 1
    assert "subagent" in html and "unterminated" in html
    saved = json.loads((out / "research.json").read_text())
    rebuilt = reproduce_research_record(saved)
    assert rebuilt["notes"] == [{"revises": None, **note} for note in annotations]
    assert rebuilt["summaries"] == saved["summaries"]
    summary = rebuilt["summaries"][0]["summary"]
    assert summary["assistant_tokens"]["total"] is None
    assert summary["assistant_messages"] == 2 and summary["messages_with_token_total"] == 1
    assert "<td>5</td>" in html
    assert summary["tool_results"] == 2 and summary["tool_failures"] == 1
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["files"]["trajectory.html"] == hashlib.sha256(html.encode()).hexdigest()
    assert report("--private", "--trajectory-html").exit_code == 2
    assert (out / "trajectory.html").read_text() == html

    source.write_bytes(original + b'{"id":"done","type":"custom","parentId":"s"}\n')
    out = tmp_path / "recovered"
    result = report("--private", "--trajectory-html")
    assert result.exit_code == 0, result.output
    assert "unterminated" not in (out / "trajectory.html").read_text()
