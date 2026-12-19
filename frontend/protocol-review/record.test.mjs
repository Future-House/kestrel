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

const {bashCommand, bashOutputPreview, checkStatus, workerHealth} = await import("./record.ts");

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
  assert.equal(checkStatus(codexFindings[0]), "Failed");
  assert.equal(checkStatus(codexFindings[1]), "Passed");
  assert.equal(workerHealth("codex").text, "1 passed check");
});
