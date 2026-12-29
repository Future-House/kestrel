// Turns graph data and the user's place in it into blocks and links to draw. No React and no editor here.
import type { FileDetail, Project, SymbolDetail, SourceSymbol, Unresolved, Workspace, Flow } from "@volery/engine/graph";
import { layout, type Spacing } from "./layout.ts";
import { mainPath, order, steps, type Use } from "./order.ts";

/** `also` holds blocks selected together with `selected`. */
interface Selection { selected?: string; also?: string[] }
export type Place =
  | ({ level: "repos" } & Selection)
  | ({ level: "project"; repo?: string } & Selection) // `repo` opens that repository; without it, the current one stays
  | ({ level: "package"; id: string } & Selection)
  | ({ level: "file"; id: string } & Selection)
  | { level: "symbol"; id: string };

export const picked = (p: Place): string[] => (p.level === "symbol" || p.selected === undefined ? [] : [p.selected, ...(p.also ?? [])]);

/** Adds a block to the selection, or takes it out. */
export function toggle(p: Place, id: string): Place {
  if (p.level === "symbol") return p;
  const now = picked(p), [selected, ...also] = now.includes(id) ? now.filter((x) => x !== id) : [...now, id];
  return { ...p, selected, also };
}

/** What the card shows when the mouse rests on a block. `text` is the author's own description, or "". */
export interface About { kind: string; text: string; facts: string[]; }

export type Tone = "plain" | "blue" | "green" | "red" | "violet";

/** `P` names a place that a click can lead to. */
export interface Block<P = Place> {
  id: string; x: number; y: number; width: number; height: number;
  label: string; detail: string; detailTone?: Tone; code: boolean;
  /** A second line that says something different in kind from `detail`. */
  mark?: { text: string; tone: Tone };
  tone: "main" | "outside" | "unknown";
  selected: boolean; dim: boolean;
  about: About;
  /** The code does not show data moving to or from this block, so its place is a guess. */
  guess?: boolean;
  /** Where a double-click leads. */
  open?: P;
  /** Where a click leads. A block without a place cannot be clicked. */
  go?: P;
}
/** A titled area behind some blocks, which can be selected by its title. */
export interface Group<P> { id: string; label: string; detail?: string; x: number; y: number; width: number; height: number; selected: boolean; go: P }
/** `needs` is a declared dependency, and `delivered` is one whose files were handed over. The other kinds are read from source code.
 *  Arrows run from what is used to what uses it, as the blocks do. In a function's source they run from a line to what it calls. */
export interface Wire { from: string; to: string; kind: "uses" | "usedBy" | "unknown" | "flow" | "needs" | "delivered"; line?: number }
export interface CodeLine { number: number; text: string; mark: "uses" | "unknown" | "unclear" | null; note?: string; fold?: { start: number; label: string; count: number } }
export interface Code { id: string; x: number; y: number; width: number; lines: CodeLine[] }
export interface View<P = Place> { blocks: Block<P>[]; wires: Wire[]; groups?: Group<P>[]; code?: Code; frame?: { label: string; x: number; y: number; width: number; height: number };
  /** What a screen reader says about the view. */
  hint: string }

export const LINE = 18, CODE_TOP = 12, CODE_WIDTH = 760;
const SPACING = {
  repos: { width: 200, column: 240, gap: 30, rows: 8 },
  project: { width: 124, column: 144, gap: 40, rows: 8 },
  package: { width: 142, column: 164, gap: 14, rows: 12 },
  file: { width: 220, column: 264, gap: 18, rows: 12 },
} satisfies Record<string, Spacing>;

const count = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
const size = (s: { start: number; end: number }) => s.end - s.start + 1;

const used = (n: number, one: string, many?: string) => (n ? `Used by ${count(n, one, many)}` : "No known use");
const HEIGHT = 48, OUTSIDE = 240;

