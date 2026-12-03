"""Audited synthetic-fixture builder: ``spec -> generate -> verify -> review -> lock``."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kestrel.api.store import RunStore
from kestrel.callables import load_python_callable
from kestrel.designers import DesignContext
from kestrel.models import (
    DataProvenance,
    EvalTask,
    EvaluationArtifact,
    GeneratorInfo,
    GraderSpec,
    SourceRef,
)
from kestrel.models.common import canonical_json
from kestrel.recipes.bundles import (
    bundle_digest,
    file_entry_from_bytes,
    resolve_local_path,
    sha256_file,
    validate_relpath,
)
from kestrel.recipes.models import (
    Build,
    Recipe,
    RecipeAuthor,
    RecipeSource,
    SourceKind,
    dump_recipe,
)
from kestrel.recipes.steps import get_field, render, rows_sha256
from kestrel.recipes.verifier import (
    EXPERT_ACTOR,
    replay_and_verify,
    write_artifact,
)
from kestrel.synthetic.models import (
    SYNTHETIC_AUDIT_SCHEMA_VERSION,
    CheckVerdict,
    GeneratedCandidate,
    SyntheticBudgetRecord,
    SyntheticBuildCounts,
    SyntheticBuildRecord,
    SyntheticItemRecord,
    SyntheticSpec,
    load_synthetic_spec,
)
from kestrel.validity import answer_leaked, ground_truth_problems


class PaidApiNotAuthorizedError(PermissionError):
    """Raised when paid/live model generation is attempted without explicit authorization + caps."""


class BudgetExceededError(RuntimeError):
    """Raised when live USD or wall-time cap is exceeded during synthetic generation."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass
class GenerationBudget:
    """Explicit USD and monotonic wall-time budget enforced around ``generator_fn``."""

    allow_paid_api: bool = False
    max_usd: float | None = None
    max_wall_s: float | None = None
    started_monotonic: float = field(default_factory=lambda: time.monotonic())
    spent_usd: float = 0.0
    stop_reason: str | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.allow_paid_api:
            if self.max_usd is None or self.max_usd <= 0:
                raise ValueError("--allow-paid-api requires a positive --max-usd cap")
            if self.max_wall_s is None or self.max_wall_s <= 0:
                raise ValueError("--allow-paid-api requires a positive --max-wall-s cap")
        elif self.max_usd is not None and self.max_usd <= 0:
            raise ValueError("--max-usd must be positive")
        elif self.max_wall_s is not None and self.max_wall_s <= 0:
            raise ValueError("--max-wall-s must be positive")

    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_monotonic)

    def check_available(self) -> str | None:
        """Return stop reason if a cap is already exhausted, else ``None``."""
        if self.max_wall_s is not None and self.elapsed_seconds() >= self.max_wall_s:
            self.stop_reason = "max_wall_s"
            return self.stop_reason
        if self.max_usd is not None and self.spent_usd >= self.max_usd:
            self.stop_reason = "max_usd"
            return self.stop_reason
        return None

    def require_paid_api(self, *, estimated_cost_usd: float = 0.0) -> float | None:
        """Pre-dispatch check before a paid/live call; returns remaining wall-time seconds."""
        if not self.allow_paid_api:
            raise PaidApiNotAuthorizedError(
                "paid/live model generation requires --allow-paid-api with explicit "
                "--max-usd and --max-wall-s caps"
            )
        if estimated_cost_usd < 0:
            raise ValueError("estimated_cost_usd must be non-negative")
        elapsed = self.elapsed_seconds()
        if self.max_wall_s is not None:
            remaining_s = self.max_wall_s - elapsed
            if remaining_s <= 0.0:
                self.stop_reason = "max_wall_s"
                raise BudgetExceededError(
                    "max_wall_s",
                    "synthetic generation exceeded wall-time cap "
                    f"({elapsed:.2f}s >= {self.max_wall_s}s)",
                )
        else:
            remaining_s = None
        if (
            self.max_usd is not None
            and self.spent_usd + estimated_cost_usd > self.max_usd + 1e-12
        ):
            self.stop_reason = "max_usd"
            raise BudgetExceededError(
                "max_usd",
                "synthetic generation would exceed USD cap "
                f"({self.spent_usd + estimated_cost_usd:.4f} > {self.max_usd:.4f})",
            )
        return remaining_s

    def record_usage(
        self,
        *,
        cost_usd: float = 0.0,
        model: str = "",
        prompt_id: str = "",
        prompt_sha256: str | None = None,
        uses_paid_api: bool = True,
    ) -> None:
        """Record a live/paid call and enforce USD and wall-time limits."""
        if (uses_paid_api or cost_usd > 0.0) and not self.allow_paid_api:
            raise PaidApiNotAuthorizedError(
                "paid/live model generation requires --allow-paid-api with explicit "
                "--max-usd and --max-wall-s caps"
            )
        if cost_usd < 0:
            raise ValueError("cost_usd must be non-negative")
        elapsed = self.elapsed_seconds()
        if self.max_wall_s is not None and elapsed > self.max_wall_s:
            self.stop_reason = "max_wall_s"
            raise BudgetExceededError(
                "max_wall_s",
                "synthetic generation exceeded wall-time cap "
                f"({elapsed:.2f}s > {self.max_wall_s}s)",
            )
        if self.max_usd is not None and self.spent_usd + cost_usd > self.max_usd + 1e-12:
            self.stop_reason = "max_usd"
            raise BudgetExceededError(
                "max_usd",
                f"synthetic generation would exceed USD cap "
                f"({self.spent_usd + cost_usd:.4f} > {self.max_usd:.4f})",
            )
        self.spent_usd += cost_usd
        self.calls.append(
            {
                "model": model,
                "prompt_id": prompt_id,
                "prompt_sha256": prompt_sha256,
                "cost_usd": cost_usd,
                "elapsed_seconds": round(elapsed, 4),
            }
        )

    def as_record(self) -> SyntheticBudgetRecord:
        return SyntheticBudgetRecord(
            allow_paid_api=self.allow_paid_api,
            max_usd=self.max_usd,
            max_wall_s=self.max_wall_s,
            spent_usd=round(self.spent_usd, 6),
            elapsed_seconds=round(self.elapsed_seconds(), 4),
            stop_reason=self.stop_reason,
        )


