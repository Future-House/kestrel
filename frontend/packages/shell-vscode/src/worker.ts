// Runs the engine away from the editor's own thread.
import { join } from "node:path";
import { parentPort, workerData } from "node:worker_threads";
import { openFolder } from "@volery/engine";
import type { Answer, ToWorker } from "./messages.ts";

const { root, dist, server } = workerData as { root: string; dist: string; server: string };
const engine = openFolder(root, { server, runtimeWasm: join(dist, "web-tree-sitter.wasm"), pythonWasm: join(dist, "tree-sitter-python.wasm") });
engine.catch(() => {}); // each question reports it

parentPort!.on("message", async (m: ToWorker) => {
  if ("close" in m) { (await engine.catch(() => null))?.close(); process.exit(); } // stops the language server too
  if ("changed" in m) return (await engine).changed(m.changed);
  let answer: Answer;
  try {
    const e = await engine;
    answer = { id: m.id, result: await (e[m.method] as (...args: string[]) => Promise<unknown>).apply(e, m.args) };
  } catch (error) { answer = { id: m.id, error: error instanceof Error ? error.message : String(error) }; }
  parentPort!.postMessage(answer);
});
