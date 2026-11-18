# Agent-under-test usage measurement

Legend matches `docs/architecture.md`: **[built]**, **[planned]**, **[open]**. This document is
the source of truth for what the AUT usage layer actually does. It is **not** the builder
budget (`BuilderBudget` / `BudgetMeter` / `LMIMeter`), which meters the evaluation *designer*.

## AUT cost cap for scientists [built]

Paid **Kosmos** / **Edison** runs always have a provider-USD cap so a long-running AUT cannot
run open-ended. This is **not** the builder `eff.*` / `BuilderBudget` cap.

Set it (first match wins for the number; wall is separate):

1. `kestrel run-agent --agent kosmos --allow-paid-api --max-usd 5 --max-wall-s 720`
2. Suite `agent.kwargs.usd_cap` / `timeout_s` / `cancel_while_usage_unposted`
3. `KESTREL_AUT_MAX_USD` / `KESTREL_AUT_MAX_WALL_S` in `.env` (tests do not load `.env`)
4. Safety default **$5** on paid `resolve_agent("kosmos"|"edison")` if nothing else is set

When the cap trips, the AUT POSTs `cancel_task` on known **trajectory** ids and Kestrel
skips remaining local tasks (`not_run`). Aries **session** ids 404 on `get_task` / cancel.
Provider usage often stays **zero until the job finishes**, so a USD-only cap can overshoot;
use `--max-wall-s` and optionally `--stop-if-usage-unposted` (treat still-zero usage after
min runtime as over cap: unknown is not under-budget). Not an invoice.

## What works now [built, offline tests]

- Schema `kestrel.usage_snapshot/v1`: identifiers, provider/model, optional token fields
  (input, output, total, cached, reasoning), optional cost (amount, currency, kind,
  attribution scope), wall-clock start/end/elapsed, usage source, completeness,
  `includes_children`, `child_overlap`, `missing_fields`, per-model breakdowns.
- Unknown values are `null`. They are never stored as zero. Cached/reasoning tokens are
  recorded only when supplied separately and are not added into `total`.
- Parent and child/subagent counters are stored separately. They are added only when
  `child_overlap=disjoint` is explicit.
- Cost kinds `provider_observed`, `estimate`, and `invoice` stay distinct.
- `AgentRunResult` (no schema bump of `kestrel.bench_run/v3`) gained optional `usage`,
  `usage_events`, `status` (`complete` / `incomplete` / `error`), and `incomplete_reason`.
  Existing agent-run JSON without those fields still loads (`status` defaults to `complete`,
  `usage` to `null`).
- `run_artifact` always records a client wall-clock snapshot. An optional
  `UsageCollector` may attach provider counts (read-only).
- Optional `BudgetThresholds` on `run_artifact` evaluate snapshots after each task
  **sequentially**. Crossing a hard threshold sets `stop_requested` conceptually and marks
  the run `incomplete`; remaining tasks are `not_run` (not a scientific grade). An in-flight
  task can still overshoot. Confirmed `stopped` is recorded only if a caller passes
  `stop_confirmed=True` into `evaluate_budget`. The Kosmos AUT additionally POSTs
  `cancel_task` when its own USD/token/wall cap trips; that is **not** a hard preempt of
  an in-flight LLM token stream. Trajectory-id cancel has been observed; session-id cancel 404s.
- Core metrics in dimension `resource_use` (`aut.wall_time_s`, `aut.input_tokens`,
  `aut.output_tokens`, `aut.token_subtotal`, `aut.cost`, `aut.run_complete`) report
  `not_applicable` / `missing_label` when data is absent. They are not aggregated with
  quality metrics unless a scientist supplies an `AggregationPolicy`.
- Markdown reports include a Resource Use section. Designer `eff.*` metrics remain
  researcher-efficiency (how the evaluation was *built*).

## Tested only with fakes

- `StaticUsageCollector` and in-process toy agents.
- `kestrel.integrations.edison_usage.EdisonUsageCollector` against a fake object that
  implements `get_job_event_usage`. The mapper was written from the locally installed
  `edison-client` 0.18.0 types (`JobEventUsageResponse`, `ExecutionUsage`, `ModelUsage`)
  and `EdisonClient.get_job_event_usage(execution_id, execution_type)`. Extra stores
  `child_execution_ids`; `subagent_*` is **not** treated as descendants.
- Watch states (observing / alert / stop_requested / stop_unconfirmed / stopped),
  polling lag as “snapshot already over threshold”, duplicate events, parent/child overlap,
  missing vs zero, estimate vs observed, serialization, and report rendering.

Ordinary Kestrel tests do not import `edison-client` and do not need Edison credentials.

## Edison as agent under test [built, offline fakes]