/** A block's height when sized by use. The most used block on the screen sets the scale. A square root keeps one hub from flattening the rest. */
const tall = (usedBy: number, largest: number, most: number) => Math.round(HEIGHT + (most - HEIGHT) * Math.sqrt(usedBy / Math.max(1, largest)));

interface Entry { id: string; label: string; detail: string; usedBy: number; code: boolean; open?: Place; about: About }

/** `flows` is null where the level has no flows to read. `path` shows how data moves: the main path, or each step to and from the selected block. */
function arrange(level: keyof typeof SPACING, entries: Entry[], links: Use[], flows: Flow[] | null, selected: string | undefined, near: Set<string>, select: (id: string) => Place): { blocks: Block[]; path: Wire[] } {
  const largest = Math.max(1, ...entries.map((e) => e.usedBy)), most = level === "package" ? 84 : 112, space = SPACING[level];
  const ranked = steps(flows ?? [], links), known = ranked.filter((s) => !s.guess), placed = order(ranked),
     names = new Map(entries.map((e) => [e.id, e.label]));
  const spots = layout(entries.map((e) => ({ id: e.id, height: tall(e.usedBy, largest, most) })), placed, space), own = known.filter((s) => s.from === selected || s.to === selected);
  for (const s of own) near.add(s.from).add(s.to);
  const list = (ids: string[]) => ids.slice(0, 3).map((id) => names.get(id)).join(", ") + (ids.length > 3 ? ` and ${ids.length - 3} more` : "");
  const blocks = entries.map((e): Block => {
    const spot = spots.get(e.id)!, height = tall(e.usedBy, largest, most);
    const from = known.filter((s) => s.to === e.id).map((s) => s.from), to = known.filter((s) => s.from === e.id).map((s) => s.to), guess = flows !== null && !from.length && !to.length;
    return {
      id: e.id, x: spot.x, y: spot.y - height / 2, width: space.width, height, label: e.label, code: e.code, tone: "main", detail: e.detail, guess,
      about: { ...e.about, facts: [...e.about.facts, ...(from.length ? [`Gets data from ${list(from)}`] : []), ...(to.length ? [`Passes data to ${list(to)}`] : []), ...(guess ? ["No data seen moving to or from it here, so its place is a guess"] : [])] },
      selected: e.id === selected, dim: selected !== undefined && e.id !== selected && !near.has(e.id), open: e.open, go: e.id === selected ? e.open : select(e.id),
    };
  });
  return { blocks, path: (selected === undefined ? mainPath(placed.filter((s) => !s.guess)) : own).map((s) => ({ from: s.from, to: s.to, kind: "flow" })) };
}

/** Draws use only between blocks where the code does not show which way data moves. */
function wires(path: Wire[], uses: Wire[]): Wire[] {
  const shown = new Set(path.flatMap((w) => [`${w.from}\n${w.to}`, `${w.to}\n${w.from}`]));
  return [...path, ...uses.filter((w) => !shown.has(`${w.from}\n${w.to}`))];
}

const right = (blocks: Block[]) => Math.max(0, ...blocks.map((b) => b.x + b.width));
const top = (blocks: Block[]) => Math.min(0, ...blocks.map((b) => b.y));

function stack(items: Pick<Block, "id" | "label" | "detail" | "code" | "go" | "about">[], x: number, y: number): Block[] {
  return items.map((i, n) => ({ ...i, x, y: y + n * 58, width: OUTSIDE, height: HEIGHT, tone: "outside", selected: false, dim: false }));
}

function frame(blocks: Block[], label: string): View["frame"] {
  const y = top(blocks) - 48;
  return { label, x: -20, y, width: right(blocks) + 40, height: Math.max(...blocks.map((b) => b.y + b.height)) - y + 20 };
}

