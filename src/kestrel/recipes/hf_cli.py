"""CLI subcommands for deterministic Hugging Face dataset discovery, card inspection,
and SHA-pinned row sampling (``kestrel hf ...``).

Backed by ``kestrel.recipes.hf_tools`` — the exact same functions ``BuilderSession`` calls —
so external coding-agent designers (``C3``) share identical discovery, risk-flagging,
and pin-enforcement semantics with Kestrel's built-in builder (``K``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from kestrel.designers.base import DEFAULT_LICENSE_ALLOWLIST
from kestrel.recipes.hf_tools import (
    DEFAULT_MAX_BYTES_SAMPLED,
    discover_datasets,
    read_dataset_card,
    sample_dataset_rows,
    search_datasets,
)
from kestrel.recipes.models import UnpinnedSourceError

app = typer.Typer(
    help="Deterministic Hugging Face dataset discovery, card inspection, and SHA-pinned sampling.",
    no_args_is_help=True,
)


def _hf_client(hf_fixture: Path | None, offline: bool = False):
    from kestrel.recipes.hf_client import LiveHFClient, RecordedHFClient

    if hf_fixture is not None:
        return RecordedHFClient(hf_fixture)
    if offline:
        return None
    return LiveHFClient()


@app.command("discover")
def hf_discover(
    request: Annotated[
        Path | None, typer.Option(help="Optional DesignRequest YAML/JSON to derive filters.")
    ] = None,
    domain: Annotated[
        list[str] | None, typer.Option("--domain", help="Hub domain tag (repeatable).")
    ] = None,
    task: Annotated[
        list[str] | None, typer.Option("--task", help="Hub task category (repeatable).")
    ] = None,
    keyword: Annotated[
        list[str] | None, typer.Option("--keyword", help="Ranking keyword (repeatable).")
    ] = None,
    limit: Annotated[int, typer.Option(help="Maximum shortlist size (<= 25).")] = 15,
    license_allow: Annotated[
        list[str] | None, typer.Option("--license", help="Allowed SPDX license (repeatable).")
    ] = None,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
) -> None:
    """Discover candidate datasets using structured filters, prefilters, and keyword ranking."""
    req = None
    if request is not None:
        from kestrel.benchmarks.suite import load_case

        req = load_case(request).designer_view()
    allow = frozenset(license_allow) if license_allow else DEFAULT_LICENSE_ALLOWLIST
    try:
        out = discover_datasets(
            _hf_client(hf_fixture),
            domain_tags=domain,
            task_categories=task,
            keywords=keyword,
            request=req,
            license_allowlist=allow,
            limit=limit,
        )
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps(out, indent=2, ensure_ascii=False))


@app.command("search")
def hf_search(
    query: Annotated[str, typer.Argument(help="Short keyword query (1-2 terms).")],
    limit: Annotated[int, typer.Option(help="Maximum results (<= 20).")] = 10,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
) -> None:
    """Search Hub datasets by keyword with per-word fallback ranking."""
    try:
        out = search_datasets(_hf_client(hf_fixture), query, limit=limit)
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps(out, indent=2, ensure_ascii=False))


@app.command("card")
def hf_card(
    repo_id: Annotated[str, typer.Argument(help="Dataset repo id, e.g. 'org/name'.")],
    revision: Annotated[str, typer.Option(help="Branch, tag, or commit SHA.")] = "main",
    max_bytes: Annotated[
        int, typer.Option(help="Byte budget used for oversize-file risk flags.")
    ] = DEFAULT_MAX_BYTES_SAMPLED,
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
) -> None:
    """Inspect a dataset card, resolved 40-hex commit SHA, license, risk flags, and files."""
    try:
        out = read_dataset_card(
            _hf_client(hf_fixture), repo_id, revision=revision, max_bytes=max_bytes
        )
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps(out, indent=2, ensure_ascii=False))


@app.command("sample")
def hf_sample(
    repo_id: Annotated[str, typer.Argument(help="Dataset repo id, e.g. 'org/name'.")],
    revision: Annotated[str, typer.Argument(help="Full 40-hex commit SHA (branches refused).")],
    path: Annotated[str, typer.Argument(help="Repo-relative data file (jsonl/json/csv/parquet).")],
    n: Annotated[int, typer.Option(help="Number of rows to display.")] = 5,
    cache: Annotated[Path, typer.Option(help="Source cache directory.")] = Path(".kestrel/cache"),
    max_bytes: Annotated[int, typer.Option(help="Maximum file size in bytes.")] = (
        DEFAULT_MAX_BYTES_SAMPLED
    ),
    offline: Annotated[bool, typer.Option(help="Read only from cache; never contact network.")] = (
        False
    ),
    hf_fixture: Annotated[
        Path | None, typer.Option(help="Recorded-HF directory instead of the Hub (offline).")
    ] = None,
) -> None:
    """Download/read a data file at a pinned 40-hex commit SHA and print sample rows."""
    try:
        payload, _ = sample_dataset_rows(
            _hf_client(hf_fixture, offline=offline),
            repo_id,
            revision,
            path,
            cache_dir=cache,
            n=n,
            max_bytes=max_bytes,
        )
    except (UnpinnedSourceError, ValueError, FileNotFoundError) as exc:
        typer.echo(f"REFUSED: {exc}", err=True)
        raise typer.Exit(1) from None
    except Exception as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
