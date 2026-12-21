"""Execute portable pipeline package stages and freeze verified handoffs.

Connects ``build_stage_task`` -> stage execution (agent or deterministic Python) ->
``kestrel.handoff/v1`` freeze, recording per-stage USD, tokens, elapsed time, checksums,
and deployment provenance. Supports checkpoint-replay from pre-frozen upstream handoffs
and swapping individual stages between LLM agents and deterministic Python executors.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import inspect
import json
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field, JsonValue

from kestrel.api.files import atomic_write_text, sha256_bytes
from kestrel.execution.handoff_continuation import (
    HandoffContinuationPolicy,
    SupportsHandoffContinuation,
)
from kestrel.execution.runner import AgentIncomplete, AgentUnderTest
from kestrel.execution.splice_freeze import (
    HandoffSpec,
    materialize_named_files,
    prepare_log_for_promote,
    select_splice_handoff,
)
from kestrel.integrations.kosmos import KosmosAgentUnderTest, scoped_model_breakdowns
from kestrel.integrations.kosmos_monitor import (
    MONITOR_STATE_NAME,
    read_monitor_state,
    stage_bindings_match,
    write_monitor_state,
)
from kestrel.models import (
    AgentResponse,
    UsageQuery,
    UsageSnapshot,
)
from kestrel.models.common import StrictModel
from kestrel.models.handoff import HandoffManifest, HandoffOutput, load_handoff
from kestrel.models.usage import (
    Completeness,
    CostAmount,
    CostKind,
    TokenCounts,
    UsageScope,
    UsageSource,
)
from kestrel.pipelines.package import (
    MANIFEST_NAME,
    META_DIR,
    PipelineError,
    PipelineStage,
    require_valid,
)
from kestrel.pipelines.stage_task import StageTask, build_stage_task
from kestrel.stages.promote import HANDOFF_FILENAME, sha256_file
from kestrel.usage.timing import overlay_wall_clock, wall_clock_snapshot
from kestrel.verification import Audit
from kestrel.verification.tabular import audit_stage_row_count

STAGE_RUN_SCHEMA_VERSION = "kestrel.pipeline_stage_run/v1"
PIPELINE_RUN_SCHEMA_VERSION = "kestrel.pipeline_run/v1"

StageKind = Literal["agent", "python"]
StageRunStatus = Literal["completed", "incomplete", "failed", "not_run"]


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


@dataclass(frozen=True)
class StageContext:
    """Checksum-verified inputs and output directory passed to a Python stage callable."""

    pipeline_id: str
    stage_id: str
    run_id: str
    params: dict[str, str]
    inputs: dict[str, Path]
    input_checksums: dict[str, str]
    output_dir: Path
    produces: tuple[str, ...]


PythonStageCallable = Callable[[StageContext], Mapping[str, bytes | str | Path] | None]


class PythonStageExecutor:
    """Deterministic local Python implementation of a pipeline stage.

    Records zero LLM tokens and $0.00 provider cost with measured local wall-clock time.
    """

    def __init__(
        self,
        fn: PythonStageCallable,
        *,
        name: str | None = None,
        version: str = "deterministic",
    ) -> None:
        if not callable(fn):
            raise TypeError("PythonStageExecutor requires a callable")
        self.fn = fn
        mod = getattr(fn, "__module__", "")
        qual = getattr(fn, "__qualname__", getattr(fn, "__name__", "callable"))
        self.name = name or (f"python:{mod}:{qual}" if mod else f"python:{qual}")
        self.version = version

    @classmethod
    def from_spec(cls, spec: str, *, version: str = "deterministic") -> PythonStageExecutor:
        """Load ``python:<module>:<attr>`` into a ``PythonStageExecutor``."""
        if not spec.startswith("python:"):
            raise ValueError(f"expected 'python:<module>:<attr>', got {spec!r}")
        parts = spec.split(":", 2)
        if len(parts) != 3 or not parts[1].strip() or not parts[2].strip():
            raise ValueError(f"expected 'python:<module>:<attr>', got {spec!r}")
        _, mod_name, attr_name = parts
        module = importlib.import_module(mod_name)
        fn = getattr(module, attr_name)
        return cls(fn, name=spec, version=version)

    def execute(self, context: StageContext) -> tuple[AgentResponse, UsageSnapshot]:
        context.output_dir.mkdir(parents=True, exist_ok=True)
        started_at = _utc_now()
        t0 = time.monotonic()
        returned = self.fn(context)
        if returned is not None:
            if not isinstance(returned, Mapping):
                raise TypeError(
                    f"Python stage {context.stage_id!r} returned {type(returned).__name__}; "
                    "expected a mapping of filename -> bytes|str|Path or None"
                )
            for name, payload in returned.items():
                if not name or name in {".", ".."} or Path(name).name != name:
                    raise ValueError(f"Python stage output name must be a plain filename: {name!r}")
                dest = context.output_dir / name
                if isinstance(payload, bytes):
                    dest.write_bytes(payload)
                elif isinstance(payload, str):
                    dest.write_text(payload, encoding="utf-8")
                elif isinstance(payload, Path):
                    if payload.resolve() != dest.resolve():
                        shutil.copy2(payload, dest)
                else:
                    raise TypeError(
                        f"unsupported output payload type {type(payload).__name__} for {name!r}"
                    )
        elapsed = max(0.0, time.monotonic() - t0)
        ended_at = _utc_now()
        usage = UsageSnapshot(
            scope=UsageScope.STAGE,
            query=UsageQuery(
                run_id=context.run_id,
                task_id=f"{context.pipeline_id}:{context.stage_id}",
                stage_id=context.stage_id,
                provider="local_python",
            ),
            provider="local_python",
            model=None,
            source=UsageSource.CLIENT_WALL_CLOCK,
            completeness=Completeness.COMPLETE,
            includes_children=False,
            started_at=started_at,
            ended_at=ended_at,
            elapsed_seconds=elapsed,
            tokens=TokenCounts(input=0, output=0, total=0),
            cost=CostAmount(
                amount=0.0,
                currency="USD",
                kind=CostKind.PROVIDER_OBSERVED,
                attribution_scope="local_deterministic_stage",
            ),
        )
        response = AgentResponse(
            answer=f"deterministic stage {context.stage_id} completed",
            metadata={
                "executor": self.name,
                "executor_version": self.version,
                "stage_kind": "python",
            },
        )
        return response, usage


StageExecutorFactory = Callable[
    [StageTask, Path, HandoffSpec | None],
    AgentUnderTest | PythonStageExecutor,
]
StageExecutor = AgentUnderTest | PythonStageExecutor | StageExecutorFactory | str


class SuppliedHandoff(StrictModel):
    producer_stage: str
    manifest_path: str
    artifact_path: str


class StageRunRecord(StrictModel):
    """Structured receipt for one executed or skipped pipeline stage."""

    schema_version: str = STAGE_RUN_SCHEMA_VERSION
    pipeline_id: str
    stage_id: str
    run_id: str
    stage_kind: StageKind
    status: StageRunStatus
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0)
    package_dir: str
    package_manifest_sha256: str
    parameters: dict[str, str] = Field(default_factory=dict)
    input_checksums: dict[str, str] = Field(default_factory=dict)
    upstream_handoffs: dict[str, str] = Field(
        default_factory=dict,
        description="Consumed upstream stage_id -> sha256 of its handoff.json.",
    )
    supplied_handoffs: dict[str, SuppliedHandoff] = Field(
        default_factory=dict,
        description="Frozen sources of verified temporary copies passed to a Python executor.",
    )
    log_dir: str | None = None
    freeze_dir: str | None = None
    handoff_path: str | None = None
    handoff_sha256: str | None = None
    output_checksums: dict[str, str] = Field(default_factory=dict)
    handoff_audit: Audit | None = None
    handoff_advisory: bool = False
    cost_usd: float | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    usage: UsageSnapshot | None = None
    provenance: dict[str, JsonValue] = Field(default_factory=dict)
    segmented_run: bool = False
    resume_of: str | None = None
    segments: list[dict[str, JsonValue]] = Field(default_factory=list)
    error: str | None = None


class PipelineRunRecord(StrictModel):
    """Structured receipt for a multi-stage or checkpoint-replay pipeline execution."""

    schema_version: str = PIPELINE_RUN_SCHEMA_VERSION
    pipeline_id: str
    run_id: str
    package_dir: str
    package_manifest_sha256: str
    status: Literal["completed", "incomplete", "failed"]
    started_at: str
    finished_at: str
    elapsed_seconds: float = Field(ge=0)
    max_batch_usd: float | None = Field(default=None, ge=0)
    total_observed_usd: float | None = Field(default=None, ge=0)
    cost_complete: bool = False
    total_input_tokens: int | None = Field(default=None, ge=0)
    total_output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    initial_handoffs: dict[str, str] = Field(default_factory=dict)
    frozen_handoffs: dict[str, str] = Field(default_factory=dict)
    stages: list[StageRunRecord] = Field(default_factory=list)


def resolve_stage_executor(
    executor: StageExecutor,
    *,
    stage_task: StageTask,
    log_dir: Path,
    handoff_spec: HandoffSpec | None,
) -> AgentUnderTest | PythonStageExecutor:
    """Resolve an executor spec, factory, or concrete object for one stage run."""
    if isinstance(executor, PythonStageExecutor):
        return executor
    if isinstance(executor, str):
        if executor.startswith("python:"):
            return PythonStageExecutor.from_spec(executor)
        raise PipelineError(
            f"unsupported executor spec {executor!r}; pass an AgentUnderTest, "
            "PythonStageExecutor, factory callable, or 'python:<module>:<attr>'"
        )
    if isinstance(executor, AgentUnderTest):
        return executor
    if callable(executor):
        built = executor(stage_task, log_dir, handoff_spec)
        if not isinstance(built, (AgentUnderTest, PythonStageExecutor)):
            raise TypeError(
                f"executor factory returned {type(built).__name__}, "
                "expected AgentUnderTest or PythonStageExecutor"
            )
        return built
    raise TypeError(f"unsupported stage executor {type(executor).__name__}")


def _call_agent(agent: AgentUnderTest, stage_task: StageTask) -> AgentResponse:
    out = agent.run(stage_task.task)
    if inspect.isawaitable(out):
        out = asyncio.run(out)
    if not isinstance(out, AgentResponse):
        raise TypeError(f"Agent returned {type(out).__name__}, expected AgentResponse")
    return out


def _usage_scalars(
    usage: UsageSnapshot | None,
) -> tuple[float | None, int | None, int | None, int | None]:
    if usage is None:
        return None, None, None, None
    cost_usd = usage.cost.amount if usage.cost is not None else None
    inp = usage.tokens.input
    out = usage.tokens.output
    tot = usage.tokens.total
    if tot is None and inp is not None and out is not None:
        tot = inp + out
    return cost_usd, inp, out, tot


_MAX_UPSTREAM_JSON_INSPECT_BYTES = 262_144


def _upstream_handoff_exclusion_ids(
    handoff_dirs: Mapping[str, Path],
) -> tuple[set[str], set[str]]:
    """Collect upstream session and project IDs from frozen handoff manifests/JSON outputs."""
    session_ids: set[str] = set()
    project_ids: set[str] = set()

    def _note_mapping(mapping: Mapping[str, Any]) -> None:
        raw_sid = mapping.get("session_id")
        if isinstance(raw_sid, str) and raw_sid.strip():
            session_ids.add(raw_sid.strip().lower())
        raw_pid = mapping.get("project_id")
        if isinstance(raw_pid, str) and raw_pid.strip():
            project_ids.add(raw_pid.strip().lower())

    for hdir in handoff_dirs.values():
        handoff_path = hdir / HANDOFF_FILENAME
        if not handoff_path.is_file():
            continue
        try:
            manifest = load_handoff(handoff_path)
        except Exception:
            continue
        _note_mapping(manifest.extra)
        for out in manifest.outputs:
            rel = out.path or out.name
            if not rel:
                continue
            out_path = hdir / rel
            if out_path.suffix.lower() != ".json" or not out_path.is_file():
                continue
            try:
                if out_path.stat().st_size > _MAX_UPSTREAM_JSON_INSPECT_BYTES:
                    continue
                payload = json.loads(out_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(payload, dict):
                _note_mapping(payload)
    return session_ids, project_ids


def _agent_provenance(
    agent: AgentUnderTest,
    response: AgentResponse | None,
    log_dir: Path,
) -> dict[str, JsonValue]:
    prov: dict[str, Any] = {
        "executor": getattr(agent, "name", type(agent).__name__),
        "executor_version": getattr(agent, "version", "unknown"),
        "complete_log_dir": str(log_dir),
    }
    deploy_fn = getattr(agent, "deployment_provenance", None)
    if callable(deploy_fn):
        deploy = deploy_fn()
        if deploy:
            prov["deployment"] = deploy
    for attr in ("last_session_id", "project_id", "persona_id", "job_name"):
        val = getattr(agent, attr, None)
        if val is not None and val != "":
            key = "session_id" if attr == "last_session_id" else attr
            prov[key] = str(val)
    stop_reason = getattr(agent, "_stop_reason", None)
    if stop_reason:
        prov["stop_reason"] = str(stop_reason)
    if response is not None and response.metadata:
        for key in (
            "handoff_validated",
            "edison_status",
            "edison_status_at_exit",
            "edison_dispatch_status",
            "stop_reason",
            "usd_cap_reached",
        ):
            if key in response.metadata and (
                response.metadata[key] is not None or key == "edison_status_at_exit"
            ):
                prov[key] = response.metadata[key]
    return prov


def _freeze_stage_outputs(
    *,
    stage: PipelineStage,
    stage_task: StageTask,
    log_dir: Path,
    freeze_root: Path,
    producer: str,
    run_id: str,
    handoff_source_name: str | None,
    expected_session_id: str | None = None,
) -> tuple[Path, HandoffManifest]:
    """Validate produced files and freeze them with a verified ``kestrel.handoff/v1``."""
    stage_id = stage.stage_id
    produces = list(stage.produces)
    if handoff_source_name is not None:
        prep = prepare_log_for_promote(
            log_dir,
            names=produces,
            source_name=handoff_source_name,
            expected_stage_id=stage_id,
            expected_session_id=expected_session_id,
        )
        if not prep["complete"]:
            missing = prep.get("missing") or []
            status = prep.get("status") or "incomplete"
            raise PipelineError(
                f"stage {stage_id!r} handoff {handoff_source_name!r} is {status}"
                + (f"; missing files: {missing}" if missing else "")
            )
        manifest = load_handoff(log_dir / HANDOFF_FILENAME)
        merged_inputs = dict(manifest.input_checksums)
        for name, digest in stage_task.input_checksums.items():
            merged_inputs.setdefault(name, digest)
        manifest = manifest.model_copy(update={"input_checksums": merged_inputs})
    else:
        if produces:
            mat = materialize_named_files(log_dir, produces)
            if mat["missing"]:
                raise PipelineError(
                    f"stage {stage_id!r} missing declared output files: {mat['missing']}"
                )
        existing_handoff = log_dir / HANDOFF_FILENAME
        if existing_handoff.is_file():
            manifest = load_handoff(existing_handoff)
            if manifest.stage_id != stage_id:
                raise PipelineError(
                    f"handoff stage_id {manifest.stage_id!r} does not match {stage_id!r}"
                )
            if manifest.n_pending:
                raise PipelineError(
                    f"stage {stage_id!r} handoff has {manifest.n_pending} pending items"
                )
            by_name = {o.name: o for o in manifest.outputs}
            missing_decl = [n for n in produces if n not in by_name]
            extra_decl = [n for n in by_name if n not in set(produces)]
            if missing_decl or extra_decl:
                raise PipelineError(
                    f"stage {stage_id!r} handoff outputs mismatch: "
                    f"missing={missing_decl}, extra={extra_decl}"
                )
            merged_inputs = dict(manifest.input_checksums)
            for name, digest in stage_task.input_checksums.items():
                merged_inputs.setdefault(name, digest)
            manifest = manifest.model_copy(update={"input_checksums": merged_inputs})
        else:
            outputs = [
                HandoffOutput(
                    name=name,
                    sha256=sha256_file(log_dir / name),
                    path=name,
                )
                for name in produces
            ]
            manifest = HandoffManifest(
                producer=producer,
                stage_id=stage_id,
                run_id=run_id,
                input_checksums=dict(stage_task.input_checksums),
                outputs=outputs,
                n_completed=1,
                n_pending=0,
            )

    dest = Path(freeze_root) / stage_id
    dest.mkdir(parents=True, exist_ok=True)
    frozen_outputs: list[HandoffOutput] = []
    by_name = {o.name: o for o in manifest.outputs}
    for name in produces:
        src = log_dir / name
        if not src.is_file():
            raise PipelineError(f"stage {stage_id!r} produced file {name!r} missing in {log_dir}")
        actual = sha256_file(src)
        declared = by_name[name].sha256 if name in by_name else None
        if declared is not None and declared != actual:
            raise PipelineError(
                f"stage {stage_id!r} output {name!r}: sha256 {actual} != declared {declared}"
            )
        target = dest / name
        shutil.copy2(src, target)
        if sha256_file(target) != actual:
            raise PipelineError(f"stage {stage_id!r} frozen output {name!r} failed verification")
        frozen_outputs.append(HandoffOutput(name=name, sha256=actual, path=name))

    frozen = manifest.model_copy(update={"outputs": frozen_outputs})
    handoff_file = dest / HANDOFF_FILENAME
    atomic_write_text(handoff_file, frozen.model_dump_json(indent=2) + "\n")
    return handoff_file, frozen


def _stage_attachment_paths(stage_task: StageTask) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for item in stage_task.task.context.get("attachments") or []:
        if isinstance(item, dict) and item.get("name") and item.get("path"):
            out[str(item["name"])] = Path(str(item["path"]))
    return out


def run_pipeline_stage(
    pkg: Path,
    stage_id: str,
    *,
    executor: StageExecutor | None = None,
    output_dir: Path,
    params: Mapping[str, str] | None = None,
    handoffs: Mapping[str, Path] | None = None,
    extra_inputs: Mapping[str, Path | str] | None = None,
    handoff_source_name: str | None = None,
    freeze_dir: Path | None = None,
    run_id: str | None = None,
    resume_state: Path | None = None,
    continuation: str | None = None,
    finalize_state: Path | None = None,
    handoff_continuation: HandoffContinuationPolicy | None = None,
    no_follow_up: bool = False,
    csv_row_count: tuple[str, str] | None = None,
    handoff_advisory: bool = False,
) -> StageRunRecord:
    """Execute or recover one stage and write its receipt and verified handoff.

    Resume uses a fresh Kosmos executor with a cumulative USD cap and a new wall cap.
    Finalization uses only the harvested files and monitor receipt, without an executor.
    Both recovery modes require the original package, parameters, and inputs.
    """
    if resume_state is not None and finalize_state is not None:
        raise PipelineError("Resume and finalization are mutually exclusive")
    if (resume_state is None) != (continuation is None) or (
        continuation is not None and not continuation.strip()
    ):
        raise PipelineError("Resume requires a nonempty explicit continuation message")
    if (executor is None) != (finalize_state is not None):
        raise PipelineError("An executor is required except for offline finalization")
    if handoff_continuation is not None:
        if not isinstance(handoff_continuation, HandoffContinuationPolicy):
            raise PipelineError(
                "handoff_continuation must be a HandoffContinuationPolicy or None"
            )
        if finalize_state is not None:
            raise PipelineError(
                "Handoff-gated continuation cannot be used with offline finalization"
            )
        if handoff_source_name is None:
            raise PipelineError("Handoff-gated continuation requires handoff_source_name")
    recovery_path = resume_state or finalize_state
    saved = read_monitor_state(Path(recovery_path)) if recovery_path is not None else None
    pkg = Path(pkg).resolve()
    manifest = require_valid(pkg)
    stage = manifest.stage(stage_id)
    manifest_sha = sha256_file(pkg / META_DIR / MANIFEST_NAME)
    binding = saved.get("stage_binding") if saved is not None else None
    if saved is not None and (
        not isinstance(binding, dict) or not isinstance(binding.get("run_id"), str)
    ):
        raise PipelineError("Kosmos receipt has no verifiable pipeline stage binding")
    rid = run_id or (binding["run_id"] if binding else None) or (
        f"{manifest.pipeline_id}-{stage_id}-{uuid4().hex[:8]}"
    )
    params_dict = {str(k): str(v) for k, v in (params or {}).items()}
    handoff_dirs = {str(k): Path(v).resolve() for k, v in (handoffs or {}).items()}

    stage_task = build_stage_task(
        pkg,
        stage_id,
        params=params_dict,
        handoffs=handoff_dirs,
        extra_inputs=extra_inputs,
    )
    upstream_session_ids, upstream_project_ids = _upstream_handoff_exclusion_ids(handoff_dirs)
    upstream_digests = stage_task.upstream_handoffs

    out_root = Path(output_dir).resolve()
    log_dir = out_root / stage_id / "log"
    freeze_root = Path(freeze_dir).resolve() if freeze_dir is not None else out_root / "handoffs"
    handoff_spec = (
        HandoffSpec(
            source_name=handoff_source_name,
            names=tuple(stage.produces),
            stage_id=stage_id,
        )
        if handoff_source_name is not None
        else None
    )

    stage_binding = {
        "pipeline_id": manifest.pipeline_id,
        "stage_id": stage_id,
        "run_id": rid,
        "package_manifest_sha256": manifest_sha,
        "stage_prompt_sha256": sha256_bytes(stage_task.task.prompt.encode("utf-8")),
        "parameters": params_dict,
        "input_checksums": dict(stage_task.input_checksums),
        "upstream_handoffs": upstream_digests,
        "handoff_source_name": handoff_source_name,
    }
    if saved is not None:
        assert recovery_path is not None
        if Path(recovery_path).resolve() != log_dir / MONITOR_STATE_NAME or (
            saved.get("complete_log_dir") != str(log_dir)
            or not stage_bindings_match(binding, stage_binding)
        ):
            raise PipelineError("Kosmos receipt differs from the stage, inputs, or log directory")
        if handoff_spec is None or saved.get("final") is not True:
            raise PipelineError("Recovery requires a handoff source and a finished local monitor")
        if not saved.get("persona_id") or not saved.get("deployment_provenance"):
            raise PipelineError("Kosmos receipt is missing persona or deployment provenance")
        segments = saved.get("segments")
        if not isinstance(segments, list) or not segments or any(
            not isinstance(s, dict) or not isinstance(s.get("segment_id"), str) for s in segments
        ):
            raise PipelineError("Kosmos receipt is missing segment provenance")
        harvest_path = log_dir / "manifest.json"
        if not harvest_path.is_file():
            raise PipelineError("Kosmos harvest is missing; reattach the monitor first")
        harvest = json.loads(harvest_path.read_text(encoding="utf-8"))
        if not isinstance(harvest, dict) or any(
            harvest.get(key) != saved[key] for key in ("session_id", "project_id", "persona_id")
        ):
            raise PipelineError("Kosmos harvest IDs do not match the monitor receipt")
        existing_path = log_dir / "stage_run.json"
        if existing_path.exists():
            existing = StageRunRecord.model_validate_json(existing_path.read_bytes())
            if existing.status == "completed":
                if finalize_state is None:
                    raise PipelineError("A completed pipeline stage cannot be resumed")
                if (
                    existing.run_id != rid or existing.stage_id != stage_id
                    or existing.provenance.get("session_id") != saved["session_id"]
                    or existing.freeze_dir != str(freeze_root / stage_id)
                ):
                    raise PipelineError("Completed stage receipt does not match this recovery")
                frozen_path = freeze_root / stage_id / HANDOFF_FILENAME
                if sha256_file(frozen_path) != existing.handoff_sha256 or any(
                    out.path != out.name or sha256_file(frozen_path.parent / out.name) != out.sha256
                    for out in load_handoff(frozen_path).outputs
                ):
                    raise PipelineError("Existing frozen handoff failed SHA-256 verification")
                return existing
        if resume_state is not None and select_splice_handoff(
            log_dir, **handoff_spec.kwargs(saved["session_id"])
        )[2] is not None:
            raise PipelineError("Harvest already has a verified handoff; use offline finalization")

    resolved = (
        resolve_stage_executor(executor, stage_task=stage_task, log_dir=log_dir,
                               handoff_spec=handoff_spec)
        if executor is not None else None
    )
    if resume_state is not None and not isinstance(resolved, KosmosAgentUnderTest):
        raise PipelineError("Only a Kosmos executor supports same-session resume")
    if handoff_continuation is not None and not isinstance(resolved, SupportsHandoffContinuation):
        raise PipelineError(
            f"Executor {type(resolved).__name__} does not support handoff-gated continuation"
        )
    stage_kind: StageKind = "python" if isinstance(resolved, PythonStageExecutor) else "agent"

    if csv_row_count is not None:
        table_name, profile_name = csv_row_count
        if stage_kind != "python":
            raise PipelineError("CSV row count capture requires a local Python stage")
        if table_name not in stage_task.input_checksums or profile_name not in stage.produces:
            raise PipelineError("CSV row count needs a stage input and declared output")
        # Claim a fresh log so a stale, directly authored profile cannot stand in for execution.
        log_dir.mkdir(parents=True, exist_ok=False)

    started_at = _utc_now()
    t0 = time.monotonic()
    response: AgentResponse | None = None
    usage: UsageSnapshot | None = None
    status: StageRunStatus = "completed"
    error: str | None = None
    provenance: dict[str, JsonValue] = {}
    session_id: str | None = None
    producer = "kestrel"
    supplied: dict[str, SuppliedHandoff] = {}

    if resolved is None:
        assert saved is not None
        session_id = saved["session_id"]
        provenance = {
            key: saved[key] for key in ("session_id", "project_id", "persona_id")
        }
        provenance.update(deployment=saved["deployment_provenance"],
                          finalized_from_monitor=True, posted_usd_is_lower_bound=True)
        if isinstance(saved.get("handoff_continuation"), dict):
            provenance["handoff_continuation"] = saved["handoff_continuation"]
        started_at = saved["segments"][0]["launched_at"]
        observed = [segment.get("elapsed_s") for segment in saved["segments"]]
        spend = saved.get("spend") or {}
        posted = spend.get("posted_total_usd") if spend.get("usage_posted") else None
        child_posted = (
            spend.get("posted_project_children_usd") if spend.get("usage_posted") else None
        )
        tokens = saved.get("tokens") or {}
        usage_extra: dict[str, Any] = {
            "session_chat_usd": spend.get("posted_session_usd"),
            "this_project_trajectory_usd": spend.get("posted_project_trajectories_usd"),
            "this_project_child_session_usd": spend.get("posted_child_sessions_usd"),
            "this_project_child_usd": spend.get("posted_project_children_usd"),
            "linked_child_session_ids": list(saved.get("linked_child_session_ids") or []),
            "unposted_child_session_ids": list(spend.get("unposted_child_session_ids") or []),
            "unresolved_child_session_lookups": spend.get("unresolved_child_session_lookups", {}),
            "child_sessions_usage_complete": spend.get("child_sessions_usage_complete", True),
            "posted_usd_is_lower_bound": True,
        }
        usage = UsageSnapshot(
            scope=UsageScope.STAGE,
            source=UsageSource.MIXED,
            completeness=Completeness.PARTIAL,
            started_at=started_at,
            ended_at=saved.get("polled_at"),
            elapsed_seconds=sum(observed) if all(v is not None for v in observed) else None,
            query=UsageQuery(run_id=rid, task_id=stage_task.task.task_id, stage_id=stage_id,
                             provider="edison", execution_id=session_id),
            cost=CostAmount(amount=posted, currency="USD", kind=CostKind.PROVIDER_OBSERVED,
                            attribution_scope="session_and_this_project")
            if posted is not None else None,
            child_cost=CostAmount(
                amount=child_posted,
                currency="USD",
                kind=CostKind.PROVIDER_OBSERVED,
                attribution_scope="this_project_children",
            )
            if child_posted is not None else None,
            tokens=TokenCounts(input=tokens.get("input_token_count"),
                               output=tokens.get("completion_token_count")),
            child_tokens=TokenCounts(
                input=tokens.get("subagent_input_token_count"),
                output=tokens.get("subagent_completion_token_count"),
            )
            if any(
                tokens.get(k) is not None
                for k in ("subagent_input_token_count", "subagent_completion_token_count")
            )
            else None,
            by_model=scoped_model_breakdowns(spend.get("by_model")),
            extra=usage_extra,
        )
    elif isinstance(resolved, PythonStageExecutor):
        producer = resolved.name
        provenance = {
            "executor": resolved.name,
            "executor_version": resolved.version,
            "stage_kind": "python",
        }
        try:
            with ExitStack() as stack:
                inputs = _stage_attachment_paths(stage_task)
                staged = {}
                if stage.consumes:
                    workspace = Path(stack.enter_context(
                        TemporaryDirectory(prefix="kestrel-input-")
                    ))
                    for item in stage.consumes:
                        source = inputs[item.name]
                        copy = workspace / item.name
                        shutil.copyfile(source, copy)
                        if sha256_file(copy) != stage_task.input_checksums[item.name]:
                            raise PipelineError(
                                f"handoff input {item.name!r} changed before staging"
                            )
                        inputs[item.name] = copy
                        staged[item.name] = SuppliedHandoff(
                            producer_stage=item.stage,
                            manifest_path=str(handoff_dirs[item.stage] / HANDOFF_FILENAME),
                            artifact_path=str(source),
                        )
                ctx = StageContext(
                    pipeline_id=manifest.pipeline_id,
                    stage_id=stage_id,
                    run_id=rid,
                    params=params_dict,
                    inputs=inputs,
                    input_checksums=dict(stage_task.input_checksums),
                    output_dir=log_dir,
                    produces=tuple(stage.produces),
                )
                supplied = staged
                response, usage = resolved.execute(ctx)
        except Exception as exc:
            status = "failed"
            error = f"{type(exc).__name__}: {exc}"
            elapsed_fail = max(0.0, time.monotonic() - t0)
            usage = wall_clock_snapshot(
                started_at=started_at,
                ended_at=_utc_now(),
                elapsed_seconds=elapsed_fail,
                query=UsageQuery(
                    run_id=rid,
                    task_id=stage_task.task.task_id,
                    stage_id=stage_id,
                    provider="local_python",
                ),
            ).model_copy(update={"scope": UsageScope.STAGE})
    else:
        producer = resolved.name
        if hasattr(resolved, "complete_log_dir") and resolved.complete_log_dir is None:
            resolved.complete_log_dir = log_dir
        if (
            handoff_spec is not None
            and hasattr(resolved, "required_handoff")
            and resolved.required_handoff is None
        ):
            resolved.required_handoff = handoff_spec
        actual_log_dir = getattr(resolved, "complete_log_dir", None)
        if actual_log_dir is not None:
            log_dir = Path(actual_log_dir).resolve()
        else:
            log_dir.mkdir(parents=True, exist_ok=True)
        if isinstance(resolved, SupportsHandoffContinuation) and handoff_continuation is not None:
            if resolved.handoff_continuation is None:
                resolved.handoff_continuation = handoff_continuation
            elif resolved.handoff_continuation != handoff_continuation:
                raise PipelineError("Executor handoff_continuation differs from stage policy")
        if isinstance(resolved, KosmosAgentUnderTest):
            if (
                (handoff_spec is not None and resolved.required_handoff != handoff_spec)
                or (recovery_path is not None and log_dir != Path(recovery_path).resolve().parent)
            ):
                raise PipelineError("Kosmos executor handoff or log directory differs from stage")
            if saved is None:
                if (log_dir / MONITOR_STATE_NAME).exists() or (log_dir / "manifest.json").exists():
                    raise PipelineError(f"Kosmos stage log already contains a run: {log_dir}")
                log_dir.mkdir(parents=True, exist_ok=True)
                # Claim the destination before uploads or dispatch, including concurrent launches.
                launch = log_dir / "launch.json"
                try:
                    launch.touch(exist_ok=False)
                except FileExistsError as exc:
                    raise PipelineError(f"Kosmos launch receipt already exists: {launch}") from exc
        try:
            if isinstance(resolved, KosmosAgentUnderTest):
                response = resolved.run(
                    stage_task.task,
                    stage_binding=stage_binding,
                    resume_state=saved,
                    continuation=continuation,
                    exclude_child_session_ids=upstream_session_ids,
                    exclude_project_ids=upstream_project_ids,
                    no_follow_up=no_follow_up,
                )
            else:
                response = _call_agent(resolved, stage_task)
        except AgentIncomplete as exc:
            status = "incomplete"
            error = str(exc)
            response = exc.response
        except Exception as exc:
            status = "failed"
            error = f"{type(exc).__name__}: {exc}"
        elapsed_wall = max(0.0, time.monotonic() - t0)
        ended_at = _utc_now()
        wall = wall_clock_snapshot(
            started_at=started_at,
            ended_at=ended_at,
            elapsed_seconds=elapsed_wall,
            query=UsageQuery(
                run_id=rid,
                task_id=stage_task.task.task_id,
                stage_id=stage_id,
            ),
        ).model_copy(update={"scope": UsageScope.STAGE})
        raw_usage = getattr(resolved, "last_usage", None)
        if isinstance(raw_usage, UsageSnapshot):
            usage = overlay_wall_clock(
                raw_usage.model_copy(update={"scope": UsageScope.STAGE}),
                wall,
            )
        else:
            usage = wall
        session_id = getattr(resolved, "last_session_id", None)
        provenance = _agent_provenance(resolved, response, log_dir)
        state_path = log_dir / MONITOR_STATE_NAME
        if isinstance(resolved, KosmosAgentUnderTest) and resolved.last_session_id and (
            state_path.is_file()
        ):
            saved = read_monitor_state(state_path)
        if isinstance(resolved, SupportsHandoffContinuation):
            hc_state = resolved.handoff_continuation_state()
            if isinstance(hc_state, dict):
                provenance["handoff_continuation"] = hc_state
        if (
            "handoff_continuation" not in provenance
            and isinstance((saved or {}).get("handoff_continuation"), dict)
        ):
            provenance["handoff_continuation"] = (saved or {})["handoff_continuation"]

    finished_at = _utc_now()
    elapsed_seconds = (
        usage.elapsed_seconds if usage is not None else max(0.0, time.monotonic() - t0)
    )

    handoff_path: Path | None = None
    handoff_sha: str | None = None
    output_checksums: dict[str, str] = {}
    if status == "completed":
        try:
            handoff_path, frozen = _freeze_stage_outputs(
                stage=stage,
                stage_task=stage_task,
                log_dir=log_dir,
                freeze_root=freeze_root,
                producer=producer,
                run_id=rid,
                handoff_source_name=handoff_source_name,
                expected_session_id=session_id,
            )
            handoff_sha = sha256_file(handoff_path)
            output_checksums = {
                o.name: o.sha256 for o in frozen.outputs if o.sha256 is not None
            }
            if saved is not None:
                saved.pop("freeze_error", None)
                saved["frozen_handoff"] = {
                    "frozen": True,
                    "status": "available",
                    "freeze_dir": str(handoff_path.parent),
                    "handoff_path": str(handoff_path),
                    "handoff_sha256": handoff_sha,
                    "files": list(output_checksums),
                }
                saved["updated_utc"] = _utc_now()
                write_monitor_state(log_dir / MONITOR_STATE_NAME, saved)
        except PipelineError as exc:
            status = "failed"
            error = str(exc)

    handoff_audit = None
    if csv_row_count is not None:
        table_name, profile_name = csv_row_count
        handoff_audit = audit_stage_row_count(
            f"{manifest.pipeline_id}/{stage_id}/{rid}",
            _stage_attachment_paths(stage_task)[table_name],
            stage_task.input_checksums[table_name],
            handoff_path.parent / profile_name if handoff_path is not None else None,
            output_checksums.get(profile_name),
        )

    cost_usd, inp_tok, out_tok, tot_tok = _usage_scalars(usage)
    record = StageRunRecord(
        pipeline_id=manifest.pipeline_id,
        stage_id=stage_id,
        run_id=rid,
        stage_kind=stage_kind,
        status=status,
        started_at=started_at,
        finished_at=finished_at,
        elapsed_seconds=elapsed_seconds,
        package_dir=str(pkg),
        package_manifest_sha256=manifest_sha,
        parameters=params_dict,
        input_checksums=dict(stage_task.input_checksums),
        upstream_handoffs=upstream_digests,
        supplied_handoffs=supplied,
        log_dir=str(log_dir),
        freeze_dir=str(handoff_path.parent) if handoff_path is not None else None,
        handoff_path=str(handoff_path) if handoff_path is not None else None,
        handoff_sha256=handoff_sha,
        output_checksums=output_checksums,
        handoff_audit=handoff_audit,
        handoff_advisory=handoff_audit is not None and handoff_advisory,
        cost_usd=cost_usd,
        input_tokens=inp_tok,
        output_tokens=out_tok,
        total_tokens=tot_tok,
        usage=usage,
        provenance=provenance,
        segmented_run=(saved or {}).get("segmented_run", False),
        resume_of=(saved or {}).get("resume_of"),
        segments=(saved or {}).get("segments", []),
        error=error,
    )
    atomic_write_text(log_dir / "stage_run.json", record.model_dump_json(indent=2) + "\n")
    return record


def _select_stage_inputs(
    stage: PipelineStage,
    shared: Mapping[str, Any] | None,
    per_stage: Mapping[str, Mapping[str, Any]] | None,
    allowed_names: set[str],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if shared:
        for k, v in shared.items():
            if not allowed_names or k in allowed_names:
                out[k] = v
    if per_stage and stage.stage_id in per_stage:
        out.update(per_stage[stage.stage_id])
    return out


def run_pipeline(
    pkg: Path,
    *,
    output_dir: Path,
    executors: Mapping[str, StageExecutor] | None = None,
    default_executor: StageExecutor | None = None,
    stages: Sequence[str] | None = None,
    params: Mapping[str, str] | None = None,
    stage_params: Mapping[str, Mapping[str, str]] | None = None,
    extra_inputs: Mapping[str, Path | str] | None = None,
    stage_extra_inputs: Mapping[str, Mapping[str, Path | str]] | None = None,
    initial_handoffs: Mapping[str, Path] | None = None,
    handoff_source_name: str | None = None,
    stage_handoff_sources: Mapping[str, str | None] | None = None,
    handoff_continuation: HandoffContinuationPolicy | None = None,
    stage_handoff_continuations: Mapping[str, HandoffContinuationPolicy | None] | None = None,
    freeze_dir: Path | None = None,
    max_batch_usd: float | None = None,
    stop_on_incomplete: bool = True,
    run_id: str | None = None,
    no_follow_up: bool = False,
) -> PipelineRunRecord:
    """Run all or a subset of stages in a pipeline package, chaining frozen handoffs.

    Supports mixing LLM agents and deterministic Python stages in the same run, and
    checkpoint-replay starting from ``initial_handoffs``.
    """
    pkg = Path(pkg).resolve()
    manifest = require_valid(pkg)
    manifest_sha = sha256_file(pkg / META_DIR / MANIFEST_NAME)
    rid = run_id or f"{manifest.pipeline_id}-{uuid4().hex[:8]}"
    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    freeze_root = Path(freeze_dir).resolve() if freeze_dir is not None else out_root / "handoffs"

    if stages is None:
        selected = list(manifest.stages)
    else:
        wanted = list(stages)
        known = {s.stage_id for s in manifest.stages}
        unknown = [s for s in wanted if s not in known]
        if unknown:
            raise PipelineError(f"unknown stage_id(s): {unknown}")
        selected = [s for s in manifest.stages if s.stage_id in set(wanted)]
        if [s.stage_id for s in selected] != wanted:
            raise PipelineError("stages must follow manifest order without duplicates")

    executor_map = dict(executors or {})
    for stage in selected:
        if stage.stage_id not in executor_map and default_executor is None:
            raise PipelineError(
                f"no executor configured for stage {stage.stage_id!r} (and no default_executor)"
            )

    frozen_handoffs: dict[str, Path] = {
        str(k): Path(v).resolve() for k, v in (initial_handoffs or {}).items()
    }
    initial_record = {k: str(v) for k, v in sorted(frozen_handoffs.items())}

    started_at = _utc_now()
    t0 = time.monotonic()
    records: list[StageRunRecord] = []
    cumulative_usd = 0.0
    cost_complete = True
    halted_reason: str | None = None

    for stage in selected:
        sid = stage.stage_id
        stage_exec = executor_map.get(sid, default_executor)
        assert stage_exec is not None
        is_python = isinstance(stage_exec, PythonStageExecutor) or (
            isinstance(stage_exec, str) and stage_exec.startswith("python:")
        )
        stage_kind: StageKind = "python" if is_python else "agent"

        if halted_reason is not None:
            records.append(
                StageRunRecord(
                    pipeline_id=manifest.pipeline_id,
                    stage_id=sid,
                    run_id=f"{rid}:{sid}",
                    stage_kind=stage_kind,
                    status="not_run",
                    package_dir=str(pkg),
                    package_manifest_sha256=manifest_sha,
                    error=halted_reason,
                )
            )
            continue

        if max_batch_usd is not None and not is_python:
            if not cost_complete:
                halted_reason = "skipped: prior stage cost unavailable under max_batch_usd"
            elif cumulative_usd >= max_batch_usd:
                halted_reason = (
                    f"skipped: cumulative observed USD {cumulative_usd:.4f} "
                    f"reached max_batch_usd {max_batch_usd:.4f}"
                )
            if halted_reason is not None:
                records.append(
                    StageRunRecord(
                        pipeline_id=manifest.pipeline_id,
                        stage_id=sid,
                        run_id=f"{rid}:{sid}",
                        stage_kind=stage_kind,
                        status="not_run",
                        package_dir=str(pkg),
                        package_manifest_sha256=manifest_sha,
                        error=halted_reason,
                    )
                )
                continue

        needed_stages = {c.stage for c in stage.consumes}
        stage_handoffs = {
            up: frozen_handoffs[up] for up in sorted(needed_stages) if up in frozen_handoffs
        }
        p_names = {p.name for p in stage.parameters}
        s_params = _select_stage_inputs(stage, params, stage_params, p_names)
        r_names = set(stage.runtime_inputs)
        s_extra = _select_stage_inputs(stage, extra_inputs, stage_extra_inputs, r_names)
        h_src = (
            stage_handoff_sources[sid]
            if stage_handoff_sources and sid in stage_handoff_sources
            else handoff_source_name
        )
        h_cont = (
            stage_handoff_continuations[sid]
            if stage_handoff_continuations and sid in stage_handoff_continuations
            else (None if is_python else handoff_continuation)
        )

        rec = run_pipeline_stage(
            pkg,
            sid,
            executor=stage_exec,
            output_dir=out_root,
            params=s_params,
            handoffs=stage_handoffs,
            extra_inputs=s_extra,
            handoff_source_name=h_src,
            handoff_continuation=None if no_follow_up else h_cont,
            no_follow_up=no_follow_up,
            freeze_dir=freeze_root,
            run_id=f"{rid}:{sid}",
        )
        records.append(rec)

        if rec.cost_usd is None:
            cost_complete = False
        else:
            cumulative_usd += rec.cost_usd

        if rec.status == "completed" and rec.freeze_dir is not None:
            frozen_handoffs[sid] = Path(rec.freeze_dir)
        elif stop_on_incomplete:
            halted_reason = f"stopped after stage {sid!r} ({rec.status})"

    finished_at = _utc_now()
    elapsed = max(0.0, time.monotonic() - t0)

    ran = [r for r in records if r.status != "not_run"]
    if all(r.status == "completed" for r in records):
        overall: Literal["completed", "incomplete", "failed"] = "completed"
    elif any(r.status == "failed" for r in records):
        overall = "failed"
    else:
        overall = "incomplete"

    def _sum_opt(values: list[int | None]) -> int | None:
        present = [v for v in values if v is not None]
        return sum(present) if present and len(present) == len(values) else None

    obs_usd = cumulative_usd if any(r.cost_usd is not None for r in ran) else None
    run_record = PipelineRunRecord(
        pipeline_id=manifest.pipeline_id,
        run_id=rid,
        package_dir=str(pkg),
        package_manifest_sha256=manifest_sha,
        status=overall,
        started_at=started_at,
        finished_at=finished_at,
        elapsed_seconds=elapsed,
        max_batch_usd=max_batch_usd,
        total_observed_usd=obs_usd,
        cost_complete=cost_complete and bool(ran),
        total_input_tokens=_sum_opt([r.input_tokens for r in ran]) if ran else None,
        total_output_tokens=_sum_opt([r.output_tokens for r in ran]) if ran else None,
        total_tokens=_sum_opt([r.total_tokens for r in ran]) if ran else None,
        initial_handoffs=initial_record,
        frozen_handoffs={k: str(v) for k, v in sorted(frozen_handoffs.items())},
        stages=records,
    )
    (out_root / "pipeline_run.json").write_text(
        run_record.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return run_record
