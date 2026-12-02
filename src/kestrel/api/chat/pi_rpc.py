"""Pi RPC engine: drives the user's own ``pi --mode rpc`` and translates it to ``kestrel.chat/v1``.

LIVE USE SPENDS MODEL TOKENS through the user's Pi configuration. It is never started by the
tests (they use a fake Pi emitting recorded JSONL) and the server only constructs it with
``--chat pi --allow-chat`` plus a per-session budget confirmation (see ``manager.py``).

What the engine does
- spawns ``pi --mode rpc`` in the workspace with: extension/MCP/skill/theme/prompt discovery off,
  our containment extension (``pi_assets/extensions``) and Kestrel skill loaded explicitly, a tool
  allowlist per mode, ``--offline``, sessions stored under ``<workspace>/.kestrel/chat/``;
- sets ``KESTREL_AGENT_SESSION=1`` so the backend refuses scientific approvals from that process;
- translates Pi events (message/tool/agent_settled) and the extension's confirm dialogs into
  ``assistant_delta``/``assistant_message``/``tool_call``/``permission_request``/``files_touched``/
  ``error``/``turn_end``; computes ``files_touched`` by diffing the workspace around each turn;
- enforces turn caps (tool calls per turn, wall-clock per turn) and a session cost cap read from
  ``get_session_stats`` after each turn;
- re-checks every tool event against ``policy.decide`` (detective layer): a call the extension
  should have vetoed ends the session with a ``containment_violation`` error.

Containment is a seatbelt, not a sandbox: Pi and its extensions run with the user's permissions.
See Pi's ``security.md``/``containerization.md``; use a container for real data.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
from collections.abc import Coroutine, Sequence
from pathlib import Path
from typing import Any

from kestrel.api.chat.comparison_review import review_prompt, stage_review
from kestrel.api.chat.design_view import materialize
from kestrel.api.chat.engine import ChatEngine, EngineContext, SessionClosed
from kestrel.api.chat.policy import (
    DENY_PREFIX,
    WORKSPACE_PROMPT,
    Policy,
    decide,
    uses_design_view,
)
from kestrel.api.chat.replay import UnknownPermission
from kestrel.api.files import atomic_write_text
from kestrel.api.protocol import Cancel, PermissionResponse, UserMessage
from kestrel.api.workspace import workspace_agents_md

ASSETS = Path(__file__).parent / "pi_assets"
TOOLS = {
    "design": "read,grep,find,ls,write,edit,bash",
    "analysis": "read,grep,find,ls",  # analysis is read-only: no write, edit, or bash tool at all
    "workspace": "read,grep,find,ls,write,edit",
    "comparison-review": "read",
}
MODE_PROMPT = {
    "workspace": WORKSPACE_PROMPT,
    "design": (
        "Kestrel DESIGN mode. You are helping design an evaluation. You must not look for run "
        "results or held-out variants; they are withheld from you. Propose, never approve."
    ),
    "analysis": (
        "Kestrel ANALYSIS mode: read-only. You may read runs and reports to help the scientist "
        "interpret results. You cannot write, run commands, or approve anything."
    ),
}
MAX_TOOL_CALLS_PER_TURN = 60
TURN_TIMEOUT_S = 600.0
READ_LIMIT = 16 * 1024 * 1024


class PiNotFound(RuntimeError):
    pass


def summarize_args(tool: str, args: Any) -> str:
    a = args if isinstance(args, dict) else {}
    if tool in ("read", "write", "edit", "ls", "find") and isinstance(a.get("path"), str):
        s = a["path"]
        if tool == "find" and a.get("pattern"):
            s = f"{a['pattern']} in {s}"
        return s[:200]
    if tool == "grep":
        return f"{a.get('pattern', '')} in {a.get('path') or '.'}"[:200]
    if tool == "bash":
        return str(a.get("command", ""))[:200]
    return json.dumps(args, default=str)[:200]


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def summarize_result(result: Any) -> str | None:
    text = text_of(result.get("content")) if isinstance(result, dict) else ""
    if not text:
        return None
    first = text.strip().split("\n", 1)[0]
    n = text.count("\n") + 1
    return (first[:200] + (f" ({n} lines)" if n > 1 else "")) if first else f"{n} lines"


def tree_state(ws: Path) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for top in ("suites", "profiles", "preregistrations", "proposals"):
        d = ws / top
        if not d.is_dir():
            continue
        for p in d.rglob("*"):
            rel = p.relative_to(ws)
            if p.is_file() and not any(
                part.startswith(".") or part == "__pycache__" for part in rel.parts
            ):
                st = p.stat()
                out[rel.as_posix()] = (st.st_mtime_ns, st.st_size)
    return out


def changed_paths(
    before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]
) -> list[str]:
    return sorted(
        {p for p in after if before.get(p) != after[p]} | {p for p in before if p not in after}
    )


class _Turn:
    def __init__(self, turn_id: str, before: dict[str, tuple[int, int]]) -> None:
        self.id = turn_id
        self.before = before
        self.tool_calls = 0
        self.cancelled = False
        self.errored = False
        self.capped = False
        self.msg_n = 0
        self.msg_id: str | None = None
        self.watchdog: asyncio.Task[None] | None = None


class PiRpcEngine(ChatEngine):
    name = "pi"
    live = True

    def __init__(
        self,
        pi_command: Sequence[str] | None = None,
        *,
        max_tool_calls_per_turn: int = MAX_TOOL_CALLS_PER_TURN,
        turn_timeout_s: float = TURN_TIMEOUT_S,
        extra_args: Sequence[str] = (),
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self._cmd = list(pi_command) if pi_command else None
        self.max_tool_calls = max_tool_calls_per_turn
        self.turn_timeout_s = turn_timeout_s
        self.extra_args = list(extra_args)
        self.extra_env = dict(extra_env or {})
        self.argv: list[str] = []
        self._ctx: EngineContext | None = None
        self._policy: Policy | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._turn: _Turn | None = None
        self._turn_n = 0
        self._pending: dict[str, str] = {}  # permission id -> client request id (same)
        self._cmds: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._cmd_n = 0
        self._stderr: list[str] = []
        self._closing = False
        self._dead = False
        self._cost = 0.0

    # ------------------------------------------------------------------ start
    def _locate(self) -> list[str]:
        if self._cmd:
            return list(self._cmd)
        env = os.environ.get("KESTREL_PI_BIN")
        found = env or shutil.which("pi")
        if not found:
            raise PiNotFound(
                "the `pi` command was not found. Install Pi "
                "(npm i -g @earendil-works/pi-coding-agent) and configure a model there, "
                "or set KESTREL_PI_BIN."
            )
        return [found]

    def build_argv(
        self, ctx: EngineContext, policy_file: Path, *, review_path: str | None = None
    ) -> list[str]:
        sessions = ctx.workspace / ".kestrel" / "chat" / "pi-sessions"
        prompt = review_prompt(review_path) if review_path else MODE_PROMPT[ctx.mode]
        return [
            *self._locate(),
            "--mode",
            "rpc",
            "--offline",
            "--session-dir",
            str(sessions),
            "--name",
            f"kestrel-{ctx.session_id}",
            "--no-extensions",
            "--no-mcp",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            *(["--no-context-files"] if review_path else []),
            *(["--skill", str(ASSETS / "skills" / "kestrel")] if ctx.mode == "design" else []),
            "-e",
            str(ASSETS / "extensions" / "kestrel-policy.mjs"),
            "--tools",
            TOOLS[ctx.mode],
            "--append-system-prompt",
            prompt,
            *self.extra_args,
        ]

    async def start(self, ctx: EngineContext) -> None:
        self._ctx = ctx
        ws = ctx.workspace.resolve()
        review_path = (
            await asyncio.to_thread(stage_review, ctx) if ctx.mode == "comparison-review" else None
        )
        self._policy = Policy.for_workspace(ws, ctx.mode, review_path=review_path)
        chat_dir = ws / ".kestrel" / "chat"
        chat_dir.mkdir(parents=True, exist_ok=True)
        policy_file = chat_dir / f"policy-{ctx.session_id}.json"
        atomic_write_text(
            policy_file,
            json.dumps({**self._policy.to_json(), "ask_timeout_ms": 600000}, indent=2),
        )
        if not review_path and not (ws / "AGENTS.md").exists():
            atomic_write_text(ws / "AGENTS.md", workspace_agents_md())
        if uses_design_view(ctx.mode):
            await asyncio.to_thread(materialize, ws)
        self.argv = self.build_argv(ctx, policy_file, review_path=review_path)
        env = {
            **os.environ,
            "KESTREL_AGENT_SESSION": "1",  # backend refuses scientific approvals from this process
            "KESTREL_CHAT_POLICY": str(policy_file),
            **self.extra_env,
        }
        self._proc = await asyncio.create_subprocess_exec(
            *self.argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(ws),
            env=env,
            start_new_session=True,
            limit=READ_LIMIT,
        )
        self._tasks = [
            asyncio.create_task(self._read_stdout()),
            asyncio.create_task(self._drain_stderr()),
        ]

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        self._tasks.append(task)

    # ------------------------------------------------------------------ io
    async def _send(self, record: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or self._dead:
            raise SessionClosed("pi process is not running")
        proc.stdin.write(json.dumps(record).encode("utf-8") + b"\n")
        await proc.stdin.drain()

    async def _command(self, record: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
        self._cmd_n += 1
        cid = f"k{self._cmd_n}"
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._cmds[cid] = fut
        try:
            await self._send({**record, "id": cid})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._cmds.pop(cid, None)

    async def _drain_stderr(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stderr is not None
        while line := await proc.stderr.readline():
            self._stderr.append(line.decode("utf-8", "replace").rstrip()[:300])
            del self._stderr[:-20]

    async def _read_stdout(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            while line := await proc.stdout.readline():
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue  # stdout is protocol-only; ignore stray text
                if isinstance(rec, dict):
                    await self._on_record(rec)
        except Exception as exc:  # a translation bug must not look like a silent hang
            await self._fail("translation_error", f"{type(exc).__name__}: {exc}"[:300])
        await self._on_exit()

    async def _on_exit(self) -> None:
        self._dead = True
        for fut in self._cmds.values():
            if not fut.done():
                fut.set_exception(SessionClosed("pi exited"))
        if self._closing:
            return
        code = await self._proc.wait() if self._proc else None
        tail = " | ".join(self._stderr[-3:])
        await self._fail(
            "engine_exited",
            f"the Pi process exited unexpectedly (code {code}). {tail}".strip()[:500],
        )

    async def _fail(self, code: str, message: str, *, reason: str = "error") -> None:
        ctx = self._ctx
        assert ctx is not None
        self._dead = True  # refuse further work before the turn_end is visible
        t = self._turn
        await ctx.emit(
            {
                "type": "error",
                "turn_id": t.id if t else None,
                "code": code,
                "message": message,
                "recoverable": False,
            }
        )
        if t is not None:
            await self._end_turn(t, reason)

    # ------------------------------------------------------------------ Pi -> kestrel.chat/v1
    async def _on_record(self, rec: dict[str, Any]) -> None:
        ctx = self._ctx
        assert ctx is not None
        kind = rec.get("type")
        if kind == "response":
            fut = self._cmds.get(str(rec.get("id")))
            if fut and not fut.done():
                fut.set_result(rec)
            return
        t = self._turn
        if kind == "extension_ui_request":
            await self._on_ui_request(rec)
        elif kind == "extension_error":
            await ctx.emit(
                {
                    "type": "error",
                    "turn_id": t.id if t else None,
                    "code": "extension_error",
                    "message": str(rec.get("error", ""))[:300],
                    "recoverable": True,
                }
            )
        elif t is None:
            return
        elif kind == "message_start":
            if (rec.get("message") or {}).get("role") == "assistant":
                t.msg_n += 1
                t.msg_id = f"{t.id}-m{t.msg_n}"
        elif kind == "message_update" and t.msg_id:
            ev = rec.get("assistantMessageEvent") or {}
            if ev.get("type") == "text_delta" and ev.get("delta"):
                await ctx.emit(
                    {
                        "type": "assistant_delta",
                        "turn_id": t.id,
                        "message_id": t.msg_id,
                        "text": str(ev["delta"]),
                    }
                )
        elif kind == "message_end":
            await self._on_message_end(t, rec.get("message") or {})
        elif kind == "tool_execution_start":
            await self._on_tool_start(t, rec)
        elif kind == "tool_execution_end":
            await self._on_tool_end(t, rec)
        elif kind == "agent_settled":
            # Finish the turn on another task: `_end_turn` may `get_session_stats`, and
            # awaiting that on this reader deadlocks (the reply cannot be read).
            self._spawn(self._on_settled(t, bool(rec.get("aborted"))))

    async def _on_message_end(self, t: _Turn, msg: dict[str, Any]) -> None:
        ctx = self._ctx
        assert ctx is not None
        if msg.get("role") != "assistant":
            return
        text = text_of(msg.get("content"))
        if text and t.msg_id:
            await ctx.emit(
                {
                    "type": "assistant_message",
                    "turn_id": t.id,
                    "message_id": t.msg_id,
                    "text": text,
                }
            )
        if msg.get("stopReason") == "error":
            t.errored = True
            await ctx.emit(
                {
                    "type": "error",
                    "turn_id": t.id,
                    "code": "model_error",
                    "message": str(msg.get("errorMessage") or "the model returned an error")[:500],
                    "recoverable": True,
                }
            )
        elif msg.get("stopReason") == "aborted":
            t.cancelled = True

    async def _on_tool_start(self, t: _Turn, rec: dict[str, Any]) -> None:
        ctx = self._ctx
        assert ctx is not None and self._policy is not None
        name = str(rec.get("toolName", "?"))
        args = rec.get("args")
        t.tool_calls += 1
        await ctx.emit(
            {
                "type": "tool_call",
                "turn_id": t.id,
                "id": str(rec.get("toolCallId")),
                "name": name,
                "args_summary": summarize_args(name, args),
                "state": "running",
                "result_summary": None,
            }
        )
        # Detective layer: the extension must have vetoed anything the policy denies. If a denied
        # call is nevertheless running, containment failed: stop everything.
        verdict = decide(self._policy, name, args if isinstance(args, dict) else {})
        if verdict.action == "deny":
            await self._fail(
                "containment_violation",
                f"a tool call the policy denies reached execution ({name}); the session was "
                "stopped. The policy extension may not have loaded.",
            )
            await self.close()
            return
        if t.tool_calls > self.max_tool_calls and not t.capped:
            t.capped = True
            with contextlib.suppress(SessionClosed):
                await self._send({"type": "abort"})

    async def _on_tool_end(self, t: _Turn, rec: dict[str, Any]) -> None:
        ctx = self._ctx
        assert ctx is not None
        result = rec.get("result")
        summary = summarize_result(result)
        if rec.get("isError"):
            denied = bool(summary and summary.startswith(DENY_PREFIX))
            state = "denied" if denied else "error"
            if denied and summary:
                summary = summary[len(DENY_PREFIX) :].strip()
        else:
            state = "done"
        await ctx.emit(
            {
                "type": "tool_call",
                "turn_id": t.id,
                "id": str(rec.get("toolCallId")),
                "name": str(rec.get("toolName", "?")),
                "args_summary": summarize_args(str(rec.get("toolName")), rec.get("args")),
                "state": state,
                "result_summary": summary,
            }
        )

    async def _on_ui_request(self, rec: dict[str, Any]) -> None:
        ctx = self._ctx
        assert ctx is not None
        rid = str(rec.get("id"))
        method = rec.get("method")
        if method not in ("select", "confirm", "input", "editor"):
            return  # notify/setStatus/... are fire-and-forget
        payload: dict[str, Any] | None = None
        if method == "select":
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                body = json.loads(str(rec.get("title")))
                if isinstance(body, dict) and isinstance(body.get("kestrel_permission"), dict):
                    payload = body["kestrel_permission"]
        t = self._turn
        if (
            payload is None
            or t is None
            or payload.get("kind") not in ("write", "run", "network", "paid")
        ):
            # a dialog we did not create: never auto-allow
            await self._send({"type": "extension_ui_response", "id": rid, "cancelled": True})
            return
        self._pending[rid] = rid
        await ctx.emit(
            {
                "type": "permission_request",
                "turn_id": t.id,
                "id": rid,
                "kind": payload["kind"],
                "summary": str(payload.get("summary", ""))[:500],
                "cost": payload.get("cost"),
            }
        )

    async def _on_settled(self, t: _Turn, aborted: bool) -> None:
        ctx = self._ctx
        assert ctx is not None
        reason = "complete"
        if t.cancelled or aborted:
            reason = "cancelled"
        if t.capped:
            reason = "turn_cap"
        if t.errored and reason == "complete":
            reason = "error"
        await self._end_turn(t, reason)

    async def _end_turn(self, t: _Turn, reason: str) -> None:
        ctx = self._ctx
        assert ctx is not None
        if self._turn is not t:
            return
        self._turn = None
        if t.watchdog:
            t.watchdog.cancel()
        for rid in list(self._pending):
            self._pending.pop(rid, None)
        paths = changed_paths(t.before, await asyncio.to_thread(tree_state, ctx.workspace))
        if paths:
            await ctx.emit({"type": "files_touched", "turn_id": t.id, "paths": paths})
        cost_hit = False
        if not self._dead and reason != "error":
            with contextlib.suppress(Exception):
                stats = await self._command({"type": "get_session_stats"}, timeout=5.0)
                cost = (stats.get("data") or {}).get("cost")
                if isinstance(cost, int | float):
                    self._cost = float(cost)
                    cost_hit = self._cost >= ctx.limits.max_cost_usd
        if cost_hit:
            await ctx.emit(
                {
                    "type": "error",
                    "turn_id": t.id,
                    "code": "session_cap",
                    "message": f"session cost cap reached (${self._cost:.2f} of "
                    f"${ctx.limits.max_cost_usd:.2f}); start a new conversation to continue",
                    "recoverable": False,
                }
            )
            await ctx.emit({"type": "turn_end", "turn_id": t.id, "reason": "session_cap"})
            await self.close()
            return
        await ctx.emit({"type": "turn_end", "turn_id": t.id, "reason": reason})

    async def _watchdog(self, t: _Turn) -> None:
        await asyncio.sleep(self.turn_timeout_s)
        if self._turn is t:
            t.capped = True
            with contextlib.suppress(SessionClosed):
                await self._send({"type": "abort"})

    # ------------------------------------------------------------------ client -> Pi
    async def handle(self, msg: UserMessage | PermissionResponse | Cancel) -> None:
        ctx = self._ctx
        assert ctx is not None
        if self._dead:
            raise SessionClosed("the Pi process has ended")
        if isinstance(msg, UserMessage):
            self._turn_n += 1
            tid = f"t{self._turn_n}"
            before = await asyncio.to_thread(tree_state, ctx.workspace)
            if uses_design_view(ctx.mode):
                await asyncio.to_thread(materialize, ctx.workspace)
            t = _Turn(tid, before)
            self._turn = t
            await ctx.emit({"type": "user_message", "turn_id": tid, "text": msg.text})
            t.watchdog = asyncio.create_task(self._watchdog(t))
            try:
                resp = await self._command({"type": "prompt", "message": msg.text}, timeout=30.0)
            except (TimeoutError, SessionClosed) as exc:
                await self._fail("prompt_failed", f"Pi did not accept the prompt: {exc}")
                return
            if not resp.get("success"):
                await self._fail("prompt_rejected", str(resp.get("error", "prompt rejected"))[:300])
            elif (resp.get("data") or {}).get("disposition") == "handled":
                # an extension/command consumed it: no run will start, so no agent_settled
                await self._end_turn(t, "complete")
        elif isinstance(msg, PermissionResponse):
            if msg.id not in self._pending:
                raise UnknownPermission(f"no pending permission request {msg.id!r}")
            self._pending.pop(msg.id, None)
            await self._send({"type": "extension_ui_response", "id": msg.id, "value": msg.decision})
        else:
            t = self._turn
            if t is None:
                return
            t.cancelled = True
            for rid in list(self._pending):  # a pending card must not outlive a cancel
                self._pending.pop(rid, None)
                await self._send({"type": "extension_ui_response", "id": rid, "cancelled": True})
            await self._send({"type": "abort"})

    # ------------------------------------------------------------------ shutdown
    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._dead = True
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                if proc.stdin:
                    proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    await proc.wait()
        self._dead = True
        for task in self._tasks:
            if task is not asyncio.current_task():
                task.cancel()
        for task in self._tasks:
            if task is not asyncio.current_task():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task


__all__ = ["PiNotFound", "PiRpcEngine"]
