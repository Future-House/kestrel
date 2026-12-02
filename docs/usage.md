# Kestrel usage

Install Kestrel from the [README](../README.md#install), then choose a workflow:

- [Design an evaluation](#design-an-evaluation): Turn a recipe into a verified artifact.
- [Run an agent](#run-an-agent): Score an agent against an artifact and record resource use.
- [Review results](#review-results): Inspect recorded runs or exchange expert reviews.

For import, creation, export, stage tasks, and manifest fields, see [Pipelines](pipelines.md).
The [architecture](architecture.md#evaluation-flow) explains which records and permissions each step owns.

## Design an evaluation

Start with the capability you want to measure, the task inputs the agent may see, and a
reference and grader you can defend. Use `kestrel schema recipe` to inspect the format and
follow the offline example below to lock, replay, and check a recipe. Use `kestrel review show`
to inspect verifier findings and `kestrel review approve` or `kestrel review reject` to record
a scientist's decision when review is needed. Recipe approval determines whether an artifact
can run; it is separate from [reviewing results](#review-results).

### Bring your own designer: Pi in Zed

Use the supplied draft to run this synthetic table example offline, or have Pi draft the
recipe in Zed if you have an authorized model. Kestrel locks and replays the recipe, verifies
it, and scores a separate deterministic agent under test (AUT). The [CLI reproduction](integration-experiments.md#byoh-cli-reproduction)
tested recipe replay and grading, not Pi in Zed or scientific validity.

1. Install `fhkestrel` from the checkout in a fresh environment (`python -m pip install .`,
   no extras). If you want Pi to draft the recipe, open a scratch project in Zed and select
   your existing Pi agent in the Agent Panel, or run `pi` from Zed's integrated terminal.
   Give Pi the brief below and point it to `kestrel schema recipe`. Use an authorized model;
   the offline Kestrel commands require no credentials.
2. Review Pi's `draft.yaml` against the brief, or save this example as `draft.yaml` for the
   CLI-only workflow:

   ```yaml
   schema_version: kestrel.recipe/v1
   recipe_id: table-mean-v1
   case_id: table-mean
   author: {kind: fixture, name: offline-example}
   sources:
     - source_id: measurements
       kind: inline
       provenance: synthetic_fixture
       license: CC0-1.0
       original_grading: {kind: numeric_tolerance, params: {abs_tol: 0.001}}
       rows:
         - {id: sample-a, measurements: '3,7', mean: 5}
   builds:
     - source: measurements
       map:
         id_field: id
         prompt: Return the arithmetic mean of the measurements in mg as a number only.
         context: {measurements: '{measurements}'}
         reference_field: mean
         family: table_summary
       grader: {kind: numeric_tolerance, params: {abs_tol: 0.001}, preserves_source_semantics: true}
   ```

   **Brief for Pi:** Draft `draft.yaml` in `kestrel.recipe/v1` format for case `table-mean`.
   Use the inline CC0-1.0 synthetic row `sample-a`, with `measurements` set to the string
   `3,7` and the numeric reference `mean: 5` (mg). Map only the measurements into task
   context and ask for the arithmetic mean in mg as a number. Preserve the source's
   `numeric_tolerance` grading with `abs_tol: 0.001` mg. Use no Python recipe steps; record
   your actual author information. Do not write an artifact or approval yourself. After the
   operator accepts the draft, run the Kestrel commands below and report the review status,
   task digest, and grades.
3. The operator supplies `fixture_aut.py` in the command directory. This trusted Python
   adapter reads the public `TaskInput` only. The `defect` control returns the sum rather
   than the mean. Keep this file and the output directory under operator control for a
   real study; never import Python supplied by an untrusted designer into the verifier.

   ```python
   from statistics import mean

   from kestrel.models import AgentResponse, TaskInput


   class MeanAgent:
       name = "fixture-mean"
       version = "1"

       def run(self, task: TaskInput) -> AgentResponse:
           values = [float(x) for x in task.context["measurements"].split(",")]
           return AgentResponse(answer=str(mean(values)))


   class DefectAgent(MeanAgent):
       name = "fixture-sum"

       def run(self, task: TaskInput) -> AgentResponse:
           values = [float(x) for x in task.context["measurements"].split(",")]
           return AgentResponse(answer=str(sum(values)))
   ```
4. Once the draft is accepted, run the following from a fresh command directory containing
   the draft and the trusted adapter, using the base environment from step 1. In a personal
   demo Pi can invoke these commands with your permission. For an untrusted designer, copy
   only the reviewed recipe to a separate operator-controlled environment; Pi must not be
   able to alter verifier inputs, outputs, or approvals there.

   ```sh
   set -eu
   export KESTREL_SKIP_DOTENV=1 PYTHONUNBUFFERED=1
   kestrel recipe lock draft.yaml --offline --out locked.yaml
   for replica in a b; do
     kestrel recipe replay locked.yaml --offline --sandbox none --out "$replica.json"
     kestrel review show "$replica.json"
     # Proceed only when review show reports verified and runnable: yes.
     PYTHONPATH="$PWD" kestrel run-agent --artifact "$replica.json" \
       --agent python:fixture_aut:MeanAgent --out "$replica.run.json"
   done
   PYTHONPATH="$PWD" kestrel run-agent --artifact a.json \
     --agent python:fixture_aut:DefectAgent --out defect.run.json
   ```

   ```python
   # Run with the same Python environment, from the directory containing the outputs.
   import json
   from pathlib import Path

   from kestrel.models import EvaluationArtifact
   from kestrel.recipes import artifact_task_digest


   def digest(path):
       return artifact_task_digest(EvaluationArtifact.model_validate_json(Path(path).read_bytes()))


   def grade_rows(path):
       run = json.loads(Path(path).read_text())
       assert run["status"] == "complete"
       keys = ("task_id", "status", "score", "passed", "detail")
       return [tuple(row[key] for key in keys) for row in run["results"]]


   assert digest("a.json") == digest("b.json")
   clean = grade_rows("a.run.json")
   assert clean == grade_rows("b.run.json") and len(clean) == 1
   task_id = clean[0][0]
   assert clean == [(task_id, "graded", 1.0, True, "value=5.0")]
   assert grade_rows("defect.run.json") == [(task_id, "graded", 0.0, False, "value=10.0")]
   print(digest("a.json"), clean)
   ```

   Retain `locked.yaml`, the trusted adapter, the artifact and run JSON, and the Kestrel and
   dependency versions. Compare task digests and grade rows, because run timing can differ
   between replays. The replay CLI writes a review record even when checks fail; use the
   record and the `run-agent` review gate rather than treating replay's exit code as approval.
   To use an operator-produced artifact with `kestrel bench`, place it at
   `<imports-dir>/recipe/<case-id>/artifact.json` (keep its recipe URI resolvable), then use
   `kestrel bench run --suite <suite> --designer recipe-import --imports-dir <imports-dir>
   --hf-cache <cache>`. The cache flag enables the offline replay metric, not a mandatory gate.

## Run an agent

For a local run, supply a runnable artifact. Use `--agent toy` for the
[starter recipe](../README.md#quick-start), or pass a trusted Python object or factory as
`--agent python:<module>:<attr>`. It implements `AgentUnderTest.run(TaskInput) -> AgentResponse`
(sync or async). The [integration example](#bring-your-own-designer-pi-in-zed) shows the exact
`run-agent` command with a local adapter. To try the Python example from an installed checkout, run
`python -m kestrel.examples.custom_agent_quickstart --suite tests/fixtures/evaluation_design`.
For LDP, install `.[ldp]` and use `LDPAgentUnderTest`. See [extension points](architecture.md#11-extending-today)
for the adapter contract.

### Agent-under-test usage measurement

The AUT usage layer is separate from the builder budget (`BuilderBudget` / `BudgetMeter` /
`LMIMeter`), which meters the evaluation designer.

### AUT cost cap for scientists [built]

For live Edison or Kosmos runs, install `.[edison]` from the checkout, set
`EDISON_PLATFORM_API_KEY`, and authorize the call with `--allow-paid-api`. Set an explicit
observed-USD threshold (`--max-usd`) and a wall-time limit in seconds (`--max-wall-s`).
This paid probe uses a fixture from the checkout and requests a stop when the first child appears:

```bash
kestrel run-agent --artifact tests/fixtures/kosmos_probe/artifact.json --agent kosmos \
  --allow-paid-api --max-usd 5 --max-wall-s 240 --cancel-when-child
```

When limits are omitted, suite runs can set `agent.kwargs.usd_cap` and `timeout_s`, and the
adapters read `KESTREL_AUT_MAX_USD` and `KESTREL_AUT_MAX_WALL_S` as fallbacks. The default USD
threshold is $5. These limits apply to the AUT, separate from the builder's `BuilderBudget`.

When the cap trips, Kestrel requests `cancel_task` for known trajectory IDs and skips
remaining local tasks (`not_run`). For an Aries session, Kestrel uses chat interrupt because
session IDs are not trajectory IDs.
Kosmos trips the cap on the **unique-by-`execution_id` sum** of this Aries session plus
**this-project** child `executions[].cost_usd` (many small children together). It does **not**
use `subagent_*` or sibling sessions that share a persona tree. That is still **not an invoice
hard stop**: polling cannot abort an in-flight token stream, and usage often stays **zero
until the job finishes**. Pair `--max-usd` with `--max-wall-s`, optionally
`--stop-if-usage-unposted`, and for a small probe `--cancel-when-child` / `--max-children`.

### Usage records [built, offline tests]

- Schema `kestrel.child_span/v1`: AUT-emitted child `execution_id` labels (`role` may be
  `unknown`; optional `unit_id` / `outcome` / times / scalar `attrs`). Joined to usage
  unique-by-`execution_id` (`join_spans_to_usage` → `kestrel.span_coverage/v1`). Allowed
  roles are on `AgentSpec.span_vocab`, not pipeline-specific stage names in Kestrel core. `SpanLog`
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

#### Offline test coverage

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

### Edison as agent under test [built, offline fakes]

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

#### Optional SQL usage

Install `fhkestrel[sql]` and set `KESTREL_SQL_DSN` to a PostgreSQL connection string for a
read-only database account. Export it or add it to the CLI's local `.env`; the checkout's
[`.env.example`](../.env.example) lists the variable. The CLI loads the nearest `.env` from
its working directory or a parent, and exported values take precedence. If you have only a
username and password, ask the database owner for the replica host, port, database name,
TLS settings, and any network requirements. Do not commit the connection string.

Run `kestrel runs sql-usage-check` before fetching usage. It checks that the driver loads,
the connection string parses, and the PostgreSQL session opens. It verifies recovery mode
and `transaction_read_only` inside a read-only transaction without querying `job_events`.
A successful check does not establish permission to read `job_events`.

If the database owner requires Cloud SQL Proxy, use the owner-supplied replica instance
connection name. Reuse a proxy already serving that replica or start one in a separate
terminal with `cloud-sql-proxy --address 127.0.0.1 --port PORT INSTANCE_CONNECTION_NAME`,
replacing the placeholders and choosing an unused port. Use the proxy's loopback address
and port in `KESTREL_SQL_DSN` with the database and TLS settings supplied by the owner.
A listening port confirms only the local bind; the proxy can still fail to connect upstream.

- If Kestrel reports a malformed DSN, correct the PostgreSQL URI or conninfo syntax. If
  the connection is refused, check the configured host and port and whether the listener is running.
- If the connection drops before login, inspect the proxy log entries for that attempt.
  The PostgreSQL client cannot tell whether the proxy failed to refresh a cloud credential,
  was denied Cloud SQL access, or failed to reach the upstream endpoint. If the proxy is using
  local user Application Default Credentials (ADC), you can check token acquisition from the
  same environment with `gcloud auth application-default print-access-token >/dev/null 2>&1`.
  Run `gcloud auth application-default login` yourself only if user ADC is missing or expired.
  A token does not prove Cloud SQL access; if the proxy reports an IAM denial, ask the owner
  to verify the proxy identity's access to the replica. Keep raw logs and credentials private.
- If PostgreSQL rejects login, check the database account and access rules. A query failure
  after login is a separate issue; verify that the read-only account can query `job_events`
  on the replica if the usage fetch fails after the preflight succeeds.

The usage query filters by execution ID, execution type, and `LLM_USAGE`. Each transaction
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

#### Aries / heron usage shape [built]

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

### Kosmos / Aries chat AUT [built, offline fakes]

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
collect an observation on reattachment. Live access requires `.[edison]`,
`EDISON_PLATFORM_API_KEY`, and `--allow-paid-api`. With explicit IDs, supply both limits.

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

Complete log is **those files**, not `AgentResponse.answer` and not a grader score. Metadata
holds `kosmos_log_dir`, session/project/persona ids, child ids, `n_executions` — not full
`agent_state`. Thin `AgentResponse.trace` repeats that index. A 403/404 on a child is an
`errors[]` row in the manifest; no invented trace.

The Kosmos watchdog checks the scoped USD total once because `child_cost` is already included in
that total. A stop requests chat interrupt and child cancellation and skips remaining local tasks;
provider work can continue after a stop request.

### Planned or unsupported watchdog behavior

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
| Live stage-level span instrumentation and scientific grading of file outputs | **[planned]** |
| Live promote from `data/kosmos_logs/` into the next task attachments | **[planned]** (offline freeze/promote is **[built, toy]**) |
| Run a pipeline package stage on Kosmos from the CLI | **[planned]** (`kestrel pipeline stage-task` compiles the `TaskInput`; upload and send tested with a fake client only; see [pipelines](pipelines.md#kosmos-stage-tasks)) |
| Trace diagnostics (repeated searches, retry loops, duplicate ownership, growing context) | **[planned]** as `AgentResponse.trace`. Heron `get_task(history=True, verbose=True)` **does** return `agent_state` step lists on this account; Kestrel stores **length + ids only** on `AgentResponse` and the **full JSON** under `data/kosmos_logs/`. Application ZIP artifacts are not a trace source. |
| Claim-text matching vs an expert-reviewed archive | **not implemented** (structural `FileJsonScore` / `extra.score_fn` is the current path; `citation_verified` is a pipeline flag) |
| Resource use per independently validated claim | **[planned]** once a quality denominator exists |
| Live Kosmos on a consuming suite | gated by `--allow-paid-api` and a named USD/wall cap |

### Spliced stages [built, toy]

Use this when a working pipeline is too expensive: freeze stage *k* files, attach them to
the next task, and accept a candidate only if quality stays within ε of a **reference arm**
and resource is strictly better. The reference is a working run, not scientific gold.
See [Compare instruction variants](pipelines.md#compare-instruction-variants) for how to
compile and grade a candidate while keeping the grader and inputs fixed.
The consuming project designates its working reference. To measure repeatability,
register the same-configuration attempts and comparison before spending. `--repeats N`
and repeatable `--artifact` run sequentially. Without a scientific project and experiment,
`run-agent` uses `results/batches/`. Its working harvests go in `harvests/` unless
`--complete-log-dir` is set. `--out-dir` writes a second
copy of the per-replicate `AgentRunResult` JSON and `batch.json`
(`kestrel.batch_run/v1`): mean, sample stdev, min, max, and range for `file.json_score`,
grader mean score, cost, token subtotal, and wall time, plus whether pass/fail agrees.
Report those resource statistics with their coverage. `--max-usd` and `--max-wall-s`
apply to each session as watchdog thresholds.
`--max-batch-usd` caps the sum of observed provider USD for the command; remaining
replicates are skipped (`skipped_*` rows). Default `--stop-on-incomplete` skips the rest
after a timeout or per-run cap trip. Unknown cost is not treated as under the batch cap.
Spread describes observed outcomes under the recorded configuration. It does not attribute
variation to a prompt or attachment. `{replicate}` is a complete-log id field (default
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

**[built, offline]:** `prepare_log_for_promote` uses the configured filename to find
manifest candidates in a complete log, including `files/project_entries`. It writes
`handoff.json` only when one distinct candidate has an empty `pending` list and all
required file checksums match. It also checks the expected stage and any declared
session ID when the caller supplies those expectations. **[planned]:** wiring
that helper into `kestrel stages promote` against a live `data/kosmos_logs/` directory; a
biology margin other than this structural ε; multi-trait split as a suite field; Alex ZIP
claim grading; a Pareto front. Do not multiply quality by 1/`aut.cost` unless a scientist
`AggregationPolicy` exists (none does for this slice).

#### Grouped unattended acquisition [built, offline-tested]

Pass `--project`, `--experiment`, and optionally `--experiment-run` to place a new
`run-agent` acquisition in `results/projects/<project>/experiments/<experiment>/runs/<run-id>/`.
Use `--experiment` for the study and registration revision. Omit `--experiment-run` to use
an acquisition ID in compact UTC, such as `20261201T000743Z`. If that ID already exists under
the experiment, Kestrel adds `-02`, `-03`, and so on. Explicit IDs are plain slugs and cannot
be reused. `run-agent` prints the reserved directory as `acquisition=`. Provider persona,
project, and session IDs stay in the captures. The run directory contains
`batch.json`, input snapshots in `inputs/`, and per-attempt results and captures in `attempts/`.
The catalog reads both grouped and legacy records. A caller can pass a registration JSON
object with `--experiment-registration`; Kestrel keeps its original bytes as
`registration.json` at the experiment level and rejects a different registration for that ID.

For a one-task unattended stage with `extra.handoff_file` and `extra.freeze_files`, add
`--require-handoff`. Kosmos checks that the source and companions are present and validates
stage and session identity where supplied, empty `pending`, and companion checksums before
counting a success. When an acknowledged app gate appears without a valid handoff, Kestrel
can send one same-session continuation. A second distinct acknowledged gate without a
valid handoff is incomplete. The session wall watchdog measures the live session through
handoff detection; reported `elapsed_seconds` also includes setup and log collection. A
validated handoff establishes the stage output, not provider termination or scientific
agreement.

With `--require-handoff`, `--repeats N` targets *N validated handoffs per case* and
`--max-replacement-attempts M` (default zero) permits at most *M extra launches per case*.
Use replacements only if the experiment registration allows them. Kestrel can replace an
observed handoff failure, such as a second acknowledged app gate; it stops on an ambiguous
dispatch, a watchdog stop, an unposted cost under the batch threshold, or exhaustion of the
replacement allowance. Paid acquisition requires explicit positive session USD, session wall,
and batch USD thresholds. The thresholds remain watchdog limits, not billing guarantees.
`batch.json` retains failed and skipped attempts and the command exits unsuccessfully if the
handoff target is unmet. Report yield over all attempts separately from agreement among
validated handoffs. `launch.json` records the outcome of persona and project creation, named
attachment uploads, and chat dispatch without storing the request body. With
`--continue-on-setup-timeout`, a timed-out setup step before any dispatch consumes its planned
attempt slot, but the batch may continue. A dispatch timeout with unknown disposition still stops
the batch; Kestrel does not resend it.

#### Acquisition retention [built, offline-tested]

Grouped runs write `acquisition_state: running` while collecting attempts. When the command
finalizes, it marks the acquisition `published` if every case meets its completion target
and the batch did not stop for unposted cost. Other finalized acquisitions are `diagnostic`.
Scientific scores do not determine this state. Published acquisitions retain all indexed attempts,
including failed attempts and replacements. Older batches without `acquisition_state`, or
acquisitions with an unreadable index, are `unclassified` and require manual review.

```bash
kestrel runs acquisitions
kestrel runs acquisitions --all
kestrel runs prune results/projects/PROJECT/experiments/STUDY/runs/ACQUISITION
kestrel runs prune results/projects/PROJECT/experiments/STUDY/runs/ACQUISITION \
  --approve APPROVAL_SHA256
```

The catalog shows published datasets by default. The first `prune` command prints the
exact directory, indexed spend, attempts without posted cost, and references found in local
`manifest.json`, `batch.json`, and `registration.json` records. Review external dependencies
separately. The `--approve` command recomputes the plan and removes only the named diagnostic
acquisition when the digest matches and no dependent or unreadable records block cleanup.
Kestrel never prunes a published acquisition or one without a finalized diagnostic state.

#### Synthetic evidence-extraction check

A synthetic test freezes `evidence.json` as a stage handoff, verifies its SHA-256 digest,
and applies `file.json_score` against a fixture reference. The [Python quickstart](#run-an-agent)
shows a separate synthetic workflow: it constructs and validates an evaluation, runs a toy
Python agent, and measures a planted defect and a no-op control.

The fixture scorer requires an exact match of the parsed `source_id`, `trait`, and verbatim
`evidence_quote` fields, with no missing or extra fields. The clean control scores `1`.
Replacing only the quote with an irrelevant sentence from the same passage scores `0`.
Changing only JSON whitespace and field order leaves the score at `1`. These checks measure
fixture fault detection and formatting invariance; they do not measure real extraction
quality, resource use, downstream behavior, or access isolation for an untrusted process.

#### Compare a stage with an existing coding agent

Run the CLI directly from the consuming project or give an existing coding agent access to
that project's development workspace and the `kestrel` CLI. This workflow does not require
Kestrel's chat API. Refer the agent to the project's evaluation artifacts, stage instructions,
and registered comparison rule. Start with saved handoffs to verify what the current grader
measures. Use a separate package copy for one proposed edit, and ask the scientist to review
the diff, scope, and budget before executing it in the existing harness.

Grade both arms on the same inputs and keep the metric, usage, and failure records. Use the
[package workflow](pipelines.md#compare-instruction-variants) to pin the edit and inputs.
Keep confirmation cases in a separate reviewer-controlled workspace. A scientist reviews the
paired confirmation and downstream outputs before promotion. For live Kosmos execution,
install `.[edison]` from the checkout and follow the [usage cap instructions](#aut-cost-cap-for-scientists-built).

#### Offline prompt improvement with GEPA

From a Kestrel checkout, run the synthetic comparison with GEPA 0.1.4 and a scripted
reflector. It makes no model calls. Choose a new output path:

```bash
python -m pip install -e '.[gepa]'
out=$(mktemp -d)/comparison
python -m examples.dto_offline_pilot.improvement --out-dir "$out"
```

Open `$out/report.md` for the arm-by-arm checks and `$out/report.json` for source, trait,
quote, and field checks, usage records, input checksums, and links to frozen handoffs. GEPA's
candidate history is in `$out/gepa.json`. The fixture records local elapsed time; provider cost
and tokens are unavailable. The second case runs after selection against the pinned candidate;
it is public, so it tests the confirmation path rather than blind scientific confirmation.

For a real stage, copy the baseline package and pin the prompt edit in a separate directory.
Keep the same stage inputs, grader, and resource limits across arms. Register minimums and
reviewed failure messages before search. In Python, call `kestrel.integrations.gepa.optimize_text`
with a mapping of **development-only** case IDs to trusted `(candidate_text, case_id) ->
Iterable[MetricResult]` callbacks. Have each callback invoke the existing harness, persist its
run and all metrics, and return explicit missing/error statuses when a check cannot be scored.
The adapter releases only declared metric values and statuses and reviewed correction strings.
The caller supplies the reflection callable and positive limits on evaluation and reflection
calls. An evaluator exception stops search; use explicit metric statuses for expected missing
or failed outcomes. A live callable additionally needs authorization, provider and executor
budgets, and timeouts.

Use a separate reviewer-controlled workspace for confirmation. Do not mount reserved cases,
answer keys, or unrestricted credentials in the optimizer or candidate runner. Test both actors'
access before confirmation, and audit logs and feedback for disclosures. Freeze and compare the
candidate with the same baseline on reserved cases and check the downstream output. Treat a
ranking as a proposal for review; approve promotion separately under the registered rule.

### Child spans [built, offline fakes]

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

### Schema versioning

No `kestrel.bench_run` version bump: usage hangs off `AgentRunResult` with defaults, and
`aut.*` metrics appear in the existing metrics map. `kestrel.usage_snapshot/v1` is its own
document schema (`kestrel schema usage`). Child spans are `kestrel schema child-span`.
Handoffs are `kestrel schema handoff`; stage graphs are `kestrel schema stage-graph`.

## Review results

Use the [CLI or Python](#inspect-local-runs-and-usage) to inspect grades and resource use.
Use [expert review](#expert-review-and-trace-annotation) for rubric scores and trace comments,
or the optional HTTP API to read the same local records from another client.

### Local HTTP API

Install `.[api]` from the checkout to use HTTP in addition to Python and the CLI. Start the
server in one terminal and inspect it from another:

```sh
kestrel serve --runs-dir results
curl -fsS http://127.0.0.1:8765/api/health
curl -fsS http://127.0.0.1:8765/api/run-catalog
```

The server binds to loopback and defaults to read-only, without a workspace or chat. Route and
schema descriptions are available at `/api/openapi.json`. An external browser client can use an
explicit `--dev-origin` loopback HTTP origin. Ctrl+C closes open event streams; other requests
have up to five seconds to finish. Background job subprocesses are managed separately.

For workspace operations and offline chat, initialize a project workspace, configure the actor
for scientific approvals, then explicitly enable writes and replay:

```sh
kestrel workspace init ./review-workspace
kestrel config set actor expert:YOUR_HANDLE
kestrel serve --workspace ./review-workspace --allow-writes --chat replay
```

A workspace supplies its own `results/`, except that the default workspace in a Kestrel checkout
uses the checkout's `results/`. Existing workspaces with only `runs/` still use that directory. Send JSON writes with the `X-Kestrel-Token` header using `csrf_token`
from `GET /api/session`; keep the token local. Inspect request and AgentSpec files and diffs
before editing. For variant proposals, edits, and approval or rejection, use `kestrel variants`
or the workspace API; approval records retain the named actor. Use `kestrel review show` to
inspect recipe verification findings and `kestrel review approve` or `reject` for the recipe gate.

For chat, `GET /api/chat` lists capabilities and replay scenarios. `POST /api/chat/sessions`
selects `mode` (`workspace`, `design`, or `analysis`) and optionally a replay `scenario`. Send
client events to `POST /api/chat/sessions/{session_id}/messages`; read the event stream at
`GET /api/chat/sessions/{session_id}/events`. Use `kestrel schema chat-events` for message types.
Chat can draft suggestions but cannot approve them. Live LDP or Pi chat requires `--allow-chat`
and `budget_confirmed: true` when opening the session; replay requires no provider.

### Inspect local runs and usage

Use `kestrel runs list --runs-dir results` for benchmarks and `kestrel bench report --run RUN_ID
--runs-dir results --no-write` for per-dimension comparisons and variant effects. From Python,
`kestrel.models.run.load_bench_run` validates a decoded `run.json`, and `kestrel.api.store.RunStore`
loads recorded runs and results without the HTTP extra. Use `BenchRun.metrics` and
`BenchRun.detections` for case-level values, statuses, effects, and intervals; use `batch.json`
for comparisons across standalone replicates. Plot variants only with their recorded effect,
interval and threshold, and distinguish missing or ungraded cases from zero. New runs use
`results/` by default. Pass `--runs-dir runs` to read a catalog stored in the older `runs/` root.

`GET /api/run-catalog` also lists indexed batches and Kosmos runs. For ungrouped captures,
`results/kosmos/<persona>/<project>/<session>/<run-id>/` has `run.json`, a `provider/` capture,
and `evaluation.json` when recorded. `kestrel kosmos migrate` inventories legacy captures;
`--apply` moves them into the catalog and updates batch indexes without contacting Edison.

Read `GET /api/runs/{run_id}/review` for an allowlisted projection of recorded measurements
and trace evidence, or `GET /api/runs/{run_id}/trajectory-history/{trajectory_id}` for paged
previews of saved state. The original local files retain the complete state. Conversation
bodies may be sensitive. A task's measurements belong to its recorded scope: cost does not
propagate to messages or tool calls, and elapsed time from harvest timestamps requires both
endpoints with time zones.

Read `GET /api/usage`, `/api/usage/harvest?key={relative_directory}`, and `/api/usage/bench/{run}`
for usage summaries and per-execution or per-model breakdowns where available. `--kosmos-logs-dir`
selects a separate local harvest root. The usage endpoints omit raw conversation and tool
payloads; identifiers, counters, and relative paths can still be sensitive. Recorded project,
provider job, run, and session IDs do not identify a fellow or a scientific stage. `executions[]`
means usage membership; `project_task_ids` means project membership. Task parent fields are
recorded references, not inferred dispatch. See the offline execution graph below for other
evidence types.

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

Benchmark usage shows reference, variant, and task snapshots from the result files in
`<run>/agent_runs/<case>/<designer>/`. The projection preserves recorded scope, source,
completeness, child overlap, currency, and cost kind (including estimates). Edison snapshot
model rows can cover several executions without execution IDs; use the harvest breakdown
for per-execution attribution when available. Run and task snapshots are not added together
or to harvest costs because their scope can overlap. Provider-reported LLM cost is not
billed cost and does not measure scientific quality.

### Expert review and trace annotation

Use `kestrel review` for workbook exchange and summaries, or `kestrel.reviews.service.Reviews`
for Python review and annotation. **Lite** presents task outputs and context for rubric scoring.
**Verbose** includes identifying trace evidence and supports unscored native annotations.
Review access does not restrict access to other run data; share only the selected packet with
reviewers who should not see the full run.

For native JSON review, send the following requests to a [write-enabled local API](#local-http-api)
under `/api/runs/{run_id}/expert-review/native`:

1. `POST /open` with `mode` and optionally `rubric: [study_id, version]` and `selection`. To register
   an approved rubric, first export it with `kestrel review` using the same runs directory.
2. `GET /{review_id}/evidence/{item}` returns the complete recorded item. Use `?artifact=N` for
   a numbered attachment, and `GET /{review_id}/entries/{item}` for matching saved human entries.
3. `POST /preview` with `review_id`, `review_date` (ISO calendar date), and `rows` containing
   `item`, `criterion`, and `score`. Use `item_comments`, a map from alias to comment, to annotate
   items. For Verbose, omit the score rows. The server uses the configured actor or local account.
4. `POST /confirm` with the unchanged payload and the preview's `confirmation` token. If source
   evidence changes, open a fresh snapshot and review it again.

Create a study rubric as JSON. The following draft uses two ordinal score codes:

```json
{
  "schema_version": "kestrel.rubric/v1",
  "study_id": "output-quality",
  "version": "draft-1",
  "status": "draft",
  "criteria": [{
    "id": "support",
    "instructions": "Assess whether the supplied evidence supports the main conclusion.",
    "scale_type": "ordinal",
    "scale": {"0": "Unsupported", "1": "Supported"},
    "allow_missing": true,
    "allow_not_applicable": true
  }]
}
```

A custom draft passed to the CLI requires `--allow-draft`. For production, the
researcher reviews the instructions, score definitions, and applicability, then sets
`status` to `approved` and records their name or ID in `approved_by`. Use a new `version` whenever
registered content changes, including when promoting an exported draft to approved. Kestrel uses
study and version identifiers to validate returned workbooks and keep summaries from joining
responses collected with different rubrics. Use
`scale_type: "nominal"` for unordered categories. Score codes are text; `missing` and
`not_applicable` are separate responses when the criterion allows them.

```sh
kestrel review export RUN_ID --rubric rubric.json --allow-draft --mode lite --out review.zip
kestrel review import review.xlsx
kestrel review import review.xlsx --confirm PREVIEW_TOKEN
kestrel review summary output-quality APPROVED_VERSION
kestrel review submission SUBMISSION_ID
```

Use `--runs-dir` when the runs are outside `results/`, and use the same directory on export and
import. If verbose trace evidence comes from the API's separate `--kosmos-logs-dir`, pass the
same directory with `--harvest-root` on the CLI. Keep the local export manifest with the runs;
the ZIP does not contain the source mapping and an unrelated Kestrel store cannot import it.

- **Lite** uses the recorded task answer, code, and citations plus matching prompt, options,
  context, and readable local task attachments. Benchmarks use their stored evaluation
  artifacts. New batches store task artifacts under `inputs/`; older batches can use a matching
  artifact under the runs directory. A provider archive uses its `evaluation.json` if present
  and can recover context from a matching batch. A standalone conversation is not classified
  as a final output. Missing results, context, and inaccessible attachments are reported.
- **Verbose** adds whole recorded task responses and trace indexes, provider message records
  including tool calls, and available trajectory and history files. It preserves sensitive
  contents and identifying metadata, so inspect the package before sharing it.
- **File deliverables** can be listed as `stage_outputs` or `final_outputs` in the optional
  evidence selection JSON (native API `selection` or CLI `--evidence`). Use the same selection
  when comparing native and workbook responses.
  Each entry identifies a reviewable output with
  `path`, `label`, and `context`, and can declare `inputs` with `path` and `label`. Paths are
  relative to the runs directory; stage handoff manifests and context-only transport files are
  not deliverables. Do not designate them as such. For example:

  ```json
  {
    "stage_outputs": [{
      "path": "study-run/outputs/stage-report.md",
      "label": "Stage report",
      "context": "Check the report against the supplied input data.",
      "inputs": [{"path": "study-run/inputs/data.json", "label": "Input data"}]
    }]
  }
  ```

  If a run lacks recorded task context but you have a matching `EvaluationArtifact`, place it
  inside the runs directory and set `task_artifact` to its relative path. Kestrel matches its
  artifact and task IDs before using it. The exporter does not follow symlinks or copy from
  outside the configured roots. File checksums pin the bytes present at export; they do not
  establish that those bytes were present during execution.

Lite omits stored model, harness, agent, and automated judge fields and uses randomized
item aliases in both native review and workbooks. It does not scan task context, output text,
or artifact bytes for identities.
Before sharing a ZIP, verify its contents are suitable for the reviewer. Binary artifacts with
unrecognized extensions are packaged as `.bin`; CSV and TSV artifacts are packaged as `.txt`
so they do not open as spreadsheets by default. Their bytes are unchanged.

Extract the full ZIP and keep `review.xlsx` beside `evidence/` so the relative links resolve.
The **Evidence** sheet shows previews and unavailable files; linked files contain full evidence.
Enter the reviewer name or ID and date on **Package**, then add scores and comments on **Review**.
Leave identifiers and the **Rubric** and **Evidence** sheets unchanged. Return the XLSX alone
(up to 12 MiB). A preview reports incomplete rows and invalid cells before confirmation. The
preview also rejects unknown packages, duplicate item/criterion rows, changed source evidence,
and duplicate submissions. A confirmation must use the same workbook bytes. It can save partial
reviews and row errors explicitly; these do not count as valid scores. Kestrel rechecks its local
sources, but cannot verify what was opened or whether the reviewer modified external ZIP files.

Summaries report responses, unscored status counts, and score distributions by item, evidence
revision, and criterion. Missing includes unanswered rows, omitted rows, and permitted `missing`
responses. Inapplicable and invalid scores have separate counts. The latest human revision
for the same case-insensitive reviewer ID wins at that scope; earlier submissions remain
readable. Human pairwise exact agreement appears only with at least two valid scores. It is
unadjusted for chance and treats all score differences alike, including ordinal scores.

`kestrel review judge EXPORT_ID --replay RESPONSES_DIR --model MODEL_ID` applies the same
approved rubric to the evidence of a lite export using recorded model responses. Replay files
are named `<sha256(prompt)>.txt`; `kestrel.reviews.judge.judge_prompt` builds the prompt. Each
response is a JSON array with `criterion`, `score`, `comment`, and `evidence` (verbatim excerpts).
Unusable artifacts, excessive prompt size, model failures, and invalid rows are recorded as
errors rather than given zero scores. The summary keeps model judgments separate from human
submissions; excerpt checks are not independent expert validation or calibration.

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
