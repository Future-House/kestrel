"""Agents that drive ``BuilderEnv`` (need the ``ldp``/``builder`` extra).

- ``ScriptedBuilderAgent``: an ``ldp.Agent`` replaying a fixed list of tool calls. No model.
  Drives all tests (including adversarial runs) against the recorded-HF fixture.
- ``make_live_agent``: ``ldp.agent.SimpleAgent`` with an LMI ``LLMConfig``. Live, billable;
  only constructed by ``KestrelBuilderDesigner`` when paid API use is explicitly allowed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aviary.core import Message, Tool, ToolCall, ToolRequestMessage
from ldp.agent import Agent
from ldp.graph import OpResult

BUILDER_SYSTEM_PROMPT = (
    "You are Kestrel's evaluation builder. Work only with the provided tools. Use real, openly "
    "licensed datasets at pinned commit SHAs, preserve the source's original grading, never "
    "leak answers into prompts, and finish by calling submit_recipe."
)


@dataclass
class ScriptState:
    index: int = 0


class ScriptedBuilderAgent(Agent[ScriptState]):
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
            msg: Message = ToolRequestMessage(tool_calls=[ToolCall.from_name(tool, **kwargs)])
        else:
            msg = Message(role="assistant", content="(script exhausted)")
        return await Agent.wrap_action(msg), ScriptState(i + 1), 0.0


def make_live_agent(
    model: str,
    *,
    temperature: float | None = 0.0,
    max_tokens: int = 4096,
    max_model_retries: int | None = None,
):  # pragma: no cover - live API
    from ldp.agent import SimpleAgent
    from lmi.config import LLMConfig, ModelSpec

    overrides = {"max_tokens": max_tokens}
    if temperature is not None:
        overrides["temperature"] = temperature
    if max_model_retries is not None:
        overrides["max_retries"] = max_model_retries
    spec = ModelSpec.from_name(model, **overrides)
    return SimpleAgent(llm_config=LLMConfig(models=[spec]), sys_prompt=BUILDER_SYSTEM_PROMPT)
