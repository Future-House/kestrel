# Agent-under-test usage measurement

Legend matches `docs/architecture.md`: **[built]**, **[planned]**, **[open]**. This document is
the source of truth for what the AUT usage layer actually does. It is **not** the builder
budget (`BuilderBudget` / `BudgetMeter` / `LMIMeter`), which meters the evaluation *designer*.

## AUT cost cap for scientists [built]

Paid **Kosmos** / **Edison** runs have a watchdog threshold for observed provider USD and a
wall-time limit. These limits apply to the AUT, separate from the builder's `BuilderBudget`.

Set it (first match wins for the number; wall is separate):

1. `kestrel run-agent --artifact tests/fixtures/kosmos_probe/artifact.json --agent kosmos --allow-paid-api --max-usd 5 --max-wall-s 240 --cancel-when-child`
2. Suite `agent.kwargs.usd_cap` / `timeout_s` / `cancel_while_usage_unposted`
3. `KESTREL_AUT_MAX_USD` / `KESTREL_AUT_MAX_WALL_S` in `.env` (tests do not load `.env`)
4. Safety default **$5** on paid `resolve_agent("kosmos"|"edison")` if nothing else is set

When the cap trips, Kestrel requests `cancel_task` for known trajectory IDs and skips
remaining local tasks (`not_run`). For an Aries session, Kestrel uses chat interrupt because
session IDs are not trajectory IDs.
Kosmos trips the cap on the **unique-by-`execution_id` sum** of this Aries session plus
**this-project** child `executions[].cost_usd` (many small children together). It does **not**
use `subagent_*` or sibling sessions that share a persona tree. That is still **not an invoice
hard stop**: polling cannot abort an in-flight token stream, and usage often stays **zero
until the job finishes**. Pair `--max-usd` with `--max-wall-s`, optionally
`--stop-if-usage-unposted`, and for a small probe `--cancel-when-child` / `--max-children`.
Live child-trajectory cancel is **[observed 2026-11-17]** on a this-project trajectory id
(`status_after=cancelled`; session-id `get_task` 404). Do not start a couple-hundred-dollar
trait until span coverage on usage-lagging children is also trusted.

## What works now [built, offline tests]

- Schema `kestrel.child_span/v1`: AUT-emitted child `execution_id` labels (`role` may be
  `unknown`; optional `unit_id` / `outcome` / times / scalar `attrs`). Joined to usage
  unique-by-`execution_id` (`join_spans_to_usage` → `kestrel.span_coverage/v1`). Allowed
  roles are on `AgentSpec.span_vocab`, not DTO pass names in Kestrel core. `SpanLog`
  appends JSONL (`spans.jsonl`); `complete_log` copies it and writes **counts** on the
  manifest (`n_spans`, role histogram, coverage USD). No query/claim text.
- Schema `kestrel.usage_snapshot/v1`: identifiers, provider/model, optional token fields
  (input, output, total, cached, reasoning), optional cost (amount, currency, kind,
  attribution scope), wall-clock start/end/elapsed, usage source, completeness,
  `includes_children`, `child_overlap`, `missing_fields`, per-model breakdowns.
- Unknown values are `null`. They are never stored as zero. Cached/reasoning tokens are
  recorded only when supplied separately and are not added into `total`.
- Parent and child/subagent counters are stored separately. They are added only when
  `child_overlap=disjoint` is explicit.
- Cost kinds `provider_observed`, `estimate`, and `invoice` stay distinct.
- Source `synthetic_fixture` is maintainer-written demo counts with cost kind `estimate`. It is not a provider observation. The review graph shows that USD estimate on the same cost column as provider-reported cost; estimates from other sources stay off that column.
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
  an in-flight LLM token stream. Aries stop is ``POST /v0.1/chat/{session_id}/interrupt``
  (Crow-UI stop). Trajectory-id ``cancel_task`` is for this-project children. Session-id
  ``cancel_task`` 404s and is not used.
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

Kosmos AUT `aut.cost` is unique-by-`execution_id` USD for **this Aries session plus
this-project children**. It does not use `subagent_*` (persona tree remainder shared
by sibling chats). Harvest `cost_usd.session_and_this_project` is that same scope;
`cost_usd.subagent` remains the raw provider remainder and is not a session metric.

