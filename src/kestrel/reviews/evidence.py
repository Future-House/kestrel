"""Read full review evidence from stored runs, independently of the activity projection."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from kestrel.api.files import sha256_bytes
from kestrel.api.paths import check_id
from kestrel.api.run_review import batch_result_location, batch_results, kosmos_records
from kestrel.api.store import NotFound, RunStore, SchemaDrift
from kestrel.execution.attachments import QUERY_CONTEXT_SKIP
from kestrel.models import AgentRunResult, EvaluationArtifact
from kestrel.models.handoff import HandoffManifest
from kestrel.reviews.models import EvidenceSelection, Mode, digest, encoded, read_json
from kestrel.stages.promote import HANDOFF_FILENAME

MAX_EVIDENCE = 64 * 1024 * 1024
MAX_ITEMS = 5000
MAX_ATTACHMENTS = 50
_SAFE_EXTENSIONS = {
    ".json", ".pdf", ".png", ".jpg", ".jpeg", ".txt", ".md", ".webp", ".yaml", ".yml",
}
_HTML_EXTENSIONS = {".html", ".htm"}


class ReviewError(ValueError):
    """A bounded, user-facing review workflow error."""


@dataclass
class EvidenceFile:
    label: str
    source: str
    data: bytes | None = field(repr=False)

    def download_suffix(self, *, allow_html: bool = False) -> str:
        suffix = PurePosixPath(self.source).suffix.lower()
        if suffix in _SAFE_EXTENSIONS or (allow_html and suffix in _HTML_EXTENSIONS):
            return suffix
        return ".txt" if suffix in {".csv", ".tsv"} else ".bin"

    def snapshot(self):
        return {
            "label": self.label,
            "source": self.source,
            "sha256": sha256_bytes(self.data) if self.data is not None else None,
        }


@dataclass
class Item:
    source: str
    kind: str
    context: Any = None
    output: Any = None
    notes: list[str] = field(default_factory=list)
    files: list[EvidenceFile] = field(default_factory=list)
    task_source: str | None = None

    def body(self):
        return {
            "kind": self.kind,
            "context": self.context,
            "output": self.output,
            "notes": self.notes,
        }

    def snapshot(self, run_id: str):
        files = [f.snapshot() for f in self.files]
        return {
            "item_id": digest([run_id, self.source]),
            "source": self.source,
            "kind": self.kind,
            "evidence_sha256": digest([self.body(), files]),
            "files": files,
            "task_source": self.task_source,
        }


def _file(root: Path, path: str | Path) -> tuple[str, bytes | None]:
    try:
        p = Path(path)
        if p.is_absolute():
            p = p.relative_to(root)
        if not p.parts:
            raise ValueError("empty path")
        for part in p.parts:
            check_id(part, "evidence path segment")
        p = RunStore(root)._file(*p.parts)
        with p.open("rb") as stream:
            data = stream.read(MAX_EVIDENCE + 1)
        return p.relative_to(root).as_posix(), data if len(data) <= MAX_EVIDENCE else None
    except (ValueError, NotFound, SchemaDrift, OSError, RuntimeError):
        return str(path), None


def _record(root: Path, path: Path, model):
    _, data = _file(root, path)
    if data is not None:
        try:
            return model.model_validate(read_json(data))
        except (ValueError, RecursionError):
            pass
    return None


def _attachments(context):
    values = context.get("attachments") or context.get("kestrel_attachments") or []
    for value in values if isinstance(values, list) else [values]:
        path = value if isinstance(value, str) else None
        if isinstance(value, dict):
            if value.get("review_role") == "handoff_context":
                continue
            path = value.get("path") or value.get("file_path")
        yield path if isinstance(path, str) else None


def collect(
    store: RunStore,
    run_id: str,
    mode: Mode,
    selection: EvidenceSelection,
    harvest_root: Path | None = None,
) -> list[Item]:
    items: list[Item] = []
    size = 0
    roots = list(dict.fromkeys([store.root, (harvest_root or store.root).resolve()]))
    captured: set[Path] = set()

    def add(item: Item):
        nonlocal size
        size += sum(len(f.data or b"") for f in item.files)
        # Canonical JSON size also bounds workbook-side text and hashing work.
        try:
            size += len(encoded(item.body()))
        except (ValueError, RecursionError) as exc:
            raise ReviewError("selected evidence contains invalid JSON values") from exc
        if size > MAX_EVIDENCE or len(items) >= MAX_ITEMS:
            raise ReviewError("selected run exceeds the review evidence limit")
        items.append(item)

    def trace_capture(root, directory):
        if directory in captured:
            return
        captured.add(directory)
        ref = directory.relative_to(root).as_posix()
        _, raw = _file(root, directory / "conversation.json")
        try:
            conversation = read_json(raw) if raw else {}
            messages = conversation.get("messages")
            has_more = conversation.get("has_more") is True
        except (ValueError, AttributeError, RecursionError):
            messages, has_more = None, False
        if isinstance(messages, list) and messages:
            for i, message in enumerate(messages):
                add(Item(f"{ref}/conversation.json#/messages/{i}", "Trace message", output=message))
        else:
            add(
                Item(
                    f"{ref}/conversation.json", "Trace message", notes=["Conversation unavailable."]
                )
            )
        if has_more:
            add(
                Item(
                    f"{ref}/conversation.json#/has_more",
                    "Trace capture",
                    notes=["The recorded conversation page indicates more messages are available."],
                )
            )
        folder = directory / "trajectories"
        try:
            paths = {p.name for p in folder.glob("*.json")} if folder.resolve() == folder else set()
        except (OSError, RuntimeError):
            paths = set()
        _, manifest_data = _file(root, directory / "manifest.json")
        try:
            manifest = read_json(manifest_data) if manifest_data else {}
        except (ValueError, RecursionError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        foreign_ids = manifest.get("foreign_execution_ids")
        foreign = (
            {v for v in foreign_ids if isinstance(v, str)}
            if isinstance(foreign_ids, list)
            else set()
        )
        statuses = manifest.get("status_codes")
        expected = [
            (".json", statuses.get("trajectories") if isinstance(statuses, dict) else None),
            (".history.json", manifest.get("history_sample_ids")),
        ]
        for suffix, ids in expected:
            for eid in ids if isinstance(ids, (list, dict)) else []:
                if isinstance(eid, str) and eid not in foreign:
                    paths.add(f"{eid}{suffix}")
        paths = {
            p for p in paths if p.removesuffix(".json").removesuffix(".history") not in foreign
        }
        if not paths:
            add(Item(f"{ref}/trajectories", "Trajectory", notes=["Trajectory files unavailable."]))
        for name in sorted(paths):
            # Expected file names originate in provider metadata, not in our file enumeration.
            try:
                check_id(name, "trajectory filename")
            except ValueError:
                continue
            path = folder / name
            _, data = _file(root, path)
            source = path.relative_to(root).as_posix()
            kind = "Trajectory history" if path.name.endswith(".history.json") else "Trajectory"
            add(
                Item(
                    source,
                    kind,
                    notes=[] if data is not None else ["Record unavailable."],
                    files=[EvidenceFile(kind, source, data)],
                )
            )

    override = store.root / selection.task_artifact if selection.task_artifact else None
    explicit = _record(store.root, override, EvaluationArtifact) if override else None
    if override and explicit is None:
        raise ReviewError("the declared task artifact is missing, unsafe, or invalid")
    override_matched = False

    def result_rows(path, result, artifact, artifact_path, original_base=None, *, linked=True):
        nonlocal override_matched
        if explicit and explicit.artifact_id == result["artifact_id"]:
            override_matched = True
            artifact, artifact_path = explicit, override
            original_base = None
        if artifact and artifact.artifact_id != result["artifact_id"]:
            artifact = None
        tasks = {t.task_id: t for t in artifact.tasks} if artifact else {}
        counts = Counter(t.task_id for t in artifact.tasks) if artifact else Counter()
        if not result["results"]:
            add(Item(path, "Final output", notes=["No task results recorded."]))
        for i, row in enumerate(result["results"]):
            ref = f"{path}#/results/{i}"
            response = row.get("response") or {}
            output = {k: response[k] for k in ("answer", "code", "citations") if response.get(k)}
            task = tasks.get(row["task_id"]) if counts[row["task_id"]] == 1 else None
            item = Item(ref, "Final output", output=output or None)
            if not output:
                item.notes.append("No answer, code, or citations recorded for this task.")
            if task:
                item.task_source = str(artifact_path)
                item.context = {
                    "prompt": task.prompt,
                    "options": task.options,
                    "context": {
                        k: v for k, v in task.context.items() if k not in QUERY_CONTEXT_SKIP
                    },
                }
                file_bytes = 0
                for j, attachment in enumerate(_attachments(task.context), 1):
                    if j > MAX_ATTACHMENTS:
                        raise ReviewError("task exceeds the attachment count limit")
                    source, data = (attachment or "unrecorded", None)
                    handoff = False
                    if attachment:
                        for base in roots:
                            bases = [artifact_path.parent, original_base, base]
                            for candidate in (p / attachment for p in bases if p is not None):
                                if not candidate.is_relative_to(base):
                                    continue
                                manifest = _record(
                                    base, candidate.parent / HANDOFF_FILENAME, HandoffManifest
                                )
                                handoff = candidate.name == HANDOFF_FILENAME or bool(
                                    manifest
                                    and any(
                                        candidate.name == (o.path or o.name)
                                        for o in manifest.outputs
                                    )
                                )
                                if handoff:
                                    break
                                source, data = _file(base, candidate)
                                if data is not None:
                                    break
                            if handoff or data is not None:
                                break
                    if not handoff:
                        file_bytes += len(data or b"")
                        if size + file_bytes > MAX_EVIDENCE:
                            raise ReviewError("selected run exceeds the review evidence limit")
                        item.files.append(EvidenceFile(f"Input artifact {j}", source, data))
                if task.context.get("data_storage_ids"):
                    item.notes.append("Provider input references are not resolved as local files.")
            else:
                item.notes.append("Matching task context unavailable.")
            add(item)
            if mode == "verbose":
                trace = response.get("trace")
                add(
                    Item(
                        f"{ref}/response",
                        "Task trace",
                        context=item.context,
                        output=response,
                        notes=[] if trace else ["No trace index recorded."],
                        files=item.files,
                        task_source=item.task_source,
                    )
                )
                if (
                    linked
                    and isinstance(trace, dict)
                    and trace.get("kind") == "kosmos_complete_log_index"
                ):
                    location = trace.get("kosmos_log_dir")
                    for base in roots if isinstance(location, str) else []:
                        directory = base / location
                        _, raw = _file(base, directory / "manifest.json")
                        if raw:
                            try:
                                manifest = read_json(raw)
                                if all(
                                    trace.get(k) and trace[k] == manifest.get(k)
                                    for k in ("session_id", "project_id")
                                ):
                                    trace_capture(base, directory)
                                    break
                            except (ValueError, AttributeError, RecursionError):
                                pass
                    else:
                        add(
                            Item(
                                f"{ref}/response/trace",
                                "Trajectory",
                                notes=["Linked provider trace unavailable."],
                            )
                        )

    def batch_context(root, path, item):
        result_path = root / path
        _, directory = batch_result_location(path)
        snapshot = root / directory / "inputs" / result_path.name
        artifact = _record(root, snapshot, EvaluationArtifact)
        original = root / item.artifact
        if artifact:
            return artifact, snapshot, original.parent
        return _record(root, original, EvaluationArtifact), original, None

    pipeline_pins = None
    if run_id.startswith("pipeline:"):
        from kestrel.pipelines.stage_runner import STAGE_RUN_SCHEMA_VERSION, StageRunRecord

        receipt = _record(store.root, Path(run_id.removeprefix("pipeline:")), StageRunRecord)
        if (receipt is None or receipt.schema_version != STAGE_RUN_SCHEMA_VERSION
                or receipt.status != "completed" or receipt.freeze_dir is None):
            raise ReviewError("expected a completed pipeline stage receipt under --runs-dir")
        if not selection.stage_outputs or selection.final_outputs or override:
            raise ReviewError("select explicit stage_outputs for a pipeline review")
        pipeline_pins = {
            Path(receipt.freeze_dir) / name: sha for name, sha in receipt.output_checksums.items()
        }
    elif run_id.startswith("batch:"):
        matches = [
            (r, path, item, result)
            for r in roots
            for _, path, item, result in batch_results(r, run_id)
        ]
        if len(matches) != 1:
            raise NotFound(run_id)
        root, path, item, result = matches[0]
        result_rows(path, result.model_dump(mode="json"), *batch_context(root, path, item))
    elif run_id.startswith("kosmos:"):
        matches = list(kosmos_records(store.root, run_id))
        if len(matches) != 1:
            raise NotFound(run_id)
        directory, record = matches[0]
        path = directory / "evaluation.json"
        result = (
            _record(store.root, path, AgentRunResult)
            if record.get("evaluation") == path.name
            else None
        )
        if mode == "verbose":
            trace_capture(store.root, directory / "provider")
        if result:
            task_info = (None, path, None)
            linked = record.get("batch_result")
            if isinstance(linked, str):
                location = batch_result_location(linked)
                if location is not None:
                    for _, ref, item, batch in batch_results(store.root, location[0]):
                        if batch == result:
                            task_info = batch_context(store.root, ref, item)
            result_rows(
                path.relative_to(store.root).as_posix(),
                result.model_dump(mode="json"),
                *task_info,
                linked=False,
            )
        else:
            add(
                Item(
                    path.relative_to(store.root).as_posix(),
                    "Final output",
                    notes=["No evaluation result. Conversation is not a verified final output."],
                )
            )
    else:
        record = store.run(run_id).data
        for case in dict.fromkeys(record["config"]["case_ids"]):
            for designer in dict.fromkeys(record["config"]["designers"]):
                base = f"{run_id}/agent_runs/{case}/{designer}"
                artifact_path = store.root / run_id / "artifacts" / case / f"{designer}.json"
                try:
                    loaded = store.agent_runs(run_id, case, designer).data
                    artifact = _record(store.root, artifact_path, EvaluationArtifact)
                except (NotFound, SchemaDrift):
                    add(Item(base, "Final output", notes=["Agent result files unavailable."]))
                    continue
                for name, result in [
                    (loaded["manifest"]["reference"], loaded["reference"]),
                    *(
                        (loaded["manifest"]["variants"][key], val)
                        for key, val in loaded["variants"].items()
                    ),
                ]:
                    result_rows(f"{base}/{name}", result, artifact, artifact_path)
    if override and not override_matched:
        raise ReviewError("the declared task artifact does not match a stored evaluation result")
    if not selection.stage_outputs:
        add(
            Item(
                "stage-outputs",
                "Stage-final output",
                notes=["No human-reviewable stage-final artifacts declared."],
            )
        )
    for scope, outputs in (("stage", selection.stage_outputs), ("final", selection.final_outputs)):
        kind = "Stage-final output" if scope == "stage" else "Final output artifact"
        for output in outputs:
            files = []
            file_bytes = 0
            for artifact in [output, *output.inputs]:
                if Path(artifact.path).name == HANDOFF_FILENAME:
                    raise ReviewError("handoff manifests are not reviewable artifacts")
                source, data = _file(store.root, artifact.path)
                file_bytes += len(data or b"")
                if size + file_bytes > MAX_EVIDENCE:
                    raise ReviewError("selected run exceeds the review evidence limit")
                files.append(EvidenceFile(artifact.label, source, data))
            if pipeline_pins is not None and (
                files[0].data is None
                or sha256_bytes(files[0].data) != pipeline_pins.get(store.root / output.path)
            ):
                raise ReviewError(
                    f"selected output {output.path!r} does not match the stage receipt"
                )
            add(
                Item(
                    f"{scope}:{output.path}",
                    kind,
                    context=output.context,
                    files=files,
                    notes=[] if files[0].data is not None else [f"{kind} unavailable."],
                )
            )
    if len({i.source for i in items}) != len(items):
        raise ReviewError("duplicate evidence source in selected run")
    return items
