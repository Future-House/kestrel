// Finds how data moves between functions, from syntax alone: `rows = load(p)` and then `clean(rows)` means that
// `load` passes data to `clean`. It follows names through one function at a time and never runs the code.
import type { Node } from "web-tree-sitter";
import type { Modules } from "./files.ts";
import type { Flow } from "./graph.ts";
import type { Definition, Parsed } from "./python.ts";

/** Where a value comes from: a variable's name, or the number of an earlier step. */
type Origin = string | number;
export interface Step {
  /** The text called, such as `self.load`, or null for an assignment. */
  call: string | null;
  given: boolean;
  used: boolean;
  from: Origin[];
  to: string[];
  /** The assignment adds to what a name may hold, because it runs only sometimes or changes part of a value. */
  adds: boolean;
}
/** `owner` is the function that holds the steps, or null for the file's own top level. */
export interface Steps { owner: string | null; list: Step[] }

const children = (n: Node) => n.namedChildren.filter((c): c is Node => c !== null && c.type !== "comment");
const plain = (n: Node | null): n is Node => n !== null && /^\w+(\.\w+)*$/.test(n.text);

/** Reads a block in the order it is written. Functions and classes at the top level of a file or class are left out. */
export function steps(body: Node, parameters: string[], nested: boolean): Step[] {
  const out: Step[] = [{ call: null, given: false, used: false, from: [], to: parameters, adds: false }];
  const assign = (left: Node, from: Origin[], adds: boolean) => {
    const to: string[] = [];
    let part = false;
    const names = (n: Node) => {
      if (n.type === "subscript") { part = true; const value = n.childForFieldName("value"); if (value) names(value); }
      else if (plain(n)) to.push(n.text);
      else children(n).forEach(names);
    };
    names(left);
    out.push({ call: null, given: false, used: false, from, to, adds: adds || part });
  };
  const field = (n: Node, name: string, some: boolean) => { const c = n.childForFieldName(name); return c ? read(c, some) : []; };
  /** Returns where the node's value comes from. `some` is true where the code runs only sometimes. */
  const read = (n: Node, some: boolean): Origin[] => {
    switch (n.type) {
      case "identifier": return [n.text];
      case "attribute": return plain(n) ? [n.text] : field(n, "object", some);
      case "keyword_argument": return field(n, "value", some);
      case "call": {
        const called = n.childForFieldName("function")!, args = n.childForFieldName("arguments");
        const object = called.type === "attribute" ? called.childForFieldName("object") : null;
        const from = [...(object ? read(object, some) : plain(called) ? [] : read(called, some)), ...(args ? read(args, some) : [])];
        let outer = n.parent;
        if (outer?.type === "await") outer = outer.parent;
        out.push({ call: called.text, given: !!args && (args.type !== "argument_list" || children(args).length > 0), used: outer?.type !== "expression_statement", from, to: [], adds: false });
        return [out.length - 1];
      }
      case "assignment": case "augmented_assignment": case "named_expression": {
        const left = n.childForFieldName("left") ?? n.childForFieldName("name"), right = n.childForFieldName("right") ?? n.childForFieldName("value");
        if (!left || !right) return [];
        const from = read(right, some);
        assign(left, from, some || n.type === "augmented_assignment");
        return from;
      }
      case "for_statement": case "for_in_clause": {
        const left = n.childForFieldName("left"), from = field(n, "right", some);
        if (left) assign(left, from, some);
        if (n.type === "for_statement") { field(n, "body", true); field(n, "alternative", true); }
        return from;
      }
      case "list_comprehension": case "set_comprehension": case "dictionary_comprehension": case "generator_expression":
        return [...children(n)].sort((a, b) => Number(b.type === "for_in_clause") - Number(a.type === "for_in_clause")).flatMap((c) => read(c, some));
      case "as_pattern": {
        const [value, alias] = children(n), from = value ? read(value, some) : [];
        if (alias) assign(alias, from, some);
        return from;
      }
      case "if_statement": case "while_statement": case "try_statement": case "match_statement": children(n).forEach((c) => read(c, true)); return [];
      case "decorated_definition": case "function_definition": case "class_definition":
        if (nested) children(n).filter((c) => c.type !== "parameters" && c.type !== "decorator").forEach((c) => read(c, true));
        return [];
      default: return children(n).flatMap((c) => read(c, some));
    }
  };
  children(body).forEach((c) => read(c, false));
  return out;
}