/** Every repository is one block. Only imports link them, so the most used are on the left and those that import them follow. */
export function reposView(w: Workspace, selected: string | undefined): View {
  const uses = w.links.filter((l) => l.from === selected), usedBy = w.links.filter((l) => l.to === selected);
  const select = (id: string): Place => ({ level: "repos", selected: id });
  const entries = w.repos.map((r): Entry => {
    const by = w.links.filter((l) => l.to === r.id).length, to = uses.find((l) => l.to === r.id), from = usedBy.find((l) => l.from === r.id);
    return {
      id: r.id, label: r.id, detail: r.files ? count(r.files, "file") : "no Python files", usedBy: by, code: false, open: r.files ? { level: "project", repo: r.id } : undefined,
      about: { kind: "Repo", text: r.summary, facts: [used(by, "repo"), ...(to ? [`${selected} imports it in ${count(to.files, "file")}`] : []), ...(from ? [`Imports ${selected} in ${count(from.files, "file")}`] : [])] },
    };
  });
  const near = new Set([...uses.map((l) => l.to), ...usedBy.map((l) => l.from)]);
  const { blocks } = arrange("repos", entries, w.links.map((l) => ({ from: l.from, to: l.to, count: l.files })), null, selected, near, select);
  const repo = w.repos.find((r) => r.id === selected);
  return {
    blocks,
    wires: [...usedBy.map((l): Wire => ({ from: l.to, to: l.from, kind: "usedBy" })), ...uses.map((l): Wire => ({ from: l.to, to: l.from, kind: "uses" }))],
    hint: repo ? `${repo.id} imports from ${count(uses.length, "repo")} and is used by ${usedBy.length}.` : count(w.repos.length, "repo"),
  };
}

export function projectView(p: Project, selected: string | undefined): View {
  const home = new Map(p.files.map((f) => [f.id, f.package]));
  const pairs = new Map<string, [string, string]>();
  for (const i of p.imports) { const a = home.get(i.from)!, b = home.get(i.to)!; if (a !== b) pairs.set(`${a} ${b}`, [a, b]); }
  const links = [...pairs.values()], uses = links.filter(([a]) => a === selected).map(([, b]) => b), usedBy = links.filter(([, b]) => b === selected).map(([a]) => a);
  const entries = p.packages.map((g): Entry => {
    const files = p.files.filter((f) => f.package === g.id), by = links.filter(([, b]) => b === g.id).length;
    return { id: g.id, label: g.label, detail: count(files.length, "file"), usedBy: by, code: false, open: { level: "package", id: g.id }, about: { kind: "Package", text: g.summary, facts: [used(by, "package")] } };
  });
  const group = p.packages.find((g) => g.id === selected);
  const flows = p.flows.map((f) => ({ ...f, from: home.get(f.from)!, to: home.get(f.to)! }));
  const { blocks, path } = arrange("project", entries, p.imports.map((i) => ({ from: home.get(i.from)!, to: home.get(i.to)!, count: 1 })), flows, selected, new Set([...uses, ...usedBy]), (id) => ({ level: "project", selected: id }));
  return {
    blocks,
    wires: wires(path, [...usedBy.map((id): Wire => ({ from: selected!, to: id, kind: "usedBy" })), ...uses.map((id): Wire => ({ from: id, to: selected!, kind: "uses" }))]),
    hint: group ? `${group.label} uses ${count(uses.length, "package")} and is used by ${usedBy.length}.` : `${count(p.packages.length, "package")}, ${count(p.files.length, "file")}`,
  };
}