@dataclass(frozen=True)
class GenerationContext:
    """Runtime context passed to ``generator_fn(target_case, ctx)``."""

    spec_id: str
    spec_sha256: str
    seed: int
    output_dir: Path
    allow_paid_api: bool
    budget: GenerationBudget


def _coerce_candidate(raw: GeneratedCandidate | dict[str, Any]) -> GeneratedCandidate:
    if isinstance(raw, GeneratedCandidate):
        return raw
    if isinstance(raw, dict):
        return GeneratedCandidate.model_validate(raw)
    raise TypeError(
        f"generator_fn must return GeneratedCandidate or dict, got {type(raw).__name__}"
    )


def _coerce_verdict(raw: CheckVerdict | dict[str, Any]) -> CheckVerdict:
    if isinstance(raw, CheckVerdict):
        return raw
    if isinstance(raw, dict):
        return CheckVerdict.model_validate(raw)
    raise TypeError(f"checker_fn must return CheckVerdict or dict, got {type(raw).__name__}")


def _write_candidate_files(
    item_id: str, files: dict[str, str | bytes], dest_dir: Path
) -> tuple[dict[str, dict[str, Any]], dict[str, str], str]:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    file_entries: dict[str, dict[str, Any]] = {}
    file_hashes: dict[str, str] = {}
    for raw_rel in sorted(files):
        rel_path = validate_relpath(raw_rel, label=f"candidate {item_id} file")
        norm = rel_path.as_posix()
        content = files[raw_rel]
        if isinstance(content, str):
            data = content.encode("utf-8")
        elif isinstance(content, bytes):
            data = content
        else:
            raise TypeError(
                f"candidate file {raw_rel!r} must be str or bytes, got {type(content).__name__}"
            )
        out_path = resolve_local_path(dest_dir, norm, label="candidate file")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        entry = file_entry_from_bytes(norm, data)
        file_entries[norm] = entry
        file_hashes[norm] = entry["sha256"]
    return file_entries, file_hashes, bundle_digest(file_entries)


