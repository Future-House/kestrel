import { appendFileSync } from "node:fs";
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

// Offline substitute drives the real Pi tool/session loop, including RPC/ACP.
export default function (pi: ExtensionAPI) {
  let turn = 0;
  const actions = JSON.parse(process.env.KESTREL_FIXTURE_ACTIONS ?? "[]");
  pi.registerProvider("kestrel-runtime-fixture", {
    baseUrl: "http://127.0.0.1:1",
    apiKey: "fixture",
    api: "kestrel-runtime-fixture-api",
    models: [{
      id: "scripted", name: "Offline runtime fixture", reasoning: false,
      input: ["text"], contextWindow: 32768, maxTokens: 1024,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    }],
    streamSimple(model, context) {
      if (process.env.KESTREL_FIXTURE_CONTEXT) {
        // Tool elapsed time and message timestamps are runtime metadata, not content.
        const messages = context.messages.map(({ timestamp, durationMs, ...message }) => message);
        appendFileSync(process.env.KESTREL_FIXTURE_CONTEXT, JSON.stringify({ ...context, messages }) + "\n");
      }
      const stream = createAssistantMessageEventStream();
      // RPC session/load starts a fresh process with the native transcript restored.
      turn = Math.max(turn, context.messages.filter((message) =>
        message.role === "assistant" && message.provider === model.provider).length);
      const index = turn++;
      const action = actions[index];
      const message = {
        role: "assistant" as const, api: model.api, provider: model.provider,
        model: model.id, timestamp: Date.now(),
        usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } },
        content: action ? [{ type: "toolCall" as const, id: `runtime-${index}`,
          name: action.name, arguments: action.input }]
          : [{ type: "text" as const, text: "Offline fixture complete." }],
        stopReason: action ? "toolUse" as const : "stop" as const,
      };
      stream.push({ type: "done", reason: message.stopReason, message });
      stream.end();
      return stream;
    },
  });
}
