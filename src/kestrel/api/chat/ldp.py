"""In-process LDP chat engine: Aviary tools + ``ldp.agent``, speaking ``kestrel.chat/v1``.

Needs the ``ldp`` extra (Aviary + LDP + LMI). Live ``SimpleAgent`` completions spend model tokens
and are only constructed when the server is started with ``--chat ldp --allow-chat`` plus a
per-session budget confirmation. Tests drive ``ScriptedChatAgent`` (no model).

``SimpleAgent.get_asv`` is a full completion: this engine emits ``assistant_message`` and does
not fake ``assistant_delta`` streaming.

Every tool call goes through ``policy.decide``. ``ask`` becomes a ``permission_request`` and waits
for the client. Subprocesses set ``KESTREL_AGENT_SESSION=1`` so scientific approvals are refused
in the backend. Design mode regenerates ``design_view.materialize`` before each turn; workspace
chat does not.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import inspect
import json
import os
import re
import shutil
import sys
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aviary.core import Message, Tool, ToolCall, ToolRequestMessage, ToolResponseMessage
from ldp.agent import Agent
from ldp.graph import OpResult

from kestrel.agent_session import AGENT_SESSION_ENV
from kestrel.api.chat.comparison_review import review_prompt, stage_review
from kestrel.api.chat.design_view import materialize
from kestrel.api.chat.engine import ChatEngine, EngineContext, SessionClosed
from kestrel.api.chat.pi_rpc import changed_paths, summarize_args, tree_state
from kestrel.api.chat.policy import (
    DENY_PREFIX,
    WORKSPACE_PROMPT,
    Policy,
    decide,
    redact,
    resolve_rel,
    uses_design_view,
)
from kestrel.api.chat.replay import UnknownPermission
from kestrel.api.files import atomic_write_text
from kestrel.api.protocol import Cancel, PermissionResponse, UserMessage
from kestrel.api.workspace import workspace_agents_md

MAX_TOOL_CALLS_PER_TURN = 60
TURN_TIMEOUT_S = 600.0
MAX_RESULT_CHARS = 8000
READ_LIMIT = 16 * 1024 * 1024
GREP_HIT_CAP = 200
DEFAULT_MODEL = "claude-sonnet-4-6"
TOOL_NAMES_DESIGN = ("read", "ls", "grep", "find", "write", "edit", "kestrel")
TOOL_NAMES_ANALYSIS = ("read", "ls", "grep", "find")
MODE_PROMPT = {
    "workspace": WORKSPACE_PROMPT,
    "design": (
        "Kestrel DESIGN mode. You help design an evaluation. You must not look for run results "
        "or held-out variants; they are withheld. Propose, never approve. Use only the provided "
        "tools. Finish a turn with a plain assistant message (no tool call) when you are done."
    ),
    "analysis": (
        "Kestrel ANALYSIS mode: read-only. You may read runs and reports. You cannot write, run "
        "commands, or approve anything. Finish a turn with a plain assistant message."
    ),
}


class LdpUnavailable(RuntimeError):
    pass


@dataclass
class ScriptState:
    index: int = 0


class ScriptedChatAgent(Agent[ScriptState]):
    """Fixed list of tool calls, then a text message. No model.

    ``("__message__", {text})`` emits an assistant message instead of a tool call.
    """

    def __init__(self, calls: list[tuple[str, dict[str, Any]]], name: str = "scripted"):
        self.calls = list(calls)
        self.name = name

    async def init_state(self, tools: list[Tool]) -> ScriptState:
        return ScriptState()

    async def get_asv(
        self, agent_state: ScriptState, obs: list[Message]
    ) -> tuple[OpResult[Message], ScriptState, float]:
        i = agent_state.index
        if i < len(self.calls):
            tool, kwargs = self.calls[i]
            if tool == "__message__":
                msg: Message = Message(role="assistant", content=str(kwargs.get("text", "")))
            else:
                msg = ToolRequestMessage(tool_calls=[ToolCall.from_name(tool, **kwargs)])
        else:
            msg = Message(role="assistant", content="(script exhausted)")
        return await Agent.wrap_action(msg), ScriptState(i + 1), 0.0


class NullMeter:
    def usd(self) -> float:
        return 0.0

    def tokens(self) -> int:
        return 0


class LMIMeter:  # pragma: no cover - only meaningful with live LLM calls
    """USD via ``lmi.cost_tracker.GLOBAL_COST_TRACKER``.

    The tracker is process-global: one live session at a time.
    """

    def __init__(self) -> None:
        from lmi.cost_tracker import GLOBAL_COST_TRACKER, enable_cost_tracking

        enable_cost_tracking(True)
        self._tracker = GLOBAL_COST_TRACKER
        self._start = GLOBAL_COST_TRACKER.lifetime_cost_usd
        self._tokens = 0

        async def count(response: Any) -> None:
            usage = getattr(response, "usage", None)
            self._tokens += int(getattr(usage, "total_tokens", 0) or 0)

        GLOBAL_COST_TRACKER.add_callback(count)

    def usd(self) -> float:
        return self._tracker.lifetime_cost_usd - self._start

    def tokens(self) -> int:
        return self._tokens


def make_live_agent(
    model: str, sys_prompt: str, *, temperature: float = 0.0, max_tokens: int = 4096
):  # pragma: no cover - live API
    from ldp.agent import SimpleAgent
    from lmi.config import LLMConfig, ModelSpec

    spec = ModelSpec.from_name(model, temperature=temperature, max_tokens=max_tokens)
    agent = SimpleAgent(llm_config=LLMConfig(models=[spec]), sys_prompt=sys_prompt)
    # LDP defaults to requiring a tool call, which prevents ordinary chat replies.
    agent._llm_call_op.default_tool_choice = "auto"
    return agent


def _text_of(msg: Message) -> str:
    c = msg.content
    if isinstance(c, str):
        return c
    if c is None:
        return ""
    return str(c)


def _truncate(text: str) -> str:
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[:MAX_RESULT_CHARS] + "\n…[truncated]"


def _result_summary(text: str) -> str | None:
    first = text.strip().split("\n", 1)[0]
    n = text.count("\n") + 1
    if not first:
        return f"{n} lines"
    return first[:200] + (f" ({n} lines)" if n > 1 else "")


def _args_summary(name: str, args: Any) -> str:
    a = args if isinstance(args, dict) else {}
    if name == "kestrel":
        return str(a.get("command", ""))[:200]
    return summarize_args(name, a)


def _kestrel_program() -> list[str]:
    found = shutil.which("kestrel")
    if found:
        return [found]
    return [sys.executable, "-m", "kestrel"]


def _kestrel_argv(command: str) -> list[str] | None:
    """``kestrel`` + argv, or None if the string is not a plain command."""
    raw = command.strip()
    if not raw:
        return None
    if not (raw == "kestrel" or raw.startswith("kestrel ")):
        raw = "kestrel " + raw
    toks = raw.split()
    if not toks or toks[0] != "kestrel":
        return None
    return toks


# ------------------------------------------------------------------ workspace tools


class ChatWorkspace:
    """In-process read/ls/grep/find/write/edit plus a restricted ``kestrel`` CLI."""

    def __init__(self, policy: Policy) -> None:
        self.policy = policy
        self.workspace = policy.workspace

    def _rel_path(self, path: str | None) -> str | None:
        return resolve_rel(self.policy, path)

    def _abs(self, rel: str) -> Path:
        return (self.workspace / rel).resolve()

    def _readable_files(self, rel: str) -> list[Path]:
        root = self._abs(rel)
        if root.is_file():
            return [root] if self._may_read(root) else []
        out: list[Path] = []
        if not root.is_dir():
            return out
        for p in sorted(root.rglob("*")):
            if p.is_file() and self._may_read(p):
                out.append(p)
        return out

    def _may_read(self, path: Path) -> bool:
        rel = resolve_rel(self.policy, str(path))
        return decide(self.policy, "read", {"path": rel or str(path)}).action != "deny"

    def read(self, path: str = ".", offset: int = 1, limit: int | None = None) -> str:
        """Read a UTF-8 text file in the workspace.

        Args:
            path: Workspace-relative path.
            offset: First line to read (1-based).
            limit: Maximum lines to read.
        """
        if offset < 1 or (limit is not None and limit < 1):
            return "ERROR: offset and limit must be positive"
        rel = self._rel_path(path)
        assert rel is not None
        p = self._abs(rel)
        if p.is_dir():
            return "ERROR: path is a directory; use ls"
        if not p.is_file():
            return f"ERROR: not found: {rel}"
        size = p.stat().st_size
        if size > READ_LIMIT:
            return f"ERROR: file is larger than {READ_LIMIT} bytes"
        try:
            text = p.read_text(encoding="utf-8")
            if offset != 1 or limit is not None:
                start = offset - 1
                stop = None if limit is None else start + limit
                text = "".join(text.splitlines(keepends=True)[start:stop])
            return _truncate(text)
        except UnicodeDecodeError:
            return "ERROR: file is not UTF-8 text"

    def ls(self, path: str = ".") -> str:
        """List a directory (names only).

        Args:
            path: Workspace-relative directory (default: workspace root).
        """
        rel = self._rel_path(path) or "."
        p = self._abs(rel)
        if p.is_file():
            return rel
        if not p.is_dir():
            return f"ERROR: not found: {rel}"
        names: list[str] = []
        for child in sorted(p.iterdir()):
            if child.name.startswith(".") and child.name not in (".kestrel",):
                continue
            label = child.name + ("/" if child.is_dir() else "")
            names.append(label)
        return redact(self.policy, "ls", "\n".join(names))

    def grep(self, pattern: str, path: str = ".") -> str:
        """Search file contents for a Python regular expression.

        Args:
            pattern: Regular expression.
            path: File or directory to search (default: workspace root).
        """
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return f"ERROR: invalid pattern: {exc}"
        rel = self._rel_path(path) or "."
        hits: list[str] = []
        for f in self._readable_files(rel):
            try:
                text = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            frel = resolve_rel(self.policy, str(f)) or f.name
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{frel}:{i}:{line}")
                    if len(hits) >= GREP_HIT_CAP:
                        return redact(self.policy, "grep", _truncate("\n".join(hits)))
        return redact(self.policy, "grep", _truncate("\n".join(hits)))

    def find(self, path: str = ".", pattern: str = "*") -> str:
        """List files under a path whose relative name matches a glob.

        Args:
            path: File or directory to search.
            pattern: Glob matched against the workspace-relative path (default: *).
        """
        rel = self._rel_path(path) or "."
        pat = pattern or "*"
        lines: list[str] = []
        for f in self._readable_files(rel):
            frel = resolve_rel(self.policy, str(f)) or f.name
            if fnmatch.fnmatch(frel, pat) or fnmatch.fnmatch(Path(frel).name, pat):
                lines.append(frel)
                if len(lines) >= GREP_HIT_CAP:
                    break
        return redact(self.policy, "find", _truncate("\n".join(lines)))

    def write(self, path: str, content: str) -> str:
        """Create or overwrite a UTF-8 text file (after a permission card).

        Args:
            path: Workspace-relative path.
            content: Full file contents.
        """
        rel = self._rel_path(path)
        assert rel is not None
        atomic_write_text(self._abs(rel), content)
        return f"wrote {rel} ({len(content)} bytes)"

    def edit(self, path: str, old_string: str, new_string: str) -> str:
        """Replace exactly one occurrence of old_string with new_string.

        Args:
            path: Workspace-relative path.
            old_string: Text that must appear once.
            new_string: Replacement.
        """
        rel = self._rel_path(path)
        assert rel is not None
        p = self._abs(rel)
        if not p.is_file():
            return f"ERROR: not found: {rel}"
        text = p.read_text(encoding="utf-8")
        n = text.count(old_string)
        if n == 0:
            return "ERROR: old_string not found"
        if n > 1:
            return f"ERROR: old_string found {n} times; it must be unique"
        atomic_write_text(p, text.replace(old_string, new_string, 1))
        return f"edited {rel}"

    def kestrel(self, command: str) -> str:
        """Run one plain kestrel CLI command in the workspace (no shell syntax).

        Args:
            command: Arguments after `kestrel`, or a full `kestrel ...` line.
        """
        return self._run_kestrel(command)

    def _run_kestrel(self, command: str) -> str:
        argv = _kestrel_argv(command)
        if argv is None:
            return "ERROR: expected a plain kestrel command"
        env = {**os.environ, AGENT_SESSION_ENV: "1"}
        import subprocess

        try:
            proc = subprocess.run(
                [*_kestrel_program(), *argv[1:]],
                cwd=str(self.workspace),
                env=env,
                capture_output=True,
                text=True,
                timeout=TURN_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "ERROR: kestrel command timed out"
        out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        if proc.returncode:
            return _truncate(f"ERROR: kestrel exited {proc.returncode}\n{out.strip()}")
        return _truncate(out.strip() or "(no output)")


# ------------------------------------------------------------------ engine


class _Turn:
    def __init__(self, turn_id: str, before: dict[str, tuple[int, int]]) -> None:
        self.id = turn_id
        self.before = before
        self.tool_calls = 0
        self.cancelled = False
        self.errored = False
        self.capped = False
        self.perm_n = 0
        self.watchdog: asyncio.Task[None] | None = None


class LdpChatEngine(ChatEngine):
    name = "ldp"
    live = True

    def __init__(
        self,
        agent: Agent[Any] | None = None,
        *,
        meter: Any | None = None,
        model: str | None = None,
        live: bool | None = None,
        max_tool_calls_per_turn: int = MAX_TOOL_CALLS_PER_TURN,
        turn_timeout_s: float = TURN_TIMEOUT_S,
    ) -> None:
        self._given_agent = agent
        self._agent: Agent[Any] | None = agent
        self._meter = meter
        self._model = model or os.environ.get("KESTREL_CHAT_MODEL") or DEFAULT_MODEL
        self.live = bool(agent is None) if live is None else live
        self.max_tool_calls = max_tool_calls_per_turn
        self.turn_timeout_s = turn_timeout_s
        self._ctx: EngineContext | None = None
        self._policy: Policy | None = None
        self._ws_tools: ChatWorkspace | None = None
        self._tools: list[Tool] = []
        self._agent_state: Any = None
        self._pending_responses: list[Message] = []
        self._turn: _Turn | None = None
        self._turn_n = 0
        self._task: asyncio.Task[None] | None = None
        self._waiters: dict[str, asyncio.Future[str]] = {}
        self._closing = False
        self._dead = False

    async def start(self, ctx: EngineContext) -> None:
        self._ctx = ctx
        ws = ctx.workspace.resolve()
        review_path = (
            await asyncio.to_thread(stage_review, ctx) if ctx.mode == "comparison-review" else None
        )
        self._policy = Policy.for_workspace(ws, ctx.mode, review_path=review_path)
        if not review_path and not (ws / "AGENTS.md").exists():
            atomic_write_text(ws / "AGENTS.md", workspace_agents_md())
        if uses_design_view(ctx.mode):
            await asyncio.to_thread(materialize, ws)
        self._ws_tools = ChatWorkspace(self._policy)
        names = {
            "analysis": TOOL_NAMES_ANALYSIS,
            "design": TOOL_NAMES_DESIGN,
            "workspace": (*TOOL_NAMES_ANALYSIS, "write", "edit"),
            "comparison-review": ("read",),
        }[ctx.mode]
        bound = {
            "read": self._ws_tools.read,
            "ls": self._ws_tools.ls,
            "grep": self._ws_tools.grep,
            "find": self._ws_tools.find,
            "write": self._ws_tools.write,
            "edit": self._ws_tools.edit,
            "kestrel": self._ws_tools.kestrel,
        }
        self._tools = [Tool.from_function(bound[n]) for n in names]
        if self._agent is None:
            if not self.live:
                raise LdpUnavailable("scripted LDP chat needs an agent")
            if review_path:
                prompt = review_prompt(review_path)
            else:
                agents_md = (ws / "AGENTS.md").read_text(encoding="utf-8")
                prompt = MODE_PROMPT[ctx.mode] + "\n\n" + agents_md
            self._agent = make_live_agent(self._model, prompt)
            self._meter = self._meter or LMIMeter()
        else:
            self._meter = self._meter or NullMeter()
        self._agent_state = await self._agent.init_state(self._tools)

    async def handle(self, msg: UserMessage | PermissionResponse | Cancel) -> None:
        ctx = self._ctx
        assert ctx is not None
        if self._dead:
            raise SessionClosed("the LDP chat session has ended")
        if isinstance(msg, UserMessage):
            self._turn_n += 1
            tid = f"t{self._turn_n}"
            before = await asyncio.to_thread(tree_state, ctx.workspace)
            if uses_design_view(ctx.mode):
                await asyncio.to_thread(materialize, ctx.workspace)
            t = _Turn(tid, before)
            self._turn = t
            self._task = asyncio.create_task(self._run_turn(t, msg.text))
        elif isinstance(msg, PermissionResponse):
            fut = self._waiters.get(msg.id)
            if fut is None or fut.done():
                raise UnknownPermission(f"no pending permission request {msg.id!r}")
            fut.set_result(msg.decision)
        else:
            t = self._turn
            if t is not None:
                t.cancelled = True
            for fut in self._waiters.values():
                if not fut.done():
                    fut.set_result("cancelled")
            if self._task is not None and not self._task.done():
                self._task.cancel()

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._dead = True
        t = self._turn
        if t is not None:
            t.cancelled = True
        for fut in self._waiters.values():
            if not fut.done():
                fut.cancel()
        current = asyncio.current_task()
        if self._task is not None and not self._task.done() and self._task is not current:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if t is not None and t.watchdog is not None and t.watchdog is not current:
            t.watchdog.cancel()

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        return asyncio.create_task(coro)

    async def _run_turn(self, t: _Turn, text: str) -> None:
        ctx = self._ctx
        assert ctx is not None and self._agent is not None
        await ctx.emit({"type": "user_message", "turn_id": t.id, "text": text})
        t.watchdog = self._spawn(self._watchdog(t))
        reason = "complete"
        try:
            obs: list[Message] = [*self._pending_responses, Message(content=text)]
            while not t.cancelled and not t.capped and not self._dead:
                action, self._agent_state, _ = await self._agent.get_asv(self._agent_state, obs)
                self._pending_responses = []
                msg = action.value if isinstance(action, OpResult) else action
                calls = list(msg.tool_calls) if isinstance(msg, ToolRequestMessage) else []
                # A returned action is already in the agent state. Every call needs a
                # result, even if this turn stops before or during its execution.
                self._pending_responses = [
                    ToolResponseMessage.from_call(
                        tc, content="ERROR: tool call interrupted; outcome unknown"
                    )
                    for tc in calls
                ]
                if t.cancelled:
                    reason = "cancelled"
                    break
                if not calls:
                    await self._emit_action_text(t, msg, empty_ok=True)
                    reason = "session_cap" if self._cost_hit(ctx) else "complete"
                    break
                if t.tool_calls + len(calls) > self.max_tool_calls:
                    t.capped = True
                    reason = "turn_cap"
                    break
                for i, tc in enumerate(calls):
                    out = await self._exec_tool(t, tc)
                    self._pending_responses[i] = ToolResponseMessage.from_call(tc, content=out)
                    if t.cancelled or self._dead:
                        break
                obs = list(self._pending_responses)
                if t.cancelled:
                    reason = "cancelled"
                    break
                if t.capped:
                    reason = "turn_cap"
                    break
                if self._cost_hit(ctx):
                    reason = "session_cap"
                    break
            if t.cancelled:
                reason = "cancelled"
            elif t.capped and reason == "complete":
                reason = "turn_cap"
        except asyncio.CancelledError:
            reason = "cancelled"
        except Exception as exc:
            t.errored = True
            reason = "error"
            await ctx.emit(
                {
                    "type": "error",
                    "turn_id": t.id,
                    "code": "engine_error",
                    "message": f"{type(exc).__name__}: {exc}"[:500],
                    "recoverable": False,
                }
            )
        finally:
            await self._end_turn(t, reason)

    async def _emit_action_text(self, t: _Turn, msg: Message, *, empty_ok: bool = False) -> None:
        ctx = self._ctx
        assert ctx is not None
        text = _text_of(msg)
        if not text.strip():
            if not empty_ok:
                return
            text = "(no response)"
        await ctx.emit(
            {
                "type": "assistant_message",
                "turn_id": t.id,
                "message_id": f"{t.id}-m1",
                "text": text,
            }
        )

    def _cost_hit(self, ctx: EngineContext) -> bool:
        meter = self._meter or NullMeter()
        return float(meter.usd()) >= ctx.limits.max_cost_usd

    async def _exec_tool(self, t: _Turn, tc: ToolCall) -> str:
        ctx = self._ctx
        assert ctx is not None and self._policy is not None and self._ws_tools is not None
        name = tc.function.name
        args = tc.function.arguments
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"__unparsed__": args}
        if not isinstance(args, dict):
            args = {}
        t.tool_calls += 1
        tid = str(getattr(tc, "id", None) or f"{t.id}-c{t.tool_calls}")
        await ctx.emit(
            {
                "type": "tool_call",
                "turn_id": t.id,
                "id": tid,
                "name": name,
                "args_summary": _args_summary(name, args),
                "state": "running",
                "result_summary": None,
            }
        )
        allowed = {tl.info.name for tl in self._tools}
        if name not in allowed:
            verdict = decide(self._policy, name, args)
            out = verdict.reason or f"{DENY_PREFIX} tool {name!r} is not available"
            await self._emit_tool(t, tid, name, args, "denied", out)
            return out
        policy_args = dict(args)
        if name == "kestrel":
            cmd = args.get("command")
            if not isinstance(cmd, str):
                out = f"{DENY_PREFIX} kestrel: a command is required"
                await self._emit_tool(t, tid, name, args, "denied", out)
                return out
            argv = _kestrel_argv(cmd)
            policy_args = {"command": " ".join(argv) if argv else cmd}
            verdict = decide(self._policy, "bash", policy_args)
        else:
            verdict = decide(self._policy, name, policy_args)
        if verdict.action == "deny":
            out = verdict.reason or f"{DENY_PREFIX} denied"
            await self._emit_tool(t, tid, name, args, "denied", out)
            return out
        if verdict.action == "ask":
            decision = await self._ask(t, verdict.kind or "run", verdict.summary, verdict.cost)
            if decision != "allow":
                out = f"{DENY_PREFIX} the scientist denied this action"
                await self._emit_tool(t, tid, name, args, "denied", out)
                return out
        try:
            if name == "kestrel":
                out = await asyncio.to_thread(self._ws_tools.kestrel, str(args.get("command")))
            else:
                fn = getattr(self._ws_tools, name)
                kwargs = _bound_kwargs(fn, args)
                out = await asyncio.to_thread(fn, **kwargs)
        except TypeError as exc:
            out = f"ERROR: bad arguments for {name}: {exc}"
        except Exception as exc:  # tool failures are data for the agent
            out = f"ERROR: {type(exc).__name__}: {exc}"
        state = "error" if out.startswith("ERROR") else "done"
        await self._emit_tool(t, tid, name, args, state, out)
        return out

    async def _emit_tool(
        self, t: _Turn, tid: str, name: str, args: dict[str, Any], state: str, out: str
    ) -> None:
        ctx = self._ctx
        assert ctx is not None
        summary = _result_summary(out)
        if state == "denied" and summary and summary.startswith(DENY_PREFIX):
            summary = summary[len(DENY_PREFIX) :].strip()
        await ctx.emit(
            {
                "type": "tool_call",
                "turn_id": t.id,
                "id": tid,
                "name": name,
                "args_summary": _args_summary(name, args),
                "state": state,
                "result_summary": summary,
            }
        )

    async def _ask(self, t: _Turn, kind: str, summary: str, cost: dict[str, Any] | None) -> str:
        ctx = self._ctx
        assert ctx is not None
        t.perm_n += 1
        pid = f"{t.id}-p{t.perm_n}"
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._waiters[pid] = fut
        payload: dict[str, Any] = {
            "type": "permission_request",
            "turn_id": t.id,
            "id": pid,
            "kind": kind,
            "summary": summary[:500],
            "cost": cost,
        }
        await ctx.emit(payload)
        try:
            return await asyncio.wait_for(fut, TURN_TIMEOUT_S)
        except TimeoutError:
            return "deny"
        except asyncio.CancelledError:
            return "cancelled"
        finally:
            self._waiters.pop(pid, None)

    async def _end_turn(self, t: _Turn, reason: str) -> None:
        ctx = self._ctx
        assert ctx is not None
        if self._turn is not t:
            return
        self._turn = None
        if t.watchdog:
            t.watchdog.cancel()
        for pid in list(self._waiters):
            fut = self._waiters.pop(pid)
            if not fut.done():
                fut.cancel()
        paths = changed_paths(t.before, await asyncio.to_thread(tree_state, ctx.workspace))
        if paths:
            await ctx.emit({"type": "files_touched", "turn_id": t.id, "paths": paths})
        if reason == "session_cap":
            cost = float((self._meter or NullMeter()).usd())
            await ctx.emit(
                {
                    "type": "error",
                    "turn_id": t.id,
                    "code": "session_cap",
                    "message": (
                        f"session cost cap reached (${cost:.2f} of "
                        f"${ctx.limits.max_cost_usd:.2f}); start a new conversation to continue"
                    ),
                    "recoverable": False,
                }
            )
        await ctx.emit({"type": "turn_end", "turn_id": t.id, "reason": reason})
        if reason == "session_cap":
            await self.close()

    async def _watchdog(self, t: _Turn) -> None:
        await asyncio.sleep(self.turn_timeout_s)
        if self._turn is t:
            t.capped = True
            for fut in self._waiters.values():
                if not fut.done():
                    fut.set_result("cancelled")
            if self._task is not None and not self._task.done():
                self._task.cancel()


def _bound_kwargs(fn: Any, args: dict[str, Any]) -> dict[str, Any]:
    params = inspect.signature(fn).parameters
    return {k: v for k, v in args.items() if k in params}


__all__ = [
    "LMIMeter",
    "LdpChatEngine",
    "LdpUnavailable",
    "NullMeter",
    "ScriptedChatAgent",
    "make_live_agent",
]
