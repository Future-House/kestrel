"""A scripted ACP agent. Prompts hold one directive per line; no model is called."""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from acp import PROTOCOL_VERSION, RequestError, run_agent
from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    Cost,
    CumulativeUsage,
    Implementation,
    InitializeResponse,
    LoadSessionResponse,
    NewSessionResponse,
    PermissionOption,
    PromptResponse,
    ResumeSessionResponse,
    SessionCapabilities,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
    SessionResumeCapabilities,
    SetSessionConfigOptionResponse,
    TextContentBlock,
    ToolCallStart,
    ToolCallUpdate,
    UsageUpdate,
)

LOG, FEATURES = Path(sys.argv[1]), set(sys.argv[2:])
TASKS = {"id": "fit", "prompt": "ask Read /data/rows.csv\nwrite fit.txt x",
         "outputs": ["fit.txt"], "reserve_usd": 0.5,
         "permissions": {"read": [str(Path(__file__).resolve())], "run": ["python analysis.py"]}}


def proposal(name, **changes):
    """A campaign plan as an agent would write it."""
    fit = TASKS | ({"model": "small"} if "models" in FEATURES else {})
    return "Two explanations compete.\n```json\n" + json.dumps({
        "id": name, "objective": "Does it bind?", "rationale": "Each task can fail.",
        "questions": ["Is the buffer right?"], "max_usd": 2, "max_parallel": 2,
        "investigations": [
            {"id": "direct", "objective": "It binds.", "tasks": [fit, {
                "id": "report", "prompt": "write report.txt x", "depends_on": ["fit"],
                "optional_outputs": ["figure.png"], "reserve_usd": 0.5}]},
            {"id": "artifact", "objective": "The signal is an artifact.", "tasks": [fit]}],
        **changes}, indent=1) + "\n```"


def log(line):
    with LOG.open("a") as stream:
        stream.write(line + "\n")


def options(model, mode="auto"):
    if not FEATURES & {"models", "claude"}:
        return None
    pick = [SessionConfigSelectOption(value=v, name=n, description=d) for v, n, d in (
        ("default", "Default", "Large 2"), ("large", "Large 2", None),
        ("small", "Small 1", "Cheap"),
    )]
    modes = [SessionConfigSelectOption(value=v, name=v) for v in ("default", "auto")
             if v == "auto" or "no-default" not in FEATURES]
    models = SessionConfigOptionSelect(id="m", name="Model", category="model", type="select",
                                       current_value=model, options=pick)
    return [*([models] if "models" in FEATURES else []), SessionConfigOptionSelect(
        id="p", name="Mode", category="mode", type="select", current_value=mode, options=modes)]


class Agent:
    def on_connect(self, conn):
        self.conn = conn
        self.cancelled = asyncio.Event()
        self.model, self.mode = "default", "auto"

    async def initialize(self, protocol_version, **_):
        log("start " + os.environ.get("KESTREL_AGENT_SESSION", "unset"))
        resume = SessionResumeCapabilities() if "resume" in FEATURES else None
        return InitializeResponse(
            protocol_version=99 if "future" in FEATURES else PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(
                load_session="load" in FEATURES,
                session_capabilities=SessionCapabilities(resume=resume),
            ),
            agent_info=Implementation(
                name="claude-agent-acp" if "claude" in FEATURES else "scripted", version="1.0"),
        )

    async def new_session(self, cwd, **more):
        log(f"new {cwd}")
        log("options " + json.dumps(more.get("claudeCode")))
        if "login" in FEATURES:
            raise RequestError.auth_required()
        return NewSessionResponse(
            session_id=f"session-{os.getpid()}", config_options=options("default"))

    async def set_config_option(self, config_id, session_id, value, **_):
        log(f"set {config_id} {value}")
        if config_id == "m" and "stubborn" not in FEATURES:
            self.model = value
        elif config_id == "p" and "keeps-mode" not in FEATURES:
            self.mode = value
        return SetSessionConfigOptionResponse(config_options=options(self.model, self.mode))

    async def load_session(self, cwd, session_id, **_):
        log(f"load {session_id}")
        await self.say(session_id, "old reply")
        await self.conn.session_update(
            session_id, ToolCallStart(session_update="tool_call", tool_call_id="old", title="old")
        )
        return LoadSessionResponse(config_options=options("default"))

    async def resume_session(self, cwd, session_id, **more):
        log(f"resume {session_id}")
        log("options " + json.dumps(more.get("claudeCode")))
        return ResumeSessionResponse(config_options=options("default"))

    async def cancel(self, session_id, **_):
        log("cancel")
        self.cancelled.set()

    async def say(self, session_id, text):
        await self.conn.session_update(session_id, AgentMessageChunk(
            session_update="agent_message_chunk", content=TextContentBlock(type="text", text=text)
        ))

    async def prompt(self, session_id, prompt, **_):
        log("prompt")
        if "- small: Small 1. Cheap" in prompt[0].text:
            log("told of models")
        for line in prompt[0].text.splitlines():
            verb, _, rest = line.partition(" ")
            if verb == "write":
                name, _, text = rest.partition(" ")
                Path(name).write_text(text)
            elif verb == "warn":
                print(rest, file=sys.stderr, flush=True)
            elif verb == "say":
                await self.say(session_id, rest)
            elif verb == "propose":
                name, _, changes = rest.partition(" ")
                await self.say(session_id, proposal(name, **json.loads(changes or "{}")))
            elif verb == "cost":
                await self.conn.session_update(session_id, UsageUpdate(
                    session_update="usage_update", used=1, size=10,
                    cost=Cost(amount=float(rest), currency="USD"),
                    cumulative_usage=CumulativeUsage(total_tokens=100),
                ))
            elif verb == "tool":
                await self.conn.session_update(session_id, ToolCallStart(
                    session_update="tool_call", tool_call_id="t1", title=rest, kind="execute"
                ))
            elif verb == "ask":
                answer = await self.conn.request_permission(
                    session_id=session_id,
                    tool_call=ToolCallUpdate(tool_call_id="t1", title=rest, kind="execute"),
                    options=[
                        PermissionOption(option_id="yes", name="Allow", kind="allow_once"),
                        PermissionOption(option_id="no", name="Reject", kind="reject_once"),
                    ],
                )
                log(f"answer {answer.outcome.option_id}")
            elif verb == "child":
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                log(f"child {child.pid}")
            elif verb == "pause":
                await asyncio.sleep(float(rest))
            elif verb == "meet":  # Waits until this many agents have arrived.
                folder, _, number = rest.partition(" ")
                Path(folder).mkdir(exist_ok=True)
                (Path(folder) / str(os.getpid())).touch()
                while len(list(Path(folder).iterdir())) < int(number):
                    await asyncio.sleep(0.02)
            elif verb == "wait":
                await self.cancelled.wait()
                return PromptResponse(stop_reason="cancelled")
            elif verb == "block":
                time.sleep(60)  # Stops the event loop, so closed input goes unnoticed.
            elif verb == "ignore":
                await asyncio.sleep(60)
            elif verb == "crash":
                os._exit(3)
            elif verb == "error":
                raise RequestError(-32000, rest)
            elif verb == "stop":
                return PromptResponse(stop_reason=rest)
        return PromptResponse(stop_reason="end_turn")


asyncio.run(run_agent(Agent()))
