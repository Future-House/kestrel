import assert from "node:assert/strict";
import { test } from "node:test";
import type { FileDetail, Project, SourceSymbol, SymbolDetail, Workspace } from "@volery/engine/graph";
import { describe, type Scene } from "../src/selection.ts";
import { mainPath, order, steps } from "../src/order.ts";
import { fileView, LINE, moved, packageView, projectView, picked, reposView, symbolView, together, toggle, type Block, type Place, type View } from "../src/view.ts";

// 60 files in 12 packages of uneven size, with loops between packages.
const packages = Array.from({ length: 12 }, (_, i) => ({ id: `p${i}`, label: `p${i}`, summary: "" }));
const files = Array.from({ length: 60 }, (_, i) => ({ id: `p${i % 12}/f${i}.py`, package: `p${i % 12}`, label: `f${i}.py`, lines: 1 + ((i * 397) % 1500), hasErrors: false, summary: i ? "" : "Starts it all." }));
const project: Project = {
  version: 1, name: "made up", packages, files, hiddenTests: 0, flows: files.slice(0, 40).map((f, i) => ({ kind: i % 3 ? "handoff" as const : "one way" as const, from: files[(i * 7) % 60]!.id, to: f.id, count: 1 + (i % 5) })),
  imports: files.flatMap((f, i) => [1, 5, 12, 24].map((k) => ({ from: f.id, to: files[(i * k + k) % 60]!.id }))).filter((l) => l.from !== l.to),
};
const symbol = (name: string, file: string, start: number, end: number): SourceSymbol => ({ id: `${file}::${name}`, file, name, kind: "function", summary: "", start, end });
const A = "p0/f0.py", main = symbol("main", A, 1, 12), help = symbol("help", A, 14, 90), away = symbol("away", "p1/f1.py", 3, 5);
const link = (from: SourceSymbol, to: SourceSymbol, ...lines: number[]) => ({ kind: "call" as const, status: "resolved" as const, from: from.id, to: to.id, lines });
const file: FileDetail = { symbols: [main, help], links: [link(main, help, 9), link(main, away, 9, 11)], flows: [], usedBy: { [main.id]: 0, [help.id]: 4 } };
const detail: SymbolDetail = {
  symbol: main, source: Array.from({ length: 12 }, (_, i) => `line ${i + 1}`), folds: [{ start: 2, end: 6, label: "description" }],
  symbols: [help, away], calls: [link(main, help, 9), link(main, away, 9, 11)], callers: [],
  unresolved: [{ text: "callback", line: 10, cause: "deliberate", reason: "passed in" }, { text: "value.get", line: 12, cause: "tool limit", reason: "unknown type" }],
};

const workspace: Workspace = {
  version: 1, name: "all", loose: 2, repos: Array.from({ length: 14 }, (_, i) => ({ id: `r${i}`, files: i === 13 ? 0 : i + 1, hiddenTests: 0, summary: "" })),
  links: [["r0", "r1"], ["r1", "r0"], ["r2", "r1"], ["r3", "r1"], ["r3", "r4"], ["r5", "r4"]].map(([from, to]) => ({ from: from!, to: to!, files: 3 })),
};
const mapBlocks = (v: View) => v.blocks.filter((b) => b.tone === "main");
const middle = (b: Block) => [b.id, b.x, b.y + b.height / 2];
function clear(v: View) {
  const all = [...v.blocks, ...(v.code ? [{ id: "code", x: v.code.x, y: v.code.y, width: v.code.width, height: v.code.lines.length * LINE }] : [])];
  for (const a of all) for (const b of all) if (a.id < b.id) assert.ok(a.x >= b.x + b.width || b.x >= a.x + a.width || a.y >= b.y + b.height || b.y >= a.y + a.height, `${a.id} overlaps ${b.id}`);
  const ids = new Set(all.map((b) => b.id));
  for (const w of v.wires) assert.ok(ids.has(w.from) && ids.has(w.to), `${w.from} > ${w.to} has no block at one end`);
}

test("selecting never moves a block, and blocks never overlap", () => {
  const levels: [string[], (s?: string) => View][] = [
    [workspace.repos.map((r) => r.id), (s) => reposView(workspace, s)],
    [packages.map((p) => p.id), (s) => projectView(project, s)],
    [files.filter((f) => f.package === "p1").map((f) => f.id), (s) => packageView(project, "p1", s)],
    [[main.id, help.id], (s) => fileView(project, A, file, s, s === main.id ? detail : null)],
  ];
  for (const [ids, view] of levels) {
    const still = mapBlocks(view()).map(middle);
    for (const v of [...ids.map((id) => view(id)), together(ids.slice(0, 3).map((id) => view(id)))]) {
      clear(v);
      assert.deepEqual(mapBlocks(v).map(middle), still);
    }
  }
});