def _builtin_candidate_checks(spec: SyntheticSpec, row: dict[str, Any], item_id: str) -> list[str]:
    failures: list[str] = []
    m = spec.map
    mapped_id = get_field(row, m.id_field)
    if mapped_id is None or str(mapped_id) != item_id:
        failures.append(f"id_field {m.id_field!r} value {mapped_id!r} != item_id {item_id!r}")
        return failures
    options = m.options
    if m.options_field:
        val = get_field(row, m.options_field)
        options = [str(o) for o in val] if isinstance(val, list) else None
    ref = get_field(row, m.reference_field)
    try:
        preview = EvalTask(
            construct_ids=list(m.construct_ids),
            family=m.family,
            construct_kind=m.construct_kind,
            prompt=render(m.prompt, row),
            context={k: render(v, row) for k, v in m.context.items()},
            options=list(options) if options is not None else None,
            reference=ref,
            grader=GraderSpec(
                kind=spec.grader.kind,
                params=spec.grader.params,
                preserves_source_semantics=spec.grader.preserves_source_semantics,
            ),
            required_tools=list(m.required_tools),
            source=SourceRef(source_id=spec.spec_id, original_item_id=item_id),
            tags=list(m.tags),
        )
    except Exception as exc:
        failures.append(f"task projection failed: {type(exc).__name__}: {exc}")
        return failures
    for prob in ground_truth_problems(preview):
        failures.append(f"ground_truth: {prob}")
    if answer_leaked(preview):
        failures.append("leakage: reference appears verbatim in prompt/context")
    return failures