export function packageView(p: Project, id: string, selected: string | undefined): View {
  const files = p.files.filter((f) => f.package === id), byId = new Map(p.files.map((f) => [f.id, f])), groups = new Map(p.packages.map((g) => [g.id, g]));
  const inside = (f: string) => byId.get(f)!.package === id;
  const uses = p.imports.filter((i) => i.from === selected).map((i) => i.to), usedBy = p.imports.filter((i) => i.to === selected).map((i) => i.from);
  const importers = new Map<string, number>();
  for (const i of p.imports) importers.set(i.to, (importers.get(i.to) ?? 0) + 1);
  const { blocks, path } = arrange("package", files.map((f): Entry => ({ id: f.id, label: f.label, detail: count(f.lines, "line"), usedBy: importers.get(f.id) ?? 0, code: false, open: { level: "file", id: f.id },
    about: { kind: "File", text: f.summary, facts: [used(importers.get(f.id) ?? 0, "file"), ...(f.hasErrors ? ["The parser could not read part of it"] : [])] } })),
    p.imports.filter((i) => inside(i.from) && inside(i.to)).map((i) => ({ ...i, count: 1 })), p.flows.filter((f) => inside(f.from) && inside(f.to)), selected, new Set([...uses, ...usedBy]), (f) => ({ level: "package", id, selected: f }));
  const others = (list: string[], side: string, verb: string) => {
    const n = new Map<string, number>();
    for (const f of list) if (!inside(f)) n.set(byId.get(f)!.package, (n.get(byId.get(f)!.package) ?? 0) + 1);
    return [...n].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([g, k]) => ({ id: `${side}:${g}`, label: groups.get(g)!.label, detail: `${count(k, "file")} ${verb}`, code: false, about: { kind: "Package", text: groups.get(g)!.summary, facts: [] }, go: { level: "package", id: g } as Place }));
  };
  const to = others(uses, "to", "used"), from = others(usedBy, "from", "using it"), y = top(blocks);
  const file = selected ? byId.get(selected) : undefined;
  return {
    blocks: [...blocks, ...stack(to, -OUTSIDE - 110, y), ...stack(from, right(blocks) + 110, y)],
    wires: wires(path, [
      ...usedBy.filter(inside).map((f): Wire => ({ from: selected!, to: f, kind: "usedBy" })), ...from.map((b): Wire => ({ from: selected!, to: b.id, kind: "usedBy" })),
      ...uses.filter(inside).map((f): Wire => ({ from: f, to: selected!, kind: "uses" })), ...to.map((b): Wire => ({ from: b.id, to: selected!, kind: "uses" })),
    ]),
    frame: frame(blocks, `${groups.get(id)!.label}, ${count(files.length, "file")}`),
    hint: file ? `${file.label} imports ${count(uses.length, "file")} and ${count(usedBy.length, "file imports", "files import")} it.` : count(files.length, "file"),
  };
}

const where = (s: SourceSymbol, p: Project) => { const f = p.files.find((f) => f.id === s.file), g = p.packages.find((g) => g.id === f?.package); return f && g ? `${g.label}/${f.label}` : s.file; };

const about = (s: SourceSymbol, facts: string[] = []): About => ({ kind: s.kind === "class" ? "Class" : "Function", text: s.summary, facts: [count(size(s), "line"), ...facts] });

