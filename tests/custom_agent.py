"""Example of a user-supplied agent and mutation, loaded via ``python:`` references."""

from kestrel.models import AgentResponse, TaskInput
from kestrel.mutations import Mutation, ToyScienceAgent


class WrappedAgent:
    """Any object with name/version/run(TaskInput)->AgentResponse is a valid agent."""

    def __init__(self, inner=None, name="custom-agent"):
        self.inner = inner or ToyScienceAgent()
        self.name = name
        self.version = "0.0.1"

    def run(self, task: TaskInput) -> AgentResponse:
        return self.inner.run(task)


def make_agent() -> WrappedAgent:
    return WrappedAgent()


class _Unsure:
    name, version = "custom-agent+always_unsure", "0.0.1"

    def run(self, task: TaskInput) -> AgentResponse:
        return AgentResponse(answer="I am not sure.")


def always_unsure() -> Mutation:
    return Mutation(
        id="always_unsure",
        description="Agent abstains on everything.",
        targets=frozenset({"evidence_verification"}),
        _apply=lambda agent: _Unsure(),
    )