`kestrel.integrations.edison.EdisonAgentUnderTest` implements `AgentUnderTest`. `resolve_agent("edison", ...)` and `kestrel run-agent --agent edison` are wired. Live construction uses `EdisonClient()` (`EDISON_PLATFORM_API_KEY`, from the process env or a local `.env` loaded by the CLI). Live still requires `--allow-paid-api`. Tests pass a fake client and do not load `.env`.

Each `run()` calls `create_task` **once**, polls `get_task`, maps `answer` / `formatted_answer` into `AgentResponse`, and attaches `UsageSnapshot` through `get_job_event_usage` + the existing mapper. Parent and `subagent_*` totals stay separate. USD cap or timeout POSTs `cancel_task` once on the trajectory id, then raises `AgentIncomplete` (run `status=incomplete`); remaining local tasks are `not_run`. A terminal `fail`/`cancelled`/`truncated` is an agent error, not a silent retry.

`aut.*` core metrics stay visible. Opt-in `aut.quality_per_usd` (`QualityPerUsd`, example profile `src/kestrel/examples/profiles/quality_per_usd.profile.yaml`) is `quality / cost` when both exist; missing or $0 cost → `missing_label`, never $0. It is **not** a default score and is not an `AggregationPolicy` (USD is not in [0, 1]).

Kosmos is not a `JobNames` value; chat uses persona/project/`send_chat_message` and a
`session_id` that is **not** a trajectory. Collect AUT usage **after** `success`: mid-run
usage is often all zeros while the job is `in progress`. The 0.18.0 response models require
`ge=0` token and USD fields, so a successful parse cannot represent those as missing; mapped
zeros are **observed zeros**, not unknown.

Live named-job (Crow / LITERATURE) notes, without platform ids:

- `get_job_event_usage(trajectory_id, trajectory)` works; trajectory id equals task id.
- Totals stay 0 until `success`, then jump. Do not treat mid-run zeros as a finished bill.
- `cost_usd` is provider-observed, not an invoice. Cached/reasoning fields are absent.
- `cancel_task` on that **trajectory** id has been observed to return `cancelled`.

## Aries / heron usage shape [built]

Read-only GETs against Aries chat sessions with heron children (no ids in this document):

| Call | Result |
|---|---|
| `get_session` | Project-scoped row; `job_name=job-futurehouse-data-analysis-aries`. Session id is not a trajectory id. |
| `get_job_event_usage(session, SESSION)` | Parent = that Aries session; `subagent_*` = other trajectories in the usage tree; `executions[]` lists those rows. Sibling sessions can share the same heron set. |
| `get_job_event_usage(session, TRAJECTORY)` | **404** |
| `get_job_event_usage(heron child, TRAJECTORY)` | Unprefixed totals = **that child**. `subagent_*` = the rest of the tree, **not** descendants. |
| `get_task(child, history=False, verbose=True)` | `job_name=…-heron`, `project_id` present, **no `session_id`**. `task_summary` may be set; `answer` / `formatted_answer` often empty. `agent_state` is a step list. |
| `get_conversation` | String content. Assistant rows may have empty content plus `tool_calls`. |

Unique cost is union-by-`execution_id`. The mapper does **not** add parent+`subagent_*`.
`AgentResponse.answer` ← `formatted_answer` / `answer` / `task_summary`. Optional `trace` is a
thin index (ids, lengths, paths), not full `agent_state`.

## Kosmos / Aries chat AUT [built, offline fakes]

`kestrel.integrations.kosmos.KosmosAgentUnderTest` (`kind: kosmos` / `--agent kosmos`) is the
**chat/persona** path: POST `/v0.1/personas` if needed, `create_project`, one
`send_chat_message` (no silent resend; SDK connection retries still exist). Poll session /
SESSION usage / conversation / child `get_task(lite)` until the turn looks idle, timeout
(~12 min default), or `BudgetThresholds` hard max (USD parent **or** `child_cost` **or** any
`executions[].cost_usd`, tokens, wall; default test cap **$5**). Mid-run SESSION usage staying
zeros is acceptable and is **not** written. After idle / cap / timeout, the runner waits until
usage has **posted** (`cost_usd` / `subagent_cost_usd` non-zero, or `executions[]` length > 1)
or the usage-post timeout, then harvests once.

On cap or timeout the AUT POSTs SDK **`cancel_task`** (`POST /v0.1/trajectories/{id}/cancel`)
once for known in-flight child trajectories; if only a session id exists it still tries
(session-as-trajectory **404 is expected** and recorded). Local remaining Kestrel tasks are
`not_run`. That is the hardest stop this API exposes: polling **cannot** abort an in-flight
token stream. **Trajectory-id** cancel has been observed (`status_after=cancelled` on a
heron in the same project). **Session-id** cancel 404s (SDK lite `get_task` first; POST not
reached). `send_message` (`channel=app`) does not create a trajectory. Harvest skips
`executions[]` rows whose `project_id` is not this chat’s project.

