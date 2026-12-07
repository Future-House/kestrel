const kestrelApprovedProjects = [];
import { existsSync, lstatSync, realpathSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { dirname, isAbsolute, relative, resolve } from "node:path";
import { homedir } from "node:os";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  const approved = new Set<string>(kestrelApprovedProjects);
  pi.registerFlag("kestrel-project", {
    type: "string",
    description: "Select a Kestrel verification project",
  });
  pi.registerFlag("kestrel-live-audit", {
    type: "boolean",
    description: "Record live audits of supported writes without changing tool results",
  });
  pi.registerFlag("kestrel-advisory", {
    type: "boolean",
    description: "Run live audits and include findings in model-facing tool results",
  });
  // ACP hosts need not forward extension flags. Explicit environment configuration
  // uses the same project selection without changing the host's launch command.
  const projectPath = (ctx: ExtensionContext) => {
    const config = pi.getFlag("kestrel-project") || process.env.KESTREL_PROJECT;
    if (typeof config === "string" && config) return resolve(ctx.cwd, config);
    if (!approved.size || !ctx.isProjectTrusted()) return;
    try {
      for (let dir = realpathSync(ctx.cwd); ; dir = dirname(dir)) {
        const manifest = resolve(dir, "kestrel.verify.json");
        const entry = lstatSync(manifest, { throwIfNoEntry: false });
        if (entry) return entry.isFile() && approved.has(manifest) ? manifest : undefined;
        if (dir === homedir() || dir === dirname(dir) || existsSync(resolve(dir, ".git"))) return;
      }
    } catch {
      // An inaccessible path must not activate automatic evidence reads.
      return;
    }
  };
  const record = (ctx: ExtensionContext, event: string, failed?: boolean) => {
    if (projectPath(ctx)) pi.appendEntry("kestrel.runtime/v1", { event, failed });
  };
  pi.on("session_start", (_event, ctx) => record(ctx, "session_start"));
  pi.on("session_shutdown", (_event, ctx) => record(ctx, "session_shutdown"));
  pi.on("agent_start", (_event, ctx) => record(ctx, "agent_start"));
  pi.on("agent_settled", (event, ctx) => record(ctx, "agent_settled", event.aborted));
  pi.on("session_compact_failed", (event, ctx) => record(ctx, "session_compact_failed", true));
  pi.on("ui_prompt_start", (_event, ctx) => record(ctx, "ui_prompt_start"));
  pi.on("ui_prompt_end", (_event, ctx) => record(ctx, "ui_prompt_end"));

  const check = async (ctx: ExtensionContext, changed?: string, toolCallId?: string) => {
    const project = projectPath(ctx);
    if (!project) return "Kestrel is not configured. Select a verification project first.";
    const start = performance.now();
    const observation = () => ({
      toolCallId,
      probeElapsedSeconds: (performance.now() - start) / 1000,
    });
    let audit;
    try {
      if (changed !== undefined) {
        // This is only a negative routing filter, not project validation. Read on
        // each change so edits to requirements/evidence declarations take effect.
        const manifest = JSON.parse(await readFile(project, "utf8"));
        if (manifest.schema_version === "kestrel.verification_project/v1" &&
            Array.isArray(manifest.subjects) && manifest.subjects.every(
              (s: any) => s && typeof s.evidence === "object" && s.evidence !== null &&
                !Array.isArray(s.evidence) && Object.values(s.evidence).every(p => typeof p === "string"),
            ) && !manifest.subjects.some((s: any) => Object.values(s.evidence).some(
              (p: any) => resolve(dirname(project), p) === resolve(dirname(project), changed),
            ))) {
          pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "no_matching_subject" });
          return;
        }
      }
      const args = ["verify", "audit", project, "--json"];
      if (changed !== undefined) args.push("--changed", changed);
      const result = await pi.exec("kestrel", args, {
        cwd: ctx.cwd,
        signal: ctx.signal,
        timeout: 5000,
        maxBuffer: 1_048_576,
      });
      if (result.code !== 0 || result.killed || result.truncated) throw new Error("Audit unavailable");
      audit = JSON.parse(result.stdout);
      if (audit.schema_version !== "kestrel.scientific_audit/v1" || !Array.isArray(audit.findings)) {
        throw new Error("Unknown audit schema");
      }
    } catch {
      pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "unavailable" });
      if (ctx.signal?.aborted) return;
      return "Kestrel audit unavailable. Run `kestrel verify audit` on the configured project to diagnose.";
    }
    if (!audit.findings.length) {
      pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "no_matching_subject" });
      return;
    }
    pi.appendEntry("kestrel.audit/v1", { ...observation(), audit });
    const notes = audit.findings.filter((f: { status: string }) =>
      f.status !== "passed" && f.status !== "not_applicable",
    );
    if (!notes.length) return;
    let message = "Kestrel verification (advisory):\n" + notes.slice(0, 5).map(
      (f: { subject_id: string; status: string; detail: string; next_action?: string }) =>
        `${f.subject_id}: ${f.status} — ${f.detail} ${f.next_action ?? ""}`.slice(0, 400),
    ).join("\n");
    if (notes.length > 5) message += `\n${notes.length - 5} additional findings in the session audit.`;
    return message;
  };

  pi.on("tool_result", async (event, ctx) => {
    const advisory = pi.getFlag("kestrel-advisory") === true || process.env.KESTREL_ADVISORY === "1";
    if (!advisory && pi.getFlag("kestrel-live-audit") !== true && process.env.KESTREL_LIVE_AUDIT !== "1") return;
    const project = projectPath(ctx);
    if (!project || event.isError || (event.toolName !== "write" && event.toolName !== "edit")) return;
    const path = event.input.path;
    if (typeof path !== "string") return;
    // Pi's built-in file tools accept a leading @ as a file reference.
    let normalized = path.startsWith("@") ? path.slice(1) : path;
    if (normalized.startsWith("~/")) normalized = resolve(homedir(), normalized.slice(2));
    if (normalized.startsWith("file://")) {
      try { normalized = fileURLToPath(normalized); }
      catch { return; }
    }
    const absolute = resolve(ctx.cwd, normalized);
    const changed = relative(dirname(project), absolute);
    if (changed === ".." || changed.startsWith("../") || isAbsolute(changed)) return;
    // A requirements change invalidates routing and requires a full audit.
    const message = await check(ctx, absolute === project ? undefined : changed, event.toolCallId);
    if (!advisory || !message) return;
    // pi-acp renders file tools as diffs and may omit their textual result.
    // RPC notifications keep advisory findings visible to the client as well.
    if (ctx.mode === "rpc") ctx.ui.notify(message, "warning");
    return {
      content: [...event.content, { type: "text", text: message }],
      structuredContent: event.structuredContent,
    };
  });

  // Available in Pi RPC too; some ACP clients do not expose extension commands.
  pi.registerCommand("kestrel-verify", {
    description: "Audit the configured scientific project for researcher review",
    handler: async (_args, ctx) => {
      const message = await check(ctx);
      ctx.ui.notify(message ?? "Kestrel verification: no outstanding findings. See the session audit for scope.", "info");
    },
  });
}
