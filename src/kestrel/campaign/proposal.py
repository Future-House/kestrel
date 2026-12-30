"""Let an agent propose a campaign that a person then approves, revises or rejects.

Planning is itself a campaign with one task, so it has the same limits, record and recovery as
other work. The agent answers in text and needs no permission to write, and Kestrel starts Claude
Code without the tools that could. It cannot choose agents, variables or workspaces: Kestrel fills
those in. It asks for what each task must read, run and contact, and only a person's approval
allows that.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from kestrel.api.files import sha256_bytes
from kestrel.campaign.gate import load_gate
from kestrel.campaign.plan import AgentSpec, Name, Plan
from kestrel.models.common import StrictModel

TASK = "plan/draft"
CLAUDE = "claude-agent-acp"  # Part of the name that Claude Code's adapter reports.
# Characters that would chain commands, or that have a meaning in a permission rule.
_UNSAFE = re.compile(r"[*?()\[\]{}$`;&|<>\\]")
_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)


class Permissions(StrictModel):
    """What a task needs besides its own folder. A person allows it by approving the plan."""

    read: list[str] = Field(default_factory=list)
    run: list[str] = Field(default_factory=list)
    network: list[str] = Field(default_factory=list)


class ProposedTask(StrictModel):
    id: Name
    prompt: str = Field(min_length=1)
    depends_on: list[Name] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    optional_outputs: list[str] = Field(default_factory=list)  # The task succeeds without them.
    check: str | None = None
    model: str | None = Field(default=None, min_length=1)  # None means the agent's default.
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
   "optional_outputs": [],
   "permissions": {{"read": ["/full/path/data.csv"], "run": ["/full/path/python analysis.py"],
    "network": []}},
   "model": "a model value", "reserve_usd": 1}}]}}]}}
```

Names use letters, digits, dots, dashes and underscores. depends_on names earlier tasks of the \
same investigation. "outputs" are files that the task must create, and it fails without them. \
"optional_outputs" are files that it may be unable to create, and it succeeds without them. List \
every file that the scientist asked for in one of the two. For each optional one, say in \
"questions" that it may be missing, and why. A task never reuses a name from a task it depends on. \
max_usd limits the campaign, and reserve_usd is held for each attempt. The \
scientist allows in advance whatever a task needs, because every permission request during a task \
is denied. So give each task "permissions". "read" lists full paths of existing files outside its \
own folder, including any package or program folder in the home folder that a command needs. \
"run" lists each exact command, written as the task must type it, without wildcards, \
shell operators or closing punctuation. "network" lists host names. A task may always read and \
write in its own folder. \
Tell each task in its prompt to use exactly these commands. Put each command on a line of its \
own there, with nothing else on the line, so that no punctuation looks like part of it. Name the \
packages that must already be installed. If you are not sure that one is, tell the task what to do \
without it, and move each file that needs it from "outputs" to "optional_outputs". \
Ask for as little as the task needs. A task may \
have "check", the path of an existing Kestrel verification project in the current folder. Do not \
invent one. If the scientist asks for changes, answer with the whole new plan."""


def instructions(question: str) -> str:
    return INSTRUCTIONS.format(question=question)


def models_note(models: list[dict[str, Any]]) -> str:
    """Tell the planning agent which models its tasks can use, as the agent itself reports them."""
    if not models:
        return "\n\nThis agent offers no choice of model, so leave \"model\" out of every task."
    listed = "\n".join(
        f"- {m['value']}: {m['name']}" + (f". {m['description']}" if m["description"] else "")
        for m in models)
    return ("\n\nGive every task a \"model\", one of the values below. Choose the least costly "
            "one that can do the task well, and say why in the rationale when you need a "
            f"stronger one. Set reserve_usd to suit the model.\n{listed}")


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


def _unclear(text: str) -> bool:
    """Whether a permission could mean more than it shows, as invisible characters would."""
    return not text.strip() or not text.isprintable() or bool(_UNSAFE.search(text))


