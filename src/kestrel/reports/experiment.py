"""Run metadata supplied alongside native trees in an experiment review."""

from typing import Literal

from pydantic import Field, model_validator

from kestrel.models.common import StrictModel


class ExpectedCheck(StrictModel):
    subject: str
    requirement: str
    minimum_events: int = Field(default=1, ge=1)


class RunCost(StrictModel):
    amount: float = Field(ge=0, allow_inf_nan=False)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    kind: Literal["measured", "estimated"]
    source: str = Field(min_length=1)
    comparison_group: str | None = None


class ExperimentRun(StrictModel):
    id: str = Field(min_length=1)
    scenario: str = Field(min_length=1)
    agent: str = Field(min_length=1)
    arm: Literal["advisory", "record-only", "alone"]
    session: str | None = None
    replicate: int = Field(default=1, ge=1)
    status: Literal["completed", "unfinished", "not started"]
    final_check: Literal["passed", "failed", "unavailable"]
    scientific_acceptance: Literal["pending", "accepted", "rejected"] = "pending"
    inputs_unchanged: bool | None = None
    wall_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    error: str | None = None
    trace_issue: str | None = None
    expected_checks: list[ExpectedCheck]
    tokens: dict[str, int] = Field(default_factory=dict)
    cost: RunCost | None = None


class Experiment(StrictModel):
    title: str = Field(min_length=1)
    runs: list[ExperimentRun] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_runs(self):
        ids = [run.id for run in self.runs]
        sessions = [run.session for run in self.runs if run.session]
        if len(ids) != len(set(ids)) or len(sessions) != len(set(sessions)):
            raise ValueError("Experiment run IDs and imported sessions must be unique")
        return self
