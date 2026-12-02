// Containment policy for the Kestrel chat agent: JavaScript port of kestrel/api/chat/policy.py.
// Both implementations run the shared case table (tests/api/policy_cases.json); keep them in sync.
//
// This is an allowlist in code, not prompt text. It is NOT an OS sandbox: Pi and this extension
// run with the user's permissions. Run Pi in a container before using it with real data.
import fs from "node:fs";
import path from "node:path";

export const DESIGN_VIEW_DIR = ".kestrel/design_view";
export const DENY_PREFIX = "kestrel-policy:";
const READ_TOOLS = ["read", "grep", "find", "ls"];
const WRITE_TOOLS = ["write", "edit"];
const SHELL_META = new Set(";&|`$<>(){}*?[]!#~\"'\\\n\r".split(""));
const NETWORK_BINS = new Set(["curl", "wget", "ssh", "scp", "sftp", "nc", "ncat", "telnet", "ftp", "rsync"]);
const NETWORK_SUBCOMMANDS = {
  git: new Set(["clone", "fetch", "pull", "push", "remote"]),
  pip: new Set(["install", "download"]),
  pip3: new Set(["install", "download"]),
  uv: new Set(["pip", "add", "sync", "tool"]),
  npm: new Set(["install", "i", "add", "publish", "ci"]),
  npx: null,
  brew: new Set(["install", "update", "upgrade"]),
};
const KESTREL_FREE = [["schema"], ["version"], ["workspace", "list"], ["designers", "list"], ["bench", "list"], ["profile", "show"]];
const KESTREL_ASK = [["variants", "propose"], ["inspect"], ["prereg", "init"], ["prereg", "check"]];
const SCIENTIFIC = [
  ["variants", "approve"], ["variants", "reject"], ["variants", "review"], ["variants", "edit"],
  ["prereg", "lock"], ["review", "approve"], ["review", "reject"], ["config"],
  ["design", "approve"], ["design", "confirm-addendum"],
];
const VALUE_FLAGS_READ = ["--suite", "--spec", "--profile", "--workspace"];

const allow = () => ({ action: "allow" });
const deny = (reason) => ({ action: "deny", reason: `${DENY_PREFIX} ${reason}` });
const ask = (kind, summary, cost) => ({ action: "ask", kind, summary, ...(cost ? { cost } : {}) });
const startsWithSeq = (arr, seq) => seq.every((s, i) => arr[i] === s);
const inList = (list, arr) => list.some((seq) => startsWithSeq(arr, seq) && arr.length >= seq.length);

export function makePolicy(workspace, mode, reviewPath) {
  if (!["design", "analysis", "workspace", "comparison-review"].includes(mode)) throw new Error(`unknown mode ${mode}`);
  return { workspace: fs.realpathSync(workspace), mode, reviewPath };
}

function realpathLoose(p) {
  p = path.normalize(p);
  const rest = [];
  let cur = p;
  for (;;) {
    try {
      fs.lstatSync(cur);
      break;
    } catch {
      const parent = path.dirname(cur);
      if (parent === cur) break;
      rest.push(path.basename(cur));
      cur = parent;
    }
  }
  let real = cur;
  try {
    real = fs.realpathSync(cur);
  } catch {
    /* keep */
  }
  return path.join(real, ...rest.reverse());
}

export function resolveRel(policy, p) {
  if (p === undefined || p === null || p === "") return ".";
  if (typeof p !== "string" || p.startsWith("~") || p.includes("\u0000")) return null;
  const full = path.isAbsolute(p) ? p : path.join(policy.workspace, p);
  const real = realpathLoose(full);
  const rel = path.relative(policy.workspace, real);
  if (rel === ".." || rel.startsWith(".." + path.sep) || path.isAbsolute(rel)) return null;
  return rel === "" ? "." : rel.split(path.sep).join("/");
}

const isDesignView = (rel) => rel === DESIGN_VIEW_DIR || rel.startsWith(DESIGN_VIEW_DIR + "/");
const isVariantsArea = (rel) => {
  const parts = rel.split("/");
  return parts.length >= 3 && parts[0] === "suites" && parts[2] === "variants";
};
const isLog = (rel) => rel.endsWith(".log.jsonl");

