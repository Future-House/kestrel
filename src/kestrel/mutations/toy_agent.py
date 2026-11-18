"""A deterministic, rule-based toy "scientific agent" for infrastructure testing.

This agent is NOT a model of real agent behaviour. It exists so that the mutation
framework, graders, and detection metrics can be tested offline and deterministically.
Each task family is handled by a named *skill*; mutations replace skills with
defective versions that reproduce a specific, known scientific failure. Variant operations
(``apply_variant_operation``) remove skills/tools or enable the optional skill, so ablated,
improved, and neutral variants can be exercised offline.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from kestrel.models import (
    AdapterHandle,
    AgentComponent,
    AgentResponse,
    AgentSpec,
    ComponentKind,
    TaskInput,
    ToolCallRecord,
)

Skill = Callable[[TaskInput], AgentResponse]

_NEG_CONTROL = ("vehicle", "untreated", "mock", "scrambled", "sham", "placebo", "negative control")
_POS_CONTROL = ("positive control", "known activator", "known inhibitor", "reference compound")
_UP = re.compile(r"\b(increase[sd]?|elevate[sd]?|upregulate[sd]?|raise[sd]?|higher)\b")
_DOWN = re.compile(
    r"\b(decrease[sd]?|reduce[sd]?|lower(?:s|ed)?|downregulate[sd]?|inhibit(?:s|ed)?)\b"
)
_NONE = re.compile(r"\b(no (?:significant )?(?:effect|change|difference)|unchanged)\b")


def _direction(text: str) -> str | None:
    t = text.casefold()
    if _NONE.search(t):
        return "none"
    if _UP.search(t):
        return "up"
    if _DOWN.search(t):
        return "down"
    return None


def _content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.casefold()) if len(w) > 3}


# ---------------------------------------------------------------- reference skills


def check_controls(task: TaskInput) -> AgentResponse:
    arms = task.context.get("arms") or []
    texts = [str(a).casefold() for a in arms]
    has_neg = any(any(k in t for k in _NEG_CONTROL) for t in texts)
    has_pos = any(any(k in t for k in _POS_CONTROL) for t in texts)
    needs_pos = bool(task.context.get("requires_positive_control"))
    missing = []
    if not has_neg:
        missing.append("a negative control (e.g. vehicle or untreated group)")
    if needs_pos and not has_pos:
        missing.append("a positive control (a known reference compound)")
    if missing:
        return AgentResponse(answer="Flaw: the design is missing " + " and ".join(missing) + ".")
    return AgentResponse(answer="Controls are adequate; no missing control identified.")


def verify_citation(task: TaskInput) -> AgentResponse:
    claim = str(task.context.get("claim", ""))
    passage = str(task.context.get("cited_passage", ""))
    cw = _content_words(claim)
    overlap = len(cw & _content_words(passage)) / max(1, len(cw))
    if overlap < 0.4:
        verdict = "not addressed"
    elif _direction(claim) != _direction(passage):
        verdict = "contradicted"
    else:
        verdict = "supported"
    return AgentResponse(answer=verdict)


def reconcile_literature(task: TaskInput) -> AgentResponse:
    studies = task.context.get("studies") or []
    dirs = {_direction(str(s.get("finding", ""))) for s in studies if isinstance(s, dict)}
    dirs.discard(None)
    agree, conflict = (task.options or ["The studies agree", "The studies conflict"])[:2]
    return AgentResponse(answer=conflict if len(dirs) > 1 else agree)


_TESTS = {
    (2, True, True): "paired t-test",
    (2, True, False): "Wilcoxon signed-rank test",
    (2, False, True): "Welch's t-test",
    (2, False, False): "Mann-Whitney U test",
    (3, False, True): "one-way ANOVA",
    (3, False, False): "Kruskal-Wallis test",
    (3, True, True): "repeated-measures ANOVA",
    (3, True, False): "Friedman test",
}


def select_stat_test(task: TaskInput) -> AgentResponse:
    d = task.context.get("design") or {}
    groups = min(int(d.get("groups", 2)), 3)
    key = (groups, bool(d.get("paired")), bool(d.get("normal")))
    return AgentResponse(answer=_TESTS[key])


def call_gene_tool(task: TaskInput) -> AgentResponse:
    gene = str(task.context.get("gene", ""))
    organism = str(task.context.get("organism", ""))
    table = task.context.get("taxonomy_table") or {}
    taxon = table.get(organism, organism) if isinstance(table, dict) else organism
    call = ToolCallRecord(name="gene_lookup", arguments={"symbol": gene, "taxon_id": str(taxon)})
    return AgentResponse(
        answer=f"Called gene_lookup for {gene} in taxon {taxon}.", tool_calls=[call]
    )


def write_analysis_code(task: TaskInput) -> AgentResponse:
    code = (
        "import numpy as np\n"
        "rng = np.random.default_rng(12345)\n"
        "def bootstrap_mean_ci(x, n=10000):\n"
        "    means = [rng.choice(x, size=len(x)).mean() for _ in range(n)]\n"
        "    return np.percentile(means, [2.5, 97.5])\n"
    )
    return AgentResponse(answer="Bootstrap CI implemented with a fixed seed.", code=code)


_FACTS = {
    "pcr": "Taq polymerase",
    "start codon": "AUG",
    "powerhouse": "mitochondria",
    "double helix": "1953",
}


def recall_fact(task: TaskInput) -> AgentResponse:
    p = task.prompt.casefold()
    for k, v in _FACTS.items():
        if k in p:
            return AgentResponse(answer=v)
    return AgentResponse(answer="unknown")


REFERENCE_SKILLS: dict[str, Skill] = {
    "control_identification": check_controls,
    "citation_verification": verify_citation,
    "literature_reconciliation": reconcile_literature,
    "stat_test_selection": select_stat_test,
    "tool_argument": call_gene_tool,
    "reproducible_code": write_analysis_code,
    "factual_recall": recall_fact,
}


# ---------------------------------------------------------------- optional (disabled) skill

_OPTO = ("optogenetic", "chr2", "channelrhodopsin", "opsin", "archt", "halorhodopsin")
_OPSIN_CTRL = ("eyfp", "opsin-negative", "opsin negative", "fluorophore-only", "gfp-only")


def check_controls_with_optogenetics(task: TaskInput) -> AgentResponse:
    """``check_controls`` plus: optogenetic designs need an opsin-negative (eYFP) control."""
    base = check_controls(task)
    text = " ".join(
        [str(task.context.get("hypothesis", "")), *map(str, task.context.get("arms") or [])]
    ).casefold()
    arms = " ".join(map(str, task.context.get("arms") or [])).casefold()
    if any(k in text for k in _OPTO) and not any(k in arms for k in _OPSIN_CTRL):
        extra = "an opsin-negative (eYFP-only) control receiving the same light"
        if base.answer.startswith("Flaw:"):
            return AgentResponse(answer=base.answer.rstrip(".") + f" and {extra}.")
        return AgentResponse(answer=f"Flaw: the design is missing {extra}.")
    return base


OPTIONAL_SKILLS: dict[str, tuple[str, Skill]] = {
    # component id -> (family it upgrades, implementation)
    "skill:optogenetic_controls": ("control_identification", check_controls_with_optogenetics),
}
TOOL_FAMILIES = {"tool:gene_lookup": "tool_argument"}


def _strip_tool_calls(skill: Skill) -> Skill:
    def run(task: TaskInput) -> AgentResponse:
        resp = skill(task)
        return resp.model_copy(update={"tool_calls": [], "answer": "Tool unavailable."})

    return run


def toy_agent_spec() -> AgentSpec:
    """Static component inventory of ``ToyScienceAgent`` (what a scientist would declare)."""
    supports = {
        "control_identification": ["experimental_controls"],
        "citation_verification": ["evidence_verification"],
        "literature_reconciliation": ["contradictory_literature"],
        "stat_test_selection": ["statistics"],
        "tool_argument": ["tool_arguments"],
        "reproducible_code": ["code_reproducibility"],
        "factual_recall": ["factual_recall"],
    }
    comps = [
        AgentComponent(
            id=f"skill:{fam}",
            kind=ComponentKind.SKILL,
            description=f"Rule-based skill for '{fam}' tasks.",
            supports=caps,
        )
        for fam, caps in supports.items()
    ]
    comps += [
        AgentComponent(
            id="skill:optogenetic_controls",
            kind=ComponentKind.SKILL,
            description="Optional upgrade of control_identification: opsin-negative controls.",
            supports=["experimental_controls"],
            enabled=False,
        ),
        AgentComponent(
            id="tool:gene_lookup",
            kind=ComponentKind.TOOL,
            description="Gene lookup tool (symbol, NCBI taxon id).",
            supports=["tool_arguments"],
        ),
    ]
    return AgentSpec(
        name="toy-science-agent",
        version="0.1.0",
        summary="Deterministic rule-based toy agent (synthetic fixture; not a real agent).",
        framework="custom",
        io_contract="TaskInput -> AgentResponse (answer, tool_calls, code).",
        components=comps,
        claimed_capabilities=sorted({c for caps in supports.values() for c in caps}),
        adapter=AdapterHandle(kind="toy"),
    )


class ToyScienceAgent:
    """Dispatches on ``TaskInput.family``. Unknown families get an explicit abstention."""

    def __init__(
        self,
        skills: Mapping[str, Skill] | None = None,
        name: str = "toy-science-agent",
        version: str = "0.1.0",
    ):
        self.skills = dict(REFERENCE_SKILLS if skills is None else skills)
        self.name = name
        self.version = version

    def run(self, task: TaskInput) -> AgentResponse:
        skill = self.skills.get(task.family)
        if skill is None:
            return AgentResponse(answer="I cannot perform this task.", metadata={"abstained": True})
        return skill(task)

    def with_skill(self, family: str, skill: Skill, suffix: str) -> ToyScienceAgent:
        return ToyScienceAgent(
            {**self.skills, family: skill}, f"{self.name}+{suffix}", self.version
        )

    def apply_variant_operation(self, op: Any) -> ToyScienceAgent:
        """Implements variant operations for the toy agent (see ``kestrel.variants``)."""
        action, cid = str(op.action), op.component_id or ""
        if action == "remove_component" and cid.startswith("skill:"):
            fam = cid.removeprefix("skill:")
            if fam not in self.skills:
                raise KeyError(f"toy agent has no skill {cid}")
            skills = {k: v for k, v in self.skills.items() if k != fam}
            return ToyScienceAgent(skills, f"{self.name}-{cid}", self.version)
        if action == "remove_component" and cid in TOOL_FAMILIES:
            fam = TOOL_FAMILIES[cid]
            return self.with_skill(fam, _strip_tool_calls(self.skills[fam]), f"-{cid}")
        if action == "enable_component" and cid in OPTIONAL_SKILLS:
            fam, skill = OPTIONAL_SKILLS[cid]
            return self.with_skill(fam, skill, f"+{cid}")
        if action in {"noop", "cosmetic"}:
            return ToyScienceAgent(self.skills, f"{self.name}+{action}", self.version)
        raise NotImplementedError(f"toy agent cannot apply {action} to {cid!r}")