`aut.*` core metrics stay visible. Opt-in `aut.quality_per_usd` (`QualityPerUsd`, example profile `src/kestrel/examples/profiles/quality_per_usd.profile.yaml`) is `quality / cost` when both exist; missing or $0 cost → `missing_label`, never $0. It is **not** a default score and is not an `AggregationPolicy` (USD is not in [0, 1]).

Kosmos uses persona, project, and `send_chat_message` rather than a `JobNames` value or a
trajectory ID. For named jobs, collect usage after `success` because in-progress usage can be
all zeros. The 0.18.0 response models require non-negative token and USD fields, so the raw
payload can show zeros even when usage has yet to post.

Live named-job (Crow / LITERATURE) notes, without platform ids:

- `get_job_event_usage(trajectory_id, trajectory)` works; trajectory id equals task id.
- Totals stay 0 until `success`, then jump. Do not treat mid-run zeros as a finished bill.
- `cost_usd` is provider-observed, not an invoice. Cached/reasoning fields are absent.
- `cancel_task` on that **trajectory** id has been observed to return `cancelled`.

### Optional SQL usage

Install `fhkestrel[sql]` and supply the read-replica DSN in the `KESTREL_SQL_DSN`
process environment. Use a read-only database account. Kestrel does not write or log the
DSN. The query filters by execution ID, execution type, and `LLM_USAGE`; each transaction
is read-only with a 45-second statement timeout. The readout marks results partial if
more than 10,000 matching events exist.

Run `kestrel runs sql-usage EXECUTION_UUID --execution-type session` for a JSON readout;
`trajectory` is the default type. Repeat `--child-id TRAJECTORY_UUID` to include known
trajectories with their models, token counts, ACU, USD, and first and last event timestamps.
The CLI reports these executions separately and leaves `child_overlap` unknown because
no exact parent-child key has been verified.

The readout separates ACU and USD and counts null input, output, ACU, and USD values.
Totals with some known values are posted subtotals; all-null or empty counters stay null.
Average tokens per minute uses the span from the first event start to the last event end;
peak TPM assigns each event's tokens to its UTC start minute. Cost and latency are per
`LLM_USAGE` event, because a one-to-one mapping to LLM calls has not been verified.
Model share is the fraction of total input plus output tokens. A rate is null when its
required data is missing or the denominator is zero.

For live Edison or Kosmos AUT runs, set `agent.kwargs.sql_usage: true` (or pass
`sql_usage=True` to the AUT constructor). SQL polls the same execution at the existing AUT
poll interval. The API remains primary; when it is available, `extra.sql_usage` holds the
SQL snapshot and its comparison of requested-execution input tokens, output tokens, and USD.
USD uses an absolute tolerance of $0.000001; missing or truncated measurements do not
produce a divergence flag. Differences may reflect scope or posting lag, not billing errors.
SQL USD above the configured cap independently requests the existing soft stop; it is never
added to API USD. SQL reads are synchronous, so a slow replica can delay the next watchdog
check; query errors leave the API watchdog running. SQL posting lag, SESSION coverage, and
ledger/provider-cost reconciliation have not been verified on the replica.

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
`send_chat_message` (no silent resend of the scientific prompt; SDK connection retries still exist).
Kestrel reuses the persona named `kestrel-kosmos-watchdog` (or `KESTREL_KOSMOS_PERSONA_ID`) but
creates a project for each run by default. Immediately after dispatch returns the session ID,
`run-agent` atomically writes `monitor.json` in the complete-log directory and prints the exact
session ID, project ID, and state path. This receipt records the launch time, destination, and
watchdog limits before polling and starts with unknown posted USD.

The watchdog polls SESSION usage, conversation, and project tasks until its wall limit
(720 seconds by default), a budget threshold, or a configured child stop. For a
`send_message` tool call with `channel=app` and `wait=true`, it prints a short `display_text`
excerpt and sends one same-session proceed line. At watchdog exit it requests an interrupt for
the exact Aries session, cancels known project children, and records the outcome before waiting
briefly for usage to post and harvesting. The result remains incomplete; a partial answer is
retained for inspection without a grade. SIGINT and SIGTERM also request interruption and attempt
harvest. SIGKILL or a machine failure can leave the provider turn running, and a failure before
Edison returns a session ID leaves no launch receipt.

