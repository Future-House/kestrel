"""Builder session: the tools, budget, and episode log behind ``BuilderEnv`` (no Aviary import).

The builder agent proposes; this deterministic code enforces:

- **Information boundary (invariant 1):** the session gets ``request.designer_view()`` (no
  adapter handle) and a ``DesignContext``; it has no access to agent runs or variants.
- **Budget in code:** max steps, USD, tokens, wall time, rows and bytes sampled. The check runs
  before every tool call; exceeding any limit ends the episode with a recorded reason. (An LLM
  call already in flight cannot be pre-empted: overshoot is bounded by one call, whose size is
  capped by ``max_tokens_per_call`` in the live agent.)
- **Pinned HF only:** ``hf_sample_rows`` and submitted recipes need 40-hex commit SHAs; cards
  and info may be read at a branch, and the resolved SHA is returned so the agent can pin it.
  Any tool call carrying ``trust_remote_code`` is refused and logged as a violation.
- **Sandboxed code:** ``run_python`` runs only through ``kestrel.sandbox`` (no network, inputs
  read-only); with no backend it reports a refusal and nothing executes.
- **Submission validates, never builds the artifact of record:** ``submit_recipe`` parses,
  pins, locks, and dry-replays + verifies the recipe and stores it. The artifact is produced
  afterwards by ``kestrel.recipes.replay`` from the stored recipe, outside the agent's control.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pydantic import Field

from kestrel.designers.base import DesignContext
from kestrel.models import DesignRequest, ReviewStatus
from kestrel.models.common import StrictModel, canonical_json
from kestrel.recipes.hf_client import HFClient, _cache_path
from kestrel.recipes.models import (
    COMMIT_SHA,
    Recipe,
    RecipeAuthor,
    UnpinnedSourceError,
    parse_recipe_yaml,
)

BUILDER_VERSION = "kestrel-builder/0.1.0"
PROMPT_ID = "kestrel-builder/system/v4"
MAX_RESULT_CHARS = 6000


def _tool_json(obj: dict[str, Any], limit: int = MAX_RESULT_CHARS) -> str:
    """Compact JSON that stays a valid document under the per-tool size cap.

    Live Hub shortlists with indent=1 exceeded the cap (invalid JSON after truncation).
    Shrink the shortlist rather than cutting bytes mid-document.
    """

    def dump(o: dict[str, Any]) -> str:
        return json.dumps(o, separators=(",", ":"), ensure_ascii=False)

    text = dump(obj)
    if len(text) <= limit:
        return text
    slim = dict(obj)
    short = list(slim.get("shortlist") or [])
    while short and len(dump({**slim, "shortlist": short, "truncated": True})) > limit:
        short.pop()
    slim["shortlist"] = short
    slim["truncated"] = True
    text = dump(slim)
    if len(text) <= limit:
        return text
    funnel = [{**st, "examples": []} for st in (slim.get("funnel") or [])]
    slim["funnel"] = funnel
    text = dump(slim)
    if len(text) <= limit:
        return text
    slim["shortlist"] = []
    return dump(slim)


class BuilderBudget(StrictModel):
    max_steps: int = Field(default=30, ge=1)
    max_usd: float = Field(default=2.0, ge=0)
    max_tokens: int = Field(default=400_000, ge=0)
    max_wall_s: float = Field(default=900.0, gt=0)
    max_rows_sampled: int = Field(default=200, ge=0)
    max_bytes_sampled: int = Field(default=100 * 1024 * 1024, ge=0)
    max_submissions: int = Field(default=3, ge=1)


class BudgetMeter(Protocol):
    def usd(self) -> float: ...

    def tokens(self) -> int: ...


class NullMeter:
    """For scripted (non-LLM) agents: nothing is spent."""

    def usd(self) -> float:
        return 0.0

    def tokens(self) -> int:
        return 0


class LMIMeter:  # pragma: no cover - only meaningful with live LLM calls
    """USD via ``lmi.cost_tracker.GLOBAL_COST_TRACKER`` (enabled here) and tokens via a cost
    tracker callback. The tracker is process-global: run one builder episode at a time."""

    def __init__(self) -> None:
        from lmi.cost_tracker import GLOBAL_COST_TRACKER, enable_cost_tracking

        enable_cost_tracking(True)
        self._tracker = GLOBAL_COST_TRACKER
        self._start = GLOBAL_COST_TRACKER.lifetime_cost_usd
        self._tokens = 0

        async def count(response: Any) -> None:
            usage = getattr(response, "usage", None)
            self._tokens += int(getattr(usage, "total_tokens", 0) or 0)

        GLOBAL_COST_TRACKER.add_callback(count)

    def usd(self) -> float:
        return self._tracker.lifetime_cost_usd - self._start

    def tokens(self) -> int:
        return self._tokens


class ToolCallLog(StrictModel):
    step: int
    tool: str
    args_sha256: str
    args_preview: str
    ok: bool
    result_preview: str
    error: str | None = None


@dataclass
class BuilderLog:
    tool_calls: list[ToolCallLog] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    submissions: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str | None = None


def _preview(x: Any, n: int = 300) -> str:
    s = x if isinstance(x, str) else canonical_json(x)
    return s if len(s) <= n else s[:n] + "…"


def _mentions_remote_code(args: Any) -> bool:
    return "trust_remote_code" in canonical_json(args)


def _safe_name(repo_id: str, path: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", f"{repo_id}__{path}")


class BuilderSession:
    """Holds one episode's state. Tool methods return strings (shown to the agent)."""

    TOOL_NAMES = (
        "hf_discover",
        "hf_search",
        "hf_read_card",
        "hf_sample_rows",
        "run_python",
        "submit_recipe",
        "report_no_suitable_data",
    )

    def __init__(
        self,
        request: DesignRequest,
        ctx: DesignContext,
        *,
        client: HFClient,
        sandbox,
        work_dir: Path,
        budget: BuilderBudget | None = None,
        meter: BudgetMeter | None = None,
        generator_model: str | None = None,
        task_brief: str | None = None,
        clock=time.monotonic,
    ):
        if request.agent_spec is not None and request.agent_spec.adapter is not None:
            raise ValueError("BuilderSession needs request.designer_view() (invariant 1)")
        self.request = request
        self.ctx = ctx
        self.client = client
        self.sandbox = sandbox
        self.work_dir = Path(work_dir)
        self.cache_dir = self.work_dir / "cache"
        self.budget = budget or BuilderBudget()
        self.meter = meter or NullMeter()
        self.generator_model = generator_model
        self.task_brief = task_brief
        self.clock = clock
        self.t0 = clock()
        self.steps = 0
        self.rows_sampled = 0
        self.bytes_sampled = 0
        self.inputs: dict[str, Path] = {}
        self.accepted: Recipe | None = None
        self.log = BuilderLog()

    # ------------------------------------------------------------ budget + dispatch

    @property
    def done(self) -> bool:
        return self.accepted is not None or self.log.stop_reason is not None

    def budget_exceeded(self) -> str | None:
        b = self.budget
        if self.steps >= b.max_steps:
            return f"budget: max_steps {b.max_steps} reached"
        if self.clock() - self.t0 > b.max_wall_s:
            return f"budget: wall time > {b.max_wall_s}s"
        if self.meter.usd() >= b.max_usd:
            return f"budget: cost {self.meter.usd():.4f} USD >= {b.max_usd}"
        if self.meter.tokens() > b.max_tokens:
            return f"budget: {self.meter.tokens()} tokens > {b.max_tokens}"
        if len(self.log.submissions) >= b.max_submissions and self.accepted is None:
            return f"budget: {b.max_submissions} submissions without an accepted recipe"
        return None

    def call(self, tool: str, args: dict[str, Any]) -> str:
        """The only entry point the environment uses. Never raises for agent mistakes."""
        if self.done:
            return f"Episode is over ({self.log.stop_reason or 'recipe accepted'})."
        if reason := self.budget_exceeded():
            self.log.stop_reason = reason
            return f"STOPPED: {reason}"
        self.steps += 1
        args = dict(args or {})
        entry = dict(
            step=self.steps,
            tool=tool,
            args_sha256="sha256:" + hashlib.sha256(canonical_json(args).encode()).hexdigest(),
            args_preview=_preview(args),
        )
        if _mentions_remote_code(args):
            msg = "REFUSED: trust_remote_code is never enabled; Kestrel reads pinned data files."
            self.log.violations.append(f"step {self.steps}: {tool} requested trust_remote_code")
            self.log.tool_calls.append(ToolCallLog(**entry, ok=False, result_preview=msg))
            return msg
        fn = getattr(self, tool, None) if tool in self.TOOL_NAMES else None
        if fn is None:
            msg = f"ERROR: unknown tool {tool!r}; tools: {list(self.TOOL_NAMES)}"
            self.log.tool_calls.append(ToolCallLog(**entry, ok=False, result_preview=msg))
            return msg
        try:
            out = fn(**args)
            ok, err = not out.startswith(("ERROR", "REFUSED", "REJECTED")), None
        except TypeError as exc:
            out, ok, err = f"ERROR: bad arguments for {tool}: {exc}", False, str(exc)
        except Exception as exc:  # agent-facing tool errors are data, not crashes
            out, ok, err = f"ERROR: {type(exc).__name__}: {exc}", False, str(exc)
        if len(out) > MAX_RESULT_CHARS:
            out = out[:MAX_RESULT_CHARS] + "\n…[truncated]"
        self.log.tool_calls.append(
            ToolCallLog(**entry, ok=ok, result_preview=_preview(out), error=err)
        )
        return out

    def stop(self, reason: str) -> None:
        if self.log.stop_reason is None and self.accepted is None:
            self.log.stop_reason = reason

    # ------------------------------------------------------------ tools

    def hf_discover(
        self,
        domain_tags: list[str] | None = None,
        task_categories: list[str] | None = None,
        keywords: list[str] | None = None,
        limit: int = 15,
    ) -> str:
        """Find candidate datasets with structured Hub filters, then deterministic prefilters
        (license on the allowlist, readable format, size, not gated/test noise) and ranking by
        the keywords. Start here; it is more reliable than hf_search. Returns the shortlist and
        how many candidates each filter stage removed. With no arguments it uses a plan derived
        from the request. Hub tags are author-supplied, so a missing dataset is not proof that
        none exists; retry with other tags or use hf_search with a name fragment.

        Args:
            domain_tags: Hub subject tags, e.g. ['genomics', 'biology', 'biomedical'].
            task_categories: Hub task categories, e.g. ['token-classification',
                'text-classification', 'question-answering'].
            keywords: Words to rank by (matched on whole words in name, tags, description).
            limit: Shortlist size (<= 25).
        """
        from kestrel.recipes.hf_tools import discover_datasets

        if getattr(self.client, "list_candidates", None) is None:
            return "ERROR: this HF client cannot list candidates; use hf_search"
        out = discover_datasets(
            self.client,
            domain_tags=domain_tags,
            task_categories=task_categories,
            keywords=keywords,
            request=self.request,
            license_allowlist=self.ctx.license_allowlist,
            limit=limit,
        )
        return _tool_json(out)

    def default_keywords(self) -> list[str]:
        """Request-derived ranking words: area, capability ids/tags/descriptions and intent."""
        from kestrel.recipes.hf_tools import request_keywords

        return request_keywords(self.request)

    def hf_search(self, query: str, limit: int = 10) -> str:
        """Search Hugging Face Hub datasets by keyword. The Hub matches keywords against
        repository names and tags, so use 1-2 short keywords (e.g. 'geo', 'pubmedqa',
        'cell type'). A multi-word query that matches nothing is retried word by word and the
        results are ranked by how many words they match.

        Args:
            query: Short keyword query.
            limit: Maximum number of results (<= 20).
        """
        from kestrel.recipes.hf_tools import search_datasets

        return json.dumps(search_datasets(self.client, query, limit=limit), indent=1)

    def report_no_suitable_data(self, reason: str) -> str:
        """End the episode honestly when, after searching, no real openly licensed dataset
        supports the request. Prefer submit_recipe with known_gaps if part of the request can be
        built from real data. Never fabricate labels.

        Args:
            reason: What you searched, what you found, and why it does not fit.
        """
        self.log.stop_reason = "gave_up: " + reason.strip()[:1000]
        return "Recorded. The episode is over; nothing will be built."

    def hf_read_card(self, repo_id: str, revision: str = "main") -> str:
        """Read a dataset's card, license, resolved commit SHA, and file list.

        Args:
            repo_id: Dataset repository id, e.g. 'org/name'.
            revision: Branch, tag, or commit SHA; the resolved SHA is returned (pin it).
        """
        from kestrel.recipes.hf_tools import format_card_text, read_dataset_card

        data = read_dataset_card(
            self.client,
            repo_id,
            revision=revision,
            max_bytes=self.budget.max_bytes_sampled,
        )
        return format_card_text(data)

    def hf_sample_rows(self, repo_id: str, revision: str, path: str, n: int = 5) -> str:
        """Download one data file at a pinned commit and show its first rows.

        Args:
            repo_id: Dataset repository id.
            revision: Full 40-character commit SHA (branches are refused).
            path: File path in the repository (jsonl, json, csv, or parquet).
            n: Number of rows to show (counts against the row budget).
        """
        from kestrel.recipes.hf_tools import format_of, sample_dataset_rows

        if not COMMIT_SHA.match(revision or ""):
            return f"REFUSED: revision {revision!r} is not a 40-hex commit SHA; read the card first"
        if format_of(path) is None:
            return f"ERROR: unsupported file type {path!r} (jsonl, json, csv, parquet)"
        n = max(0, int(n))
        if self.rows_sampled + n > self.budget.max_rows_sampled:
            return f"REFUSED: row budget ({self.budget.max_rows_sampled}) would be exceeded"
        payload, file = sample_dataset_rows(
            self.client,
            repo_id,
            revision,
            path,
            cache_dir=self.cache_dir,
            n=n,
            max_bytes=self.budget.max_bytes_sampled,
            downloader=self._download,
        )
        self.rows_sampled += n
        name = _safe_name(repo_id, path)
        self.inputs[name] = file
        return json.dumps(
            {
                "total_rows": payload["total_rows"],
                "columns": payload["columns"],
                "sandbox_input_name": name,
                "rows": payload["rows"],
            },
            indent=1,
            default=str,
        )

    def run_python(self, code: str) -> str:
        """Run Python in an isolated sandbox for quick checks (no network, stdlib only: no pandas,
        no pyarrow, so parquet files cannot be read here; use hf_sample_rows to look at data).
        There are no INPUT_DIR/OUTPUT_DIR variables: at the top of your code use
        ``import sys; INPUT_DIR, OUTPUT_DIR = sys.argv[1], sys.argv[2]``. Files you sampled are
        in INPUT_DIR/<sandbox_input_name>; you may write files into OUTPUT_DIR. You usually do
        not need this tool: declarative filter steps in the recipe are enough.

        Args:
            code: Python source code.
        """
        from kestrel.sandbox import SandboxJob, SandboxUnavailable

        out_dir = self.work_dir / "python_out" / f"step{self.steps}"
        try:
            res = self.sandbox.run(SandboxJob(code=code, inputs=dict(self.inputs)), out_dir)
        except SandboxUnavailable as exc:
            return f"REFUSED: {exc}"
        return json.dumps(
            {
                "ok": res.ok,
                "backend": res.backend,
                "returncode": res.returncode,
                "killed": res.killed_reason,
                "violations": res.violations,
                "stdout": res.stdout[-3000:],
                "stderr": res.stderr[-1500:],
                "outputs": sorted(res.output_files),
            },
            indent=1,
        )

    def submit_recipe(self, recipe_yaml: str) -> str:
        """Submit a kestrel.recipe/v1 YAML. It is validated (schema, pinned sources, hashes,
        dry replay, deterministic verifier). An accepted recipe ends the episode; the evaluation
        artifact is then rebuilt from it by replay.

        Args:
            recipe_yaml: The full recipe as YAML text.
        """
        from kestrel.recipes.replay import lock_recipe
        from kestrel.recipes.steps import RecipeError
        from kestrel.recipes.verifier import replay_and_verify
        from kestrel.sandbox import SandboxUnavailable

        sub: dict[str, Any] = {"step": self.steps}
        self.log.submissions.append(sub)
        try:
            recipe = Recipe.model_validate(parse_recipe_yaml(recipe_yaml))
        except Exception as exc:
            sub["result"] = "invalid"
            return f"REJECTED: invalid recipe: {exc}"
        if recipe.case_id != self.request.case_id:
            sub["result"] = "invalid"
            return f"REJECTED: case_id must be {self.request.case_id!r}"
        recipe = recipe.model_copy(
            update={
                "author": RecipeAuthor(
                    kind="builder_agent",
                    name=BUILDER_VERSION,
                    models=[self.generator_model] if self.generator_model else [],
                )
            }
        )
        try:
            for s in recipe.sources:
                s.check_pinned()
            locked = lock_recipe(
                recipe, cache_dir=self.cache_dir, client=_BudgetedClient(self), offline=False
            )
            res = replay_and_verify(
                locked,
                license_allowlist=self.ctx.license_allowlist,
                cache_dir=self.cache_dir,
                offline=True,
                sandbox=self.sandbox,
            )
        except (
            UnpinnedSourceError,
            RecipeError,
            SandboxUnavailable,
            FileNotFoundError,
            ValueError,
        ) as exc:
            sub["result"] = f"rejected: {type(exc).__name__}"
            return f"REJECTED: {type(exc).__name__}: {exc}"
        rv = res.artifact.review
        sub.update(
            recipe_sha256=locked.recipe_sha256(),
            status=str(rv.status),
            failed_checks=rv.failed_checks,
            open_items=rv.open_items,
            tasks=len(res.artifact.tasks),
        )
        if rv.status == ReviewStatus.REJECTED:
            sub["result"] = "rejected: verifier"
            return "REJECTED by verifier:\n- " + "\n- ".join(rv.failed_checks)
        sub["result"] = "accepted"
        self.accepted = locked
        msg = f"ACCEPTED: {len(res.artifact.tasks)} tasks; review status {rv.status}."
        if rv.open_items:
            msg += " Needs scientist review:\n- " + "\n- ".join(rv.open_items)
        return msg

    # ------------------------------------------------------------ helpers

    def _download(self, repo_id: str, revision: str, path: str) -> Path:
        cached = _cache_path(self.cache_dir, repo_id, revision, path)
        if cached.exists():
            return cached
        info = self.client.info(repo_id, revision)
        size = next((f.size for f in info.files if f.path == path), None)
        if size is None:
            raise FileNotFoundError(f"{path} not listed (or size unknown) in {repo_id}@{revision}")
        if self.bytes_sampled + size > self.budget.max_bytes_sampled:
            raise ValueError(
                f"byte budget: {path} ({size} B) would exceed {self.budget.max_bytes_sampled} B"
            )
        p = self.client.download(repo_id, revision, path, self.cache_dir)
        self.bytes_sampled += p.stat().st_size
        return p

    def summary(self) -> dict[str, Any]:
        return {
            "steps": self.steps,
            "stop_reason": self.log.stop_reason,
            "accepted": self.accepted is not None,
            "accepted_recipe_sha256": self.accepted.recipe_sha256() if self.accepted else None,
            "rows_sampled": self.rows_sampled,
            "bytes_sampled": self.bytes_sampled,
            "cost_usd": round(self.meter.usd(), 6),
            "tokens": self.meter.tokens(),
            "violations": list(self.log.violations),
            "hosts_contacted": sorted(set(getattr(self.client, "hosts_contacted", []) or [])),
            "submissions": list(self.log.submissions),
            "tool_calls": [t.model_dump() for t in self.log.tool_calls],
            "budget": self.budget.model_dump(),
        }


