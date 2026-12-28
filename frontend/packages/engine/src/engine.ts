// Answers the canvas's questions about one project. It reads files and never writes them.
import { readFile } from "node:fs/promises";
import { basename, join, relative, sep } from "node:path";
import { flows } from "./flow.ts";
import { isTest, Modules, places, pythonFiles, type Place } from "./files.ts";
import type { FileDetail, Flow, Link, Project, SourceSymbol, SymbolDetail, Unresolved } from "./graph.ts";
import type { LanguageFacts, Target } from "./language-server.ts";
import type { Definition, Parsed, Position, Use } from "./python.ts";

export type * from "./graph.ts";
export { openFolder } from "./workspace.ts";

interface Source extends Parsed { outside: Set<string> }
interface Loaded { sources: Map<string, Source>; places: Map<string, Place>; imports: Project["imports"]; flows: Flow[]; hiddenTests: number }

/** Where the programs that Volery ships are on disk. */
export interface Tools { server: string; runtimeWasm: string; pythonWasm: string }

export class Engine {
  readonly root: string;
  private loaded: Promise<Loaded> | null = null;
  private parsed = new Map<string, { text: string; parsed: Parsed }>();
  private parse: (source: string) => Parsed;
  private facts: LanguageFacts;

  constructor(root: string, parse: (source: string) => Parsed, facts: LanguageFacts) {
    this.root = root;
    this.parse = parse;
    this.facts = facts;
  }

  /** Forget what was read. The next question reads the project again, and parses only files whose text changed. */
  changed(paths: string[]) {
    this.loaded = null;
    this.facts.changed(paths);
  }

  async project(): Promise<Project> {
    const { sources, places, imports, flows, hiddenTests } = await this.load();
    const ids = [...new Set([...places.values()].map((p) => p.package))].sort();
    const inits = new Set(ids.filter((id) => sources.has(`${id}/__init__.py`)));
    const outer = [...inits].filter((id) => ![...inits].some((o) => id.startsWith(`${o}/`)));
    const label = (id: string) => {
      const top = outer.find((o) => id === o || id.startsWith(`${o}/`));
      if (!top) return id === "." ? "project root" : id;
      const name = basename(top), rest = id.slice(top.length + 1);
      return outer.length > 1 ? [name, rest].filter(Boolean).join(".") : rest || name;
    };
    return {
      version: 1, name: basename(this.root), hiddenTests, imports, flows: between(flows, fileOf),
      packages: ids.map((id) => ({ id, label: label(id), summary: sources.get(`${id}/__init__.py`)?.summary ?? "" })),
      files: [...sources].map(([id, s]) => ({ id, ...places.get(id)!, summary: s.summary, lines: s.lines.length - (s.lines.at(-1) === "" ? 1 : 0), hasErrors: s.hasErrors })),
    };
  }

  async file(id: string): Promise<FileDetail> {
    const { sources, flows } = await this.load(), source = get(sources, id), here = (s: string) => s.startsWith(`${id}::`);
    const [{ links }, usedBy] = await Promise.all([this.links(sources, id, [1, source.lines.length]),
      Promise.all(source.symbols.map(async (s) => [s.id, (await this.callers(sources, s)).length] as const))]);
    return { symbols: source.symbols.map(plain), links: links.filter((l) => l.from !== l.to), flows: flows.filter((f) => here(f.from) && here(f.to)), usedBy: Object.fromEntries(usedBy) };
  }

  async symbol(id: string): Promise<SymbolDetail> {
    const { sources } = await this.load(), file = id.slice(0, id.indexOf("::")), source = get(sources, file);
    const symbol = source.symbols.find((s) => s.id === id);
    if (!symbol) throw new Error(`${id} is no longer in the project`);
    const inside = (line: number) => symbol.start <= line && line <= symbol.end;
    const [{ links, unresolved }, callers] = await Promise.all([this.links(sources, file, [symbol.start, symbol.end]), this.callers(sources, symbol)]);
    const calls = merge(links.map((l) => ({ ...l, from: id }))).filter((l) => l.to !== id);
    const named = new Set([...calls.map((l) => l.to), ...callers.map((l) => l.from)]);
    return {
      symbol: plain(symbol), source: source.lines.slice(symbol.start - 1, symbol.end),
      folds: source.folds.filter((f) => inside(f.start) && inside(f.end)),
      symbols: [...sources.values()].flatMap((s) => s.symbols).filter((s) => named.has(s.id)).map(plain),
      calls, callers, unresolved,
    };
  }

