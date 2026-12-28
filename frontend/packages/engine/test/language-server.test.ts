import assert from "node:assert/strict";
import { test } from "node:test";
import { LanguageServer } from "../src/language-server.ts";

// Like ty, this server refuses requests once too many wait. It answers each one after 2 ms.
const BUSY = `
let buffer = "", open = 0;
const send = (m) => { const b = JSON.stringify({ jsonrpc: "2.0", ...m }); process.stdout.write("Content-Length: " + b.length + "\\r\\n\\r\\n" + b); };
process.stdin.on("data", (d) => {
  buffer += d;
  for (let m; (m = /^Content-Length: (\\d+)\\r\\n\\r\\n/.exec(buffer)) && buffer.length >= m[0].length + +m[1];) {
    const { id } = JSON.parse(buffer.slice(m[0].length, m[0].length + +m[1]));
    buffer = buffer.slice(m[0].length + +m[1]);
    if (id === undefined) continue;
    if (open >= 50) { send({ id, error: { code: -1, message: "too many queued requests" } }); continue; }
    open++;
    setTimeout(() => { open--; send({ id, result: null }); }, 2);
  }
});`;

test("a file with many symbols does not overload the language server", async () => {
  const server = new LanguageServer(process.execPath, ["-e", BUSY], import.meta.dirname);
  try {
    const answers = await Promise.all(Array.from({ length: 1000 }, (_, line) => server.definition("/a.py", { line, column: 0 })));
    assert.equal(answers.length, 1000);
  } finally { server.close(); }
});