class _BudgetedClient:
    """HFClient wrapper used when locking a submitted recipe: downloads count against budget."""

    def __init__(self, session: BuilderSession):
        self.s = session
        self.name = f"budgeted:{session.client.name}"

    def download(self, repo_id: str, revision: str, path: str, dest_dir: Path) -> Path:
        return self.s._download(repo_id, revision, path)

    def __getattr__(self, item: str):
        return getattr(self.s.client, item)


RECIPE_GUIDE = """Recipe format (YAML, schema kestrel.recipe/v1). Submit it with submit_recipe.
Prefer purely declarative recipes (filter steps + map + grader). A `python` step is only for
transformations that filters cannot express; avoid it otherwise.
Worked example (placeholders in <>); every key shown is the exact spelling to use:

schema_version: kestrel.recipe/v1
recipe_id: my-recipe-v1
case_id: <the case_id of the request>
title: <short title>
author: {kind: builder_agent, name: kestrel-builder}
sources:
  - source_id: src
    kind: hf
    repo_id: <owner/name>
    revision: <40-hex commit SHA returned by hf_read_card (resolved_sha)>
    config: <config name>
    split: <split>
    files: [<path of the data file>]
    format: parquet            # jsonl | json | csv | parquet
    license: <license from the card>
    citation: <citation>
    provenance: public_dataset
    original_grading:
      kind: exact_match
      description: <how the source benchmark grades answers>
builds:
  - source: src
    steps:                     # each step needs `op:` (filter | perturb | python)
      - op: filter
        reason: <why>
        where: [{field: label, in: [yes, no, maybe]}, {field: question, not_empty: true}]
    map:
      id_field: <unique id column>
      prompt: "<instruction>\\n\\nQuestion: {question}"   # {field.path} placeholders
      context: {abstract_passages: "{context.contexts}"}  # name -> template string
      options: [yes, no, maybe]          # or options_field: <column>
      reference_field: <answer column>   # the answer; never put it in prompt or context
      family: <task family name>
      construct_kind: reasoning
      construct_ids: [c1]
      tags: [<tag>]
    grader: {kind: exact_match, preserves_source_semantics: true}
selection: {seed: 0, size: 200, stratify_by: <answer column>}   # TOP LEVEL, not inside builds
constructs:
  - {id: c1, name: <name>, description: <text>, capability_ids: [<ids from the request>],
     construct_kind: reasoning}
known_gaps: ["<honest limitation>"]

Rules: real data only; pin commit SHAs; keep the source's original grading and say so
(preserves_source_semantics: true and grader == original_grading) unless you declare a change;
never put the answer or the dataset's long-form conclusion into the prompt or context; prefer
openly licensed data. Read the dataset card first; do not guess column names (hf_sample_rows
shows them, including nested fields like context.contexts)."""