def build_synthetic_fixtures(
    spec_path: str | Path,
    *,
    generator_ref: str,
    checker_ref: str,
    out_dir: str | Path,
    seed: int | None = None,
    allow_paid_api: bool = False,
    max_usd: float | None = None,
    max_wall_s: float | None = None,
    require_paid_caps: bool = False,
) -> SyntheticBuildRecord:
    """Run ``spec -> generator_fn -> checker_fn`` with explicit caps, provenance, and accounting."""
    if require_paid_caps and not allow_paid_api:
        raise PaidApiNotAuthorizedError(
            "paid generation requires --allow-paid-api together with --max-usd and --max-wall-s"
        )
    spec, spec_file_sha = load_synthetic_spec(spec_path)
    spec_sha = spec.spec_sha256()
    effective_seed = spec.seed if seed is None else seed

    gen_fn = load_python_callable(generator_ref, label="generator_fn")
    chk_fn = load_python_callable(checker_ref, label="checker_fn")

    budget = GenerationBudget(
        allow_paid_api=allow_paid_api, max_usd=max_usd, max_wall_s=max_wall_s
    )
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    candidates_dir = out / "candidates"

    ctx = GenerationContext(
        spec_id=spec.spec_id,
        spec_sha256=spec_sha,
        seed=effective_seed,
        output_dir=candidates_dir,
        allow_paid_api=allow_paid_api,
        budget=budget,
    )

    items: list[SyntheticItemRecord] = []
    warnings: list[str] = []
    stopped_reason: str | None = None

    for target_case in spec.cases:
        if stopped_reason is None:
            stopped_reason = budget.check_available()
        if stopped_reason is not None:
            items.append(
                SyntheticItemRecord(
                    item_id=target_case.item_id,
                    status="not_generated",
                    target=dict(target_case.target),
                    edge_cases=list(target_case.edge_cases),
                    expected_behavior=target_case.expected_behavior,
                    drop_reason=f"stopped before generation ({stopped_reason})",
                )
            )
            continue

        item_start = time.monotonic()
        try:
            raw_cand = gen_fn(target_case, ctx)
            cand = _coerce_candidate(raw_cand)
        except PaidApiNotAuthorizedError:
            raise
        except BudgetExceededError as exc:
            stopped_reason = exc.reason
            items.append(
                SyntheticItemRecord(
                    item_id=target_case.item_id,
                    status="not_generated",
                    target=dict(target_case.target),
                    edge_cases=list(target_case.edge_cases),
                    expected_behavior=target_case.expected_behavior,
                    drop_reason=f"stopped by budget ({exc.reason}): {exc}",
                )
            )
            continue
        except Exception as exc:
            items.append(
                SyntheticItemRecord(
                    item_id=target_case.item_id,
                    status="generation_failed",
                    target=dict(target_case.target),
                    edge_cases=list(target_case.edge_cases),
                    expected_behavior=target_case.expected_behavior,
                    drop_reason=f"generator error: {type(exc).__name__}: {exc}",
                )
            )
            continue

        if cand.item_id != target_case.item_id:
            items.append(
                SyntheticItemRecord(
                    item_id=target_case.item_id,
                    status="generation_failed",
                    target=dict(target_case.target),
                    edge_cases=list(target_case.edge_cases),
                    expected_behavior=target_case.expected_behavior,
                    drop_reason=(
                        f"generator returned mismatched item_id {cand.item_id!r} "
                        f"(expected {target_case.item_id!r})"
                    ),
                )
            )
            continue

        prov = cand.provenance
        if prov.wall_time_seconds is None:
            prov = prov.model_copy(
                update={"wall_time_seconds": round(max(0.0, time.monotonic() - item_start), 4)}
            )
        if prov.seed is None:
            prov = prov.model_copy(update={"seed": effective_seed})

        # Enforce paid-API authorization and caps if generator reported paid usage
        # (and didn't already record it via ctx.budget.record_usage).
        if prov.uses_paid_api or (prov.cost_usd is not None and prov.cost_usd > 0):
            if not allow_paid_api:
                raise PaidApiNotAuthorizedError(
                    f"item {target_case.item_id}: generator used paid/live API "
                    f"(model={prov.model!r}, cost_usd={prov.cost_usd}) without --allow-paid-api"
                )
            already_logged = any(
                c.get("prompt_id") == prov.prompt_id and c.get("model") == prov.model
                for c in budget.calls[-1:]
            )
            if not already_logged:
                try:
                    budget.record_usage(
                        cost_usd=float(prov.cost_usd or 0.0),
                        model=prov.model,
                        prompt_id=prov.prompt_id,
                        prompt_sha256=prov.prompt_sha256,
                        uses_paid_api=True,
                    )
                except BudgetExceededError as exc:
                    stopped_reason = exc.reason
                    items.append(
                        SyntheticItemRecord(
                            item_id=target_case.item_id,
                            status="not_generated",
                            target=dict(target_case.target),
                            edge_cases=list(target_case.edge_cases),
                            expected_behavior=target_case.expected_behavior,
                            provenance=prov,
                            drop_reason=f"stopped by budget ({exc.reason}): {exc}",
                        )
                    )
                    continue

        row = copy.deepcopy(cand.row)
        if spec.map.id_field not in row:
            row[spec.map.id_field] = target_case.item_id

        bundle_dir: Path | None = None
        bundle_relpath: str | None = None
        b_sha: str | None = None
        f_hashes: dict[str, str] = {}
        if cand.files:
            bundle_dir = candidates_dir / target_case.item_id
            file_entries, f_hashes, b_sha = _write_candidate_files(
                target_case.item_id, cand.files, bundle_dir
            )
            bundle_relpath = f"candidates/{target_case.item_id}"
            row["files"] = file_entries
            row["bundle_relpath"] = target_case.item_id
            row["bundle_sha256"] = b_sha

        cand_sha = "sha256:" + hashlib.sha256(canonical_json(row).encode("utf-8")).hexdigest()

        # Independent checker + built-in validity/leakage checks
        try:
            verdict = _coerce_verdict(chk_fn(target_case, cand, bundle_dir))
        except Exception as exc:
            items.append(
                SyntheticItemRecord(
                    item_id=target_case.item_id,
                    status="failed_check",
                    target=dict(target_case.target),
                    edge_cases=list(target_case.edge_cases),
                    expected_behavior=target_case.expected_behavior,
                    row=row,
                    candidate_sha256=cand_sha,
                    bundle_relpath=bundle_relpath,
                    bundle_sha256=b_sha,
                    file_sha256=f_hashes,
                    provenance=prov,
                    drop_reason=f"checker error: {type(exc).__name__}: {exc}",
                )
            )
            continue

        builtin_failures = _builtin_candidate_checks(spec, row, target_case.item_id)
        sep_warn: str | None = None
        if verdict.checker_model and verdict.checker_model == prov.model:
            sep_warn = (
                f"checker model {verdict.checker_model!r} matches generator model {prov.model!r}"
            )
            if sep_warn not in warnings:
                warnings.append(sep_warn)

        reasons: list[str] = []
        if not verdict.passed:
            reasons.append(verdict.detail or "checker returned passed=False")
        if not verdict.entails_target:
            reasons.append("checker: inputs do not entail target")
        if verdict.leakage_flags:
            reasons.append(f"checker leakage: {', '.join(verdict.leakage_flags)}")
        if verdict.defect_flags:
            reasons.append(f"checker defects: {', '.join(verdict.defect_flags)}")
        reasons.extend(builtin_failures)

        passed = not reasons
        items.append(
            SyntheticItemRecord(
                item_id=target_case.item_id,
                status="passed" if passed else "failed_check",
                target=dict(target_case.target),
                edge_cases=list(target_case.edge_cases),
                expected_behavior=target_case.expected_behavior,
                row=row,
                candidate_sha256=cand_sha,
                bundle_relpath=bundle_relpath,
                bundle_sha256=b_sha,
                file_sha256=f_hashes,
                provenance=prov,
                checker=verdict,
                builtin_failures=builtin_failures,
                model_separation_warning=sep_warn,
                drop_reason="; ".join(reasons) if reasons else None,
            )
        )

    n_spec = len(spec.cases)
    n_gen_fail = sum(1 for x in items if x.status == "generation_failed")
    n_not_gen = sum(1 for x in items if x.status == "not_generated")
    n_passed = sum(1 for x in items if x.status == "passed")
    n_failed = sum(1 for x in items if x.status == "failed_check")
    n_checked = n_passed + n_failed
    n_generated = n_checked
    n_dropped = n_spec - n_passed
    counts = SyntheticBuildCounts(
        spec_total=n_spec,
        generated=n_generated,
        generation_failed=n_gen_fail,
        not_generated=n_not_gen,
        checked=n_checked,
        passed=n_passed,
        failed=n_failed,
        dropped_total=n_dropped,
        pass_rate=round(n_passed / n_checked, 6) if n_checked else None,
    )
    record = SyntheticBuildRecord(
        spec_id=spec.spec_id,
        case_id=spec.case_id,
        spec_sha256=spec_sha,
        spec_file_sha256=spec_file_sha,
        spec=spec,
        seed=effective_seed,
        generator_ref=generator_ref,
        checker_ref=checker_ref,
        budget=budget.as_record(),
        counts=counts,
        items=items,
        warnings=warnings,
    )
    (out / "build.json").write_text(
        json.dumps(record.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return record


def load_synthetic_build(path: str | Path) -> tuple[SyntheticBuildRecord, str]:
    p = Path(path)
    raw = p.read_bytes()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    return SyntheticBuildRecord.model_validate_json(raw), digest


def _verify_candidate_files_on_disk(build_dir: Path, items: list[SyntheticItemRecord]) -> None:
    for item in items:
        if not item.bundle_relpath or not item.file_sha256:
            continue
        bundle_dir = resolve_local_path(build_dir, item.bundle_relpath, label="candidate bundle")
        for rel, want in item.file_sha256.items():
            fpath = resolve_local_path(bundle_dir, rel, label="candidate bundle file")
            if not fpath.is_file():
                raise ValueError(f"missing candidate bundle file {fpath}")
            got = sha256_file(fpath)
            if got != want:
                raise ValueError(
                    f"candidate bundle file {item.item_id}/{rel} changed ({got} != {want})"
                )


def _review_decisions(
    *,
    build_sha256: str,
    review_submission: str,
    runs_dir: Path,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Read a confirmed expert review submission for this synthetic build."""
    from kestrel.reviews.service import Reviews

    reviews = Reviews(RunStore(runs_dir))
    sub = reviews.submission(review_submission)
    manifest = reviews.manifest(sub["export_id"])
    if manifest.get("synthetic_build_sha256") != build_sha256:
        raise ValueError(
            "review submission does not match this build.json digest; "
            "export and import a review for this build first"
        )
    if sub.get("kind") != "human" or not EXPERT_ACTOR.fullmatch(str(sub.get("reviewer") or "")):
        raise ValueError(
            "locking reviewed synthetic fixtures requires an expert:<handle> submission"
        )
    dispositions: dict[str, str] = {}
    for row in sub.get("rows") or []:
        if row.get("criterion") != "disposition":
            continue
        snap = manifest["items"].get(row["item"])
        if snap is None:
            continue
        item_id = str(snap["source"])
        if row.get("status") == "scored" and isinstance(row.get("score"), str):
            dispositions[item_id] = row["score"]
    meta = {
        "submission_id": sub["submission_id"],
        "export_id": sub["export_id"],
        "reviewer": sub["reviewer"],
        "review_date": sub.get("review_date"),
        "reviewed_items": len(dispositions),
    }
    return dispositions, meta


def lock_synthetic_fixtures(
    build_path: str | Path,
    *,
    out_recipe: str | Path,
    out_artifact: str | Path,
    review_submission: str | None = None,
    runs_dir: str | Path | None = None,
    require_review: bool = False,
    license_allowlist: frozenset[str] | set[str] | None = None,
    recipe_id: str | None = None,
) -> tuple[Recipe, EvaluationArtifact]:
    """Lock surviving (and optionally human-reviewed) synthetic fixtures into a model-free recipe
    and versioned ``EvaluationArtifact`` (``provenance: generated``)."""
    bp = Path(build_path).resolve()
    build_dir = bp.parent
    build, build_sha = load_synthetic_build(bp)
    surviving = build.surviving_items()
    if not surviving:
        raise ValueError("no surviving synthetic fixtures passed verification; nothing to lock")
    _verify_candidate_files_on_disk(build_dir, surviving)

    if require_review and not review_submission:
        raise ValueError("--require-review needs --review-submission and --runs-dir")

    review_meta: dict[str, Any] | None = None
    review_excluded: list[dict[str, str]] = []
    dispositions: dict[str, str] = {}
    if review_submission:
        if runs_dir is None:
            raise ValueError("--review-submission requires --runs-dir")
        dispositions, review_meta = _review_decisions(
            build_sha256=build_sha,
            review_submission=review_submission,
            runs_dir=Path(runs_dir),
        )
        kept: list[SyntheticItemRecord] = []
        for item in surviving:
            disp = dispositions.get(item.item_id)
            if disp == "reject":
                review_excluded.append({"item_id": item.item_id, "reason": "review: rejected"})
            elif disp == "revise":
                review_excluded.append(
                    {"item_id": item.item_id, "reason": "review: needs_revision"}
                )
            elif require_review and disp != "accept":
                review_excluded.append({"item_id": item.item_id, "reason": "review: unreviewed"})
            else:
                kept.append(item)
        surviving = kept

    if not surviving:
        raise ValueError("no synthetic fixtures remain after applying review decisions")

    out_recipe_p = Path(out_recipe).resolve()
    out_artifact_p = Path(out_artifact).resolve()
    out_recipe_p.parent.mkdir(parents=True, exist_ok=True)
    out_artifact_p.parent.mkdir(parents=True, exist_ok=True)

    # Copy surviving multi-file candidate bundles alongside the locked recipe if present.
    locked_bundles_rel: str | None = None
    if any(item.bundle_relpath for item in surviving):
        bundles_dir = out_recipe_p.parent / f"{out_recipe_p.stem}_bundles"
        if bundles_dir.exists():
            shutil.rmtree(bundles_dir)
        bundles_dir.mkdir(parents=True, exist_ok=True)
        for item in surviving:
            if not item.bundle_relpath:
                continue
            src_dir = resolve_local_path(build_dir, item.bundle_relpath, label="candidate bundle")
            shutil.copytree(src_dir, bundles_dir / item.item_id)
        locked_bundles_rel = bundles_dir.name

    rows = [copy.deepcopy(item.row) for item in surviving if item.row is not None]
    models_used = sorted({item.provenance.model for item in surviving if item.provenance})
    prompts_used = sorted({item.provenance.prompt_id for item in surviving if item.provenance})
    gen_info = GeneratorInfo(
        model=", ".join(models_used) if models_used else "unknown",
        prompt_id=", ".join(prompts_used) if prompts_used else build.spec_id,
        seed=build.seed,
        notes=(
            f"Audited synthetic build {build.spec_id} (spec={build.spec_sha256}, "
            f"generator={build.generator_ref}, checker={build.checker_ref})."
        ),
    )

    rid = recipe_id or f"{build.spec_id}-locked"
    src = RecipeSource(
        source_id=build.spec_id,
        kind=SourceKind.INLINE,
        rows=rows,
        content_sha256=rows_sha256(rows),
        license=build.spec.license,
        provenance=DataProvenance.GENERATED,
        generator=gen_info,
    )
    recipe = Recipe(
        recipe_id=rid,
        case_id=build.case_id,
        title=build.spec.title or f"Synthetic fixtures ({build.spec_id})",
        description=build.spec.description,
        author=RecipeAuthor(
            kind="human" if review_meta else "fixture",
            name=review_meta["reviewer"] if review_meta else f"synthetic-builder:{build.spec_id}",
            models=models_used,
            notes=(
                f"Locked from audited synthetic build {build_sha} "
                f"(passed={build.counts.passed}/{build.counts.spec_total}, "
                f"locked={len(surviving)})."
            ),
        ),
        sources=[src],
        builds=[
            Build(source=src.source_id, steps=[], map=build.spec.map, grader=build.spec.grader)
        ],
        constructs=list(build.spec.constructs),
        known_gaps=[
            *build.spec.known_gaps,
            "Synthetic fixtures (provenance: generated) must be reported separately from real "
            "held-out accuracy.",
        ],
    )
    dump_recipe(recipe, out_recipe_p)

    allow = (
        license_allowlist
        if license_allowlist is not None
        else DesignContext(pools={}, work_dir=Path(".")).license_allowlist
    )
    res = replay_and_verify(
        recipe,
        license_allowlist=allow,
        offline=True,
        recipe_uri=os.path.relpath(out_recipe_p, out_artifact_p.parent),
    )
    artifact = res.artifact

    all_accepted_by_expert = bool(
        review_meta and all(dispositions.get(item.item_id) == "accept" for item in surviving)
    )
    if all_accepted_by_expert:
        updated_sources = [
            s.model_copy(update={"expert_reviewed": True})
            if s.provenance == DataProvenance.GENERATED
            else s
            for s in artifact.sources
        ]
        artifact = artifact.model_copy(update={"sources": updated_sources})

    audit_extra: dict[str, Any] = {
        "schema_version": SYNTHETIC_AUDIT_SCHEMA_VERSION,
        "spec_id": build.spec_id,
        "spec_sha256": build.spec_sha256,
        "spec_file_sha256": build.spec_file_sha256,
        "build_sha256": build_sha,
        "generator_ref": build.generator_ref,
        "checker_ref": build.checker_ref,
        "budget": build.budget.model_dump(mode="json"),
        "counts": {
            **build.counts.model_dump(mode="json"),
            "review_excluded": len(review_excluded),
            "locked": len(surviving),
        },
        "review_excluded": review_excluded,
        "review_submission": review_meta,
        "all_locked_items_expert_accepted": all_accepted_by_expert,
        "locked_bundles_dir": locked_bundles_rel,
        "warnings": list(build.warnings),
    }
    artifact = artifact.model_copy(
        update={"extra": {**artifact.extra, "synthetic_audit": audit_extra}}
    )
    write_artifact(artifact, out_artifact_p)
    return recipe, artifact
