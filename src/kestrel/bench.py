"""Runner for evaluation-design suites.

Phases (the order enforces invariant 1 structurally):

1. **Design**: every (case, designer) pair produces an artifact from ``request.designer_view()``
   and a ``DesignContext``. No agent or variant has run yet, so no run data exists to leak.
2. **Validate + execute**: artifacts are re-validated from disk; the reference agent and every
   approved variant run on each artifact; direction-aware detection.
3. **Metrics**: core + request-driven + user (variants, acceptance criteria, profile).

Run directory layout::

    <runs_dir>/<run_id>/
      run.json                          config, environment, outcomes, metrics, detections
      report.md                         human-readable report
      artifacts/<case>/<designer>.json  normalized evaluation artifacts
      agent_runs/<case>/<designer>/manifest.json            variant id -> file name
      agent_runs/<case>/<designer>/{reference,variant__<safe id>}.json
      inputs/                           byte-for-byte copies of the run's inputs (see
                                        ``BenchRun.inputs``): suite.yaml, cases/, agent spec,
                                        unscoped variant set + approval log, metric profile, prereg
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import re
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import Any

import yaml

from kestrel import RESULTS_DIR, __version__
from kestrel.benchmarks import Suite, load_suite
from kestrel.designers import DesignContext, EvalDesigner, default_registry
from kestrel.designers.base import DesignerUnavailable
from kestrel.metrics import AggregationPolicy, MetricContext, compute_metrics
from kestrel.metrics.profile import MetricProfile, metrics_for_request
from kestrel.models import DesignOutcome, DesignRequest, DesignStatus, Split, stable_hash
from kestrel.models.common import sha256_text
from kestrel.models.run import (
    AgentRunsManifest,
    BenchRun,
    InputFile,
    RunInputs,
    clean_git_commit,
    run_caveats,
)
from kestrel.models.validate import validate_artifact_file
from kestrel.mutations import resolve_agent
from kestrel.recipes.verifier import check_replay, review_gate
from kestrel.reports import write_report
from kestrel.variants.approval import intervention_summary, load_variant_set, read_log
from kestrel.variants.detection import detect_variants
from kestrel.variants.service import design_view


def environment_metadata(root: Path) -> dict[str, Any]:
    def ver(pkg: str) -> str | None:
        try:
            return metadata.version(pkg)
        except metadata.PackageNotFoundError:
            return None

    try:
        # In a repo without commits rev-parse prints the literal "HEAD": keep only real SHAs.
        commit = clean_git_commit(
            subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
        )
    except Exception:
        commit = None
    return {
        "kestrel_version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "packages": {p: ver(p) for p in ("pydantic", "pyyaml", "typer", "fhaviary", "ldp")},
        "git_commit": commit,
    }


def load_expert_labels(suite: Suite, case_id: str, designer: str) -> dict[str, float]:
    d = suite.experts_dir
    if d is None:
        return {}
    p = d / "labels" / f"{case_id}__{designer}.yaml"
    if not p.exists():
        return {}
    raw = yaml.safe_load(p.read_text()) or {}
    return {k: float(v) for k, v in (raw.get("labels") or {}).items()}


def _dump(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        obj.model_dump_json(indent=2)
        if hasattr(obj, "model_dump_json")
        else json.dumps(obj, indent=2, default=str)
    )
    path.write_text(text + "\n", encoding="utf-8")


def _design_one(
    designer: EvalDesigner, case: DesignRequest, ctx: DesignContext, run_dir: Path
) -> tuple[DesignOutcome, Path | None]:
    name = designer.info.name
    view = case.designer_view()  # invariant 1: static spec only, no adapter handle
    av = designer.check_case(view, ctx)
    if not av.available:
        return DesignOutcome(
            designer=name, case_id=case.case_id, status=DesignStatus.UNSUPPORTED, reason=av.reason
        ), None
    t0 = time.perf_counter()
    try:
        art = designer.design(view, ctx)
    except DesignerUnavailable as exc:
        return DesignOutcome(
            designer=name, case_id=case.case_id, status=DesignStatus.UNSUPPORTED, reason=str(exc)
        ), None
    except Exception as exc:
        return DesignOutcome(
            designer=name,
            case_id=case.case_id,
            status=DesignStatus.FAILED,
            reason=f"{type(exc).__name__}: {exc}",
            wall_time_seconds=time.perf_counter() - t0,
        ), None
    path = run_dir / "artifacts" / case.case_id / f"{name}.json"
    _dump(path, art)
    return DesignOutcome(
        designer=name,
        case_id=case.case_id,
        status=DesignStatus.SUPPORTED,
        artifact_path=str(path.relative_to(run_dir)),
        wall_time_seconds=time.perf_counter() - t0,
    ), path


def _file_sha(path: Path | None) -> str | None:
    return sha256_text(path.read_text(encoding="utf-8")) if path and path.exists() else None


_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def variant_file_names(variant_ids: list[str]) -> dict[str, str]:
    """Variant id -> ``variant__<safe id>.json``; unsafe characters become ``_``.

    Flattening is not injective (``a:b`` and ``a_b`` collide), so colliding ids get a short
    hash suffix; ``manifest.json`` records the mapping either way.
    """
    out: dict[str, str] = {}
    used: set[str] = set()
    for vid in variant_ids:
        stem = "variant__" + _UNSAFE_NAME.sub("_", vid)
        name = f"{stem}.json"
        if name in used:
            name = f"{stem}__{hashlib.sha256(vid.encode()).hexdigest()[:8]}.json"
        used.add(name)
        out[vid] = name
    return out


def _snapshot(src: Path, run_dir: Path, rel: str, suite_root: Path) -> InputFile:
    """Copy ``src`` byte-for-byte to ``run_dir/inputs/rel`` and record its hash."""
    data = src.read_bytes()
    dest = run_dir / "inputs" / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    try:
        source = src.resolve().relative_to(suite_root.resolve()).as_posix()
    except ValueError:
        source = str(src)
    return InputFile(
        path=dest.relative_to(run_dir).as_posix(),
        source=source,
        sha256="sha256:" + hashlib.sha256(data).hexdigest(),
    )


def _snapshot_dev_variants(
    vpath: Path, vlog: Path | None, run_dir: Path, suite_root: Path
) -> tuple[InputFile, InputFile | None, dict[str, Any]]:
    """Snapshot dev-split variants and matching log entries so held-out variants stay sealed."""
    proj = design_view(load_variant_set(vpath, require_logged=False))
    dev_ids = {v.id for v in proj.variants}
    dest = run_dir / "inputs" / "variants" / vpath.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(proj.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    dest.write_text(body, encoding="utf-8")
    try:
        vsource = vpath.resolve().relative_to(suite_root.resolve()).as_posix()
    except ValueError:
        vsource = str(vpath)
    vs_input = InputFile(
        path=dest.relative_to(run_dir).as_posix(),
        source=f"<dev projection of {vsource}>",
        sha256="sha256:" + hashlib.sha256(dest.read_bytes()).hexdigest(),
    )

    log_input: InputFile | None = None
    entries = [e for e in read_log(vpath) if e.target in dev_ids]
    if vlog and vlog.exists():
        ldest = run_dir / "inputs" / "variants" / vlog.name
        ltext = "".join(e.model_dump_json() + "\n" for e in entries)
        ldest.write_text(ltext, encoding="utf-8")
        try:
            lsource = vlog.resolve().relative_to(suite_root.resolve()).as_posix()
        except ValueError:
            lsource = str(vlog)
        log_input = InputFile(
            path=ldest.relative_to(run_dir).as_posix(),
            source=f"<dev projection of {lsource}>",
            sha256="sha256:" + hashlib.sha256(ldest.read_bytes()).hexdigest(),
        )
    counts: dict[str, int] = {}
    for e in entries:
        counts[e.action] = counts.get(e.action, 0) + 1
    summary = {
        "log": (vlog.relative_to(suite_root).as_posix() if vlog else ""),
        "manual_interventions": len(entries),
        "by_action": counts,
        "actors": sorted({e.actor for e in entries}),
    }
    return vs_input, log_input, summary


def snapshot_inputs(
    suite: Suite,
    cases: list[DesignRequest],
    run_dir: Path,
    *,
    profile: MetricProfile | None,
    profile_path: str | Path | None,
    prereg_path: str | Path | None,
    split: str = "all",
) -> RunInputs:
    """Copy selected source inputs into ``run_dir/inputs``."""
    from kestrel.variants.approval import log_path

    root = suite.root

    def snap(src: Path, rel: str) -> InputFile:
        return _snapshot(src, run_dir, rel, root)

    case_files: dict[str, InputFile] = {}
    for c in cases:
        f = suite.case_files[c.case_id]
        case_files[c.case_id] = snap(f, f"cases/{f.name}")  # file names are unique per dir
    agent = suite.manifest.agent
    vpath = suite.variants_path if split in ("all", Split.DEV.value) else None
    vlog = log_path(vpath) if vpath else None
    if vpath and split == Split.DEV.value:
        vs_input, log_input, _ = _snapshot_dev_variants(vpath, vlog, run_dir, root)
    else:
        vs_input = snap(vpath, f"variants/{vpath.name}") if vpath else None
        log_input = snap(vlog, f"variants/{vlog.name}") if vlog and vlog.exists() else None
    prof = None
    if profile_path is not None:
        prof = snap(Path(profile_path), "metric_profile" + Path(profile_path).suffix)
    elif profile is not None:  # in-memory profile: snapshot its canonical YAML
        dest = run_dir / "inputs" / "metric_profile.yaml"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(yaml.safe_dump(profile.model_dump(mode="json"), sort_keys=False))
        prof = InputFile(
            path="inputs/metric_profile.yaml",
            source="<in-memory MetricProfile>",
            sha256="sha256:" + hashlib.sha256(dest.read_bytes()).hexdigest(),
        )
    return RunInputs(
        suite_manifest=snap(root / "suite.yaml", "suite.yaml"),
        cases=case_files,
        agent_spec=(
            snap(root / agent.spec, "agent_spec" + Path(agent.spec).suffix)
            if agent and agent.spec
            else None
        ),
        variant_set=vs_input,
        variant_log=log_input,
        metric_profile=prof,
        preregistration=(
            snap(Path(prereg_path), "preregistration" + Path(prereg_path).suffix)
            if prereg_path is not None
            else None
        ),
    )


def run_bench(
    suite_path: str | Path,
    *,
    designers: list[str] | None = None,
    split: str = "all",
    case_ids: list[str] | None = None,
    runs_dir: str | Path = RESULTS_DIR,
    run_id: str | None = None,
    seed: int = 0,
    imports_dir: str | Path | None = None,
    registry: dict[str, EvalDesigner] | None = None,
    allow_paid_api: bool = False,
    aut_max_usd: float | None = None,
    aut_max_wall_s: float | None = None,
    aut_stop_if_usage_unposted: bool = False,
    run_variants: bool = True,
    aggregation: AggregationPolicy | None = None,
    profile: MetricProfile | None = None,
    profile_path: str | Path | None = None,
    prereg_path: str | Path | None = None,
    hf_cache_dir: str | Path | None = None,
    baselines: list[str] | None = None,  # deprecated alias of `designers`
    run_mutations: bool | None = None,  # deprecated alias of `run_variants`
) -> Path:
    if baselines is not None:
        if designers is not None:
            raise ValueError("pass either designers or (deprecated) baselines, not both")
        designers = baselines
    if run_mutations is not None:
        run_variants = run_mutations
    if profile is None and profile_path is not None:
        profile = MetricProfile.load(profile_path)
    if aggregation is None and profile is not None:
        aggregation = profile.aggregation()

    suite = load_suite(suite_path)
    registry = registry or default_registry()
    names = designers or suite.manifest.designers or list(registry)
    unknown = [n for n in names if n not in registry]
    if unknown:
        raise KeyError(f"Unknown designers {unknown}; known: {sorted(registry)}")
    cases = suite.select(split, case_ids)
    variants = suite.variants() if run_variants else []
    if split != "all":
        variants = [v for v in variants if v.split == split]

    prereg_record = None
    if prereg_path is not None:
        from kestrel.prereg import check_run_against, load_preregistration

        prereg = load_preregistration(prereg_path)
        problems = check_run_against(
            prereg, suite=suite, designers=names, profile=profile, split=split
        )
        if problems:
            raise ValueError("Run deviates from pre-registration:\n- " + "\n- ".join(problems))
        prereg_record = {"study_id": prereg.study_id, "lock_hash": prereg.lock_hash}

    config = {
        "suite_path": str(suite_path),
        "designers": names,
        "split": split,
        "case_ids": [c.case_id for c in cases],
        "seed": seed,
        "imports_dir": str(imports_dir) if imports_dir else None,
        "allow_paid_api": allow_paid_api,
        "run_variants": run_variants,
        "hf_cache_dir": str(hf_cache_dir) if hf_cache_dir else None,
        "aggregation": aggregation.model_dump() if aggregation else None,
        "metric_profile": (
            {"name": profile.name, "hash": profile.profile_hash()} if profile else None
        ),
        "preregistration": prereg_record,
        "designer_info": {n: registry[n].info.model_dump() for n in names},
    }
    fingerprint = suite.fingerprint()
    created = dt.datetime.now(dt.UTC)
    run_id = run_id or f"{created:%Y%m%dT%H%M%SZ}-{stable_hash(config, fingerprint, length=8)}"
    run_dir = Path(runs_dir) / run_id
    if (run_dir / "run.json").exists():
        raise FileExistsError(f"run {run_id!r} already exists; choose a new run ID")
    run_dir.mkdir(parents=True, exist_ok=True)
    # Snapshot selected inputs before execution. Scoped runs record effective variants in run.json.
    inputs = snapshot_inputs(
        suite,
        cases,
        run_dir,
        profile=profile,
        profile_path=profile_path,
        prereg_path=prereg_path,
        split=split,
    )

    ctx = DesignContext(
        pools=suite.pools,
        work_dir=run_dir / "work",
        experts_dir=suite.experts_dir,
        imports_dir=Path(imports_dir) if imports_dir else None,
        seed=seed,
        allow_paid_api=allow_paid_api,
    )

    # ---- Phase 1: all designs, before any agent or variant runs.
    designed: list[tuple[DesignRequest, str, DesignOutcome, Path | None]] = []
    for case in cases:
        for name in names:
            outcome, path = _design_one(registry[name], case, ctx, run_dir)
            designed.append((case, name, outcome, path))

    # ---- Phases 2-3: validate, execute reference + variants, metrics.
    agent_cfg = suite.manifest.agent
    outcomes, metrics, detections, aggregates = [], {}, {}, {}
    gated: list[str] = []
    for case, name, outcome, path in designed:
        outcomes.append(outcome)
        artifact, errors = (None, [])
        if path is not None:
            artifact, errors = validate_artifact_file(path)
        ref_run, dets = None, None
        # Review gate (M3.4): recipe-built artifacts with open review items, failed verifier
        # checks, or a rejection are never executed against agents.
        gate_ok, gate_reason = review_gate(artifact) if artifact is not None else (True, "")
        if not gate_ok:
            outcome.reason = (outcome.reason + "; " if outcome.reason else "") + gate_reason
            gated.append(f"{case.case_id}/{name}: {gate_reason}")
        replay_check = None
        if artifact is not None and artifact.recipe is not None and hf_cache_dir is not None:
            replay_check = check_replay(artifact, cache_dir=hf_cache_dir, base_dir=path.parent)
        if gate_ok and artifact is not None and artifact.tasks and run_variants and agent_cfg:
            agent_kw = dict(agent_cfg.kwargs)
            if aut_max_usd is not None:
                agent_kw["usd_cap"] = aut_max_usd
            if aut_max_wall_s is not None:
                agent_kw["timeout_s"] = aut_max_wall_s
            if aut_stop_if_usage_unposted:
                agent_kw["cancel_while_usage_unposted"] = True
            reference = resolve_agent(agent_cfg.kind, allow_paid=allow_paid_api, **agent_kw)
            ref_run, var_runs, dets = detect_variants(
                artifact,
                reference,
                variants,
                case.capability_tags(),
                threshold=suite.manifest.detection_threshold,
                seed=seed,
            )
            adir = run_dir / "agent_runs" / case.case_id / name
            _dump(adir / "reference.json", ref_run)
            files = variant_file_names(list(var_runs))
            for vid, r in var_runs.items():
                _dump(adir / files[vid], r)
            _dump(
                adir / "manifest.json",
                AgentRunsManifest(
                    case_id=case.case_id,
                    designer=name,
                    artifact_id=artifact.artifact_id,
                    reference="reference.json",
                    variants=files,
                ),
            )
            detections.setdefault(case.case_id, {})[name] = [
                d.model_dump(mode="json") for d in dets
            ]
        mctx = MetricContext(
            request=case,
            outcome=outcome,
            artifact=artifact,
            schema_errors=errors,
            pools=suite.pools,
            reference_run=ref_run,
            detections=dets,
            expert_labels=load_expert_labels(suite, case.case_id, name),
            recipe_replay=replay_check,
        )
        results = compute_metrics(mctx, metrics_for_request(case, profile))
        metrics.setdefault(case.case_id, {})[name] = [r.model_dump(mode="json") for r in results]
        if aggregation:
            val, info = aggregation.aggregate(results)
            aggregates.setdefault(case.case_id, {})[name] = {"value": val, **info}

    vpath = suite.variants_path if split in ("all", Split.DEV.value) else None
    variant_set = None
    if vpath:
        if split == Split.DEV.value:
            from kestrel.variants.approval import log_path

            _, _, summary = _snapshot_dev_variants(vpath, log_path(vpath), run_dir, suite.root)
            variant_set = {
                "path": vpath.relative_to(suite.root).as_posix(),
                "sha256": inputs.variant_set.sha256 if inputs.variant_set else None,
                **summary,
            }
        else:
            summary = intervention_summary(vpath)
            summary["log"] = Path(summary["log"]).relative_to(suite.root).as_posix()
            variant_set = {
                "path": vpath.relative_to(suite.root).as_posix(),
                "sha256": _file_sha(vpath),
                **summary,
            }
    environment = environment_metadata(Path(suite_path))
    run = BenchRun.model_validate(
        {
            "run_id": run_id,
            "created": created.isoformat(),
            "suite": {
                "suite_id": suite.manifest.suite_id,
                "version": suite.manifest.version,
                "provenance": suite.manifest.provenance.value,
                "fingerprint": fingerprint,
                "cases": {
                    c.case_id: {"split": c.split.value, "area": c.area, "domain": c.domain}
                    for c in cases
                },
                "variants": [v.model_dump(mode="json") for v in variants],
                "variant_set": variant_set,
                "agent": agent_cfg.model_dump() if agent_cfg else None,
                "agent_spec_hash": suite.agent_spec.spec_hash() if suite.agent_spec else None,
                "detection_threshold": suite.manifest.detection_threshold,
            },
            "config": config,
            "environment": environment,
            "inputs": inputs.model_dump(mode="json"),
            "outcomes": [o.model_dump(mode="json") for o in outcomes],
            "metrics": metrics,
            "detections": detections,
            "aggregates": aggregates,
            "caveats": [
                c.model_dump()
                for c in run_caveats(
                    designers=names,
                    run_variants=run_variants,
                    git_commit=environment["git_commit"],
                )
            ]
            + (
                [
                    {
                        "id": "review-gate",
                        "text": "Not executed against agents (review gate): " + "; ".join(gated),
                    }
                ]
                if gated
                else []
            ),
        }
    )
    _dump(run_dir / "run.json", run)
    write_report(run_dir)
    return run_dir


def resolve_run_dir(run: str, runs_dir: str | Path = RESULTS_DIR) -> Path:
    p = Path(run)
    if (p / "run.json").exists():
        return p
    q = Path(runs_dir) / run
    if (q / "run.json").exists():
        return q
    raise FileNotFoundError(f"No run.json for {run!r} (looked in {p} and {q})")
