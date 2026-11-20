"""Offline two-stage echo AUTs for the splice-loop toy. No Edison, no network."""

from __future__ import annotations

import json
from pathlib import Path

from kestrel.execution.attachments import attachments_from_task
from kestrel.models import AgentResponse, TaskInput
from kestrel.models.handoff import HandoffManifest, HandoffOutput
from kestrel.models.usage import Completeness, CostAmount, CostKind, UsageSnapshot, UsageSource
from kestrel.stages.promote import HANDOFF_FILENAME, sha256_file


def _usage(cost: float, elapsed: float) -> UsageSnapshot:
    return UsageSnapshot(
        source=UsageSource.PROVIDER_OBSERVED,
        completeness=Completeness.COMPLETE,
        elapsed_seconds=elapsed,
        cost=CostAmount(amount=cost, currency="USD", kind=CostKind.ESTIMATE),
    )


class StageOneWriter:
    """Writes ``ledger.json`` + ``handoff.json`` into the complete-log directory."""

    name = "stage-one-echo"
    version = "0"

    def __init__(
        self,
        complete_log_dir: Path | str | None = None,
        *,
        cost: float = 1.0,
        elapsed: float = 2.0,
        payload: dict | None = None,
        answer: str = "ok",
        stage_id: str = "stage_a",
        run_id: str = "toy-run",
    ):
        self.complete_log_dir = Path(complete_log_dir) if complete_log_dir else None
        self.cost = cost
        self.elapsed = elapsed
        self.payload = payload or {"status": "ok", "n_completed": 2, "n_pending": 0}
        self.answer = answer
        self.stage_id = stage_id
        self.run_id = run_id
        self.last_usage = _usage(cost, elapsed)

    def run(self, task: TaskInput) -> AgentResponse:
        dest = self.complete_log_dir
        if dest is not None:
            self._write_handoff(dest)
        self.last_usage = _usage(self.cost, self.elapsed)
        return AgentResponse(answer=self.answer)

    def complete_log(self, dest: Path) -> None:
        self.complete_log_dir = dest
        dest.mkdir(parents=True, exist_ok=True)
        self._write_handoff(dest)

    def _write_handoff(self, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        ledger = dest / "ledger.json"
        ledger.write_text(json.dumps(self.payload, sort_keys=True) + "\n")
        manifest = HandoffManifest(
            producer=self.name,
            stage_id=self.stage_id,
            run_id=self.run_id,
            outputs=[
                HandoffOutput(name="ledger.json", sha256=sha256_file(ledger), path="ledger.json")
            ],
            n_completed=int(self.payload.get("n_completed", 0)),
            n_pending=int(self.payload.get("n_pending", 0)),
        )
        (dest / HANDOFF_FILENAME).write_text(manifest.model_dump_json(indent=2) + "\n")


class StageTwoReader:
    """Reads promoted ``ledger.json`` from ``context.attachments``."""

    name = "stage-two-echo"
    version = "0"

    def __init__(
        self,
        *,
        cost: float = 0.5,
        elapsed: float = 1.0,
        attachment_bases: list[Path | str] | None = None,
        wrong: bool = False,
    ):
        self.cost = cost
        self.elapsed = elapsed
        self.attachment_bases = attachment_bases
        self.wrong = wrong
        self.last_usage = _usage(cost, elapsed)

    def run(self, task: TaskInput) -> AgentResponse:
        files = attachments_from_task(task, bases=self.attachment_bases)
        ledger = None
        for name, path in files:
            if name == "ledger.json" or path.name == "ledger.json":
                ledger = json.loads(path.read_text(encoding="utf-8"))
                break
        self.last_usage = _usage(self.cost, self.elapsed)
        if self.wrong:
            return AgentResponse(answer="no")
        if isinstance(ledger, dict) and ledger.get("status") == "ok":
            return AgentResponse(answer="ok")
        return AgentResponse(answer="missing")


def stage_one(**kwargs) -> StageOneWriter:
    return StageOneWriter(**kwargs)


def stage_two(**kwargs) -> StageTwoReader:
    return StageTwoReader(**kwargs)