Reattach to the printed state path after the submitter exits, or use explicit IDs and a log
destination. Kestrel does not select a session from the newest harvest. The monitor uses the
saved caps unless overridden and writes back to the same state file. Its wall limit is measured
from the first monitor invocation and persists across restarts; after that limit, it can still
collect an observation on reattachment. Live access requires `--allow-paid-api`.

```bash
kestrel kosmos monitor --state /exact/path/to/monitor.json --allow-paid-api

kestrel kosmos monitor --session-id SESSION --project-id PROJECT \
  --complete-log-dir data/kosmos_logs/reattached --max-usd 5 --max-wall-s 240 \
  --allow-paid-api
```

Monitor polls usage, conversation, project sandbox claim, and project-scoped `get_tasks`.
It harvests on each iteration, including the last one. It interrupts on a posted USD cap
crossing and keeps collecting usage; its own wall timeout ends observation without sending a
stop. The requested Aries `cost_usd` plus unique usage rows for children returned by
`get_tasks(project_id=...)` is a **lower bound**; `subagent_*` and sibling, foreign, and
unlinked executions do not count. **Kestrel cannot guarantee a hard USD ceiling** without
incremental provider usage or provider-enforced request budgets.

The API provides no reliable Aries terminal status. A stable conversation, an empty child list,
local process exit, and interrupt HTTP 200 do not establish completion or confirm a stop. A
sandbox claim is project-backed, so it does not establish activity for the requested session.
The interrupt responses `no_session` and `already_finished` report no active turn at the time
of observation; they do not say why or when it ended. The state records `stop_requested`
separately from `stop_confirmed` and does not automatically retry an ambiguous interrupt.

On cap or timeout the AUT POSTs **`/v0.1/chat/{session_id}/interrupt`** (Crow-UI Stop) then SDK **`cancel_task`** (`POST /v0.1/trajectories/{id}/cancel`)
once for known in-flight child trajectories. Session-id `cancel_task` 404s and is not used. Local remaining Kestrel tasks are
`not_run`. Polling **cannot** abort an in-flight
token stream. **Chat interrupt** is the UI stop (SIGINT to the sandbox kernel and cancel the running agent turn). **Trajectory-id** cancel has been observed (`status_after=cancelled` on a
heron in the same project). `send_message` (`channel=app`) does not create a trajectory; the visible plan text is
`display_text` on that tool call, not `AgentResponse.answer`. Harvest skips
`executions[]` rows whose `project_id` is not this chat’s project.

`run_artifact` always records wall clock, maps usage via `EdisonUsageCollector` semantics
(unsummed parent vs `subagent_*`; `subagent_*` is the tree remainder, not descendants), and
calls `complete_log` when the AUT implements it. Kosmos writes a **raw GET dump** under
gitignored `data/kosmos_logs/` (override with `KESTREL_KOSMOS_LOG_DIR`). Default id is
`{case_id}/{utc}` when the artifact has a `case_id`, else a 12-char hex id. Override with
`--run-id`, `--complete-log-dir`, or artifact `extra.complete_log_id` (format fields from
`case_id`, `family`, `utc`, and task `reference` scalars). Prefer the template layout.
Keep a complete-log tree when it is a scored suite run or a documented adapter observation.
Probe-only dumps can be deleted.

| File | Source |
|---|---|
| `session.json` | `get_session` |
| `project.json` | `get_project` if the client has it; else raw GET `/v0.1/projects/{id}` (edison-client 0.18.0 has async `aget_project` only) |
| `usage_session.json` | `get_job_event_usage(session, SESSION)` including `executions[]`, **after** posted usage (or timeout/cancel) |
| `monitor.json` | Kestrel writes the dispatch receipt and updates watchdog observations atomically. |
| `conversation.json` | Kestrel follows Edison conversation pagination, including continuation cursors, and writes messages in chronological order, deduplicated by `message_id` where present. |
| `sandbox_claim.json` | `get_chat_sandbox_claim` if the client implements it |
| `project_tasks.json` | paginated `get_tasks(project_id=...)` (this project only, not org-wide) |
| `discoveries.json` | `list_discoveries_for_project` if implemented |
| `trajectories/<id>.json` | `get_task(id, history=False, verbose=True)` for `executions[]` ∪ project task ids; session-as-trajectory 404 recorded |
| `trajectories/<id>.history.json` | optional sampled `history=True` (off by default; never every child on a large tree) |
| `files/<id>.json` | provenance `list_files` / raw GET (`include_entry_data=false` if it works) |
| `files/project_search.json` | `search_data_storage` `project_id` EQUALS (`equals`), **index only** (content keys stripped) |
| `files/project_entries/<id>.json` | `get_data_storage_entry` bodies (gitignored, separate from the index) |
| `spans.jsonl` | AUT-emitted `kestrel.child_span/v1` records (ids, roles, optional unit_id/outcome/times/scalar attrs). Not inferred from GETs. |
| `manifest.json` | **redacted index only**: ids, status codes, counts, USD, tool-name histogram, file-name prefixes, byte sizes, relative paths, cancel attempt records, child-span coverage counts |

