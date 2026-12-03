"""Replay a recipe into an ``EvaluationArtifact`` with no agent and no model.

Guarantees (all enforced here, failing loudly):

- every HF source is pinned to a 40-hex commit SHA (``UnpinnedSourceError``);
- files come from the cache first; ``offline=True`` never touches the network; a missing file
  without a client is an error, never a silent skip;
- file and row-content sha256 are re-verified against the recipe (``HashMismatch``); a recipe
  without hashes is *unlocked* and only ``lock_recipe`` may fill them;
- ``python`` steps run only in a sandbox (``kestrel.sandbox``); with no backend they refuse;
- ``counterfactual`` steps require explicit ``allow_trusted_callables=True`` and validate parent
  lineage;
- a step that changes any row's reference without declaring ``changes_grading_semantics``
  raises ``UndeclaredGradingChange``;
- output is deterministic: replaying twice yields byte-identical artifacts.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kestrel.models import (
    DataProvenance,
    DataSource,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    GraderSpec,
    RecipeRef,
    SelectionProcedure,
    SourceRef,
    Transformation,
)
from kestrel.models.common import canonical_json
from kestrel.recipes.bundles import (
    read_bundle_source,
    read_local_flat_source,
    resolve_source_root,
)
from kestrel.recipes.counterfactual import (
    CounterfactualManifest,
    CounterfactualPairRecord,
    RowLineage,
    run_counterfactual_step,
)
from kestrel.recipes.hf_client import HFClient, _cache_path, file_sha256
from kestrel.recipes.models import (
    Build,
    CounterfactualStep,
    FilterStep,
    PerturbStep,
    PythonStep,
    Recipe,
    RecipeSource,
    RowFormat,
    SourceKind,
)
from kestrel.recipes.steps import (
    PERTURBATIONS,
    RecipeError,
    Row,
    UndeclaredGradingChange,
    get_field,
    predicate_holds,
    read_rows,
    render,
    rows_sha256,
    run_python_step,
)

RECIPE_REPLAY_VERSION = "kestrel.recipe_replay/v1"
MAX_EXCLUDED_LISTED = 200


class HashMismatch(RecipeError):
    pass


class UnlockedRecipe(RecipeError):
    pass


class SourceNotCached(RecipeError):
    pass


@dataclass
class ReplayReport:
    """Deterministic counts used by the verifier (also stored in ``artifact.extra``)."""

    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    builds: list[dict[str, Any]] = field(default_factory=list)
    selected: int = 0
    candidates: int = 0
    sandbox_backends: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": RECIPE_REPLAY_VERSION,
            "sources": self.sources,
            "builds": self.builds,
            "candidates": self.candidates,
            "selected": self.selected,
        }


@dataclass
class ReplayResult:
    artifact: EvaluationArtifact
    report: ReplayReport
    recipe: Recipe


# ---------------------------------------------------------------- source loading


def _fetch(
    src: RecipeSource, cache_dir: Path, client: HFClient | None, offline: bool
) -> dict[str, Path]:
    assert src.repo_id and src.revision
    out = {}
    for f in src.files:
        p = _cache_path(cache_dir, src.repo_id, src.revision, f)
        if not p.exists():
            if offline or client is None:
                raise SourceNotCached(
                    f"{src.repo_id}@{src.revision[:12]}:{f} not in cache {cache_dir} "
                    f"({'--offline' if offline else 'no HF client'}); fetch it first"
                )
            p = client.download(src.repo_id, src.revision, f, cache_dir)
        out[f] = p
    return out


def _verify_file_hashes(
    src: RecipeSource, files: dict[str, str], *, require_locked: bool, strict_keys: bool = False
) -> None:
    if require_locked and not src.file_sha256:
        raise UnlockedRecipe(f"{src.source_id}: no file_sha256; run recipe lock")
    if strict_keys and require_locked:
        extra = sorted(set(files) - set(src.file_sha256))
        missing = sorted(set(src.file_sha256) - set(files))
        if extra or missing:
            raise HashMismatch(
                f"{src.source_id}: bundle files differ from locked recipe "
                f"(missing={missing[:5]}, extra={extra[:5]})"
            )
    for f, h in files.items():
        want = src.file_sha256.get(f)
        if want is None and require_locked:
            raise UnlockedRecipe(f"{src.source_id}: no file_sha256 for {f}; run recipe lock")
        if want is not None and want != h:
            raise HashMismatch(f"{src.source_id}:{f} sha256 {h} != recipe {want}")
    if not require_locked:
        for f, want in src.file_sha256.items():
            if f in files and files[f] != want:
                raise HashMismatch(f"{src.source_id}:{f} sha256 {files[f]} != recipe {want}")


def load_source_rows(
    src: RecipeSource,
    *,
    cache_dir: Path,
    client: HFClient | None = None,
    offline: bool = True,
    require_locked: bool = True,
    local_root: Path | None = None,
) -> tuple[list[Row], dict[str, Any]]:
    """Rows of one source, with hashes verified. Returns (rows, record)."""
    src.check_pinned()
    extra_rec: dict[str, Any] = {}
    if src.kind == SourceKind.INLINE:
        rows = list(src.rows or [])
        files: dict[str, str] = {}
    elif src.kind == SourceKind.LOCAL:
        base_root = (local_root or Path.cwd()).resolve()
        assert src.format is not None
        if src.format == RowFormat.BUNDLE_DIR:
            bundle_root = resolve_source_root(base_root, src.path)
            rows, files, resolved_cases = read_bundle_source(
                bundle_root, explicit_cases=src.cases or None
            )
            _verify_file_hashes(src, files, require_locked=require_locked, strict_keys=True)
            extra_rec["cases"] = resolved_cases
        else:
            rows, files = read_local_flat_source(
                base_root, source_path=src.path, files=src.files, fmt=src.format
            )
            _verify_file_hashes(src, files, require_locked=require_locked, strict_keys=False)
    else:
        paths = _fetch(src, cache_dir, client, offline)
        files = {f: file_sha256(p) for f, p in paths.items()}
        _verify_file_hashes(src, files, require_locked=require_locked, strict_keys=False)
        assert src.format is not None
        rows = [r for f in src.files for r in read_rows(paths[f], src.format)]
    content = rows_sha256(rows)
    # Inline rows live in the recipe (covered by recipe_sha256); HF/local rows must be locked.
    if (
        src.content_sha256 is None
        and require_locked
        and src.kind in {SourceKind.HF, SourceKind.LOCAL}
    ):
        raise UnlockedRecipe(f"{src.source_id}: no content_sha256; run recipe lock")
    if src.content_sha256 is not None and src.content_sha256 != content:
        raise HashMismatch(f"{src.source_id}: row content {content} != recipe {src.content_sha256}")
    return rows, {"rows": len(rows), "content_sha256": content, "file_sha256": files, **extra_rec}


# ---------------------------------------------------------------- builds


def _refs(rows: list[Row], id_field: str, ref_field: str) -> dict[str, Any]:
    return {str(get_field(r, id_field)): canonical_json(get_field(r, ref_field)) for r in rows}


def _apply_steps(
    build: Build,
    rows: list[Row],
    *,
    sandbox,
    allow_trusted_callables: bool = False,
    bundle_root: Path | None = None,
    bundle_out: Path | None = None,
) -> tuple[
    list[Row],
    list[dict],
    list[Transformation],
    dict[str, str],
    dict[str, RowLineage],
    CounterfactualStep | None,
]:
    """Returns (rows, step records, shared transformations, excluded map, row lineage, cf step)."""
    id_f, ref_f = build.map.id_field, build.map.reference_field
    records, transforms, excluded = [], [], {}
    row_lineage: dict[str, RowLineage] = {}
    cf_step: CounterfactualStep | None = None
    for i, step in enumerate(build.steps):
        before = _refs(rows, id_f, ref_f)
        rec: dict[str, Any] = {"index": i, "op": step.op, "rows_in": len(rows)}
        if isinstance(step, FilterStep):
            kept = []
            for r in rows:
                if all(predicate_holds(p, r) for p in step.where):
                    kept.append(r)
                else:
                    excluded[str(get_field(r, id_f))] = (
                        f"filter[{i}]: {step.reason or 'predicate failed'}"
                    )
            rows = kept
        elif isinstance(step, PerturbStep):
            pert = PERTURBATIONS.get(step.name)
            if pert is None:
                raise RecipeError(
                    f"unknown perturbation {step.name!r}; known: {sorted(PERTURBATIONS)}"
                )
            if step.changes_grading_semantics != pert.changes_grading_semantics:
                raise UndeclaredGradingChange(
                    f"perturbation {step.name} changes grading semantics="
                    f"{pert.changes_grading_semantics}, recipe declares "
                    f"{step.changes_grading_semantics}"
                )
            rows = [pert.fn(r, dict(step.params), str(get_field(r, id_f))) for r in rows]
            transforms.append(
                Transformation(
                    name=f"perturb:{step.name}",
                    params=step.params,
                    changes_grading_semantics=step.changes_grading_semantics,
                )
            )
            rec["name"] = step.name
        elif isinstance(step, PythonStep):
            if sandbox is None:
                from kestrel.sandbox import select_sandbox

                sandbox = select_sandbox()
            rows, prec = run_python_step(step, rows, sandbox=sandbox, id_field=id_f)
            rec.update(prec)
            surviving = {str(get_field(r, id_f)) for r in rows}
            for k in before:
                if k not in surviving:
                    excluded.setdefault(k, f"python[{i}]: dropped by sandboxed step")
            transforms.append(
                Transformation(
                    name="python",
                    params={"code_sha256": step.code_sha256},
                    changes_grading_semantics=step.changes_grading_semantics,
                )
            )
        elif isinstance(step, CounterfactualStep):
            if cf_step is not None:
                raise RecipeError("at most one counterfactual step per build is supported")
            rows, step_lineage, crec = run_counterfactual_step(
                step,
                rows,
                id_field=id_f,
                reference_field=ref_f,
                allow_trusted_callables=allow_trusted_callables,
                bundle_root=bundle_root,
                bundle_out=bundle_out,
            )
            row_lineage.update(step_lineage)
            cf_step = step
            rec.update(crec)
        if not isinstance(step, CounterfactualStep):
            after = _refs(rows, id_f, ref_f)
            changed = sorted(k for k, v in after.items() if k in before and before[k] != v)
            rec["changed_reference"] = len(changed)
            declared = getattr(step, "changes_grading_semantics", False)
            if changed and not declared:
                raise UndeclaredGradingChange(
                    f"step {i} ({step.op}) changed the reference of {len(changed)} rows "
                    f"(e.g. {changed[:3]}) without declaring changes_grading_semantics: true"
                )
        rec["rows_out"] = len(rows)
        records.append(rec)
    return rows, records, transforms, excluded, row_lineage, cf_step


def _to_task(
    build: Build,
    src: RecipeSource,
    row: Row,
    transforms: list[Transformation],
    *,
    lineage: RowLineage | None = None,
    cf_changes_semantics: bool | None = None,
) -> EvalTask:
    m = build.map
    item_id = get_field(row, m.id_field)
    if item_id is None or item_id == "":
        raise RecipeError(f"row without {m.id_field!r} in source {src.source_id}")
    options = m.options
    if m.options_field:
        val = get_field(row, m.options_field)
        options = [str(o) for o in val] if isinstance(val, list) else None
    ref = get_field(row, m.reference_field)
    task_transforms = list(transforms)
    if lineage is not None:
        task_transforms.append(
            Transformation(
                name=f"counterfactual:{lineage.perturbation_id}",
                params={"expected_shift": lineage.expected_shift.value},
                changes_grading_semantics=cf_changes_semantics,
            )
        )
    return EvalTask(
        construct_ids=list(m.construct_ids),
        family=m.family,
        construct_kind=m.construct_kind,
        prompt=render(m.prompt, row),
        context={k: render(v, row) for k, v in m.context.items()},
        options=list(options) if options is not None else None,
        reference=ref,
        grader=GraderSpec(
            kind=build.grader.kind,
            params=build.grader.params,
            preserves_source_semantics=build.grader.preserves_source_semantics,
        ),
        required_tools=list(m.required_tools),
        source=SourceRef(
            source_id=src.source_id,
            original_item_id=str(item_id),
            transformations=task_transforms,
            parent_item_id=lineage.parent_item_id if lineage else None,
            perturbation_id=lineage.perturbation_id if lineage else None,
            expected_shift=lineage.expected_shift.value if lineage else None,
        ),
        split=None,
        tags=list(m.tags),
    )


def _select(
    tasks: list[tuple[EvalTask, str]], recipe: Recipe
) -> tuple[list[EvalTask], list[EvalTask]]:
    """Deterministic seeded (optionally stratified round-robin) selection."""
    sel = recipe.selection
    uniq: dict[str, tuple[EvalTask, str]] = {}
    for t, stratum in tasks:
        uniq.setdefault(t.task_id, (t, stratum))
    ordered = [uniq[k] for k in sorted(uniq)]
    if sel.size is None or sel.size >= len(ordered):
        return [t for t, _ in ordered], []
    rng = random.Random(sel.seed)
    if not sel.stratify_by:
        chosen_ids = {t.task_id for t, _ in rng.sample(ordered, sel.size)}
    else:
        strata: dict[str, list[EvalTask]] = {}
        for t, s in ordered:
            strata.setdefault(s, []).append(t)
        for s in sorted(strata):
            rng.shuffle(strata[s])
        chosen_ids, i = set(), 0
        while len(chosen_ids) < sel.size:
            for s in sorted(strata):
                if i < len(strata[s]) and len(chosen_ids) < sel.size:
                    chosen_ids.add(strata[s][i].task_id)
            i += 1
    chosen = [t for t, _ in ordered if t.task_id in chosen_ids]
    rest = [t for t, _ in ordered if t.task_id not in chosen_ids]
    return chosen, rest


def _data_source(recipe: Recipe, src: RecipeSource, content: str) -> DataSource:
    if src.kind == SourceKind.HF:
        return DataSource(
            source_id=src.source_id,
            kind="hf",
            uri=f"hf:{src.repo_id}",
            revision=src.revision,
            license=src.license,
            provenance=src.provenance,
            citation=src.citation,
            config=src.config,
            split=src.split,
            content_sha256=content,
        )
    if src.kind == SourceKind.LOCAL:
        loc = src.path or ",".join(src.files)
        return DataSource(
            source_id=src.source_id,
            kind="local",
            uri=f"local:{loc}",
            revision=content,
            license=src.license,
            provenance=src.provenance,
            citation=src.citation,
            split=src.split,
            content_sha256=content,
            generator=src.generator,
            expert_reviewed=False if src.provenance == DataProvenance.GENERATED else None,
        )
    return DataSource(
        source_id=src.source_id,
        kind="generated" if src.provenance == DataProvenance.GENERATED else "inline",
        uri=f"recipe:{recipe.recipe_id}#{src.source_id}",
        revision=content,
        license=src.license,
        provenance=src.provenance,
        citation=src.citation,
        split=src.split,
        content_sha256=content,
        generator=src.generator,
        expert_reviewed=False if src.provenance == DataProvenance.GENERATED else None,
    )


def replay_recipe(
    recipe: Recipe,
    *,
    cache_dir: str | Path = ".kestrel/cache",
    client: HFClient | None = None,
    offline: bool = True,
    sandbox=None,
    recipe_uri: str | None = None,
    local_root: str | Path | None = None,
    allow_trusted_callables: bool = False,
    bundle_out: str | Path | None = None,
) -> ReplayResult:
    from kestrel.reviews.comparability import has_gate

    gated = has_gate(recipe.comparison)
    cache = Path(cache_dir)
    lroot = Path(local_root).resolve() if local_root is not None else None
    bout = Path(bundle_out).resolve() if bundle_out is not None else None
    for s in recipe.sources:
        s.check_pinned()  # refuse before touching anything
        if gated and s.content_sha256 is None:
            raise UnlockedRecipe("gated comparison needs locked inline input; run recipe lock")
    report = ReplayReport()
    loaded: dict[str, list[Row]] = {}
    bundle_roots: dict[str, Path] = {}
    for s in recipe.sources:
        rows, rec = load_source_rows(
            s, cache_dir=cache, client=client, offline=offline, local_root=lroot
        )
        loaded[s.source_id] = rows
        report.sources[s.source_id] = rec
        if s.kind == SourceKind.LOCAL and s.format == RowFormat.BUNDLE_DIR:
            bundle_roots[s.source_id] = resolve_source_root(lroot, s.path)

    candidates: list[tuple[EvalTask, str]] = []
    excluded: list[dict[str, Any]] = []
    lineage_by_task: dict[str, RowLineage] = {}
    last_cf_step: CounterfactualStep | None = None
    for b in recipe.builds:
        src = recipe.source(b.source)
        rows, steps, transforms, exc, row_lineage, cf_step = _apply_steps(
            b,
            loaded[b.source],
            sandbox=sandbox,
            allow_trusted_callables=allow_trusted_callables,
            bundle_root=bundle_roots.get(b.source),
            bundle_out=bout,
        )
        if cf_step is not None:
            last_cf_step = cf_step
        for st in steps:
            if st.get("sandbox_backend"):
                report.sandbox_backends.append(st.pop("sandbox_backend"))
        n_in = len(loaded[b.source])
        dropped_frac = max(0.0, round(1 - len(rows) / n_in, 6)) if n_in else 0.0
        report.builds.append(
            {
                "source": b.source,
                "rows_in": n_in,
                "rows_out": len(rows),
                "dropped_fraction": dropped_frac,
                "steps": steps,
            }
        )
        for k in sorted(exc):
            excluded.append({"source_id": b.source, "item_id": k, "reason": exc[k]})
        for r in rows:
            item_id = str(get_field(r, b.map.id_field))
            lin = row_lineage.get(item_id)
            stratum = (
                canonical_json(get_field(r, recipe.selection.stratify_by))
                if (recipe.selection.stratify_by)
                else ""
            )
            task = _to_task(
                b,
                src,
                r,
                transforms,
                lineage=lin,
                cf_changes_semantics=cf_step.changes_grading_semantics if cf_step else None,
            )
            if lin is not None:
                lineage_by_task[task.task_id] = lin
            candidates.append((task, stratum))

    chosen, rest = _select(candidates, recipe)
    report.candidates, report.selected = len({t.task_id for t, _ in candidates}), len(chosen)
    excluded += [
        {
            "source_id": t.source.source_id,
            "item_id": t.source.original_item_id,
            "reason": "not sampled",
        }
        for t in rest
        if t.source
    ]
    n_excluded = len(excluded)
    used = {t.source.source_id for t in chosen if t.source}

    extra: dict[str, Any] = {
        "recipe_replay": report.as_dict(),
        **({"comparison": recipe.comparison} if recipe.comparison is not None else {}),
    }
    if last_cf_step is not None:
        baseline_task_ids = {
            t.source.original_item_id: t.task_id
            for t in chosen
            if t.source is not None and t.source.parent_item_id is None
        }
        pairs: list[CounterfactualPairRecord] = []
        for t in chosen:
            lin = lineage_by_task.get(t.task_id)
            if lin is None:
                continue
            pairs.append(
                CounterfactualPairRecord(
                    variant_task_id=t.task_id,
                    baseline_task_id=baseline_task_ids.get(lin.parent_item_id),
                    variant_item_id=lin.variant_item_id,
                    parent_case_id=lin.parent_item_id,
                    perturbation_id=lin.perturbation_id,
                    expected_shift=lin.expected_shift,
                    rationale=lin.rationale,
                    bundle_relpath=lin.bundle_relpath,
                    bundle_sha256=lin.bundle_sha256,
                    file_sha256=lin.file_sha256,
                    metadata=lin.metadata,
                )
            )
        pairs.sort(key=lambda p: (p.parent_case_id, p.perturbation_id, p.variant_item_id))
        manifest = CounterfactualManifest(
            callable=last_cf_step.callable,
            params=dict(last_cf_step.params),
            include_baseline=last_cf_step.include_baseline,
            baseline_task_ids=dict(sorted(baseline_task_ids.items())),
            pairs=pairs,
        )
        extra["counterfactual"] = manifest.model_dump(mode="json")

    artifact = EvaluationArtifact(
        case_id=recipe.case_id,
        title=recipe.title or f"Recipe {recipe.recipe_id}",
        constructs=recipe.constructs,
        tasks=chosen,
        sources=[
            _data_source(recipe, s, report.sources[s.source_id]["content_sha256"])
            for s in recipe.sources
            if s.source_id in used or gated
        ],
        selection=SelectionProcedure(
            method="recipe_replay",
            seed=recipe.selection.seed,
            params={
                "size": recipe.selection.size,
                "stratify_by": recipe.selection.stratify_by,
                "excluded_total": n_excluded,
                "excluded_listed": min(n_excluded, MAX_EXCLUDED_LISTED),
            },
            excluded=excluded[:MAX_EXCLUDED_LISTED],
        ),
        generation=GenerationRecord(
            designer="recipe-replay",
            designer_version=RECIPE_REPLAY_VERSION,
            models=[],  # replay calls no model; the recipe author's models are in the notes
            manual_interventions=0,
            notes=f"Replayed from recipe {recipe.recipe_id} written by "
            f"{recipe.author.kind}:{recipe.author.name}"
            + (f" (models: {', '.join(recipe.author.models)})" if recipe.author.models else "")
            + ". No model was called during replay.",
        ),
        known_gaps=list(recipe.known_gaps),
        recipe=RecipeRef(recipe_id=recipe.recipe_id, sha256=recipe.recipe_sha256(), uri=recipe_uri),
        extra=extra,
    )
    return ReplayResult(artifact=artifact, report=report, recipe=recipe)


def lock_recipe(
    recipe: Recipe,
    *,
    cache_dir: str | Path = ".kestrel/cache",
    client: HFClient | None = None,
    offline: bool = True,
    local_root: str | Path | None = None,
) -> Recipe:
    """Fill ``file_sha256``/``content_sha256`` from the pinned sources (trust on first use: the
    locked recipe must then be reviewed). Existing hashes are verified, never overwritten."""
    cache = Path(cache_dir)
    lroot = Path(local_root).resolve() if local_root is not None else None
    new_sources = []
    for s in recipe.sources:
        _, rec = load_source_rows(
            s,
            cache_dir=cache,
            client=client,
            offline=offline,
            require_locked=False,
            local_root=lroot,
        )
        updates: dict[str, Any] = {
            "file_sha256": {**rec["file_sha256"], **s.file_sha256},
            "content_sha256": s.content_sha256 or rec["content_sha256"],
        }
        if s.kind == SourceKind.LOCAL and s.format == RowFormat.BUNDLE_DIR and not s.cases:
            updates["cases"] = list(rec.get("cases") or [])
        new_sources.append(s.model_copy(update=updates))
    return recipe.model_copy(update={"sources": new_sources})


def artifact_task_digest(artifact: EvaluationArtifact) -> str:
    """Digest of what a replay must reproduce: task ids + full task content + source pins."""
    from kestrel.models.common import stable_hash

    extras: list[Any] = []
    if "comparison" in artifact.extra:
        extras.append(artifact.extra["comparison"])
    if "counterfactual" in artifact.extra:
        extras.append(artifact.extra["counterfactual"])
    return stable_hash(
        [t.model_dump(mode="json") for t in artifact.tasks],
        [
            (s.source_id, s.uri, s.revision, s.content_sha256)
            for s in sorted(artifact.sources, key=lambda s: s.source_id)
        ],
        *extras,
        length=64,
    )
