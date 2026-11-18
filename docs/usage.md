# Agent-under-test usage measurement

Legend matches `docs/architecture.md`: **[built]**, **[planned]**, **[open]**. This document is
the source of truth for what the AUT usage layer actually does. It is **not** the builder
budget (`BuilderBudget` / `BudgetMeter` / `LMIMeter`), which meters the evaluation *designer*.

## AUT cost cap for scientists [built]

Paid **Kosmos** / **Edison** runs always have a provider-USD cap so a trait-scale AUT cannot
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
  an in-flight LLM token stream (live stop effect unverified).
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

Each `run()` calls `create_task` **once**, polls `get_task`, maps `answer` / `formatted_answer` into `AgentResponse`, and attaches `UsageSnapshot` through `get_job_event_usage` + the existing mapper. Parent and `subagent_*` totals stay separate. The adapter does not call `cancel_task`. Timeouts raise `AgentIncomplete` (run `status=incomplete`); remaining local tasks are `not_run`. A terminal `fail`/`cancelled`/`truncated` is an agent error, not a silent retry.

`aut.*` core metrics stay visible. Opt-in `aut.quality_per_usd` (`QualityPerUsd`, example profile `src/kestrel/examples/profiles/quality_per_usd.profile.yaml`) is `quality / cost` when both exist; missing or $0 cost → `missing_label`, never $0. It is **not** a default score and is not an `AggregationPolicy` (USD is not in [0, 1]).

One live LITERATURE ping was run (2026-11-17, ~101 s wall, ~$0.046 provider USD). Kosmos is
still not a `JobNames` value; DTO submitters use chat/persona (`session_id`, no trajectory on
`send_chat_message`). Collect AUT usage **after** `success`: mid-run usage was all zeros
while the job was `in progress`. Historical Aries/Heron GET recovery is below.

## Live Edison probe [done, 2026-11-17; one LITERATURE ping]

Job `job-futurehouse-paperqa3`, query “Reply with the single word: pong”. Trajectory id
equals task id. No `session_id` on the verbose task payload. `cancel_task` was **not**
called.

1. `get_job_event_usage(trajectory_id, trajectory)` succeeded throughout. Session usage was
   not tried (no session id on this response).
2. Totals stayed **0** on every in-progress sample (~15 s). At `success` they jumped to
   input 89507, completion 2084, `cost_usd` 0.046314. Do not treat mid-run zeros as a
   finished bill.
3. `subagent_*` stayed 0. `executions[]` had one parent row; `by_model` summed to the parent
   totals. Overlap with children remains unknown on jobs that actually spawn subagents.
4. `cost_usd` is present and USD. Kind is provider-observed, **not** matched to an invoice.
5. Cached and reasoning token fields are absent from the usage payload.
6. SDK `cancel_task` exists; this probe did not call it. The job finished without cancel.
7. Store at least `trajectory_id` (same as `task_id` here), `job_name`, `project_id` if
   present, client wall clock. Session id was missing on this job.
8. This path is named API jobs only. Kosmos/DTO was not available through this client.

The 0.18.0 response models require `ge=0` token and USD fields, so a successful parse cannot
represent those as missing; mapped zeros are **observed zeros**, not unknown. Mid-run zeros
on this probe were not “unknown”; they lagged until completion.

## Live DTO / Aries+Heron GET probe [done, 2026-11-17; read-only]

No `create_task` / `send_chat_message`. Cerebellar discovery project
`e4d8ad8e-1e91-48b1-9745-036bd4c27705`, large session `44c1df08-…`, three heron children
including verifier `08eafe6a-…`. Numeric unions stay in the DTO telemetry note; this
section is return *shape* for a Kestrel AUT.

