// Answers the canvas's questions about an opened folder. A folder that holds several repositories is shown as
// repositories first, and each one is then read as a project of its own, so names never resolve into another.
import { readdir, readFile, realpath } from "node:fs/promises";
import { basename, join, relative, sep } from "node:path";
import { Engine, type Tools } from "./engine.ts";
import { findFiles, isTest, Modules, skipped } from "./files.ts";
import type { Api, Workspace as Overview } from "./graph.ts";
import { LanguageServer } from "./language-server.ts";
import { pythonParser, type Parsed } from "./python.ts";

export async function openFolder(folder: string, tools: Tools): Promise<Workspace> {
  const root = await realpath(folder); // the engine and the server must spell every path the same way
  const parse = await pythonParser(tools.runtimeWasm, tools.pythonWasm);
  return new Workspace(root, parse, (at) => new Engine(at, parse, new LanguageServer(tools.server, ["server"], at)));
}

export class Workspace implements Api {
  readonly root: string;
  private parse: (source: string) => Parsed;
  private start: (root: string) => Engine;
  private found: ReturnType<typeof findRepos> | null = null;
  private overview: Promise<Overview> | null = null;
  /** Only the repository on screen has an engine, because each one runs a language server. */
  private current: { repo: string; engine: Engine } | null = null;

  constructor(root: string, parse: (source: string) => Parsed, start: (root: string) => Engine) {
    this.root = root;
    this.parse = parse;
    this.start = start;
  }

  async workspace() {
    const { repos, loose } = await this.repos();
    if (!repos.length) return null;
    return (this.overview ??= overview(this.root, repos, loose, this.parse).catch((e) => { this.overview = null; throw e; }));
  }

  async project(repo: string) { return (await this.engine(repo)).project(); }
  async file(repo: string, id: string) { return (await this.engine(repo)).file(id); }
  async symbol(repo: string, id: string) { return (await this.engine(repo)).symbol(id); }

  changed(paths: string[]) {
    this.found = this.overview = null;
    const root = this.current?.engine.root;
    const mine = paths.filter((p) => root && p.startsWith(root + sep));
    if (mine.length) this.current!.engine.changed(mine);
  }

  close() { this.current?.engine.close(); }

  private repos() { return (this.found ??= findRepos(this.root).catch((e) => { this.found = null; throw e; })); }

  private async engine(repo: string): Promise<Engine> {
    const { repos } = await this.repos();
    if (repos.length ? !repos.includes(repo) : repo) throw new Error(repo ? `${repo} is no longer in this folder` : "This file is outside every repo, so it is not on the map");
    if (this.current?.repo !== repo) {
      this.current?.engine.close();
      this.current = { repo, engine: this.start(join(this.root, repo)) };
    }
    return this.current.engine;
  }
}

/** The repositories in a folder, or none if the folder is one project: it is a repository, or holds fewer than two. */
async function findRepos(root: string): Promise<{ repos: string[]; loose: number }> {
  const repos: string[] = [];
  let loose = 0;
  const walk = async (folder: string) => {
    const entries = await readdir(join(root, folder), { withFileTypes: true });
    if (entries.some((e) => e.name === "pyvenv.cfg")) return;
    if (entries.some((e) => e.name === ".git")) { repos.push(folder); return; }
    loose += entries.filter((e) => e.isFile() && e.name.endsWith(".py")).length;
    await Promise.all(entries.filter((e) => e.isDirectory() && !skipped(e.name)).map((e) => walk(folder ? `${folder}/${e.name}` : e.name)));
  };
  await walk("");
  return repos.length > 1 ? { repos: repos.sort(), loose } : { repos: [], loose: 0 };
}

async function overview(root: string, repos: string[], loose: number, parse: (source: string) => Parsed): Promise<Overview> {
  const read = await Promise.all(repos.map(async (id) => {
    const all = await findFiles(join(root, id), (name) => name.endsWith(".py") || name === "pyproject.toml");
    const python = all.filter((p) => p.endsWith(".py") && !isTest(p));
    return { id, python, tests: all.filter((p) => p.endsWith(".py")).length - python.length, provides: provided(all, python), summary: await described(join(root, id)) };
  }));
  const providers = new Map<string, string[]>();
  for (const r of read) for (const name of r.provides) providers.set(name, [...(providers.get(name) ?? []), r.id]);

  const links: Overview["links"] = [];
  const mention = new RegExp(`\\b(?:import|from)\\s[^\\n]*\\b(?:${[...providers.keys()].join("|")})\\b`); // parse only files that may import a repository
  await Promise.all(read.map(async (repo) => {
    const modules = new Modules(repo.python), files = new Map<string, Set<string>>();
    await Promise.all(repo.python.map(async (path) => {
      const text = await readFile(join(root, repo.id, path), "utf8");
      if (!providers.size || !mention.test(text)) return;
      for (const raw of parse(text).imports) {
        const from = raw.level || !modules.resolve(path, raw).outside.length ? [] : providers.get(raw.module.split(".")[0]!) ?? [];
        for (const to of nearest(repo.id, from.filter((r) => r !== repo.id))) files.set(to, (files.get(to) ?? new Set()).add(path));
      }
    }));
    for (const [to, by] of files) links.push({ from: repo.id, to, files: by.size });
  }));
  return {
    version: 1, name: basename(root), loose, links: links.sort((a, b) => a.from.localeCompare(b.from) || a.to.localeCompare(b.to)),
    repos: read.map((r) => ({ id: r.id, summary: r.summary, files: r.python.length, hiddenTests: r.tests })),
  };
}

async function described(repo: string): Promise<string> {
  const read = (name: string) => readFile(join(repo, name), "utf8").catch(() => "");
  const declared = /^description\s*=\s*"([^"\n]+)"/m.exec(await read("pyproject.toml"))?.[1];
  if (declared) return declared;
  const prose = (await read("README.md")).replace(/^```[^]*?^```/gm, "").split(/\n\s*\n/).map((p) => p.replace(/\s+/g, " ").trim()).find((p) => /^[A-Z*_`][^<|]{30,}/.test(p) && !p.startsWith("!["));
  return prose?.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/[*_`]{1,2}(\S[^*`]*?)[*_`]{1,2}/g, "$1").split(/(?<=[.!?])\s/)[0] ?? "";
}

/** Names that other repositories can import: packages beside a project file or at the top, and folders in `src` there. */
function provided(all: string[], python: string[]): Set<string> {
  const names = new Set<string>(), files = new Set(python), dir = (p: string) => p.slice(0, Math.max(0, p.lastIndexOf("/") + 1));
  const tops = new Set(["", ...all.filter((p) => /(^|\/)(pyproject\.toml|setup\.py)$/.test(p)).map(dir)]);
  for (const path of python) for (const top of tops) {
    if (!path.startsWith(top)) continue;
    const parts = path.slice(top.length).split("/");
    if (parts.length > 2 && parts[0] === "src") names.add(parts[1]!);
    else if (parts.length > 1 && files.has(`${top}${parts[0]}/__init__.py`)) names.add(parts[0]!);
  }
  return new Set([...names].filter((n) => /^\w+$/.test(n)));
}

/** Copies of a repository provide the same names. The copy in the closest folder is the likely one. */
function nearest(from: string, candidates: string[]): string[] {
  const steps = (to: string) => relative(from, to).split(sep).length, least = Math.min(...candidates.map(steps));
  return candidates.filter((c) => steps(c) === least);
}
