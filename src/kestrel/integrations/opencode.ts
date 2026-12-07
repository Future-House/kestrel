import { execFileSync } from "node:child_process";
import type { Plugin } from "@opencode-ai/plugin";

export const Kestrel: Plugin = async ({ directory }) => {
  const project = process.env.KESTREL_PROJECT;
  const python = process.env.KESTREL_PYTHON;
  const advisory = process.env.KESTREL_ADVISORY === "1";
  return {
    "tool.execute.after": async (call, result) => {
      if (!project || !python || call.tool !== "write" || !result.metadata?.filepath) return;
      try {
        const response = JSON.parse(execFileSync(python, [
          "-m", "kestrel.integrations.command_hooks", "--harness", "opencode", "--project", project,
          "--mode", advisory ? "advisory" : "record",
        ], {
          input: JSON.stringify({
            hook_event_name: "PostToolUse",
            session_id: call.sessionID,
            tool_use_id: call.callID,
            tool_name: call.tool,
            cwd: directory,
            tool_input: { file_path: call.args?.filePath },
            completed_path: result.metadata.filepath,
          }),
          encoding: "utf8",
          timeout: 4000,
          maxBuffer: 4 * 1024 * 1024,
          stdio: ["pipe", "pipe", "ignore"],
        }));
        const audit = response["kestrel.audit/v1"];
        if (audit) result.metadata["kestrel.audit/v1"] = audit;
        const advice = response.hookSpecificOutput?.additionalContext;
        if (advisory && typeof advice === "string") result.output += `\n\n${advice}`;
      } catch {
        // An unavailable verifier does not turn a completed write into a failed tool call.
      }
    },
  };
};
