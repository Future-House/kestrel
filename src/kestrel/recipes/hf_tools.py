"""Shared deterministic Hugging Face dataset tools and recipe verification helpers.

Used by both ``BuilderSession`` (LDP/Aviary builder arm ``K``) and the ``kestrel hf`` /
``kestrel recipe check`` CLI commands (external coding-agent arm ``C3``) so both arms
exercise identical discovery, card-flagging, SHA-pinned sampling, and verifier logic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from kestrel.designers.base import DEFAULT_LICENSE_ALLOWLIST
from kestrel.models import DesignRequest, ReviewStatus
from kestrel.recipes import hf_discovery as hd
from kestrel.recipes.hf_client import HFClient, _cache_path
from kestrel.recipes.models import (
    COMMIT_SHA,
    Recipe,
    RowFormat,
    UnpinnedSourceError,
    dump_recipe,
    parse_recipe_yaml,
)
from kestrel.recipes.replay import artifact_task_digest, lock_recipe
from kestrel.recipes.steps import RecipeError, read_rows
from kestrel.recipes.verifier import replay_and_verify
from kestrel.sandbox import Sandbox, SandboxUnavailable

DEFAULT_MAX_BYTES_SAMPLED = 100 * 1024 * 1024


def format_of(path: str) -> RowFormat | None:
    for ext, fmt in (
        (".jsonl", RowFormat.JSONL),
        (".json", RowFormat.JSON),
        (".csv", RowFormat.CSV),
        (".parquet", RowFormat.PARQUET),
    ):
        if path.endswith(ext):
            return fmt
    return None


def request_keywords(request: DesignRequest) -> list[str]:
    """Request-derived ranking words: area, capability ids/tags/descriptions and intent."""
    parts = [request.area or "", request.domain or "", request.intent or ""]
    for c in request.required_capabilities:
        parts += [c.id, " ".join(c.tags), c.description]
    return hd.intent_terms(" ".join(p.replace("_", " ").replace("-", " ") for p in parts))


def discover_datasets(
    client: HFClient,
    *,
    domain_tags: Sequence[str] | None = None,
    task_categories: Sequence[str] | None = None,
    keywords: Sequence[str] | None = None,
    request: DesignRequest | None = None,
    license_allowlist: frozenset[str] | Sequence[str] = DEFAULT_LICENSE_ALLOWLIST,
    limit: int = 15,
) -> dict[str, Any]:
    """Run deterministic Hub discovery: structured filters, counted prefilters, keyword ranking."""
    lister = getattr(client, "list_candidates", None)
    if lister is None:
        raise ValueError("this HF client cannot list candidates; use hf search")
    if request is not None:
        d0, t0 = hd.suggest_plan(request.domain or "", request.area or "", request.intent or "")
        k0 = request_keywords(request)
    else:
        d0, t0, k0 = ["biology"], ["text-classification", "question-answering"], []
    domains = [x for x in (domain_tags or d0) if x][:4]
    tasks = [x for x in (task_categories or t0) if x][:4]
    terms = list(keywords if keywords is not None else k0)
    plan = hd.plan_filters(domains, tasks)
    cands: list[hd.Candidate] = []
    for filt in plan:
        cands += lister(filt, 1000)
    policy = hd.DiscoveryPolicy(license_allowlist=sorted(license_allowlist))
    kept, stages = hd.prefilter(cands, policy)
    top = hd.rank(kept, terms, top=min(max(1, int(limit)), 25))
    shortlist = [
        {
            "repo_id": c.repo_id,
            "license": c.license,
            "downloads": c.downloads,
            "size": c.size_categories,
            "tasks": c.task_categories,
            "formats": c.formats,
            "matched": hit,
            "description": c.description[:80],
        }
        for c, _score, hit in top
    ]
    return {
        "plan": {"filters": plan, "keywords": terms},
        "funnel": [st.model_dump() for st in stages],
        "ranked_candidates": len(top),
        "shortlist": shortlist,
        "next": "read the card of the 2-3 most promising datasets with hf card / hf_read_card "
        "(it flags model-generated labels, script-only repos, oversize files).",
    }


def search_datasets(
    client: HFClient, query: str, *, limit: int = 10
) -> dict[str, Any] | list[dict[str, Any]]:
    """Keyword search with per-word fallback and overlap ranking."""
    limit = min(max(1, int(limit)), 20)
    hits = client.search(query, limit=limit)
    note = None
    words = [w for w in re.split(r"[\s,;]+", query.strip().lower()) if len(w) > 2]
    if not hits and len(words) > 1:
        pool: dict[str, Any] = {}
        for w in dict.fromkeys(words[:6]):
            for h in client.search(w, limit=limit):
                pool.setdefault(h.repo_id, h)

        def score(h: Any) -> int:
            hay = " ".join([h.repo_id, " ".join(h.tags), h.description or ""]).lower()
            return sum(w in hay for w in words)

        hits = sorted(pool.values(), key=lambda h: (-score(h), h.repo_id))[:limit]
        note = f"no exact match for {query!r}; results are per-word matches ranked by overlap"
    out = [
        {**h.model_dump(), "tags": h.tags[:8], "description": (h.description or "")[:160]}
        for h in hits
    ]
    if note:
        return {"note": note, "results": out}
    return out


def read_dataset_card(
    client: HFClient,
    repo_id: str,
    *,
    revision: str = "main",
    max_bytes: int = DEFAULT_MAX_BYTES_SAMPLED,
    card_limit: int = 4000,
) -> dict[str, Any]:
    """Read dataset card, resolved 40-hex commit SHA, license, risk flags, and files."""
    info = client.info(repo_id, revision)
    card = client.card(repo_id, info.sha)
    files = [f.model_dump() for f in info.files][:200]
    file_notes = hd.file_flags([(f.path, f.size) for f in info.files], max_bytes)
    head: dict[str, Any] = {
        "repo_id": repo_id,
        "resolved_sha": info.sha,
        "license": info.license,
        "gated": info.gated,
        "card_flags": hd.card_flags(card),
        "file_notes": file_notes,
    }
    if any(n.startswith("script_only") for n in file_notes):
        conv = getattr(client, "convert_branch", lambda _r: None)(repo_id)
        if conv is not None:
            head["parquet_conversion"] = {
                "ref": conv.ref,
                "resolved_sha": conv.sha,
                "files": [f.model_dump() for f in conv.files][:60],
                "note": "Hub-generated parquet copy; sample/pin it with this SHA as the "
                "revision. Its own card has no license: use the license above (main branch).",
            }
    head["files"] = files
    head["card"] = card[:card_limit]
    return head


def format_card_text(data: dict[str, Any]) -> str:
    """Format ``read_dataset_card`` output in the compact text layout used by BuilderSession."""
    head = {k: v for k, v in data.items() if k != "card"}
    return json.dumps(head, indent=1) + "\n\n--- card ---\n" + str(data.get("card", ""))


def download_pinned_file(
    client: HFClient | None,
    repo_id: str,
    revision: str,
    path: str,
    *,
    cache_dir: Path,
    max_bytes: int = DEFAULT_MAX_BYTES_SAMPLED,
) -> Path:
    cached = _cache_path(cache_dir, repo_id, revision, path)
    if cached.exists():
        return cached
    if client is None:
        raise FileNotFoundError(
            f"{path} is not cached for {repo_id}@{revision} (offline mode)"
        )
    info = client.info(repo_id, revision)
    size = next((f.size for f in info.files if f.path == path), None)
    if size is None:
        raise FileNotFoundError(f"{path} not listed (or size unknown) in {repo_id}@{revision}")
    if size > max_bytes:
        raise ValueError(f"byte budget: {path} ({size} B) exceeds {max_bytes} B")
    return client.download(repo_id, revision, path, cache_dir)


def sample_dataset_rows(
    client: HFClient | None,
    repo_id: str,
    revision: str,
    path: str,
    *,
    cache_dir: Path,
    n: int = 5,
    max_bytes: int = DEFAULT_MAX_BYTES_SAMPLED,
    downloader: Callable[[str, str, str], Path] | None = None,
) -> tuple[dict[str, Any], Path]:
    """Sample ``n`` rows from one data file at a pinned 40-hex commit SHA."""
    if not COMMIT_SHA.match(revision or ""):
        raise UnpinnedSourceError(
            f"revision {revision!r} is not a 40-hex commit SHA; read the card first"
        )
    fmt = format_of(path)
    if fmt is None:
        raise ValueError(f"unsupported file type {path!r} (jsonl, json, csv, parquet)")
    n = max(0, int(n))
    if downloader is not None:
        file = downloader(repo_id, revision, path)
    else:
        file = download_pinned_file(
            client, repo_id, revision, path, cache_dir=cache_dir, max_bytes=max_bytes
        )
    rows = read_rows(file, fmt)
    payload = {
        "repo_id": repo_id,
        "revision": revision,
        "path": path,
        "total_rows": len(rows),
        "columns": sorted(rows[0]) if rows else [],
        "rows": rows[:n],
    }
    return payload, file


def check_recipe_yaml(
    recipe_yaml: str,
    *,
    cache_dir: Path,
    client: HFClient | None = None,
    offline: bool = False,
    license_allowlist: frozenset[str] | Sequence[str] = DEFAULT_LICENSE_ALLOWLIST,
    sandbox: Sandbox | None = None,
    expected_case_id: str | None = None,
    locked_out: Path | None = None,
) -> dict[str, Any]:
    """Validate, pin-check, lock, dry-replay, and verify a ``kestrel.recipe/v1`` YAML.

    Never writes approval decisions. Suitable for coding-agent self-checks before operator intake.
    """
    try:
        recipe = Recipe.model_validate(parse_recipe_yaml(recipe_yaml))
    except Exception as exc:
        return {
            "ok": False,
            "status": "invalid",
            "failed_checks": [f"schema: {exc}"],
            "open_items": [],
            "error": str(exc),
        }
    if expected_case_id is not None and recipe.case_id != expected_case_id:
        msg = f"case_id must be {expected_case_id!r}, got {recipe.case_id!r}"
        return {
            "ok": False,
            "status": "invalid",
            "recipe_id": recipe.recipe_id,
            "case_id": recipe.case_id,
            "failed_checks": [msg],
            "open_items": [],
            "error": msg,
        }
    try:
        for s in recipe.sources:
            s.check_pinned()
        locked = lock_recipe(recipe, cache_dir=cache_dir, client=client, offline=offline)
        if locked_out is not None:
            dump_recipe(locked, locked_out)
        res = replay_and_verify(
            locked,
            license_allowlist=frozenset(license_allowlist),
            cache_dir=cache_dir,
            client=client,
            offline=True,
            sandbox=sandbox,
        )
    except (
        UnpinnedSourceError,
        RecipeError,
        SandboxUnavailable,
        FileNotFoundError,
        ValueError,
    ) as exc:
        return {
            "ok": False,
            "status": "rejected",
            "recipe_id": recipe.recipe_id,
            "case_id": recipe.case_id,
            "failed_checks": [f"{type(exc).__name__}: {exc}"],
            "open_items": [],
            "error": str(exc),
        }

    rv = res.artifact.review
    assert rv is not None
    ok = rv.status != ReviewStatus.REJECTED
    return {
        "ok": ok,
        "status": rv.status.value,
        "recipe_id": locked.recipe_id,
        "case_id": locked.case_id,
        "recipe_sha256": locked.recipe_sha256(),
        "task_digest": artifact_task_digest(res.artifact),
        "task_count": len(res.artifact.tasks),
        "failed_checks": list(rv.failed_checks),
        "open_items": list(rv.open_items),
        "locked_path": str(locked_out) if locked_out is not None else None,
        "error": None,
    }
