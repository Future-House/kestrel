"""CLI steps for the brief-to-comparison workflow."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from kestrel.agent_session import refuse_in_agent_session
from kestrel.designers.comparison import Proposal, approve, freeze, propose
from kestrel.designers.comparison_addendum import Disposition, confirm_addendum
from kestrel.designers.comparison_discovery import (
    BudgetedChat,
    Discovery,
    FixtureSearch,
    LiveBudget,
    PublicSearch,
    discover,
)
from kestrel.designers.comparison_review import read_records, review_view
from kestrel.designers.generic_llm import ReplayLLMClient
from kestrel.models import ManualIntervention
from kestrel.reviews.models import digest, read_json

app = typer.Typer(
    help="Design and freeze a retrospective comparison from a brief.", no_args_is_help=True
)


@contextmanager
def _errors():
    try:
        yield
    except (ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"Design failed: {exc}", err=True)
        raise typer.Exit(1) from None


def _write(path: Path, model):
    with path.open("x", encoding="utf-8") as target:
        target.write(model.model_dump_json(indent=2) + "\n")


@contextmanager
def _live_client(out: Path, model: str, max_usd: float, max_wall_s: float):
    budget = LiveBudget(max_usd, max_wall_s)
    client = None
    try:
        with budget.deadline():
            client = BudgetedChat(model, budget)
            yield client
    finally:
        (out / "live-usage.json").write_text(
            json.dumps(
                {
                    "schema_version": "kestrel.comparison_usage/v1",
                    "model": model,
                    "usd_cap": max_usd,
                    "wall_cap_s": max_wall_s,
                    "wall_seconds": time.monotonic() - budget.started,
                    "estimated_and_reserved_usd": budget.estimated_usd,
                    "provider_billed_usd": None,
                    "calls": client.calls if client else [],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


def _write_proposal(out: Path, result: Proposal) -> None:
    _write(out / "proposal.json", result)
    choice = result.design.selected
    recommendation = (
        "no suitable source" if choice is None else result.design.assessments[choice].name
    )
    typer.echo(f"Recommendation: {recommendation}\n{result.design.rationale}")
    typer.echo(f"Review {out / 'proposal.json'} and {out / 'discovery.json'}.")
    typer.echo(f"Proposal digest: {result.sha256()}")


@app.command("propose")
def propose_command(
    brief: Annotated[Path, typer.Argument(help="Plain-text measurement brief.")],
    export_schema: Annotated[Path, typer.Option(help="JSON Schema for one export row.")],
    out: Annotated[Path, typer.Option(help="New directory for discovery and proposal records.")],
    max_publications: Annotated[int, typer.Option(min=1, max=24)] = 20,
    replay: Annotated[Path | None, typer.Option(help="Recorded prompt-SHA model replies.")] = None,
    search_fixture: Annotated[
        Path | None, typer.Option(help="Offline query-to-papers JSON.")
    ] = None,
    model: Annotated[
        str | None, typer.Option(help="Supported GPT-4.1, Claude Haiku 4.5, or Claude Sonnet ID.")
    ] = None,
    allow_public_search: bool = False,
    allow_paid_api: bool = False,
    max_usd: Annotated[float | None, typer.Option(help="Estimated model cost cap in USD.")] = None,
    max_wall_s: Annotated[float | None, typer.Option(help="Local deadline in seconds.")] = None,
) -> None:
    """Search public literature and propose a comparison, without opening export rows."""
    with _errors():
        offline = replay is not None and search_fixture is not None
        if offline:
            if (
                model
                or allow_public_search
                or allow_paid_api
                or max_usd is not None
                or max_wall_s is not None
            ):
                raise ValueError("use either offline fixtures or explicit live options")
        elif (
            replay is not None
            or search_fixture is not None
            or not model
            or not allow_public_search
            or not allow_paid_api
            or max_usd is None
            or max_wall_s is None
        ):
            raise ValueError(
                "provide both offline fixtures, or --model, --allow-public-search, "
                "--allow-paid-api, --max-usd and --max-wall-s"
            )
        question = brief.read_text(encoding="utf-8").strip()
        schema_bytes = export_schema.read_bytes()
        if not question or len(question.encode()) > 8192 or len(schema_bytes) > 65536:
            raise ValueError("need a nonempty brief up to 8 KiB and schema up to 64 KiB")
        schema = read_json(schema_bytes)
        if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
            raise ValueError("provide an object JSON Schema with top-level properties")
        out.mkdir()

        def run(client, search, mode):
            record = discover(question, schema, client, search, mode=mode)
            _write(out / "discovery.json", record)
            for paper in record.papers().values():
                typer.echo(f"  inspected {record.citation_url(paper.pmid)}: {paper.title}")
            return propose(record, client, max_publications)

        if offline:
            result = run(ReplayLLMClient(replay), FixtureSearch(search_fixture), "fixture")
        else:
            with _live_client(out, model, max_usd, max_wall_s) as client:
                result = run(client, PublicSearch(client.budget), "public")
        _write_proposal(out, result)


@app.command("repropose")
def repropose_command(
    discovery_file: Annotated[Path, typer.Argument(help="Existing discovery.json only.")],
    out: Annotated[Path, typer.Option(help="New directory for the independent proposal.")],
    max_publications: Annotated[int, typer.Option(min=1, max=24)] = 20,
    replay: Annotated[Path | None, typer.Option(help="Recorded prompt-SHA model replies.")] = None,
    model: Annotated[
        str | None, typer.Option(help="Supported GPT-4.1, Claude Haiku 4.5, or Claude Sonnet ID.")
    ] = None,
    allow_paid_api: bool = False,
    max_usd: float | None = None,
    max_wall_s: float | None = None,
) -> None:
    """Draft a proposal from fixed discovery evidence, without searching or seeing old proposals."""
    with _errors():
        if replay is None:
            if not model or not allow_paid_api or max_usd is None or max_wall_s is None:
                raise ValueError(
                    "live reproposal needs --model, --allow-paid-api, --max-usd and --max-wall-s"
                )
        elif model or allow_paid_api or max_usd is not None or max_wall_s is not None:
            raise ValueError("use either offline replay or explicit live options")
        record = Discovery.model_validate_json(discovery_file.read_bytes())
        out.mkdir()
        _write(out / "discovery.json", record)
        if replay is None:
            with _live_client(out, model, max_usd, max_wall_s) as client:
                result = propose(record, client, max_publications)
        else:
            result = propose(record, ReplayLLMClient(replay), max_publications)
        _write_proposal(out, result)


@app.command("review")
def review_command(design_directory: Path) -> None:
    """Print the validated read-only view of one selected comparison proposal."""
    with _errors():
        typer.echo(json.dumps(review_view(design_directory), indent=2))


@app.command("confirm-addendum")
def confirm_addendum_command(
    design_directory: Path,
    draft: Annotated[Path, typer.Argument(help="Lookup evidence draft JSON reviewed by you.")],
    out: Annotated[Path, typer.Option(help="New path for the separate confirmed addendum.")],
    expect: Annotated[str, typer.Option(help="Exact proposal digest this evidence refers to.")],
    by: Annotated[str, typer.Option(help="Confirming scientist, expert:<handle>.")],
    disposition: Annotated[Disposition, typer.Option(help="How the evidence affects the design.")],
    note: Annotated[str, typer.Option(help="Scientist's interpretation and rationale.")],
    relied_on: Annotated[
        list[int] | None, typer.Option(help="Repeatable 1-based lookup number.")
    ] = None,
) -> None:
    """Confirm the lookup record without approving or changing the design."""
    with _errors():
        if out.name.casefold() in {"proposal.json", "discovery.json", "approval.json"}:
            raise ValueError("choose a separate addendum path, not a reserved design filename")
        result = confirm_addendum(
            design_directory,
            draft,
            expected=expect,
            by=by,
            disposition=disposition,
            note=note,
            relied_on=relied_on or [],
        )
        _write(out, result)
        typer.echo(f"Confirmed addendum -> {out} ({digest(result.model_dump(mode='json'))})")


@app.command("approve")
def approve_command(
    design_directory: Path,
    expect: Annotated[str, typer.Option(help="Digest of the reviewed proposal.")],
    by: Annotated[str, typer.Option(help="Approving scientist, expert:<handle>.")],
    note: Annotated[str, typer.Option(help="Why the selected source and comparison rules fit.")],
    reuse_basis: Annotated[str, typer.Option(help="Authority to reuse both evidence and quotes.")],
) -> None:
    """Approve the source, rubric, and rules, without sampling or opening exports."""
    with _errors():
        refuse_in_agent_session("approve comparison design")
        record, proposal = read_records(design_directory)
        decision = approve(
            record, proposal, expected=expect, by=by, note=note, reuse_basis=reuse_basis
        )
        path = design_directory / "approval.json"
        _write(path, decision)
        typer.echo(f"Approval -> {path}")


@app.command("freeze")
def freeze_command(
    design_directory: Path,
    exports: Annotated[Path, typer.Option(help="Saved export rows in JSON or JSONL.")],
    out: Annotated[Path, typer.Option(help="New locked recipe path.")],
    jsonl: Annotated[bool, typer.Option(help="Read newline-delimited JSON objects.")] = False,
) -> None:
    """Join publication IDs, sample the overlap, and write a locked recipe offline."""
    import yaml

    with _errors():
        if out.exists():
            raise ValueError(f"{out} already exists")
        record, proposal = read_records(design_directory)
        decision = ManualIntervention.model_validate_json(
            (design_directory / "approval.json").read_bytes()
        )
        recipe = freeze(record, proposal, decision, exports, jsonl=jsonl)
        with out.open("x", encoding="utf-8") as target:
            yaml.safe_dump(recipe.canonical(), target, sort_keys=False, allow_unicode=True)
        typer.echo(f"Locked recipe -> {out} ({recipe.recipe_sha256()})")
        typer.echo(
            f"Selected {len(recipe.sources[0].rows)} of "
            f"{recipe.comparison['overlapping_publications']} overlapping publications."
        )
