// The fixture's links were worked out by hand. These tests run the real parser and the real language server.
import assert from "node:assert/strict";
import { cp, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { openFolder, type Engine, type Link } from "../src/engine.ts";

const require = createRequire(import.meta.url);
const tools = {
  server: join(import.meta.dirname, "../../shell-vscode/ty/bin/ty"),
  runtimeWasm: require.resolve("web-tree-sitter/web-tree-sitter.wasm"), pythonWasm: require.resolve("tree-sitter-python/tree-sitter-python.wasm"),
};
const FLOW = "src/shop/flow.py", STEPS = "src/shop/stock/steps.py", SHAPES = "src/shop/shapes.py";
/** Opens a folder that is one project. */
async function openProject(folder: string, using: typeof tools): Promise<Engine> {
  const workspace = await openFolder(folder, using);
  assert.equal(await workspace.workspace(), null);
  await workspace.project("");
  return (workspace as any).current.engine;
}
const short = (l: Link) => [l.kind, l.from.split("::")[1], l.to.split("::")[1], l.lines];

let root: string, engine: Engine;
before(async () => {
  root = await mkdtemp(join(tmpdir(), "volery-"));
  await cp(new URL("fixture", import.meta.url).pathname, root, { recursive: true });
  engine = await openProject(root, tools);
});
after(async () => { engine.close(); await rm(root, { recursive: true }); });

test("groups files into packages and leaves tests out", async () => {
  const p = await engine.project();
  assert.deepEqual(p.packages.map((g) => [g.id, g.label]), [["scripts", "scripts"], ["src/shop", "shop"], ["src/shop/stock", "stock"]]);
  assert.equal(p.packages[1]!.summary, "A shop with known links.");
  assert.equal(p.hiddenTests, 1);
  assert.deepEqual(p.files.filter((f) => f.package === "src/shop").map((f) => f.label), ["__init__.py", "flow.py", "shapes.py"]);
});

test("resolves imports through relative paths, packages and scripts", async () => {
  assert.deepEqual((await engine.project()).imports.map((i) => `${i.from} > ${i.to}`), [
    `scripts/go.py > ${FLOW}`, `src/shop/__init__.py > ${STEPS}`,
    `${FLOW} > src/shop/__init__.py`, `${FLOW} > ${SHAPES}`, `${FLOW} > ${STEPS}`,
  ]);
});

test("follows aliases, re-exports, inheritance, constructors and nested functions", async () => {
  const { links } = await engine.file(FLOW);
  assert.deepEqual(links.map(short), [
    ["call", "run", "clean", [11]], ["call", "run", "load", [11]],
    ["call", "run", "Base.finish", [12]], ["call", "run", "Square", [12]],
    ["call", "outer", "run", [22]], ["property", "size", "Square.side", [28]],
  ]);
  assert.ok(links.every((l) => l.status === "resolved"));
});

test("reports calls with no known target, and leaves libraries out", async () => {
  const run = await engine.symbol(`${FLOW}::run`);
  assert.deepEqual(run.unresolved.map((u) => [u.text, u.line, u.cause]), [["sink", 13, "deliberate"], ['REGISTRY["save"]', 15, "tool limit"]]);
  assert.deepEqual(run.callers.map(short), [["call", "outer", "run", [22]], ["call", "main", "run", [5]]].sort());
  assert.equal(run.source[0], "def run(path, sink):");
});

test("counts who uses each function, across files and for properties", async () => {
  const { usedBy } = await engine.file(SHAPES);
  assert.deepEqual([usedBy[`${SHAPES}::Square.side`], usedBy[`${SHAPES}::Square`], usedBy[`${SHAPES}::Base.finish`]], [2, 2, 1]);
  assert.deepEqual((await engine.symbol(`${SHAPES}::Square.side`)).callers.map(short), [["property", "Square.area", "Square.side", [11]], ["property", "size", "Square.side", [28]]]);
});

test("a class method that calls cls links to its own class", async () => {
  const unit = await engine.symbol(`${SHAPES}::Square.unit`);
  assert.deepEqual([unit.calls.map(short), unit.unresolved], [[["call", "Square.unit", "Square", [19]]], []]);
});

test("a class shows the links of all its methods", async () => {
  const square = await engine.symbol(`${SHAPES}::Square`);
  assert.deepEqual(square.calls.map(short), [["property", "Square", "Square.side", [11]]]);
});

test("folds descriptions and comment runs, never a single comment", async () => {
  assert.deepEqual((await engine.symbol(`${FLOW}::outer`)).folds, [{ start: 19, end: 20, label: "comment" }]);
});

test("symbol ids survive line shifts, and links follow the edit", async () => {
  const path = join(root, FLOW), text = await readFile(path, "utf8");
  await writeFile(path, "# moved\n# down\n" + text.replace("clean(read_in(path))", "read_in(path)"));
  engine.changed([join(engine.root, FLOW)]);
  const run = await engine.symbol(`${FLOW}::run`);
  assert.equal(run.symbol.start, 12);
  assert.deepEqual(run.calls.map((l) => short(l)[2]), ["load", "Base.finish", "Square"]);
  await writeFile(path, text.replace("def run(", "def begin("));
  engine.changed([join(engine.root, FLOW)]);
  await assert.rejects(engine.symbol(`${FLOW}::run`), /no longer in the project/);
});

test("the map still opens when the language server cannot start", async () => {
  const broken = await openProject(root, { ...tools, server: "/missing/ty" });
  assert.equal((await broken.project()).files.length, 6);
  await assert.rejects(broken.symbol(`${STEPS}::load`), /did not start/);
});

test("takes the first paragraph of a docstring as the description", async () => {
  const path = join(root, "src/shop/said.py");
  await writeFile(path, '"""Two lines\nof `text`.\n\nMore."""\n\n\ndef quiet():\n    return 1\n\n\ndef loud():\n    r\'\'\'Says "hi".\'\'\'\n');
  engine.changed([path]);
  assert.equal((await engine.project()).files.find((f) => f.label === "said.py")!.summary, "Two lines of text.");
  assert.deepEqual((await engine.file("src/shop/said.py")).symbols.map((s) => s.summary), ["", 'Says "hi".']);
});

test("finds how data moves between functions", async () => {
  const path = join(root, "src/shop/moves.py");
  await writeFile(path, `from shop import clean as tidy
from shop.stock import steps
import shop.stock.steps


class Till:
    def __init__(self, rows):
        self.rows = rows

    def total(self):
        return self.count(first())

    def count(self, rows):
        return len(rows)


def first():
    return 1


def second(value):
    return value


def third(value):
    return value


def last(value):
    print(value)


def straight():
    raw = steps.load("a")
    rows = tidy(raw)
    shop.stock.steps.save(rows)


def through_library_and_list():
    kept = []
    for item in sorted(first()):
        kept.append(second(item))
    last(kept)


def replaced():
    value = first()
    value = 3
    third(value)


def sometimes(flag):
    value = second(1)
    if flag:
        value = third(2)
    last(value)


def built():
    till = Till(second(1))
    till.count(2)


def hidden(third):
    third(first())
`);
  engine.changed([path]);
  const flows = (await engine.file("src/shop/moves.py")).flows, handoffs = flows.filter((f) => f.kind === "handoff").map((f) => `${f.from.split("::")[1]} > ${f.to.split("::")[1]}`);
  assert.deepEqual(handoffs, ["first > second", "first > Till.count", "second > last", "second > Till.count", "third > last"]);
  assert.ok(flows.some((f) => f.kind === "one way" && f.from.endsWith("::sometimes") && f.to.endsWith("::last")), "data only goes in");
  assert.ok(flows.some((f) => f.kind === "one way" && f.from.endsWith("::first") && f.to.endsWith("::replaced")), "data only comes out");
  assert.deepEqual((await (engine as any).load()).flows.filter((f: { kind: string; from: string }) => f.kind === "handoff" && f.from.startsWith(STEPS)).map((f: { from: string; to: string }) => [f.from, f.to]),
    [[`${STEPS}::clean`, `${STEPS}::save`], [`${STEPS}::load`, `${STEPS}::clean`]]);
});
