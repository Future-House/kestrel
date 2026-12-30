import assert from "node:assert/strict";
import { test } from "node:test";
import type { Attempt, Campaign, Event, Task } from "../src/api.ts";
import { checkOf, conversation, deliveries, filesOf, missing, modelName, permissionsOf, proposed, researchView, statusOf, usd, withoutPlan } from "../src/research.ts";

const attempt = (id: string, more: Partial<Attempt> = {}): Attempt => ({ id, agent: "a", state: "succeeded", resumes: null, session_id: null, started_at: "", sent_at: "", ended_at: "", cancel_requested: 0, session_tokens: null, cost_usd: null, cost_at_most: false, cost_final: 0, reply_sha256: null, handoff: null, checked: null, explanation: null, ...more });
const task = (id: string, more: Partial<Task> = {}): Task => ({ id, investigation: "c/one", status: "ready", prompt: "Do it", agent: "a", model: null, workspace: "/w", outputs: [], optional_outputs: [], needs: [], reserve_usd: null, gate: null, retryable: false, attempts: [], ...more });
const event = (seq: number, subject: string, kind: string, data: object = {}): Event => ({ seq, subject, kind, at: "2026-01-01T00:00:00Z", data });
const gate = { blocks: true, project: { objective: "", protocol: { id: "p", version: 1, requirements: [] }, subjects: [] } };
const campaign = (tasks: Task[], more: Partial<Campaign> = {}): Campaign => ({ id: "c", objective: "", paused: false, running: false, agents: ["a"], limits: { max_usd: null, max_attempts: null, attempt_seconds: 1, max_parallel: 1 }, charged_usd: 0, attempts_without_cost: 0, proposal: null, tasks, investigations: [{ id: "c/one", objective: "Q", abandoned: null }], launches: [], events: [], ...more });

const made = attempt("c/one/a#1", { handoff: { outputs: [{ name: "x", sha256: "sha256:1" }], input_checksums: {} } });
const a = task("c/one/a", { status: "succeeded", attempts: [made] }), b = task("c/one/b", { status: "blocked", needs: ["c/one/a", "c/one/h"] });
const held = task("c/one/h", { status: "held", gate, attempts: [attempt("c/one/h#1", { checked: { status: "incomplete", blocks: true, unsettled: ["s / r: failed"], report_sha256: null } })] });

test("a waiting task names only what it still needs", () => {
  assert.equal(statusOf(b, [a, held, b]).text, "Waiting for h");
});

test("the state of the work and the result of its checks are separate", () => {
  assert.equal(statusOf(a, [a]).text, "Finished");
  assert.equal(checkOf(a).text, "No check declared");
  assert.equal(statusOf(held, [held]).text, "Finished, held by a check");
  assert.equal(checkOf(held).text, "Required checks not passed");
});

test("a finished task counts the optional files that it did not make", () => {
  const with_ = (optional_outputs: string[]) => task("c/one/a", { status: "succeeded", outputs: ["x"], optional_outputs, attempts: [made] });
  assert.deepEqual(statusOf(with_(["y.png"]), []), { text: "Finished, 1 file missing", tone: "violet" });
  assert.equal(statusOf(with_(["y.png", "z.png"]), []).text, "Finished, 2 files missing");
  assert.equal(statusOf(with_(["x"]), []).text, "Finished");
  assert.deepEqual(missing(task("c/one/r", { status: "ready", optional_outputs: ["y.png"] })), []);
});

test("a plan names the files that it promises and those that may be missing", () => {
  const step = (id: string, outputs: string[], optional_outputs: string[]) => ({ id, prompt: "Do", model: null, depends_on: [], outputs, optional_outputs, check: null, permissions: null, reserve_usd: 1 });
  const plan = (tasks: ReturnType<typeof step>[]) => ({ id: "p", objective: "Q", rationale: "R", questions: [], max_usd: 2, max_parallel: 1, investigations: [{ id: "i", objective: "O", tasks }] });
  assert.deepEqual(filesOf(plan([step("a", ["a.csv"], []), step("b", ["b.md"], ["f.png"])])), [["Required", "a.csv from i/a\nb.md from i/b"], ["May be missing", "f.png from i/b"]]);
  assert.deepEqual(filesOf(plan([step("a", [], [])])), [["Required", "None"], ["May be missing", "None"]]);
});

test("an unknown outcome is never drawn as a success or a failure", () => {
  const lost = task("c/one/l", { status: "unknown", attempts: [attempt("c/one/l#1", { state: "unknown" })] }), [block] = researchView(campaign([lost]), [], undefined).blocks;
  assert.equal(block!.tone, "unknown");
  assert.deepEqual([block!.detail, block!.detailTone], ["Outcome unknown", "violet"]);
});

test("a dependency is drawn as delivered only when the same version was received", () => {
  const start = (sha: string) => [event(1, "c/one/b#1", "starting", { inputs: { x: sha } })];
  assert.deepEqual([...deliveries([a, held, b], start("sha256:1"))], ["c/one/a c/one/b"]);
  assert.equal(deliveries([a, held, b], start("sha256:2")).size, 0);
  const wires = researchView(campaign([a, held, b]), start("sha256:1"), undefined).wires;
  assert.deepEqual(wires.map((w) => [w.from, w.kind]), [["c/one/a", "delivered"], ["c/one/h", "needs"]]);
});

