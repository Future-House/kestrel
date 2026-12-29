"""Let an agent propose a campaign that a person then approves, revises or rejects.

Planning is itself a campaign with one task, so it has the same limits, record and recovery as
other work. The agent answers in text and needs no permission to write. It cannot choose commands,
variables or workspaces: Kestrel fills those in, and nothing runs until a person approves.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import Field, ValidationError

from kestrel.campaign.gate import load_gate
from kestrel.campaign.plan import AgentSpec, Name, Plan
from kestrel.models.common import StrictModel

TASK = "plan/draft"
_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


class Permissions(StrictModel):
    """What the planning agent says a task needs. Kestrel shows it and grants none of it."""

    read: list[str] = Field(default_factory=list)
    run: list[str] = Field(default_factory=list)
    network: list[str] = Field(default_factory=list)


class ProposedTask(StrictModel):
    id: Name
    prompt: str = Field(min_length=1)
    depends_on: list[Name] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    check: str | None = None
    permissions: Permissions | None = None  # None means that the agent did not say.
    reserve_usd: float = Field(gt=0, allow_inf_nan=False)


class ProposedInvestigation(StrictModel):
    id: Name
    objective: str = Field(min_length=1)
    tasks: list[ProposedTask] = Field(min_length=1)


class Proposal(StrictModel):
    id: Name
    objective: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    questions: list[str] = Field(default_factory=list)
    max_usd: float = Field(gt=0, allow_inf_nan=False)
    max_parallel: int = Field(default=1, gt=0, le=8)
    investigations: list[ProposedInvestigation] = Field(min_length=1)


INSTRUCTIONS = """\
You are planning a research campaign with a scientist. Do not do the research, run commands or \
change files. You may read files in the current folder when they help you plan.

The scientist's request:
{question}

Propose a plan, or ask what you must know first. Separate explanations that compete into separate \
investigations. Give each task one clear job that an agent can finish alone. Each task runs in its \
own empty folder and receives only the output files of the tasks it depends on, so its prompt must \
give the full path of any other file it needs. Prefer few tasks. Say what would count against each \
explanation.

Explain the plan briefly in plain words, then end with one fenced json block:

```json
{{"id": "short-name", "objective": "The question", "rationale": "Why this plan can answer it",
 "questions": ["What the scientist should confirm"], "max_usd": 5, "max_parallel": 2,
 "investigations": [{{"id": "short-name", "objective": "What it tests", "tasks": [
  {{"id": "short-name", "prompt": "Full instructions", "depends_on": [], "outputs": ["file.csv"],
   "permissions": {{"read": ["/full/path/data.csv"], "run": ["python with numpy"], "network": []}},
   "reserve_usd": 1}}]}}]}}
```

Names use letters, digits, dots, dashes and underscores. depends_on names earlier tasks of the \
same investigation. outputs are files the task must create; a task never reuses a name from a task \
it depends on. max_usd limits the campaign, and reserve_usd is held for each attempt. The \
scientist must allow in advance whatever a task needs, because every permission request during a \
task is denied. So give each task "permissions": files or folders outside its own folder that it \
reads, programs it runs, and sites it contacts. Name packages that must already be installed. Ask \
for as little as the task needs. A task may \
have "check", the path of an existing Kestrel verification project in the current folder. Do not \
invent one. If the scientist asks for changes, answer with the whole new plan."""


def instructions(question: str) -> str:
    return INSTRUCTIONS.format(question=question)


def read_reply(reply: str) -> Proposal | None:
    """The last plan in a reply, or None if the agent only wrote to the scientist."""
    blocks = _BLOCK.findall(reply)
    return Proposal.model_validate_json(blocks[-1]) if blocks else None


def explain(error: ValueError) -> str:
    if not isinstance(error, ValidationError):
        return str(error)
    return " ".join(
        f"{'.'.join(map(str, item['loc'])) or 'Request'}: {item['msg']}." for item in error.errors()
    )


def to_plan(proposal: Proposal, agent: AgentSpec, folder: Path) -> Plan:
    """The campaign that approval would create. Raises ValueError if it could not be created."""
    folder = folder.resolve()
    investigations = []
    for item in proposal.investigations:
        tasks = []
        for task in item.tasks:
            check = None
            if task.check is not None:
                check = (folder / task.check).resolve()
                if not check.is_relative_to(folder) or not check.is_file():
                    raise ValueError(f"Check {task.check} of task {task.id} is not in {folder}.")
            tasks.append({
                **task.model_dump(exclude={"check", "permissions"}), "agent": "agent",
                "workspace": str(folder / proposal.id / item.id / task.id),
                **({"check": str(check)} if check else {}),
            })
        investigations.append({"id": item.id, "objective": item.objective, "tasks": tasks})
    plan = Plan.model_validate({
        "schema_version": "kestrel.campaign/v1", "id": proposal.id,
        "objective": proposal.objective, "agents": {"agent": agent.model_dump()},
        "limits": {"max_usd": proposal.max_usd, "max_parallel": proposal.max_parallel},
        "investigations": investigations,
    })
    for item in plan.investigations:
        outputs = {task.id: set(task.outputs) for task in item.tasks}
        for task in item.tasks:
            if task.reserve_usd > proposal.max_usd:
                raise ValueError(f"Task {task.id} reserves more than the campaign's limit.")
            if task.check is not None:  # Nothing is archived until the campaign is created.
                produced = outputs[task.id].union(*(outputs[n] for n in task.depends_on))
                load_gate(task, produced, lambda _: "")
    return plan


def planning(name: str, question: str, agent: AgentSpec, folder: Path, max_usd: float) -> Plan:
    """The one-task campaign in which the agent writes the proposal."""
    investigation, task = TASK.split("/")
    return Plan.model_validate({
        "schema_version": "kestrel.campaign/v1", "id": name, "objective": question,
        "agents": {"agent": agent.model_dump()},
        "limits": {"max_usd": max_usd, "attempt_seconds": 900},
        "investigations": [{"id": investigation, "objective": "Propose a campaign.", "tasks": [{
            "id": task, "prompt": instructions(question), "agent": "agent",
            "workspace": str(folder.resolve()), "reserve_usd": max_usd / 4,
        }]}],
    })
