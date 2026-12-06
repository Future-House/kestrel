"""Compile one package stage into a fresh-context ``TaskInput``.

The task carries the stage instructions (parameters substituted) as the prompt and the
stage's bundled inputs, runtime inputs, and checksum-verified upstream handoff files as
``context.attachments``. ``KosmosAgentUnderTest.run`` uploads those attachments and sends
the prompt as the opening message of a new session; it carries no earlier conversation.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from pydantic import Field

from kestrel.api.files import sha256_bytes
from kestrel.models import TaskInput
from kestrel.models.common import StrictModel
from kestrel.models.handoff import HandoffManifest
from kestrel.pipelines.package import FILES_DIR, PipelineError, _safe_name, require_valid
from kestrel.stages.promote import HANDOFF_FILENAME, sha256_file


class StageTask(StrictModel):
    pipeline_id: str
    stage_id: str
    task: TaskInput
    input_checksums: dict[str, str] = Field(
        description="Attachment name -> sha256 verified during task compilation."
    )
    upstream_handoffs: dict[str, str] = Field(default_factory=dict)


def _handoff_file(directory: Path, manifest: HandoffManifest, name: str) -> tuple[Path, str]:
    stage = manifest.stage_id
    out = next((o for o in manifest.outputs if o.name == name), None)
    if out is None or not out.sha256:
        raise PipelineError(f"stage {stage!r} handoff does not pin {name!r}")
    path = (directory / (out.path or out.name)).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise PipelineError(f"stage {stage!r} output {name!r} is missing or outside {directory}")
    actual = sha256_file(path)
    if actual != out.sha256:
        raise PipelineError(f"stage {stage!r} output {name!r} does not match its handoff sha256")
    return path, actual


def _runtime_input_file(name: str, raw_path: Path) -> tuple[str, Path, str]:
    try:
        safe = _safe_name(name, "runtime input name")
    except ValueError as exc:
        raise PipelineError(str(exc)) from None
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        raise PipelineError(f"runtime input {safe!r} not found at {raw_path}")
    return safe, path, sha256_file(path)


def build_stage_task(
    pkg: Path,
    stage_id: str,
    *,
    params: dict[str, str] | None = None,
    handoffs: dict[str, Path] | None = None,
    extra_inputs: Mapping[str, Path | str] | None = None,
) -> StageTask:
    """Validate the package, then resolve one stage from the owned copy only."""
    pkg = Path(pkg).resolve()
    manifest = require_valid(pkg)
    stage = manifest.stage(stage_id)
    params = dict(params or {})
    handoffs = {sid: Path(directory).resolve() for sid, directory in (handoffs or {}).items()}
    runtime = {str(k): Path(v) for k, v in (extra_inputs or {}).items()}

    declared = {p.name for p in stage.parameters}
    if set(params) != declared:
        raise PipelineError(
            f"stage {stage_id!r} parameters: missing {sorted(declared - set(params))}, "
            f"unknown {sorted(set(params) - declared)}"
        )
    needed = {c.stage for c in stage.consumes}
    if set(handoffs) != needed:
        raise PipelineError(
            f"stage {stage_id!r} handoffs: missing {sorted(needed - set(handoffs))}, "
            f"unused {sorted(set(handoffs) - needed)}"
        )
    declared_runtime = set(stage.runtime_inputs)
    if declared_runtime and set(runtime) != declared_runtime:
        raise PipelineError(
            f"stage {stage_id!r} runtime inputs: "
            f"missing {sorted(declared_runtime - set(runtime))}, "
            f"unknown {sorted(set(runtime) - declared_runtime)}"
        )

    parts = []
    for rel in stage.instructions:
        try:
            parts.append((pkg / FILES_DIR / rel).read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            raise PipelineError(f"instruction file is not UTF-8 text: {rel}") from None
    prompt = "\n\n".join(parts)
    for p in stage.parameters:
        if p.placeholder not in prompt:
            raise PipelineError(f"placeholder {p.placeholder!r} does not occur in the instructions")
        prompt = prompt.replace(p.placeholder, params[p.name])
    left = [p.placeholder for p in stage.parameters if p.placeholder in prompt]
    if left:
        raise PipelineError(f"placeholders remain after substitution: {left}")

    pins = {f.path: f.sha256 for f in manifest.files}
    attachments: list[dict[str, str]] = []
    checksums: dict[str, str] = {}
    for item in stage.inputs:
        attachments.append({"path": str(pkg / FILES_DIR / item.path), "name": item.name})
        checksums[item.name] = pins[item.path]
    for name in sorted(runtime):
        safe, path, digest = _runtime_input_file(name, runtime[name])
        if safe in checksums:
            raise PipelineError(
                f"stage {stage_id!r}: runtime input {safe!r} collides with a bundled input"
            )
        attachments.append({"path": str(path), "name": safe})
        checksums[safe] = digest
    upstream = {}
    upstream_digests = {}
    for sid, directory in sorted(handoffs.items()):
        path = directory / HANDOFF_FILENAME
        raw = path.read_bytes()
        frozen = HandoffManifest.model_validate_json(raw)
        if frozen.stage_id != sid:
            raise PipelineError(f"{path} is for stage {frozen.stage_id!r}, not {sid!r}")
        if frozen.n_pending:
            raise PipelineError(f"stage {sid!r} handoff has {frozen.n_pending} pending items")
        upstream[sid] = frozen
        upstream_digests[sid] = sha256_bytes(raw)
    for c in stage.consumes:
        if c.name in checksums:
            raise PipelineError(
                f"stage {stage_id!r}: consumed output {c.name!r} collides with an input"
            )
        path, digest = _handoff_file(handoffs[c.stage], upstream[c.stage], c.name)
        attachments.append({"path": str(path), "name": c.name})
        checksums[c.name] = digest

    task = TaskInput(
        task_id=f"{manifest.pipeline_id}:{stage_id}",
        prompt=prompt,
        context={"attachments": attachments},
        family=stage_id,
    )
    return StageTask(
        pipeline_id=manifest.pipeline_id,
        stage_id=stage_id,
        task=task,
        input_checksums=checksums,
        upstream_handoffs=upstream_digests,
    )
