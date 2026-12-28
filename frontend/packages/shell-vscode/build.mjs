// Bundles the extension, its engine worker and the canvas into dist/, with the licenses of what they contain.
import { build } from "esbuild";
import tailwind from "@tailwindcss/postcss";
import postcss from "postcss";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { notices } from "./notices.mjs";

const at = (path) => join(import.meta.dirname, path), require = createRequire(import.meta.url);
const common = { bundle: true, minify: true, sourcemap: "linked", logLevel: "warning", metafile: true, outdir: at("dist") };
/** Builds the classes that the canvas and its Feathers components use. */
const styles = { name: "tailwind", setup: (b) => b.onLoad({ filter: /canvas\/src\/style\.css$/ }, async ({ path }) =>
  ({ loader: "css", contents: (await postcss([tailwind()]).process(await readFile(path, "utf8"), { from: path })).css })) };
await mkdir(at("dist"), { recursive: true });
const [main, page] = await Promise.all([
  build({ ...common, entryPoints: [at("src/extension.ts"), at("src/worker.ts")], platform: "node", format: "cjs", target: "node20", external: ["vscode"],
    alias: { "web-tree-sitter": require.resolve("web-tree-sitter") } }),
  build({ ...common, entryPoints: [at("src/webview.ts")], plugins: [styles], platform: "browser", format: "iife", target: "chrome120", define: { "process.env.NODE_ENV": '"production"' } }),
  copyFile(require.resolve("web-tree-sitter/web-tree-sitter.wasm"), at("dist/web-tree-sitter.wasm")),
  copyFile(require.resolve("tree-sitter-python/tree-sitter-python.wasm"), at("dist/tree-sitter-python.wasm")),
]);

await copyFile(at("../../../LICENSE"), at("dist/LICENSE.txt"));
await writeFile(at("dist/THIRD-PARTY-LICENSES.txt"), await notices(at("../../node_modules"), [main, page]));
