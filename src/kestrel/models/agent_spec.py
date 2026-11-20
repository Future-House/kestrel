"""Static description of an agent under test (AUT): its component inventory.

An ``AgentSpec`` is what the scientist can say about their agent *without running it*:
skills, tools, prompt files, subagents, phases, the model, which capabilities each component
is claimed to support, and how Kestrel can execute it (the adapter handle).

Information boundary (invariant 1): designers may see the static spec but not the adapter
handle (they must not run the agent) and never run results or validation variants. Use
``AgentSpec.designer_view()`` to obtain the projection designers receive.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, JsonValue, field_validator

from kestrel.models.child_span import SpanVocab
from kestrel.models.common import StrictModel, stable_hash


class ComponentKind(StrEnum):
    SKILL = "skill"
    TOOL = "tool"
    PROMPT_FILE = "prompt_file"
    SUBAGENT = "subagent"
    PHASE = "phase"
    MODEL = "model"
    OTHER = "other"


class AgentComponent(StrictModel):
    id: str = Field(description="Unique within the spec, e.g. 'skill:citation_verification'.")
    kind: ComponentKind
    description: str = ""
    path: str | None = Field(default=None, description="File/folder backing the component.")
    supports: list[str] = Field(
        default_factory=list,
        description="Capability ids/tags this component is claimed to support (by the author).",
    )
    enabled: bool = Field(
        default=True,
        description="False = available but switched off in the reference agent (a candidate "
        "'improved' variant enables it).",
    )
    removable: bool = Field(default=True, description="Can be ablated without breaking the AUT.")


class AdapterHandle(StrictModel):
    """How Kestrel executes the agent. Never shown to designers."""

    kind: str = Field(description="'toy' | 'python' | 'ldp' | 'edison' | 'cli'")
    ref: str = Field(default="", description="e.g. 'python:<module>:<factory>' or a job name.")
    kwargs: dict[str, JsonValue] = Field(default_factory=dict)


class AgentSpec(StrictModel):
    name: str
    version: str = "unknown"
    summary: str = ""
    framework: str = "custom"
    io_contract: str = ""
    components: list[AgentComponent] = Field(default_factory=list)
    claimed_capabilities: list[str] = Field(default_factory=list)
    span_vocab: SpanVocab | None = Field(
        default=None,
        description="Allowed child-span role strings for this AUT. Out-of-vocab roles "
        "become role=unknown with the original in attrs. Not DTO pass names in Kestrel core.",
    )
    adapter: AdapterHandle | None = None

    @field_validator("components")
    @classmethod
    def _unique_ids(cls, v: list[AgentComponent]) -> list[AgentComponent]:
        ids = [c.id for c in v]
        if len(ids) != len(set(ids)):
            raise ValueError("component ids must be unique within an AgentSpec")
        return v

    def component(self, component_id: str) -> AgentComponent:
        for c in self.components:
            if c.id == component_id:
                return c
        raise KeyError(component_id)

    def designer_view(self) -> AgentSpec:
        """Static information only: drops the adapter handle (designers must not run the AUT)."""
        return self.model_copy(update={"adapter": None}, deep=True)

    def spec_hash(self) -> str:
        return "spec-" + stable_hash(self.model_dump(mode="json", exclude={"adapter"}))
