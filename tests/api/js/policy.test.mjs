// Runs the shared policy case table against the Pi extension's JavaScript policy.
// Invoked by tests/api/test_chat_policy_js.py (`node --test`); needs only Node >= 20.
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { DENY_PREFIX, decide, makePolicy, redact } from "../../../src/kestrel/api/chat/pi_assets/extensions/policy.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const table = JSON.parse(fs.readFileSync(path.join(here, "..", "policy_cases.json"), "utf8"));

function makeWs() {
  const ws = fs.mkdtempSync(path.join(os.tmpdir(), "kpol-"));
  for (const rel of table.fs) {
    const p = path.join(ws, rel);
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, "x\n");
  }
  return fs.realpathSync(ws);
}

for (const c of table.cases) {
  test(c.name, () => {
    const ws = makeWs();
    const policy = makePolicy(ws, c.mode, c.review_path);
    const input = JSON.parse(JSON.stringify(c.input).replaceAll("$WS", ws.replaceAll("\\", "\\\\")));
    const d = decide(policy, c.tool, input);
    assert.equal(d.action, c.action, JSON.stringify(d));
    if (c.kind) assert.equal(d.kind, c.kind);
    if (c.summary) assert.equal(d.summary, c.summary);
    if (c.action === "deny") {
      assert.ok(d.reason.startsWith(DENY_PREFIX), d.reason);
      assert.ok(d.reason.toLowerCase().includes(c.reason.toLowerCase()), d.reason);
    }
  });
}

for (const [i, r] of table.redact.entries()) {
  test(`redact ${i}`, () => {
    assert.equal(redact({ workspace: "/x", mode: r.mode }, r.tool, r.input), r.output);
  });
}

test("symlinks are resolved before deciding", () => {
  const ws = makeWs();
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "ksecret-"));
  fs.writeFileSync(path.join(outside, "token.txt"), "s");
  fs.symlinkSync(outside, path.join(ws, "suites", "link"));
  fs.symlinkSync(path.join(ws, "runs"), path.join(ws, "suites", "bench", "shortcut"));
  const p = makePolicy(ws, "design");
  assert.equal(decide(p, "read", { path: "suites/link/token.txt" }).action, "deny");
  assert.equal(decide(p, "write", { path: "suites/link/new.yaml", content: "x" }).action, "deny");
  assert.equal(decide(p, "read", { path: "suites/bench/shortcut/r1/run.json" }).action, "deny");
});