export function readDecision(policy, rel, what) {
  if (rel === null) return deny(`${what}: path is outside the workspace`);
  if (rel === ".") return allow();
  if (rel === ".kestrel" || rel.startsWith(".kestrel/")) {
    if (isDesignView(rel) || rel === ".kestrel") return allow();
    return deny(`${what}: Kestrel internals (.kestrel/) are not readable by the assistant`);
  }
  if (policy.mode === "design") {
    if (["results", "runs"].includes(rel.split("/")[0])) {
      return deny(
        `${what}: ${rel.split("/")[0]}/ is not readable while designing an evaluation ` +
          "(the assistant must not see results). Analysis mode is a separate session.",
      );
    }
  }
  if (policy.mode !== "analysis" && (isVariantsArea(rel) || isLog(rel))) {
    return deny(
      `${what}: raw variant files and approval logs contain held-out variants; read the ` +
        `dev-only view under ${DESIGN_VIEW_DIR}/<suite>/ instead`,
    );
  }
  if (policy.mode === "workspace") {
    const parts = rel.split("/");
    if (!["suites", "profiles", "preregistrations", "results", "runs", "proposals", "uploads"].includes(parts[0]) || parts.some(part => part.startsWith("."))) {
      return deny(`${what}: path is outside the workspace chat read scope`);
    }
  }
  return allow();
}

export function writeDecision(policy, rel, tool, exists) {
  if (policy.mode === "analysis") return deny(`${tool}: analysis mode is read-only`);
  if (rel === null) return deny(`${tool}: path is outside the workspace`);
  const parts = rel.split("/");
  if (rel === "." || parts.length === 1) return deny(`${tool}: files at the workspace root are managed by Kestrel`);
  if (policy.mode === "workspace") {
    if (parts[0] !== "proposals" || parts.some(part => part.startsWith(".")) || isLog(rel)) {
      return deny(`${tool}: workspace chat can only write drafts under proposals/`);
    }
    return ask("write", `${tool[0].toUpperCase() + tool.slice(1)} ${rel}`);
  }
  if (!["suites", "profiles", "preregistrations"].includes(parts[0])) {
    return deny(`${tool}: writes are limited to suites/, profiles/ and preregistrations/`);
  }
  if (isLog(rel)) return deny(`${tool}: approval logs are append-only records written by Kestrel itself`);
  if (exists === undefined) exists = fs.existsSync(path.join(policy.workspace, rel));
  if (exists && (isVariantsArea(rel) || parts[0] === "preregistrations")) {
    return deny(
      `${tool}: existing approval/pre-registration files hold human decisions; propose new ` +
        "files (e.g. `kestrel variants propose`) and let the scientist review them",
    );
  }
  const verb = exists ? "Overwrite" : "Create";
  return ask("write", tool === "write" ? `${verb} ${rel}` : `Edit ${rel}`);
}

function tokens(command) {
  for (const c of command) if (SHELL_META.has(c)) return null;
  const toks = command.split(/\s+/).filter(Boolean);
  return toks.length ? toks : null;
}

function pathArgs(toks, nwords) {
  const out = [];
  for (let i = 1 + nwords; i < toks.length; i++) {
    const t = toks[i];
    if (t.startsWith("--")) {
      const eq = t.indexOf("=");
      const flag = eq === -1 ? t : t.slice(0, eq);
      const role = flag === "--out" ? "write" : VALUE_FLAGS_READ.includes(flag) ? "read" : null;
      if (role && eq !== -1) out.push([t.slice(eq + 1), role]);
      else if (role && i + 1 < toks.length) {
        out.push([toks[i + 1], role]);
        i += 1;
      }
    } else if (!t.startsWith("-") && /[/.]/.test(t)) {
      out.push([t, "read"]);
    }
  }
  return out;
}

