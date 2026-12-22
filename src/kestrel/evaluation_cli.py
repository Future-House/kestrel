"""Specialized evaluation commands retained for existing workflows."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
import yaml

from kestrel import RESULTS_DIR, __version__
from kestrel.designers.comparison_cli import app as design_app
from kestrel.recipes.hf_cli import app as hf_app
from kestrel.recipes.models import Recipe, SourceKind

app = typer.Typer(
    help="Kestrel: verify scientific work and evaluate research pipelines.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _cli_load_env() -> None:
    """Load cwd/parent ``.env`` (skipped under pytest). Does not print values."""
    from kestrel.envfile import load_kestrel_env

    load_kestrel_env()


bench_app = typer.Typer(help="Run and report on evaluation-design suites.", no_args_is_help=True)
designers_app = typer.Typer(help="Evaluation designers.", no_args_is_help=True)
variants_app = typer.Typer(
    help="Propose, approve, and inspect variants of the agent under test.", no_args_is_help=True
)
profile_app = typer.Typer(help="Metric profiles (user-tier metrics).", no_args_is_help=True)
prereg_app = typer.Typer(
    help="Pre-registration of research-benchmark studies.", no_args_is_help=True
)
app.add_typer(bench_app, name="bench")
app.add_typer(designers_app, name="designers")
app.add_typer(designers_app, name="baselines", hidden=True, deprecated=True)  # pre-M1 name
app.add_typer(variants_app, name="variants")
app.add_typer(profile_app, name="profile")
runs_app = typer.Typer(help="Inspect runs and manage diagnostic retention.", no_args_is_help=True)
app.add_typer(prereg_app, name="prereg")
app.add_typer(runs_app, name="runs")
recipe_app = typer.Typer(
    help="Recipes: replayable build descriptions (no agent, no model).", no_args_is_help=True
)
review_app = typer.Typer(
    help="Expert review packages, submissions, and recipe approval.", no_args_is_help=True
)
app.add_typer(design_app, name="design")
app.add_typer(hf_app, name="hf")
app.add_typer(recipe_app, name="recipe")
app.add_typer(review_app, name="review")
stages_app = typer.Typer(
    help="Freeze/promote stage handoffs and decide non-inferiority (toy-tested).",
    no_args_is_help=True,
)
app.add_typer(stages_app, name="stages")
kosmos_app = typer.Typer(
    help="Reattach and harvest an existing Kosmos/Aries session.",
    no_args_is_help=True,
)
app.add_typer(kosmos_app, name="kosmos")
pipeline_app = typer.Typer(
    help=(
        "Pipeline packages: inspect, import, new, validate, pin, export, "
        "stage-task, probe, run-stage, run, handoff-review."
    ),
    no_args_is_help=True,
)
app.add_typer(pipeline_app, name="pipeline")
handoff_review_app = typer.Typer(
    help="Inspect ambiguous handoff reviews, record advisory recommendations, or apply decisions.",
    no_args_is_help=True,
)
pipeline_app.add_typer(handoff_review_app, name="handoff-review")
synthetic_app = typer.Typer(
    help="Audited synthetic-fixture builder (spec -> generate -> verify -> review -> lock).",
    no_args_is_help=True,
)
app.add_typer(synthetic_app, name="synthetic")

RUNS_DIR = RESULTS_DIR


def _runs_batches() -> Path:
    return Path(RUNS_DIR) / "batches"


def _is_runs_batch_dir(path: Path) -> bool:
    try:
        return path.resolve().parent == _runs_batches().resolve()
    except OSError:
        return False


def _catalog_batch_dir(preferred: str | None = None) -> Path:
    """Reserve an ungrouped batch; use ``preferred`` when free."""
    root = _runs_batches()
    root.mkdir(parents=True, exist_ok=True)
    name_ok = preferred and preferred not in {".", ".."} and "/" not in preferred
    if name_ok and "\\" not in preferred:
        candidate = root / preferred
        if not candidate.exists():
            candidate.mkdir(parents=True)
            return candidate
    dest = root / f"agent-{uuid.uuid4().hex}"
    dest.mkdir(parents=True, exist_ok=False)
    return dest


def _write_batch_index(
    dests: list[Path],
    items,
    *,
    repeats: int,
    max_batch_usd: float | None,
    stopped_reason: str | None,
    echo: bool,
    require_handoff: bool = False,
    max_replacement_attempts: int = 0,
    acquisition_state: str | None = None,
) -> None:
    from kestrel.execution.batch import summarize_batch

    summary = summarize_batch(
        items,
        repeats=repeats,
        max_batch_usd=max_batch_usd,
        stopped_reason=stopped_reason,
        require_handoff=require_handoff,
        max_replacement_attempts=max_replacement_attempts,
    )
    if acquisition_state is not None:
        summary = summary.model_copy(update={"acquisition_state": acquisition_state})
    payload = summary.model_dump_json(
        indent=2, exclude={"acquisition_state"} if acquisition_state is None else None
    )
    for dest in dests:
        dest.mkdir(parents=True, exist_ok=True)
        temp = dest / ".batch.json.tmp"
        temp.write_text(payload, encoding="utf-8")
        temp.replace(dest / "batch.json")
    if echo:
        if acquisition_state is not None:
            typer.echo(f"acquisition_state={acquisition_state}")
        for dest in dests:
            typer.echo(f"batch={dest / 'batch.json'}")
        for group in summary.groups:
            cost = group.cost_amount
            tokens = group.token_subtotal
            quality = group.file_json_score
            typer.echo(
                f"  {group.key}  n={group.n}  "
                f"file_json mean={quality.mean} range={quality.range} "
                f"agree={group.file_json_outcomes_agree}  "
                f"cost mean={cost.mean} range={cost.range}  "
                f"tokens mean={tokens.mean} range={tokens.range}"
            )


def _registry(llm_replay: Path | None, llm_model: str | None):
    from kestrel.designers import ReplayLLMClient, default_registry
    from kestrel.designers.generic_llm import LiteLLMClient

    if llm_replay and llm_model:
        raise typer.BadParameter("Use either --llm-replay or --llm-model, not both.")
    client = (
        ReplayLLMClient(llm_replay)
        if llm_replay
        else (LiteLLMClient(llm_model) if llm_model else None)
    )
    return default_registry(client, live_llm=bool(llm_model))


@app.command()
def version() -> None:
    """Print the Kestrel version."""
    typer.echo(__version__)


@runs_app.command("list")
def runs_list(
    runs_dir: Annotated[Path, typer.Option(help="Runs directory.")] = Path(RUNS_DIR),
) -> None:
    """List runs, newest first (same data as the UI's runs list). Unreadable runs show errors."""
    from kestrel.api.store import RunStore

    runs = RunStore(runs_dir).list_runs()
    if not runs:
        typer.echo(f"No runs in {runs_dir}")
        return
    for r in runs:
        if r.error:
            typer.echo(f"{r.run_id}  ERROR: {r.error}")
            continue
        typer.echo(
            f"{r.run_id}  {r.created}  {r.suite_id}@{r.suite_version}  [{r.provenance}]  "
            f"cases: {r.n_dev_cases} dev / {r.n_heldout_cases} held-out  "
            f"designers: {', '.join(r.designers) or '-'}"
        )


@runs_app.command("feedback")
def runs_feedback(
    run: Annotated[str, typer.Argument(help="Run id or path to a BenchRun directory.")],
    runs_dir: Annotated[Path, typer.Option(help="Runs directory.")] = Path(RUNS_DIR),
    out: Annotated[Path | None, typer.Option(help="Write dev feedback JSON to this file.")] = None,
    case: Annotated[
        list[str] | None, typer.Option("--case", help="Restrict to dev case id(s).")
    ] = None,
    designer: Annotated[
        list[str] | None, typer.Option("--designer", help="Restrict to designer name(s).")
    ] = None,
    metric: Annotated[
        list[str] | None, typer.Option("--metric", help="Restrict to non-heldout metric id(s).")
    ] = None,
) -> None:
    """Export a split-safe dev-only feedback packet (kestrel.dev_feedback/v1)."""
    from kestrel.bench import resolve_run_dir
    from kestrel.feedback import build_dev_feedback
    from kestrel.models.run import load_bench_run

    try:
        rdir = resolve_run_dir(run, runs_dir)
        bench_run = load_bench_run(json.loads((rdir / "run.json").read_text(encoding="utf-8")))
        packet = build_dev_feedback(
            bench_run, case_ids=case, designers=designer, metrics=metric
        )
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from None
    payload = packet.model_dump_json(indent=2) + "\n"
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload, encoding="utf-8")
        typer.echo(f"dev feedback -> {out} ({len(packet.cases)} dev case(s))")
    else:
        typer.echo(payload.rstrip())


@runs_app.command("acquisitions")
def runs_acquisitions(
    runs_dir: Annotated[Path, typer.Option(help="Results root.")] = Path(RUNS_DIR),
    include_all: Annotated[
        bool, typer.Option("--all", help="Include unpublished acquisitions.")
    ] = False,
) -> None:
    """List grouped acquisitions, showing only published datasets by default."""
    from kestrel.execution.retention import acquisitions

    rows = acquisitions(runs_dir)
    typer.echo(json.dumps([r for r in rows if include_all or r["state"] == "published"], indent=2))


@runs_app.command("prune")
def runs_prune(
    path: Annotated[Path, typer.Argument(help="One finalized diagnostic acquisition directory.")],
    runs_dir: Annotated[Path, typer.Option(help="Results root.")] = Path(RUNS_DIR),
    approve: Annotated[
        str | None, typer.Option(help="Approval digest from a reviewed dry run.")
    ] = None,
) -> None:
    """Dry run a deletion; remove the directory only with the exact approval digest."""
    from kestrel.execution.retention import prune, prune_plan

    try:
        if approve is None:
            typer.echo(json.dumps(prune_plan(runs_dir, path), indent=2))
        else:
            typer.echo(f"deleted={prune(runs_dir, path, approve)}")
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@runs_app.command("execution-graph")
def runs_execution_graph(
    log_dir: Annotated[Path, typer.Argument(help="Harvested Kosmos complete-log directory.")],
) -> None:
    """Print a redacted execution graph as JSON."""
    import json

    from kestrel.integrations.execution_graph import build_execution_graph

    typer.echo(json.dumps(build_execution_graph(log_dir), indent=2))


@contextmanager
def _sql_usage_errors():
    from kestrel.integrations.sql_usage import SqlUsageError, SqlUsageStartupError

    try:
        yield
    except SqlUsageError as exc:
        typer.echo(str(exc), err=True)
        if isinstance(exc, SqlUsageStartupError):
            typer.echo(
                "If using a Cloud SQL proxy, check the proxy logs for this attempt. "
                "The client cannot distinguish cloud authentication or authorization failures "
                "from other causes of a dropped connection.",
                err=True,
            )
        raise typer.Exit(1) from None


@runs_app.command("sql-usage-check")
def runs_sql_usage_check() -> None:
    """Check the PostgreSQL connection and replica status without fetching usage."""
    from kestrel.integrations.sql_usage import PostgresUsageReader

    with _sql_usage_errors():
        PostgresUsageReader().check_replica()
    typer.echo("PostgreSQL connection verified: recovery mode and read-only transaction.")


@runs_app.command("sql-usage")
def runs_sql_usage(
    execution_id: Annotated[uuid.UUID, typer.Argument(help="Edison execution UUID.")],
    execution_type: Annotated[str, typer.Option(help="session or trajectory.")] = "trajectory",
    child_id: Annotated[
        list[uuid.UUID] | None, typer.Option(help="Known trajectory UUID; repeat as needed.")
    ] = None,
) -> None:
    """Print posted LLM usage from the read replica as JSON."""
    from kestrel.integrations.sql_usage import SqlUsageCollector
    from kestrel.models.usage import UsageQuery

    collector = SqlUsageCollector()
    with _sql_usage_errors():
        parent = collector.collect(
            UsageQuery(execution_id=str(execution_id), execution_type=execution_type)
        )
        children = [
            collector.collect(UsageQuery(execution_id=str(eid), execution_type="trajectory"))
            for eid in dict.fromkeys(child_id or [])
        ]
    readout = parent.model_dump(mode="json")
    if child_id:
        readout["extra"]["child_trace"] = [child.model_dump(mode="json") for child in children]
    typer.echo(json.dumps(readout, indent=2))


# ============================================================== bench


@bench_app.command("run")
def bench_run(
    suite: Annotated[Path, typer.Option(help="Suite directory containing suite.yaml.")],
    designer: Annotated[
        list[str] | None, typer.Option(help="Designer(s); default: suite manifest.")
    ] = None,
    baseline: Annotated[
        list[str] | None, typer.Option(hidden=True, help="Deprecated: use --designer.")
    ] = None,
    split: Annotated[str, typer.Option(help="dev | heldout | all")] = "all",
    case: Annotated[list[str] | None, typer.Option(help="Restrict to case id(s).")] = None,
    runs_dir: Annotated[Path, typer.Option(help="Where runs are written.")] = Path(RUNS_DIR),
    run_id: Annotated[
        str | None, typer.Option(help="Explicit run id (default: timestamp+hash).")
    ] = None,
    seed: int = 0,
    imports_dir: Annotated[
        Path | None, typer.Option(help="Externally produced designer outputs.")
    ] = None,
    llm_replay: Annotated[
        Path | None, typer.Option(help="Recorded LLM responses for generic-llm.")
    ] = None,
    llm_model: Annotated[
        str | None, typer.Option(help="Live model for generic-llm (needs --allow-paid-api).")
    ] = None,
    allow_paid_api: Annotated[bool, typer.Option(help="Permit live, billable API calls.")] = False,
    variants: Annotated[
        bool, typer.Option(help="Run the reference agent and approved variants.")
    ] = True,
    mutations: Annotated[
        bool | None, typer.Option(hidden=True, help="Deprecated: use --variants/--no-variants.")
    ] = None,
    aggregation: Annotated[
        Path | None, typer.Option(help="YAML AggregationPolicy (opt-in).")
    ] = None,
    profile: Annotated[Path | None, typer.Option(help="MetricProfile YAML.")] = None,
    prereg: Annotated[
        Path | None, typer.Option(help="Locked pre-registration; the run must match it.")
    ] = None,
    hf_cache: Annotated[
        Path | None,
        typer.Option(help="Source cache for offline re-replay of recipe-built artifacts."),
    ] = None,
    max_usd: Annotated[
        float | None,
        typer.Option(
            "--max-usd",
            help="AUT posted-spend stop threshold. Default $5 on paid Edison/Kosmos.",
        ),
    ] = None,
    max_wall_s: Annotated[
        float | None,
        typer.Option("--max-wall-s", help="Local AUT watchdog timeout in seconds."),
    ] = None,
    stop_if_usage_unposted: Annotated[
        bool,
        typer.Option(
            "--stop-if-usage-unposted",
            help="Stop AUT if usage is still zero after min runtime.",
        ),
    ] = False,
) -> None:
    """Run designers on suite cases, validate artifacts, run checks and variant tests."""
    from kestrel.bench import run_bench
    from kestrel.metrics import AggregationPolicy

    if baseline:
        typer.echo("warning: --baseline is deprecated; use --designer", err=True)
        designer = [*(designer or []), *baseline]
    if mutations is not None:
        typer.echo("warning: --mutations is deprecated; use --variants", err=True)
        variants = mutations
    policy = (
        AggregationPolicy.model_validate(yaml.safe_load(aggregation.read_text()))
        if aggregation
        else None
    )
    run_dir = run_bench(
        suite,
        designers=designer,
        split=split,
        case_ids=case,
        runs_dir=runs_dir,
        run_id=run_id,
        seed=seed,
        imports_dir=imports_dir,
        registry=_registry(llm_replay, llm_model),
        allow_paid_api=allow_paid_api,
        aut_max_usd=max_usd,
        aut_max_wall_s=max_wall_s,
        aut_stop_if_usage_unposted=stop_if_usage_unposted,
        run_variants=variants,
        aggregation=policy,
        profile_path=profile,
        prereg_path=prereg,
        hf_cache_dir=hf_cache,
    )
    run = json.loads((run_dir / "run.json").read_text())
    counts: dict[str, int] = {}
    for o in run["outcomes"]:
        counts[o["status"]] = counts.get(o["status"], 0) + 1
    typer.echo(f"run_id: {run['run_id']}")
    typer.echo(f"outcomes: {counts}")
    typer.echo(f"results: {run_dir / 'run.json'}")
    typer.echo(f"report:  {run_dir / 'report.md'}")


