"""``kestrel campaign``: run declared research tasks through agents and keep a durable record."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from kestrel.agent_session import refuse_in_agent_session
from kestrel.campaign.store import State, Store

app = typer.Typer(help="Run research tasks through agents, with durable state and limits.",
                  no_args_is_help=True)

StoreOption = Annotated[
    Path, typer.Option("--store", help="Campaign store, outside every agent workspace.")
]
DEFAULT = Path(".kestrel/campaigns")


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except (OSError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error


def _require(*values: str) -> None:
    if not all(value.strip() for value in values):
        raise ValueError("Every option needs a value.")


def _report(subject: str, state: str, reason: str | None) -> None:
    typer.echo(f"{subject}: {state}" + (f". {reason}" if reason else ""))


@app.command()
def create(
    plan: Annotated[Path, typer.Argument(help="Campaign plan in YAML or JSON.")],
    store: StoreOption = DEFAULT,
) -> None:
    """Record a plan. No agent starts."""
    from kestrel.campaign.plan import load_plan

    with _errors():
        loaded = load_plan(plan)
        Store(store).open(create=True).create(loaded)
    typer.echo(f"Created {loaded.id}.")


@app.command()
def run(campaign: str, store: StoreOption = DEFAULT) -> None:
    """Start each ready task once. Agents may spend money within the plan's limits."""
    from kestrel.campaign.acp import acp_agent
    from kestrel.campaign.controller import run_campaign

    with _errors():
        complete = asyncio.run(run_campaign(Store(store).open(), campaign, acp_agent, _report))
    if not complete:
        typer.echo("Some tasks have not succeeded. See kestrel campaign status.", err=True)
        raise typer.Exit(1)


@app.command()
def retry(
    task: str,
    resume: Annotated[bool, typer.Option(help="Continue the last attempt's session.")] = False,
    agent: Annotated[str | None, typer.Option(help="Use another agent from the plan.")] = None,
    message: Annotated[
        str | None, typer.Option(help="Tell the agent what to correct.")
    ] = None,
    set_aside: Annotated[
        bool, typer.Option(help="Move old outputs from the workspace into the store.")
    ] = False,
    store: StoreOption = DEFAULT,
) -> None:
    """Start a new attempt at a failed, cancelled or held task."""
    from kestrel.campaign.acp import acp_agent
    from kestrel.campaign.controller import run_task

    with _errors():
        opened = Store(store).open()
        opened.recover()
        result = asyncio.run(
            run_task(opened, task, acp_agent, retry=True, resume=resume, agent=agent,
                     message=message, set_aside=set_aside)
        )
    _report(*result)
    if result[1] != State.SUCCEEDED:
        raise typer.Exit(1)


@app.command()
def status(
    campaign: str,
    as_json: Annotated[bool, typer.Option("--json", help="Include attempts and events.")] = False,
    store: StoreOption = DEFAULT,
) -> None:
    """Show each task's state and the campaign's spending."""
    with _errors():
        opened = Store(store).open()
        opened.recover()
        view = opened.snapshot(campaign)
        if as_json:
            typer.echo(json.dumps({**view, "events": opened.events(campaign)}, indent=2))
            return
    limit = view["limits"]["max_usd"]
    typer.echo(f"{view['id']}: {view['objective']}" + (" (paused)" if view["paused"] else ""))
    typer.echo(
        f"Charged ${view['charged_usd']:.2f}" + (f" of ${limit:.2f}" if limit else "")
        + f". Attempts without a reported cost: {view['attempts_without_cost']}."
    )
    for item in view["investigations"]:
        if gone := item["abandoned"]:
            typer.echo(
                f"{item['id']} was abandoned by {gone['by']}. {gone['reason']} "
                f"Reopen when: {gone['reopen_when']}"
            )
    for task in view["tasks"]:
        last = task["attempts"][-1] if task["attempts"] else None
        _report(task["id"], task["status"], opened.explanation(last["id"]) if last else None)
        if last and last["checked"] and (report := last["checked"]["report_sha256"]):
            typer.echo(f"  Check report: {opened.artifact(report)}")
        if last and last["state"] in ("failed", "unknown"):
            typer.echo(f"  Agent log: {last['log']}")
        if last and last["state"] in ("starting", "running"):
            typer.echo(f"  {last['id']} runs in process group {last['process_group']}.")


@app.command()
def cancel(task: str, store: StoreOption = DEFAULT) -> None:
    """Stop a running task, or withdraw one that has not started."""
    with _errors():
        kind = Store(store).open().cancel(task)
    typer.echo("Asked the agent to stop." if kind == "cancel_requested" else f"Withdrew {task}.")


@app.command()
def pause(campaign: str, store: StoreOption = DEFAULT) -> None:
    """Stop new attempts. Running attempts continue."""
    with _errors():
        Store(store).open().pause(campaign, True)


@app.command()
def unpause(campaign: str, store: StoreOption = DEFAULT) -> None:
    """Allow new attempts again."""
    with _errors():
        Store(store).open().pause(campaign, False)


@app.command()
def resolve(
    attempt: str,
    outcome: Annotated[str, typer.Option(help="succeeded or failed.")],
    by: Annotated[str, typer.Option(help="Person who checked what the attempt did.")],
    reason: Annotated[str, typer.Option(help="What the check found.")],
    store: StoreOption = DEFAULT,
) -> None:
    """Settle an attempt whose outcome is unknown, after checking what it did."""
    with _errors():
        refuse_in_agent_session("campaign resolve")
        if outcome not in ("succeeded", "failed") or not by.strip() or not reason.strip():
            raise ValueError("Give an outcome of succeeded or failed, a person and a reason.")
        opened = Store(store).open()
        state = opened.finish(attempt, State(outcome), by=by, reason=reason)
        explanation = opened.explanation(attempt)
    _report(attempt, state, explanation)


@app.command()
def abandon(
    investigation: Annotated[str, typer.Argument(help="CAMPAIGN/INVESTIGATION")],
    by: Annotated[str, typer.Option(help="Person making the decision.")],
    reason: Annotated[str, typer.Option(help="Why the investigation stops.")],
    reopen_when: Annotated[str, typer.Option(help="What would justify reopening it.")],
    store: StoreOption = DEFAULT,
) -> None:
    """Stop new attempts in an investigation. Its record, results and costs stay."""
    with _errors():
        refuse_in_agent_session("campaign abandon")
        _require(by, reason, reopen_when)
        Store(store).open().abandon(investigation, by=by, reason=reason, reopen_when=reopen_when)
    typer.echo(f"Abandoned {investigation}.")


@app.command()
def reopen(
    investigation: Annotated[str, typer.Argument(help="CAMPAIGN/INVESTIGATION")],
    by: Annotated[str, typer.Option(help="Person making the decision.")],
    reason: Annotated[str, typer.Option(help="What changed.")],
    store: StoreOption = DEFAULT,
) -> None:
    """Allow attempts in an abandoned investigation again."""
    with _errors():
        refuse_in_agent_session("campaign reopen")
        _require(by, reason)
        Store(store).open().reopen(investigation, by=by, reason=reason)
    typer.echo(f"Reopened {investigation}.")
