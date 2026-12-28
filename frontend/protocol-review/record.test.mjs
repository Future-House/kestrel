import assert from "node:assert/strict";
import test from "node:test";

const result = (id, content) => ({
  id, ref: id, kind: "tool_result", tool_name: "bash", parent_id: "assistant", tool_call_id: "call",
  content,
});
const assistant = {id: "assistant", ref: "assistant", tool_calls: [{id: "call", name: "bash"}]};
const results = [
  result("metrics", [{type: "text", text: "RMSE 49.60 ms"}]),
  result("empty", [{type: "text", text: ""}]),
  result("missing", [{type: "image"}]),
  result("long", [{type: "text", text: "x".repeat(8000) + "omitted"}]),
];
const codex = ["failed", "passed"].flatMap((status, i) => {
  const id = `patch-${i}`;
  const audit = `audit-${i}`;
  return [
    {id, ref: id, kind: "tool_result", tool_name: "apply_patch"},
    {id: audit, ref: audit, kind: "verification", tool_result_id: id,
      audit: {changed_path: "result.json", findings: [{status}]}},
  ];
});
const codexFindings = codex.filter(item => item.audit).map(item => ({
  ref: item.ref + "/finding/0",
  observation_ref: item.ref,
  protocol: {sha256: "reviewed-protocol"},
  status: item.audit.findings[0].status,
  subject_id: "result",
  requirement: {id: "metric"},
}));
const observations = [assistant, ...results];
globalThis.document = {getElementById: () => ({
  textContent: JSON.stringify({
    index: {stages: [], workers: [], submissions: []},
    record: {
      observations: [...observations, ...codex],
      findings: codexFindings,
      sources: [{session_id: "codex", source_format: "codex_rollout/v1"}],
      summaries: [
        {session_id: "session", observation_refs: observations.map(obs => obs.ref)},
        {session_id: "codex", observation_refs: codex.map(obs => obs.ref)},
      ],
    },
    raw: {session: {
      assistant: JSON.stringify({message: {content: [
        {type: "toolCall", id: "unrelated", arguments: {command: "unrelated command"}},
        {type: "toolCall", id: "call", arguments: {command: "python3 evaluate.py"}},
      ]}}),
      ...Object.fromEntries(results.map(obs => [obs.id,
        JSON.stringify({message: {content: obs.content}})])),
    }},
  }),
})};

const {bashCommand, bashOutputPreview, checkStatus, obsLabel, workerHealth} = await import("./record.ts");

test("Bash inspector resolves the recorded call and previews only saved text", () => {
  const [metrics, empty, missing, long] = results;
  assert.equal(bashCommand(metrics), "python3 evaluate.py");
  assert.equal(bashCommand({...metrics, tool_call_id: "unknown"}), null);
  assert.deepEqual(bashOutputPreview(metrics), {text: "RMSE 49.60 ms", truncated: false});
  assert.deepEqual(bashOutputPreview(empty), {text: "", truncated: false});
  assert.deepEqual(bashOutputPreview(missing), {text: null, truncated: false});
  assert.deepEqual(bashOutputPreview(long), {text: "x".repeat(8000), truncated: true});
});


test("Audited Codex patches are linked from failure to passing recheck", () => {
  assert.equal(checkStatus(codexFindings[0]), "Failed, later passed");
  assert.equal(checkStatus(codexFindings[1]), "Passed on recheck");
  assert.equal(workerHealth("codex").text, "1 passed check");
});

// Each payload loads its own module instance, as each review file does.
async function load(name, payload) {
  globalThis.document = {getElementById: () => ({textContent: JSON.stringify(payload)})};
  return import("./record.ts?" + name);
}
const sha = char => char.repeat(64);
const evidence = {
  citation: {path: "citation.json", state: "read", sha256: sha("a"), detail: null},
  source: {path: "source.txt", state: "read", sha256: sha("b"), detail: null},
};
const check = (ref, status, extra = {}) => ({
  ref: ref + "/finding/0", observation_ref: ref, protocol: {id: "quote", version: 1, sha256: sha("c")},
  subject_id: "quote", requirement: {id: "quotation", obligation: "o", applies_to: "quote", verifier: "v"},
  status, detail: "d", limitation: "l", verifier_method: "deterministic", next_action: null, evidence,
  ...extra,
});
const tool = (id, name, path) => ({id, ref: "s/" + id, kind: "tool_result", tool_name: name,
  tool_call_id: id, parent_id: null, workspace_path: path, failed: false});
