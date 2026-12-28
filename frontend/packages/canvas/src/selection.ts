// Describes the selection for the agent chat: what is selected, where it is, and how it connects.
import type { FileDetail, Project, SymbolDetail, Workspace } from "@volery/engine/graph";
import { picked, type Place } from "./view.ts";

/** What the map knows at the place on screen. `path` turns a path in the repository into one from the opened folder. */
export interface Scene { place: Place; workspace: Workspace | null; project: Project | null; file: FileDetail | null; detail: SymbolDetail | null; path(inRepo: string): string }
interface Subject { id: string; name: string; kind: string; path: string; start?: number; end?: number; summary: string }

/** The selected blocks, or the function that is open. */
function subjects({ place, workspace, project: p, file, detail, path }: Scene): Subject[] {
  const ids = picked(place);
  if (place.level === "repos") return ids.flatMap((id) => (workspace?.repos ?? []).filter((r) => r.id === id).map((r) => ({ id, name: id, kind: "repo", path: id, summary: r.summary })));
  if (!p) return [];
  if (place.level === "project") return ids.flatMap((id) => p.packages.filter((g) => g.id === id).map((g) => ({ id, name: g.label, kind: "package", path: path(id), summary: g.summary })));
  const files = (list: string[]) => list.flatMap((id) => p.files.filter((f) => f.id === id).map((f) => ({ id, name: f.label, kind: "file", path: path(id), summary: f.summary })));
  if (place.level === "package") return files(ids);
  const symbols = place.level === "symbol" ? (detail ? [detail.symbol] : []) : ids.flatMap((id) => (file?.symbols ?? []).filter((s) => s.id === id));
  return symbols.map((s) => ({ id: s.id, name: s.name, kind: s.kind, path: path(s.file), start: s.start, end: s.end, summary: s.summary }));
}

const MOST = 60; // a longer list would hide the links that matter

/** Links that touch a subject, those between two subjects first. */
function links({ place, workspace, project: p, file, detail, path }: Scene, ids: Set<string>): { lines: string[]; left: number } {
  const found: { from: string; to: string; text: string }[] = [];
  const symbol = (id: string) => { const [f, name] = id.split("::"); return `${name} (${path(f!)})`; }, at = (n: number[]) => `line${n.length > 1 ? "s" : ""} ${n.join(", ")}`;
  if (place.level === "repos") for (const l of workspace?.links ?? []) found.push({ ...l, text: `${l.from} imports ${l.to}, in ${l.files} file${l.files === 1 ? "" : "s"}` });
  if (place.level === "project" && p) {
    const home = new Map(p.files.map((f) => [f.id, f.package])), n = new Map<string, number>();
    for (const i of p.imports) { const key = `${home.get(i.from)} ${home.get(i.to)}`; n.set(key, (n.get(key) ?? 0) + 1); }
    for (const [key, k] of n) { const [from, to] = key.split(" ") as [string, string]; if (from !== to) found.push({ from, to, text: `${path(from)} imports ${path(to)}, ${k} import${k === 1 ? "" : "s"} between files` }); }
  }
  if ((place.level === "package" || (place.level === "file" && ids.has(place.id))) && p) for (const i of p.imports) found.push({ ...i, text: `${path(i.from)} imports ${path(i.to)}` });
  const home = new Map(p?.files.map((f) => [f.id, f.package])), moves = new Map<string, { from: string; to: string; n: number }>();
  const end = (id: string) => (place.level === "project" ? home.get(id)! : id), name = (id: string) => (id.includes("::") ? symbol(id) : path(id));
  for (const f of place.level === "file" ? file?.flows ?? [] : p?.flows ?? []) if (f.kind === "handoff" && place.level !== "symbol") {
    const from = end(f.from), to = end(f.to), key = `${from} ${to}`, old = moves.get(key);
    if (from !== to && (ids.has(from) || ids.has(to))) moves.set(key, { from, to, n: (old?.n ?? 0) + f.count });
  }
  const calls = [...(place.level === "file" ? file?.links ?? [] : []), ...(detail && ids.has(detail.symbol.id) ? [...detail.calls, ...detail.callers] : [])];
  for (const l of calls) found.push({ from: l.from, to: l.to, text: `${symbol(l.from)} ${l.kind === "call" ? "calls" : "reads"} ${symbol(l.to)}, ${at(l.lines)}` });
  const near = [...new Map(found.filter((l) => ids.has(l.from) || ids.has(l.to)).map((l) => [`${l.from} ${l.to}`, l])).values()];
  const both = (l: { from: string; to: string }) => ids.has(l.from) && ids.has(l.to);
  const passed = [...moves.values()].sort((a, b) => Number(both(b)) - Number(both(a)) || b.n - a.n).map((m) => `${name(m.from)} passes a result to ${name(m.to)}, in ${m.n} place${m.n === 1 ? "" : "s"}`);
  const sorted = [...near.filter(both).map((l) => l.text), ...passed, ...near.filter((l) => !both(l)).map((l) => l.text)];
  if (detail && ids.has(detail.symbol.id)) for (const u of detail.unresolved) sorted.push(`${symbol(detail.symbol.id)} calls ${u.text}, line ${u.line}, target unknown: ${u.reason}`);
  return { lines: sorted.slice(0, MOST), left: Math.max(0, sorted.length - MOST) };
}

/** The selection as a Markdown file for the agent, or null when nothing is selected. */
export function describe(scene: Scene): { name: string; text: string } | null {
  const list = subjects(scene), { lines, left } = links(scene, new Set(list.map((s) => s.id)));
  if (!list.length) return null;
  const text = [
    "The user selected this on the Volery map of the code:", "",
    ...list.map((s) => `- ${s.name}: ${s.kind}, ${s.path}${s.start ? `, lines ${s.start} to ${s.end}` : ""}${s.summary ? `. ${s.summary}` : ""}`), "",
    ...(lines.length ? [`How ${list.length > 1 ? "these connect" : `${list[0]!.name} connects`}:`, "", ...lines.map((l) => `- ${l}`)] : ["Volery found no links to or from it."]),
    ...(left ? [`- ${left} more on the map`] : []),
  ].join("\n");
  const names = list.map((s) => s.name.replace(/[^\w.-]+/g, "-"));
  return { name: `${[...names.slice(0, 2), ...(names.length > 2 ? [`${names.length - 2}-more`] : [])].join("+")}.md`, text };
}
