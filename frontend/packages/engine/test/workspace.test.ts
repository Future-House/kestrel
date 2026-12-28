// A folder of repositories with links worked out by hand.
import assert from "node:assert/strict";
import { cp, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { openFolder } from "../src/engine.ts";

const require = createRequire(import.meta.url);
const tools = {
  server: join(import.meta.dirname, "../../shell-vscode/ty/bin/ty"),
  runtimeWasm: require.resolve("web-tree-sitter/web-tree-sitter.wasm"), pythonWasm: require.resolve("tree-sitter-python/tree-sitter-python.wasm"),
};
let root: string, folder: Awaited<ReturnType<typeof openFolder>>;
const write = async (path: string, text: string) => { await mkdir(dirname(join(root, path)), { recursive: true }); await writeFile(join(root, path), text); };

before(async () => {
  root = await mkdtemp(join(tmpdir(), "volery-"));
  for (const copy of ["store", "copies/store"]) { // the same repository twice
    await cp(join(import.meta.dirname, "fixture"), join(root, copy), { recursive: true });
    await mkdir(join(root, copy, ".git"));
  }
  for (const repo of ["till", "tools", "web"]) await mkdir(join(root, repo, ".git"), { recursive: true });
  await write("till/till/__init__.py", "");
  await write("till/till/sell.py", "from shop.flow import run\n\n\ndef sell():\n    return run('a', print)\n");
  await write("till/till/more.py", "def late():\n    import shop\n    from weigh import scale\n    return shop, scale\n");
  await write("till/till/words.py", '"""Say `import shop` to begin."""\nimport json\n');
  await write("till/tests/test_sell.py", "import weigh\n");
  await write("tools/packages/weigh/pyproject.toml", "");
  await write("tools/packages/weigh/src/weigh/scale.py", "def scale():\n    return 1\n");
  await write("tools/run.py", "import till_other\n");
  await write("tools/pyproject.toml", '[project]\nname = "tools"\ndescription = "Weighs things."\n');
  await write("web/README.md", "# Web\n\n[![badge](x)](y)\n\n```\nInstall it first, then run the program.\n```\n\nThe **web page** that shows [prices](x) to buyers. It is new.\n");
  await write("notes/loose.py", "import shop\n");
  folder = await openFolder(root, tools);
});
after(async () => { folder.close(); await rm(root, { recursive: true }); });

test("shows repositories and the imports between them", async () => {
  const w = (await folder.workspace())!;
  assert.deepEqual(w.repos.map((r) => [r.id, r.files, r.hiddenTests]), [["copies/store", 6, 1], ["store", 6, 1], ["till", 4, 1], ["tools", 2, 0], ["web", 0, 0]]);
  assert.deepEqual(w.links, [{ from: "till", to: "store", files: 2 }, { from: "till", to: "tools", files: 1 }]); // the nearer copy; no docstrings or tests
  assert.equal(w.loose, 1);
});

test("a repository is read alone, so no link enters another one", async () => {
  const till = await folder.project("till");
  assert.deepEqual([till.name, till.files.map((f) => f.id)], ["till", ["till/__init__.py", "till/more.py", "till/sell.py", "till/words.py"]]);
  const sell = await folder.symbol("till", "till/sell.py::sell");
  assert.deepEqual([sell.calls, sell.unresolved], [[], []]);
  assert.equal((await folder.symbol("copies/store", "src/shop/flow.py::run")).callers.length, 2);
  await assert.rejects(folder.project("notes"), /no longer in this folder/);
});

test("an edit changes the links between repositories", async () => {
  await write("till/till/more.py", "def late():\n    return 1\n");
  folder.changed([join(folder.root, "till/till/more.py")]);
  assert.deepEqual((await folder.workspace())!.links, [{ from: "till", to: "store", files: 1 }]);
});

test("describes repositories in their own words", async () => {
  const by = new Map((await folder.workspace())!.repos.map((r) => [r.id, r.summary]));
  assert.deepEqual([by.get("tools"), by.get("web"), by.get("till")], ["Weighs things.", "The web page that shows prices to buyers.", ""]);
});