test("a dragged block stays where it was put, and the frame still holds it", () => {
  const v = fileView(project, A, file, main.id, detail), there = moved(v, { [help.id]: { x: 900, y: -300 }, gone: { x: 0, y: 0 } }), b = there.blocks.find((b) => b.id === help.id)!, f = there.frame!;
  assert.deepEqual([b.x, b.y], [900, -300]);
  assert.ok(f.x <= b.x && f.y < b.y && f.x + f.width >= b.x + b.width);
  assert.deepEqual(there.blocks.filter((x) => x.id !== help.id), v.blocks.filter((x) => x.id !== help.id));
  assert.deepEqual(there.wires, v.wires);
});

test("clicking a selected block opens it, and clicking another selects it", () => {
  const at = (id: string) => projectView(project, "p3").blocks.find((b) => b.id === id)!.go;
  assert.deepEqual([at("p3"), at("p4")], [{ level: "package", id: "p3" }, { level: "project", selected: "p4" }]);
});

test("a block that more code uses is taller, and its card says how much", () => {
  const blocks = mapBlocks(fileView(project, A, file, undefined, null));
  assert.ok(blocks.find((b) => b.id === help.id)!.height > blocks.find((b) => b.id === main.id)!.height);
  assert.deepEqual(blocks.map((b) => b.about.facts.slice(0, 2)), [["12 lines", "No known use"], ["77 lines", "Used by 4 functions and classes"]]);
});

test("the reader folds text and ties each link to its line", () => {
  const v = symbolView(project, detail, new Set());
  clear(v);
  assert.deepEqual(v.code!.lines.map((l) => [l.number, l.mark]), [[1, null], [2, null], [7, null], [8, null], [9, "uses"], [10, "unknown"], [11, "uses"], [12, "unclear"]]);
  assert.equal(v.code!.lines[1]!.fold!.count, 5);
  assert.deepEqual(v.wires.map((w) => [w.to, w.line, w.kind]), [[`to:call:${away.id}`, 9, "uses"], [`to:call:${help.id}`, 9, "uses"], ["unknown:callback", 10, "unknown"]].sort((a, b) => Number(a[1]) - Number(b[1]) || (a[0] === `to:call:${help.id}` ? -1 : 1)));
  assert.equal(symbolView(project, detail, new Set([2])).code!.lines.length, 12);
});

test("an unknown target is never drawn as a resolved link", () => {
  const v = fileView(project, A, file, main.id, detail);
  assert.deepEqual(v.wires.filter((w) => w.kind === "unknown").map((w) => w.from), ["unknown:callback"]);
  assert.equal(v.blocks.find((b) => b.id === "unknown:callback")!.go, undefined);
});

test("each repository is one block, and only its own map opens from it", () => {
  const v = reposView(workspace, "r3"), at = (id: string) => v.blocks.find((b) => b.id === id)!;
  assert.equal(v.blocks.length, 14);
  assert.deepEqual(v.wires.map((w) => [w.from, w.to]), [["r1", "r3"], ["r4", "r3"]]);
  assert.ok(at("r4").x < at("r3").x && at("r4").x < at("r5").x, "what is imported stands left of what imports it");
  assert.deepEqual([at("r3").go, at("r1").about.facts], [{ level: "project", repo: "r3" }, ["Used by 3 repos", "r3 imports it in 3 files"]]);
  assert.equal(reposView(workspace, "r13").blocks.find((b) => b.id === "r13")!.go, undefined); // no Python to map
});

test("shift-click builds a selection and takes blocks out of it", () => {
  let p: Place = { level: "project" };
  for (const id of ["p1", "p2", "p3", "p1"]) p = toggle(p, id);
  assert.deepEqual(picked(p), ["p2", "p3"]);
  assert.deepEqual(picked(toggle(toggle(p, "p2"), "p3")), []);
});

test("several blocks show the links of each", () => {
  const v = together(["r3", "r5"].map((id) => reposView(workspace, id)));
  assert.deepEqual(v.blocks.filter((b) => b.selected).map((b) => b.id).sort(), ["r3", "r5"]);
  assert.deepEqual(v.wires.map((w) => `${w.from} ${w.to}`).sort(), ["r1 r3", "r4 r3", "r4 r5"]);
});

const scene = (place: Place): Scene => ({ place, workspace, project, file, detail, path: (p) => `repo/${p}` });

