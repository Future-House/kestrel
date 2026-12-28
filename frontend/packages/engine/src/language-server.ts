// The questions Volery asks a language server, and a small client that asks them over stdio.
import { spawn, type ChildProcess } from "node:child_process";
import { pathToFileURL, fileURLToPath } from "node:url";
import type { Position } from "./python.ts";

export interface Target { path: string; at: Position }
export interface CallTo extends Target { from: Position[] }

/** Any server that can answer these three questions can supply call links. */
export interface LanguageFacts {
  /** What the function named at `at` calls, with the position of each call. */
  callsFrom(path: string, at: Position): Promise<CallTo[]>;
  /** The functions that call the one named at `at`. Each `from` lies in the calling file. */
  callsTo(path: string, at: Position): Promise<CallTo[]>;
  definition(path: string, at: Position): Promise<Target[]>;
  references(path: string, at: Position): Promise<Target[]>;
  changed(paths: string[]): void;
  close(): void;
}

interface Range { start: { line: number; character: number }; end: { line: number; character: number } }
interface Item { uri: string; selectionRange: Range }
interface Message { id?: number; method?: string; params?: { items?: unknown[] }; result?: unknown; error?: { message: string } }

/** Requests in progress at once. ty refuses requests when too many wait. */
const AT_ONCE = 16;

export class LanguageServer implements LanguageFacts {
  private process: ChildProcess;
  private buffer = Buffer.alloc(0);
  private waiting = new Map<number, { resolve(value: unknown): void; reject(error: Error): void }>();
  private queue: { id: number; method: string; params: unknown }[] = [];
  private nextId = 1;
  private stopped: Error | null = null;
  private ready: Promise<unknown>;

  constructor(command: string, args: string[], root: string) {
    this.process = spawn(command, args, { cwd: root, stdio: ["pipe", "pipe", "ignore"] });
    this.process.on("error", (e) => this.stop(new Error(`The Python language server did not start: ${e.message}`)));
    this.process.on("exit", (code) => this.stop(new Error(`The Python language server stopped (exit code ${code})`)));
    this.process.stdin!.on("error", () => {}); // "exit" reports the cause
    this.process.stdout!.on("data", (chunk: Buffer) => this.receive(chunk));
    const uri = pathToFileURL(root).href;
    this.ready = this.request("initialize", {
      processId: process.pid, rootUri: uri, workspaceFolders: [{ uri, name: "project" }],
      capabilities: { workspace: { configuration: true, workspaceFolders: true, didChangeWatchedFiles: {} }, textDocument: { callHierarchy: {}, definition: {} } },
    }).then(() => this.send({ method: "initialized", params: {} }));
    this.ready.catch(() => {}); // each question awaits `ready` and reports the failure
  }

  async callsFrom(path: string, at: Position) {
    const calls = await this.hierarchy<{ to: Item; fromRanges: Range[] }>("callHierarchy/outgoingCalls", path, at);
    return calls.map((c) => ({ ...target(c.to.uri, c.to.selectionRange), from: c.fromRanges.map(position) }));
  }

  async callsTo(path: string, at: Position) {
    const calls = await this.hierarchy<{ from: Item; fromRanges: Range[] }>("callHierarchy/incomingCalls", path, at);
    return calls.map((c) => ({ ...target(c.from.uri, c.from.selectionRange), from: c.fromRanges.map(position) }));
  }

  async definition(path: string, at: Position) {
    await this.ready;
    type Location = { uri: string; range: Range } | { targetUri: string; targetSelectionRange: Range };
    const found = (await this.request("textDocument/definition", place(path, at))) as Location | Location[] | null;
    return [found ?? []].flat().map((l) => ("uri" in l ? target(l.uri, l.range) : target(l.targetUri, l.targetSelectionRange)));
  }

  async references(path: string, at: Position) {
    await this.ready;
    const found = (await this.request("textDocument/references", { ...place(path, at), context: { includeDeclaration: false } })) as { uri: string; range: Range }[] | null;
    return (found ?? []).map((l) => target(l.uri, l.range));
  }

  changed(paths: string[]) {
    this.ready.then(() => this.send({ method: "workspace/didChangeWatchedFiles", params: { changes: paths.map((p) => ({ uri: pathToFileURL(p).href, type: 2 })) } }), () => {});
  }

  close() { this.process.kill(); }

  private async hierarchy<T>(method: string, path: string, at: Position): Promise<T[]> {
    await this.ready;
    const [item] = ((await this.request("textDocument/prepareCallHierarchy", place(path, at))) as Item[] | null) ?? [];
    return item ? ((await this.request(method, { item })) as T[] | null) ?? [] : [];
  }

  private request(method: string, params: unknown): Promise<unknown> {
    if (this.stopped) return Promise.reject(this.stopped);
    const id = this.nextId++;
    return new Promise((resolve, reject) => { this.waiting.set(id, { resolve, reject }); this.queue.push({ id, method, params }); this.next(); });
  }

  /** Sends the newest question first, because it is about what the user just opened. */
  private next() {
    while (this.queue.length && this.waiting.size - this.queue.length < AT_ONCE) this.send(this.queue.pop()!);
  }

  private send(message: object) {
    const body = Buffer.from(JSON.stringify({ jsonrpc: "2.0", ...message }));
    this.process.stdin!.write(`Content-Length: ${body.length}\r\n\r\n`);
    this.process.stdin!.write(body);
  }

  private receive(chunk: Buffer) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    for (;;) {
      const head = this.buffer.indexOf("\r\n\r\n");
      if (head < 0) return;
      const length = Number(/Content-Length: (\d+)/i.exec(this.buffer.toString("ascii", 0, head))?.[1]), end = head + 4 + length;
      if (this.buffer.length < end) return;
      const message = JSON.parse(this.buffer.toString("utf8", head + 4, end)) as Message;
      this.buffer = this.buffer.subarray(end);
      this.handle(message);
    }
  }

  private handle(m: Message) {
    if (m.method) {
      if (m.id !== undefined) this.send({ id: m.id, result: m.method === "workspace/configuration" ? (m.params?.items ?? []).map(() => null) : null });
      return;
    }
    const waiter = this.waiting.get(m.id!);
    this.waiting.delete(m.id!);
    if (m.error) waiter?.reject(new Error(m.error.message)); else waiter?.resolve(m.result);
    this.next();
  }

  private stop(error: Error) {
    this.stopped ??= error;
    for (const w of this.waiting.values()) w.reject(this.stopped);
    this.waiting.clear();
    this.queue = [];
  }
}

const position = (r: Range): Position => ({ line: r.start.line, column: r.start.character });
const target = (uri: string, range: Range): Target => ({ path: uri.startsWith("file:") ? fileURLToPath(uri) : uri, at: position(range) });
const place = (path: string, at: Position) => ({ textDocument: { uri: pathToFileURL(path).href }, position: { line: at.line, character: at.column } });
