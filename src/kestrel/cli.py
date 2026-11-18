"""Kestrel command-line interface."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
import yaml

from kestrel import __version__

app = typer.Typer(
    help="Kestrel: construct, validate, and execute scientific agent evaluations.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _cli_load_env() -> None:
    """Load cwd/parent ``.env`` (skipped under pytest). Does not print values."""
    from kestrel.envfile import load_kestrel_env

    load_kestrel_env()


bench_app = typer.Typer(help="Kestrel Design Bench: run and report.", no_args_is_help=True)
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
runs_app = typer.Typer(help="Inspect run directories (read-only).", no_args_is_help=True)
app.add_typer(prereg_app, name="prereg")
app.add_typer(runs_app, name="runs")
recipe_app = typer.Typer(
    help="Recipes: replayable build descriptions (no agent, no model).", no_args_is_help=True
)
review_app = typer.Typer(
    help="Scientist review gate for recipe-built artifacts.", no_args_is_help=True
)
workspace_app = typer.Typer(
    help="Workspaces: where a scientist's suites, runs, and history live.", no_args_is_help=True
)
config_app = typer.Typer(help="User config (~/.kestrel/config.yaml).", no_args_is_help=True)
app.add_typer(workspace_app, name="workspace")
app.add_typer(config_app, name="config")
app.add_typer(recipe_app, name="recipe")
app.add_typer(review_app, name="review")

RUNS_DIR = ".kestrel/runs"
DEFAULT_WORKSPACE = Path.home() / "kestrel-workspace"


def _registry(
    llm_replay: Path | None,
    llm_model: str | None,
    builder: dict | None = None,
):
    """Default designers plus ``kestrel-builder``, which stays unavailable (recorded with a
    reason) unless a builder model is configured and ``--allow-paid-api`` is given."""
    from kestrel.builder import BuilderBudget, KestrelBuilderDesigner
    from kestrel.designers import ReplayLLMClient, default_registry
    from kestrel.designers.generic_llm import LiteLLMClient

    if llm_replay and llm_model:
        raise typer.BadParameter("Use either --llm-replay or --llm-model, not both.")
    client = (
        ReplayLLMClient(llm_replay)
        if llm_replay
        else (LiteLLMClient(llm_model) if llm_model else None)
    )
    reg = default_registry(client, live_llm=bool(llm_model))
    b = builder or {}
    hf = None
    if b.get("model"):
        if b.get("hf_fixture"):
            from kestrel.recipes.hf_client import RecordedHFClient

            hf = RecordedHFClient(b["hf_fixture"])
        else:  # constructing it makes no network call; requests happen only during design
            from kestrel.recipes.hf_client import LiveHFClient

            hf = LiveHFClient(max_bytes=b["budget"].max_bytes_sampled)
    reg["kestrel-builder"] = KestrelBuilderDesigner(
        model=b.get("model"),
        judge_model=b.get("judge_model"),
        aut_model=b.get("aut_model"),
        client=hf,
        budget=b.get("budget") or BuilderBudget(),
    )
    return reg


@app.command()
def version() -> None:
    """Print the Kestrel version."""
    typer.echo(__version__)


@app.command()
def serve(
    runs_dir: Path = Path(RUNS_DIR),
    host: str = "127.0.0.1",
    port: int = 8765,
    ui_dir: Path | None = None,
    workspace: Annotated[
        Path | None,
        typer.Option(
            help="Serve a workspace (suites, variants, history, events). Read-only unless "
            "--allow-writes. Refused inside a Kestrel git checkout."
        ),
    ] = None,
    allow_writes: Annotated[
        bool, typer.Option(help="Enable panel writes (needs --workspace; token + origin checks).")
    ] = False,
    chat: Annotated[
        str | None,
        typer.Option(
            help="Chat engine: 'replay' (recorded events, offline), 'ldp' (in-process LDP; "
            "live; needs --allow-chat and a budget confirmation in the UI), or 'pi' (optional "
            "adapter; never run against real Pi here)."
        ),
    ] = None,
    allow_chat: Annotated[
        bool,
        typer.Option(help="Permit LIVE chat (spends model tokens). Required for --chat ldp|pi."),
    ] = False,
) -> None:
    """Serve the local API and UI (needs the `api` extra). Loopback only; read-only by default."""
    from kestrel.api.__main__ import main

    argv = ["--runs-dir", str(runs_dir), "--host", host, "--port", str(port)]
    if ui_dir:
        argv += ["--ui-dir", str(ui_dir)]
    if workspace:
        argv += ["--workspace", str(workspace)]
    if allow_writes:
        argv += ["--allow-writes"]
    if chat:
        argv += ["--chat", chat]
    if allow_chat:
        argv += ["--allow-chat"]
    raise typer.Exit(main(argv))


# ============================================================== workspace / config


@workspace_app.command("init")
def workspace_init(
    directory: Annotated[Path, typer.Argument(help="New workspace directory.")] = DEFAULT_WORKSPACE,
    name: Annotated[str | None, typer.Option(help="Workspace name (default: dir name).")] = None,
) -> None:
    """Create a workspace (refused inside a Kestrel git checkout)."""
    from kestrel.api.workspace import WorkspaceError, init_workspace

    try:
        root = init_workspace(directory, name)
    except WorkspaceError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Workspace created: {root}")
    typer.echo(f"Next: kestrel workspace new-suite --from <suite> --workspace {root}")


@workspace_app.command("new-suite")
def workspace_new_suite(
    source: Annotated[Path, typer.Option("--from", help="Suite directory to copy.")],
    workspace: Annotated[Path, typer.Option(help="Workspace directory.")] = DEFAULT_WORKSPACE,
    name: Annotated[str | None, typer.Option(help="Directory name (default: suite_id).")] = None,
) -> None:
    """Copy a suite (e.g. a fixture suite) into the workspace; fixtures are copy-on-edit."""
    from kestrel.api.workspace import Workspace, WorkspaceError

    try:
        dest = Workspace(workspace).new_suite(source, name)
    except WorkspaceError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Copied suite -> {dest}")


@workspace_app.command("list")
def workspace_list(
    workspace: Annotated[Path, typer.Argument(help="Workspace directory.")] = DEFAULT_WORKSPACE,
) -> None:
    """List suites, cases, variant sets and runs in a workspace."""
    from kestrel.api.workspace import Workspace, WorkspaceError

    try:
        ws = Workspace(workspace)
    except WorkspaceError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"workspace {ws.manifest.name} ({ws.root})  runs: {ws.run_count()}")
    for d in ws.suite_dirs():
        o = ws.suite_overview(d)
        if o.error:
            typer.echo(f"  suite {o.suite_id}: ERROR {o.error}")
            continue
        typer.echo(f"  suite {o.suite_id}  v{o.version} [{o.provenance}]  cases: {len(o.cases)}")
        for c in o.cases:
            typer.echo(f"    case {c['case_id']:36s} {c['split']}")
        for v in o.variant_sets:
            typer.echo(f"    variants {v}")


@config_app.command("get")
def config_get(key: Annotated[str, typer.Argument(help="actor")]) -> None:
    """Print a config value (nothing if unset)."""
    from kestrel.api.config import ConfigError, get_value

    try:
        v = get_value(key)
    except ConfigError as exc:
        raise typer.BadParameter(str(exc)) from None
    if v is None:
        typer.echo(f"{key} is not set", err=True)
        raise typer.Exit(1)
    typer.echo(v)


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="actor")],
    value: Annotated[str, typer.Argument(help="e.g. expert:<handle>")],
) -> None:
    """Set a config value (actor: stamped on your approvals; never defaulted)."""
    from kestrel.api.config import ConfigError, set_value

    try:
        p = set_value(key, value)
    except ConfigError as exc:
        raise typer.BadParameter(str(exc)) from None
    typer.echo(f"{key} set in {p}")


# ============================================================== runs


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
    builder_model: Annotated[
        str | None, typer.Option(help="Generator model for kestrel-builder (LiteLLM id).")
    ] = None,
    judge_model: Annotated[
        str | None, typer.Option(help="Judge model in this study (must differ; recorded).")
    ] = None,
    aut_model: Annotated[
        str | None, typer.Option(help="Model of the agent under test (must differ; recorded).")
    ] = None,
    builder_max_steps: int = 30,
    builder_max_usd: float = 2.0,
    builder_max_tokens: int = 400_000,
    builder_max_wall_s: float = 900.0,
    builder_hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory for the builder (offline).")
    ] = None,
    max_usd: Annotated[
        float | None,
        typer.Option(
            "--max-usd",
            help="AUT provider-USD cap (not the builder budget). Default $5 on paid Edison/Kosmos.",
        ),
    ] = None,
    max_wall_s: Annotated[
        float | None,
        typer.Option("--max-wall-s", help="AUT wall-clock cap in seconds."),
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
    from kestrel.builder import BuilderBudget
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
        registry=_registry(
            llm_replay,
            llm_model,
            {
                "model": builder_model,
                "judge_model": judge_model,
                "aut_model": aut_model,
                "hf_fixture": builder_hf_fixture,
                "budget": BuilderBudget(
                    max_steps=builder_max_steps,
                    max_usd=builder_max_usd,
                    max_tokens=builder_max_tokens,
                    max_wall_s=builder_max_wall_s,
                ),
            },
        ),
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
    artifact: Annotated[Path, typer.Option(help="Evaluation artifact JSON.")],
    agent: Annotated[
        str, typer.Option(help="'toy', 'edison', 'kosmos', or 'python:<module>:<factory>'.")
    ] = "toy",
    mutation: Annotated[str | None, typer.Option(help="Apply a mutation before running.")] = None,
    variant_file: Annotated[Path | None, typer.Option(help="Variant set YAML.")] = None,
    variant: Annotated[str | None, typer.Option(help="Variant id from --variant-file.")] = None,
    out: Annotated[Path | None, typer.Option(help="Write AgentRunResult JSON here.")] = None,
    allow_paid_api: Annotated[
        bool, typer.Option("--allow-paid-api", help="Permit live Edison/platform calls.")
    ] = False,
    max_usd: Annotated[
        float | None,
        typer.Option(
            "--max-usd",
            help=(
                "AUT provider-USD cap (Kosmos/Edison). Default $5 on paid runs, or "
                "KESTREL_AUT_MAX_USD. Not an invoice cap; usage may lag until the job ends."
            ),
        ),
    ] = None,
    max_wall_s: Annotated[
        float | None,
        typer.Option(
            "--max-wall-s",
            help="AUT wall-clock cap in seconds (backup when usage stays zero mid-run).",
        ),
    ] = None,
    stop_if_usage_unposted: Annotated[
        bool,
        typer.Option(
            "--stop-if-usage-unposted",
            help=(
                "Treat still-zero provider usage after min runtime as over the USD cap "
                "(unknown is not under-budget)."
            ),
        ),
    ] = False,
) -> None:
    """Execute an evaluation artifact against an agent (optionally a variant) and grade it."""
    from kestrel.execution import run_artifact
    from kestrel.models.validate import validate_artifact_file
    from kestrel.mutations import resolve_agent, resolve_mutation
    from kestrel.recipes.verifier import review_gate
    from kestrel.usage.watch import budget_from_caps
    from kestrel.variants import apply_variant, load_variant_set

    art, errors = validate_artifact_file(artifact)
    if art is None or errors:
        typer.echo(f"Invalid artifact: {errors}")
        raise typer.Exit(1)
    gate_ok, why = review_gate(art)
    if not gate_ok:
        typer.echo(f"Refusing to run: {why}. See `kestrel review show {artifact}`.", err=True)
        raise typer.Exit(1)
    agent_kw: dict = {}
    if agent in {"edison", "kosmos", "edison-chat"}:
        if max_usd is not None:
            agent_kw["usd_cap"] = max_usd
        if max_wall_s is not None:
            agent_kw["timeout_s"] = max_wall_s
        if stop_if_usage_unposted:
            agent_kw["cancel_while_usage_unposted"] = True
    a = resolve_agent(agent, allow_paid=allow_paid_api, **agent_kw)
    if mutation:
        a = resolve_mutation(mutation).apply(a)
    if variant:
        if variant_file is None:
            raise typer.BadParameter("--variant needs --variant-file")
        a = apply_variant(a, load_variant_set(variant_file, require_logged=False).by_id()[variant])
    res = run_artifact(
        art,
        a,
        budget=budget_from_caps(max_usd=max_usd, max_wall_s=max_wall_s),
    )
    for r in res.results:
        typer.echo(f"  {r.task_id}  {r.status:24s} score={r.score}")
    typer.echo(f"agent={res.agent_name} mean_score={res.mean_score()}")
    if out:
        out.write_text(res.model_dump_json(indent=2))


@app.command("schema")
def schema(
    kind: Annotated[
        str,
        typer.Argument(
            help="artifact | request | run | agent-runs-manifest | variant-set | profile | "
            "prereg | recipe | agent-spec | chat-events | api-events | usage"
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
    if kind == "usage":
        from kestrel.models.usage import UsageSnapshot

        models["usage"] = UsageSnapshot
    if kind in ("agent-spec", "chat-events", "api-events"):
        from kestrel.api.protocol import ApiEventsSchema, ChatProtocolSchema
        from kestrel.models import AgentSpec

        models.update(
            {
                "agent-spec": AgentSpec,
                "chat-events": ChatProtocolSchema,
                "api-events": ApiEventsSchema,
            }
        )
    if kind == "recipe":
        from kestrel.recipes import Recipe

        models["recipe"] = Recipe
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


def _hf_client(hf_fixture: Path | None, offline: bool):
    from kestrel.recipes.hf_client import LiveHFClient, RecordedHFClient

    if hf_fixture is not None:
        return RecordedHFClient(hf_fixture)
    if offline:
        return None
    return LiveHFClient()  # network: needs the `hf` extra; only reached without --offline


_ALLOWLIST_HELP = "Licenses that need no review (repeatable; default: DesignContext allowlist)."


@recipe_app.command("lock")
def recipe_lock(
    recipe: Annotated[Path, typer.Argument(help="Recipe YAML (kestrel.recipe/v1).")],
    out: Annotated[Path, typer.Option(help="Locked recipe to write.")],
    cache: Annotated[Path, typer.Option(help="Source cache directory.")] = Path(".kestrel/cache"),
    offline: Annotated[bool, typer.Option(help="Use only the cache; never the network.")] = False,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
) -> None:
    """Fill file/row sha256 from the pinned sources (existing hashes are verified, not replaced)."""
    from kestrel.recipes import dump_recipe, load_recipe, lock_recipe

    r = load_recipe(recipe)
    locked = lock_recipe(
        r, cache_dir=cache, client=_hf_client(hf_fixture, offline), offline=offline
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
        client=_hf_client(hf_fixture, offline),
        offline=offline,
        sandbox=select_sandbox(sandbox) if sandbox else None,
        recipe_uri=os.path.relpath(recipe.resolve(), out.parent.resolve()),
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


# ============================================================== review gate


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


@review_app.command("reject")
def review_reject(
    artifact: Annotated[Path, typer.Argument(help="Recipe-built artifact JSON.")],
    by: Annotated[str, typer.Option(help="Rejecting scientist, expert:<handle>.")],
    note: Annotated[str, typer.Option(help="Reason.")] = "",
) -> None:
    """Reject the artifact (recorded as a ManualIntervention)."""
    _review_decide(artifact, by, note, approve=False)


if __name__ == "__main__":  # pragma: no cover
    app()