const audited = (id, target) => ({id, ref: "s/" + id, kind: "verification", tool_name: "Write",
  tool_result_id: target, parent_id: null, monitor_outcome: "checked",
  audit: {changed_path: "citation.json", elapsed_seconds: 0, findings: [{status: "passed"}]}});
const trace = [
  tool("r1", "Read"), tool("r2", "Read"),
  tool("r3", "Write", "citation.json"), audited("v3", "r3"),
  tool("r4", "Bash"), tool("r5", "Write", "notes.md"),
  tool("r6", "Write", "citation.json"), audited("v6", "r6"),
  tool("r7", "Read"), tool("r8", "Read"), tool("r9", "Read"),
];
const claude = await load("claude", {
  index: {stages: [{name: "Claude Code", sessions: ["s"]}], workers: [], handoffs: [], submissions: [], session_labels: {}},
  versions: {handoffs: [], submissions: [], deliveries: []},
  raw: {},
  record: {
    observations: trace,
    findings: [check("s/v3", "failed"), check("s/v6", "passed",
      {spans: [{role: "source", start: 10, end: 60, line: 3}]})],
    summaries: [{session_id: "s", observation_refs: trace.map(obs => obs.ref)}],
    sources: [{session_id: "s", source_format: "claude_jsonl/v1"}],
  },
});

test("Passing results fold around a failure, its recheck and the actions between them", () => {
  const all = claude.runNodes("s");
  const fold = {keep: new Set(), unfolded: new Set()};
  const nodes = claude.runNodes("s", fold);
  assert.deepEqual(nodes.map(step => step.fold ? step.fold.keys.length : step.key),
    [2, "r3", "r4", "r5", "r6", 3]);
  // Every saved result is either shown or counted in exactly one fold.
  const counted = nodes.flatMap(step => step.fold ? step.fold.keys : [step.key]);
  assert.deepEqual(counted, all.map(step => step.key));
  assert.equal(nodes[1].parent, nodes[0].key);
  assert.equal(nodes[5].parent, "r6");
  assert.equal(nodes[1].style, "failed");
  assert.equal(nodes[4].detail, "Passed on recheck");
  const opened = claude.runNodes("s", {...fold, unfolded: new Set([nodes[0].fold.id])});
  assert.deepEqual(opened.slice(0, 3).map(step => step.key), ["r1", "r2", "r3"]);
  const selected = claude.runNodes("s", {...fold, keep: new Set(["s/r8"])});
  assert.deepEqual(selected.slice(-3).map(step => step.key), ["r7", "r8", "r9"]);
});

test("Undeclared activity lists only saved writes and actions between a failure and its recheck", () => {
  const {writes, between} = claude.undeclaredActivity(["s"]);
  assert.deepEqual(writes, [{ref: "s/r5", path: "notes.md", basis: "unaudited"}]);
  assert.deepEqual(between, [{failure: "s/v3/finding/0", recheck: "s/v6/finding/0", actions: ["s/r4", "s/r5"]}]);
  assert.deepEqual(claude.undeclaredActivity(["other"]), {writes: [], between: []});
});

test("A checked span is shown only when it names read, fingerprinted evidence", () => {
  const finding = claude.findings.get("s/v6/finding/0");
  assert.deepEqual(claude.checkedSpans(finding),
    [{role: "source", start: 10, end: 60, line: 3, path: "source.txt", sha256: sha("b")}]);
  assert.deepEqual(claude.checkedSpans(claude.findings.get("s/v3/finding/0")), []);
  for (const span of [
    {role: "missing", start: 0, end: 1, line: 1}, {role: "__proto__", start: 0, end: 1, line: 1},
    {role: "source", start: 5, end: 4, line: 1}, {role: "source", start: "0", end: 1, line: 1},
    {role: "source", start: 0, end: 1, line: 0}, null,
  ]) assert.deepEqual(claude.checkedSpans({...finding, spans: [span]}), [], JSON.stringify(span));
  assert.deepEqual(claude.checkedSpans({...finding, spans: "bad"}), []);
  const unread = {...evidence, source: {...evidence.source, state: "missing", sha256: null}};
  assert.deepEqual(claude.checkedSpans({...finding, evidence: unread}), []);
});

