"""Watch labllm tasks against a declared plan, from outside and read-only.

Each poll writes one small JSON snapshot per task and audits the snapshots with Kestrel's
verification types. A finding is appended to ``findings.jsonl`` when its status or detail changes.
The output directory can be passed again to continue after a restart.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from kestrel.api.files import atomic_write_text
from kestrel.integrations.labllm_tasks import Case, TaskData, TaskReading, read_task
from kestrel.models.common import StrictModel
from kestrel.verification import (
    Audit,
    Finding,
    Project,
    Protocol,
    Requirement,
    Result,
    Status,
    Subject,
    Verifier,
    audit,
)

Text = Annotated[str, Field(min_length=1)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
#: A finding lists this many cases. The snapshot holds all of them.
_LISTED = 20


class PlannedArm(StrictModel):
    models: dict[Text, Text] = Field(min_length=1, description="provider/name, by role.")
    tasks: list[Text] = Field(min_length=1, description="One task folder per replicate.")
    ceiling_usd_per_pass: float = Field(gt=0, allow_inf_nan=False)


class Registration(StrictModel):
    path: Text
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class WatchPlan(StrictModel):
    """What the tasks should be. Relative paths start at the plan's directory."""

    schema_version: Literal["kestrel.task_watch/v1"] = "kestrel.task_watch/v1"
    objective: Text
    kind: Text
    kind_version: Text
    cases: list[Text] = Field(min_length=1)
    arms: dict[Identifier, PlannedArm] = Field(min_length=1)
    allowed_models: dict[Text, list[Text]] = Field(
        default_factory=dict, description="The only models a restricted role may use."
    )
    stall_after_seconds: float = Field(gt=0, allow_inf_nan=False)
    registration: Registration
    comparison: Text | None = Field(default=None, description="A comparison file made later.")

    @model_validator(mode="after")
    def _consistent(self) -> WatchPlan:
        if len(set(self.cases)) != len(self.cases):
            raise ValueError("cases must be unique")
        folders = [folder for arm in self.arms.values() for folder in arm.tasks]
        if len(set(folders)) != len(folders):
            raise ValueError("each task folder must belong to one replicate")
        for name, arm in self.arms.items():
            for role, allowed in self.allowed_models.items():
                if role in arm.models and arm.models[role] not in allowed:
                    raise ValueError(f"arm {name!r} plans a model that {role!r} does not allow")
        return self

    def tasks(self) -> dict[str, tuple[str, str]]:
        """The arm and folder of each task, by task id."""
        return {
            f"{name}-r{number}": (name, folder)
            for name, arm in self.arms.items()
            for number, folder in enumerate(arm.tasks, 1)
        }


class TaskSnapshot(StrictModel):
    """One task as last read, with what only the watcher can know about it."""

    arm: str
    reading: TaskReading
    seen_before: bool = Field(description="Whether an earlier poll read this task.")
    changed_at: AwareDatetime = Field(description="When a poll last found new progress.")
    quiet: bool = Field(description="Whether that is longer ago than the plan's stall time.")

    def finished(self, cases: list[str]) -> bool:
        data = self.reading.data
        return (
            self.reading.state == "ok"
            and data is not None
            and not self.reading.held
            and bool(data.passes)
            and data.passes[-1].ended
            and not _without_ending(data, cases)
        )


class ComparisonState(StrictModel):
    state: Literal["waiting", "absent", "incomplete", "failed", "error", "written", "changed"]
    detail: str | None = None


class StudySnapshot(StrictModel):
    """What the watcher observed across tasks."""

    registration_sha256: str | None
    registration_before_outcomes_at: AwareDatetime | None
    outcomes_exist: bool | None = Field(description="Null when some task could not be read.")
    versions: dict[str, dict[str, list[str]]] = Field(description="By field, value, then task.")
    comparison: ComparisonState | None


class Change(StrictModel):
    observed_at: AwareDatetime
    finding: Finding


class _State(StrictModel):
    schema_version: Literal["kestrel.task_watch_state/v1"] = "kestrel.task_watch_state/v1"
    plan_sha256: str
    registration_before_outcomes_at: AwareDatetime | None = None


def _names(names: list[str]) -> str:
    shown = ", ".join(names[:_LISTED])
    return shown if len(names) <= _LISTED else f"{shown} and {len(names) - _LISTED} more"


