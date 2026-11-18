"""Integration with upstream Aviary/LDP (skipped if the extras are not installed)."""

import json

import pytest

pytest.importorskip("aviary.core")

from aviary.core import ToolCall, ToolRequestMessage

from kestrel.designers import ComposerV0Designer
from kestrel.execution import arun_artifact, task_input
from kestrel.integrations.aviary_env import (
    ArtifactTaskDataset,
    KestrelTaskEnv,
    LDPAgentUnderTest,
)
from tests.conftest import case


@pytest.fixture
def tool_artifact(suite, ctx):
    return ComposerV0Designer().design(case(suite, "heldout-tooluse-gene"), ctx)


async def test_env_records_tool_calls_and_submission(tool_artifact):
    task = next(t for t in tool_artifact.tasks if t.family == "tool_argument")
    env = KestrelTaskEnv(task_input(task))
    obs, tools = await env.reset()
    assert {t.info.name for t in tools} == {"submit_answer", "gene_lookup"}
    assert "reference" not in obs[0].content.lower() or task.reference is None
    args = {"symbol": task.context["gene"], "taxon_id": "123"}
    _, _, done, _ = await env.step(
        ToolRequestMessage(tool_calls=[ToolCall.from_name("gene_lookup", **args)])
    )
    assert not done
    _, _, done, _ = await env.step(
        ToolRequestMessage(tool_calls=[ToolCall.from_name("submit_answer", answer="x")])
    )
    assert done
    resp = env.state.to_response()
    assert resp.tool_calls[0].arguments == args and resp.answer == "x"


async def test_artifact_task_dataset_rewards_with_kestrel_grader(tool_artifact):
    ds = ArtifactTaskDataset(tool_artifact)
    assert len(ds) == len(tool_artifact.tasks)
    idx = next(i for i, t in enumerate(tool_artifact.tasks) if t.family == "citation_verification")
    env = ds.get_new_env_by_idx(idx)
    await env.reset()
    ref = tool_artifact.tasks[idx].reference
    _, reward, done, _ = await env.step(
        ToolRequestMessage(tool_calls=[ToolCall.from_name("submit_answer", answer=ref)])
    )
    assert done and reward == 1.0


async def test_ldp_agent_runs_through_rollout_manager(tool_artifact):
    pytest.importorskip("ldp")
    from ldp.agent import Agent

    class ContextReadingAgent(Agent):
        """Deterministic LDP agent: calls gene_lookup from context, then submits."""

        async def init_state(self, tools):
            return {"tools": {t.info.name for t in tools}, "called": False}

        async def get_asv(self, agent_state, obs):
            text = obs[0].content if obs else ""
            state = dict(agent_state)
            if "gene_lookup" in state["tools"] and not state["called"]:
                ctx = json.loads(text.split("Context:\n", 1)[1].split("\n\n", 1)[0])
                taxon = str(ctx["taxonomy_table"][ctx["organism"]])
                call = ToolCall.from_name("gene_lookup", symbol=ctx["gene"], taxon_id=taxon)
                state["called"] = True
            else:
                call = ToolCall.from_name("submit_answer", answer="supported")
            return await Agent.wrap_action(ToolRequestMessage(tool_calls=[call])), state, 0.0

    agent = LDPAgentUnderTest(ContextReadingAgent(), name="ldp-context-agent")
    res = await arun_artifact(tool_artifact, agent)
    by_family = {}
    for t, r in zip(tool_artifact.tasks, res.results, strict=True):
        by_family.setdefault(t.family, []).append(r)
    assert all(r.passed for r in by_family["tool_argument"])
    assert all(r.response.metadata["submitted"] for r in res.results)