  close() { this.facts.close(); }

  private load(): Promise<Loaded> {
    return (this.loaded ??= this.read().catch((e) => { this.loaded = null; throw e; }));
  }

  private async read(): Promise<Loaded> {
    const root = this.root, all = await pythonFiles(root), paths = all.filter((p) => !isTest(p));
    const texts = await Promise.all(paths.map((p) => readFile(join(root, p), "utf8")));
    const modules = new Modules(paths), sources = new Map<string, Source>(), imports: Project["imports"] = [];
    const parsed = new Map<string, { text: string; parsed: Parsed }>();
    paths.forEach((path, i) => {
      const text = texts[i]!, old = this.parsed.get(path);
      const entry = old?.text === text ? old : { text, parsed: this.identify(path, this.parse(text)) };
      parsed.set(path, entry);
      const to = new Set<string>(), outside = new Set<string>();
      for (const raw of entry.parsed.imports) {
        const found = modules.resolve(path, raw);
        found.files.forEach((f) => to.add(f));
        found.outside.forEach((n) => outside.add(n));
      }
      sources.set(path, { ...entry.parsed, outside });
      imports.push(...[...to].sort().map((t) => ({ from: path, to: t })));
    });
    this.parsed = parsed;
    return { sources, places: places(paths), imports, flows: flows(sources, modules), hiddenTests: all.length - paths.length };
  }

  private identify(path: string, parsed: Parsed): Parsed {
    return { ...parsed, symbols: parsed.symbols.map((s) => ({ ...s, file: path, id: `${path}::${s.id}` })), steps: parsed.steps.map((s) => ({ ...s, owner: s.owner && `${path}::${s.owner}` })) };
  }

  /** Links made by lines `first` to `last` of a file, and the calls there that have no known target. */
  private async links(sources: Map<string, Source>, file: string, [first, last]: [number, number]) {
    const root = this.root, path = join(root, file), source = get(sources, file);
    const within = (p: Position) => first <= p.line + 1 && p.line + 1 <= last;
    const links: Link[] = [], unresolved: Unresolved[] = [], known = new Set<string>();
    const add = (kind: Link["kind"], at: Position, to: Definition) => {
      const from = owner(source, at.line + 1);
      if (from) links.push({ kind, status: "resolved", from: from.id, to: to.id, lines: [at.line + 1] });
    };
    await Promise.all(source.functions.filter((f) => within(f.at)).map(async (f) => {
      for (const call of await this.facts.callsFrom(path, f.at)) {
        const to = this.symbolAt(sources, root, call);
        for (const at of call.from) { known.add(key(at)); if (to) add("call", at, to); }
      }
    }));
    await Promise.all(source.uses.filter((u) => within(u.at) && (!known.has(key(u.at)) || (u.isCall && u.text === "cls")) && owner(source, u.at.line + 1)).map(async (use) => {
      if (use.isCall && source.outside.has(use.root)) return; // a library, whether or not it is installed
      if (use.isCall && use.text === "cls") { // builds its own class; the server may name a built-in constructor instead
        const method = owner(source, use.at.line + 1)!, own = source.symbols.find((s) => s.kind === "class" && method.name.startsWith(`${s.name}.`));
        if (own) return add("call", use.at, own);
        if (known.has(key(use.at))) return;
      }
      const targets = await this.facts.definition(path, use.at);
      const to = targets.map((t) => this.symbolAt(sources, root, t)).find((s) => s);
      if (to && (use.isCall || to.isProperty)) add(use.isCall ? "call" : "property", use.at, to);
      else if (use.isCall && !to && !targets.some((t) => outsideProject(root, t))) unresolved.push(explain(source, use, targets.length > 0));
    }));
    return { links: merge(links), unresolved: unresolved.sort((a, b) => a.line - b.line) };
  }

