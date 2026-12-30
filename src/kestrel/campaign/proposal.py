"""Let an agent propose a campaign that a person then approves, revises or rejects.

Planning is itself a campaign with one task, so it has the same limits, record and recovery as
other work. The agent answers in text and needs no permission to write, and Kestrel starts Claude
Code without the tools that could. It cannot choose agents,
variables or workspaces: Kestrel fills those in. It asks for what each task must read, run and
contact, and only a person's approval allows that.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from kestrel.api.files import atomic_write_bytes, sha256_bytes
from kestrel.campaign.gate import load_gate
from kestrel.campaign.plan import AgentSpec, Name, Plan
from kestrel.models.common import StrictModel

TASK = "plan/draft"
CLAUDE = "claude-agent-acp"  # Part of the name that Claude Code's adapter reports.
# Claude Code ignores what settings.json allows until a person trusts the folder. It applies the
# local file, which is a person's own, as long as Git does not track it.
SETTINGS = Path(".claude/settings.local.json")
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
   "permissions": {{"read": ["/full/path/data.csv"], "run": ["/full/path/python analysis.py"],
    "network": []}},
   "model": "a model value", "reserve_usd": 1}}]}}]}}
```

Names use letters, digits, dots, dashes and underscores. depends_on names earlier tasks of the \
same investigation. outputs are files the task must create; a task never reuses a name from a task \
it depends on. max_usd limits the campaign, and reserve_usd is held for each attempt. The \
scientist allows in advance whatever a task needs, because every permission request during a task \
is denied. So give each task "permissions". "read" lists full paths of existing files outside its \
own folder. "run" lists each exact command, written as the task must type it, without wildcards or \
shell operators. "network" lists host names. A task may always read and write in its own folder. \
Tell each task in its prompt to use exactly these commands, and name the packages that must \
already be installed. Ask for as little as the task needs. A task may \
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
        if _unclear(command):
            raise ValueError(f"Task {task.id} asks to run {command!r}, which is not one exact "
                             "command without wildcards or shell operators.")
    for host in task.permissions.network:
        if not _HOST.fullmatch(host):
            raise ValueError(f"Task {task.id} asks to contact {host}, which is not a host name.")


def claude_settings(task: ProposedTask) -> str:
    """Claude Code settings that allow a task its own folder and what its plan lists.

    They add to the person's own Claude Code settings. They limit which command the agent may
    run, and not what that command does.
    """
    asked = task.permissions or Permissions()
    allow = ["Read(./**)", "Write(./**)", "Edit(./**)"]
    for name in asked.read:
        for path in dict.fromkeys((Path(name), Path(name).resolve())):
            allow.append(f"Read(/{path}/**)" if path.is_dir() else f"Read(/{path})")
    allow += [f"Bash({command.strip()})" for command in asked.run]
    allow += [f"WebFetch(domain:{host})" for host in asked.network]
    # An agent that could change this file could allow itself anything.
    deny = ["Write(./.claude/**)", "Edit(./.claude/**)", "WebSearch", "Agent"]
    if not asked.network:
        deny.append("WebFetch")  # Denying the tool would also deny the hosts that are allowed.
    # Other modes let Claude decide for itself instead of asking, so nothing would be denied.
    return json.dumps(
        {"permissions": {"defaultMode": "default", "allow": allow, "deny": deny}}, indent=2
    ) + "\n"


def _refuse_unused(path: Path) -> None:
    """Refuse a settings file that Claude Code would ignore, or combine with another one."""
    shared = path.with_name("settings.json")
    if os.path.lexists(shared):
        raise ValueError(f"{shared} already exists, and could allow more. Move it first.")
    folder = next(p for p in path.parents if p.is_dir())
    try:
        listed = subprocess.run(
            ["git", "ls-files", "--", str(path)], cwd=folder, capture_output=True, text=True,
            env={**os.environ, "LC_ALL": "C"}, timeout=30)
    except FileNotFoundError:
        return  # Without Git, nothing can be tracked.
    if listed.returncode and "not a git repository" not in listed.stderr:
        raise ValueError(f"Git could not say whether it tracks {path}: {listed.stderr.strip()}")
    if listed.stdout:
        raise ValueError(f"Git tracks {path}, so Claude Code would ignore what it allows. Run "
                         f"git rm --cached on it first.")


def refuse_changed(workspace: Path, digest: str) -> None:
    """Refuse to start unless the task's settings are still the ones that a person approved."""
    path = workspace / SETTINGS
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"{path} is a link, and approval wrote a file.")
    if not path.is_file():
        raise ValueError(f"{path} is missing. Approval wrote it to limit this task.")
    if sha256_bytes(path.read_bytes()) != digest:
        raise ValueError(f"{path} changed after the plan was approved, so it may allow more.")
    _refuse_unused(path)


@contextmanager
def granted(proposal: Proposal, folder: Path) -> Iterator[dict[str, str]]:
    """Write each task's settings, and take them back if the campaign is not created.

    Yields the SHA-256 of each file by task. Settings that someone else wrote are not replaced.
    """
    settings = {
        f"{item.id}/{task.id}": (
            folder / proposal.id / item.id / task.id / SETTINGS, claude_settings(task).encode())
        for item in proposal.investigations for task in item.tasks
    }
    files = []
    for path, data in settings.values():
        _refuse_unused(path)
        # Claude Code adds its local settings to Git's global excludes only if it writes them.
        files += [(path, data), (path.with_name(".gitignore"), b"*\n")]
    for path, data in files:
        if path.is_symlink() or path.parent.is_symlink() or (
            path.exists() and path.read_bytes() != data
        ):
            raise ValueError(f"{path} already exists, and approval would change it. Move it first.")
    written = []
    try:
        for path, data in files:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                written.append(path)
                atomic_write_bytes(path, data)
        yield {name: sha256_bytes(data) for name, (_, data) in settings.items()}
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise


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