def _without_ending(data: TaskData, cases: list[str]) -> list[str]:
    ended = {case.key for case in data.cases if case.ended}
    return [case for case in cases if case not in ended]


# Checks. Each reads only the plan and a snapshot, so an audit of saved files repeats them. The
# detail of a pending result has no counts, because a changed detail is recorded as a new finding.


def _readable(plan: WatchPlan, task: TaskSnapshot) -> Result:
    reading = task.reading
    if reading.state == "ok":
        return Result(status=Status.PASSED, detail="The task database was read.")
    if reading.state == "absent" and task.seen_before:
        return Result(
            status=Status.ERROR,
            detail="The task was read earlier, and its database is now gone.",
            next_action="Find out who moved or deleted the task folder.",
        )
    if reading.state in ("absent", "empty"):
        return Result(status=Status.PENDING, detail="The task has not started.")
    if reading.state == "busy":
        used = (
            "Other findings use the last successful read."
            if reading.data
            else "It has not been read yet."
        )
        return Result(
            status=Status.UNVERIFIED, detail=f"A write in progress blocked this read. {used}"
        )
    if reading.state == "needs_repair":
        return Result(
            status=Status.ERROR,
            detail="A pass stopped in the middle of a write, so the database cannot be read "
            "without changing it.",
            next_action="Open the task once with labllm, which repairs it.",
        )
    return Result(status=Status.ERROR, detail=reading.detail or "The task could not be read.")


