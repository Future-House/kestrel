"""Hugging Face Hub dataset source (optional extra ``fhkestrel[hf]``).

Design rules:

- Artifacts pin a dataset revision to a full commit SHA. Upstream Aviary packages call
  ``datasets.load_dataset`` without ``revision``; Kestrel never does.
- Kestrel does **not** use the ``datasets`` library: it downloads the exact data files of a
  pinned commit (``kestrel.recipes.hf_client``) and reads them with trusted code (stdlib for
  jsonl/json/csv, ``pyarrow`` for parquet). This removes any path to dataset loading scripts;
  remote code execution is never possible, and any ``trust_remote_code`` request is refused.
- Network access only happens through ``LiveHFClient`` when a caller constructs it explicitly;
  tests use ``RecordedHFClient``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from kestrel.datasets.pool import PoolItem, TaskPool
from kestrel.models import DataProvenance
from kestrel.recipes.hf_client import HFClient
from kestrel.recipes.models import COMMIT_SHA, RowFormat, UnpinnedSourceError
from kestrel.recipes.steps import read_rows

__all__ = ["UnpinnedSourceError", "load_hf_pool", "parse_hf_uri", "resolve_revision"]


def parse_hf_uri(uri: str) -> str:
    if not uri.startswith("hf:"):
        raise ValueError(f"Not a Hugging Face uri: {uri!r}")
    return uri.removeprefix("hf:")


def resolve_revision(client: HFClient, repo_id: str, revision: str = "main") -> str:
    """Resolve a branch/tag to the commit SHA it points to *now* (record the result)."""
    return client.info(repo_id, revision).sha


def load_hf_pool(
    repo_id: str,
    *,
    revision: str | None,
    path: str,
    fmt: RowFormat,
    to_item: Callable[[dict[str, Any], int], PoolItem | None],
    client: HFClient,
    cache_dir: str | Path = ".kestrel/cache",
    split: str = "train",
    config_name: str | None = None,
    limit: int | None = None,
    license: str | None = None,
    **kwargs: Any,
) -> TaskPool:
    """Map rows of one pinned data file to ``PoolItem``s.

    ``to_item`` encodes the source benchmark's grading semantics explicitly; it may return None
    to skip a row.
    """
    if kwargs.get("trust_remote_code"):
        raise ValueError("trust_remote_code is never enabled in Kestrel")
    if kwargs:
        raise TypeError(f"unexpected arguments: {sorted(kwargs)}")
    if not revision or not COMMIT_SHA.match(revision):
        raise UnpinnedSourceError(
            f"Refusing to load {repo_id} without a pinned 40-hex commit SHA (got {revision!r}); "
            "call resolve_revision first and record the result."
        )
    file = client.download(repo_id, revision, path, Path(cache_dir))
    rows = read_rows(file, fmt)
    if limit is not None:
        rows = rows[:limit]
    items = [it for i, row in enumerate(rows) if (it := to_item(row, i)) is not None]
    return TaskPool(
        pool_id=f"hf:{repo_id}:{config_name or 'default'}:{split}",
        version=revision,
        license=license,
        provenance=DataProvenance.PUBLIC_DATASET,
        items=items,
        path=f"hf:{repo_id}",
        revision=revision,
    )