### Inspect local usage in the UI

Choose a run in the right-hand **Runs** pane to inspect its trace, task grades, and usage at
its recorded agent-result or task scope. Designer-quality metrics are omitted from the default
run view. Legacy benchmarks provide no general pipeline plan or aggregate across all agents.
The trace table shows metrics at the scope where they were recorded. A total appears on the
row that records it; rows without a reading show `not recorded`.

A matching task reference under `runs/`, or under `--kosmos-logs-dir` when specified, can add persona, project, session,
execution, and clipped message, tool-call, and trajectory text for diagnosis. Metric cells color
available provider-reported LLM USD, input or output tokens, task grades, or elapsed seconds.
Missing values stay uncolored; zero is a recorded value. Cost does not propagate to messages or
tool calls. Elapsed time from harvest timestamps requires both endpoints with time zones.
Citations, private source names, and original absolute paths stay out of the review payload.
Conversation bodies in the popup are still sensitive.

The Runs pane lists live and post-hoc Kosmos records from
`runs/kosmos/<persona>/<project>/<session>/<run-id>/`. Each record has `run.json`, a `provider/`
capture, and `evaluation.json` when an evaluation was recorded. The directory uses `unknown` for
missing persona or project IDs and preserves separate captures of the same session. The usage view
scans `runs/` by default; `--kosmos-logs-dir` selects a different harvest root.

`kestrel kosmos migrate` inventories local legacy captures. Run `kestrel kosmos migrate --apply`
from the checkout to move them into the catalog and update batch indexes. The migration preserves
provider files, including trajectory histories, and does not contact Edison. Existing batch indexes
still record batch-level comparisons. Select an execution with a saved trajectory history and
choose **View saved history** to page through state entries. The local file retains each full
state; the UI displays a bounded preview and reports when that preview is truncated.

Build the UI with `(cd ui && npm run build)`, then start the read-only server:

```sh
kestrel serve --read-only --ui-dir ui/dist
```

Press Ctrl+C to stop the server. Open event streams close during shutdown; other active requests
have up to five seconds to finish before Uvicorn cancels them. Background job subprocesses are
managed separately from HTTP requests.