| Call | Result |
|---|---|
| `check_credentials` | ok |
| `get_session(large)` | **1 row**; `type=project`, `type_id` = project UUID, `job_name=job-futurehouse-data-analysis-aries`. Trajectories did **not** share the session id on this list. |
| `get_job_event_usage(session, SESSION)` | 200. Parent = that Aries session; `subagent_*` = 346 heron trajectories; `executions[]` length 347 (parent session + herons). Sibling session `258dc80a-…` **absent**. Field names: `input_token_count`, `completion_token_count`, `cost_usd`, `subagent_*`, `executions[].agent` / `by_model.{model,input,completion,cost_usd}`. No cached/reasoning, no `started_at`/`ended_at`. |
| `get_job_event_usage(session, TRAJECTORY)` | **404** (`Trajectory with ID … not found`) |
| `get_job_event_usage(heron child, TRAJECTORY)` | 200 for all three samples. Unprefixed totals = **that child**. `subagent_*` = **the other 345 herons**, not descendants. `executions[]` = **346 heron rows** (does not collapse; Aries sessions absent). Child parent+`subagent_*` equals the session `subagent_*` heron union. |
| `get_task(child, history=True, verbose=True)` | 200 `TaskResponseVerbose`, `status=success`, `job_name=…-heron`, `project_id` present, **no `session_id`**. `task_summary` non-empty (length ~84–119). No `answer` / `formatted_answer` / `tool_history` / `ended_at`. `agent_state` is a **list of steps** (86 / 214 / 406). Nested `environment_frame.state.state.answer` exists; not mapped into `AgentResponse.answer`. |
| `get_conversation(session, limit=5)` | 200, 5 messages, `has_more=true`. Roles `tool` (3) / `assistant` (2). Content was **string**, not blocks. Assistant rows had **empty** content + `tool_calls`; tool rows named `view_docs` / `run_cell` / `send_message` (lengths only). |
| Project file list | **skipped**: `list_files` is per-trajectory and returns provenance plus `data_storage` objects; `search_data_storage` can return content. |

**Overlap:** unprefixed vs `subagent_*` did not share tokens on these calls (API: “requested” vs “every other trajectory”). That is **not** `child_overlap=disjoint` for an AUT total: sibling sessions share the heron set, and a child query’s `subagent_*` is the rest of the tree. Unique cost is union-by-`execution_id`. Mapper still does not add parent+subagent.

**`AgentResponse` today:** `answer` ← `formatted_answer` / `answer` / `task_summary` (heron: summary only). `tool_calls` ← conversation page if fetched. `code` / `citations` not present on these payloads. `metadata` holds ids, `agent_state_len`, `trace_fetched`. Optional `trace` is a **thin index** (ids, lengths, relative paths) on the Kosmos AUT — not full `agent_state`. Project files remain the scientific deliverable, not the five-message chat tail.

Helpers: `response_from_edison_task`, `response_from_edison_conversation` (offline fakes). Live `EdisonAgentUnderTest.run` is still `create_task` + poll (Crow/LITERATURE). Kosmos chat is a separate AUT.

## Kosmos / Aries chat AUT [built, offline fakes; live ping this session]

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
token stream; do not claim Edison cancel works until a live POST is observed to stop work.
Wired + faked; **live cancel unverified** (no second paid prompt this session).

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
| `trajectories/<id>.history.json` | optional sampled `history=True` (max N + p90 USD child); **not** 346 by default |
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

### Live Kosmos ping [done, 2026-11-17; one chat session]

Persona/project/chat once (`job-futurehouse-data-analysis-aries`). Prompt theme: evaluate
`17*19` in a notebook cell; optional one-line helper confirm; no papers. Cap **$5**, timeout
720 s, concurrency 1. `cancel_task` **not** called on that ping. Dump:
`data/kosmos_logs/live-watchdog-1/` (gitignored).

Manifest (ids/counts only): session `59c285c2-…`, project `84ad2e29-…`, persona `a18f9cc3-…`.
`n_messages=11`, `n_executions=1` (the session row; agent name Aries), `n_child_execution_ids=0`,
`n_trajectories_fetched=0`, `n_files=0`. Tool-name counts: `run_cell` 2, `send_message` 2.
Provider USD **0.014601** on the session row; `subagent_*` **0**. Session id as TRAJECTORY
`get_task` → **404** (recorded, not faked). Two mid-run usage GETs on that ping were all
zeros (since removed from the harvest). A later GET-only reharvest (~80 s) did not add child
rows. Conversation shows `send_message`, but SESSION
`executions[]` never listed a peer trajectory on this job — **no child harvest**. First live
`run_artifact` then failed locally: `EdisonUsageCollector` passed a string `execution_type`
into SDK `.value` (fixed; no second POST).

Do not treat this as “all Kosmos runs” or an invoice. Trait run still not done.

### Live Kosmos cancel + complete-log ping [done, 2026-11-17; one chat session]