  private async callers(sources: Map<string, Source>, symbol: Definition): Promise<Link[]> {
    const root = this.root, links: Link[] = [], path = join(root, symbol.file), kind = symbol.isProperty ? "property" : "call";
    const uses = symbol.isProperty // reading a property is not a call, so the call hierarchy leaves it out
      ? (await this.facts.references(path, symbol.at)).map((r) => ({ ...r, from: [r.at] }))
      : await this.facts.callsTo(path, symbol.at);
    for (const call of uses) {
      const file = inProject(root, call.path), source = file ? sources.get(file) : undefined;
      for (const at of source ? call.from : []) {
        const from = owner(source!, at.line + 1);
        if (from && from.id !== symbol.id) links.push({ kind, status: "resolved", from: from.id, to: symbol.id, lines: [at.line + 1] });
      }
    }
    const own = get(sources, symbol.file);
    for (const use of symbol.kind === "class" ? own.uses : []) { // class methods that build the class through `cls`, as in `links`
      const from = use.isCall && use.text === "cls" ? owner(own, use.at.line + 1) : undefined;
      if (from?.name.startsWith(`${symbol.name}.`)) links.push({ kind: "call", status: "resolved", from: from.id, to: symbol.id, lines: [use.at.line + 1] });
    }
    return merge(links);
  }

  /** The map block whose name is at this place, or whose nested function is. */
  private symbolAt(sources: Map<string, Source>, root: string, t: Target): Definition | undefined {
    const file = inProject(root, t.path), source = file ? sources.get(file) : undefined;
    if (!source) return undefined;
    const here = (d: { at: Position }) => key(d.at) === key(t.at);
    return source.symbols.find(here) ?? (source.functions.some(here) ? owner(source, t.at.line + 1) : undefined);
  }
}

const fileOf = (id: string) => id.split("::")[0]!;

/** Adds up flows between larger blocks, and leaves out those inside one block. */
function between(flows: Flow[], block: (id: string) => string): Flow[] {
  const out = new Map<string, Flow>();
  for (const f of flows) {
    const from = block(f.from), to = block(f.to), key = `${f.kind} ${from} ${to}`, old = out.get(key);
    if (old) old.count += f.count; else if (from !== to) out.set(key, { kind: f.kind, from, to, count: f.count });
  }
  return [...out.values()];
}

const key = (p: Position) => `${p.line}:${p.column}`;
const plain = ({ id, file, name, kind, summary, start, end }: Definition): SourceSymbol => ({ id, file, name, kind, summary, start, end });

function get(sources: Map<string, Source>, file: string): Source {
  const source = sources.get(file);
  if (!source) throw new Error(`${file} is not on the map`);
  return source;
}

/** The innermost map block that contains a line. */
function owner(source: Parsed, line: number): Definition | undefined {
  return source.symbols.filter((s) => s.start <= line && line <= s.end).sort((a, b) => b.start - a.start)[0];
}

function inProject(root: string, path: string): string | null {
  const from = relative(root, path);
  return from.startsWith("..") || path === from ? null : from.split(sep).join("/");
}

const outsideProject = (root: string, t: Target) => { const p = inProject(root, t.path); return p === null || /(^|\/)(site-packages|\.venv|venv)\//.test(p); };

function explain(source: Parsed, use: Use, hasTarget: boolean): Unresolved {
  const line = use.at.line + 1, base = { text: use.text, line };
  const enclosing = source.functions.filter((f) => f.start <= line && line <= f.end);
  if (hasTarget && use.text === use.root && enclosing.some((f) => f.parameters.includes(use.root)))
    return { ...base, cause: "deliberate", reason: "The caller passes this function in, so this file does not say which one runs." };
  return { ...base, cause: "tool limit", reason: hasTarget ? "The function is held in a variable." : "Volery could not tell what type this value has." };
}

function merge(links: Link[]): Link[] {
  const out = new Map<string, Link>();
  for (const l of links) {
    const id = `${l.kind} ${l.from} ${l.to}`, old = out.get(id);
    if (old) old.lines = [...new Set([...old.lines, ...l.lines])].sort((a, b) => a - b);
    else out.set(id, { ...l, lines: [...l.lines] });
  }
  return [...out.values()].sort((a, b) => a.lines[0]! - b.lines[0]! || a.to.localeCompare(b.to));
}
