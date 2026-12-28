// Answers the canvas's questions over stdin and stdout, one JSON message a line: node engine.js <folder> <ty program>
import { watch } from "node:fs";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { openFolder } from "./engine.ts";

const [folder, server] = process.argv.slice(2) as [string, string];
const engine = openFolder(folder, { server, runtimeWasm: join(import.meta.dirname, "web-tree-sitter.wasm"), pythonWasm: join(import.meta.dirname, "tree-sitter-python.wasm") });
engine.catch(() => {}); // each question reports it

let version = 0, changed = new Set<string>(), timer: NodeJS.Timeout | undefined;
engine.then(({ root }) => {
  watch(root, { recursive: true }, (_, name) => { // saved changes only, as in the editor
    if (!name?.endsWith(".py")) return;
    changed.add(join(root, name));
    clearTimeout(timer);
    timer = setTimeout(async () => { (await engine).changed([...changed]); changed = new Set(); version++; }, 150);
  }).on("error", () => {}); // the map then shows the files as they were first read
}, () => {});

const lines = createInterface({ input: process.stdin });
lines.on("line", async (line) => {
  const { id, method, args } = JSON.parse(line) as { id: number; method: "workspace" | "project" | "file" | "symbol" | "version"; args: string[] };
  let answer: object;
  try {
    const e = await engine;
    answer = { id, result: method === "version" ? version : await (e[method] as (...args: string[]) => Promise<unknown>).apply(e, args) };
  } catch (error) { answer = { id, error: error instanceof Error ? error.message : String(error) }; }
  process.stdout.write(`${JSON.stringify(answer)}\n`);
});
lines.on("close", async () => { (await engine.catch(() => null))?.close(); process.exit(); }); // stops the language server too
