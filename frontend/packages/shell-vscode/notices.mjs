// Collects the licenses of what a build contains.
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";

/** `root` is the node_modules folder, and `builds` are esbuild results with their metafiles. */
export async function notices(root, builds) {
  const used = new Set(["tree-sitter-python", "tailwindcss", "tw-animate-css", ...builds.flatMap((r) => Object.keys(r.metafile.inputs)).flatMap((path) => /.*node_modules\/((?:@[^/]+\/)?[^/]+)/.exec(path)?.[1] ?? [])]);
  const texts = await Promise.all([...used].filter((name) => !name.startsWith("@volery/")).sort().map(async (name) => {
    // These are published without the license file of the repository that they come from.
    const has = async (dir) => (await readdir(join(root, dir))).find((f) => /^licen[cs]e/i.test(f));
    const from = name === "react-compiler-runtime" ? "react" : name.startsWith("@radix-ui/") && !(await has(name)) ? "@radix-ui/react-slot" : name;
    const file = await has(from);
    if (!file) throw new Error(`${name} has no license file to ship.`);
    return `${name} ${JSON.parse(await readFile(join(root, name, "package.json"), "utf8")).version}\n\n${(await readFile(join(root, from, file), "utf8")).trim()}\n`;
  }));
  return texts.join(`\n${"-".repeat(72)}\n\n`);
}