def _refuse_unclear(task: ProposedTask, private: tuple[Path, ...]) -> None:
    """Refuse permissions that a person could not judge from reading them."""
    if task.permissions is None:
        return
    for name in task.permissions.read:
        path = Path(name)
        if _unclear(name) or not path.is_absolute() or not path.exists():
            raise ValueError(f"Task {task.id} asks to read {name}, which is not the full path of "
                             "an existing file or folder.")
        real = path.resolve()
        if any(real.is_relative_to(p) or p.is_relative_to(real) for p in private):
            raise ValueError(f"Task {task.id} asks to read {name}, which holds the work of other "
                             "tasks. Name the files it needs, or make it depend on those tasks.")
    for command in task.permissions.run:
        try:
            clear = not _unclear(command) and shlex.split(command)
        except ValueError:  # A quotation that does not end.
            clear = False
        if not clear:
            raise ValueError(f"Task {task.id} asks to run {command!r}, which is not one exact "
                             "command without wildcards or shell operators.")
    for host in task.permissions.network:
        if not _HOST.fullmatch(host):
            raise ValueError(f"Task {task.id} asks to contact {host}, which is not a host name.")


def _program(command: str) -> set[Path]:
    """What a command's program must read to start: itself and the Python it belongs to."""
    name = shlex.split(command)[0]
    found = shutil.which(name) if "/" not in name or Path(name).is_absolute() else None
    if found is None:
        return set()
    real = Path(found).resolve()
    folders = {Path(found), real}
    for root in (Path(found).parent.parent, real.parent.parent):
        if (config := root / "pyvenv.cfg").is_file():
            folders.add(root)
            home = re.search(r"^home\s*=\s*(.+)$", config.read_text("utf-8"), re.MULTILINE)
            if home:
                base = Path(home[1].strip()).parent
                folders |= {f for f in (base, base.resolve()) if [*f.glob("lib/python3*")]}
    if [*real.parent.parent.glob("lib/python3*")]:
        folders.add(real.parent.parent)
    return {f for f in folders if not Path.home().is_relative_to(f)}


def sandbox(task: ProposedTask, workspace: Path, private: tuple[Path, ...]) -> dict[str, list[str]]:
    """What the task's commands cannot read, and the exceptions. A person sees it to approve it.

    ``private`` holds the folder that the person named and the store. Outside the hidden folders
    commands can read what the person can, because programs need system files.
    """
    asked = task.permissions or Permissions()
    hidden = {Path.home(), Path.home().resolve(), *private, *(p.resolve() for p in private)}
    if (disks := Path("/Volumes")).is_dir():
        hidden.add(disks)
    named = {p for name in asked.read for p in (Path(name), Path(name).resolve())}
    programs = {p for command in asked.run for p in _program(command)}
    shown = {
        "hidden": hidden, "read": {workspace, workspace.resolve(), *named},
        "programs": {p for p in programs if any(p.is_relative_to(h) for h in hidden)},
    }
    for path in set().union(*shown.values()):
        if re.search(r"[*?\[\]{}]", str(path)):
            raise ValueError(f"Task {task.id} would need {path} in its sandbox, where Claude Code "
                             "would read some of its characters as a wildcard.")
    return {key: sorted(map(str, paths)) for key, paths in shown.items()}


