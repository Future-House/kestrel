// Finds a project's Python files, names their modules, groups them into packages and resolves imports.
import { readdir } from "node:fs/promises";
import { join } from "node:path";
import type { RawImport } from "./python.ts";

const SKIP = new Set(["node_modules", "__pycache__", "venv", "env", "build", "dist", "site-packages"]);
const TESTS = /(^|\/)(tests?\/|test_[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)/;

export const isTest = (path: string) => TESTS.test(path);

/** Folders that hold no source of the project's own. */
export const skipped = (folder: string) => folder.startsWith(".") || SKIP.has(folder);

export const pythonFiles = (root: string) => findFiles(root, (name) => name.endsWith(".py"));

/** Paths from `root`, sorted. Skips hidden folders, environments and symbolic links. */
export async function findFiles(root: string, wanted: (name: string) => boolean): Promise<string[]> {
  const found: string[] = [];
  const walk = async (folder: string) => {
    const entries = await readdir(join(root, folder), { withFileTypes: true });
    if (entries.some((e) => e.name === "pyvenv.cfg")) return;
    await Promise.all(entries.map(async (e) => {
      const path = folder ? `${folder}/${e.name}` : e.name;
      if (e.isDirectory() && !skipped(e.name)) await walk(path);
      else if (e.isFile() && wanted(e.name)) found.push(path);
    }));
  };
  await walk("");
  return found.sort();
}

export interface Place { package: string; label: string }

/**
 * Groups files for the project view. Each package directly inside a top-level package is one group, and that
 * package's own modules are another. Files outside any package are grouped by their first folder.
 */
export function places(paths: string[]): Map<string, Place> {
  const packages = new Set(paths.filter((p) => /(^|\/)__init__\.py$/.test(p)).map((p) => p.split("/").slice(0, -1).join("/")));
  const parent = (p: string) => p.split("/").slice(0, -1).join("/");
  const out = new Map<string, Place>();
  for (const path of paths) {
    const folder = parent(path);
    const chain: string[] = []; // enclosing packages, outermost first
    for (let f = folder; f && packages.has(f); f = parent(f)) chain.unshift(f);
    const group = chain[1] ?? chain[0] ?? folder.split("/")[0] ?? "";
    out.set(path, { package: group || ".", label: group ? path.slice(group.length + 1) : path });
  }
  return out;
}

/** Maps imports to files in the project. Imports from elsewhere resolve to nothing. */
export class Modules {
  private byName = new Map<string, string>();
  private packages: Set<string>;

  constructor(paths: string[]) {
    this.packages = new Set(paths.filter((p) => p.endsWith("__init__.py")).map((p) => p.slice(0, -"/__init__.py".length)));
    for (const path of paths) for (const name of this.names(path)) if (!this.byName.has(name)) this.byName.set(name, path);
  }

  /** A module's name from its package root, from `src`, and from the project root. */
  private names(path: string): string[] {
    const parts = path.replace(/(\/__init__)?\.py$/, "").split("/");
    let top = parts.length - 1;
    while (top > 0 && this.packages.has(parts.slice(0, top).join("/"))) top--;
    const name = (from: number) => parts.slice(from).join(".");
    return [name(top), ...(parts[0] === "src" ? [name(1)] : []), name(0)];
  }

  /** What each name in an import stands for: a file, or a `member` of one. Names from outside the project are left out. */
  bindings(from: string, raw: RawImport): { name: string; file: string; member: string | null }[] {
    const base = this.base(from, raw), whole = raw.bound[0] === raw.module.split(".")[0] ? raw.module : raw.bound[0]!; // `import a.b` is written `a.b.c()`
    const all = raw.names.length ? raw.names.map((n, i) => ({ name: raw.bound[i]!, file: this.byName.get(`${base}.${n}`) ?? this.byName.get(base), member: this.byName.has(`${base}.${n}`) ? null : n })) : [{ name: whole, file: this.byName.get(base), member: null }];
    return all.filter((b): b is typeof b & { file: string } => b.file !== undefined);
  }

  private base(from: string, raw: RawImport): string {
    if (!raw.level) return raw.module;
    return [from.split("/").slice(0, -raw.level).join("."), raw.module].filter(Boolean).join(".");
  }

  /** The files an import loads, and the names it binds that come from outside the project. */
  resolve(from: string, raw: RawImport): { files: string[]; outside: string[] } {
    const base = this.base(from, raw), files = new Set<string>(), outside: string[] = [];
    const wanted = raw.names.length ? raw.names.map((n) => (this.byName.has(`${base}.${n}`) ? `${base}.${n}` : base)) : [base];
    wanted.forEach((name, i) => {
      let known = name;
      while (known && !this.byName.has(known)) known = known.slice(0, Math.max(0, known.lastIndexOf(".")));
      const file = this.byName.get(known);
      if (!file) outside.push(raw.bound[i] ?? raw.bound[0]!);
      else if (file !== from) files.add(file);
    });
    return { files: [...files], outside };
  }
}