export function flows(sources: Map<string, Parsed>, modules: Modules): Flow[] {
  const symbols = new Map([...sources.values()].flatMap((s) => s.symbols).map((s) => [s.id, s]));
  const bound = new Map([...sources].map(([path, s]) => [path, new Map(s.imports.flatMap((raw) => modules.bindings(path, raw)).map((b) => [b.name, b]))]));
  const find = (file: string, name: string, depth = 0): Definition | undefined => {
    const own = symbols.get(`${file}::${name}`);
    if (own || depth > 5) return own;
    const parts = name.split(".");
    for (let i = parts.length; i > 0; i--) {
      const b = bound.get(file)?.get(parts.slice(0, i).join(".")), rest = parts.slice(i);
      if (b) return b.member || rest.length ? find(b.file, [...(b.member ? [b.member] : []), ...rest].join("."), depth + 1) : undefined;
    }
    return undefined;
  };
  const out = new Map<string, Flow>();
  const add = (kind: Flow["kind"], from: string, to: string) => {
    if (from === to) return;
    const key = `${kind} ${from} ${to}`, old = out.get(key);
    if (old) old.count++; else out.set(key, { kind, from, to, count: 1 });
  };
  for (const [file, source] of sources) for (const { owner, list } of source.steps) {
    const holds = new Map<string, Set<string>>(), type = new Map<Origin, Definition>(), made: Set<string>[] = [];
    const inClass = owner?.includes(".") ? owner.slice(owner.indexOf("::") + 2, owner.lastIndexOf(".")) : null;
    const parts = (name: string) => name.split(".").map((_, i, all) => all.slice(0, all.length - i).join("."));
    const makers = (o: Origin) => (typeof o === "number" ? made[o] : holds.get(parts(o).find((n) => holds.has(n)) ?? "")) ?? new Set<string>();
    const target = (text: string): Definition | undefined => {
      if (!/^\w+(\.\w+)*$/.test(text)) return undefined;
      const dot = text.lastIndexOf("."), object = text.slice(0, Math.max(0, dot)), known = type.get(object);
      if (known) return symbols.get(`${known.id}${text.slice(dot)}`);
      if (inClass && (object === "self" || object === "cls")) return symbols.get(`${file}::${inClass}${text.slice(dot)}`);
      if (inClass && text === "cls") return symbols.get(`${file}::${inClass}`);
      return holds.has(text.split(".")[0]!) ? undefined : find(file, text); // a variable hides a function of the same name
    };
    for (const step of list) {
      const from = new Set(step.from.flatMap((o) => [...makers(o)]));
      made.push(from);
      if (step.call === null) {
        const kind = step.from.length === 1 ? type.get(step.from[0]!) : undefined;
        for (const name of step.to) {
          holds.set(name, new Set([...(step.adds ? holds.get(name) ?? [] : []), ...from]));
          if (kind && step.to.length === 1) type.set(name, kind); else type.delete(name);
        }
        continue;
      }
      const to = target(step.call), object = step.call.slice(0, Math.max(0, step.call.lastIndexOf(".")));
      if (!to) { if (object && holds.has(object)) holds.set(object, new Set([...holds.get(object)!, ...from])); } // such as `rows.append(value)`
      else if (to.kind === "class") type.set(made.length - 1, to); // an object carries what it was built from
      else {
        for (const maker of from) add("handoff", maker, to.id);
        made[made.length - 1] = new Set([to.id]);
        if (!step.used) add("one way", owner ?? file, to.id);
        else if (!step.given) add("one way", to.id, owner ?? file);
      }
    }
  }
  return [...out.values()].sort((a, b) => a.from.localeCompare(b.from) || a.to.localeCompare(b.to) || a.kind.localeCompare(b.kind));
}
