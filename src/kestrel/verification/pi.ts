const kestrelApprovedProjects = [];
import { constants, existsSync, lstatSync, realpathSync } from "node:fs";
import { open, readFile, realpath } from "node:fs/promises";
import { createHash } from "node:crypto";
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
  pi.registerFlag("kestrel-rerun-review", {
    type: "string",
    description: "Surface a rerun decision after saving the review artifact (plain or summary)",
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
    if (!project) return;
    const start = performance.now();
    const observation = () => ({
      toolCallId,
      changedPath: changed,
      probeElapsedSeconds: (performance.now() - start) / 1000,
    });
    let audit;
    let reason = "manifest_unreadable";
    try {
      const manifestText = await readFile(project, "utf8");
      if (changed !== undefined) {
        // This is only a negative routing filter, not project validation. Read on
        // each change so edits to requirements/evidence declarations take effect.
        reason = "manifest_invalid";
        const manifest = JSON.parse(manifestText);
        if (manifest.schema_version === "kestrel.verification_project/v1" &&
            Array.isArray(manifest.subjects) && manifest.subjects.every(
              (s: any) => s && typeof s.evidence === "object" && s.evidence !== null &&
                !Array.isArray(s.evidence) && Object.values(s.evidence).every(p => typeof p === "string"),
            ) && !manifest.subjects.some((s: any) => Object.values(s.evidence).some(
              (p: any) => resolve(dirname(project), p) === resolve(dirname(project), changed),
            ))) {
          pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "no_matching_subject", reason: "path_undeclared" });
          return;
        }
      }
      const args = ["verify", "audit", project, "--json"];
      if (changed !== undefined) args.push("--changed", changed);
      reason = "audit_launch_failed";
      const result = await pi.exec("kestrel", args, {
        cwd: ctx.cwd,
        signal: ctx.signal,
        timeout: 5000,
        maxBuffer: 1_048_576,
      });
      reason = result.truncated ? "audit_output_truncated" : result.killed ? "audit_interrupted" :
        "audit_nonzero_exit";
      if (result.code !== 0 || result.killed || result.truncated) throw new Error("Audit unavailable");
      reason = "invalid_audit_record";
      audit = JSON.parse(result.stdout);
      if (audit.schema_version !== "kestrel.scientific_audit/v1" || !Array.isArray(audit.findings)) {
        throw new Error("Unknown audit schema");
      }
    } catch {
      pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "unavailable", reason });
      if (ctx.signal?.aborted) return;
      return {
        message: "Kestrel audit unavailable. Run `kestrel verify audit` on the configured project to diagnose.",
        audit: undefined,
      };
    }
    if (!audit.findings.length) {
      pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "no_matching_subject", reason: "no_applicable_check" });
      return;
    }
    pi.appendEntry("kestrel.audit/v1", { ...observation(), audit });
    const notes = audit.findings.filter((f: { status: string }) =>
      f.status !== "passed" && f.status !== "not_applicable",
    );
    if (!notes.length) return { audit };
    let message = "Kestrel verification (advisory):\n" + notes.slice(0, 5).map(
      (f: { subject_id: string; status: string; detail: string; next_action?: string }) =>
        `${f.subject_id}: ${f.status} — ${f.detail} ${f.next_action ?? ""}`.slice(0, 400),
    ).join("\n");
    if (notes.length > 5) message += `\n${notes.length - 5} additional findings in the session audit.`;
    return { message, audit };
  };

  // A read fingerprint describes the bytes delivered to the model. Require an
  // exact, full text result before equating that result to the file on disk.
  const capture = async (root: string, absolute: string, delivered?: string) => {
    const limit = 1_048_576;
    try {
      const resolvedRoot = await realpath(root);
      const resolvedFile = await realpath(absolute);
      const inside = relative(resolvedRoot, resolvedFile);
      if (inside === ".." || inside.startsWith("../") || isAbsolute(inside)) return;
      const file = await open(resolvedFile, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
      try {
        const before = await file.stat();
        if (!before.isFile() || before.size > limit) return;
        const bytes = Buffer.alloc(before.size + 1);
        let length = 0;
        while (length < bytes.length) {
          const { bytesRead } = await file.read(bytes, length, bytes.length - length, null);
          if (!bytesRead) break;
          length += bytesRead;
        }
        const after = await file.stat();
        if (length !== before.size || after.mtimeMs !== before.mtimeMs ||
            after.ctimeMs !== before.ctimeMs || after.size !== before.size) return;
        const snapshot = bytes.subarray(0, length);
        if (delivered !== undefined && !snapshot.equals(Buffer.from(delivered, "utf8"))) return;
        return createHash("sha256").update(snapshot).digest("hex");
      } finally {
        await file.close();
      }
    } catch {
      // The tool result remains usable even when a complete version is unknown.
      return;
    }
  };

  const rerunReview = async (
    ctx: ExtensionContext, project: string, changed: string, toolCallId: string, arm: string,
  ) => {
    let manifest;
    try {
      manifest = JSON.parse(await readFile(project, "utf8"));
    } catch {
      return;
    }
    if (manifest?.protocol?.rerun?.review_artifact !== changed) return;
    const previous = ctx.sessionManager.getEntries().flatMap(entry =>
      entry.type === "custom" && entry.customType === "kestrel.rerun_review/v1" &&
        entry.data?.project === project ? [entry.data] : [],
    );
    const first = previous.length === 0;
    const result = arm === "summary" ? await check(ctx, changed, toolCallId) : undefined;
    if (ctx.signal?.aborted) return;
    const findings = result?.audit?.findings.filter((finding: any) =>
      finding.requirement.level === "required",
    );
    const state = arm === "plain" ? "pending" : !findings?.length ? "unavailable" :
      findings.every((finding: any) => finding.status === "passed") ? "passed" : "blocked";
    const fingerprint = createHash("sha256").update(JSON.stringify([
      state,
      findings?.filter((finding: any) => finding.status !== "passed").map((finding: any) => [
        finding.subject_id, finding.requirement.id, finding.status, finding.detail,
        finding.comparisons,
      ]),
    ])).digest("hex");
    const matches = findings?.reduce((count: number, finding: any) =>
      count + (finding.comparisons?.length ?? 0), 0,
    ) ?? 0;
    const action = "Ask the scientist to review the endpoint change. See `kestrel run status`.";
    const messages: Record<string, string> = {
      pending: action,
      unavailable: "Rerun evidence check unavailable. Inspect `kestrel run status` before review.",
      blocked: "Rerun evidence needs correction. Inspect `kestrel run status`.",
      passed: (matches ? `${matches} reported values match the saved source. ` :
        "Required review evidence passed. ") + action,
    };
    const message = first || previous.at(-1)?.fingerprint !== fingerprint ? messages[state] : "";
    const bytes = Buffer.byteLength(message, "utf8");
    const used = previous.reduce((total, row) => total + row.injected_bytes, 0);
    const included = used + bytes <= 320 ? message : "";
    pi.appendEntry("kestrel.rerun_review/v1", {
      project, arm, toolCallId, state, fingerprint,
      injected_bytes: included ? bytes : 0,
    });
    return included;
  };

  pi.on("tool_result", async (event, ctx) => {
    const advisory = pi.getFlag("kestrel-advisory") === true || process.env.KESTREL_ADVISORY === "1";
    const live = pi.getFlag("kestrel-live-audit") === true || process.env.KESTREL_LIVE_AUDIT === "1";
    const arm = pi.getFlag("kestrel-rerun-review");
    const rerun = arm === "plain" || arm === "summary";
    if (!advisory && !live && !rerun) return;
    const project = projectPath(ctx);
    if (!project || event.isError ||
        (event.toolName !== "read" && event.toolName !== "write" && event.toolName !== "edit")) return;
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
    const isRead = event.toolName === "read";
    if (!isRead || (event.content.length === 1 && event.content[0].type === "text")) {
      const first = event.content[0];
      const delivered = isRead && first?.type === "text" ? first.text : undefined;
      const expected = event.toolName === "write" && typeof event.input.content === "string"
        ? event.input.content : delivered;
      const sha256 = await capture(dirname(project), absolute, expected);
      if (sha256) {
        pi.appendEntry("kestrel.artifact/v1", {
          toolCallId: event.toolCallId,
          version: { path: changed, sha256, operation: event.toolName },
        });
      }
    }
    if (isRead) return;
    if (rerun) {
      const message = await rerunReview(ctx, project, changed, event.toolCallId, arm);
      if (message) return {
        content: [...event.content, { type: "text", text: message }],
        structuredContent: event.structuredContent,
      };
      return;
    }
    // A requirements change invalidates routing and requires a full audit.
    const message = (await check(ctx, absolute === project ? undefined : changed, event.toolCallId))?.message;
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
      const message = (await check(ctx))?.message;
      ctx.ui.notify(message ?? "Kestrel verification: no outstanding findings. See the session audit for scope.", "info");
    },
  });
}
