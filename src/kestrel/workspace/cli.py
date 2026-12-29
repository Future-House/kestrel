"""``kestrel workspace``: open the local graphical workspace."""

from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Annotated

import typer

from kestrel.agent_session import refuse_in_agent_session
from kestrel.campaign.cli import DEFAULT, StoreOption


def workspace(
    store: StoreOption = DEFAULT,
    code: Annotated[
        Path | None, typer.Option(help="Project folder to show on the code map.")
    ] = None,
    port: Annotated[int, typer.Option(help="Port on this computer. 0 picks a free one.")] = 0,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the link in your browser.")
    ] = True,
) -> None:
    """Open the graphical workspace for campaigns, checks and code."""
    from kestrel.workspace.server import Server, Workspace

    try:
        # A person decides in the workspace, so an agent must not start one.
        refuse_in_agent_session("workspace")
        if code is not None and not code.is_dir():
            raise ValueError(f"{code} is not a folder.")
        served = Workspace(store, code)
        server = Server(served, port)
    except (OSError, ValueError, OverflowError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo(f"Workspace: {server.link}")
    typer.echo("Anyone with this link can start agents as you. Press Ctrl-C to stop serving; "
               "running tasks continue.")
    if open_browser:
        webbrowser.open(server.link)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        served.maps.close()
