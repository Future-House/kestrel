"""Locate bundled integration files without configuring or running a harness."""

from pathlib import Path

import typer


def pi_extension() -> None:
    """Print the bundled Pi extension path for explicit loading by Pi."""
    typer.echo((Path(__file__).parent / "verification" / "pi.ts").resolve())