test("Recorded branch ancestry keeps the path to a failure expanded", async () => {
  const pi = (id, parent, failed = false) => ({id, ref: "p/" + id, kind: "tool_result",
    tool_name: "read", parent_id: parent, failed});
  const branches = [pi("a", null), pi("b", "a"), pi("c", "b", true), pi("d", "a"), pi("e", "d")];
  const record = await load("pi", {
    index: {stages: [{name: "Pi", sessions: ["p"]}], workers: [], handoffs: [], submissions: [], session_labels: {}},
    versions: {handoffs: [], submissions: [], deliveries: []}, raw: {},
    record: {observations: branches, findings: [],
      summaries: [{session_id: "p", observation_refs: branches.map(obs => obs.ref)}]},
  });
  const nodes = record.runNodes("p", {keep: new Set(), unfolded: new Set()});
  assert.deepEqual(nodes.map(step => step.fold ? step.fold.keys : step.key), ["a", "b", "c", ["d", "e"]]);
  assert.equal(nodes[3].parent, "a");
});

test("Viewed marks follow the evidence checksum, and folding never marks a finding viewed", async () => {
  const quiet = [tool("w1", "Write", "citation.json"), audited("v1", "w1"), tool("r2", "Read"), tool("r3", "Read")];
  const record = await load("coverage", {
    index: {stages: [{name: "Claude Code", sessions: ["s"]}], workers: [], handoffs: [], submissions: [], session_labels: {}},
    versions: {handoffs: [], submissions: [], deliveries: []}, raw: {},
    record: {observations: quiet, findings: [check("s/v1", "passed")],
      summaries: [{session_id: "s", observation_refs: quiet.map(obs => obs.ref)}],
      sources: [{session_id: "s", source_format: "claude_jsonl/v1"}]},
  });
  const nodes = record.runNodes("s", {keep: new Set(), unfolded: new Set()});
  assert.deepEqual(nodes.map(step => step.fold?.keys), [["w1", "r2", "r3"]]);
  assert.deepEqual(record.coverageSummary([]), {total: 1, viewed: 0, stale: 0});

  const finding = record.findings.get("s/v1/finding/0");
  const marks = record.evidenceMarks(finding.ref, finding);
  assert.deepEqual(marks.map(mark => [mark.role, mark.sha256]), [["citation", sha("a")], ["source", sha("b")]]);
  assert.deepEqual(record.addMarks(marks, marks), marks);
  assert.deepEqual(record.viewState(finding.ref, finding, marks).status, "viewed");
  assert.deepEqual(record.coverageSummary(marks), {total: 1, viewed: 1, stale: 0});
  assert.deepEqual(record.viewState(finding.ref, finding, marks.slice(0, 1)).evidence,
    {citation: "viewed", source: "not_viewed"});

  const changed = {...finding, evidence: {...finding.evidence,
    source: {...finding.evidence.source, sha256: sha("e")}}};
  assert.deepEqual(record.viewState(finding.ref, changed, marks),
    {status: "stale", evidence: {citation: "viewed", source: "stale"}});
  assert.deepEqual(record.coverageDocument(marks),
    {schema_version: "kestrel.review_coverage/v1", viewed: marks});
});


test("Paired-window tool results keep recorded model stops and reroutes visible", async () => {
  const observations = [
    tool("saved-confirmation", "Write", "confirmation.json"),
    {id: "reroute", ref: "s/reroute", kind: "model_reroute", parent_id: "saved-confirmation"},
    {id: "refusal", ref: "s/refusal", kind: "assistant", parent_id: "reroute",
      model_telemetry: {explicit_refusal: "refusal"}},
    {id: "length", ref: "s/length", kind: "assistant", parent_id: "saved-confirmation",
      model_telemetry: {truncated: true}},
  ];
  const record = await load("paired-window-telemetry", {
    index: {stages: [], workers: [], handoffs: [], submissions: []},
    versions: {handoffs: [], submissions: [], deliveries: []}, raw: {},
    record: {observations, findings: [],
      summaries: [{session_id: "s", observation_refs: observations.map(obs => obs.ref)}]},
  });
  const steps = record.runNodes("s", {keep: new Set(), unfolded: new Set()});
  assert.deepEqual(steps.slice(1).map(step => step.title), [
    "Observed model fallback", "Provider refusal", "Truncated response",
  ]);
  assert.deepEqual(steps.slice(1).map(step => step.parent), [
    "saved-confirmation", "reroute", "saved-confirmation",
  ]);
});

