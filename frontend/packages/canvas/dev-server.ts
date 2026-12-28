// Shows the canvas in a browser, with no editor: npm run dev -- <project folder> [port]
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { join } from "node:path";
import { openFolder } from "@volery/engine";

const [folder = ".", port = "4870"] = process.argv.slice(2), shell = join(import.meta.dirname, "../shell-vscode/");
const engine = await openFolder(folder, { server: `${shell}ty/bin/ty`, runtimeWasm: `${shell}dist/web-tree-sitter.wasm`, pythonWasm: `${shell}dist/tree-sitter-python.wasm` });
const PAGE = `<!doctype html><html lang="en"><meta charset="utf-8"><title>Volery</title><link rel="stylesheet" href="/webview.css"><body><div id="volery"></div><script>
if (location.search.includes("light")) document.body.className = "vscode-light";
window.acquireVsCodeApi = () => ({ getState: () => undefined, setState() {}, async postMessage(m) {
  if (m.open) return console.log(m);
  if (m.chat) { console.log(m.chat.name, m.chat.text); return postMessage({ id: m.id, result: null }); }
  postMessage(await (await fetch("/ask", { method: "POST", body: JSON.stringify(m) })).json());
} });
</script><script src="/webview.js"></script></body></html>`;

createServer(async (request, response) => {
  const send = (type: string, body: string | Buffer) => response.writeHead(200, { "content-type": type }).end(body);
  if (request.url === "/webview.js") return send("text/javascript", await readFile(`${shell}dist/webview.js`));
  if (request.url === "/webview.css") return send("text/css", await readFile(`${shell}dist/webview.css`));
  if (request.url !== "/ask") return send("text/html", PAGE);
  let body = "";
  for await (const chunk of request) body += chunk;
  const { id, method, args } = JSON.parse(body) as { id: number; method: "workspace" | "project" | "file" | "symbol"; args: string[] };
  try { send("application/json", JSON.stringify({ id, result: await (engine[method] as (...args: string[]) => Promise<unknown>).apply(engine, args) })); }
  catch (e) { send("application/json", JSON.stringify({ id, error: String(e) })); }
}).listen(Number(port), "127.0.0.1", () => console.log(`http://127.0.0.1:${port}`));