Open <http://127.0.0.1:8765/#/usage> and select a harvest or benchmark run. The view reads
only local records: `--kosmos-logs-dir` explicitly selects a harvest directory or tree,
and `--runs-dir` (or the workspace's `runs/`) supplies benchmark runs. The Usage view does not
list batch results. The usage endpoints return
identifiers, statuses, counters, and timestamps, so keep even these summaries local if
identifiers or relative harvest paths are sensitive.

The harvest list shows recorded project, provider job, run, and session IDs from
`manifest.json`. These identifiers do not identify a fellow or a scientific stage. Open
**Breakdown** on an execution for its `usage_session.json` per-model counters and timestamps
from `session.json` or `trajectories/<id>.json` when recorded. `executions[]` means usage
membership; `project_task_ids` means project membership. The view shows explicit task
parent fields separately as recorded references, and does not use mentions or span roles
to infer dispatch. See the offline execution graph below for other evidence types.

Harvest and project subtotals count each `execution_id` once, using unprefixed counters
from the requested session and from `executions[]` for children in `project_task_ids`. The coverage count is IDs with usable
cost over IDs identified locally, not a measure of total provider coverage. Missing or
conflicting values are not recorded for accounting; the subtotal includes only IDs with
non-conflicting cost and is null if none have cost. IDs marked foreign are excluded from
the harvest; project subtotals also exclude IDs associated with multiple recorded projects
or marked foreign to that project by another harvest. Overlapping harvest rows are not
additive. The provider's `subagent_*` tree remainder can be shared by sibling sessions,
so it is displayed separately and never added to either subtotal. A recorded zero can
reflect posting delay, and `harvested` means local records exist, not that the run completed.

Benchmark details show reference, variant, and task snapshots from the result files in
`<run>/agent_runs/<case>/<designer>/`. The view preserves recorded scope, source,
completeness, child overlap, currency, and cost kind (including estimates). Edison snapshot
model rows can cover several executions without execution IDs; use the harvest breakdown
for per-execution attribution when available. Run and task snapshots are not added together
or to harvest costs because their scope can overlap. Provider-reported LLM cost is not
billed cost and does not measure scientific quality.

### Offline execution graph [built, synthetic fixtures]

Run `kestrel runs execution-graph data/kosmos_logs/<run-id> > graph.json`, or call
`kestrel.integrations.execution_graph.build_execution_graph(log_dir)`. The
`kestrel.execution_graph/v1` JSON contains typed nodes, evidence edges, relative source paths
with JSON pointers or JSONL line numbers, and coverage counts. It is an execution index,
not the scientific stage graph. It copies IDs and observed execution costs, but not message,
task, notebook, or file bodies. IDs and source paths can still be sensitive; store the output
accordingly. The command reads one harvested directory and does not access the network.

Session usage membership and project membership do not establish parentage. Notebook output
UUIDs and `wait_for_subagents` argument UUIDs are references, not dispatches; inspect the
referenced source before interpreting them. The UUID scan can include unrelated IDs and does
not find non-UUID references. Task parent fields and child-span parent assertions are separate
edge types. In particular, Kosmos automatically writes some span parents from shared usage or
pending-role heuristics, so a span parent is not independently proven dispatch. The graph
indexes recorded message roles and tool-call names, and does not infer notebook labels, stage
names, or trajectory history relationships.

Usage is joined once per execution ID from `usage_session.json` rows; `subagent_*` totals are
not added. Missing or conflicting cost is `null`, and conflicting duplicate costs are counted.
Zero is an observed value, which can reflect usage posting delay. Coverage counts trajectories
without conversation, task-parent, or span-parent evidence as unlinked, even when they are
in project or usage lists; ambiguous counts identify trajectories with multiple distinct asserted
parents. Missing harvests and absent references limit coverage, and the counts are not a
validation of graph completeness or scientific quality.

Complete log is **those files**, not `AgentResponse.answer` and not a grader score. Metadata
holds `kosmos_log_dir`, session/project/persona ids, child ids, `n_executions` — not full
`agent_state`. Thin `AgentResponse.trace` repeats that index. A 403/404 on a child is an
`errors[]` row in the manifest; no invented trace.

The Kosmos watchdog checks the scoped USD total once because `child_cost` is already included in
that total. A stop requests chat interrupt and child cancellation and skips remaining local tasks;
provider work can continue after a stop request.

## Planned or unsupported watchdog behavior

| Behavior | Status |
|---|---|
| Read-only collect + client wall clock | [built] |
| Soft threshold → `alert` / `stop_requested`; skip remaining local tasks | [built, local runner only] |
| Hard cap that preempts an in-flight LLM call | **unsupported** (honest overshoot; cancel cannot abort a token stream) |
| Edison/Kosmos job cancellation | **[built]**: Aries `POST /v0.1/chat/{session_id}/interrupt`; trajectory-id `cancel_task` for children; session-id `cancel_task` **404** unused |
| Wait for scoped usage to post, then harvest | **[built]** (the wait is bounded; raw usage can still contain zeros) |
| `get_tasks(project_id)` ∪ `executions[]`; last-state `get_task` | **[built]** (this project only) |
| Project `search_data_storage` + entry bodies | **[built]** (index vs gitignored bodies) |
| Sampled `history=True` (max N / p90 USD) | **[built]** (off by default; not every child) |
| Confirmed Aries provider-side stop | **unsupported** (no reliable session terminal status) |
| Automatic resubmit after an ambiguous API outcome | **unsupported** (would risk duplicate charges) |
| Real-time subagent accounting | **lagging**: zeros until `success` on named jobs that have not spawned children |
| Recover monitor after the local submitter exits | **[built]** (`kestrel kosmos monitor`; posted USD lower bound; no Aries terminal status) |
| Hard USD ceiling / invoice stop | **unsupported** (needs incremental provider usage or per-request budgets) |
| Kosmos chat submit + raw complete log on disk | **[built]** (`data/kosmos_logs/`; gitignored) |
| `AgentResponse.trace` full `agent_state` / stuffing trajectories into `answer` | **[planned]** / **unsupported** (thin index **[built]** on Kosmos) |
| Invoice equality / org-wide Kosmos listing | **unsupported** |
| Other AUTs implementing `complete_log` | **[planned]** (generic hook exists) |
| Child-span envelope + unique-id join + `spans.jsonl` | **[built]** (offline fakes; Kosmos `emit_span` / auto-`unknown` on this-project child ids) |
| Live instrumented Kosmos trait / DTO submitter span hook / Alex ZIP grader | **[planned]** (splices 1–8 are specified offline in `examples/dto_spliced_stages`; structural `FileJsonScore` only; claim text is not graded) |
| Live promote from `data/kosmos_logs/` into the next task attachments | **[planned]** (offline freeze/promote is **[built, toy]**) |
| Run a pipeline package stage on Kosmos from the CLI | **[planned]** (`kestrel pipeline stage-task` compiles the `TaskInput`; upload and send tested with a fake client only; see [pipelines](pipelines.md#kosmos-stage-tasks)) |
| Trace diagnostics (repeated searches, retry loops, duplicate ownership, growing context) | **[planned]** as `AgentResponse.trace`. Heron `get_task(history=True, verbose=True)` **does** return `agent_state` step lists on this account; Kestrel stores **length + ids only** on `AgentResponse` and the **full JSON** under `data/kosmos_logs/`. Application ZIP artifacts are not a trace source. |
| Claim-text matching vs an expert-reviewed archive | **not implemented** (structural `FileJsonScore` / `extra.score_fn` is the current path; `citation_verified` is a pipeline flag) |
| Resource use per independently validated claim | **[planned]** once a quality denominator exists |
| Live Kosmos on a consuming suite | gated by `--allow-paid-api` and a named USD/wall cap |

## Spliced stages [built, toy]

Use this when a working pipeline is too expensive: freeze stage *k* files, attach them to
the next task, and accept a candidate only if quality stays within ε of a **reference arm**
and resource is strictly better. The reference is a working run, not scientific gold.
The scientist-in-the-loop sequence is in `docs/roadmap.md` (Pipeline improvement loop).
A stage baseline is several independent sessions of the same artifact, not one run.
`--repeats N` (register N before spending; 3 is the usual n) and repeatable `--artifact`
run sequentially. Results and `batch.json` are always written under a new `runs/batches/`
directory so default `kestrel serve` can list them. Kosmos complete logs go in that
directory's `harvests/` unless `--complete-log-dir` is set. `--out-dir` writes a second
copy of the per-replicate `AgentRunResult` JSON and `batch.json`
(`kestrel.batch_run/v1`): mean, sample stdev, min, max, and range for `file.json_score`,
grader mean score, cost, token subtotal, and wall time, plus whether pass/fail agrees.
Use those means as the splice figure. `--max-usd` / `--max-wall-s` cap each session.
`--max-batch-usd` caps the sum of observed provider USD for the command; remaining
replicates are skipped (`skipped_*` rows). Default `--stop-on-incomplete` skips the rest
after a timeout or per-run cap trip. Unknown cost is not treated as under the batch cap.
A spread on quality is a measurement of the prompt and attachments; a spread on cost or
tokens ranks which stage is expensive. `{replicate}` is a complete-log id field (default
`r01`). Variant detection (`detected` / `missed` / …) is a different question and is not
overloaded here.

```bash
kestrel schema handoff
kestrel schema stage-graph
kestrel schema non-inferiority
kestrel stages promote --log-dir DIR --graph stages.yaml --stage stage_a \
  --artifact stage_b.json --out stage_b.promoted.json --freeze-dir data/handoff_freeze
kestrel stages decide --reference ref.json --candidate cand.json --epsilon 0.05
```

`--epsilon` is required on `decide`. A stage graph with a non-empty `stages` list must set
`epsilon` in YAML (no silent 0). `resource` defaults to `cost` and `elapsed_seconds`; both
that are requested must be present and strictly lower, or the outcome is `no_data` /
`rejected_resource`. Null `AgentRunResult.usage` is `no_data`, never cheaper. Parent
`cost.amount` is used as recorded; parent and `subagent_*` stay unsummed.

Suite YAML may set `stage_graph: stages.yaml` and optional `epsilon`. Omitting `stage_graph`
means no stages, so existing benches stay valid. Frozen bodies belong under gitignored
`data/` (`freeze_dir`, default `data/handoff_freeze`). Do not git-add them.

**[built, offline]:** `prepare_log_for_promote` unwraps caller-supplied filenames from a
complete log (including `files/project_entries`) and writes `handoff.json` only when
`pending` is empty and checksums match. A suite supplies the names. **[planned]:** wiring
that helper into `kestrel stages promote` against a live `data/kosmos_logs/` directory; a
biology margin other than this structural ε; multi-trait split as a suite field; Alex ZIP
claim grading; a Pareto front. Do not multiply quality by 1/`aut.cost` unless a scientist
`AggregationPolicy` exists (none does for this slice).

### Offline DTO evidence extraction

From a Kestrel checkout, run the single-stage fixture with a fresh local output directory:

```bash
for variant in clean wrong_quote reformatted; do
  PYTHONUNBUFFERED=1 python -m examples.dto_offline_pilot \
    --out-dir data/dto_offline_pilot --variant "$variant"
done
```

`examples/dto_offline_pilot/stages.yaml` declares `evidence.json` as the handoff.
`extraction.artifact.json` supplies the synthetic passage and points to `reference.json`.
The example writes the original submission to `<out-dir>/<variant>/outputs/` and verifies
its SHA-256 when freezing it under `<out-dir>/<variant>/data/handoff_freeze/extract_evidence/`.
Each invocation prints the `file.json_score` metric result for the frozen file.

The fixture scorer requires an exact match of the parsed `source_id`, `trait`, and verbatim
`evidence_quote` fields, with no missing or extra fields. The clean control scores `1`.
Replacing only the quote with an irrelevant sentence from the same passage scores `0`.
Changing only JSON whitespace and field order leaves the score at `1`. These checks measure
fixture fault detection and formatting invariance; they do not measure real extraction
quality, resource use, downstream behavior, or access isolation for an untrusted process.

## Schema versioning

No `kestrel.bench_run` version bump: usage hangs off `AgentRunResult` with defaults, and
`aut.*` metrics appear in the existing metrics map. `kestrel.usage_snapshot/v1` is its own
document schema (`kestrel schema usage`). Child spans are `kestrel schema child-span`.
Handoffs are `kestrel schema handoff`; stage graphs are `kestrel schema stage-graph`.

## Child spans [built, offline fakes]

Spans are **AUT telemetry**, emitted at dispatch (`SpanLog.append` / `KosmosAgentUnderTest.emit_span`).
Stage labels come from `AgentSpec.span_vocab` and AUT emit. `kosmos_logs` is a raw GET dump.
Fellows: declare roles on `AgentSpec.span_vocab`; implement emit in the thing that launches
children. Role is not recovered from Heron query text.

Join rules: unique by `execution_id`; USD from usage rows only; unlabeled children stay
`unknown` and are not dropped; parent session row is not a child unless explicitly emitted;
`subagent_*` is ignored (sibling sessions overlap). Unknown role is valid. Missing span ≠ $0.
Missing usage is `null`, never zero. Empty spans with known child USD → `coverage_usd = 0`.

Paid Kosmos still defaults to **$5** until the suite sets `usd_cap`. There is **no**
library path that means unlimited. A larger cap is suite `usd_cap` plus wall plus cancel;
it is not a billing kill-switch.

Python-only submitter **[built, fakes]**: attachments (`store_file_content` +
`data_storage_ids`, paths stripped from the chat prompt), child `execution_id`s labeled
`role=unknown` when they appear, optional `attrs.agent`, unique USD cap, `--max-children`.
Named `extract`/`verify`/`deep_dive` still need a structured `send_message.role` **or** a
`kestrel_spans.jsonl` ledger (first-prompt hint plus optional `--span-addendum` same-session
line; harvest ingest **[built]**). Role is not recovered from Heron query text. The CLI probe
artifact is `tests/fixtures/kosmos_probe/artifact.json` (`review=None`) with `probe.json`
(`{"probe": true}`). The $5 paid default is a safety cap.
