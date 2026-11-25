"""Quickstart: evaluate your own agent with a designed evaluation (offline, synthetic fixture).

From an installed checkout:
    python -m kestrel.examples.custom_agent_quickstart --suite tests/fixtures/evaluation_design

Steps: load a design request -> design an evaluation (here with the rule-based
kestrel-composer-v0, which is NOT the Kestrel method) -> validate it -> run YOUR agent ->
check that the evaluation detects a deliberately introduced defect (a degrade variant) and
does not flag a no-op control. Everything uses the synthetic fixture suite; no network.
"""

from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path

from kestrel.benchmarks import load_suite
from kestrel.designers import ComposerV0Designer, DesignContext
from kestrel.execution import run_artifact
from kestrel.models import AgentResponse, Split, TaskInput
from kestrel.models.validate import semantic_errors
from kestrel.mutations import ToyScienceAgent
from kestrel.variants import (
    Direction,
    ExpectedEffect,
    OperationAction,
    Variant,
    VariantKind,
    VariantOperation,
    detect_variants,
)


class MyAgent:
    """Replace with your agent. Contract: name, version, run(TaskInput) -> AgentResponse.
    ``run`` may be sync or async. Here we delegate to the toy agent for illustration."""

    name = "my-agent"
    version = "0.1"

    def __init__(self, cautious: bool = True):
        self._inner = ToyScienceAgent()
        self.cautious = cautious

    def run(self, task: TaskInput) -> AgentResponse:
        if not self.cautious and task.family == "literature_reconciliation":
            return AgentResponse(answer="The studies agree")  # the defect we inject below
        return self._inner.run(task)


# Variants are declarative hypotheses about modified copies of your agent. In a real study
# they are proposed from your AgentSpec (`kestrel variants propose`) and approved by you.
assume_consensus = Variant(
    id="assume_consensus",
    kind=VariantKind.MUTATED,
    description="Assumes the literature agrees without comparing studies.",
    operation=VariantOperation(action=OperationAction.MUTATION, ref="in-memory"),
    expected_effect=ExpectedEffect(
        capability="contradictory_literature", direction=Direction.DEGRADE
    ),
    split=Split.HELDOUT,
    targets=["contradictory_literature"],
)
noop = Variant(
    id="noop_control",
    kind=VariantKind.NEUTRAL,
    description="No-op control.",
    operation=VariantOperation(action=OperationAction.NOOP),
    expected_effect=ExpectedEffect(direction=Direction.NONE),
    split=Split.DEV,
)


def main() -> None:
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--suite", required=True, type=Path, help="Checkout fixture suite path.")
    suite = load_suite(parser.parse_args().suite)
    request = suite.select(case_ids=["heldout-lit-mechanism"])[0]
    ctx = DesignContext(pools=suite.pools, work_dir=Path(".kestrel/work"))

    artifact = ComposerV0Designer().design(request.designer_view(), ctx)
    assert not semantic_errors(artifact)
    print(f"Designed {len(artifact.tasks)} tasks; gaps: {artifact.known_gaps or 'none'}")
    print(f"Excluded {len(artifact.selection.excluded)} candidates, e.g.:")
    for e in artifact.selection.excluded[:3]:
        print(f"  - {e['item']}: {e['reason']}")

    result = run_artifact(artifact, MyAgent())
    print(f"{result.agent_name}: mean score {result.mean_score():.2f}")

    _, _, detections = detect_variants(
        artifact,
        MyAgent(),
        [assume_consensus, noop],
        request.capability_tags(),
        threshold=0.1,
        transforms={"assume_consensus": lambda agent: MyAgent(cautious=False)},
    )
    for d in detections:
        print(
            f"Variant '{d.variant_id}' ({d.kind}, expected {d.expected_direction}): "
            f"effect={d.effect:+.2f} CI95={d.ci95} p={d.p_value:.3g} outcome={d.outcome}"
        )


if __name__ == "__main__":
    main()
