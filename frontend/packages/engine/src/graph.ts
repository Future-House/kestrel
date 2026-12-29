// The versioned, language-neutral graph that the engine produces and the canvas draws.
// Lines count from 1. A symbol's id is `<file>::<qualified name>`, so it survives line shifts.

/** A folder that holds several repositories. */
export interface Workspace {
  version: 1;
  name: string;
  repos: Repo[];
  links: RepoLink[];
  /** Python files in the folder that no repository holds. */
  loose: number;
}

export interface Repo {
  /** Path from the opened folder, with forward slashes. */
  id: string;
  /** The description in `pyproject.toml`, else the first sentence of prose in the README, or "". */
  summary: string;
  /** Python files, without tests. */
  files: number;
  hiddenTests: number;
}

/** `files` counts the files in `from` that import a package that `to` provides. */
export interface RepoLink { from: string; to: string; files: number }

export interface Project {
  version: 1;
  name: string;
  packages: Package[];
  files: SourceFile[];
  imports: Import[];
  /** Between files. */
  flows: Flow[];
  /** Test files that were found and left out of the map. */
  hiddenTests: number;
}

export interface Package {
  id: string;
  label: string;
  /** First paragraph of the package's docstring, or "". */
  summary: string;
}

export interface SourceFile {
  /** Path from the project root, with forward slashes. */
  id: string;
  package: string;
  label: string;
  /** First paragraph of the file's docstring, or "". */
  summary: string;
  lines: number;
  /** True if the parser could not read part of the file, so its symbols may be incomplete. */
  hasErrors: boolean;
}

export interface Import { from: string; to: string }

/**
 * Data that moves from one file or symbol to another, read from the source without running it.
 * "handoff": the result of `from` is passed to `to`. "one way": one calls the other, and data moves in one direction only.
 */
export interface Flow { kind: "handoff" | "one way"; from: string; to: string; count: number }

export interface SourceSymbol {
  id: string;
  file: string;
  name: string;
  kind: "function" | "class";
  /** First paragraph of its docstring, or "". */
  summary: string;
  start: number;
  end: number;
}

/** A link found from the source by a parser or language server. */
export interface Link {
  kind: "call" | "property";
  status: "resolved";
  from: string;
  to: string;
  /** Lines in the `from` file that make the link. */
  lines: number[];
}

/** A call with no known target. */
export interface Unresolved {
  text: string;
  line: number;
  cause: "tool limit" | "deliberate";
  reason: string;
}

export interface FileDetail {
  symbols: SourceSymbol[];
  links: Link[];
  /** Between this file's symbols. */
  flows: Flow[];
  /** For each symbol's id, how many functions and classes anywhere on the map are known to use it. */
  usedBy: Record<string, number>;
}

export interface Fold { start: number; end: number; label: string }

export interface SymbolDetail {
  symbol: SourceSymbol;
  source: string[];
  folds: Fold[];
  /** Every symbol that `calls` and `callers` name. */
  symbols: SourceSymbol[];
  calls: Link[];
  callers: Link[];
  unresolved: Unresolved[];
}

/** What the canvas can ask for. The shell carries these calls; it does not interpret them. */
export interface Api {
  /** The repositories in the opened folder, or null if the folder is a single project. */
  workspace(): Promise<Workspace | null>;
  /** `repo` is a repository's id, or "" if the folder is a single project. */
  project(repo: string): Promise<Project>;
  file(repo: string, id: string): Promise<FileDetail>;
  symbol(repo: string, id: string): Promise<SymbolDetail>;
}
