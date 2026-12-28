"""Check a task's archived outputs with a verification project fixed at campaign creation."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from kestrel.campaign.plan import TaskSpec
from kestrel.models.common import StrictModel
from kestrel.verification import Audit, Project, audit
from kestrel.verification.builtins import BUILTINS
from kestrel.verification.run import confirmation_checks


class Gate(StrictModel):
    project: Project
    blocks: bool
    references: dict[str, str]  # Evidence that no task produces, archived by hash.


class Checked(StrictModel):
    status: str  # "complete" or "incomplete", as in a confirmation receipt.
    blocks: bool
    unsettled: list[str]
    report_sha256: str | None = None


def _evidence(project: Project) -> set[str]:
    kinds = {item.applies_to for item in project.protocol.requirements}
    return {
        path for subject in project.subjects if subject.kind in kinds
        for path in subject.evidence.values()
    }


def load_gate(task: TaskSpec, produced: set[str], archive: Callable[[Path], str]) -> Gate:
    """Read a task's project and archive the reference files beside it.

    ``produced`` names the task's inputs and outputs, which take precedence over a file with the
    same name beside the project.
    """
    manifest = Path(task.check)
    project = Project.model_validate_json(manifest.read_bytes())
    if unknown := {item.verifier for item in project.protocol.requirements} - BUILTINS.keys():
        raise ValueError(f"{manifest} names unknown verifiers: {', '.join(sorted(unknown))}.")
    kinds = {subject.kind for subject in project.subjects}
    if not any(
        item.level == "required" and item.applies_to in kinds
        for item in project.protocol.requirements
    ):
        raise ValueError(f"{manifest} applies no required check, so it could never fail.")
    evidence = _evidence(project)
    if not evidence & set(task.outputs):
        raise ValueError(f"{manifest} reads none of the outputs of task {task.id}.")
    references = {}
    for name in sorted(evidence - produced):
        path = (manifest.parent / name).resolve()
        if not path.is_relative_to(manifest.parent.resolve()) or not path.is_file():
            raise ValueError(
                f"Evidence {name} for task {task.id} is not one of its inputs or outputs, "
                f"and is not a file beside {manifest}."
            )
        references[name] = archive(path)
    return Gate(project=project, blocks=task.on_failed_check == "block", references=references)


def run_gate(gate: Gate, files: dict[str, str], place: Callable[[str, Path], None]) -> Audit:
    """Audit private copies of the archived files, which no agent can reach through a workspace."""
    with TemporaryDirectory(prefix="kestrel-gate-") as name:
        root = Path(name)
        files = gate.references | files
        for path in _evidence(gate.project) & files.keys():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            place(files[path], target)
        return audit(gate.project, root, BUILTINS)


def summarize(gate: Gate, report: Audit) -> Checked:
    return Checked(
        status=confirmation_checks(report).status, blocks=gate.blocks,
        unsettled=[
            f"{item.subject_id} / {item.requirement.id}: {item.status}"
            for item in report.findings
            if item.requirement.level == "required" and not item.settles_requirement
        ],
    )
