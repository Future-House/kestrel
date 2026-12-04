import { dirname, isAbsolute, relative, resolve } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function (pi: ExtensionAPI) {
  pi.registerFlag("kestrel-project", {
    type: "string",
    description: "Monitor declared evidence in this Kestrel verification project",
  });

  pi.on("tool_result", async (event, ctx) => {
    const config = pi.getFlag("kestrel-project");
    if (typeof config !== "string" || event.isError) return;
    if (event.toolName !== "write" && event.toolName !== "edit") return;
    const path = event.input.path;
    if (typeof path !== "string") return;

    const project = resolve(ctx.cwd, config);
    const changed = relative(dirname(project), resolve(ctx.cwd, path));
    if (changed === ".." || changed.startsWith("../") || isAbsolute(changed)) return;

    const start = performance.now();
    const observation = () => ({
      toolCallId: event.toolCallId,
      probeElapsedSeconds: (performance.now() - start) / 1000,
    });
    let audit;
    try {
      const result = await pi.exec("kestrel", ["verify", "audit", project, "--json", "--changed", changed], {
        cwd: ctx.cwd,
        signal: ctx.signal,
        timeout: 5000,
        maxBuffer: 1_048_576,
      });
      if (result.code !== 0) throw new Error("Audit process did not produce a report");
      audit = JSON.parse(result.stdout);
      if (audit.schema_version !== "kestrel.scientific_audit/v1" || !Array.isArray(audit.findings)) {
        throw new Error("Unknown audit schema");
      }
    } catch {
      pi.appendEntry("kestrel.monitor/v1", { ...observation(), outcome: "unavailable" });
      if (ctx.signal?.aborted) return;
      return {
        content: [...event.content, {
          type: "text",
          text: "Kestrel audit unavailable. Run `kestrel verify audit` on the configured project to diagnose.",
        }],
        structuredContent: event.structuredContent,
      };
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
    let message = "Kestrel verification:\n" + notes.slice(0, 5).map(
      (f: { subject_id: string; status: string; detail: string }) =>
        `${f.subject_id}: ${f.status} — ${f.detail}`.slice(0, 300),
    ).join("\n");
    if (notes.length > 5) message += `\n${notes.length - 5} additional findings in the session audit.`;
    return {
      content: [...event.content, { type: "text", text: message }],
      structuredContent: event.structuredContent,
    };
  });
}