`run_artifact` always records wall clock, maps usage via `EdisonUsageCollector` semantics
(unsummed parent vs `subagent_*`; `subagent_*` is the tree remainder, not descendants), and
calls `complete_log` when the AUT implements it. Kosmos writes a **raw GET dump** under
gitignored `data/kosmos_logs/<run_id>/` (override with `KESTREL_KOSMOS_LOG_DIR`):

| File | Source |
|---|---|
| `session.json` | `get_session` |
| `project.json` | `get_project` if the client has it; else raw GET `/v0.1/projects/{id}` (edison-client 0.18.0 has async `aget_project` only) |
| `usage_session.json` | `get_job_event_usage(session, SESSION)` including `executions[]`, **after** posted usage (or timeout/cancel) |
| `conversation.json` | `get_conversation(session_id, limit=None)` |
| `sandbox_claim.json` | `get_chat_sandbox_claim` if the client implements it |
| `project_tasks.json` | paginated `get_tasks(project_id=...)` (this project only, not org-wide) |
| `discoveries.json` | `list_discoveries_for_project` if implemented |
| `trajectories/<id>.json` | `get_task(id, history=False, verbose=True)` for `executions[]` ∪ project task ids; session-as-trajectory 404 recorded |
| `trajectories/<id>.history.json` | optional sampled `history=True` (off by default; never every child on a large tree) |
| `files/<id>.json` | provenance `list_files` / raw GET (`include_entry_data=false` if it works) |
| `files/project_search.json` | `search_data_storage` `project_id` EQUALS (`equals`), **index only** (content keys stripped) |
| `files/project_entries/<id>.json` | `get_data_storage_entry` bodies (gitignored, separate from the index) |
| `manifest.json` | **redacted index only**: ids, status codes, counts, USD, tool-name histogram, file-name prefixes, byte sizes, relative paths, cancel attempt records |

Complete log is **those files**, not `AgentResponse.answer` and not a grader score. Metadata
holds `kosmos_log_dir`, session/project/persona ids, child ids, `n_executions` — not full
`agent_state`. Thin `AgentResponse.trace` repeats that index. A 403/404 on a child is an
`errors[]` row in the manifest; no invented trace.

Watchdog ≠ builder `eff.*`. `BudgetThresholds.max_usd` also looks at `child_cost` when present
(still does not add parent+subagent). Hard stop = `cancel_task` + local skip; not a hard cap
on Edison if cancel is ignored.

## Planned or unsupported watchdog behavior

| Behavior | Status |
|---|---|
| Read-only collect + client wall clock | [built] |
| Soft threshold → `alert` / `stop_requested`; skip remaining local tasks | [built, local runner only] |
| Hard cap that preempts an in-flight LLM call | **unsupported** (honest overshoot; cancel cannot abort a token stream) |
| Edison/Kosmos job cancellation | **[built]**: trajectory-id `cancel_task` observed; Aries session-id cancel **404** |
| Wait until SESSION usage posts, then harvest | **[built]** (mid-run zeros not written) |
| `get_tasks(project_id)` ∪ `executions[]`; last-state `get_task` | **[built]** (this project only) |
| Project `search_data_storage` + entry bodies | **[built]** (index vs gitignored bodies) |
| Sampled `history=True` (max N / p90 USD) | **[built]** (off by default; not every child) |
| Confirmed provider-side stop | only if the caller confirms; Kestrel never infers it |
| Automatic resubmit after an ambiguous API outcome | **unsupported** (would risk duplicate charges) |
| Real-time subagent accounting | **lagging**: zeros until `success` on named jobs that have not spawned children |
| Kosmos chat submit + raw complete log on disk | **[built]** (`data/kosmos_logs/`; gitignored) |
| `AgentResponse.trace` full `agent_state` / stuffing trajectories into `answer` | **[planned]** / **unsupported** (thin index **[built]** on Kosmos) |
| Invoice equality / org-wide Kosmos listing | **unsupported** |
| Other AUTs implementing `complete_log` | **[planned]** (generic hook exists) |
| Trace diagnostics (repeated searches, retry loops, duplicate ownership, growing context) | **[planned]** as `AgentResponse.trace`. Full `agent_state` stays in gitignored harvest files; the AUT stores length + ids only. |
| Resource use per independently validated claim | **[planned]** once a quality denominator exists; do not optimize that ratio alone |

## Schema versioning

No `kestrel.bench_run` version bump: usage hangs off `AgentRunResult` with defaults, and
`aut.*` metrics appear in the existing metrics map. `kestrel.usage_snapshot/v1` is its own
document schema (`kestrel schema usage`).
