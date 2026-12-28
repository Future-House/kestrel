"""Kestrel's research assurance command line."""

import typer
from typer.core import TyperGroup
from typer.main import get_command

from kestrel import __version__
from kestrel.campaign.cli import app as campaign_app
from kestrel.installation import init, status, uninstall
from kestrel.integrations.session_watch import watch_sessions
from kestrel.reports.trajectory_cli import findings_command, report_command
from kestrel.usage.cli import usage_command
from kestrel.verification.cli import app as verification_app
from kestrel.verification.cli import audit_command
from kestrel.verification.run import app as run_app
from kestrel.workspace.cli import workspace


class AssuranceCommands(TyperGroup):
    def get_command(self, ctx, cmd_name):
        command = super().get_command(ctx, cmd_name)
        if command is not None:
            return command
        # Existing command names remain callable; the default help and startup
        # do not depend on the evaluation and execution modules.
        from kestrel.evaluation_cli import app as evaluation_app

        return get_command(evaluation_app).get_command(ctx, cmd_name)


app = typer.Typer(
    cls=AssuranceCommands,
    help="Inspect research activity, verify scientific artifacts, and review the evidence.",
    no_args_is_help=True,
    add_completion=False,
)
app.command()(init)
app.command()(status)
app.command()(uninstall)
app.command("audit")(audit_command)
app.command("usage")(usage_command)
app.command("findings")(findings_command)
app.command("report")(report_command)
app.command("watch-sessions")(watch_sessions)
app.command()(workspace)
app.add_typer(run_app, name="run")
app.add_typer(campaign_app, name="campaign")
app.add_typer(verification_app, name="verify", hidden=True)


@app.callback()
def load_evaluation_environment(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand not in ctx.command.commands:
        from kestrel.envfile import load_kestrel_env

        load_kestrel_env()


@app.command()
def version() -> None:
    """Print the installed Kestrel version."""
    typer.echo(__version__)