/** `detail` describes the selected symbol. It arrives after the file does. */
export function fileView(p: Project, id: string, data: FileDetail, selected: string | undefined, detail: SymbolDetail | null): View {
  const file = p.files.find((f) => f.id === id)!;
  if (!data.symbols.length) return { blocks: [], wires: [], hint: `${file.label} defines no functions or classes` };
  const local = data.links, uses = local.filter((l) => l.from === selected).map((l) => l.to), usedBy = local.filter((l) => l.to === selected).map((l) => l.from);
  const { blocks, path } = arrange("file", data.symbols.map((s): Entry => ({ id: s.id, label: s.name, detail: `${s.kind === "class" ? "class, " : ""}${count(size(s), "line")}`, usedBy: data.usedBy[s.id] ?? 0, code: true, open: { level: "symbol", id: s.id },
    about: about(s, [used(data.usedBy[s.id] ?? 0, "function or class", "functions and classes")]) })),
    local.filter((l) => data.symbols.some((s) => s.id === l.to)).map((l) => ({ from: l.from, to: l.to, count: l.lines.length })), data.flows, selected, new Set([...uses, ...usedBy]), (s) => ({ level: "file", id, selected: s }));
  const symbols = new Map(detail?.symbols.map((s) => [s.id, s])), y = top(blocks);
  const card = (side: string) => (s: string) => ({ id: `${side}:${s}`, label: symbols.get(s)!.name, detail: where(symbols.get(s)!, p), code: true, about: about(symbols.get(s)!), go: { level: "file", id: symbols.get(s)!.file, selected: s } as Place });
  const outside = (list: string[]) => [...new Set(list)].filter((s) => symbols.has(s) && symbols.get(s)!.file !== id);
  const to = stack(outside(detail?.calls.map((l) => l.to) ?? []).map(card("to")), -OUTSIDE - 110, y), from = stack(outside(detail?.callers.map((l) => l.from) ?? []).map(card("from")), right(blocks) + 110, y);
  const unknown = stack(named(detail).map((u) => ({ id: `unknown:${u.text}`, label: `${u.text}()`, detail: `target unknown, line ${u.line}`, code: true, about: { kind: "Target unknown", text: u.reason, facts: [] } })), -OUTSIDE - 110, y + to.length * 58 + (to.length ? 14 : 0)).map((b): Block => ({ ...b, tone: "unknown" }));
  const symbol = data.symbols.find((s) => s.id === selected);
  return {
    blocks: [...blocks, ...to, ...from, ...unknown],
    wires: wires(path, [
      ...usedBy.map((s): Wire => ({ from: selected!, to: s, kind: "usedBy" })), ...from.map((b): Wire => ({ from: selected!, to: b.id, kind: "usedBy" })),
      ...uses.filter((s) => data.symbols.some((x) => x.id === s)).map((s): Wire => ({ from: s, to: selected!, kind: "uses" })), ...to.map((b): Wire => ({ from: b.id, to: selected!, kind: "uses" })),
      ...unknown.map((b): Wire => ({ from: b.id, to: selected!, kind: "unknown" })),
    ]),
    frame: frame(blocks, `${file.label}, ${count(data.symbols.length, "function or class", "functions and classes")}`),
    hint: symbol ? `${symbol.name}, ${count(size(symbol), "line")}` : count(data.symbols.length, "function or class", "functions and classes"),
  };
}

/** Unknown targets worth a card of their own. Calls on values of unknown type are marked on their lines instead. */
const named = (d: SymbolDetail | null): Unresolved[] => [...new Map((d?.unresolved ?? []).filter((u) => !unclear(u)).map((u) => [u.text, u])).values()];
const unclear = (u: Unresolved) => u.cause === "tool limit" && u.text.includes(".");

