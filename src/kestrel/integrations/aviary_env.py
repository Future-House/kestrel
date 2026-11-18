"""Aviary/LDP integration (requires ``fhkestrel[aviary]`` or ``fhkestrel[ldp]``).

Reuses upstream abstractions instead of re-implementing them:
  - ``KestrelTaskEnv`` is an ``aviary.core.Environment`` exposing a task's prompt and a
    ``submit_answer`` tool, plus *recording* stubs for any tools the task requires (the
    stubs record arguments; real scientific tools stay in the user's own environment).
  - ``ArtifactTaskDataset`` is an ``aviary.core.TaskDataset`` over an artifact's tasks,
    with rewards from Kestrel graders, so LDP ``Evaluator``/``RolloutManager`` can run it.
  - ``LDPAgentUnderTest`` wraps any ``ldp.agent.Agent`` as a Kestrel ``AgentUnderTest``.
    The env it builds never holds the reference answer; grading happens in Kestrel.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from aviary.core import (
    Environment,
    FunctionInfo,
    Message,
    Messages,
    Parameters,
    TaskDataset,
    Tool,
    ToolRequestMessage,
    ToolResponseMessage,
)
from pydantic import BaseModel, Field

from kestrel.execution.graders import grade
from kestrel.execution.runner import task_input
from kestrel.models import AgentResponse, EvaluationArtifact, TaskInput, ToolCallRecord

SUBMIT_TOOL = "submit_answer"


class KestrelEnvState(BaseModel):
    messages: list = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    answer: str | None = None
    code: str | None = None
    reward: float = 0.0
    done: bool = False

    def to_response(self) -> AgentResponse:
        return AgentResponse(answer=self.answer or "", tool_calls=self.tool_calls, code=self.code)


def render_task(ti: TaskInput) -> str:
    parts = [ti.prompt]
    if ti.context:
        parts.append("Context:\n" + json.dumps(ti.context, indent=1, sort_keys=True))
    if ti.options:
        parts.append(
            "Options:\n" + "\n".join(f"{chr(65 + i)}. {o}" for i, o in enumerate(ti.options))
        )
    parts.append(f"When finished, call {SUBMIT_TOOL}(answer=..., code=optional).")
    return "\n\n".join(parts)


class KestrelTaskEnv(Environment[KestrelEnvState]):
    def __init__(self, task: TaskInput, grade_fn: Callable[[AgentResponse], float] | None = None):
        self.task = task
        self.grade_fn = grade_fn

    async def get_id(self) -> str:
        return self.task.task_id

    def _recording_tool(self, name: str) -> Tool:
        def record(**kwargs) -> str:
            self.state.tool_calls.append(ToolCallRecord(name=name, arguments=kwargs))
            return f"Recorded call to {name}."

        info = FunctionInfo(
            name=name,
            description=f"Scientific tool '{name}' (Kestrel records the arguments).",
            parameters=Parameters(properties={}, required=[], additionalProperties=True),
        )
        return Tool(tool_fn=record, info=info)

    async def reset(self) -> tuple[Messages, list[Tool]]:
        def submit_answer(answer: str, code: str = "") -> str:
            """Submit the final answer.

            Args:
                answer: Final answer text.
                code: Optional code produced for the task.
            """
            self.state.answer = answer
            self.state.code = code or None
            self.state.done = True
            if self.grade_fn is not None:
                self.state.reward = self.grade_fn(self.state.to_response())
            return "Answer submitted."

        self.tools = [Tool.from_function(submit_answer)] + [
            self._recording_tool(t) for t in self.task.available_tools if t != SUBMIT_TOOL
        ]
        self.state = KestrelEnvState(messages=[Message(content=render_task(self.task))])
        return list(self.state.messages), self.tools

    async def step(self, action: Message) -> tuple[Messages, float, bool, bool]:
        if not isinstance(action, ToolRequestMessage):
            return self.default_no_tool_calls_response
        msgs: list[ToolResponseMessage] = await self.exec_tool_calls(action, handle_tool_exc=True)
        return msgs, self.state.reward, self.state.done, False


class ArtifactTaskDataset(TaskDataset[KestrelTaskEnv]):
    """Expose a Kestrel artifact as an Aviary TaskDataset (reward = Kestrel grade score)."""

    def __init__(self, artifact: EvaluationArtifact):
        self.artifact = artifact

    def __len__(self) -> int:
        return len(self.artifact.tasks)

    def get_new_env_by_idx(self, idx: int) -> KestrelTaskEnv:
        task = self.artifact.tasks[idx]
        return KestrelTaskEnv(task_input(task), grade_fn=lambda r: grade(task, r).score or 0.0)


class LDPAgentUnderTest:
    """Run an ``ldp`` Agent through ``ldp.alg.RolloutManager`` on a Kestrel task."""

    def __init__(self, agent, name: str, version: str = "unknown", max_steps: int = 10):
        self.agent = agent
        self.name = name
        self.version = version
        self.max_steps = max_steps

    async def run(self, task: TaskInput) -> AgentResponse:
        from ldp.alg import RolloutManager

        env = KestrelTaskEnv(task)
        manager = RolloutManager(
            agent=self.agent, catch_agent_failures=False, catch_env_failures=False
        )
        trajs = await manager.sample_trajectories(environments=[env], max_steps=self.max_steps)
        resp = env.state.to_response()
        steps = len(trajs[0].steps) if trajs else 0
        return resp.model_copy(
            update={"metadata": {"ldp_steps": steps, "submitted": env.state.done}}
        )