export function bashDecision(policy, command) {
  if (policy.mode !== "design") return deny(`bash is not available in ${policy.mode} mode`);
  const toks = tokens(command);
  if (toks === null) {
    return deny(
      "shell syntax (quotes, pipes, redirects, globs, substitutions, ;, &) is not allowed; " +
        "use a single plain `kestrel ...` command",
    );
  }
  const head = toks[0];
  if (head !== "kestrel") {
    const has = Object.prototype.hasOwnProperty.call(NETWORK_SUBCOMMANDS, head);
    const sub = has ? NETWORK_SUBCOMMANDS[head] : "absent";
    const net = NETWORK_BINS.has(head) || sub === null || (sub !== "absent" && toks.length > 1 && sub.has(toks[1]));
    if (net) {
      return ask("network", `Run \`${command}\` (uses the network)`, {
        description: "Network access; no model cost",
        estimate_usd: null,
      });
    }
    return deny("in design mode bash is limited to the kestrel CLI");
  }
  const key1 = toks.slice(1, 2);
  const key2 = toks.slice(1, 3);
  for (const sci of SCIENTIFIC) {
    if (startsWithSeq(key2, sci) && key2.length >= sci.length) {
      return deny(
        `\`kestrel ${sci.join(" ")}\` records a scientific judgment and may only be done by ` +
          "a person in the panels or CLI, never by the assistant",
      );
    }
  }
  const eq = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  const matches = (list, k) => list.some((seq) => eq(seq, k));
  if (toks.includes("--allow-paid-api")) {
    const baseOk = [key1, key2].some((k) => matches(KESTREL_FREE, k) || matches(KESTREL_ASK, k));
    if (!baseOk) return deny("paid API use is not available to the assistant");
    return ask("paid", `Run \`${command}\` with paid API calls`, {
      description: "Billable API calls; cost not known in advance",
      estimate_usd: null,
    });
  }
  if (toks.includes("--force")) return deny("--force would overwrite recorded work");
  let free = matches(KESTREL_FREE, key1) || matches(KESTREL_FREE, key2);
  const isShow = eq(key2, ["variants", "show"]);
  if (isShow) {
    if (!toks.includes("--design-view")) {
      return deny("`kestrel variants show` without --design-view would show held-out variants");
    }
    free = true;
  }
  const asked = matches(KESTREL_ASK, key1) || matches(KESTREL_ASK, key2);
  if (!free && !asked) {
    return deny(`\`kestrel ${toks.slice(1, 3).join(" ")}\` is not available to the assistant in design mode`);
  }
  const nwords = matches(KESTREL_FREE, key2) || matches(KESTREL_ASK, key2) ? 2 : 1;
  for (const [value, role] of pathArgs(toks, nwords)) {
    const rel = resolveRel(policy, value);
    let d;
    if (role === "write") d = writeDecision(policy, rel, "kestrel --out");
    else if (isShow) d = rel !== null ? allow() : deny(`argument ${value}: outside the workspace`);
    else d = readDecision(policy, rel, `argument ${value}`);
    if (d.action === "deny") return d;
  }
  return free ? allow() : ask("run", `Run \`${command}\``);
}

export function decide(policy, tool, input) {
  input = input ?? {};
  if (policy.mode === "comparison-review") {
    const p = input.path;
    if (tool === "read" && typeof p === "string" && p === policy.reviewPath && resolveRel(policy, p) === p) {
      return allow();
    }
    return deny("comparison-review can only read its selected proposal snapshot");
  }
  if (READ_TOOLS.includes(tool)) {
    return readDecision(policy, resolveRel(policy, typeof input.path === "string" ? input.path : undefined), tool);
  }
  if (WRITE_TOOLS.includes(tool)) {
    if (typeof input.path !== "string" || !input.path) return deny(`${tool}: a path is required`);
    return writeDecision(policy, resolveRel(policy, input.path), tool);
  }
  if (tool === "bash") {
    if (typeof input.command !== "string") return deny("bash: a command is required");
    return bashDecision(policy, input.command);
  }
  return deny(`tool ${JSON.stringify(tool)} is not available to the assistant`);
}

const REDACT_DESIGN = /(^|[\s'"(:/])(\.kestrel\/(?!design_view)|(?:results|runs)\/|variants\/)/;

export function redact(policy, tool, text) {
  if (policy.mode !== "design" || !["grep", "find", "ls"].includes(tool)) return text;
  return text
    .split("\n")
    .filter((ln) => !REDACT_DESIGN.test(ln))
    .join("\n");
}