test("the agent gets the selection with exact places and links", () => {
  const { name, text } = describe(scene({ level: "file", id: A, selected: main.id, also: [help.id] }))!;
  assert.equal(name, "main+help.md");
  assert.match(text, /\n- main: function, repo\/p0\/f0\.py, lines 1 to 12.*\n- help: function, repo\/p0\/f0\.py, lines 14 to 90/);
  assert.ok(text.endsWith(`How these connect:

- main (repo/p0/f0.py) calls help (repo/p0/f0.py), line 9
- main (repo/p0/f0.py) calls away (repo/p1/f1.py), lines 9, 11
- main (repo/p0/f0.py) calls callback, line 10, target unknown: passed in
- main (repo/p0/f0.py) calls value.get, line 12, target unknown: unknown type`), text);
  const many = { ...project, flows: [], imports: Array.from({ length: 75 }, (_, i) => ({ from: `x${i}.py`, to: A })) };
  assert.match(describe({ ...scene({ level: "package", id: "p0", selected: A }), project: many })!.text, /\n- 15 more on the map$/);
});

test("a block without links says so", () => {
  assert.match(describe(scene({ level: "repos", selected: "r7" }))!.text, /\n- r7: repo, r7.*\n\nVolery found no links to or from it\.$/);
});

test("with nothing selected there is nothing to add, and a long selection gets a short file name", () => {
  for (const place of [{ level: "repos" }, { level: "package", id: "p0" }, { level: "file", id: A }] as Place[]) assert.equal(describe(scene(place)), null);
  assert.equal(describe(scene({ level: "repos", selected: "r1", also: ["r2", "r3", "r4"] }))!.name, "r1+r2+2-more.md");
});

test("data moves left to right, whoever makes the calls", () => {
  const all = ["run", "load", "clean", "save"].map((n, i) => symbol(n, A, i * 10 + 1, i * 10 + 5)), [run, load, clean, save] = all as [SourceSymbol, SourceSymbol, SourceSymbol, SourceSymbol];
  const odd = symbol("odd", A, 60, 65), flow = (kind: "handoff" | "one way", from: SourceSymbol, to: SourceSymbol) => ({ kind, from: from.id, to: to.id, count: 1 });
  const v = fileView(project, A, { symbols: [...all, odd], links: [link(run, load, 2), link(run, clean, 3), link(run, save, 4)], flows: [flow("handoff", load, clean), flow("handoff", clean, save), flow("one way", run, save)], usedBy: {} }, undefined, null);
  const x = (s: SourceSymbol) => v.blocks.find((b) => b.id === s.id)!.x;
  assert.ok(x(load) < x(clean) && x(clean) < x(save));
  assert.deepEqual(v.blocks.filter((b) => b.guess).map((b) => b.label), ["odd"]);
  assert.deepEqual(v.wires.map((w) => [w.kind, w.from, w.to]).sort(), [["flow", clean.id, save.id], ["flow", load.id, clean.id], ["flow", run.id, save.id]].sort());
  assert.ok(v.blocks.find((b) => b.id === clean.id)!.about.facts.includes("Gets data from load"));
  const picked = { symbols: all, links: [link(run, load, 2), link(run, save, 4)], flows: [flow("one way", run, save), flow("handoff", load, save)], usedBy: {} };
  assert.deepEqual(fileView(project, A, picked, save.id, null).wires.map((w) => [w.kind, w.from, w.to]), [["flow", load.id, save.id], ["flow", run.id, save.id]]);
  assert.deepEqual(fileView(project, A, picked, run.id, null).wires.map((w) => [w.kind, w.to]), [["flow", save.id], ["uses", run.id]]);
  assert.match(describe({ ...scene({ level: "file", id: A, selected: save.id }), file: picked })!.text, /- load \(repo\/p0\/f0\.py\) passes a result to save \(repo\/p0\/f0\.py\), in 1 place/);
});

test("the most evidence wins, loops are cut at the weakest step, and guesses never outrank evidence", () => {
  const flow = (from: string, to: string, count: number) => ({ kind: "handoff" as const, from, to, count });
  const kept = order(steps([flow("a", "b", 5), flow("b", "a", 1), flow("b", "c", 3), flow("c", "a", 2)], [["c", "b", 1], ["a", "c", 9], ["d", "a", 1], ["d", "e", 1], ["e", "d", 3]].map(([from, to, count]) => ({ from: from as string, to: to as string, count: count as number }))));
  assert.deepEqual(kept.map((s) => [s.from, s.to, s.guess]), [["a", "b", false], ["b", "c", false], ["d", "e", true], ["a", "d", true]]);
  const step = (from: string, to: string) => ({ from, to, weight: 1, guess: false });
  assert.deepEqual(mainPath([step("a", "b"), step("b", "c"), step("a", "c")]).map((s) => s.from + s.to), ["ab", "bc"]);
});
