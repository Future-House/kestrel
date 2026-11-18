"""Evaluation designers behind a common interface (``EvalDesigner``)."""

from __future__ import annotations

from kestrel.designers.adapters import (
    AUTOSCIBENCH,
    EVALBUILDER,
    BenchmarkAgentDesigner,
    ComposerV0Designer,
    ExpertImportDesigner,
    RecipeImportDesigner,
    UnsupportedDesigner,
    benchmark_agent_user_query,
    import_benchmark_agent_output,
)
from kestrel.designers.base import (
    Availability,
    DesignContext,
    DesignerInfo,
    DesignerKind,
    DesignerUnavailable,
    EvalDesigner,
)
from kestrel.designers.generic_llm import GenericLLMDesigner, LLMClient, ReplayLLMClient
from kestrel.designers.template import DeterministicTemplateDesigner


def default_registry(
    llm_client: LLMClient | None = None, *, live_llm: bool = False
) -> dict[str, EvalDesigner]:
    designers: list[EvalDesigner] = [
        BenchmarkAgentDesigner(),
        AUTOSCIBENCH,
        EVALBUILDER,
        GenericLLMDesigner(llm_client, live=live_llm),
        ExpertImportDesigner(),
        RecipeImportDesigner(),
        ComposerV0Designer(),
        DeterministicTemplateDesigner(),
    ]
    return {d.info.name: d for d in designers}


__all__ = [
    "AUTOSCIBENCH",
    "EVALBUILDER",
    "Availability",
    "BenchmarkAgentDesigner",
    "ComposerV0Designer",
    "DesignContext",
    "DesignerInfo",
    "DesignerKind",
    "DesignerUnavailable",
    "DeterministicTemplateDesigner",
    "EvalDesigner",
    "ExpertImportDesigner",
    "GenericLLMDesigner",
    "LLMClient",
    "RecipeImportDesigner",
    "ReplayLLMClient",
    "UnsupportedDesigner",
    "benchmark_agent_user_query",
    "default_registry",
    "import_benchmark_agent_output",
]
