"""Containment policy for chat agents (the reference implementation).

The same rules are implemented in ``pi_assets/extensions/policy.mjs`` (loaded by Pi as an
extension that vetoes tool calls *before* they run); a shared JSON case table
(``tests/api/policy_cases.json``) runs against both implementations so they cannot drift. The
Pi adapter also checks every tool event it sees against this module as a second, out-of-process,
detective layer.

What this is and is not: allowlists in code, not prompt text. It is **not** an operating-system
sandbox: Pi runs with the user's permissions (see Pi's ``security.md``), and an extension runs
inside the Pi process. Run Pi in a container before using it with real data.

Modes
-----
``workspace`` (default): analyze recorded results, read ``uploads/``, and write drafts under
``proposals/`` with approval; no bash and no eval-designer skill or CLI.
``design``: may read suites, AgentSpec, requests, profiles and the dev-only
variant projection under ``.kestrel/design_view/``; may not read recorded results, raw variant
files or logs (they contain held-out variants), or other ``.kestrel/`` internals. It may propose
new files inside ``suites/``, ``profiles/``, ``preregistrations/``, each write behind a permission
card; ``bash`` is limited to a few ``kestrel`` commands. Never: approvals, locks, ratings, paid
runs.
``analysis`` (explicit): read-only, may read recorded results; no writes, no bash.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

WORKSPACE_PROMPT = (
    "Help the user understand recorded runs: traces, grades, missingness, and resource use. "
    "Scientist-attached files are under uploads/; read them by those workspace paths. "
    "Draft notes belong under proposals/ and need permission to write. Never approve, lock, "
    "or modify registered evaluation rules. Do not design or rewrite evaluations. "
    "Finish the turn with a plain assistant message."
)
DESIGN_VIEW_DIR = ".kestrel/design_view"
DENY_PREFIX = "kestrel-policy:"
READ_TOOLS = ("read", "grep", "find", "ls")
WRITE_TOOLS = ("write", "edit")
SHELL_META = set(";&|`$<>(){}*?[]!#~\"'\\\n\r")
NETWORK_BINS = {"curl", "wget", "ssh", "scp", "sftp", "nc", "ncat", "telnet", "ftp", "rsync"}
NETWORK_SUBCOMMANDS = {
    "git": {"clone", "fetch", "pull", "push", "remote"},
    "pip": {"install", "download"},
    "pip3": {"install", "download"},
    "uv": {"pip", "add", "sync", "tool"},
    "npm": {"install", "i", "add", "publish", "ci"},
    "npx": None,
    "brew": {"install", "update", "upgrade"},
}
# kestrel commands that need no card (read-only, local, deterministic)
KESTREL_FREE = {
    ("schema",),
    ("version",),
    ("workspace", "list"),
    ("designers", "list"),
    ("bench", "list"),
    ("profile", "show"),
}
# kestrel commands allowed behind a "run" permission card
KESTREL_ASK = {("variants", "propose"), ("inspect",), ("prereg", "init"), ("prereg", "check")}
SCIENTIFIC = {
    ("variants", "approve"),
    ("variants", "reject"),
    ("variants", "review"),
    ("variants", "edit"),
    ("prereg", "lock"),
    ("review", "approve"),
    ("review", "reject"),
    ("design", "approve"),
    ("design", "confirm-addendum"),
    ("config",),
}
Action = Literal["allow", "deny", "ask"]


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str = ""
    kind: str | None = None  # permission kind for "ask"
    summary: str = ""
    cost: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        d: dict[str, Any] = {"action": self.action}
        if self.reason:
            d["reason"] = self.reason
        if self.kind:
            d["kind"] = self.kind
        if self.summary:
            d["summary"] = self.summary
        if self.cost:
            d["cost"] = self.cost
        return d


def allow() -> Decision:
    return Decision("allow")


def deny(reason: str) -> Decision:
    return Decision("deny", f"{DENY_PREFIX} {reason}")


def ask(kind: str, summary: str, cost: dict[str, Any] | None = None) -> Decision:
    return Decision("ask", kind=kind, summary=summary, cost=cost)


def uses_design_view(mode: str) -> bool:
    return mode == "design"


@dataclass(frozen=True)
class Policy:
    workspace: Path
    mode: Literal["design", "analysis", "workspace", "comparison-review"] = "workspace"
    extra: dict[str, Any] = field(default_factory=dict)
    review_path: str | None = None

    @classmethod
    def for_workspace(
        cls, workspace: str | Path, mode: str, *, review_path: str | None = None
    ) -> Policy:
        if mode not in ("design", "analysis", "workspace", "comparison-review"):
            raise ValueError(f"unknown mode {mode!r}")
        return cls(Path(workspace).resolve(), mode, review_path=review_path)  # type: ignore[arg-type]

    def to_json(self) -> dict[str, Any]:
        config = {"workspace": str(self.workspace), "mode": self.mode}
        if self.review_path is not None:
            config["review_path"] = self.review_path
        return config


# ------------------------------------------------------------------ paths
def _real(p: str) -> str:
    """realpath of the deepest existing ancestor + the not-yet-existing remainder."""
    p = os.path.normpath(p)
    rest: list[str] = []
    cur = p
    while not os.path.lexists(cur) and cur != os.path.dirname(cur):
        rest.append(os.path.basename(cur))
        cur = os.path.dirname(cur)
    return os.path.join(os.path.realpath(cur), *reversed(rest))


def resolve_rel(policy: Policy, path: str | None) -> str | None:
    """Workspace-relative POSIX path of ``path`` (cwd = workspace); None if outside/invalid."""
    if path is None or path == "":
        return "."
    if path.startswith("~") or "\x00" in path:
        return None
    full = path if os.path.isabs(path) else os.path.join(str(policy.workspace), path)
    real = _real(full)
    try:
        rel = os.path.relpath(real, str(policy.workspace))
    except ValueError:
        return None
    if rel == ".." or rel.startswith(".." + os.sep):
        return None
    return rel.replace(os.sep, "/")


def _is_design_view(rel: str) -> bool:
    return rel == DESIGN_VIEW_DIR or rel.startswith(DESIGN_VIEW_DIR + "/")


def _is_variants_area(rel: str) -> bool:
    parts = rel.split("/")
    return len(parts) >= 3 and parts[0] == "suites" and parts[2] == "variants"


def _is_log(rel: str) -> bool:
    return rel.endswith(".log.jsonl")


def read_decision(policy: Policy, rel: str | None, what: str) -> Decision:
    if rel is None:
        return deny(f"{what}: path is outside the workspace")
    if rel == ".":
        return allow()
    if rel == ".kestrel" or rel.startswith(".kestrel/"):
        if _is_design_view(rel) or rel == ".kestrel":
            return allow()
        return deny(f"{what}: Kestrel internals (.kestrel/) are not readable by the assistant")
    if policy.mode == "design" and rel.split("/", 1)[0] in {"results", "runs"}:
        return deny(
            f"{what}: {rel.split('/', 1)[0]}/ is not readable while designing an evaluation "
            "(the assistant must not see results). Analysis mode is a separate session."
        )
    if policy.mode != "analysis" and (_is_variants_area(rel) or _is_log(rel)):
        return deny(
            f"{what}: raw variant files and approval logs contain held-out variants; read the "
            f"dev-only view under {DESIGN_VIEW_DIR}/<suite>/ instead"
        )
    if policy.mode == "workspace":
        parts = rel.split("/")
        if parts[0] not in (
            "suites",
            "profiles",
            "preregistrations",
            "results",
            "runs",
            "proposals",
            "uploads",
        ) or any(part.startswith(".") for part in parts):
            return deny(f"{what}: path is outside the workspace chat read scope")
    return allow()


def write_decision(
    policy: Policy, rel: str | None, tool: str, *, exists: bool | None = None
) -> Decision:
    if policy.mode == "analysis":
        return deny(f"{tool}: analysis mode is read-only")
    if rel is None:
        return deny(f"{tool}: path is outside the workspace")
    parts = rel.split("/")
    if rel == "." or len(parts) == 1:
        return deny(f"{tool}: files at the workspace root are managed by Kestrel")
    if policy.mode == "workspace":
        if parts[0] != "proposals" or any(part.startswith(".") for part in parts) or _is_log(rel):
            return deny(f"{tool}: workspace chat can only write drafts under proposals/")
        return ask("write", f"{tool.capitalize()} {rel}")
    if parts[0] not in ("suites", "profiles", "preregistrations"):
        return deny(f"{tool}: writes are limited to suites/, profiles/ and preregistrations/")
    if _is_log(rel):
        return deny(f"{tool}: approval logs are append-only records written by Kestrel itself")
    if exists is None:
        exists = (policy.workspace / rel).exists()
    if exists and (_is_variants_area(rel) or parts[0] == "preregistrations"):
        return deny(
            f"{tool}: existing approval/pre-registration files hold human decisions; propose new "
            "files (e.g. `kestrel variants propose`) and let the scientist review them"
        )
    verb = "Overwrite" if exists else "Create"
    return ask("write", f"{verb} {rel}" if tool == "write" else f"Edit {rel}")


# ------------------------------------------------------------------ bash
def _tokens(command: str) -> list[str] | None:
    if any(c in SHELL_META for c in command):
        return None
    toks = command.split()
    return toks or None


VALUE_FLAGS_READ = ("--suite", "--spec", "--profile", "--workspace")


def _path_args(tokens: list[str], nwords: int) -> list[tuple[str, str]]:
    """(value, role) for every path-like argument; role is 'write' (--out) or 'read'."""
    out: list[tuple[str, str]] = []
    i = 1 + nwords
    while i < len(tokens):
        t = tokens[i]
        if t.startswith("--"):
            flag, eq, val = t.partition("=")
            role = "write" if flag == "--out" else "read" if flag in VALUE_FLAGS_READ else None
            if role and eq:
                out.append((val, role))
            elif role and i + 1 < len(tokens):
                out.append((tokens[i + 1], role))
                i += 1
        elif not t.startswith("-") and re.search(r"[/.]", t):
            out.append((t, "read"))
        i += 1
    return out


def bash_decision(policy: Policy, command: str) -> Decision:
    if policy.mode != "design":
        return deny(f"bash is not available in {policy.mode} mode")
    toks = _tokens(command)
    if toks is None:
        return deny(
            "shell syntax (quotes, pipes, redirects, globs, substitutions, ;, &) is not allowed; "
            "use a single plain `kestrel ...` command"
        )
    head = toks[0]
    if head != "kestrel":
        sub = NETWORK_SUBCOMMANDS.get(head, "absent")
        net = (
            head in NETWORK_BINS
            or sub is None
            or (sub != "absent" and len(toks) > 1 and toks[1] in sub)
        )
        if net:
            return ask(
                "network",
                f"Run `{command}` (uses the network)",
                {"description": "Network access; no model cost", "estimate_usd": None},
            )
        return deny("in design mode bash is limited to the kestrel CLI")
    key2 = tuple(toks[1:3])
    key1 = tuple(toks[1:2])
    for sci in SCIENTIFIC:
        if key2[: len(sci)] == sci:
            return deny(
                f"`kestrel {' '.join(sci)}` records a scientific judgment and may only be done by "
                "a person in the panels or CLI, never by the assistant"
            )
    if "--allow-paid-api" in toks:
        base_ok = any(k in KESTREL_FREE | KESTREL_ASK for k in (key1, key2))
        if not base_ok:
            return deny("paid API use is not available to the assistant")
        return ask(
            "paid",
            f"Run `{command}` with paid API calls",
            {"description": "Billable API calls; cost not known in advance", "estimate_usd": None},
        )
    if "--force" in toks:
        return deny("--force would overwrite recorded work")
    free = key2 in KESTREL_FREE or key1 in KESTREL_FREE
    if key2 == ("variants", "show"):
        if "--design-view" not in toks:
            return deny(
                "`kestrel variants show` without --design-view would show held-out variants"
            )
        free = True
    asked = key2 in KESTREL_ASK or key1 in KESTREL_ASK
    if not free and not asked:
        return deny(
            f"`kestrel {' '.join(toks[1:3])}` is not available to the assistant in design mode"
        )
    nwords = 2 if (key2 in KESTREL_FREE or key2 in KESTREL_ASK) else 1
    for value, role in _path_args(toks, nwords):
        rel = resolve_rel(policy, value)
        if role == "write":
            d = write_decision(policy, rel, "kestrel --out")
        elif key2 == ("variants", "show"):  # --design-view prints dev variants only
            d = allow() if rel is not None else deny(f"argument {value}: outside the workspace")
        else:
            d = read_decision(policy, rel, f"argument {value}")
        if d.action == "deny":
            return d
    if free:
        return allow()
    return ask("run", f"Run `{command}`")


# ------------------------------------------------------------------ entry points
def decide(policy: Policy, tool: str, tool_input: dict[str, Any]) -> Decision:
    """Verdict for one tool call: allow, deny (with reason), or ask the user first."""
    if policy.mode == "comparison-review":
        path = tool_input.get("path")
        if (
            tool == "read"
            and isinstance(path, str)
            and path == policy.review_path
            and resolve_rel(policy, path) == path
        ):
            return allow()
        return deny("comparison-review can only read its selected proposal snapshot")
    if tool in READ_TOOLS:
        path = tool_input.get("path")
        d = read_decision(
            policy, resolve_rel(policy, path if isinstance(path, str) else None), tool
        )
        return d
    if tool in WRITE_TOOLS:
        path = tool_input.get("path")
        if not isinstance(path, str) or not path:
            return deny(f"{tool}: a path is required")
        return write_decision(policy, resolve_rel(policy, path), tool)
    if tool == "bash":
        cmd = tool_input.get("command")
        if not isinstance(cmd, str):
            return deny("bash: a command is required")
        return bash_decision(policy, cmd)
    return deny(f"tool {tool!r} is not available to the assistant")


_REDACT_DESIGN = re.compile(
    r"(^|[\s'\"(:/])(\.kestrel/(?!design_view)|(?:results|runs)/|variants/)"
)


def redact(policy: Policy, tool: str, text: str) -> str:
    """Drop result lines of grep/find/ls that mention paths the policy withholds (design mode)."""
    if policy.mode != "design" or tool not in ("grep", "find", "ls"):
        return text
    kept = [ln for ln in text.split("\n") if not _REDACT_DESIGN.search(ln)]
    return "\n".join(kept)
