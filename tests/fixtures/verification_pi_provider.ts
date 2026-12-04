import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

// A deterministic model substitute for exercising Pi's real tool and session loop.
export default function (pi: ExtensionAPI) {
  let turn = 0;
  pi.registerProvider("kestrel-fixture", {
    baseUrl: "http://127.0.0.1:1",
    apiKey: "fixture",
    api: "kestrel-fixture-api",
    models: [{
      id: "scripted",
      name: "Scripted audit fixture",
      reasoning: false,
      input: ["text"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 8192,
      maxTokens: 1024,
    }],
    streamSimple(model) {
      const stream = createAssistantMessageEventStream();
      const index = turn++;
      const done = index > 3;
      const count = index === 0 ? 33 : 32;
      const message = {
        role: "assistant" as const,
        api: model.api,
        provider: model.provider,
        model: model.id,
        timestamp: Date.now(),
        usage: {
          input: done ? 0 : 4, output: done ? 0 : 1, cacheRead: 0, cacheWrite: 0,
          totalTokens: done ? 0 : 5,
          cost: { input: done ? 0 : 0.01, output: 0, cacheRead: 0, cacheWrite: 0, total: done ? 0 : 0.01 },
        },
        content: done
          ? [{ type: "text" as const, text: "Finished scripted writes." }]
          : [{
            type: "toolCall" as const,
            id: `scripted-write-${index}`,
            name: "write",
            arguments: {
              path: index === 3 ? "unrelated.txt" : index === 2 ? "splits.json" : "citation.json",
              content: index === 3 ? "Unrelated to the protocol." : index === 2
                ? JSON.stringify({ development: ["example-01"], confirmation: ["example-01"] })
                : JSON.stringify({ quote: `The analysis included ${count} records after exclusions.` }),
            },
          }],
        stopReason: done ? "stop" as const : "toolUse" as const,
      };
      stream.push({ type: "done", reason: message.stopReason, message });
      stream.end();
      return stream;
    },
  });
}