def claude_settings(task: ProposedTask, limits: dict[str, list[str]]) -> dict[str, Any]:
    """Claude Code settings that allow a task its own folder and what its plan lists.

    They add to the person's own Claude Code settings, which can widen them. The rules limit which
    command the agent may run, and ``limits``, from ``sandbox``, what that command can reach.
    """
    asked = task.permissions or Permissions()
    allow = ["Read(./**)", "Write(./**)", "Edit(./**)"]
    for name in asked.read:
        for path in dict.fromkeys((Path(name), Path(name).resolve())):
            allow.append(f"Read(/{path}/**)" if path.is_dir() else f"Read(/{path})")
    allow += [f"Bash({command.strip()})" for command in asked.run]
    allow += [f"WebFetch(domain:{host})" for host in asked.network]
    # Settings and hooks left there would apply to a person who opens Claude Code in the folder.
    deny = ["Write(./.claude/**)", "Edit(./.claude/**)", "WebSearch", "Agent"]
    if not asked.network:
        deny.append("WebFetch")  # Denying the tool would also deny the hosts that are allowed.
    # Other modes let Claude decide for itself instead of asking, so nothing would be denied.
    return {
        "permissions": {"defaultMode": "default", "allow": allow, "deny": deny},
        "sandbox": {
            "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": False,  # Only the commands that the plan lists may run.
            "filesystem": {"denyRead": limits["hidden"],
                           "allowRead": limits["read"] + limits["programs"]},
            "network": {"allowedDomains": asked.network},
        },
    }


def sandboxes(proposal: Proposal, folder: Path, store: Path) -> dict[str, dict[str, list[str]]]:
    """What the commands of each task can read."""
    return {
        f"{item.id}/{task.id}": sandbox(
            task, folder / proposal.id / item.id / task.id, (folder, store))
        for item in proposal.investigations for task in item.tasks}


def settings(proposal: Proposal, folder: Path, store: Path) -> dict[str, dict[str, Any]]:
    """What approval allows each task, in the form that Claude Code reads."""
    limits = sandboxes(proposal, folder, store)
    tasks = [task for item in proposal.investigations for task in item.tasks]
    return {name: claude_settings(task, limits[name])
            for name, task in zip(limits, tasks, strict=True)}


def permissions_note(settings: dict[str, Any]) -> str:
    """Tell a task which commands were approved, because one that differs at all is refused."""
    rules = settings["permissions"]["allow"]
    commands = [rule[len("Bash("):-1] for rule in rules if rule.startswith("Bash(")]
    if commands:
        note = ("The scientist approved only these commands. Type each one exactly as its line "
                "shows, including any final dot, one per call and with nothing added:\n"
                + "\n".join(commands))
    else:
        note = "The scientist approved no commands."
    return (f"\n\n{note}\nKestrel refuses other commands by itself, except simple ones that "
            "only read, such as ls. A refusal is not a decision by the scientist about your work, "
            "so continue with what is allowed. Use your file tools to read and write files, and "
            "test for packages inside an approved script.")


def written_settings(workspace: Path, digest: str) -> dict[str, Any]:
    """The settings that approval wrote to a file, as Kestrel did before it sent them itself."""
    path = workspace / ".claude/settings.local.json"
    data = path.read_bytes() if path.is_file() else b""
    if sha256_bytes(data) != digest:
        raise ValueError(f"{path} is missing, or changed after the plan was approved. Restore it, "
                         "or propose a new plan.")
    return json.loads(data)


def to_plan(
    proposal: Proposal, agent: AgentSpec, folder: Path, store: Path, models: set[str]
) -> Plan:
    """The campaign that approval would create. Raises ValueError if it could not be created.

    ``models`` holds what the agent offered. No task may read ``store`` or the campaign's own
    folder, which hold what other tasks did.
    """
    folder = folder.resolve()
    investigations = []
    for item in proposal.investigations:
        tasks = []
        for task in item.tasks:
            if task.model is not None and task.model not in models:
                raise ValueError(f"Task {task.id} names the model {task.model}, which the agent "
                                 "does not offer.")
            _refuse_unclear(task, (folder / proposal.id, store.resolve()))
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
        tasks = {task.id: task for task in item.tasks}
        for task in item.tasks:
            if task.reserve_usd > proposal.max_usd:
                raise ValueError(f"Task {task.id} reserves more than the campaign's limit.")
            if task.check is not None:  # Nothing is archived until the campaign is created.
                load_gate(task, [tasks[name] for name in task.depends_on], lambda _: "")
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