export function symbolView(p: Project, d: SymbolDetail, unfolded: ReadonlySet<number>): View {
  const lines: CodeLine[] = [], row = new Map<number, number>(), folds = d.folds.filter((f) => !unfolded.has(f.start));
  const uses = new Set(d.calls.flatMap((l) => l.lines)), notes = new Map<number, Unresolved>();
  for (const u of d.unresolved) if (!notes.has(u.line) || unclear(notes.get(u.line)!)) notes.set(u.line, u);
  for (let n = d.symbol.start; n <= d.symbol.end; n++) {
    const text = d.source[n - d.symbol.start] ?? "", fold = folds.find((f) => f.start === n), note = notes.get(n);
    row.set(n, lines.length);
    if (fold && n + 1 <= fold.end) {
      for (let k = n; k <= fold.end; k++) row.set(k, lines.length);
      lines.push({ number: n, text: /^\s*/.exec(text)![0], mark: null, fold: { start: fold.start, label: fold.label, count: fold.end - fold.start + 1 } });
      n = fold.end;
    } else lines.push({ number: n, text, mark: note && !unclear(note) ? "unknown" : uses.has(n) ? "uses" : note ? "unclear" : null, note: note && `${note.text}: ${note.reason}` });
  }
  const symbols = new Map(d.symbols.map((s) => [s.id, s])), middle = (line: number) => CODE_TOP + (row.get(line) ?? 0) * LINE + LINE / 2;
  const here = (s: SourceSymbol) => (s.file === d.symbol.file ? "this file" : where(s, p)), open = (id: string): Place => ({ level: "symbol", id });
  let last = 0;
  const cards = [
    ...d.calls.map((l) => ({ id: `to:${l.kind}:${l.to}`, line: l.lines[0]!, label: symbols.get(l.to)!.name, detail: here(symbols.get(l.to)!) + (l.lines.length > 1 ? `, ${l.lines.length} lines` : ""), tone: "outside" as const, go: open(l.to), about: about(symbols.get(l.to)!) })),
    ...named(d).map((u) => ({ id: `unknown:${u.text}`, line: u.line, label: `${u.text}()`, detail: "target unknown", tone: "unknown" as const, about: { kind: "Target unknown", text: u.reason, facts: [] } })),
  ].sort((a, b) => a.line - b.line).map(({ line, ...c }) => {
    const y = Math.max(last, middle(line) - HEIGHT / 2);
    last = y + HEIGHT + 6;
    return { block: { ...c, x: CODE_WIDTH + 70, y, width: 290, height: HEIGHT, code: true, selected: false, dim: false } satisfies Block, line };
  });
  const callers = stack(d.callers.map((l) => ({ id: `from:${l.from}`, label: symbols.get(l.from)!.name, detail: `calls this, ${here(symbols.get(l.from)!)}`, code: true, go: open(l.from), about: about(symbols.get(l.from)!) })), -OUTSIDE - 60, 0);
  return {
    blocks: [...cards.map((c) => c.block), ...callers], code: { id: "code", x: 0, y: 0, width: CODE_WIDTH, lines },
    wires: [...callers.map((b): Wire => ({ from: b.id, to: "code", kind: "usedBy" })), ...cards.map((c): Wire => ({ from: "code", to: c.block.id, kind: c.block.tone === "unknown" ? "unknown" : "uses", line: lines[row.get(c.line)!]!.number }))],
    hint: `${d.symbol.name}, lines ${d.symbol.start} to ${d.symbol.end}`,
  };
}

export type Spots = Record<string, { x: number; y: number }>;

/** Puts blocks where the user dragged them. The frame grows to hold its own blocks. */
export function moved<P>(v: View<P>, spots: Spots | undefined): View<P> {
  if (!spots) return v;
  const blocks = v.blocks.map((b) => ({ ...b, ...spots[b.id] })), main = blocks.filter((b) => b.tone === "main");
  if (!v.frame || !main.length) return { ...v, blocks };
  const x = Math.min(v.frame.x, ...main.map((b) => b.x - 20)), y = Math.min(v.frame.y, ...main.map((b) => b.y - 48));
  const end = Math.max(v.frame.x + v.frame.width, ...main.map((b) => b.x + b.width + 20)), bottom = Math.max(v.frame.y + v.frame.height, ...main.map((b) => b.y + b.height + 20));
  return { ...v, blocks, frame: { ...v.frame, x, y, width: end - x, height: bottom - y } };
}

/** Draws several selected blocks at once: the links of each, without the blocks around the map that belong to one alone. */
export function together(views: View[]): View {
  const [first, ...rest] = views;
  if (!rest.length) return first!;
  const main = views.map((v) => new Map(v.blocks.filter((b) => b.tone === "main").map((b) => [b.id, b])));
  const wires = new Map(views.flatMap((v) => v.wires).filter((w) => main[0]!.has(w.from) && main[0]!.has(w.to)).map((w) => [`${w.from} ${w.to}`, w]));
  return {
    ...first!, wires: [...wires.values()], hint: `${count(views.length, "block")} selected`,
    blocks: [...main[0]!.values()].map((b) => { const same = main.map((m) => m.get(b.id)!); return { ...b, selected: same.some((x) => x.selected), dim: same.every((x) => x.dim) }; }),
  };
}
