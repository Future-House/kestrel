// Reads one Python file with Tree-sitter. Everything here comes from syntax alone.
import { Language, Parser, type Node } from "web-tree-sitter";
import { steps, type Steps } from "./flow.ts";
import type { Fold, SourceSymbol } from "./graph.ts";

export interface Position { line: number; column: number } // both from 0, as language servers count

export interface Definition extends SourceSymbol {
  at: Position;
  isProperty: boolean;
}

export interface Use {
  /** The text called or read, such as `yaml.safe_dump`. */
  text: string;
  /** The first name in `text`. */
  root: string;
  at: Position;
  isCall: boolean;
}

export interface RawImport { module: string; level: number; names: string[]; bound: string[] }

export interface Parsed {
  lines: string[];
  hasErrors: boolean;
  summary: string;
  /** Top-level functions and classes, and methods. */
  symbols: Definition[];
  /** Every function, including those nested in other functions. */
  functions: { at: Position; start: number; end: number; parameters: string[] }[];
  imports: RawImport[];
  uses: Use[];
  folds: Fold[];
  steps: Steps[];
}

export async function pythonParser(runtimeWasm: string, pythonWasm: string): Promise<(source: string) => Parsed> {
  await Parser.init({ locateFile: () => runtimeWasm });
  const parser = new Parser();
  parser.setLanguage(await Language.load(pythonWasm));
  return (source) => {
    const tree = parser.parse(source);
    if (!tree) throw new Error("The Python parser returned no tree");
    try { return read(source, tree.rootNode); } finally { tree.delete(); }
  };
}

const startLine = (n: Node) => n.startPosition.row + 1;
const endLine = (n: Node) => n.endPosition.row + 1;
const at = (n: Node): Position => ({ line: n.startPosition.row, column: n.startPosition.column });
const children = (n: Node) => n.namedChildren.filter((c): c is Node => c !== null);

function read(source: string, module: Node): Parsed {
  const out: Parsed = { lines: source.split(/\r?\n/), hasErrors: module.hasError, summary: "", symbols: [], functions: [], imports: [], uses: [], folds: [], steps: [] };
  const seen = new Map<string, number>();
  out.summary = summary(docstring(module));

  // `path` names the enclosing classes, or is null inside a function, where definitions are not map blocks.
  const define = (node: Node, outer: Node, path: string[] | null) => {
    const name = node.childForFieldName("name"), body = node.childForFieldName("body");
    if (!name || !body) return;
    const isClass = node.type === "class_definition", list = isClass ? null : node.childForFieldName("parameters"), parameters = list ? children(list).map(parameterName) : [];
    if (!isClass) {
      out.functions.push({ at: at(name), start: startLine(outer), end: endLine(node), parameters });
      if (list) fold(list, 4, "parameters");
    }
    const doc = docstring(body);
    if (doc && endLine(doc) > startLine(doc)) out.folds.push({ start: startLine(doc), end: endLine(doc), label: "description" });
    if (path) {
      const plain = [...path, name.text].join("."), count = (seen.get(plain) ?? 0) + 1;
      seen.set(plain, count);
      const decorators = outer === node ? [] : children(outer).filter((c) => c.type === "decorator").map((c) => c.text);
      const qualified = count > 1 ? `${plain}#${count}` : plain; // overloads and property setters share a name
      if (!isClass) out.steps.push({ owner: qualified, list: steps(body, parameters, true) });
      out.symbols.push({ id: qualified, file: "", name: plain, kind: isClass ? "class" : "function", summary: summary(doc), start: startLine(outer), end: endLine(node), at: at(name),
        isProperty: decorators.some((d) => /^@([\w.]*\.)?(cached_)?property\b/.test(d)) });
    }
    visit(node, isClass && path ? [...path, name.text] : null);
  };

  const fold = (node: Node, minimum: number, label: string) => {
    const start = startLine(node) + 1, end = endLine(node) - 1;
    if (end - start + 1 >= minimum) out.folds.push({ start, end, label });
  };

  const visit = (parent: Node, path: string[] | null) => {
    for (const node of children(parent)) {
      switch (node.type) {
        case "decorated_definition": {
          for (const d of children(node)) if (d.type === "decorator") visit(d, path);
          const inner = node.childForFieldName("definition");
          if (inner) define(inner, node, path);
          break;
        }
        case "function_definition": case "class_definition": define(node, node, path); break;
        case "import_statement": case "import_from_statement": out.imports.push(...imports(node)); break;
        case "call": {
          const called = node.childForFieldName("function");
          if (called) use(called, true);
          visit(node, path);
          break;
        }
        case "attribute":
          if (!(parent.type === "call" && parent.childForFieldName("function")?.id === node.id)) use(node, false);
          visit(node, path);
          break;
        default: visit(node, path);
      }
    }
  };

  const use = (node: Node, isCall: boolean) => {
    const name = node.type === "attribute" ? node.childForFieldName("attribute") : node;
    if (!name) return;
    let root = node;
    while (root.type !== "identifier" && root.firstNamedChild) root = root.firstNamedChild;
    out.uses.push({ text: node.text.replace(/\s+/g, " "), root: root.text, at: at(name), isCall });
  };

  visit(module, []);
  out.steps.push({ owner: null, list: steps(module, [], false) });
  commentRuns(out);
  out.folds.sort((a, b) => a.start - b.start);
  return out;
}

function docstring(body: Node): Node | null {
  const first = children(body).find((c) => c.type !== "comment");
  const value = first?.type === "expression_statement" ? first.firstNamedChild : null;
  return value?.type === "string" ? value : null;
}

/** The first paragraph on one line, without quotes or code marks. */
const summary = (doc: Node | null) => doc?.text.replace(/^\w*("""|'''|"|')|("""|'''|"|')$/g, "").trim().split(/\n\s*\n/)[0]!.replace(/\s+/g, " ").replaceAll("`", "") ?? "";

function parameterName(node: Node): string {
  let n = node;
  while (n.type !== "identifier" && n.firstNamedChild) n = n.firstNamedChild;
  return n.text;
}

function commentRuns(out: Parsed) {
  const inText = (line: number) => out.folds.some((f) => f.start <= line && line <= f.end);
  for (let i = 0; i < out.lines.length; i++) {
    let j = i;
    while (j < out.lines.length && /^\s*#/.test(out.lines[j]!) && !inText(j + 1)) j++;
    if (j - i >= 2) out.folds.push({ start: i + 1, end: j, label: "comment" });
    if (j > i) i = j;
  }
}

function imports(node: Node): RawImport[] {
  const named = node.childrenForFieldName("name").filter((c): c is Node => c !== null).map((n) => {
    const name = (n.type === "aliased_import" ? n.childForFieldName("name") : n)!.text;
    return { name, alias: n.type === "aliased_import" ? n.childForFieldName("alias")!.text : null };
  });
  if (node.type === "import_statement") return named.map(({ name, alias }) => ({ module: name, level: 0, names: [], bound: [alias ?? name.split(".")[0]!] }));
  const from = node.childForFieldName("module_name")!, dots = /^\.*/.exec(from.text)![0].length;
  return [{ module: from.text.slice(dots).trim(), level: dots, names: named.map((n) => n.name), bound: named.map((n) => n.alias ?? n.name) }];
}
