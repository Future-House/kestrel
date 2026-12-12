"""Render a standalone, private view of a retained research record."""

from collections import Counter, defaultdict
from html import escape
from itertools import combinations


def _show(value: object) -> str:
    return "—" if value is None else escape(str(value))


def _link(anchor: str, label: object) -> str:
    return f'<a href="#{anchor}">{_show(label)}</a>'


def _table(headers, rows) -> str:
    # Cells are escaped text or markup constructed by this module.
    head = "".join(f'<th scope="col">{header}</th>' for header in headers)
    body = "".join(
        (f'<tr id="{anchor}">' if anchor else "<tr>")
        + "".join(f"<td>{cell}</td>" for cell in cells)
        + "</tr>\n"
        for anchor, cells in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _session(observations, source, summary, anchors, finding_groups) -> str:
    by_id = {obs["id"]: obs["ref"] for obs in observations}
    children = Counter(obs["parent_id"] for obs in observations)
    calls = defaultdict(list)
    results = defaultdict(Counter)
    for obs in observations:
        for call in obs.get("tool_calls") or []:
            calls[call["id"]].append((obs["ref"], call["name"]))
        if obs["kind"] == "tool_call" and obs["tool_call_id"]:
            calls[obs["tool_call_id"]].append((obs["ref"], obs["tool_name"]))
        elif obs["kind"] == "tool_result":
            results[obs["tool_name"]][obs["failed"]] += 1

    rows = []
    for obs in observations:
        ref = obs["ref"]
        record = obs["record"]
        details = []
        for call in obs.get("tool_calls") or []:
            details.append(f"Saved call: {_show(call['name'])} ({_show(call['id'])})")
        if obs["tool_name"] is not None:
            details.append(_show(obs["tool_name"]))
        if obs["tool_call_id"] and obs["kind"] == "tool_result":
            matches = calls.get(obs["tool_call_id"], [])
            if len(matches) > 1:
                details.append("ambiguous call ID")
            elif matches and (
                obs["tool_name"] is None or matches[0][1] in (None, obs["tool_name"])
            ):
                details.append(_link(anchors[matches[0][0]], "saved call record"))
            else:
                details.append("matching call unavailable")
        if obs["tool_result_id"] in by_id:
            details.append(_link(anchors[by_id[obs["tool_result_id"]]], "saved tool result"))
        if obs["failed"] is not None:
            details.append("failure/abort flag" if obs["failed"] else "no failure flag set")
        if children[obs["id"]] > 1:
            details.append(f"{children[obs['id']]} recorded children")
        for finding in finding_groups.get(ref, []):
            details.append(f"Finding: {_show(finding['subject_id'])} — {_show(finding['status'])}")
            details.extend(
                f"Evidence: {_show(e['path'])} ({_show(e['state'])}; {_show(e['sha256'])})"
                for e in finding["evidence"].values()
            )
        usage = obs["usage"] if obs["kind"] == "assistant" and not obs["excluded_usage"] else None
        tokens = usage["tokens"]["total"] if usage else None
        parent = obs["parent_id"]
        rows.append(
            (
                anchors[ref],
                (
                    f"{record['line']}: <code>{_show(obs['id'])}</code>",
                    _show(obs["recorded_at"]),
                    f"{_show(obs['kind'])}<br><small>{_show(obs['origin'])}</small>",
                    _link(anchors[by_id[parent]], parent) if parent in by_id else _show(parent),
                    "<br>".join(details) or "—",
                    _show(tokens),
                ),
            )
        )
    resources = (
        ("Assistant records", summary["assistant_messages"]),
        ("Records with explicit token totals", summary["messages_with_token_total"]),
        ("Assistant tokens", (summary["assistant_tokens"] or {}).get("total")),
        ("Assistant USD, provider-reported subtotal", summary["provider_reported_usd_subtotal"]),
        ("Assistant USD, catalog-estimated subtotal", summary["catalog_estimated_usd_subtotal"]),
        ("Assistant records without measured USD", summary["assistant_messages_without_cost"]),
        ("Kestrel summed audit seconds", summary["audit_seconds_sum"]),
        ("Kestrel summed probe seconds (includes audit time)", summary["probe_seconds_sum"]),
    )
    tools = (
        _table(
            ("Tool", "Result records", "Failure flags", "Unknown outcomes"),
            (
                (None, (_show(name), str(counts.total()), str(counts[True]), str(counts[None])))
                for name, counts in results.items()
            ),
        )
        if results
        else "<p>No saved tool results.</p>"
    )
    tail = " An unterminated final record was ignored." if source["ignored_partial_tail"] else ""
    return (
        f"<section><h2>{_show(source['session_id'])}</h2>"
        f"<p>{_show(source['source_format'])}; source digest: "
        f"<code>{_show(source['source_prefix_sha256'])}</code>.{tail}</p>"
        "<h3>Captured resources</h3>"
        + _table(("Measurement", "Value"), ((None, (label, _show(v))) for label, v in resources))
        + "<h3>Tool results</h3>"
        + tools
        + "<h3>Saved activity timeline</h3>"
        + _table(
            (
                "Source line and ID",
                "Recorded time",
                "Activity",
                "Recorded parent",
                "Details",
                "Assistant tokens",
            ),
            rows,
        )
        + "</section>"
    )


def _notes(notes, anchors) -> str:
    if not notes:
        return ""
    groups = defaultdict(list)
    note_anchors = {note["id"]: f"note-{i}" for i, note in enumerate(notes)}
    rows = []
    for note in notes:
        features = note.get("functional_features")
        if features:
            groups[note["method"]].append((note["id"], set(features)))
        rows.append(
            (
                note_anchors[note["id"]],
                (
                    f"{_show(note['id'])}<br>"
                    f"<small>{_show(note['kind'])}; {_show(note['origin'])}</small>",
                    _show(note["text"]),
                    "<br>".join(_link(anchors[ref], ref) for ref in note["observation_refs"]),
                    "<br>".join(
                        f"{_show(e['uri'])} ({_show(e['sha256'])})" for e in note["evidence"]
                    ),
                    "<br>".join([_show(note["method"]), *map(_show, features or [])]),
                    _link(note_anchors[note["revises"]], note["revises"])
                    if note["revises"]
                    else "—",
                ),
            )
        )
    pairs = []
    for method, coded in groups.items():
        for (left, a), (right, b) in combinations(coded, 2):
            score = len(a & b) / len(a | b)
            pairs.append(
                (
                    None,
                    (
                        _show(method),
                        _link(note_anchors[left], left),
                        _link(note_anchors[right], right),
                        f'<meter min="0" max="1" value="{score}"></meter> {score:.3f}',
                    ),
                )
            )
    return (
        "<h2>Scientific notes</h2>"
        + _table(
            (
                "Note",
                "Annotation",
                "Activities",
                "Evidence references",
                "Method and features",
                "Revises",
            ),
            rows,
        )
        + "<h2>Functional approach comparison</h2>"
        "<p>Retrospective Jaccard overlap of supplied feature labels within each declared method. "
        "Uncoded notes have no comparison. Revisions are retained as supplied; review them before "
        "comparing runs. Overlap does not establish basins or quality.</p>"
        + (
            _table(("Method", "First design", "Second design", "Feature overlap"), pairs)
            if pairs
            else "<p>No comparable coded pairs.</p>"
        )
    )


def render_trajectory_html(record: dict) -> str:
    """Render the private research record, without resolving artifacts or contacting a provider."""
    observed = {obs["ref"]: obs for obs in record["observations"]}
    anchors = {ref: f"observation-{i}" for i, ref in enumerate(observed)}
    finding_groups = defaultdict(list)
    for finding in record["findings"]:
        finding_groups[finding["observation_ref"]].append(finding)
    sessions = {source["session_id"]: source for source in record["sources"]}
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Research trajectory</title>'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<style>body{font:1rem system-ui;margin:2rem}table{border-collapse:collapse;margin:1rem 0}"
        "th,td{padding:.45rem;text-align:left;vertical-align:top;"
        "border:1px solid gray;overflow-wrap:anywhere}"
        "tr:target{outline:3px solid currentColor}code{overflow-wrap:anywhere}</style>"
        "<main><h1>Research trajectory</h1><p>Private export. "
        "Activities are in saved observation order; timestamps need not be ordered. "
        "Recorded parents and call IDs are links, not causal edges. "
        "Missing measurements (—) are not zero. Totals are per session; shared history may recur. "
        "Tool results alone do not establish parallelism, delegation, retries, or tool cost.</p>"
        + "".join(
            _session(
                [observed[ref] for ref in entry["observation_refs"]],
                sessions[entry["session_id"]],
                entry["summary"],
                anchors,
                finding_groups,
            )
            for entry in record["summaries"]
        )
        + _notes(record["notes"], anchors)
        + "<p>See research.json for source record digests and full findings.</p></main></html>\n"
    )
