"""Spliced-stage eval primitives: handoff freeze/promote and non-inferiority.

This is a Kestrel pattern (ids, paths, checksums, ε, ``aut.cost`` / wall). Domain
pipelines bind their own stage_id strings later.
"""

from kestrel.models.handoff import (
    HANDOFF_SCHEMA_VERSION,
    STAGE_GRAPH_SCHEMA_VERSION,
    HandoffManifest,
    HandoffOutput,
    StageGraph,
    StageSpec,
    load_handoff,
    load_stage_graph,
)
from kestrel.stages.non_inferiority import (
    NON_INFERIORITY_SCHEMA_VERSION,
    NonInferiorityDecision,
    NonInferiorityOutcome,
    decide_from_scores,
    decide_non_inferiority,
)
from kestrel.stages.promote import freeze_stage, promote_stage

__all__ = [
    "HANDOFF_SCHEMA_VERSION",
    "NON_INFERIORITY_SCHEMA_VERSION",
    "STAGE_GRAPH_SCHEMA_VERSION",
    "HandoffManifest",
    "HandoffOutput",
    "NonInferiorityDecision",
    "NonInferiorityOutcome",
    "StageGraph",
    "StageSpec",
    "decide_from_scores",
    "decide_non_inferiority",
    "freeze_stage",
    "load_handoff",
    "load_stage_graph",
    "promote_stage",
]