Reuse watchdog persona `a18f9cc3-…`, **new** project, one `send_chat_message`
(`job-futurehouse-data-analysis-aries`). Prompt theme: notebook cells for `17*19`, `18*19`,
`19*19`; optional one-line helper confirm; no papers. Cap **$5**, AUT timeout **35 s**
(to force `cancel_task` while in flight), concurrency 1. Dump:
`data/kosmos_logs/live-watchdog-cancel-1/` (gitignored).

Manifest (ids/counts only): session `d92bd3e4-…`, project `c0c35e7a-…`. `n_messages=15`,
`n_executions=1`, children/files/search hits **0**, `project_task_ids=[]` (`get_tasks` 200,
empty list — this Aries chat did not show up as a trajectory). Tool-name counts:
`run_cell` 6, `send_message` 2. Provider USD **0.017555**; `subagent_*` **0**. Harvest GETs
`session` / `project` / `usage_session` / `conversation` / `sandbox_claim` / `get_tasks` /
`discoveries` / `project_search` **200**. Session-as-trajectory `get_task` **404**.

`cancel_task` **was called once** on the session id at timeout. SDK first `get_task(lite)`
**404** (`/v0.2/trajectories/{session}?lite=true`); the cancel POST was **not reached**.
`cancel.observed_stop=false`. No child trajectory id was known (`executions[]` length 1;
`get_tasks` empty). Runner then marked the artifact run incomplete on wall (`wall_s` ~47 >
35, including harvest). **Do not claim Edison cancel stops Kosmos work** from this ping.

## Planned or unsupported watchdog behavior

| Behavior | Status |
|---|---|
| Read-only collect + client wall clock | [built] |
| Soft threshold → `alert` / `stop_requested`; skip remaining local tasks | [built, local runner only] |
| Hard cap that preempts an in-flight LLM call | **unsupported** (honest overshoot; cancel cannot abort a token stream) |
| Edison/Kosmos job cancellation | **[built, fakes + one live timeout]**: session-id `cancel_task` → SDK lite GET **404**, cancel POST not reached; no child id on this Aries chat. **Child-trajectory cancel POST unverified** |
| Wait until SESSION usage posts, then harvest | **[built]** (mid-run zeros not written) |
| `get_tasks(project_id)` ∪ `executions[]`; last-state `get_task` | **[built]** (this project only) |
| Project `search_data_storage` + entry bodies | **[built]** (index vs gitignored bodies) |
| Sampled `history=True` (max N / p90 USD) | **[built]** (off by default; never 346) |
| Confirmed provider-side stop | only if the caller confirms; Kestrel never infers it |
| Automatic resubmit after an ambiguous API outcome | **unsupported** (would risk duplicate charges) |
| Real-time subagent accounting | **lagging on LITERATURE ping**: zeros until `success`; no subagents |
| Kosmos chat submit + raw complete log on disk | **[built]** (`data/kosmos_logs/`; fakes + one live ping) |
| `AgentResponse.trace` full `agent_state` / stuffing trajectories into `answer` | **[planned]** / **unsupported** (thin index **[built]** on Kosmos) |
| Invoice equality / org-wide Kosmos listing | **unsupported** |
| Other AUTs implementing `complete_log` | **[planned]** (generic hook exists) |
| Trace diagnostics (repeated searches, retry loops, duplicate ownership, growing context) | **[planned]** as `AgentResponse.trace`. Heron `get_task(history=True, verbose=True)` **does** return `agent_state` step lists on this account; Kestrel stores **length + ids only** on `AgentResponse` and the **full JSON** under `data/kosmos_logs/`. Do not reconstruct traces from DTO ZIP artifacts. |
| DTO claim matching / scientific quality vs Alex-reviewed archives | **not implemented** (needs reference contracts and adjudication; see DTO experiment notes) |
| Resource use per independently validated claim | **[planned]** once a quality denominator exists; do not optimize that ratio alone |
| Real trait/ontology Kosmos run | **forbidden** until collection is shown reliable |

## Schema versioning

No `kestrel.bench_run` version bump: usage hangs off `AgentRunResult` with defaults, and
`aut.*` metrics appear in the existing metrics map. `kestrel.usage_snapshot/v1` is its own
document schema (`kestrel schema usage`).
