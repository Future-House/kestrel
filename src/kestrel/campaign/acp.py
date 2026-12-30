"""Run agents that speak the Agent Client Protocol (ACP) over stdio.

Requires the ``acp`` extra. Kestrel offers the agent no file or terminal services and denies every
permission request, so an agent acts only within the permissions its own configuration grants.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import signal
from collections.abc import AsyncIterator
from typing import Any

from kestrel import __version__
from kestrel.agent_session import AGENT_SESSION_ENV
from kestrel.campaign.controller import Journal, Turn, TurnRejected
from kestrel.campaign.plan import AgentSpec
from kestrel.campaign.proposal import CLAUDE
from kestrel.campaign.store import Refused

START_SECONDS = 120.0
EXIT_SECONDS = 5.0
STREAM_LIMIT = 50 * 1024 * 1024
# The mode in which Claude Code asks before it acts. Its plan mode can still run commands.
CLAUDE_ASKS = "default"
# A planning session has no tool that writes or runs anything, whatever the person's own Claude
# Code settings allow. Without strictMcpConfig it could also use the services they connected.
CLAUDE_PLANNING = {"tools": ["Read", "Glob", "Grep"], "strictMcpConfig": True}


class _Client:
    """Receives the agent's notifications. Ignores history replayed before the prompt."""

    def __init__(self, journal: Journal):
        self.journal = journal
        self.live = False
        self.failure: Exception | None = None
        self.reply: list[str] = []
        self.unsaved: list[str] = []
        self.tools: dict[str, dict[str, Any]] = {}
        self.usage: tuple[float | None, int | None] = (None, None)

    async def request_permission(self, session_id, tool_call, options, **_):
        from acp.schema import AllowedOutcome, DeniedOutcome, RequestPermissionResponse

        self.journal.event(
            "permission_denied", tool_call_id=tool_call.tool_call_id, title=tool_call.title,
            kind=tool_call.kind,
        )
        for option in options:
            if option.kind == "reject_once":
                # ACP reports any selected option, including a rejection, as "selected".
                return RequestPermissionResponse(outcome=AllowedOutcome(option_id=option.option_id))
        return RequestPermissionResponse(outcome=DeniedOutcome())

    async def session_update(self, session_id, update, **_):
        if not self.live:
            return
        try:
            self._record(update)
        except Exception as error:
            # The SDK logs and drops errors raised here, so keep the first one for the turn.
            self.failure = self.failure or error

    def _record(self, update) -> None:
        kind = update.session_update
        if kind == "agent_message_chunk" and update.content.type == "text":
            self.reply.append(update.content.text)
            self.unsaved.append(update.content.text)
        elif kind in ("tool_call", "tool_call_update"):
            known = self.tools.setdefault(update.tool_call_id, {})
            changes = {
                key: value for key in ("title", "kind", "status")
                if (value := getattr(update, key)) is not None and value != known.get(key)
            }
            if changes:
                self.save_text()
                known.update(changes)
                self.journal.event("tool_call", tool_call_id=update.tool_call_id, **known)
        elif kind == "usage_update":
            cost = update.cost
            usd = None
            if cost is not None and cost.currency == "USD" and 0 <= cost.amount < math.inf:
                usd = cost.amount
            total = update.cumulative_usage
            usage = (usd, total.total_tokens if total is not None else None)
            if usage != self.usage and usage != (None, None):
                self.usage = usage
                self.journal.usage(session_usd=usage[0], session_tokens=usage[1])

    def save_text(self) -> None:
        """Record what the agent said since its last action, so the log keeps their order."""
        if text := "".join(self.unsaved).strip():
            self.journal.event("message", text=text)
        self.unsaved.clear()

    def on_connect(self, conn) -> None:
        pass


class _Session:
    def __init__(self, connection, client: _Client, session_id: str, details: dict[str, Any]):
        self._connection = connection
        self._client = client
        self.id = session_id
        self.details = details

    async def prompt(self, text: str) -> Turn:
        from acp import RequestError
        from acp.schema import TextContentBlock

        self._client.live = True
        try:
            response = await self._connection.prompt(
                session_id=self.id, prompt=[TextContentBlock(type="text", text=text)]
            )
        except RequestError as error:
            self._client.save_text()
            raise TurnRejected(str(error)) from error
        if self._client.failure is not None:
            raise self._client.failure
        self._client.save_text()
        return Turn(response.stop_reason, "".join(self._client.reply))

    async def cancel(self) -> None:
        await self._connection.cancel(session_id=self.id)


def _select(options, category: str):
    """The agent's setting of this kind and its current choice, or None twice."""
    for option in options or []:
        if option.type == "select" and option.category == category:
            choices = [c for o in option.options for c in getattr(o, "options", [o])]
            return option, choices
    return None, []


