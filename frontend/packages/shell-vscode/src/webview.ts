// Connects the canvas to the extension.
import { mount, type Spots } from "@volery/canvas";
import type { Method, ToCanvas, ToExtension } from "./messages.ts";

declare function acquireVsCodeApi(): { postMessage(message: ToExtension): void; getState(): { spots?: Record<string, Spots> } | undefined; setState(state: { spots: Record<string, Spots> }): void };

// Feathers reads its theme from a class on the page, and the editor names its own on the body.
const theme = () => document.documentElement.classList.toggle("dark", !document.body.matches(".vscode-light, .vscode-high-contrast-light"));
new MutationObserver(theme).observe(document.body, { attributeFilter: ["class"] });
theme();

const editor = acquireVsCodeApi(), waiting = new Map<number, { resolve(value: any): void; reject(error: Error): void }>(), listeners: (() => void)[] = [];
let show = (_file: string) => {};
let next = 1;
const ask = (method: Method, ...args: string[]) => new Promise<any>((resolve, reject) => { const id = next++; waiting.set(id, { resolve, reject }); editor.postMessage({ id, method, args }); });
addEventListener("message", ({ data }: MessageEvent<ToCanvas>) => {
  if ("changed" in data) return listeners.forEach((l) => l());
  if ("show" in data) return show(data.show);
  const waiter = waiting.get(data.id);
  waiting.delete(data.id);
  if ("error" in data) waiter?.reject(new Error(data.error)); else waiter?.resolve(data.result);
});
mount(document.getElementById("volery")!, {
  api: { workspace: () => ask("workspace"), project: (repo) => ask("project", repo), file: (repo, id) => ask("file", repo, id), symbol: (repo, id) => ask("symbol", repo, id) },
  open: (file, line) => editor.postMessage({ open: file, line }),
  onChange: (l) => { listeners.push(l); },
  addToChat: (name, text) => new Promise((resolve, reject) => {
    const id = next++;
    // An update replaces this page at once, but the extension only when the window reloads. An older one ignores this message.
    const late = setTimeout(() => { waiting.delete(id); reject(new Error("Volery's extension did not answer. If you just updated it, run Developer: Reload Window, then try again.")); }, 8000);
    waiting.set(id, { resolve: () => { clearTimeout(late); resolve(); }, reject: (e) => { clearTimeout(late); reject(e); } });
    editor.postMessage({ id, chat: { name, text } });
  }),
  spots: { read: () => editor.getState()?.spots ?? {}, write: (spots) => editor.setState({ spots }) }, // the editor keeps this with the tab
  onShow: (l) => { show = l; },
});
