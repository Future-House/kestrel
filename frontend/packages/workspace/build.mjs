// Bundles the workspace and the code map's engine into the Python package: node packages/workspace/build.mjs
import { build } from "esbuild";
import tailwind from "@tailwindcss/postcss";
import postcss from "postcss";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { notices } from "../shell-vscode/notices.mjs";

const at = (path) => join(import.meta.dirname, path), require = createRequire(import.meta.url), out = at("../../../src/kestrel/workspace/assets");
const common = { bundle: true, minify: true, logLevel: "warning", metafile: true, legalComments: "none" };
const styles = { name: "tailwind", setup: (b) => b.onLoad({ filter: /workspace\/src\/style\.css$/ }, async ({ path }) =>
  ({ loader: "css", contents: (await postcss([tailwind()]).process(await readFile(path, "utf8"), { from: path })).css })) };
await mkdir(out, { recursive: true });
const [page, engine] = await Promise.all([
  build({ ...common, entryPoints: { app: at("src/main.tsx") }, outdir: out, plugins: [styles], loader: { ".svg": "dataurl" }, format: "iife", target: "es2022", define: { "process.env.NODE_ENV": '"production"' } }),
  build({ ...common, entryPoints: { engine: at("../engine/src/stdio.ts") }, outdir: out, platform: "node", format: "cjs", target: "node20", define: { "import.meta.dirname": "__dirname" },
    alias: { "web-tree-sitter": require.resolve("web-tree-sitter") } }),
  copyFile(require.resolve("web-tree-sitter/web-tree-sitter.wasm"), join(out, "web-tree-sitter.wasm")),
  copyFile(require.resolve("tree-sitter-python/tree-sitter-python.wasm"), join(out, "tree-sitter-python.wasm")),
]);
await writeFile(join(out, "THIRD-PARTY-LICENSES.txt"), await notices(at("../../node_modules"), [page, engine]));