test("tasks stay inside their investigation, and investigations do not overlap", () => {
  const other = task("c/two/z", { investigation: "c/two" });
  const gone = { by: "R", at: "", reason: "x", reopen_when: "y" };
  const view = researchView(campaign([a, held, b, other], { investigations: [{ id: "c/one", objective: "Q", abandoned: null }, { id: "c/two", objective: "P", abandoned: gone }] }), [], "c/two");
  for (const t of view.blocks) {
    const group = view.groups!.find((g) => t.id.startsWith(`${g.id}/`))!;
    assert.ok(t.x >= group.x && t.y >= group.y && t.x + t.width <= group.x + group.width && t.y + t.height <= group.y + group.height);
  }
  const [one, two] = view.groups!;
  assert.ok(one!.y + one!.height < two!.y);
  assert.match(two!.detail!, /^Abandoned by R/);
  assert.equal(two!.selected, true);
});

test("a proposed plan is drawn like a campaign, and as proposed", () => {
  const step = (id: string, depends_on: string[] = []) => ({ id, prompt: "Do", model: null, depends_on, outputs: [], optional_outputs: [], check: null, permissions: null, reserve_usd: 1 });
  const plan = { id: "p", objective: "Q", rationale: "R", questions: [], max_usd: 2, max_parallel: 1, investigations: [{ id: "i", objective: "O", tasks: [step("a"), step("b", ["a"])] }] };
  const view = researchView(proposed(campaign([]), plan), [], "p/i/b");
  assert.deepEqual(view.blocks.map((b) => [b.id, b.detail, b.selected]), [["p/i/a", "Proposed", false], ["p/i/b", "Proposed", true]]);
  assert.deepEqual(view.wires.map((w) => [w.from, w.to, w.kind]), [["p/i/a", "p/i/b", "needs"]]);
});

test("a model is named as the agent names it, and an unchosen one is not passed off as chosen", () => {
  const models = [{ value: "default", name: "Default", description: "Large 2" }, { value: "small", name: "Small 1", description: "Cheap" }];
  assert.equal(modelName("small", models, "default"), "Small 1");
  assert.equal(modelName("default", models, "default"), "Default, Large 2");
  assert.equal(modelName(null, models, "default"), "Not chosen. The agent would use: Default, Large 2");
  assert.equal(modelName(null, [], null), "Not chosen. The agent decides");
});

test("each command to run is on its own line", () => {
  const task = { id: "a", prompt: "Do", model: null, depends_on: [], outputs: [], optional_outputs: [], check: null, reserve_usd: 1, permissions: { read: [], run: ["py a.py", "py b.py"], network: [] } };
  assert.deepEqual(permissionsOf(task), [["Run exactly", "py a.py\npy b.py"]]);
});

test("unstated permissions are never shown as none", () => {
  const task = { id: "a", prompt: "Do", model: null, depends_on: [], outputs: ["x.csv"], optional_outputs: ["y.png"], check: null, reserve_usd: 1 };
  assert.deepEqual(permissionsOf({ ...task, permissions: null }).map(([k]) => k), ["Not stated", "Write", "May be missing"]);
  assert.deepEqual(permissionsOf({ ...task, permissions: { read: ["/d/a", "/d/b"], run: [], network: [] } }), [["Read", "/d/a, /d/b"], ["Write", "x.csv"], ["May be missing", "y.png"]]);
});

test("a plan is left out of what the agent said, and a tiny cost is not shown as nothing", () => {
  assert.equal(withoutPlan('Two ideas.\n```json\n{"a": {"b": 1}}\n```'), "Two ideas.");
  assert.equal(withoutPlan('```json\n{"a": 1}\n```'), "Proposed a plan.");
  assert.deepEqual([usd(0), usd(0.0037), usd(0.4)], ["$0.00", "under $0.01", "$0.40"]);
});

test("a large campaign is laid out quickly", () => {
  const many = Array.from({ length: 400 }, (_, i) => task(`c/one/t${i}`, { needs: i > 3 ? [`c/one/t${i - 4}`] : [] })), start = performance.now();
  assert.equal(researchView(campaign(many), [], undefined).blocks.length, 400);
  assert.ok(performance.now() - start < 2000);
});

test("a tool call that reports twice stays one line, with its latest status", () => {
  const id = "c/one/a#1", lines = conversation([event(1, id, "starting", { prompt: "Correct it" }), event(2, id, "tool_call", { tool_call_id: "t", title: "Read", status: "pending" }), event(3, id, "message", { text: "Done" }),
    event(4, id, "tool_call", { tool_call_id: "t", title: "Read", status: "completed" }), event(5, "c/one/b#1", "message", { text: "Someone else" })], id, "Do it");
  assert.deepEqual(lines.map((l) => [l.who, l.text]), [["person", "Correct it"], ["tool", "Read"], ["agent", "Done"]]);
  assert.equal(lines[1]!.who === "tool" && lines[1]!.status, "completed");
});
