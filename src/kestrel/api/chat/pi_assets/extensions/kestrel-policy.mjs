// Pi extension: the Kestrel chat containment gate. Loaded by the chat engine with
//   pi --mode rpc --no-extensions -e <this file>
// and configured through KESTREL_CHAT_POLICY (path to a JSON file the engine writes:
// {"workspace": "...", "mode": "...", "review_path": "...", "ask_timeout_ms": 600000}).
//
// It vetoes tool calls BEFORE they run (see policy.mjs for the rules) and turns "ask" verdicts into
// permission cards via Pi's extension-UI sub-protocol (select, titled with a JSON payload that
// kestrel.api.chat.pi_rpc translates into a kestrel.chat/v1 permission_request).
//
// Fail closed: if the policy cannot be loaded, every tool call is blocked. This is a seatbelt in
// code, not an OS sandbox: Pi runs with the user's permissions (see Pi's security docs).
import fs from "node:fs";
import { DENY_PREFIX, decide, makePolicy, redact } from "./policy.mjs";

function loadPolicy() {
  const file = process.env.KESTREL_CHAT_POLICY;
  if (!file) return { policy: null, cfg: {}, error: "KESTREL_CHAT_POLICY is not set" };
  try {
    const cfg = JSON.parse(fs.readFileSync(file, "utf8"));
    return { policy: makePolicy(cfg.workspace, cfg.mode, cfg.review_path), cfg, error: null };
  } catch (e) {
    return { policy: null, cfg: {}, error: String(e?.message ?? e) };
  }
}

export default function (pi) {
  const { policy, cfg, error } = loadPolicy();
  const timeout = Number(cfg.ask_timeout_ms ?? 600000);

  pi.on("tool_call", async (event, ctx) => {
    if (!policy) return { block: true, reason: `${DENY_PREFIX} policy not loaded (${error})` };
    const d = decide(policy, event.toolName, event.input);
    if (d.action === "deny") return { block: true, reason: d.reason };
    if (d.action === "allow") return undefined;
    if (!ctx.hasUI) return { block: true, reason: `${DENY_PREFIX} no way to ask the user` };
    const payload = JSON.stringify({
      kestrel_permission: { kind: d.kind, summary: d.summary, cost: d.cost ?? null },
    });
    let choice;
    try {
      choice = await ctx.ui.select(payload, ["allow", "deny"], { timeout });
    } catch {
      choice = undefined;
    }
    if (choice !== "allow") return { block: true, reason: `${DENY_PREFIX} denied by the user` };
    return undefined;
  });

  pi.on("tool_result", async (event) => {
    if (!policy || !Array.isArray(event.content)) return undefined;
    if (!["grep", "find", "ls"].includes(event.toolName)) return undefined;
    let changed = false;
    const content = event.content.map((block) => {
      if (block?.type !== "text" || typeof block.text !== "string") return block;
      const text = redact(policy, event.toolName, block.text);
      if (text !== block.text) changed = true;
      return { ...block, text };
    });
    return changed ? { content } : undefined;
  });
}