async def _configure(
    connection, session_id: str, options, model: str | None, mode: str | None
) -> dict[str, Any]:
    """Choose the model and permission mode, and report the models offered and the mode in use."""
    option, choices = _select(options, "model")
    if model is not None:
        if option is None:
            raise Refused(f"This agent does not let Kestrel choose the model {model}.")
        if model not in {choice.value for choice in choices}:
            raise Refused(f"This agent does not offer the model {model}. "
                          f"It offers {', '.join(choice.value for choice in choices)}.")
        answer = await connection.set_config_option(
            config_id=option.id, session_id=session_id, value=model)
        options = answer.config_options
        option, choices = _select(options, "model")
        if option is None or option.current_value != model:
            raise Refused(f"The agent did not switch to the model {model}.")
    # After the model, because an agent may change its mode to suit a model.
    asks, modes = _select(options, "mode")
    if mode is not None:
        if mode in {choice.value for choice in modes}:
            answer = await connection.set_config_option(
                config_id=asks.id, session_id=session_id, value=mode)
            asks, _ = _select(answer.config_options, "mode")
        if asks is None or asks.current_value != mode:
            raise Refused(f"The agent did not switch to the mode {mode}, in which it must ask "
                          "before it acts.")
    return {
        "model": option.current_value if option else None,
        "models": [
            {"value": c.value, "name": c.name, "description": c.description} for c in choices],
        "permission_mode": asks.current_value if asks else None,
    }


def _signal_group(group: int, number: int) -> None:
    # macOS answers PermissionError when only a zombie is left in the group.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, number)


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Let the agent exit, then stop whatever is left of its process group."""
    try:
        with contextlib.suppress(OSError):
            process.stdin.close()
        for number in (signal.SIGTERM, signal.SIGKILL):
            try:
                await asyncio.wait_for(process.wait(), EXIT_SECONDS)
                break
            except TimeoutError:
                _signal_group(process.pid, number)
    finally:
        _signal_group(process.pid, signal.SIGKILL)
    await process.wait()


@contextlib.asynccontextmanager
async def acp_agent(
    spec: AgentSpec, attempt: dict[str, Any], lock: int, journal: Journal
) -> AsyncIterator[_Session]:
    try:
        from acp import PROTOCOL_VERSION, RequestError, connect_to_agent, default_environment
        from acp.schema import Implementation
    except ImportError as error:
        raise Refused(
            "Running agents requires the acp extra: pip install 'fhkestrel[acp]'"
        ) from error

    if missing := [name for name in spec.env if name not in os.environ]:
        raise Refused(f"Set {', '.join(missing)} for agent {attempt['agent']}.")
    env = default_environment() | {name: os.environ[name] for name in spec.env}
    fd = os.open(journal.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        process = await asyncio.create_subprocess_exec(
            *spec.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=fd, cwd=attempt["workspace"], env=env | {AGENT_SESSION_ENV: "1"},
            limit=STREAM_LIMIT, start_new_session=True, pass_fds=(lock,),
        )
    finally:
        os.close(fd)
    client = _Client(journal)
    connection = None
    try:
        journal.launched(process.pid)
        connection = connect_to_agent(client, process.stdin, process.stdout)
        try:
            async with asyncio.timeout(START_SECONDS):
                hello = await connection.initialize(
                    protocol_version=PROTOCOL_VERSION,
                    client_info=Implementation(name="kestrel", version=__version__),
                )
                if hello.protocol_version != PROTOCOL_VERSION:
                    raise Refused(
                        f"The agent speaks ACP version {hello.protocol_version}; "
                        f"Kestrel supports version {PROTOCOL_VERSION}."
                    )
                info = hello.agent_info
                claude = info is not None and CLAUDE in info.name
                if attempt["settings"] and not claude:
                    raise Refused("The approved permissions are for Claude Code, and this agent "
                                  "does not say that it is Claude Code.")
                limits = None
                if attempt["settings"]:
                    # Leave out the settings in the task's folder, which its commands can change.
                    limits = {"settingSources": ["user"], "settings": attempt["settings"]}
                elif attempt["planning"] and claude:
                    limits = CLAUDE_PLANNING
                session_id, opened, options = await _open(
                    connection, hello, attempt,
                    {"claudeCode": {"options": limits}} if limits else {})
                settings = await _configure(
                    connection, session_id, options, attempt["model"],
                    CLAUDE_ASKS if limits else None)
        except RequestError as error:
            raise Refused(f"The agent refused to start a session: {error}") from error
        except TimeoutError as error:
            raise Refused(f"The agent did not start within {START_SECONDS:g} seconds.") from error
        except ConnectionError as error:
            raise Refused("The agent exited before it started a session.") from error
        yield _Session(connection, client, session_id, {
            "opened": opened, "can_resume": _resumes(hello) is not None,
            "protocol_version": hello.protocol_version, **settings,
            "agent_name": info.name if info else None,
            "agent_version": info.version if info else None,
        })
    finally:
        try:
            if connection is not None:
                await connection.close()
        finally:
            await _stop(process)


def _resumes(hello) -> str | None:
    """How the agent says it can continue an earlier session."""
    offered = hello.agent_capabilities
    sessions = offered.session_capabilities if offered else None
    if sessions and sessions.resume is not None:
        return "resumed"
    return "loaded" if offered and offered.load_session else None


async def _open(
    connection, hello, attempt: dict[str, Any], extra: dict[str, Any]
) -> tuple[str, str, Any]:
    """Open or continue a session. ``extra`` is sent as ACP's ``_meta``."""
    cwd, previous = attempt["workspace"], attempt["resume_session"]
    if previous is None:
        opened = await connection.new_session(cwd=cwd, mcp_servers=[], **extra)
        return opened.session_id, "new", opened.config_options
    how = _resumes(hello)
    if how == "resumed":
        opened = await connection.resume_session(
            session_id=previous, cwd=cwd, mcp_servers=[], **extra)
    elif how == "loaded":
        opened = await connection.load_session(
            session_id=previous, cwd=cwd, mcp_servers=[], **extra)
    else:
        raise Refused("This agent cannot resume sessions. Retry without resuming.")
    return previous, how, opened.config_options
