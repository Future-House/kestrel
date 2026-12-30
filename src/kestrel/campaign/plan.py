"""The declared work of a campaign: investigations, tasks, agents and limits."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import Field, StringConstraints, model_validator

from kestrel.models.common import StrictModel
from kestrel.verification.run import artifact_path

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$", max_length=80)]


class Limits(StrictModel):
    max_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_attempts: int | None = Field(default=None, gt=0)
    attempt_seconds: float = Field(default=3600, gt=0, allow_inf_nan=False)
    max_parallel: int = Field(
        default=1, gt=0, description="Attempts that one run may have in progress at once."
    )


class AgentSpec(StrictModel):
    """A command that speaks ACP over stdio. ``env`` lists variable names, never values."""

    command: list[str] = Field(min_length=1)
    env: list[str] = Field(default_factory=list)


class TaskSpec(StrictModel):
    id: Name
    prompt: str = Field(min_length=1)
    agent: Name
    workspace: str = Field(description="Existing directory, relative to the plan file.")
    depends_on: list[Name] = Field(
        default_factory=list, description="Task IDs in the same investigation."
    )
    outputs: list[str] = Field(
        default_factory=list, description="Files the attempt must create in its workspace."
    )
    optional_outputs: list[str] = Field(
        default_factory=list,
        description="Files that the attempt may be unable to create. It succeeds without them.",
    )
    check: str | None = Field(
        default=None,
        description="Verification project for the outputs, relative to the plan file.",
    )
    on_failed_check: Literal["block", "record"] = Field(
        default="block", description="Whether an unsettled required check holds dependent tasks."
    )
    model: str | None = Field(
        default=None, min_length=1,
        description="A model that the agent offers. Without it the agent uses its default.",
    )
    reserve_usd: float | None = Field(
        default=None, gt=0, allow_inf_nan=False,
        description="Held against max_usd until the attempt's cost is known.",
    )

    @model_validator(mode="after")
    def _outputs(self) -> TaskSpec:
        names = [*self.outputs, *self.optional_outputs]
        for name in names:
            path = artifact_path(name)
            if path is None or path.as_posix() != name:
                raise ValueError(f"Output {name!r} must be a relative path inside the workspace.")
        if len(set(names)) != len(names):
            raise ValueError(f"Task {self.id} declares an output twice.")
        if self.check is None and "on_failed_check" in self.model_fields_set:
            raise ValueError(f"Task {self.id} sets on_failed_check without a check.")
        return self


class InvestigationSpec(StrictModel):
    id: Name
    objective: str = Field(min_length=1)
    tasks: list[TaskSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _order(self) -> InvestigationSpec:
        seen: dict[str, set[str]] = {}
        for task in self.tasks:
            if task.id in seen:
                raise ValueError(f"Task {task.id} appears twice in investigation {self.id}.")
            if missing := set(task.depends_on) - set(seen):
                raise ValueError(
                    f"Task {task.id} depends on {', '.join(sorted(missing))}, "
                    "which must be declared earlier."
                )
            names = {*task.outputs, *task.optional_outputs}
            for name in task.depends_on:
                if shared := seen[name] & names:
                    raise ValueError(
                        f"Task {task.id} would overwrite {', '.join(sorted(shared))} from "
                        f"{name}. Give the new version its own name."
                    )
            seen[task.id] = names
        return self


class Plan(StrictModel):
    schema_version: Literal["kestrel.campaign/v1"]
    id: Name
    objective: str = Field(min_length=1)
    limits: Limits = Field(default_factory=Limits)
    agents: dict[Name, AgentSpec] = Field(min_length=1)
    investigations: list[InvestigationSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _references(self) -> Plan:
        names = [item.id for item in self.investigations]
        if len(set(names)) != len(names):
            raise ValueError("Investigation IDs must be unique.")
        for task in (task for item in self.investigations for task in item.tasks):
            if task.agent not in self.agents:
                raise ValueError(f"Task {task.id} names an undeclared agent, {task.agent}.")
            if self.limits.max_usd is not None and task.reserve_usd is None:
                raise ValueError(f"Task {task.id} needs reserve_usd because max_usd is set.")
        return self


def load_plan(path: Path) -> Plan:
    """Read a plan and make its paths absolute."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{path} is not valid YAML: {error}") from error
    return resolve_plan(data, path.resolve().parent)


def resolve_plan(data: Any, folder: Path) -> Plan:
    """Validate a plan and make its paths, which are relative to ``folder``, absolute."""
    plan = Plan.model_validate(data)
    for item in plan.investigations:
        for task in item.tasks:
            workspace = (folder / task.workspace).resolve()
            if not workspace.is_dir():
                raise ValueError(f"Workspace for task {task.id} does not exist at {workspace}.")
            task.workspace = str(workspace)
            if task.check is not None:
                task.check = str((folder / task.check).resolve())
    return plan