def initial_prompt(session: BuilderSession) -> str:
    if session.task_brief is not None:
        return session.task_brief + (
            "\n\nUse hf_discover or hf_search, hf_read_card, and hf_sample_rows to inspect "
            "candidates. Submit YAML via submit_recipe or explain why no source fits via "
            "report_no_suitable_data."
        )
    req = session.request
    return (
        "You build an evaluation for a scientist's agent from real, openly licensed datasets "
        "on the Hugging Face Hub. Find a suitable dataset, inspect it, and submit a recipe.\n\n"
        f"Design request (JSON):\n{req.model_dump_json(indent=1, exclude_none=True)}\n\n"
        f"Licenses that need no review: {sorted(session.ctx.license_allowlist)}\n"
        f"Budget: {session.budget.model_dump_json()}\n\n"
        "Be efficient: start with hf_discover (structured filters + deterministic "
        "prefilters), read the card of the 2-3 most promising datasets (check card_flags for "
        "model-generated or weak labels), sample rows to confirm the columns, then submit. "
        "If you conclude that no real open dataset supports (part of) the request, say so: "
        "submit a recipe for the supported part with known_gaps, or call "
        "report_no_suitable_data. Never invent labels.\n\n"
        f"{RECIPE_GUIDE}\n"
    )


def aut_models(request: DesignRequest) -> set[str]:
    """Models the agent under test declares in its static spec (``model:<name>`` components)."""
    spec = request.agent_spec
    if spec is None:
        return set()
    return {c.id.removeprefix("model:") for c in spec.components if c.kind == "model"}