def _models(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    expected = plan.arms[task.arm].models
    wrong = []
    for one in data.passes:
        for role in sorted(expected.keys() | one.models.keys()):
            planned, used = expected.get(role), one.models.get(role)
            allowed = plan.allowed_models.get(role)
            if used is not None and allowed is not None and used not in allowed:
                wrong.append(
                    f"Pass {one.pass_id} used {used} as {role}, which is restricted to "
                    f"{', '.join(allowed)}."
                )
            elif used != planned:
                wrong.append(
                    f"Pass {one.pass_id} used {used or 'no model'} as {role}, and the plan names "
                    f"{planned or 'no such role'}."
                )
    if wrong:
        return Result(
            status=Status.FAILED,
            detail=" ".join(wrong),
            next_action="Decide whether this task can stand for its arm.",
        )
    return Result(status=Status.PASSED, detail="Every pass used the planned model in each role.")


def _kind(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    wrong = [
        f"Pass {p.pass_id} ran version {p.kind_version}."
        for p in data.passes
        if p.kind_version != plan.kind_version
    ]
    if data.other_kinds:
        wrong.append(f"The task also holds passes of {', '.join(data.other_kinds)}.")
    if wrong:
        return Result(
            status=Status.FAILED,
            detail=f"The plan names {plan.kind} version {plan.kind_version}. " + " ".join(wrong),
        )
    return Result(
        status=Status.PASSED, detail=f"Every pass ran {plan.kind} version {plan.kind_version}."
    )


def _spend(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    limit = plan.arms[task.arm].ceiling_usd_per_pass
    over, unknown = [], []
    for one in data.passes:
        if one.ceiling_usd > limit:
            over.append(
                f"Pass {one.pass_id} was allowed ${one.ceiling_usd:g}, above the planned ceiling "
                f"of ${limit:g}."
            )
        known = one.unit_spend_usd if one.spent_usd is None else one.spent_usd
        if known > min(limit, one.ceiling_usd):
            least = "at least " if one.spent_usd is None else ""
            over.append(
                f"Pass {one.pass_id} spent {least}${known:.4f}, above its ceiling of "
                f"${min(limit, one.ceiling_usd):g}."
            )
        elif one.spent_usd is None:
            unknown.append(str(one.pass_id))
    if over:
        return Result(status=Status.FAILED, detail=" ".join(over))
    if unknown:
        return Result(
            # A pass that lost its process never records its spend.
            status=Status.PENDING if task.reading.held else Status.UNVERIFIED,
            detail=f"The spend of pass {_names(unknown)} is not recorded, so it is unknown.",
        )
    spent = "; ".join(f"pass {p.pass_id} ${p.spent_usd:.4f}" for p in data.passes)
    return Result(
        status=Status.PASSED, detail=f"Recorded spend is within the ceiling of ${limit:g}: {spent}."
    )


def _passes(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    last = data.passes[-1]
    broken = {}
    for one in data.passes:
        if one.stopped is not None:
            broken[one.pass_id] = f"Pass {one.pass_id} stopped with {one.stopped}."
        elif not one.ended and (one is not last or not task.reading.held):
            broken[one.pass_id] = (
                f"Pass {one.pass_id} recorded no end, and no process is running it."
            )
    missing = _without_ending(data, plan.cases)
    said = " ".join(broken.values())
    if broken and not missing:
        later: dict[int, int] = {}
        for case in data.cases:
            if case.key in plan.cases and case.pass_id > min(broken):
                later[case.pass_id] = later.get(case.pass_id, 0) + 1
        how = "".join(
            f" Pass {number} then gave {count} of the {len(plan.cases)} planned cases an ending."
            for number, count in sorted(later.items())
        )
        return Result(
            status=Status.PASSED, detail=f"{said}{how} Every planned case now has an ending."
        )
    if broken and not task.reading.held:
        return Result(
            status=Status.FAILED,
            detail=f"{said} Planned cases remain without an ending.",
            next_action="Decide whether to run another pass over the remaining cases.",
        )
    if not last.ended or broken:
        return Result(status=Status.PENDING, detail=f"{said} A process holds the task.".strip())
    return Result(status=Status.PASSED, detail="Every pass reached the end of its cases.")


def _coverage(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    planned = set(plan.cases)
    unexpected = [case.key for case in data.cases if case.key not in planned]
    missing = _without_ending(data, plan.cases)
    problems = []
    if unexpected:
        problems.append(f"Cases outside the plan: {_names(unexpected)}.")
    if missing and not task.reading.held:
        latest = {case.key: case.ending for case in data.cases}
        named = [f"{key} ({latest.get(key, 'not run')})" for key in missing]
        problems.append(f"Planned cases without an ending: {_names(named)}.")
    if problems:
        return Result(status=Status.FAILED, detail=" ".join(problems))
    if missing:
        return Result(
            status=Status.PENDING,
            detail="Some planned cases have no ending yet, and a process holds the task.",
        )
    return Result(
        status=Status.PASSED, detail=f"All {len(plan.cases)} planned cases have an ending."
    )


def _progress(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    if not task.reading.held:
        return Result(status=Status.NOT_APPLICABLE, detail="No process holds the task.")
    if task.quiet:
        since = task.changed_at.isoformat(timespec="seconds")
        return Result(
            status=Status.REQUIRES_REVIEW,
            detail=f"Possibly stalled: a process holds the task, and no progress was seen since "
            f"{since}, longer than {plan.stall_after_seconds:g} s. One slow case looks the same.",
        )
    return Result(
        status=Status.PASSED, detail=f"Progress was seen within {plan.stall_after_seconds:g} s."
    )


def _endings(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    groups: list[tuple[str, list[Case]]] = [
        (ending, [case for case in data.cases if case.ending == ending])
        for ending in ("refused", "unsettled", "dropped")
    ]
    said = [
        f"{name.capitalize()}: {_names([c.key for c in cases])}." for name, cases in groups if cases
    ]
    if said:
        return Result(
            status=Status.REQUIRES_REVIEW,
            detail=" ".join(said) + " These are results of the run. The snapshot has any reasons.",
        )
    if _without_ending(data, plan.cases):
        return Result(status=Status.PENDING, detail="Every ending recorded so far is settled.")
    return Result(status=Status.PASSED, detail="Every planned case settled.")


def _answer_checks(plan: WatchPlan, task: TaskSnapshot, data: TaskData) -> Result:
    if data.failed_checks:
        named = [f"{c.key} failed {c.name} in pass {c.pass_id}" for c in data.failed_checks]
        return Result(
            status=Status.REQUIRES_REVIEW,
            detail=f"{_names(named)}. The snapshot has the start of each message.",
        )
    if _without_ending(data, plan.cases):
        return Result(status=Status.PENDING, detail="No recorded answer check has failed so far.")
    return Result(status=Status.PASSED, detail="No recorded answer check failed.")


def _versions(plan: WatchPlan, study: StudySnapshot) -> Result:
    if not any(study.versions.values()):
        return Result(status=Status.PENDING, detail="No pass has started.")
    different = [
        f"{field} is "
        + ", ".join(f"{value} in {_names(tasks)}" for value, tasks in sorted(values.items()))
        + "."
        for field, values in study.versions.items()
        if len(values) > 1
    ]
    if different:
        return Result(status=Status.REQUIRES_REVIEW, detail=" ".join(different))
    return Result(status=Status.PASSED, detail="All passes read so far ran the same versions.")


def _registration(plan: WatchPlan, study: StudySnapshot) -> Result:
    if study.registration_sha256 is None:
        return Result.missing_evidence("The registration file could not be read.")
    if study.registration_sha256 != plan.registration.sha256:
        return Result(
            status=Status.FAILED,
            detail=f"The registration file has SHA-256 {study.registration_sha256}, which is not "
            "the planned one.",
        )
    return Result(status=Status.PASSED, detail="The registration file has the planned SHA-256.")


def _order(plan: WatchPlan, study: StudySnapshot) -> Result:
    if (seen := study.registration_before_outcomes_at) is not None:
        return Result(
            status=Status.PASSED,
            detail=f"The planned registration file was seen at {seen.isoformat(timespec='seconds')}"
            ", when no planned task had an outcome.",
        )
    if study.outcomes_exist:
        return Result.missing_evidence(
            "Outcomes already existed when the watcher first saw the planned registration file. "
            "The task database has no times, so the order cannot be established."
        )
    return Result(
        status=Status.PENDING, detail="The registration was not yet seen ahead of the outcomes."
    )


def _comparison(plan: WatchPlan, study: StudySnapshot) -> Result:
    comparison = study.comparison
    if comparison is None or comparison.state == "waiting":
        return Result(status=Status.PENDING, detail="Some planned task has not finished.")
    status, detail = {
        "absent": (Status.PENDING, "The tasks finished. The comparison file does not exist yet."),
        "incomplete": (Status.PENDING, "The comparison file is not complete JSON yet."),
        "failed": (Status.FAILED, "The comparison file was refused."),
        "error": (Status.ERROR, "The comparison report could not be made."),
        "written": (Status.PASSED, "The comparison report covers the planned arms and cases."),
        "changed": (
            Status.REQUIRES_REVIEW,
            "The comparison file changed after the report was made. Remove the comparison "
            "directory to make it again.",
        ),
    }[comparison.state]
    if comparison.state == "written" and comparison.detail:
        return Result(
            status=Status.REQUIRES_REVIEW, detail=f"The report was made. {comparison.detail}"
        )
    return Result(status=status, detail=" ".join(filter(None, (detail, comparison.detail))))


def _task_verifier(
    check: Callable[[WatchPlan, TaskSnapshot, TaskData], Result], limitation: str
) -> Verifier:
    def run(inputs: Mapping[str, bytes]) -> Result:
        plan = WatchPlan.model_validate_json(inputs["plan"])
        task = TaskSnapshot.model_validate_json(inputs["task"])
        data = task.reading.data
        if data is not None and data.passes:
            return check(plan, task, data)
        started = task.seen_before or task.reading.state not in ("ok", "absent", "empty")
        if data is None and started:
            return Result.missing_evidence("The task has no current reading.")
        return Result(status=Status.PENDING, detail="No pass has started.")

    return Verifier("deterministic", ("plan", "task"), limitation, run)


def _readable_verifier(inputs: Mapping[str, bytes]) -> Result:
    return _readable(
        WatchPlan.model_validate_json(inputs["plan"]),
        TaskSnapshot.model_validate_json(inputs["task"]),
    )


def _study_verifier(
    check: Callable[[WatchPlan, StudySnapshot], Result], limitation: str
) -> Verifier:
    def run(inputs: Mapping[str, bytes]) -> Result:
        return check(
            WatchPlan.model_validate_json(inputs["plan"]),
            StudySnapshot.model_validate_json(inputs["study"]),
        )

    return Verifier("deterministic", ("plan", "study"), limitation, run)


#: Pass this to ``kestrel audit --registry`` to repeat the checks on saved snapshots.
REGISTRY: Mapping[str, Verifier] = MappingProxyType(
    {
        "labllm_readable/v1": Verifier(
            "deterministic",
            ("plan", "task"),
            "Says whether one read succeeded, not whether the run is correct.",
            _readable_verifier,
        ),
        "labllm_models/v1": _task_verifier(
            _models, "Compares recorded provider and model names. Other settings are not compared."
        ),
        "labllm_kind/v1": _task_verifier(_kind, "Compares the recorded version label only."),
        "labllm_spend/v1": _task_verifier(
            _spend, "Uses the spend labllm recorded, not a provider invoice."
        ),
        "labllm_passes/v1": _task_verifier(
            _passes, "Knows a pass ended only from what labllm recorded."
        ),
        "labllm_coverage/v1": _task_verifier(
            _coverage, "Checks that an ending exists, not that an answer is right."
        ),
        "labllm_progress/v1": _task_verifier(
            _progress, "The database has no times, so progress is dated by the watcher's polls."
        ),
        "labllm_endings/v1": _task_verifier(
            _endings, "Lists endings as recorded. It does not judge answers."
        ),
        "labllm_answer_checks/v1": _task_verifier(
            _answer_checks, "Reports the task's own checks. It does not repeat them."
        ),
        "labllm_versions/v1": _study_verifier(_versions, "Compares recorded version labels only."),
        "labllm_registration/v1": _study_verifier(
            _registration, "Compares bytes. It does not read what was registered."
        ),
        "labllm_registration_order/v1": _study_verifier(
            _order, "Covers the planned task folders only, from the watcher's first poll."
        ),
        "labllm_comparison/v1": _study_verifier(
            _comparison, "Says whether the report was made. The report holds the results."
        ),
    }
)

_REQUIREMENTS = (
    ("task-readable", "harness", "labllm_readable", "The task database must be readable."),
    ("planned-models", "harness", "labllm_models", "Each role must use its planned model."),
    ("planned-kind", "harness", "labllm_kind", "Each pass must run the planned kind version."),
    ("spend-within-ceiling", "harness", "labllm_spend", "No pass may spend above its ceiling."),
    (
        "passes-complete",
        "harness",
        "labllm_passes",
        "A pass that stops must be followed by an ending for every planned case.",
    ),
    ("cases-ended", "harness", "labllm_coverage", "The planned cases alone must have an ending."),
    ("progress", "harness", "labllm_progress", "A held task should keep making progress."),
    (
        "endings-reviewed",
        "results",
        "labllm_endings",
        "Refused, unsettled and dropped cases need review.",
    ),
    ("answer-checks", "results", "labllm_answer_checks", "Failed answer checks need review."),
    ("versions-agree", "study", "labllm_versions", "Tasks should run the same versions."),
    (
        "registration-digest",
        "study",
        "labllm_registration",
        "The registration must be the planned file.",
    ),
    (
        "registration-order",
        "study",
        "labllm_registration_order",
        "The registration must exist before any outcome.",
    ),
    (
        "comparison-report",
        "study",
        "labllm_comparison",
        "The planned comparison must be reported once the tasks finish.",
    ),
)


def _project(plan: WatchPlan) -> Project:
    subjects = []
    for task in plan.tasks():
        evidence = {"plan": "plan.json", "task": f"snapshots/{task}.json"}
        subjects += [
            Subject(id=task, kind="harness", evidence=evidence),
            Subject(id=f"{task} results", kind="results", evidence=evidence),
        ]
    study = {"plan": "plan.json", "study": "snapshots/study/study.json"}
    return Project(
        schema_version="kestrel.verification_project/v1",
        objective=plan.objective,
        protocol=Protocol(
            id="labllm-task-watch",
            version=1,
            requirements=[
                Requirement(id=name, applies_to=kind, verifier=f"{verifier}/v1", obligation=duty)
                for name, kind, verifier, duty in _REQUIREMENTS
                if name != "comparison-report" or plan.comparison
            ],
        ),
        subjects=[*subjects, Subject(id="study", kind="study", evidence=study)],
    )


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class Watcher:
    """Polls the planned tasks and keeps what it found in ``out``.

    ``out`` must be new, or the output of a watch of the same plan. ``importer`` names trusted
    code that reads the comparison file; a plan cannot name it.
    """

    def __init__(
        self,
        plan_path: Path,
        out: Path,
        *,
        importer: str | None = None,
        figures: bool = True,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        raw = plan_path.read_bytes()
        self.plan = WatchPlan.model_validate_json(raw)
        self._root = plan_path.resolve().parent
        self._folders = {
            task: (arm, self._root / folder) for task, (arm, folder) in self.plan.tasks().items()
        }
        self._out, self._now = out.resolve(), now
        self._importer, self._figures = importer, figures
        for _, folder in self._folders.values():
            if self._out.is_relative_to(folder.resolve()):
                raise ValueError("--out must be outside every task folder")
        self._open(raw)
        self._refused: dict[str, ComparisonState] = {}
        self.finished = False

    def _open(self, plan: bytes) -> None:
        digest = hashlib.sha256(plan).hexdigest()
        state = self._out / "state.json"
        if self._out.exists():
            if not state.is_file():
                raise ValueError(f"{self._out} exists and is not a watch directory")
            self._state = _State.model_validate_json(state.read_bytes())
            if self._state.plan_sha256 != digest:
                raise ValueError(f"{self._out} belongs to a watch of a different plan")
        else:
            (self._out / "snapshots" / "study").mkdir(parents=True)
            self._state = _State(plan_sha256=digest)
        self._lock = (self._out / ".lock").open("w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._lock.close()
            raise ValueError(f"Another watcher is using {self._out}") from exc
        atomic_write_text(self._out / "plan.json", plan.decode("utf-8"))
        self._project = _project(self.plan)
        self._write("kestrel.verify.json", self._project)
        # Written last: a directory without it was never a complete watch.
        self._write("state.json", self._state)
        self._last = self._recorded()

    def close(self) -> None:
        """Let another watcher use the output directory."""
        self._lock.close()

    def _write(self, name: str, model: StrictModel) -> None:
        atomic_write_text(self._out / name, model.model_dump_json(indent=2) + "\n")

    def _recorded(self) -> dict[tuple[str, str], tuple[Status, str]]:
        """The last recorded state of each finding, dropping a line cut short by a crash."""
        path = self._out / "findings.jsonl"
        data = path.read_bytes() if path.exists() else b""
        whole = data[: data.rfind(b"\n") + 1]
        if whole != data:
            with path.open("r+b") as stream:
                stream.truncate(len(whole))
        found = (Change.model_validate_json(line).finding for line in whole.splitlines())
        return {(f.subject_id, f.requirement.id): (f.status, f.detail) for f in found}

    def _task(self, task: str, now: datetime) -> TaskSnapshot:
        arm, folder = self._folders[task]
        reading = read_task(folder, self.plan.kind)
        path = self._out / "snapshots" / f"{task}.json"
        old = TaskSnapshot.model_validate_json(path.read_bytes()) if path.exists() else None
        seen = old is not None and (old.seen_before or old.reading.data is not None)
        if reading.state == "busy" and old is not None:
            reading = reading.model_copy(update={"data": old.reading.data})
        changed = now
        if old is not None and _moves(old.reading) == _moves(reading):
            changed = old.changed_at
        quiet = (now - changed).total_seconds() > self.plan.stall_after_seconds
        return TaskSnapshot(
            arm=arm, reading=reading, seen_before=seen, changed_at=changed, quiet=quiet
        )

    def poll(self) -> list[Change]:
        """Read everything once and return the findings that changed."""
        now = self._now()
        # Read before the tasks: only then does a task without outcomes show the order.
        registration = _digest(self._root / self.plan.registration.path)
        tasks = {task: self._task(task, now) for task in self._folders}
        counts = [_outcome_rows(task) for task in tasks.values()]
        exist = True if any(counts) else (None if None in counts else False)
        if (
            exist is False
            and registration == self.plan.registration.sha256
            and self._state.registration_before_outcomes_at is None
        ):
            self._state.registration_before_outcomes_at = now
            self._write("state.json", self._state)
        done = all(task.finished(self.plan.cases) for task in tasks.values())
        comparison = self._compare(done) if self.plan.comparison else None
        study = StudySnapshot(
            registration_sha256=registration,
            registration_before_outcomes_at=self._state.registration_before_outcomes_at,
            outcomes_exist=exist,
            versions=_version_groups(tasks),
            comparison=comparison,
        )
        for name, task in tasks.items():
            self._write(f"snapshots/{name}.json", task)
        self._write("snapshots/study/study.json", study)
        report = audit(self._project, self._out, REGISTRY)
        self._write("audit.json", report)
        self.finished = done and (comparison is None or comparison.state == "written")
        return self._record(report, now)

    def _record(self, report: Audit, now: datetime) -> list[Change]:
        changes = []
        for finding in report.findings:
            key, state = (
                (finding.subject_id, finding.requirement.id),
                (
                    finding.status,
                    finding.detail,
                ),
            )
            if self._last.get(key) != state:
                self._last[key] = state
                changes.append(Change(observed_at=now, finding=finding))
        if changes:
            with (self._out / "findings.jsonl").open("a", encoding="utf-8") as stream:
                stream.write("".join(change.model_dump_json() + "\n" for change in changes))
        return changes

    def _compare(self, done: bool) -> ComparisonState:
        """Make the comparison report once, when the tasks are done and the file can be read."""
        from kestrel.reports.model_comparison import ModelComparison, load, write_report

        assert self.plan.comparison is not None
        path, target = self._root / self.plan.comparison, self._out / "comparison"
        digest = _digest(path)
        if (target / "comparison.json").is_file():
            made = ModelComparison.model_validate_json((target / "comparison.json").read_bytes())
            if digest is not None and made.source and made.source.sha256 != digest:
                return ComparisonState(state="changed")
            return ComparisonState(state="written", detail=self._mismatch(made))
        if not done:
            return ComparisonState(state="waiting")
        if digest is None:
            return ComparisonState(state="absent")
        if digest in self._refused:
            return self._refused[digest]
        partial = self._out / ".comparison.partial"
        if partial.exists():
            shutil.rmtree(partial)
        try:
            comparison = load(path, self._importer)
            write_report(comparison, partial, render_figures=self._figures)
            partial.rename(target)
            return ComparisonState(state="written", detail=self._mismatch(comparison))
        except json.JSONDecodeError:
            return ComparisonState(state="incomplete")
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_url=False)
            if errors[0]["type"] == "json_invalid":
                return ComparisonState(state="incomplete")
            told = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors[:3])
            refused = ComparisonState(state="failed", detail=told)
        except ValueError as exc:
            refused = ComparisonState(state="failed", detail=str(exc)[:1000])
        except Exception as exc:  # The importer is the user's code, and must not end the watch.
            refused = ComparisonState(state="error", detail=f"{type(exc).__name__}: {exc}"[:1000])
        self._refused[digest] = refused
        return refused

    def _mismatch(self, comparison: Any) -> str | None:
        said = []
        for what, planned, found in (
            ("arms", set(self.plan.arms), {arm.id for arm in comparison.arms}),
            ("cases", set(self.plan.cases), set(comparison.cases)),
        ):
            if lacking := sorted(planned - found):
                said.append(f"It lacks these planned {what}: {_names(lacking)}.")
            if extra := sorted(found - planned):
                said.append(f"It has {what} outside the plan: {_names(extra)}.")
        return " ".join(said) or None


def _moves(reading: TaskReading) -> tuple[int, ...] | None:
    """What counts as progress: a new pass, a pass that ended, or a new outcome."""
    data = reading.data
    if data is None:
        return None
    return len(data.passes), sum(p.ended for p in data.passes), data.outcome_rows


def _outcome_rows(task: TaskSnapshot) -> int | None:
    """How many outcomes a task has, or ``None`` when this poll cannot tell."""
    if task.reading.data is not None:
        rows = task.reading.data.outcome_rows
        return rows if rows or task.reading.state == "ok" else None
    started = task.seen_before or task.reading.state not in ("absent", "empty")
    return None if started else 0


def _version_groups(tasks: Mapping[str, TaskSnapshot]) -> dict[str, dict[str, list[str]]]:
    groups: dict[str, dict[str, list[str]]] = {}
    for field in ("kind_version", "repo_version", "labllm_version"):
        values = groups.setdefault(field, {})
        for name, task in tasks.items():
            passes = task.reading.data.passes if task.reading.data else []
            for value in dict.fromkeys(getattr(one, field) for one in passes):
                values.setdefault(value, []).append(name)
    return groups


def watch(watcher: Watcher, *, interval: float, once: bool, tell: Callable[[Change], None]) -> None:
    """Poll until every planned task and any planned comparison is done, or once."""
    while True:
        for change in watcher.poll():
            tell(change)
        if once or watcher.finished:
            return
        time.sleep(interval)