test("Denied writes and session totals stay apart from execution errors", async () => {
  const observations = [
    tool("saved", "Write", "confirmation.json"),
    {...tool("denied", "Write", "unapproved.json"), failed: true, tool_denial: "permission-rule"},
    {id: "session-usage", ref: "s/session-usage", kind: "session_usage", parent_id: null,
      usage: {tokens: {total: 33}, cost: {amount: 0.02, currency: "USD", kind: "estimate"}}},
  ];
  const record = await load("denied-write", {
    index: {stages: [], workers: [], handoffs: [], submissions: []}, capture: {stores: []},
    versions: {handoffs: [], submissions: [], deliveries: []}, raw: {},
    record: {observations, findings: [], sources: [{session_id: "s", source_format: "claude_jsonl/v1"}],
      summaries: [{session_id: "s", observation_refs: observations.map(obs => obs.ref)}]},
  });
  assert.deepEqual(record.runNodes("s").map(step => [step.key, step.detail, step.style]),
    [["saved", "", ""], ["denied", "Permission denied", ""]]);
  const {executionErrors, denials} = record.checkCounts(observations);
  assert.deepEqual([executionErrors, denials], [0, 1]);
  assert.equal(record.workerHealth("s").text, "1 denied action");
});

test("Subagents nest under their launch and leave the session total to the parent", async () => {
  const launch = tool("launched", "Agent");
  const total = usage => ({id: "session-usage", ref: "p/total", kind: "session_usage", parent_id: null, usage});
  const page = (name, usage) => load(name, {
    index: {stages: [], workers: [{parent: {session_id: "p", observation_id: "launched"},
      child_session_id: "p/agent-a", label: "Explore subagent"}], handoffs: [], submissions: [],
    session_labels: {}},
    capture: {stores: []}, versions: {handoffs: [], submissions: [], deliveries: []}, raw: {},
    record: {
      observations: [launch, total(usage), tool("copied", "Bash"),
        {...tool("refused", "Bash"), failed: true, tool_denial: "user-rejected"}],
      findings: [],
      sources: [{session_id: "p", source_format: "claude_jsonl/v1"},
        {session_id: "p/agent-a", source_format: "claude_jsonl/v1", parent_session_id: "p"}],
      summaries: [
        {session_id: "p", observation_refs: [launch.ref, "p/total"], summary: {assistant_messages: 1}},
        {session_id: "p/agent-a", observation_refs: ["copied", "refused"].map(id => tool(id).ref),
          summary: {assistant_messages: 1}},
      ],
    },
  });
  const known = await page("subagents", {tokens: {total: 55},
    cost: {amount: 0.02, currency: "USD", kind: "estimate"}});
  const nodes = known.workerNodes({name: "Claude Code", sessions: ["p", "p/agent-a"]}, new Set(["p"]));
  assert.equal(nodes.find(node => node.key === "worker/p/agent-a").parent, JSON.stringify(["p", "launched"]));
  assert.deepEqual(known.sessionTotals("p").map(row => row[1]), ["55", "USD 0.0200"]);
  assert.deepEqual(known.sessionTotals("p/agent-a").map(row => row[1]), ["Included in the parent session total"]);
  assert.deepEqual([known.uncheckedCommands("p"), known.uncheckedCommands("p/agent-a")], [0, 1]);
  const unknown = await page("unrecognized-total", {tokens: {total: null}, cost: null});
  assert.deepEqual(unknown.sessionTotals("p").map(row => row[1]),
    Array(2).fill("Unavailable (unrecognized record format)"));
});

test("names the Codex handoff audit without relabelling other harnesses", () => {
  const audit = id => ({id, ref: id, kind: "verification", monitor_outcome: "checked"});
  assert.equal(obsLabel(audit("codex-handoff:turn")), "Codex handoff audit");
  assert.notEqual(obsLabel(audit("handoff:antigravity")), "Codex handoff audit");
});