@app.command("cost-report")
def cost_report(assignments: Path, usage_dir: Path, out: Path) -> None:
    """Plot observed USD by case and step from saved execution usage."""
    from kestrel.reports.cost import report

    try:
        output = report(assignments, usage_dir, out)
    except ImportError as exc:
        typer.echo(f"Error: Install fhkestrel[reports] to render report figures ({exc}).", err=True)
        raise typer.Exit(1) from exc
    except (ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(output)


@app.command("repeatability-report")
def repeatability_report(
    batch: Path,
    registration: Path,
    analysis_id: str,
    records_root: Annotated[
        Path | None, typer.Option(help="Base for relative batch paths.")
    ] = None,
    replay: Annotated[
        Path | None, typer.Option(help="Verify against this analysis manifest.")
    ] = None,
) -> None:
    """Report within-case handoff agreement from a saved batch, without running agents."""
    from kestrel.reports.repeatability import report

    try:
        output = report(batch, registration, analysis_id, records_root=records_root, replay=replay)
    except (ValueError, OSError, ImportError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(output)


@app.command("counterfactual-report")
def counterfactual_report(
    out_dir: Annotated[Path, typer.Option(help="Directory for JSON and Markdown report.")],
    artifact: Annotated[
        Path | None, typer.Option(help="Combined paired EvaluationArtifact JSON.")
    ] = None,
    run: Annotated[
        Path | None, typer.Option(help="AgentRunResult JSON for the combined paired artifact.")
    ] = None,
    baseline_artifact: Annotated[
        Path | None, typer.Option(help="Baseline EvaluationArtifact JSON.")
    ] = None,
    baseline_run: Annotated[
        Path | None, typer.Option(help="Baseline AgentRunResult JSON.")
    ] = None,
    perturbed_artifact: Annotated[
        Path | None, typer.Option(help="Perturbed EvaluationArtifact JSON.")
    ] = None,
    perturbed_run: Annotated[
        Path | None, typer.Option(help="Perturbed AgentRunResult JSON.")
    ] = None,
    comparator: Annotated[
        str | None,
        typer.Option(help="Optional python:<module>:<fn> comparator for domain shift checks."),
    ] = None,
) -> None:
    """Compare baseline and counterfactual perturbed runs side by side."""
    from kestrel.models import AgentRunResult, EvaluationArtifact
    from kestrel.reports.counterfactual import (
        build_counterfactual_report,
        write_counterfactual_report,
    )

    if artifact is not None or run is not None:
        if artifact is None or run is None:
            raise typer.BadParameter("pass both --artifact and --run for a combined paired run")
        separate_args = (baseline_artifact, baseline_run, perturbed_artifact, perturbed_run)
        if any(x is not None for x in separate_args):
            raise typer.BadParameter(
                "do not combine --artifact/--run with --baseline-*/--perturbed-* options"
            )
        b_art = EvaluationArtifact.model_validate_json(artifact.read_bytes())
        b_run = AgentRunResult.model_validate_json(run.read_bytes())
        p_art, p_run = None, None
    else:
        separate_args = (baseline_artifact, baseline_run, perturbed_artifact, perturbed_run)
        if any(x is None for x in separate_args):
            raise typer.BadParameter(
                "pass either --artifact and --run, or all four --baseline-artifact, "
                "--baseline-run, --perturbed-artifact, and --perturbed-run"
            )
        assert baseline_artifact and baseline_run and perturbed_artifact and perturbed_run
        b_art = EvaluationArtifact.model_validate_json(baseline_artifact.read_bytes())
        b_run = AgentRunResult.model_validate_json(baseline_run.read_bytes())
        p_art = EvaluationArtifact.model_validate_json(perturbed_artifact.read_bytes())
        p_run = AgentRunResult.model_validate_json(perturbed_run.read_bytes())
    try:
        rep = build_counterfactual_report(
            baseline_artifact=b_art,
            baseline_run=b_run,
            perturbed_artifact=p_art,
            perturbed_run=p_run,
            comparator=comparator,
        )
        json_path, md_path = write_counterfactual_report(rep, out_dir)
    except (ValueError, TypeError, ImportError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps({"json": str(json_path), "markdown": str(md_path)}))


@app.command("compare-report")
def compare_report(
    out: Annotated[
        Path, typer.Option("--out", help="New output directory for report and figures.")
    ],
    input_json: Annotated[
        Path | None,
        typer.Option("--input", help="Canonical kestrel.ab_comparison/v1 JSON to render."),
    ] = None,
    arm_a: Annotated[
        Path | None,
        typer.Option("--arm-a", help="Arm A JSON file or Kestrel run directory."),
    ] = None,
    arm_b: Annotated[
        Path | None,
        typer.Option("--arm-b", help="Arm B JSON file or Kestrel run directory."),
    ] = None,
    label_a: Annotated[
        str | None, typer.Option("--label-a", help="Display label for Arm A.")
    ] = None,
    label_b: Annotated[
        str | None, typer.Option("--label-b", help="Display label for Arm B.")
    ] = None,
    anchor: Annotated[
        Path | None,
        typer.Option("--anchor", help="Optional working-anchor item list (JSON or text)."),
    ] = None,
    audit: Annotated[
        Path | None,
        typer.Option("--audit", help="Optional blinded adjudication audit JSON."),
    ] = None,
    study_title: Annotated[
        str | None, typer.Option("--title", help="Study title for comparison.json and report.md.")
    ] = None,
    no_figures: Annotated[
        bool,
        typer.Option("--no-figures", help="Write comparison.json and report.md without plots."),
    ] = False,
) -> None:
    """Compare two arms and write comparison.json, report.md, and publication figures."""
    from kestrel.reports.compare import report

    try:
        output = report(
            out,
            input_json=input_json,
            arm_a=arm_a,
            arm_b=arm_b,
            label_a=label_a,
            label_b=label_b,
            anchor=anchor,
            audit=audit,
            study_title=study_title,
            render_figures=not no_figures,
        )
    except ImportError as exc:
        typer.echo(f"Error: Install fhkestrel[reports] to render report figures ({exc}).", err=True)
        raise typer.Exit(1) from exc
    except (ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(output)


@app.command("compare-models")
def compare_models(
    input_path: Annotated[
        Path,
        typer.Option(
            "--input", help="kestrel.model_comparison/v1 JSON, or a file --importer reads."
        ),
    ],
    out: Annotated[
        Path, typer.Option("--out", help="New output directory for report and figures.")
    ],
    importer: Annotated[
        str | None,
        typer.Option(help="Explicitly import trusted code that reads --input: MODULE:ATTRIBUTE."),
    ] = None,
    no_figures: Annotated[
        bool,
        typer.Option("--no-figures", help="Write comparison.json and report.md without plots."),
    ] = False,
) -> None:
    """Compare any number of arms with one reference against a non-inferiority margin."""
    from pydantic import ValidationError

    from kestrel.reports.model_comparison import report

    try:
        output = report(input_path, out, importer=importer, render_figures=not no_figures)
    except ValidationError as exc:
        for error in exc.errors(include_input=False):
            location = ".".join(map(str, error["loc"])) or "comparison"
            typer.echo(f"{location}: {error['msg']}", err=True)
        raise typer.Exit(1) from exc
    except ImportError as exc:
        hint = "" if (exc.name or "") != "matplotlib" else "Install fhkestrel[reports]. "
        typer.echo(f"Error: {hint}{exc}", err=True)
        raise typer.Exit(1) from exc
    except (AttributeError, TypeError, ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(output)


@app.command("watch-tasks")
def watch_tasks(
    plan: Annotated[Path, typer.Argument(help="kestrel.task_watch/v1 JSON.")],
    out: Annotated[
        Path,
        typer.Option("--out", help="New directory, or that of an earlier watch of this plan."),
    ],
    once: Annotated[bool, typer.Option("--once", help="Read the tasks once and exit.")] = False,
    interval: Annotated[
        float, typer.Option("--interval", min=1, help="Seconds between polls.")
    ] = 30,
    importer: Annotated[
        str | None,
        typer.Option(
            help="Explicitly import trusted code that reads the comparison: MODULE:ATTRIBUTE."
        ),
    ] = None,
    no_figures: Annotated[
        bool, typer.Option("--no-figures", help="Make the comparison report without plots.")
    ] = False,
) -> None:
    """Check labllm tasks against a plan while they run, without writing to them."""
    from pydantic import ValidationError

    from kestrel.integrations.labllm_watch import Change, Watcher, watch

    def tell(change: Change) -> None:
        finding = change.finding
        status = finding.status.value.replace("_", " ")
        typer.echo(
            f"{finding.requirement.applies_to}  {finding.subject_id}  {finding.requirement.id}: "
            f"{status}. {finding.detail}"
        )

    try:
        watcher = Watcher(plan, out, importer=importer, figures=not no_figures)
    except ValidationError as exc:
        for error in exc.errors(include_input=False):
            location = ".".join(map(str, error["loc"])) or "plan"
            typer.echo(f"{location}: {error['msg']}", err=True)
        raise typer.Exit(1) from exc
    except (OSError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    try:
        watch(watcher, interval=interval, once=once, tell=tell)
    except KeyboardInterrupt:
        typer.echo("The watch ended. The tasks were not affected.")
    finally:
        watcher.close()
    typer.echo(out)


@bench_app.command("report")
def bench_report(
    run: Annotated[str, typer.Option(help="Run id or run directory.")],
    runs_dir: Path = Path(RUNS_DIR),
    print_: Annotated[bool, typer.Option("--print", help="Print the report to stdout.")] = False,
    no_write: Annotated[
        bool,
        typer.Option(
            "--no-write", help="Only read and print the existing report.md; never modify the run."
        ),
    ] = False,
) -> None:
    """(Re)generate report.md for a run, or print the existing one with --no-write."""
    from kestrel.bench import resolve_run_dir
    from kestrel.reports import write_report

    run_dir = resolve_run_dir(run, runs_dir)
    if no_write:
        p = run_dir / "report.md"
        if not p.is_file():
            typer.echo(f"No report.md in {run_dir} (omit --no-write to generate it).", err=True)
            raise typer.Exit(1)
        typer.echo(p.read_text(encoding="utf-8"))
        return
    p = write_report(run_dir)
    typer.echo(p.read_text() if print_ else str(p))


@bench_app.command("list")
def bench_list(suite: Annotated[Path, typer.Option(help="Suite directory.")]) -> None:
    """List cases in a suite."""
    from kestrel.benchmarks import load_suite

    s = load_suite(suite)
    typer.echo(f"{s.manifest.suite_id} v{s.manifest.version} [{s.manifest.provenance}]")
    for c in s.cases:
        typer.echo(f"  {c.case_id:40s} {c.split:8s} {c.area:24s} {c.domain}")


# ============================================================== inspect / run-agent / schema


@app.command()
def inspect(
    path: Annotated[Path, typer.Argument(help="Artifact, case, run dir, variant set, recipe.")],
) -> None:
    """Validate and summarize an artifact, design request, run, variant set, or recipe."""
    from kestrel.models.common import (
        ARTIFACT_SCHEMA_VERSION,
        DESIGN_REQUEST_SCHEMA_VERSION,
        LEGACY_ARTIFACT_SCHEMA_VERSIONS,
        LEGACY_DESIGN_REQUEST_SCHEMA_VERSIONS,
    )
    from kestrel.models.validate import validate_artifact_file

    if path.is_dir():
        path = path / "run.json"
    raw = yaml.safe_load(path.read_text())
    sv = raw.get("schema_version") if isinstance(raw, dict) else None
    if sv in (DESIGN_REQUEST_SCHEMA_VERSION, *LEGACY_DESIGN_REQUEST_SCHEMA_VERSIONS):
        from kestrel.benchmarks import load_case

        c = load_case(path)
        typer.echo(f"design request {c.case_id} [{c.split}, {c.provenance.kind}] area={c.area}")
        for cap in c.required_capabilities:
            typer.echo(f"  capability {cap.id} ({cap.construct_kind}): {cap.description}")
        if c.agent_spec:
            typer.echo(f"  agent spec: {c.agent_spec.name} ({len(c.agent_spec.components)} parts)")
        for ac in c.acceptance_criteria:
            typer.echo(f"  criterion {ac.id}: {'check ' + ac.check.kind if ac.check else 'expert'}")
        return
    if sv in (ARTIFACT_SCHEMA_VERSION, *LEGACY_ARTIFACT_SCHEMA_VERSIONS):
        art, errors = validate_artifact_file(path)
        if art is None or errors:
            typer.echo("INVALID artifact:")
            for e in errors:
                typer.echo(f"  - {e}")
            raise typer.Exit(1)
        g = art.generation
        typer.echo(
            f"artifact {art.artifact_id} case={art.case_id} by {g.designer}@{g.designer_version}"
        )
        typer.echo(f"  constructs: {[c.id for c in art.constructs]}")
        typer.echo(f"  tasks: {len(art.tasks)}  sources: {[s.source_id for s in art.sources]}")
        kinds: dict[str, int] = {}
        for t in art.tasks:
            kinds[t.grader.kind.value] = kinds.get(t.grader.kind.value, 0) + 1
        typer.echo(f"  graders: {kinds}")
        if art.recipe:
            typer.echo(f"  recipe: {art.recipe.recipe_id} {art.recipe.sha256[:19]}…")
        if art.review:
            typer.echo(f"  review: {art.review.status} open={art.review.open_items}")
        for gap in art.known_gaps:
            typer.echo(f"  gap: {gap}")
        typer.echo("  schema: valid")
        return
    if isinstance(raw, dict) and str(sv or "").startswith("kestrel.bench_run"):
        from kestrel.reports import migrate_run

        raw = migrate_run(raw)
        typer.echo(f"run {raw['run_id']} suite={raw['suite']['suite_id']} created={raw['created']}")
        for o in raw["outcomes"]:
            typer.echo(f"  {o['case_id']:36s} {o['designer']:24s} {o['status']}")
        return
    if sv == "kestrel.variant_set/v1":
        from kestrel.variants.approval import intervention_summary, load_variant_set

        vs = load_variant_set(path, require_logged=False)
        typer.echo(f"variant set for {vs.agent} ({len(vs.variants)} variants)")
        for v in vs.variants:
            e = v.expected_effect
            typer.echo(
                f"  {v.id:42s} {v.kind:9s} {v.split:8s} {v.status:9s} "
                f"{e.direction} {e.capability or ''}"
            )
        typer.echo(f"  log: {intervention_summary(path)}")
        return
    if sv == "kestrel.recipe/v1":
        from kestrel.recipes import load_recipe

        r = load_recipe(path)
        typer.echo(
            f"recipe {r.recipe_id} case={r.case_id} sources={[s.source_id for s in r.sources]}"
        )
        typer.echo(f"  sha256: {r.recipe_sha256()}")
        return
    typer.echo(f"Unrecognized file (schema_version={sv!r})")
    raise typer.Exit(2)


@app.command("run-agent")
def run_agent(
    artifact: Annotated[
        list[Path],
        typer.Option(
            "--artifact",
            help="Evaluation artifact JSON. Repeat for a sequential batch.",
        ),
    ],
    agent: Annotated[
        str, typer.Option(help="'toy', 'edison', 'kosmos', or 'python:<module>:<factory>'.")
    ] = "toy",
    mutation: Annotated[str | None, typer.Option(help="Apply a mutation before running.")] = None,
    variant_file: Annotated[Path | None, typer.Option(help="Variant set YAML.")] = None,
    variant: Annotated[str | None, typer.Option(help="Variant id from --variant-file.")] = None,
    repeats: Annotated[
        int,
        typer.Option(
            "--repeats",
            min=1,
            help="Independent runs of each artifact. Spread is written to batch.json.",
        ),
    ] = 1,
    out: Annotated[
        Path | None,
        typer.Option(help="Write AgentRunResult JSON here (single run)."),
    ] = None,
    out_dir: Annotated[
        Path | None,
        typer.Option(
            "--out-dir",
            help="Also write results here. Ungrouped runs write a catalog copy in results/batches.",
        ),
    ] = None,
    max_batch_usd: Annotated[
        float | None,
        typer.Option(
            "--max-batch-usd",
            help=(
                "Stop launching additional replicates when observed posted provider USD "
                "for this command reaches this sum (not a charge limit). Unknown cost is "
                "not under-budget."
            ),
        ),
    ] = None,
    require_handoff: Annotated[
        bool, typer.Option(help="Require one validated handoff per successful stage attempt.")
    ] = False,
    max_replacement_attempts: Annotated[
        int, typer.Option(min=0, help="Extra launches per case for observed handoff failures.")
    ] = 0,
    continue_on_setup_timeout: Annotated[
        bool, typer.Option(help="Continue planned attempts after a pre-dispatch Kosmos timeout.")
    ] = False,
    project: Annotated[str | None, typer.Option(help="Scientific project ID.")] = None,
    experiment: Annotated[str | None, typer.Option(help="Scientific experiment ID.")] = None,
    experiment_run: Annotated[
        str | None, typer.Option(help="Acquisition ID. Defaults to a UTC timestamp.")
    ] = None,
    experiment_registration: Annotated[
        Path | None, typer.Option(help="Pin these registration bytes at the experiment level.")
    ] = None,
    stop_on_incomplete: Annotated[
        bool,
        typer.Option(
            "--stop-on-incomplete/--continue-on-incomplete",
            help="Skip remaining replicates if a run is incomplete (default: stop).",
        ),
    ] = True,
    allow_paid_api: Annotated[
        bool, typer.Option("--allow-paid-api", help="Permit live Edison/platform calls.")
    ] = False,
    max_usd: Annotated[
        float | None,
        typer.Option(
            "--max-usd",
            help=(
                "Non-Kosmos (e.g. Edison named-job) posted-spend threshold, not a charge "
                "limit. Default $5 on paid Edison runs, or KESTREL_AUT_MAX_USD."
            ),
        ),
    ] = None,
    max_wall_s: Annotated[
        float | None,
        typer.Option(
            "--max-wall-s",
            help="Non-Kosmos local AUT timeout in seconds. Not supported for Kosmos.",
        ),
    ] = None,
    observation_timeout_s: Annotated[
        float | None,
        typer.Option(
            "--observation-timeout-s",
            help="Kosmos: exit local polling after this many seconds without stopping Edison.",
        ),
    ] = None,
    stop_if_usage_unposted: Annotated[
        bool,
        typer.Option(
            "--stop-if-usage-unposted",
            help=(
                "Non-Kosmos: request a stop if provider usage is still unposted after "
                "minimum runtime."
            ),
        ),
    ] = False,
    cancel_when_child: Annotated[
        bool,
        typer.Option(
            "--cancel-when-child",
            help="Kosmos: request a stop on child dispatch (requires explicit user approval).",

        ),
    ] = False,
    max_children: Annotated[
        int | None,
        typer.Option(
            "--max-children",
            help="Kosmos: request a stop at this child count (requires explicit user approval).",

        ),
    ] = None,
    span_addendum: Annotated[
        bool,
        typer.Option(
            "--span-addendum",
            help=(
                "Kosmos: if this-project children appear with role=unknown only, send one "
                "same-session line asking for kestrel_spans.jsonl (ids/role/unit_id)."
            ),
        ),
    ] = False,
    run_id: Annotated[
        str | None,
        typer.Option(
            "--run-id",
            help=(
                "Complete-log directory under data/kosmos_logs (slash-separated parts "
                "allowed). Default is extra.complete_log_id or {case_id}/{utc}."
            ),
        ),
    ] = None,
    complete_log_dir: Annotated[
        Path | None,
        typer.Option(
            "--complete-log-dir",
            help="Write the Kosmos launch state and complete log here (overrides --run-id).",
        ),
    ] = None,
) -> None:
    """Execute evaluation artifacts against an agent (optionally a variant) and grade them.

    Kosmos prints session and project IDs and the monitor state path immediately after launch.
    A watchdog stop leaves the run incomplete.
    """
    from kestrel.execution import run_artifact
    from kestrel.execution.batch import (
        batch_stop_reason,
        item_from_result,
        new_experiment_run,
        skipped_item,
    )
    from kestrel.execution.splice_freeze import HandoffSpec, prepare_log_for_promote
    from kestrel.metrics.file_json import preflight_score_files, score_files
    from kestrel.models.results import AgentRunResult, AgentRunStatus, MetricStatus
    from kestrel.models.validate import validate_artifact_file
    from kestrel.mutations import resolve_agent, resolve_mutation
    from kestrel.recipes.verifier import review_gate
    from kestrel.usage.watch import budget_from_caps
    from kestrel.variants import apply_variant, load_variant_set

    if not artifact:
        raise typer.BadParameter("Provide at least one --artifact")
    grouped = any(
        p is not None for p in (project, experiment, experiment_run, experiment_registration)
    )
    if grouped and (not project or not experiment):
        raise typer.BadParameter("Supply both --project and --experiment")
    if grouped and any(p is not None for p in (out, out_dir, run_id, complete_log_dir)):
        raise typer.BadParameter("Grouped runs manage their own output and log directories")
    if max_replacement_attempts and not require_handoff:
        raise typer.BadParameter("Replacements require --require-handoff")
    if continue_on_setup_timeout and (
        not require_handoff or agent not in {"kosmos", "edison-chat"}
    ):
        raise typer.BadParameter("Setup-timeout continuation requires Kosmos and --require-handoff")
    if require_handoff and not stop_on_incomplete:
        raise typer.BadParameter("Required handoff runs stop on ineligible failures")
    if require_handoff and (out is not None or complete_log_dir is not None or run_id is not None):
        raise typer.BadParameter("Required handoff runs manage per-attempt output and log paths")
    is_kosmos = agent in {"kosmos", "edison-chat"}
    if is_kosmos:
        if max_usd is not None:
            raise typer.BadParameter(
                "--max-usd is not supported for Kosmos because automatic posted-spend stops "
                "and parent termination are unverified; use --max-batch-usd to gate additional "
                "launches"
            )
        if max_wall_s is not None:
            raise typer.BadParameter(
                "--max-wall-s is not supported for Kosmos; use --observation-timeout-s for "
                "local polling exit without stopping Edison"
            )
        if stop_if_usage_unposted:
            raise typer.BadParameter(
                "--stop-if-usage-unposted is not supported for Kosmos because automatic "
                "per-session stops are unverified"
            )
        from kestrel.integrations.kosmos_monitor import validate_observation_timeout

        try:
            validate_observation_timeout(observation_timeout_s)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from None
    elif observation_timeout_s is not None:
        raise typer.BadParameter("--observation-timeout-s is only supported for Kosmos")
    if require_handoff and allow_paid_api:
        if is_kosmos:
            if max_batch_usd is None or max_batch_usd <= 0:
                raise typer.BadParameter(
                    "Paid Kosmos handoff acquisition requires a positive --max-batch-usd "
                    "gate on additional launches"
                )
        elif any(cap is None or cap <= 0 for cap in (max_usd, max_wall_s, max_batch_usd)):
            raise typer.BadParameter(
                "Paid handoff acquisition requires positive session/batch limits"
            )
    batch_mode = repeats > 1 or len(artifact) > 1 or max_replacement_attempts > 0
    if batch_mode and complete_log_dir is not None:
        raise typer.BadParameter(
            "omit --complete-log-dir when batching; each replicate needs its own log"
        )
    if batch_mode and run_id is not None:
        raise typer.BadParameter(
            "omit --run-id when batching; replicate is appended via extra.complete_log_id"
        )
    extra_out_dir = out_dir
    catalog_dir = None
    if grouped:
        try:
            catalog_dir = new_experiment_run(
                Path(RUNS_DIR),
                project,
                experiment,
                experiment_run,
                registration=experiment_registration,
            )
        except (ValueError, OSError) as exc:
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(f"acquisition={catalog_dir}")
        extra_out_dir = catalog_dir
    elif out is None:
        if extra_out_dir is not None and _is_runs_batch_dir(extra_out_dir):
            catalog_dir = extra_out_dir
            catalog_dir.mkdir(parents=True, exist_ok=True)
        else:
            catalog_dir = _catalog_batch_dir(
                extra_out_dir.name if extra_out_dir is not None else None
            )
        if extra_out_dir is None:
            extra_out_dir = catalog_dir
    elif batch_mode and extra_out_dir is None:
        raise typer.BadParameter("--out-dir is required when --repeats > 1 or multiple --artifact")
    out_dir = extra_out_dir
    write_dirs = list(dict.fromkeys(p.resolve() for p in (out_dir, catalog_dir) if p is not None))

    items = []
    last = None
    spent = 0.0
    stopped_reason = None
    registered = []
    stems = set()
    for art_path in artifact:
        art, errors = validate_artifact_file(art_path)
        if art is None or errors:
            typer.echo(f"Invalid artifact: {errors}")
            raise typer.Exit(1)
        gate_ok, why = review_gate(art)
        if not gate_ok:
            typer.echo(f"Refusing to run: {why}. See `kestrel review show {art_path}`.", err=True)
            raise typer.Exit(1)
        try:
            preflight_score_files(art, path_bases=(art_path.resolve().parent, Path.cwd()))
        except (ImportError, AttributeError, OSError, ValueError) as exc:
            raise typer.BadParameter(
                f"Invalid file score configuration in {art_path}: {exc}"
            ) from exc
        extra = art.extra if isinstance(art.extra, dict) else {}
        handoff = None
        if extra.get("handoff_file") and extra.get("freeze_files"):
            reference = art.tasks[0].reference if len(art.tasks) == 1 else None
            stage_id = extra.get("stage_id")
            if stage_id is None and isinstance(reference, dict):
                stage_id = reference.get("stage_id") or reference.get("splice_id")
            try:
                handoff = HandoffSpec(
                    str(extra["handoff_file"]),
                    tuple(map(str, extra["freeze_files"])),
                    stage_id if isinstance(stage_id, str) else None,
                )
            except (ValueError, TypeError) as exc:
                raise typer.BadParameter(f"Invalid handoff contract in {art_path}: {exc}") from exc
        if require_handoff and (handoff is None or len(art.tasks) != 1):
            raise typer.BadParameter(
                "Required handoff needs one task and handoff_file/freeze_files"
            )
        stem = art.case_id or art_path.stem
        if stem in stems or Path(stem).name != stem or stem in {"", ".", ".."}:
            raise typer.BadParameter(f"Duplicate or invalid case output name: {stem!r}")
        stems.add(stem)
        registered.append((art_path, art, handoff, stem))

    def write_index(*, final: bool = False) -> None:
        if write_dirs:
            state = None
            if grouped:
                state = "running"
                if final:
                    counts = Counter(
                        i.artifact for i in items if i.status == AgentRunStatus.COMPLETE
                    )
                    complete = all(counts[str(path)] == repeats for path, _, _, _ in registered)
                    state = (
                        "published" if complete and stopped_reason != "cost_unposted"
                        else "diagnostic"
                    )
            _write_batch_index(
                write_dirs,
                items,
                repeats=repeats,
                max_batch_usd=max_batch_usd,
                stopped_reason=stopped_reason,
                echo=final,
                require_handoff=require_handoff,
                max_replacement_attempts=max_replacement_attempts,
                acquisition_state=state,
            )

    if grouped:
        write_index()
    attempts_dir = catalog_dir / "attempts" if grouped else catalog_dir
    harvest_root = attempts_dir / "harvests" if attempts_dir is not None else None
    for art_path, art, handoff, stem in registered:
        successful = 0
        max_attempts = repeats + max_replacement_attempts
        for replicate in range(1, max_attempts + 1):
            if successful == repeats or (stopped_reason is not None and replicate > repeats):
                break
            if stopped_reason is not None:
                items.append(
                    skipped_item(
                        artifact=str(art_path),
                        artifact_id=art.artifact_id,
                        case_id=art.case_id,
                        replicate=replicate,
                        reason=stopped_reason,
                    )
                )
                typer.echo(f"skip {art.case_id or art_path.stem} r{replicate:02d} {stopped_reason}")
                write_index()
                continue
            agent_kw: dict = {}
            if agent == "edison":
                if max_usd is not None:
                    agent_kw["usd_cap"] = max_usd
                if max_wall_s is not None:
                    agent_kw["timeout_s"] = max_wall_s
                if stop_if_usage_unposted:
                    agent_kw["cancel_while_usage_unposted"] = True
            elif is_kosmos:
                if observation_timeout_s is not None:
                    agent_kw["timeout_s"] = observation_timeout_s
                if cancel_when_child:
                    agent_kw["cancel_when_child_appears"] = True
                if max_children is not None:
                    agent_kw["max_children"] = max_children
                if span_addendum:
                    agent_kw["span_addendum"] = True
                agent_kw["attachment_bases"] = [art_path.resolve().parent, Path.cwd()]
                if require_handoff:
                    agent_kw["required_handoff"] = handoff
                if complete_log_dir is not None:
                    agent_kw["complete_log_dir"] = complete_log_dir
            a = resolve_agent(agent, allow_paid=allow_paid_api, **agent_kw)
            if mutation:
                a = resolve_mutation(mutation).apply(a)
            if variant:
                if variant_file is None:
                    raise typer.BadParameter("--variant needs --variant-file")
                a = apply_variant(
                    a, load_variant_set(variant_file, require_logged=False).by_id()[variant]
                )
            attempt_log_root = None if complete_log_dir is not None else harvest_root
            if attempt_log_root is not None and (grouped or require_handoff):
                attempt_log_root = attempt_log_root / stem / f"r{replicate:02d}"
            res = run_artifact(
                art,
                a,
                budget=budget_from_caps(max_usd=max_usd, max_wall_s=max_wall_s),
                complete_log_root=attempt_log_root,
                run_id=run_id,
                log_fields={"replicate": f"r{replicate:02d}"},
            )
            log_dest = getattr(a, "complete_log_dir", None)
            file_score = None
            file_passed = None
            file_status = None
            prepared = {"complete": False, "status": "missing_log"}
            if log_dest is not None and handoff is not None:
                prepared = prepare_log_for_promote(
                    Path(log_dest), **handoff.kwargs(getattr(a, "last_session_id", None))
                )
            retryable = False
            if require_handoff:
                if res.status == AgentRunStatus.COMPLETE and not prepared["complete"]:
                    retryable = not any(row.response is None for row in res.results)
                    res = res.model_copy(
                        update={
                            "status": AgentRunStatus.INCOMPLETE,
                            "incomplete_reason": f"handoff_{prepared['status']}",
                        }
                    )
                elif res.status == AgentRunStatus.INCOMPLETE and not prepared["complete"]:
                    retryable = (res.incomplete_reason or "").startswith(
                        "incomplete: handoff_blocked:"
                    )
                if res.status == AgentRunStatus.COMPLETE:
                    successful += 1
            if not require_handoff or res.status == AgentRunStatus.COMPLETE:
                scored = score_files(art, res, path_bases=(art_path.resolve().parent, Path.cwd()))
                file_status = scored.status
                if scored.status == MetricStatus.ERROR:
                    typer.echo(f"file_json_error={scored.detail}", err=True)
                if scored.value is not None:
                    file_score = float(scored.value)
                    file_passed = bool(scored.evidence.get("passed")) if scored.evidence else None
            name = f"{stem}_r{replicate:02d}.json"
            if (
                agent in {"kosmos", "edison-chat"}
                and log_dest is not None
                and getattr(a, "last_session_id", None)
                and (Path(log_dest) / "manifest.json").is_file()
            ):
                from kestrel.integrations.kosmos_archive import publish_run

                log_dest = publish_run(
                    attempts_dir if grouped else Path(RUNS_DIR),
                    Path(log_dest),
                    mode="live",
                    result=res,
                    batch_result=(attempts_dir.resolve() / name)
                    .relative_to(Path(RUNS_DIR).resolve())
                    .as_posix()
                    if attempts_dir is not None
                    else None,
                    move=harvest_root is not None
                    and Path(log_dest).resolve().is_relative_to(harvest_root.resolve()),
                )
                res = AgentRunResult.model_validate_json(
                    (log_dest.parent / "evaluation.json").read_bytes()
                )
            last = res
            result_path = None
            if write_dirs:
                payload = res.model_dump_json(indent=2)
                for dest in [attempts_dir] if grouped else write_dirs:
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / name).write_text(payload, encoding="utf-8")
                if catalog_dir is not None:
                    inputs = catalog_dir / "inputs"
                    inputs.mkdir(exist_ok=True)
                    (inputs / name).write_text(art.model_dump_json(), encoding="utf-8")
                result_path = (attempts_dir or out_dir) / name
            items.append(
                item_from_result(
                    res,
                    artifact=str(art_path),
                    case_id=art.case_id,
                    replicate=replicate,
                    complete_log=str(log_dest) if log_dest is not None else None,
                    result_path=str(result_path) if result_path is not None else None,
                    file_json_score=file_score,
                    file_json_passed=file_passed,
                    file_json_status=file_status,
                )
            )
            if log_dest is not None:
                typer.echo(f"complete_log={log_dest}")
            for row in res.results:
                typer.echo(f"  {row.task_id}  {row.status:24s} score={row.score}")
            typer.echo(
                f"agent={res.agent_name} mean_score={res.mean_score()} "
                f"file_json_score={file_score} replicate={replicate}"
            )
            replace = retryable and replicate - successful <= max_replacement_attempts
            before_dispatch = (
                continue_on_setup_timeout
                and res.status == AgentRunStatus.ERROR
                and getattr(a, "setup_timed_out_before_dispatch", False) is True
                and getattr(a, "last_session_id", None) is None
                and items[-1].cost_amount is None
            )
            if before_dispatch:
                why = None
                typer.echo(f"setup_timeout_before_dispatch case={stem} attempt={replicate}")
            else:
                why = batch_stop_reason(
                    items[-1],
                    spent=spent,
                    max_batch_usd=max_batch_usd,
                    stop_on_incomplete=stop_on_incomplete and not replace,
                )
                if require_handoff and res.status == AgentRunStatus.ERROR:
                    why = why or "execution_error"
            if items[-1].cost_amount is not None:
                spent += items[-1].cost_amount
            if why:
                stopped_reason = why
                typer.echo(f"batch_stop={why} spent_usd={spent}")
            if replace and not why:
                typer.echo(f"replacement_allowed case={stem} failed_attempt={replicate}")
            write_index()

    if last is None:
        raise typer.Exit(1)
    if out and not batch_mode:
        out.write_text(last.model_dump_json(indent=2), encoding="utf-8")
    write_index(final=True)
    if require_handoff:
        completed = sum(item.status == AgentRunStatus.COMPLETE for item in items)
        target = repeats * len(registered)
        typer.echo(f"validated_handoffs={completed}/{target}")
        if completed < target:
            raise typer.Exit(1)


@app.command("schema")
def schema(
    kind: Annotated[
        str,
        typer.Argument(
            help="artifact | request | run | agent-runs-manifest | variant-set | profile | "
            "prereg | recipe | agent-spec | usage | child-span | "
            "handoff | stage-graph | non-inferiority | batch | evidence | "
            "secondary-decision-policy | dev-feedback"
        ),
    ] = "artifact",
) -> None:
    """Print a JSON schema."""
    from kestrel.metrics.profile import MetricProfile
    from kestrel.models import DesignRequest, EvaluationArtifact
    from kestrel.models.run import AgentRunsManifest, BenchRun
    from kestrel.prereg import Preregistration
    from kestrel.variants import VariantSet

    models = {
        "artifact": EvaluationArtifact,
        "request": DesignRequest,
        "run": BenchRun,
        "agent-runs-manifest": AgentRunsManifest,
        "variant-set": VariantSet,
        "profile": MetricProfile,
        "prereg": Preregistration,
    }
    if kind in ("evidence", "secondary-decision-policy"):
        from kestrel.models.evidence import EvaluationEvidence, SecondaryDecisionPolicy

        models["evidence"] = EvaluationEvidence
        models["secondary-decision-policy"] = SecondaryDecisionPolicy
    if kind == "usage":
        from kestrel.models.usage import UsageSnapshot

        models["usage"] = UsageSnapshot
    if kind == "child-span":
        from kestrel.models.child_span import ChildSpan

        models["child-span"] = ChildSpan
    if kind == "handoff":
        from kestrel.models.handoff import HandoffManifest

        models["handoff"] = HandoffManifest
    if kind == "stage-graph":
        from kestrel.models.handoff import StageGraph

        models["stage-graph"] = StageGraph
    if kind == "non-inferiority":
        from kestrel.stages.non_inferiority import NonInferiorityDecision

        models["non-inferiority"] = NonInferiorityDecision
    if kind == "batch":
        from kestrel.models.batch import BatchRun

        models["batch"] = BatchRun
    if kind == "agent-spec":
        from kestrel.models import AgentSpec

        models["agent-spec"] = AgentSpec
    if kind == "recipe":
        from kestrel.recipes import Recipe

        models["recipe"] = Recipe
    if kind == "counterfactual-report":
        from kestrel.reports.counterfactual import CounterfactualReport

        models["counterfactual-report"] = CounterfactualReport
    if kind in ("synthetic-spec", "synthetic-build"):
        from kestrel.synthetic import SyntheticBuildRecord, SyntheticSpec

        models["synthetic-spec"] = SyntheticSpec
        models["synthetic-build"] = SyntheticBuildRecord
    if kind == "dev-feedback":
        from kestrel.feedback import DevFeedbackPacket

        models["dev-feedback"] = DevFeedbackPacket
    if kind not in models:
        raise typer.BadParameter(f"unknown schema {kind!r}")
    typer.echo(json.dumps(models[kind].model_json_schema(), indent=2))


# ============================================================== designers


@designers_app.command("list")
def designers_list() -> None:
    """List registered designers and their default availability."""
    from kestrel.designers import DesignContext

    ctx = DesignContext(pools={}, work_dir=Path("."))
    for name, d in _registry(None, None).items():
        av = d.availability(ctx)
        status = "available" if av.available else "not generally available"
        typer.echo(
            f"{name:24s} [{d.info.kind}] {status}" + (f" — {av.reason}" if av.reason else "")
        )


@designers_app.command("prepare")
def designers_prepare(
    system: Annotated[str, typer.Argument(help="Currently: benchmark-agent")],
    suite: Annotated[Path, typer.Option(help="Suite directory.")],
    out: Annotated[Path, typer.Option(help="Output directory for translated inputs.")],
) -> None:
    """Write inputs for running an external system outside Kestrel (no API calls made)."""
    from kestrel.benchmarks import load_suite
    from kestrel.designers import benchmark_agent_user_query

    if system != "benchmark-agent":
        raise typer.BadParameter("Only 'benchmark-agent' is supported.")
    out.mkdir(parents=True, exist_ok=True)
    for c in load_suite(suite).cases:
        q = benchmark_agent_user_query(c.designer_view())
        (out / f"{c.case_id}.json").write_text(json.dumps(q, indent=2))
    typer.echo(f"Wrote Benchmark-Agent user queries to {out}")


@designers_app.command("skill")
def designers_skill(
    out: Annotated[
        Path | None, typer.Option(help="Write the portable SKILL.md to this file.")
    ] = None,
) -> None:
    """Print or export Kestrel's portable recipe-designer SKILL.md for external coding agents."""
    skill_path = Path(__file__).resolve().parent / "skills" / "recipe_designer" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        typer.echo(f"skill -> {out}")
    else:
        typer.echo(text.rstrip())


# ============================================================== variants


@variants_app.command("propose")
def variants_propose(
    out: Annotated[Path, typer.Option(help="Approval file to write (YAML).")],
    suite: Annotated[Path | None, typer.Option(help="Suite: uses its AgentSpec + cases.")] = None,
    spec: Annotated[Path | None, typer.Option(help="AgentSpec YAML (overrides suite).")] = None,
    case: Annotated[
        list[str] | None, typer.Option(help="Restrict capabilities to these case ids.")
    ] = None,
    capability: Annotated[
        list[str] | None, typer.Option(help="Extra capability ids/tags to target.")
    ] = None,
    mutation: Annotated[
        list[str] | None, typer.Option(help="Mutation catalogue refs (default: toy builtins).")
    ] = None,
    force: Annotated[bool, typer.Option(help="Overwrite an existing file.")] = False,
) -> None:
    """Propose variants deterministically from an AgentSpec (no model). Writes status: proposed."""
    from kestrel.variants.service import propose_for_inputs

    if out.exists() and not force:
        raise typer.BadParameter(f"{out} exists (approval edits would be lost); use --force")
    try:
        vs = propose_for_inputs(
            out,
            suite_dir=suite,
            spec_path=spec,
            case_ids=case,
            capabilities=capability or [],
            mutation_refs=mutation,
            force=force,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(f"Proposed {len(vs.variants)} variants for {vs.agent} -> {out}")
    typer.echo("Edit the file, then: kestrel variants approve <file> --by expert:<you>")


@variants_app.command("approve")
def variants_approve(
    file: Annotated[Path, typer.Argument(help="Variant approval file.")],
    by: Annotated[str, typer.Option(help="Who approves, e.g. expert:<handle>.")],
    id: Annotated[
        list[str] | None, typer.Option(help="Variant id(s); default: all proposed.")
    ] = None,
) -> None:
    """Approve variants (logged as manual interventions)."""
    from kestrel.variants.approval import read_log
    from kestrel.variants.service import approve_variants

    n0 = len(read_log(file))
    approve_variants(file, by, id)
    typer.echo(f"Logged {len(read_log(file)) - n0} intervention(s) in {file}.log.jsonl")


@variants_app.command("reject")
def variants_reject(
    file: Annotated[Path, typer.Argument(help="Variant approval file.")],
    by: Annotated[str, typer.Option(help="Who rejects, e.g. expert:<handle>.")],
    id: Annotated[list[str], typer.Option(help="Variant id(s).")],
) -> None:
    """Reject variants (logged as manual interventions)."""
    from kestrel.variants.approval import read_log
    from kestrel.variants.service import reject_variants

    n0 = len(read_log(file))
    reject_variants(file, by, id)
    typer.echo(f"Logged {len(read_log(file)) - n0} intervention(s) in {file}.log.jsonl")


@variants_app.command("review")
def variants_review(
    file: Annotated[Path, typer.Argument(help="Hand-edited variant approval file.")],
    by: Annotated[str, typer.Option(help="Who made the edits, e.g. expert:<handle>.")],
) -> None:
    """Log hand edits (status, splits, expected effects) as manual interventions."""
    from kestrel.variants.approval import read_log
    from kestrel.variants.service import review_variants

    n0 = len(read_log(file))
    review_variants(file, by)
    new = read_log(file)[n0:]
    for e in new:
        typer.echo(f"  {e.action:15s} {e.target} by {e.actor}")
    typer.echo(f"Logged {len(new)} intervention(s).")


@variants_app.command("edit")
def variants_edit(
    file: Annotated[Path, typer.Argument(help="Variant approval file.")],
    id: Annotated[str, typer.Option(help="Variant id.")],
    by: Annotated[str, typer.Option(help="Who edits, e.g. expert:<handle>.")],
    split: Annotated[str | None, typer.Option(help="dev | heldout")] = None,
    direction: Annotated[str | None, typer.Option(help="degrade | improve | none")] = None,
    capability: Annotated[str | None, typer.Option(help="Expected-effect capability id.")] = None,
    target: Annotated[list[str] | None, typer.Option(help="Replace targets (repeatable).")] = None,
) -> None:
    """Edit split / expected effect / targets (logged; an approved variant returns to proposed)."""
    from kestrel.variants.service import VariantEditError, edit_variant, read_variant_set

    vs, _, _ = read_variant_set(file)
    cur = vs.by_id().get(id)
    if cur is None:
        raise typer.BadParameter(f"unknown variant id {id!r}")
    changes: dict = {}
    if split is not None:
        changes["split"] = split
    if direction is not None or capability is not None:
        eff = cur.expected_effect.model_dump(mode="json")
        if direction is not None:
            eff["direction"] = direction
        if capability is not None:
            eff["capability"] = capability or None
        changes["expected_effect"] = eff
    if target is not None:
        changes["targets"] = target
    try:
        edit_variant(file, by, id, changes)
    except VariantEditError as exc:
        for issue in exc.issues:
            typer.echo(f"error: {issue}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Edited {id}; logged in {file}.log.jsonl")


@variants_app.command("show")
def variants_show(
    file: Annotated[Path, typer.Argument(help="Variant approval file.")],
    design_view: Annotated[
        bool, typer.Option("--design-view", help="Dev variants only (what a designer may see).")
    ] = False,
) -> None:
    """Print a variant set (validated). --design-view hides held-out variants entirely."""
    from kestrel.variants.service import design_view as project
    from kestrel.variants.service import read_variant_set

    vs, _, pending = read_variant_set(file)
    if design_view:
        vs = project(vs)
    typer.echo(f"variant set for {vs.agent} ({len(vs.variants)} variants)")
    for v in vs.variants:
        e = v.expected_effect
        typer.echo(
            f"  {v.id:42s} {v.kind:9s} {v.split:8s} {v.status:9s} "
            f"{e.direction} {e.capability or ''}"
        )
    if pending and not design_view:
        typer.echo(f"  unlogged changes: {sorted({p.target for p in pending})} (run `review`)")


# ============================================================== metric profiles


@profile_app.command("show")
def profile_show(
    file: Annotated[Path, typer.Argument(help="MetricProfile YAML.")],
    suite: Annotated[Path, typer.Option(help="Suite (for request-driven metrics).")],
    case: Annotated[str, typer.Option(help="Case id.")],
) -> None:
    """List the metrics (with tiers) a profile yields for a case."""
    from kestrel.benchmarks import load_suite
    from kestrel.metrics.profile import MetricProfile

    p = MetricProfile.load(file)
    req = load_suite(suite).select(case_ids=[case])[0]
    typer.echo(f"profile {p.name} ({p.profile_hash()})")
    for m in p.build_metrics(req):
        typer.echo(f"  {m.tier:8s} {m.id}")


# ============================================================== pre-registration


@prereg_app.command("init")
def prereg_init(
    suite: Annotated[Path, typer.Option(help="Suite directory.")],
    out: Annotated[Path, typer.Option(help="Pre-registration YAML to write (draft).")],
    study_id: Annotated[str, typer.Option(help="Study identifier.")],
    profile: Annotated[Path | None, typer.Option(help="MetricProfile YAML.")] = None,
) -> None:
    """Write a draft pre-registration with the suite lock filled in; edit, then lock."""
    from kestrel.benchmarks import load_suite
    from kestrel.metrics.profile import MetricProfile
    from kestrel.prereg import Arm, Hypothesis, Preregistration, suite_lock

    s = load_suite(suite)
    pr = Preregistration(
        study_id=study_id,
        title="TODO",
        authors=["TODO"],
        hypotheses=[
            Hypothesis(
                id="H1",
                statement="TODO",
                primary_metric="diag.relevant_variant_detection_rate.heldout",
                comparison="K > C1",
                expected_direction="higher",
                falsified_if="TODO",
            )
        ],
        primary_metrics=["diag.relevant_variant_detection_rate.heldout"],
        arms=[Arm(name=n, designer=n) for n in s.manifest.designers],
        suite=suite_lock(s),
        metric_profile_hash=MetricProfile.load(profile).profile_hash() if profile else None,
    )
    out.write_text(yaml.safe_dump(pr.model_dump(mode="json"), sort_keys=False))
    typer.echo(f"Draft pre-registration -> {out}. Fill in TODOs, then `kestrel prereg lock`.")


@prereg_app.command("lock")
def prereg_lock(file: Annotated[Path, typer.Argument(help="Draft pre-registration.")]) -> None:
    """Lock a pre-registration (stores a content hash; later edits are detected)."""
    from kestrel.prereg import lock_preregistration

    p = lock_preregistration(file)
    typer.echo(f"locked {p.study_id}: {p.lock_hash}")


@prereg_app.command("check")
def prereg_check(
    file: Annotated[Path, typer.Argument(help="Locked pre-registration.")],
    suite: Annotated[Path, typer.Option(help="Suite directory.")],
    profile: Annotated[Path | None, typer.Option(help="MetricProfile YAML.")] = None,
) -> None:
    """Check that the suite (and profile) still match a locked pre-registration."""
    from kestrel.benchmarks import load_suite
    from kestrel.metrics.profile import MetricProfile
    from kestrel.prereg import check_run_against, load_preregistration

    p = load_preregistration(file)
    probs = check_run_against(
        p,
        suite=load_suite(suite),
        designers=[a.designer for a in p.arms],
        profile=MetricProfile.load(profile) if profile else None,
        split="all",
    )
    for x in probs:
        typer.echo(f"  MISMATCH {x}")
    typer.echo("OK" if not probs else f"{len(probs)} mismatch(es)")
    raise typer.Exit(1 if probs else 0)


# ============================================================== recipes


def _hf_client(hf_fixture: Path | None, offline: bool, recipe: Recipe | None = None):
    from kestrel.recipes.hf_client import LiveHFClient, RecordedHFClient

    if recipe is not None and not any(source.kind == SourceKind.HF for source in recipe.sources):
        return None
    if hf_fixture is not None:
        return RecordedHFClient(hf_fixture)
    if offline:
        return None
    try:
        return LiveHFClient()
    except ImportError as exc:
        raise typer.BadParameter(str(exc)) from exc


_ALLOWLIST_HELP = "Licenses that need no review (repeatable; default: DesignContext allowlist)."


@recipe_app.command("starter")
def recipe_starter(
    out: Annotated[Path, typer.Option(help="New recipe file to write.")] = Path("starter.yaml"),
) -> None:
    """Copy the bundled offline recipe for the toy agent."""
    from importlib.resources import files

    data = files("kestrel.examples").joinpath("starter.recipe.yaml").read_bytes()
    try:
        with out.open("xb") as target:
            target.write(data)
    except FileExistsError:
        raise typer.BadParameter(f"{out} already exists", param_hint="--out") from None
    typer.echo(f"starter recipe -> {out}")


@recipe_app.command("lock")
def recipe_lock(
    recipe: Annotated[Path, typer.Argument(help="Recipe YAML (kestrel.recipe/v1).")],
    out: Annotated[Path, typer.Option(help="Locked recipe to write.")],
    cache: Annotated[Path, typer.Option(help="Source cache directory.")] = Path(".kestrel/cache"),
    offline: Annotated[bool, typer.Option(help="Use only the cache; never the network.")] = False,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
    local_root: Annotated[
        Path | None,
        typer.Option(help="Base directory for local sources (defaults to recipe directory)."),
    ] = None,
) -> None:
    """Fill file/row sha256 from the pinned sources (existing hashes are verified, not replaced)."""
    from kestrel.recipes import dump_recipe, load_recipe, lock_recipe

    r = load_recipe(recipe)
    locked = lock_recipe(
        r,
        cache_dir=cache,
        client=_hf_client(hf_fixture, offline, r),
        offline=offline,
        local_root=local_root or recipe.resolve().parent,
    )
    dump_recipe(locked, out)
    for s in locked.sources:
        typer.echo(f"  {s.source_id}: rows {s.content_sha256}")
        for f, h in s.file_sha256.items():
            typer.echo(f"    {f}: {h}")
    typer.echo(f"locked recipe -> {out} ({locked.recipe_sha256()}). Review it before use.")


@recipe_app.command("replay")
def recipe_replay(
    recipe: Annotated[Path, typer.Argument(help="Locked recipe YAML.")],
    out: Annotated[Path, typer.Option(help="EvaluationArtifact JSON to write.")],
    cache: Annotated[Path, typer.Option(help="Source cache directory.")] = Path(".kestrel/cache"),
    offline: Annotated[bool, typer.Option(help="Use only the cache; never the network.")] = False,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
    license: Annotated[list[str] | None, typer.Option(help=_ALLOWLIST_HELP)] = None,
    sandbox: Annotated[
        str | None, typer.Option(help="Sandbox for python steps: docker | seatbelt | none.")
    ] = None,
    local_root: Annotated[
        Path | None,
        typer.Option(help="Base directory for local sources (defaults to recipe directory)."),
    ] = None,
    allow_trusted_callables: Annotated[
        bool,
        typer.Option(
            help="Permit operator-trusted python:<module>:<fn> callables in counterfactual steps."
        ),
    ] = False,
    bundle_out: Annotated[
        Path | None,
        typer.Option(help="Optional directory to materialize derived counterfactual bundles."),
    ] = None,
) -> None:
    """Rebuild an artifact from a recipe (no agent, no model), verify it, record review status."""
    import os

    from kestrel.designers import DesignContext
    from kestrel.recipes import load_recipe
    from kestrel.recipes.verifier import replay_and_verify, write_artifact
    from kestrel.sandbox import select_sandbox

    r = load_recipe(recipe)
    allow = (
        frozenset(license)
        if license
        else DesignContext(pools={}, work_dir=Path(".")).license_allowlist
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    res = replay_and_verify(
        r,
        license_allowlist=allow,
        cache_dir=cache,
        client=_hf_client(hf_fixture, offline, r),
        offline=offline,
        sandbox=select_sandbox(sandbox) if sandbox else None,
        recipe_uri=os.path.relpath(recipe.resolve(), out.parent.resolve()),
        local_root=local_root or recipe.resolve().parent,
        allow_trusted_callables=allow_trusted_callables,
        bundle_out=bundle_out,
    )
    write_artifact(res.artifact, out)
    rv = res.artifact.review
    typer.echo(f"artifact {res.artifact.artifact_id}: {len(res.artifact.tasks)} tasks -> {out}")
    typer.echo(f"recipe {r.recipe_id} {r.recipe_sha256()}")
    typer.echo(f"review: {rv.status}")
    for x in rv.failed_checks:
        typer.echo(f"  FAILED {x}")
    for x in rv.open_items:
        typer.echo(f"  OPEN   {x}")


@recipe_app.command("check")
def recipe_check(
    recipe: Annotated[
        Path, typer.Argument(help="Draft or locked recipe YAML (kestrel.recipe/v1).")
    ],
    cache: Annotated[Path, typer.Option(help="Source cache directory.")] = Path(".kestrel/cache"),
    offline: Annotated[bool, typer.Option(help="Use only the cache; never the network.")] = False,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
    license: Annotated[list[str] | None, typer.Option(help=_ALLOWLIST_HELP)] = None,
    sandbox: Annotated[
        str | None, typer.Option(help="Sandbox for python steps: docker | seatbelt | none.")
    ] = None,
    case_id: Annotated[
        str | None, typer.Option(help="Optional expected case_id to verify against.")
    ] = None,
    locked_out: Annotated[
        Path | None, typer.Option(help="Optional path to write the locked recipe YAML.")
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print structured JSON diagnostics.")
    ] = False,
) -> None:
    """Validate, lock, dry-replay, and verify a recipe without writing approvals."""
    from kestrel.designers import DesignContext
    from kestrel.recipes.hf_tools import check_recipe_yaml
    from kestrel.sandbox import select_sandbox

    allow = (
        frozenset(license)
        if license
        else DesignContext(pools={}, work_dir=Path(".")).license_allowlist
    )
    res = check_recipe_yaml(
        recipe.read_text(encoding="utf-8"),
        cache_dir=cache,
        client=_hf_client(hf_fixture, offline),
        offline=offline,
        license_allowlist=allow,
        sandbox=select_sandbox(sandbox) if sandbox else None,
        expected_case_id=case_id,
        locked_out=locked_out,
    )
    if as_json:
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        typer.echo(f"status: {res['status']}  tasks: {res.get('task_count', 0)}")
        if res.get("recipe_sha256"):
            typer.echo(f"recipe_sha256: {res['recipe_sha256']}")
        if res.get("task_digest"):
            typer.echo(f"task_digest: {res['task_digest']}")
        for x in res.get("failed_checks", []):
            typer.echo(f"  FAILED {x}")
        for x in res.get("open_items", []):
            typer.echo(f"  OPEN   {x}")
    if not res["ok"]:
        raise typer.Exit(1)


# ============================================================== expert review


@contextmanager
def _review_store(runs_dir: Path, harvest_root: Path | None = None):
    from kestrel.api.store import NotFound, RunStore, SchemaDrift
    from kestrel.reviews.evidence import ReviewError
    from kestrel.reviews.service import Reviews

    try:
        yield Reviews(RunStore(runs_dir), harvest_root)
    except (ReviewError, NotFound, SchemaDrift, ValueError, OSError) as exc:
        typer.echo(f"Review failed: {exc}", err=True)
        raise typer.Exit(1) from None


@review_app.command("export")
def review_export(
    run_id: str,
    rubric: Annotated[Path, typer.Option(help="Versioned study rubric JSON.")],
    out: Annotated[Path, typer.Option(help="New ZIP path.")],
    mode: Annotated[str, typer.Option(help="lite or verbose.")] = "lite",
    evidence: Annotated[Path | None, typer.Option(help="Evidence selection JSON.")] = None,
    allow_draft: bool = False,
    allow_html: Annotated[
        bool,
        typer.Option(help="Preserve .html/.htm links in the ZIP for trusted local reports."),
    ] = False,
    runs_dir: Path = Path(RUNS_DIR),
    harvest_root: Path | None = None,
) -> None:
    """Export a workbook and referenced evidence for one stored run."""
    from kestrel.reviews.models import EvidenceSelection, Rubric, read_json

    if mode not in {"lite", "verbose"}:
        raise typer.BadParameter("expected lite or verbose", param_hint="--mode")
    with _review_store(runs_dir, harvest_root) as reviews:
        if out.exists() or out.is_symlink() or not out.parent.is_dir():
            raise ValueError("ZIP path must be new and its parent directory must exist")
        rb = Rubric.model_validate(read_json(rubric.read_bytes()))
        selection = EvidenceSelection.model_validate(
            read_json(evidence.read_bytes()) if evidence else {}
        )
        key, data = reviews.export(
            run_id, mode, rb, selection, allow_draft=allow_draft, allow_html=allow_html
        )
        with out.open("xb") as target:
            target.write(data)
        typer.echo(json.dumps({"export_id": key, "path": str(out)}))


@review_app.command("coverage")
def review_coverage(
    artifact: Path,
    eligibility: Annotated[
        str | None, typer.Option(help="Stored eligibility submission ID.")
    ] = None,
    runs_dir: Path = Path(RUNS_DIR),
) -> None:
    """Inspect confirmed and possible coverage for a frozen comparison."""
    from kestrel.models import EvaluationArtifact

    with _review_store(runs_dir) as reviews:
        frozen = EvaluationArtifact.model_validate_json(artifact.read_bytes())
        typer.echo(json.dumps(reviews.coverage(frozen, eligibility), indent=2))


@review_app.command("export-comparison")
def review_export_comparison(
    artifact: Path,
    out: Annotated[Path, typer.Option(help="New ZIP path.")],
    runs_dir: Path = Path(RUNS_DIR),
    outcomes: Annotated[
        bool, typer.Option(help="Request outcomes for a gated comparison.")
    ] = False,
    eligibility: Annotated[
        str | None, typer.Option(help="Stored eligibility submission ID.")
    ] = None,
) -> None:
    """Package a reviewed comparison artifact for human and model judging; run no agent."""
    from kestrel.models import EvaluationArtifact

    with _review_store(runs_dir) as reviews:
        if out.exists() or out.is_symlink() or not out.parent.is_dir():
            raise ValueError("ZIP path must be new and its parent directory must exist")
        frozen = EvaluationArtifact.model_validate_json(artifact.read_bytes())
        key, data = reviews.export_comparison(frozen, outcomes=outcomes, eligibility=eligibility)
        with out.open("xb") as target:
            target.write(data)
        typer.echo(json.dumps({"export_id": key, "path": str(out)}))


@review_app.command("export-synthetic")
def review_export_synthetic(
    build: Annotated[Path, typer.Argument(help="Audited synthetic build.json path.")],
    out: Annotated[Path, typer.Option(help="New ZIP path.")],
    runs_dir: Path = Path(RUNS_DIR),
    rubric: Annotated[
        Path | None,
        typer.Option(help="Optional versioned study rubric JSON (defaults to synthetic rubric)."),
    ] = None,
    sample_size: Annotated[
        int | None, typer.Option(help="Optional deterministic spot-check sample size.")
    ] = None,
    seed: Annotated[int, typer.Option(help="Deterministic sampling seed.")] = 0,
    allow_draft: Annotated[
        bool, typer.Option(help="Permit a custom draft rubric JSON.")
    ] = False,
) -> None:
    """Package surviving synthetic fixtures into a review workbook ZIP for human spot-checking."""
    from kestrel.reviews.models import Rubric, read_json

    with _review_store(runs_dir) as reviews:
        if out.exists() or out.is_symlink() or not out.parent.is_dir():
            raise ValueError("ZIP path must be new and its parent directory must exist")
        rb = Rubric.model_validate(read_json(rubric.read_bytes())) if rubric else None
        key, data = reviews.export_synthetic(
            build, rubric=rb, sample_size=sample_size, seed=seed, allow_draft=allow_draft
        )
        with out.open("xb") as target:
            target.write(data)
        typer.echo(json.dumps({"export_id": key, "path": str(out)}))


@review_app.command("import")
def review_import(
    workbook: Path,
    confirm: Annotated[str | None, typer.Option(help="Token from the import preview.")] = None,
    runs_dir: Path = Path(RUNS_DIR),
    harvest_root: Path | None = None,
) -> None:
    """Preview a workbook, or save it after confirmation."""
    with _review_store(runs_dir, harvest_root) as reviews:
        from kestrel.reviews.workbook import MAX_WORKBOOK

        with workbook.open("rb") as source:
            data = source.read(MAX_WORKBOOK + 1)
        result = reviews.confirm(data, confirm) if confirm else reviews.preview(data)
        typer.echo(json.dumps(result, indent=2))
        if result["errors"]:
            raise typer.Exit(1)


@review_app.command("summary")
def review_summary(study: str, version: str, runs_dir: Path = Path(RUNS_DIR)) -> None:
    """Summarize item-level responses and list submission revisions."""
    with _review_store(runs_dir) as reviews:
        typer.echo(json.dumps(reviews.summary(study, version), indent=2))


@review_app.command("submission")
def review_submission(submission_id: str, runs_dir: Path = Path(RUNS_DIR)) -> None:
    """Read a stored human or model submission, including superseded revisions."""
    with _review_store(runs_dir) as reviews:
        typer.echo(json.dumps(reviews.submission(submission_id), indent=2))


@review_app.command("judge-prompts")
def review_judge_prompts(
    export_id: str,
    runs_dir: Path = Path(RUNS_DIR),
    harvest_root: Path | None = None,
) -> None:
    """Print the exact local prompts and response filename hashes; call no model."""
    from kestrel.reviews.judge import judge_prompts

    with _review_store(runs_dir, harvest_root) as reviews:
        typer.echo(json.dumps(judge_prompts(reviews, export_id), indent=2))


@review_app.command("judge")
def review_judge(
    export_id: str,
    model: Annotated[str, typer.Option(help="Explicit provider model or recorded model ID.")],
    replay: Annotated[Path | None, typer.Option(help="Prompt-SHA response directory.")] = None,
    allow_paid_api: Annotated[bool, typer.Option(help="Authorize live provider calls.")] = False,
    max_usd: Annotated[float | None, typer.Option(help="Live USD reservation cap.")] = None,
    max_wall_s: Annotated[float | None, typer.Option(help="Live deadline in seconds.")] = None,
    runs_dir: Path = Path(RUNS_DIR),
    harvest_root: Path | None = None,
) -> None:
    """Judge an approved export and retain results in the review store."""
    from kestrel.designers.comparison_discovery import BudgetedChat, LiveBudget
    from kestrel.designers.generic_llm import ReplayLLMClient
    from kestrel.reviews.judge import judge

    with _review_store(runs_dir, harvest_root) as reviews:
        if not model.strip():
            raise ValueError("select a model with --model")
        if replay is not None:
            if allow_paid_api or max_usd is not None or max_wall_s is not None:
                raise ValueError("replay cannot be combined with live options")
            if not replay.is_dir():
                raise ValueError("replay directory does not exist")
            client = ReplayLLMClient(replay, model)
        else:
            if not allow_paid_api or max_usd is None or max_wall_s is None:
                raise ValueError("live judging needs --allow-paid-api, --max-usd and --max-wall-s")
            budget = LiveBudget(max_usd, max_wall_s)
            with budget.deadline():
                client = BudgetedChat(model, budget, max_tokens=768, json_object=False)
        result = judge(reviews, export_id, client, allow_paid=allow_paid_api)
        typer.echo(json.dumps(result, indent=2))


# ============================================================== recipe review gate


@review_app.command("show")
def review_show(
    artifact: Annotated[Path, typer.Argument(help="Recipe-built artifact JSON.")],
) -> None:
    """Show verifier results, open items, decisions, and whether bench may run it."""
    from kestrel.models import EvaluationArtifact
    from kestrel.recipes.verifier import review_gate

    art = EvaluationArtifact.model_validate_json(artifact.read_text(encoding="utf-8"))
    rv = art.review
    if rv is None:
        typer.echo("no review record (not recipe-built)")
        return
    typer.echo(f"status: {rv.status}  (verifier {rv.verifier_version})")
    for x in rv.failed_checks:
        typer.echo(f"  FAILED {x}")
    for x in rv.open_items:
        typer.echo(f"  OPEN   {x}")
    for d in rv.decisions:
        typer.echo(f"  {d.timestamp} {d.action} by {d.actor}: {d.details.get('note', '')}")
    ok, why = review_gate(art)
    typer.echo(f"runnable: {'yes' if ok else 'no'} ({why})")


def _review_decide(artifact: Path, by: str, note: str, approve: bool) -> None:
    from kestrel.models import EvaluationArtifact
    from kestrel.recipes import verifier

    art = EvaluationArtifact.model_validate_json(artifact.read_text(encoding="utf-8"))
    try:
        new = (verifier.approve if approve else verifier.reject)(art, by, note)
    except verifier.ReviewGateError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    verifier.write_artifact(new, artifact)
    typer.echo(f"{new.review.status} by {by}; decision recorded in {artifact}")


@review_app.command("approve")
def review_approve(
    artifact: Annotated[Path, typer.Argument(help="Recipe-built artifact JSON.")],
    by: Annotated[str, typer.Option(help="Approving scientist, expert:<handle>.")],
    note: Annotated[str, typer.Option(help="Why the open items are acceptable.")] = "",
) -> None:
    """Approve all open review items (recorded as a ManualIntervention)."""
    _review_decide(artifact, by, note, approve=True)


@stages_app.command("freeze")
def stages_freeze(
    log_dir: Annotated[Path, typer.Option(help="Complete-log directory containing handoff.json.")],
    graph: Annotated[Path, typer.Option(help="kestrel.stage_graph/v1 YAML.")],
    stage: Annotated[str, typer.Option(help="stage_id to freeze.")],
    freeze_dir: Annotated[
        Path | None,
        typer.Option(help="Gitignored freeze root (default: graph freeze_dir)."),
    ] = None,
) -> None:
    """Verify produced files and copy them into a gitignored freeze directory."""
    from kestrel.models.handoff import load_stage_graph
    from kestrel.stages.promote import freeze_stage

    g = load_stage_graph(graph)
    dest = freeze_dir if freeze_dir is not None else Path(g.freeze_dir)
    man = freeze_stage(log_dir, g, stage, dest)
    typer.echo(f"froze {stage} -> {dest / stage} ({len(man.outputs)} files)")
    for item in man.outputs:
        typer.echo(f"  {item.name}  {item.sha256}")


@stages_app.command("promote")
def stages_promote(
    log_dir: Annotated[Path, typer.Option(help="Complete-log directory containing handoff.json.")],
    graph: Annotated[Path, typer.Option(help="kestrel.stage_graph/v1 YAML.")],
    stage: Annotated[str, typer.Option(help="Completed stage_id whose outputs are frozen.")],
    artifact: Annotated[
        Path, typer.Option(help="Next stage EvaluationArtifact JSON to rewrite attachments on.")
    ],
    out: Annotated[Path, typer.Option(help="Write the promoted artifact JSON here.")],
    freeze_dir: Annotated[
        Path | None,
        typer.Option(help="Gitignored freeze root (default: graph freeze_dir)."),
    ] = None,
) -> None:
    """Freeze outputs and set the next artifact's context.attachments to {path, name}."""
    from kestrel.models import EvaluationArtifact
    from kestrel.models.handoff import load_stage_graph
    from kestrel.stages.promote import promote_stage, write_artifact_json

    g = load_stage_graph(graph)
    dest = freeze_dir if freeze_dir is not None else Path(g.freeze_dir)
    nxt = EvaluationArtifact.model_validate_json(artifact.read_text(encoding="utf-8"))
    man, promoted = promote_stage(log_dir, g, stage, dest, nxt)
    if promoted is None:
        raise typer.BadParameter(f"stage {stage!r} has no successor")
    write_artifact_json(promoted, out)
    typer.echo(f"promoted {stage} -> {out} ({len(man.outputs)} attachments)")


@stages_app.command("decide")
def stages_decide(
    reference: Annotated[Path, typer.Option(help="Reference AgentRunResult JSON.")],
    candidate: Annotated[Path, typer.Option(help="Candidate AgentRunResult JSON.")],
    epsilon: Annotated[
        float,
        typer.Option(
            help="Quality margin (candidate >= reference - epsilon). Required; no silent 0."
        ),
    ],
    resource: Annotated[
        list[str] | None,
        typer.Option(help="Resource field to require strictly lower (repeatable)."),
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Write NonInferiorityDecision JSON.")] = None,
) -> None:
    """Non-inferiority vs a working reference: quality within ε and strictly less resource."""
    from kestrel.models.results import AgentRunResult
    from kestrel.stages.non_inferiority import decide_non_inferiority

    ref = AgentRunResult.model_validate_json(reference.read_text(encoding="utf-8"))
    cand = AgentRunResult.model_validate_json(candidate.read_text(encoding="utf-8"))
    fields = resource or None
    decision = decide_non_inferiority(ref, cand, epsilon=epsilon, resource=fields)
    typer.echo(decision.outcome.value)
    typer.echo(decision.notes)
    if out:
        out.write_text(decision.model_dump_json(indent=2) + "\n")


@kosmos_app.command("migrate")
def kosmos_migrate(
    legacy_root: Annotated[Path, typer.Option("--legacy-root")] = Path("data/kosmos_logs"),
    apply: Annotated[
        bool, typer.Option("--apply", help="Move the listed capture directories.")
    ] = False,
) -> None:
    """Inventory legacy Kosmos captures; only move them with --apply."""
    from kestrel.integrations.kosmos_archive import migrate_legacy

    rows = migrate_legacy(Path(RUNS_DIR), legacy_root, apply=apply)
    for row in rows:
        typer.echo(json.dumps(row))
    if any("error" in row for row in rows):
        raise typer.Exit(1)


@kosmos_app.command("collect")
def kosmos_collect(
    state: Annotated[Path, typer.Option(help="Saved Kosmos launch or monitor receipt.")],
    dest: Annotated[Path, typer.Option(help="Fresh destination outside the original log.")],
    storage_entry_id: Annotated[
        str | None, typer.Option(help="Select this project storage entry, with --expected-sha256.")
    ] = None,
    expected_sha256: Annotated[
        str | None, typer.Option(help="Pin the selected source manifest to this SHA-256 digest.")
    ] = None,
    allow_paid_api: Annotated[
        bool, typer.Option(help="Authorize live, read-only Edison requests.")
    ] = False,
) -> None:
    """Collect and verify a late handoff without dispatching or stopping work."""
    from kestrel.integrations.kosmos_monitor import collect_kosmos_handoff

    if not allow_paid_api:
        _pipeline_fail(ValueError("kosmos collect needs --allow-paid-api for live reads"))
    try:
        result = collect_kosmos_handoff(
            state, dest, storage_entry_id=storage_entry_id, expected_sha256=expected_sha256,
        )
    except (ValueError, OSError, ImportError) as exc:
        _pipeline_fail(exc)
    typer.echo(json.dumps({
        k: v for k, v in result.items() if k not in {"stage_binding", "deployment_provenance"}
    }))
    if result["handoff_status"] != "verified":
        raise typer.Exit(1)


@kosmos_app.command("audit-children")
def kosmos_audit_children(
    log_dirs: Annotated[
        list[Path], typer.Argument(help="Saved capture log directories with manifest.json.")
    ],
) -> None:
    """Check saved child-session ledgers against handles in each saved conversation; offline."""
    from kestrel.integrations.kosmos_logs import audit_child_session_ledger

    rows = []
    for log_dir in log_dirs:
        try:
            rows.append(audit_child_session_ledger(log_dir))
        except (OSError, ValueError) as exc:
            rows.append({"log_dir": str(log_dir), "status": "error", "error": str(exc)})
    for row in rows:
        typer.echo(json.dumps(row))
    if any(row["status"] != "complete" for row in rows):
        raise typer.Exit(1)


@kosmos_app.command("monitor")
def kosmos_monitor(
    session_id: Annotated[
        str | None, typer.Option("--session-id", help="Existing Aries session id.")
    ] = None,
    project_id: Annotated[
        str | None, typer.Option("--project-id", help="This Kosmos project id.")
    ] = None,
    complete_log_dir: Annotated[
        Path | None, typer.Option("--complete-log-dir", help="Harvest and state destination.")
    ] = None,
    observation_timeout_s: Annotated[
        float | None,
        typer.Option(
            "--observation-timeout-s",
            help="Exit the local watcher after this many seconds, without stopping Edison.",
        ),
    ] = None,
    persona_id: Annotated[
        str | None, typer.Option("--persona-id", help="Persona id when known.")
    ] = None,
    state: Annotated[
        Path | None, typer.Option("--state", help="Exact monitor.json path printed at launch.")
    ] = None,
    allow_paid_api: Annotated[
        bool, typer.Option("--allow-paid-api", help="Permit live Edison read-only GETs.")
    ] = False,
    poll_interval_s: Annotated[
        float, typer.Option("--poll-interval-s", help="Seconds between polls.")
    ] = 5.0,
    freeze_dir: Annotated[
        Path | None,
        typer.Option(
            "--freeze-dir",
            help="Materialize verified handoff + handoff.json here on handoff_complete.",
        ),
    ] = None,
) -> None:
    """Passively reattach to a Kosmos run after the original Kestrel process exits.

    Read-only GETs only; never launches a turn or requests a stop. Use --state or
    explicit session/project IDs. Saved thresholds/timers are never inherited. Press
    Ctrl-C to detach locally.
    """
    from kestrel.execution.batch import grouped_harvest_attempts
    from kestrel.integrations.kosmos_archive import new_run_dir, publish_run
    from kestrel.integrations.kosmos_monitor import (
        KosmosMonitor,
        read_monitor_state,
        validate_observation_timeout,
    )

    if not allow_paid_api:
        raise typer.BadParameter("Kosmos monitor needs --allow-paid-api for live access")
    try:
        deployment = None
        if state is not None:
            if any(v is not None for v in (session_id, project_id, persona_id, complete_log_dir)):
                raise ValueError("Use --state or explicit IDs and destination, not both")
            state = state.resolve()
            saved = read_monitor_state(state)
            deployment = saved.get("deployment_provenance")
            session_id, project_id = saved["session_id"], saved["project_id"]
            persona_id = saved.get("persona_id")
            complete_log_dir = Path(saved.get("complete_log_dir") or state.parent)
        if not session_id or not project_id:
            raise ValueError("Provide --state or --session-id and --project-id")
        validate_observation_timeout(observation_timeout_s)
        if complete_log_dir is None:
            complete_log_dir = (
                new_run_dir(
                    Path(RUNS_DIR),
                    session_id=session_id,
                    project_id=project_id,
                    persona_id=persona_id,
                )
                / "provider"
            )
        monitor = KosmosMonitor.from_env(
            session_id=session_id,
            project_id=project_id,
            persona_id=persona_id,
            dest=complete_log_dir,
            observation_timeout_s=observation_timeout_s,
            state_path=state,
            poll_interval_s=poll_interval_s,
            **({"freeze_dir": freeze_dir} if freeze_dir is not None else {}),
            **({"deployment_provenance": deployment} if deployment else {}),
        )
        result = monitor.run()
        frozen_info = result.get("frozen_handoff")
        if isinstance(frozen_info, dict) and frozen_info.get("handoff_path"):
            typer.echo(f"frozen_handoff={frozen_info['handoff_path']}", err=True)
        if not result.get("harvest_partial") and (complete_log_dir / "manifest.json").is_file():
            root = Path(RUNS_DIR)
            scope = grouped_harvest_attempts(root, complete_log_dir) or root
            published = publish_run(scope, complete_log_dir, mode="posthoc")
            typer.echo(f"run={published.parent}", err=True)
    except (ValueError, TypeError) as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(json.dumps(result, indent=2, default=str))


@review_app.command("reject")
def review_reject(
    artifact: Annotated[Path, typer.Argument(help="Recipe-built artifact JSON.")],
    by: Annotated[str, typer.Option(help="Rejecting scientist, expert:<handle>.")],
    note: Annotated[str, typer.Option(help="Reason.")] = "",
) -> None:
    """Reject the artifact (recorded as a ManualIntervention)."""
    _review_decide(artifact, by, note, approve=False)


# ============================================================== pipeline packages


def _pipeline_fail(exc: Exception) -> None:
    typer.echo(f"error: {exc}", err=True)
    raise typer.Exit(1)


def _pairs(values: list[str], what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in values:
        key, sep, val = raw.partition("=")
        if not sep or not key or key in out:
            raise typer.BadParameter(f"{what} must be unique KEY=VALUE pairs: {raw!r}")
        out[key] = val
    return out


def _write_new(path: Path, text: str, *, forbidden: list[Path]) -> None:
    from kestrel.pipelines.package import check_destination

    real = check_destination(path, forbidden=forbidden)
    with real.open("x", encoding="utf-8") as fh:
        fh.write(text)


@pipeline_app.command("inspect")
def pipeline_inspect(
    source: Annotated[Path, typer.Argument(help="Local project directory (read only).")],
    out: Annotated[
        Path | None,
        typer.Option(help="Write the proposed mapping to this new file (outside the source)."),
    ] = None,
) -> None:
    """Propose an import mapping without executing or modifying the source."""
    from kestrel.pipelines import PipelineError, inspect_source
    from kestrel.pipelines.package import dump_yaml

    try:
        proposal = inspect_source(source)
        text = dump_yaml(proposal.mapping)
        if out:
            _write_new(out, text, forbidden=[source])
        else:
            typer.echo(text)
    except PipelineError as exc:
        _pipeline_fail(exc)
    for line in proposal.findings:
        typer.echo(f"finding: {line}", err=True)


@pipeline_app.command("import")
def pipeline_import(
    source: Annotated[Path, typer.Argument(help="Local project directory (read only).")],
    mapping: Annotated[Path, typer.Option(help="Reviewed mapping YAML (see `inspect`).")],
    root: Annotated[
        Path, typer.Option(help="Pipeline output root. Must be outside the source.")
    ] = Path(".kestrel/pipelines"),
) -> None:
    """Copy the mapped files into a new owned package under the output root."""
    from kestrel.pipelines import PipelineError, PipelineManifest, import_pipeline
    from kestrel.pipelines.package import load_yaml_model

    try:
        report = import_pipeline(source, load_yaml_model(mapping, PipelineManifest), root)
    except PipelineError as exc:
        _pipeline_fail(exc)
    typer.echo(report.model_dump_json(indent=2))


@pipeline_app.command("new")
def pipeline_new(
    pipeline_id: Annotated[str, typer.Argument(help="Lowercase id with hyphens.")],
    title: Annotated[str, typer.Option(help="Human-readable title.")],
    description: Annotated[str, typer.Option(help="What the pipeline does and when to use it.")],
    stage: Annotated[
        list[str] | None, typer.Option("--stage", help="Stage id, in order. Repeatable.")
    ] = None,
    harness: Annotated[
        str | None, typer.Option(help="Harness the instructions are written for.")
    ] = None,
    root: Annotated[Path, typer.Option(help="Pipeline output root.")] = Path(".kestrel/pipelines"),
) -> None:
    """Create a new package with one placeholder instruction file per stage."""
    from kestrel.pipelines import PipelineError, new_pipeline

    try:
        path = new_pipeline(
            root,
            pipeline_id,
            title=title,
            description=description,
            stages=list(stage or []),
            harness=harness,
        )
    except PipelineError as exc:
        _pipeline_fail(exc)
    typer.echo(f"Created {path}")


@pipeline_app.command("validate")
def pipeline_validate(
    package: Annotated[Path, typer.Argument(help="Pipeline package directory.")],
) -> None:
    """Check files, links, and pinned checksums. Exit 1 on any error."""
    from kestrel.pipelines import validate_package

    report = validate_package(package)
    typer.echo(report.model_dump_json(indent=2))
    if not report.ok:
        raise typer.Exit(1)


@pipeline_app.command("pin")
def pipeline_pin(
    package: Annotated[Path, typer.Argument(help="Pipeline package directory.")],
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Report pin drift and exit 1 without mutating any files.",
        ),
    ] = False,
) -> None:
    """Re-pin checksums after an edit, record the changes, and regenerate README/SKILL."""
    from kestrel.pipelines import PipelineError, pin_package

    try:
        changes = pin_package(package, check=check)
    except PipelineError as exc:
        _pipeline_fail(exc)
    typer.echo(json.dumps([c.model_dump() for c in changes], indent=2))
    if check and changes:
        raise typer.Exit(1)


@pipeline_app.command("export")
def pipeline_export(
    package: Annotated[Path, typer.Argument(help="Pipeline package directory.")],
    dest: Annotated[Path, typer.Argument(help="New destination directory (must not exist).")],
) -> None:
    """Copy a valid package to a new directory, then validate the copy."""
    from kestrel.pipelines import PipelineError, export_package

    try:
        path = export_package(package, dest)
    except PipelineError as exc:
        _pipeline_fail(exc)
    typer.echo(f"Exported {path}")


@pipeline_app.command("probe")
def pipeline_probe(
    prompt_file: Annotated[Path, typer.Argument(help="UTF-8 prompt for one Kosmos turn.")],
    complete_log_dir: Annotated[Path, typer.Option(help="New directory for the probe receipt.")],
    api_stage: Annotated[str | None, typer.Option(help="Edison stage, such as dev.")] = None,
    job_name: Annotated[str | None, typer.Option(help="Kosmos job name.")] = None,
    observation_timeout_s: Annotated[
        float, typer.Option(help="Local observation timeout in seconds; does not stop Edison.")
    ] = 180.0,
    allow_paid_api: Annotated[bool, typer.Option(help="Authorize live Edison calls.")] = False,
    cancel_on_first_child: Annotated[
        bool, typer.Option(help="Request a stop on the first child; needs explicit approval.")
    ] = False,
) -> None:
    """Send one diagnostic turn and report its stop outcome and posted USD."""
    from kestrel.execution.runner import AgentIncomplete
    from kestrel.integrations.kosmos import EdisonStageKeyError, KosmosAgentUnderTest
    from kestrel.integrations.kosmos_logs import http_status
    from kestrel.integrations.kosmos_monitor import (
        MONITOR_STATE_NAME,
        read_monitor_state,
        validate_observation_timeout,
    )
    from kestrel.models import TaskInput

    if not allow_paid_api:
        _pipeline_fail(ValueError("pipeline probe needs --allow-paid-api"))
    try:
        validate_observation_timeout(observation_timeout_s)
        prompt = prompt_file.read_text(encoding="utf-8")
        if not prompt.strip():
            raise ValueError("probe prompt must not be empty")
        complete_log_dir.mkdir(parents=True, exist_ok=False)
    except (ValueError, OSError) as exc:
        _pipeline_fail(exc)
    path = complete_log_dir.resolve() / MONITOR_STATE_NAME
    error = None
    try:
        aut = KosmosAgentUnderTest.from_env(
            api_stage=api_stage,
            job_name=job_name,
            complete_log_dir=complete_log_dir,
            timeout_s=observation_timeout_s,
            usage_post_timeout_s=0,
            harvest_mode="slim",
            max_children=1 if cancel_on_first_child else None,
        )
        aut.run(
            TaskInput(task_id="kosmos-probe", prompt=prompt),
            allow_app_continuation=False,
            stop_on_sigterm=False,
        )
    except (AgentIncomplete, KeyboardInterrupt):
        pass  # The monitor receipt distinguishes stop, local timeout, and detach.
    except EdisonStageKeyError as exc:
        _pipeline_fail(exc)
    except Exception as exc:
        error = exc
    state = read_monitor_state(path) if path.is_file() else {}
    attempts = state.get("cancel_attempts") or []
    permission_error = (
        isinstance(error, PermissionError)
        or (error is not None and http_status(error) in (401, 403))
        or state.get("stop_reason") == "handoff_blocked:platform_permission_error"
        or any(
            a.get("status") in (401, 403) or "PermissionError:" in (a.get("detail") or "")
            for a in attempts
        )
    )
    outcome = state.get("observation_exit_reason") or state.get("stop_reason") or "error"
    if permission_error:
        outcome = "permission_error"
    elif outcome == "max_children" and any(
        a.get("detail") or a.get("returned") is False for a in attempts
    ):
        outcome = "stop_request_failed"
    typer.echo(json.dumps({
        "outcome": outcome,
        "error_type": type(error).__name__ if error is not None else None,
        "session_id": state.get("session_id"),
        "monitor_path": str(path) if state else None,
        "posted_usd": (state.get("spend") or {}).get("posted_total_usd"),
        "stop_requested": state.get("stop_requested"),
        "stop_confirmed": state.get("stop_confirmed"),
        "stop_outcomes": state.get("stop_outcomes"),
    }))
    if error is not None or outcome != "max_children":
        raise typer.Exit(1)


@pipeline_app.command("stage-task")
def pipeline_stage_task(
    package: Annotated[Path, typer.Argument(help="Pipeline package directory.")],
    stage_id: Annotated[str, typer.Argument(help="Stage to compile.")],
    param: Annotated[
        list[str] | None, typer.Option("--param", help="NAME=VALUE. Repeatable.")
    ] = None,
    handoff: Annotated[
        list[str] | None,
        typer.Option("--handoff", help="STAGE_ID=DIR with handoff.json. Repeatable."),
    ] = None,
    runtime_input: Annotated[
        list[str] | None,
        typer.Option("--input", help="NAME=PATH runtime input file. Repeatable."),
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Write JSON to this new file.")] = None,
) -> None:
    """Print the fresh-context task (prompt, attachments, checksums). No network call."""
    from kestrel.pipelines import PipelineError, build_stage_task

    try:
        st = build_stage_task(
            package,
            stage_id,
            params=_pairs(list(param or []), "--param"),
            handoffs={k: Path(v) for k, v in _pairs(list(handoff or []), "--handoff").items()},
            extra_inputs={
                k: Path(v) for k, v in _pairs(list(runtime_input or []), "--input").items()
            },
        )
        text = st.model_dump_json(indent=2)
        if out:
            _write_new(out, text + "\n", forbidden=[package])
        else:
            typer.echo(text)
    except (PipelineError, ValueError, OSError) as exc:
        _pipeline_fail(exc)


def _build_cli_stage_executor(
    spec: str,
    *,
    allow_paid_api: bool,
    observation_timeout_s: float | None,
    job_name: str | None,
    deployment_suffix: str | None,
    api_stage: str | None,
    service_uri: str | None,
    deployment_revision: str | None,
    branch: str | None,
    upload_addendum: bool,
    persona_name: str | None = None,
    harvest_mode: str | None = None,
    ttl_seconds: int | None = None,
    resume_state: Path | None = None,
):
    from kestrel.pipelines import PythonStageExecutor

    if spec.startswith("python:"):
        return PythonStageExecutor.from_spec(spec)
    if spec in {"kosmos", "edison-chat"}:
        if not allow_paid_api:
            raise RuntimeError("Kosmos stage execution requires --allow-paid-api")
        from kestrel.integrations.kosmos import KosmosAgentUnderTest
        from kestrel.integrations.kosmos_monitor import (
            read_monitor_state,
            validate_observation_timeout,
        )

        validate_observation_timeout(observation_timeout_s)

        def _factory(_stage_task, log_dir: Path, handoff_spec):
            kw: dict = {
                "complete_log_dir": log_dir,
                "required_handoff": handoff_spec,
                "upload_addendum": upload_addendum,
            }
            kw["timeout_s"] = observation_timeout_s
            kw["ttl_seconds"] = ttl_seconds
            if resume_state is not None:
                deployment = read_monitor_state(resume_state)["deployment_provenance"]
                kw.update({key: deployment[key] for key in (
                    "job_name", "api_stage", "service_uri", "deployment_suffix",
                    "deployment_revision", "branch", "resolved_models",
                ) if key in deployment})
            if job_name:
                kw["job_name"] = job_name
            if deployment_suffix:
                kw["deployment_suffix"] = deployment_suffix
            if api_stage:
                kw["api_stage"] = api_stage
            if service_uri:
                kw["service_uri"] = service_uri
            if deployment_revision:
                kw["deployment_revision"] = deployment_revision
            if branch:
                kw["branch"] = branch
            if persona_name and persona_name.strip():
                kw["persona_name"] = persona_name.strip()
            if harvest_mode and harvest_mode.strip():
                kw["harvest_mode"] = harvest_mode.strip()
            return KosmosAgentUnderTest.from_env(**kw)

        return _factory
    raise ValueError(
        f"unsupported stage executor {spec!r}; use 'python:<module>:<attr>' or 'kosmos'"
    )


@pipeline_app.command("handoff-report")
def pipeline_handoff_report(
    receipt: Annotated[Path, typer.Argument(help="Consumer stage_run.json.")],
    name: Annotated[str, typer.Argument(help="Consumed artifact name.")],
    audit: Annotated[
        Path | None, typer.Option(help="Saved audit JSON in its project root.")
    ] = None,
    review_submission: Annotated[
        str | None, typer.Option(help="Stored human review submission ID.")
    ] = None,
    runs_dir: Path = Path(RUNS_DIR),
) -> None:
    """Report version linkage for one supplied Python handoff without gating advancement."""
    from kestrel.pipelines.handoff_report import handoff_report

    try:
        result = handoff_report(
            receipt, name, audit_path=audit, review_submission=review_submission, runs_dir=runs_dir
        )
        typer.echo(json.dumps(result, indent=2))
    except (ValueError, RuntimeError, OSError) as exc:
        _pipeline_fail(exc)


@handoff_review_app.command("inspect")
def pipeline_handoff_review_inspect(
    state: Annotated[Path, typer.Argument(help="Kosmos monitor.json state path.")],
    review_id: Annotated[
        str | None, typer.Option("--review-id", help="Specific review ID to inspect.")
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit the full structured review packet as JSON.")
    ] = False,
) -> None:
    """Inspect an ambiguous handoff review offline without any model or network call."""
    from kestrel.execution.handoff_continuation import inspect_handoff_review

    try:
        packet = inspect_handoff_review(state, review_id=review_id)
        if as_json:
            typer.echo(json.dumps(packet, indent=2))
            return
        rev = packet["review"]
        ev = rev.get("evidence") or {}
        auth = ev.get("authorization") or {}
        hc_ev = ev.get("handoff_check") or {}
        turn_ev = ev.get("turn_assessment") or {}
        typer.echo(f"Review ID:          {rev.get('review_id')}")
        typer.echo(f"Status:             {rev.get('status')}")
        typer.echo(f"Stage / Session:    {packet.get('stage_id')} / {packet.get('session_id')}")
        typer.echo(f"Turn Key:           {rev.get('turn_key')}")
        typer.echo(f"Evidence Digest:    {rev.get('evidence_digest')}")
        typer.echo(f"Ambiguity Reason:   {rev.get('ambiguity_reason')}")
        typer.echo(f"Ambiguity Summary:  {rev.get('ambiguity_summary')}")
        typer.echo(
            f"Available Actions:  {', '.join(rev.get('available_actions') or [])} "
            "(agent recommendations are advisory only)"
        )
        typer.echo(
            f"Turn Gate:          {turn_ev.get('state')} ({turn_ev.get('reason')}; "
            f"provider_completion_verified={turn_ev.get('provider_completion_verified')})"
        )
        typer.echo(
            f"Handoff Check:      {hc_ev.get('outcome')} ({hc_ev.get('reason')}; "
            f"missing={hc_ev.get('missing')})"
        )
        typer.echo(
            f"Authorization:      {auth.get('confirmed_dispatches', 0)}/{auth.get('max_nudges')} "
            f"confirmed, remaining={auth.get('remaining_nudges')}, "
            f"unknown_outcomes={auth.get('unknown_outcomes', 0)}, "
            f"eligible_to_continue={auth.get('eligible_to_continue')}"
        )
        recs = rev.get("recommendations") or []
        if recs:
            typer.echo(f"Recommendations:    {len(recs)} recorded (advisory only)")
            for rec in recs:
                typer.echo(
                    f"  - {rec.get('actor')}: recommend {rec.get('recommended_action')} "
                    f"({rec.get('rationale')})"
                )
        if rev.get("decision"):
            dec = rev["decision"]
            typer.echo(
                f"Decision:           {dec.get('actor')} chose {dec.get('action')} "
                f"({dec.get('rationale')})"
            )
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        _pipeline_fail(exc)


@handoff_review_app.command("recommend")
def pipeline_handoff_review_recommend(
    state: Annotated[Path, typer.Argument(help="Kosmos monitor.json state path.")],
    action: Annotated[
        str, typer.Option("--action", help="Advisory recommendation: 'continue' or 'stop'.")
    ],
    actor: Annotated[
        str, typer.Option("--actor", help="Calling agent identifier, e.g. 'agent:caller'.")
    ],
    rationale: Annotated[
        str, typer.Option("--rationale", help="Short explanation grounded in observed evidence.")
    ],
    evidence_digest: Annotated[
        str, typer.Option("--evidence-digest", help="Digest from the inspected review snapshot.")
    ],
    turn_key: Annotated[
        str, typer.Option("--turn-key", help="Turn key from the inspected review snapshot.")
    ],
    review_id: Annotated[
        str | None, typer.Option("--review-id", help="Specific review ID to recommend on.")
    ] = None,
    suggested_message: Annotated[
        str | None,
        typer.Option("--message", help="Optional suggested continuation message (advisory only)."),
    ] = None,
) -> None:
    """Record an advisory agent recommendation on a review without dispatching any nudge."""
    from kestrel.execution.handoff_continuation import (
        HandoffReviewRecommendation,
        record_handoff_review_recommendation,
    )

    try:
        rec = HandoffReviewRecommendation(
            actor=actor,
            recommended_action=action,  # type: ignore[arg-type]
            rationale=rationale,
            evidence_digest=evidence_digest,
            turn_key=turn_key,
            review_id=review_id,
            suggested_message=suggested_message,
        )
        updated = record_handoff_review_recommendation(state, rec)
        typer.echo(json.dumps(updated, indent=2))
    except (ValueError, RuntimeError, OSError, PermissionError) as exc:
        _pipeline_fail(exc)


@handoff_review_app.command("decide")
def pipeline_handoff_review_decide(
    state: Annotated[Path, typer.Argument(help="Kosmos monitor.json state path.")],
    action: Annotated[
        str, typer.Option("--action", help="Explicit human decision: 'continue' or 'stop'.")
    ],
    actor: Annotated[
        str, typer.Option("--actor", help="Human operator identifier, e.g. 'human:alice'.")
    ],
    rationale: Annotated[
        str, typer.Option("--rationale", help="Reason for the decision.")
    ],
    evidence_digest: Annotated[
        str, typer.Option("--evidence-digest", help="Digest from the inspected review snapshot.")
    ],
    turn_key: Annotated[
        str, typer.Option("--turn-key", help="Turn key from the inspected review snapshot.")
    ],
    review_id: Annotated[
        str | None, typer.Option("--review-id", help="Specific review ID to decide.")
    ] = None,
    message: Annotated[
        str | None,
        typer.Option(
            "--message", help="Optional custom continuation message for --action continue."
        ),
    ] = None,
    allow_paid_api: Annotated[
        bool,
        typer.Option(
            "--allow-paid-api", help="Authorize paid Kosmos dispatch for --action continue."
        ),
    ] = False,
    job_name: Annotated[
        str | None, typer.Option("--job-name", help="Kosmos job name override.")
    ] = None,
    deployment_suffix: Annotated[
        str | None, typer.Option("--deployment-suffix", help="Edison deployment suffix.")
    ] = None,
    api_stage: Annotated[
        str | None, typer.Option("--api-stage", help="Edison API stage (dev, staging, prod).")
    ] = None,
    service_uri: Annotated[
        str | None, typer.Option("--service-uri", help="Custom Edison API base URL (no secrets).")
    ] = None,
    deployment_revision: Annotated[
        str | None, typer.Option("--deployment-revision", help="Deployed branch commit SHA.")
    ] = None,
    branch: Annotated[
        str | None, typer.Option("--branch", help="Deployed Kosmos git branch name.")
    ] = None,
) -> None:
    """Apply an explicit human decision to an ambiguous handoff review.

    Refuses in agent sessions (KESTREL_AGENT_SESSION=1). '--action stop' runs offline.
    '--action continue' requires '--allow-paid-api', rechecks live turn/worker/handoff
    state against the pinned evidence digest, persists intent before sending, and
    dispatches at most once.
    """
    from kestrel.agent_session import AgentSessionRefused
    from kestrel.execution.handoff_continuation import (
        HandoffReviewDecision,
        apply_handoff_review_decision,
    )

    try:
        decision = HandoffReviewDecision(
            actor=actor,
            action=action,  # type: ignore[arg-type]
            rationale=rationale,
            evidence_digest=evidence_digest,
            turn_key=turn_key,
            review_id=review_id,
            message=message,
        )
        if decision.action == "stop":
            result = apply_handoff_review_decision(state, decision)
        else:
            if not allow_paid_api:
                raise RuntimeError("Continuing a Kosmos stage requires --allow-paid-api")
            from kestrel.integrations.kosmos import KosmosAgentUnderTest
            from kestrel.integrations.kosmos_monitor import read_monitor_state

            prior = read_monitor_state(state)
            deployment = prior.get("deployment_provenance") or {}
            kw: dict = {
                key: deployment[key]
                for key in (
                    "job_name",
                    "api_stage",
                    "service_uri",
                    "deployment_suffix",
                    "deployment_revision",
                    "branch",
                    "resolved_models",
                )
                if key in deployment
            }
            if job_name:
                kw["job_name"] = job_name
            if deployment_suffix:
                kw["deployment_suffix"] = deployment_suffix
            if api_stage:
                kw["api_stage"] = api_stage
            if service_uri:
                kw["service_uri"] = service_uri
            if deployment_revision:
                kw["deployment_revision"] = deployment_revision
            if branch:
                kw["branch"] = branch
            executor = KosmosAgentUnderTest.from_env(**kw)
            result = executor.decide_handoff_review(state, decision)
        typer.echo(json.dumps(result, indent=2))
        if result.get("status") not in {"decided_continue", "decided_stop"}:
            raise typer.Exit(1)
    except (ValueError, RuntimeError, OSError, PermissionError, AgentSessionRefused) as exc:
        _pipeline_fail(exc)


def _build_handoff_continuation(
    nudge: str | None,
    max_nudges: int | None,
    settle_s: float | None,
    review_mode: str | None = None,
):
    if nudge is None and max_nudges is None:
        if settle_s is not None:
            raise ValueError(
                "--handoff-nudge-settle-s requires --handoff-nudge and --max-handoff-nudges"
            )
        if review_mode is not None and review_mode != "none":
            raise ValueError(
                "--handoff-review-mode requires --handoff-nudge and --max-handoff-nudges"
            )
        return None
    if nudge is None or max_nudges is None:
        raise ValueError("--handoff-nudge and --max-handoff-nudges must be specified together")
    from kestrel.execution.handoff_continuation import (
        DEFAULT_HANDOFF_NUDGE_SETTLE_S,
        HandoffContinuationPolicy,
    )

    return HandoffContinuationPolicy(
        message=nudge,
        max_nudges=max_nudges,
        settle_seconds=DEFAULT_HANDOFF_NUDGE_SETTLE_S if settle_s is None else settle_s,
        review_mode=(review_mode or "none"),  # type: ignore[arg-type]
    )


@pipeline_app.command("run-stage")
def pipeline_run_stage(
    package: Annotated[Path, typer.Argument(help="Pipeline package directory.")],
    stage_id: Annotated[str, typer.Argument(help="Stage to execute.")],
    output_dir: Annotated[Path, typer.Option("--output-dir", help="Run output directory.")],
    executor: Annotated[
        str | None, typer.Option("--executor", help="'python:<module>:<attr>' or 'kosmos'.")
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", help="NAME=VALUE. Repeatable.")
    ] = None,
    handoff: Annotated[
        list[str] | None,
        typer.Option("--handoff", help="STAGE_ID=DIR with handoff.json. Repeatable."),
    ] = None,
    runtime_input: Annotated[
        list[str] | None,
        typer.Option("--input", help="NAME=PATH runtime input file. Repeatable."),
    ] = None,
    handoff_source: Annotated[
        str | None,
        typer.Option("--handoff-source", help="JSON manifest filename produced by the stage."),
    ] = None,
    freeze_dir: Annotated[
        Path | None, typer.Option("--freeze-dir", help="Handoff freeze root.")
    ] = None,
    allow_paid_api: Annotated[
        bool, typer.Option("--allow-paid-api", help="Authorize live paid Kosmos API calls.")
    ] = False,
    observation_timeout_s: Annotated[
        float | None,
        typer.Option(
            "--observation-timeout-s",
            help="Local polling timeout for this segment in seconds; does not stop Edison.",
        ),
    ] = None,
    ttl_seconds: Annotated[
        int | None, typer.Option("--ttl-seconds", help="Override Edison sandbox TTL (60-86400 s).")
    ] = None,
    resume_state: Annotated[
        Path | None,
        typer.Option("--resume-state", help="Continue the session in this monitor.json."),
    ] = None,
    continuation: Annotated[
        str | None, typer.Option("--continuation", help="One explicit message for the next turn.")
    ] = None,
    finalize: Annotated[
        Path | None, typer.Option("--finalize", help="Freeze from this monitor.json offline.")
    ] = None,
    job_name: Annotated[
        str | None, typer.Option("--job-name", help="Custom Kosmos job name.")
    ] = None,
    deployment_suffix: Annotated[
        str | None, typer.Option("--deployment-suffix", help="Dev-branch deployment suffix.")
    ] = None,
    api_stage: Annotated[
        str | None, typer.Option("--api-stage", help="Edison API stage (dev, staging, prod).")
    ] = None,
    service_uri: Annotated[
        str | None, typer.Option("--service-uri", help="Custom Edison API base URL (no secrets).")
    ] = None,
    deployment_revision: Annotated[
        str | None, typer.Option("--deployment-revision", help="Deployed branch commit SHA.")
    ] = None,
    branch: Annotated[
        str | None, typer.Option("--branch", help="Deployed Kosmos git branch name.")
    ] = None,
    persona_name: Annotated[
        str | None,
        typer.Option("--persona-name", help="Custom Kosmos persona name for study isolation."),
    ] = None,
    harvest_mode: Annotated[
        str | None,
        typer.Option(
            "--harvest-mode",
            help=(
                "Kosmos harvest mode: 'full' (default) or 'slim' "
                "(skip trajectory bodies and non-required project entries)."
            ),
        ),
    ] = None,
    upload_addendum: Annotated[
        bool,
        typer.Option("--upload-addendum/--no-upload-addendum", help="Append Kosmos upload footer."),
    ] = True,
    handoff_nudge: Annotated[
        str | None,
        typer.Option(
            "--handoff-nudge",
            help=(
                "Opt-in same-session continuation message sent after the heuristic idle proxy "
                "when the required handoff is still missing or invalid."
            ),
        ),
    ] = None,
    max_handoff_nudges: Annotated[
        int | None,
        typer.Option(
            "--max-handoff-nudges",
            help="Finite positive maximum number of automatic handoff-gated nudges.",
        ),
    ] = None,
    handoff_nudge_settle_s: Annotated[
        float | None,
        typer.Option(
            "--handoff-nudge-settle-s",
            help="Unchanged conversation/worker settle window in seconds for the idle proxy.",
        ),
    ] = None,
    handoff_review_mode: Annotated[
        str | None,
        typer.Option(
            "--handoff-review-mode",
            help=(
                "Operator review escalation mode for handoff continuation: "
                "'none' (deterministic default), 'ambiguous', or 'always'."
            ),
        ),
    ] = None,
    csv_row_count: Annotated[
        tuple[str, str] | None,
        typer.Option(help="Check a CSV input and JSON profile output at a local Python handoff."),
    ] = None,
    review: Annotated[
        bool, typer.Option(help="Write review.html beside the checked stage receipt.")
    ] = False,
    advisory: Annotated[
        bool, typer.Option(help="Print repair advice for a failed handoff check.")
    ] = False,
) -> None:
    """Execute, resume, or finalize one stage and freeze its verified handoff.

    Fresh Kosmos stages can omit limits. Edison applies its defaults for omitted
    turn timeout and sandbox TTL. Without --max-wall-s, supply --handoff-source.
    """
    from kestrel.pipelines import PipelineError, run_pipeline_stage
    from kestrel.verification import Status

    try:
        if review and csv_row_count is None:
            raise ValueError("--review requires --csv-row-count")
        if csv_row_count is not None and not (executor or "").startswith("python:"):
            raise ValueError("--csv-row-count requires a local Python executor")
        if finalize is not None:
            if allow_paid_api or any(v is not None for v in (
                executor, resume_state, continuation, observation_timeout_s, ttl_seconds,
                job_name, deployment_suffix, api_stage, service_uri, deployment_revision, branch,
                persona_name, harvest_mode, handoff_nudge, max_handoff_nudges,
                handoff_nudge_settle_s, handoff_review_mode,
            )):
                raise ValueError("--finalize is offline and does not accept executor options")
        elif executor is None:
            raise ValueError("Use --executor to execute or resume a stage")
        hc_policy = _build_handoff_continuation(
            handoff_nudge, max_handoff_nudges, handoff_nudge_settle_s, handoff_review_mode
        )
        if resume_state is not None and executor not in {"kosmos", "edison-chat"}:
            raise ValueError("--resume-state requires --executor kosmos")
        built_exec = _build_cli_stage_executor(
            executor,
            allow_paid_api=allow_paid_api,
            observation_timeout_s=observation_timeout_s,
            job_name=job_name,
            deployment_suffix=deployment_suffix,
            api_stage=api_stage,
            service_uri=service_uri,
            deployment_revision=deployment_revision,
            branch=branch,
            persona_name=persona_name,
            harvest_mode=harvest_mode,
            upload_addendum=upload_addendum,
            ttl_seconds=ttl_seconds,
            resume_state=resume_state,
        ) if executor is not None else None
        if (
            executor in {"kosmos", "edison-chat"} and observation_timeout_s is None
            and resume_state is None and handoff_source is None
        ):
            raise ValueError(
                "Kosmos stages without --observation-timeout-s require --handoff-source"
            )
        record = run_pipeline_stage(
            package,
            stage_id,
            executor=built_exec,
            output_dir=output_dir,
            params=_pairs(list(param or []), "--param"),
            handoffs={k: Path(v) for k, v in _pairs(list(handoff or []), "--handoff").items()},
            extra_inputs={
                k: Path(v) for k, v in _pairs(list(runtime_input or []), "--input").items()
            },
            handoff_source_name=handoff_source,
            handoff_continuation=hc_policy,
            freeze_dir=freeze_dir,
            resume_state=resume_state,
            continuation=continuation,
            finalize_state=finalize,
            csv_row_count=csv_row_count,
            handoff_advisory=advisory,
        )
        if record.handoff_advisory and record.handoff_audit:
            for finding in record.handoff_audit.findings:
                if finding.status == Status.FAILED:
                    typer.echo(f"{finding.detail} {finding.next_action}", err=True)
        if review and record.log_dir:
            from kestrel.reports.protocol_review import write_review

            log_dir = Path(record.log_dir)
            try:
                write_review(log_dir / "review.html", stage_runs=[log_dir / "stage_run.json"])
            except (OSError, ValueError) as exc:
                typer.echo(f"Could not export stage review: {exc}", err=True)
        typer.echo(record.model_dump_json(indent=2))
        if record.status != "completed":
            raise typer.Exit(1)
    except (PipelineError, ValueError, RuntimeError, OSError) as exc:
        _pipeline_fail(exc)


@pipeline_app.command("run")
def pipeline_run(
    package: Annotated[Path, typer.Argument(help="Pipeline package directory.")],
    output_dir: Annotated[Path, typer.Option("--output-dir", help="Run output directory.")],
    default_executor: Annotated[
        str | None,
        typer.Option("--default-executor", help="Default executor ('python:...' or 'kosmos')."),
    ] = None,
    stage_executor: Annotated[
        list[str] | None,
        typer.Option("--stage-executor", help="STAGE_ID=EXECUTOR override. Repeatable."),
    ] = None,
    stage: Annotated[
        list[str] | None,
        typer.Option("--stage", help="Stage id subset (in manifest order). Repeatable."),
    ] = None,
    param: Annotated[
        list[str] | None, typer.Option("--param", help="NAME=VALUE. Repeatable.")
    ] = None,
    handoff: Annotated[
        list[str] | None,
        typer.Option("--handoff", help="Initial frozen STAGE_ID=DIR. Repeatable."),
    ] = None,
    runtime_input: Annotated[
        list[str] | None,
        typer.Option("--input", help="NAME=PATH runtime input file. Repeatable."),
    ] = None,
    handoff_source: Annotated[
        str | None,
        typer.Option("--handoff-source", help="JSON manifest filename produced by stages."),
    ] = None,
    freeze_dir: Annotated[
        Path | None, typer.Option("--freeze-dir", help="Handoff freeze root.")
    ] = None,
    allow_paid_api: Annotated[
        bool, typer.Option("--allow-paid-api", help="Authorize live paid Kosmos API calls.")
    ] = False,
    observation_timeout_s: Annotated[
        float | None,
        typer.Option(
            "--observation-timeout-s",
            help="Per-stage local polling timeout in seconds; does not stop Edison.",
        ),
    ] = None,
    max_batch_usd: Annotated[
        float | None,
        typer.Option(
            "--max-batch-usd",
            help=(
                "Stop launching additional stages when observed posted pipeline USD reaches "
                "this sum (not a charge limit)."
            ),
        ),
    ] = None,
    job_name: Annotated[
        str | None, typer.Option("--job-name", help="Custom Kosmos job name.")
    ] = None,
    deployment_suffix: Annotated[
        str | None, typer.Option("--deployment-suffix", help="Dev-branch deployment suffix.")
    ] = None,
    api_stage: Annotated[
        str | None, typer.Option("--api-stage", help="Edison API stage (dev, staging, prod).")
    ] = None,
    service_uri: Annotated[
        str | None, typer.Option("--service-uri", help="Custom Edison API base URL (no secrets).")
    ] = None,
    deployment_revision: Annotated[
        str | None, typer.Option("--deployment-revision", help="Deployed branch commit SHA.")
    ] = None,
    branch: Annotated[
        str | None, typer.Option("--branch", help="Deployed Kosmos git branch name.")
    ] = None,
    persona_name: Annotated[
        str | None,
        typer.Option("--persona-name", help="Custom Kosmos persona name for study isolation."),
    ] = None,
    harvest_mode: Annotated[
        str | None,
        typer.Option(
            "--harvest-mode",
            help=(
                "Kosmos harvest mode: 'full' (default) or 'slim' "
                "(skip trajectory bodies and non-required project entries)."
            ),
        ),
    ] = None,
    upload_addendum: Annotated[
        bool,
        typer.Option("--upload-addendum/--no-upload-addendum", help="Append Kosmos upload footer."),
    ] = True,
    handoff_nudge: Annotated[
        str | None,
        typer.Option(
            "--handoff-nudge",
            help=(
                "Opt-in same-session continuation message sent after the heuristic idle proxy "
                "when the required handoff is still missing or invalid."
            ),
        ),
    ] = None,
    max_handoff_nudges: Annotated[
        int | None,
        typer.Option(
            "--max-handoff-nudges",
            help="Finite positive maximum number of automatic handoff-gated nudges.",
        ),
    ] = None,
    handoff_nudge_settle_s: Annotated[
        float | None,
        typer.Option(
            "--handoff-nudge-settle-s",
            help="Unchanged conversation/worker settle window in seconds for the idle proxy.",
        ),
    ] = None,
    handoff_review_mode: Annotated[
        str | None,
        typer.Option(
            "--handoff-review-mode",
            help=(
                "Operator review escalation mode for handoff continuation: "
                "'none' (deterministic default), 'ambiguous', or 'always'."
            ),
        ),
    ] = None,
    no_follow_up: Annotated[
        bool, typer.Option(help="Send only the opening Kosmos message; still require the handoff.")
    ] = False,
) -> None:
    """Run pipeline stages in order, chaining verified handoffs across stages."""
    from kestrel.pipelines import PipelineError, run_pipeline

    try:
        hc_policy = None if no_follow_up else _build_handoff_continuation(
            handoff_nudge, max_handoff_nudges, handoff_nudge_settle_s, handoff_review_mode
        )
        common = dict(
            allow_paid_api=allow_paid_api,
            observation_timeout_s=observation_timeout_s,
            job_name=job_name,
            deployment_suffix=deployment_suffix,
            api_stage=api_stage,
            service_uri=service_uri,
            deployment_revision=deployment_revision,
            branch=branch,
            persona_name=persona_name,
            harvest_mode=harvest_mode,
            upload_addendum=upload_addendum,
        )
        built_default = (
            _build_cli_stage_executor(default_executor, **common)
            if default_executor is not None
            else None
        )
        built_map = {
            sid: _build_cli_stage_executor(spec, **common)
            for sid, spec in _pairs(list(stage_executor or []), "--stage-executor").items()
        }
        record = run_pipeline(
            package,
            output_dir=output_dir,
            executors=built_map,
            default_executor=built_default,
            stages=list(stage) if stage else None,
            params=_pairs(list(param or []), "--param"),
            extra_inputs={
                k: Path(v) for k, v in _pairs(list(runtime_input or []), "--input").items()
            },
            initial_handoffs={
                k: Path(v) for k, v in _pairs(list(handoff or []), "--handoff").items()
            },
            handoff_source_name=handoff_source,
            handoff_continuation=hc_policy,
            freeze_dir=freeze_dir,
            max_batch_usd=max_batch_usd,
            no_follow_up=no_follow_up,
        )
        typer.echo(record.model_dump_json(indent=2))
        if record.status != "completed":
            raise typer.Exit(1)
    except (PipelineError, ValueError, RuntimeError, OSError) as exc:
        _pipeline_fail(exc)


# ============================================================== synthetic fixtures


@synthetic_app.command("build")
def synthetic_build(
    spec: Annotated[Path, typer.Argument(help="Pinned synthetic specification YAML or JSON.")],
    generator: Annotated[
        str, typer.Option("--generator", help="Generator callable 'python:<module>:<fn>'.")
    ],
    checker: Annotated[
        str, typer.Option("--checker", help="Independent checker callable 'python:<module>:<fn>'.")
    ],
    out_dir: Annotated[Path, typer.Option(help="Output directory for build.json and candidates.")],
    seed: Annotated[int | None, typer.Option(help="Override specification seed.")] = None,
    allow_paid_api: Annotated[
        bool, typer.Option(help="Authorize live/paid model calls inside generator_fn.")
    ] = False,
    max_usd: Annotated[
        float | None, typer.Option(help="Required USD cap when --allow-paid-api is set.")
    ] = None,
    max_wall_s: Annotated[
        float | None, typer.Option(help="Required wall-time cap (s) when --allow-paid-api is set.")
    ] = None,
) -> None:
    """Run spec -> generator_fn -> checker_fn and write an audited build.json record."""
    from kestrel.synthetic import (
        PaidApiNotAuthorizedError,
        build_synthetic_fixtures,
    )

    try:
        record = build_synthetic_fixtures(
            spec,
            generator_ref=generator,
            checker_ref=checker,
            out_dir=out_dir,
            seed=seed,
            allow_paid_api=allow_paid_api,
            max_usd=max_usd,
            max_wall_s=max_wall_s,
        )
    except (ValueError, TypeError, ImportError, OSError, PaidApiNotAuthorizedError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        json.dumps(
            {
                "build": str((out_dir / "build.json").resolve()),
                "spec_sha256": record.spec_sha256,
                "counts": record.counts.model_dump(mode="json"),
                "budget": record.budget.model_dump(mode="json"),
            },
            indent=2,
        )
    )


@synthetic_app.command("lock")
def synthetic_lock(
    build: Annotated[Path, typer.Argument(help="Audited synthetic build.json path.")],
    out_recipe: Annotated[Path, typer.Option(help="Locked model-free recipe YAML to write.")],
    out_artifact: Annotated[
        Path, typer.Option(help="Locked EvaluationArtifact JSON to write (provenance: generated).")
    ],
    review_submission: Annotated[
        str | None,
        typer.Option(help="Optional confirmed expert review submission ID from kestrel review."),
    ] = None,
    runs_dir: Annotated[
        Path | None,
        typer.Option(help="Review store directory (required with --review-submission)."),
    ] = None,
    require_review: Annotated[
        bool,
        typer.Option(help="Lock only items explicitly accepted in --review-submission."),
    ] = False,
    license: Annotated[list[str] | None, typer.Option(help=_ALLOWLIST_HELP)] = None,
    recipe_id: Annotated[str | None, typer.Option(help="Optional recipe ID override.")] = None,
) -> None:
    """Lock surviving (and reviewed) synthetic fixtures into a replayable artifact."""
    from kestrel.synthetic import lock_synthetic_fixtures

    try:
        recipe, artifact = lock_synthetic_fixtures(
            build,
            out_recipe=out_recipe,
            out_artifact=out_artifact,
            review_submission=review_submission,
            runs_dir=runs_dir,
            require_review=require_review,
            license_allowlist=frozenset(license) if license else None,
            recipe_id=recipe_id,
        )
    except (ValueError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        json.dumps(
            {
                "recipe": str(out_recipe),
                "recipe_sha256": recipe.recipe_sha256(),
                "artifact": str(out_artifact),
                "artifact_id": artifact.artifact_id,
                "tasks": len(artifact.tasks),
                "review_status": artifact.review.status.value if artifact.review else None,
            },
            indent=2,
        )
    )


if __name__ == "__main__":  # pragma: no cover
    app()
