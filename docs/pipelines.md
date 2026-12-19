# Pipeline packages

A pipeline package is a directory of instructions and supporting files that a scientist can
read, copy into another project, or give to an agent harness. Kestrel can import a package
from an existing local project or create a new one, check it, and export a copy. The format
is `kestrel.pipeline_package/v1`. It covers a linear sequence of stages, each starting in a
fresh context.

Status: import, creation, validation, pinning, export, stage-task compilation, and the
stage/pipeline runner (`run_pipeline_stage`, `run_pipeline`, `kestrel pipeline run-stage`,
`kestrel pipeline run`, including deterministic Python stages and Kosmos dev-branch
provenance) are **[built, offline tests]**. Live Kosmos stage runs remain unverified until
executed under an approved budget.

## Layout

```text
<pipeline_id>/
  README.md                portable instructions, generated from the manifest
  SKILL.md                 Agent Skills entry point that points at README.md
  files/                   instruction and supporting files, at their source-relative paths
  kestrel/pipeline.yaml    Kestrel metadata: stages, requirements, pinned sha256 per file
  kestrel/provenance.json  source directory, git commit, source checksums, change log
```

`README.md`, `SKILL.md`, and `files/` are the portable part. They contain no Kestrel-specific
syntax. A person or agent can follow `README.md` without Kestrel installed, if the harness,
packages, services, and credentials listed under "Requirements not bundled" are available.
`kestrel/` is Kestrel metadata that other tools can ignore. The manifest's `harness` field
records the harness the instructions were written for, such as Kosmos. It is not a claim that
the instructions work elsewhere. Kestrel binds a harness in code (see
[Kosmos stage tasks](#kosmos-stage-tasks)); a package contains no harness configuration.

`SKILL.md` follows the [Agent Skills](https://agentskills.io/specification) layout: YAML
frontmatter with `name` (the `pipeline_id`) and `description`, then a short body that defers to
`README.md`. Pi and other Agent Skills implementations can discover it when the directory is
placed in a skills location. Discovery and invocation differ by harness, and a skill does not
enforce stage boundaries or fresh contexts. Kestrel does not rely on `SKILL.md` for execution.

## Manifest

`kestrel/pipeline.yaml` is YAML with duplicate keys rejected. Paths are relative to `files/`.

| Field | Meaning |
|---|---|
| `pipeline_id` | Lowercase letters, digits, and single hyphens; at most 64 characters (Agent Skills `name` rules). |
| `title`, `description` | Shown in `README.md`; `description` also routes `SKILL.md` (at most 1024 characters). |
| `harness` | Harness the instructions were written for, or `null`. |
| `stages[]` | `stage_id`, `description`, ordered `instructions` files sent as one opening message, `parameters` (`name`, literal `placeholder`), `inputs` (`name` the instructions use, `path`), `consumes` (`stage`, `name` of an earlier stage's output), `produces` (output file names). |
| `include` | Other files to copy, such as an optional submission script. Kestrel never runs them. |
| `requirements` | `services`, `packages`, `credentials` (names only), `environment`, and `data` that are not bundled. |
| `files[]` | `path`, `sha256`, `bytes` for every referenced file. Kestrel writes this list. |

A stage can consume outputs from any earlier stage. There is no field for continuing an
earlier stage's conversation; each stage receives only its instructions, inputs, and consumed
outputs.

`kestrel/provenance.json` (`kestrel.pipeline_provenance/v1`) records `origin` (`import` or
`new`), the creation time, the Kestrel version, and for imports the absolute source path, the
git commit, any copied paths that had uncommitted changes, and the sha256 of each copied file
as it was in the source. Every `kestrel pipeline pin` appends `changes` with before and after
checksums. `kestrel pipeline validate` lists `modified_since_source`, so a modified copy is
not mistaken for the source version. The source path stays in exported copies; remove the
package's provenance before sharing if the local path is private.

## Import an existing project

```bash
kestrel pipeline inspect ../my-project --out my-project.mapping.yaml
# review and edit the mapping: stages, produces, requirements
kestrel pipeline import ../my-project --mapping my-project.mapping.yaml
```

`inspect` writes nothing except the optional `--out` file, which must be a new file outside the
source. It walks the source without following symlinks and skips `.git`, virtual environments,
and caches. It parses Python files with `ast` and never imports or runs them. It proposes one
stage per instruction file whose name contains `prompt`, preferring files a script names. A
stage's proposed inputs are the files its scripts and instruction text name.
Bracketed upper-case tokens such as `[TRAIT_NAME]` become proposed parameters. It reports
skipped symlinks, excluded secret-like paths (contents are not read), referenced but absent
files, files with the same name and different contents, imported non-standard-library modules,
and environment variables read by scripts. The proposal is a starting point. Stage outputs and
external services are not detected and must be declared by hand.

`import` accepts only an explicit mapping (a manifest without `files`). It:

- rejects absolute paths, `.` or `..` segments, backslashes, and secret-like names (`.env*`,
  `.git`, `.ssh`, `*.pem`, `*.key`, `credentials`, `secrets.*`, and similar) in the mapping;
- requires every mapped path to be a regular file inside the source, with no symlink in the
  file or any parent directory, and lists all missing files before writing anything;
- refuses an output root that resolves inside the source, including through a symlink;
- writes to `.kestrel/pipelines/<pipeline_id>` under the current directory, or under an
  explicit `--root`, and refuses an existing directory;
- builds the copy in a staging directory and publishes it only after it validates;
- runs read-only `git rev-parse` and `git status` with `core.fsmonitor` disabled for
  provenance, and otherwise never writes to or executes anything in the source.

After import, the source is not needed to validate, export, or compile a stage. Import
reports requirements the mapping declares and warns about modules, credentials, or environment
variables a copied script uses but the mapping does not declare. Kestrel cannot detect private
data by content; review the mapping before import.

## Create a new pipeline

```bash
kestrel pipeline new table-profile --title "Table profile" \
  --description "Profile a CSV, then summarize it." --stage profile-table --stage write-summary
# edit files/stages/*.md and kestrel/pipeline.yaml; add supporting files under files/
kestrel pipeline pin .kestrel/pipelines/table-profile
kestrel pipeline validate .kestrel/pipelines/table-profile
```

`new` writes one placeholder instruction file per stage. `pin` re-hashes every referenced file,
records the changes, and regenerates `README.md` and `SKILL.md` from the manifest, so edits to
those two files are overwritten. `validate` reports missing files, symlinks and special files,
files under `files/` that the manifest does not reference, checksum changes since the last pin,
and entries outside the package layout (warnings; export omits them). It also warns when stage
instructions name `schema.json` or a file ending in `.schema.json`, `_schema.json`, or
`-schema.json` that is neither declared as an input under that name nor produced by the stage.
This filename check does not resolve dynamically constructed names or validate schema contents.

`examples/pipelines/table-profile/` is a two-stage demo made this way, with synthetic data. Its
`files/scripts/check_profile.py` uses only the Python standard library to check the first
stage's output against the table.

## Export

```bash
kestrel pipeline export .kestrel/pipelines/table-profile ~/projects/study/table-profile
```

Export requires a valid package, a destination that does not exist (including dangling
symlinks), an existing parent directory, and a destination that does not resolve inside the
package. It copies only `README.md`, `SKILL.md`, the two metadata files, and the pinned files,
then validates the copy before publishing it. Export copies instructions and supporting
files, not execution bindings or run receipts.

## Compare instruction variants

Use `kestrel pipeline export` to create a separate candidate copy. Change only the registered
instruction file, run `kestrel pipeline pin` on the copy, and compile the same stage with the
same parameters and upstream handoffs for both arms. Save both manifests with their run records
and compare under the registered grading and resource rules. Keep reserved inputs and grades
outside the candidate workspace.

## Inspect and replay a reviewed handoff

For a local Python consumer, `run-stage` and `run` copy consumed handoff files into a private
temporary directory and verify each copy against the compiled checksum before supplying its
path to the executor. Bundled and runtime inputs are unchanged. The stage receipt records the
frozen source in `supplied_handoffs`, the bytes in `input_checksums`, and the digest of the
manifest that declared them in `upstream_handoffs`. The temporary copies are removed when
execution unwinds; a hard kill can leave files in the system temporary directory. Keep the
native freeze and use a fresh output directory for each attempt because a later run at the
same path can replace the frozen bytes. A supplied copy does not establish that the callable
read it, read all of it, or used it correctly. This evidence is not available for agent
executors or older stage receipts.

`kestrel pipeline handoff-report CONSUMER_STAGE_RUN_JSON ARTIFACT_NAME` reports one supplied
input. `artifact.frozen_bytes_status` and `artifact.manifest_status` check whether the original
references still match on disk; `supplied` and `confirmed_read` describe the execution evidence,
not the current files. Pass `--audit AUDIT_JSON` to join `kestrel audit --json` findings by path
and checksum. Save the audit JSON in its verification manifest's directory so relative evidence
paths resolve correctly. For each finding, use its `status` only for the version identified by
`version_status`. A matching finding may still be `failed`, `unverified`, or `error`.

To review a pipeline output with the `review` extra, use `review export pipeline:RELATIVE_RECEIPT`
with `--runs-dir` and an evidence selection containing `stage_outputs`. The receipt must be a
completed `stage_run.json` under `--runs-dir`, and each selected output must match its receipt
when exported and when the workbook is imported. Pass `--review-submission ID --runs-dir DIR`
to `handoff-report` to compare a saved human submission with the supplied version. `matching`
means the selected file was the primary artifact of a response and its stored digest matches;
`different_version` means the response was about the same path with different bytes. `missing`
means no submission was selected, or the selected submission has no response on that output.
The report includes the original item snapshot, including any reviewed input files, but matching
the primary artifact does not validate companion evidence, the judgment, or reviewer independence.
The report does not search the review store, restore missing bytes, or block advancement.
If the frozen path was reused, recover and verify the older bytes before repeating a check
or rerunning a stage. An explicitly exported review ZIP can contain a copy of its evidence.

### Run the table-profile example

Run from the repository root with Kestrel and its `review` extra installed. The comparison uses
one frozen `column_profile.json` for both summary runs. The same standard-library checker tests
column order, missing counts, and ranges. Compare its verdicts separately from `cost_usd`,
`total_tokens`, and `elapsed_seconds` in the consumer receipts. The local elapsed measurement
covers the Python callable and writing its returned outputs, excluding input staging and the
freeze.

```bash
WORK=$(mktemp -d)
kestrel pipeline export examples/pipelines/table-profile "$WORK/pkg"
cd "$WORK"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$PWD/pkg/files/scripts"
cp pkg/files/checks/kestrel.verify.json .
kestrel pipeline run-stage pkg profile-table --output-dir upstream \
  --executor python:table_workflow:profile_stage
kestrel audit kestrel.verify.json --registry table_verifiers:REGISTRY --json > audit.json
kestrel review export pipeline:upstream/profile-table/log/stage_run.json --runs-dir . \
  --rubric pkg/files/checks/review-rubric.json \
  --evidence pkg/files/checks/review-evidence.json --out review.zip
```

Extract `review.xlsx` from `review.zip`. Check the packaged profile against the CSV, fill in the
reviewer, date, score, and comment, then preview and confirm the import. Use the returned
`submission_id` as `REVIEW_ID` below.

```bash
kestrel review import review.xlsx --runs-dir .
kestrel review import review.xlsx --runs-dir . --confirm "$CONFIRMATION"
```

Prepare a baseline that reads the wrong missing-count key, then fix only that key in a copy. Both
runs consume the original frozen profile, and only `write-summary` runs again.

```bash
kestrel pipeline export pkg baseline-pkg
python - <<'PY'
from pathlib import Path
path = Path("baseline-pkg/files/scripts/table_workflow.py")
path.write_text(path.read_text().replace('MISSING_COUNT_KEY = "n_missing"',
                                         'MISSING_COUNT_KEY = "missing"'))
PY
kestrel pipeline pin baseline-pkg
PYTHONPATH="$PWD/baseline-pkg/files/scripts" kestrel pipeline run-stage baseline-pkg write-summary \
  --output-dir baseline --handoff profile-table=upstream/handoffs/profile-table \
  --executor python:table_workflow:summary_stage
kestrel pipeline export baseline-pkg candidate-pkg
cp pkg/files/scripts/table_workflow.py candidate-pkg/files/scripts/table_workflow.py
kestrel pipeline pin candidate-pkg
PYTHONPATH="$PWD/candidate-pkg/files/scripts" kestrel pipeline run-stage candidate-pkg write-summary \
  --output-dir candidate --handoff profile-table=upstream/handoffs/profile-table \
  --executor python:table_workflow:summary_stage
PROFILE=upstream/handoffs/profile-table/column_profile.json
python pkg/files/scripts/table_workflow.py check-summary "$PROFILE" baseline/handoffs/write-summary/summary.md
python pkg/files/scripts/table_workflow.py check-summary "$PROFILE" candidate/handoffs/write-summary/summary.md
kestrel pipeline handoff-report baseline/write-summary/log/stage_run.json column_profile.json \
  --audit audit.json --review-submission "$REVIEW_ID" --runs-dir . > baseline-handoff.json
```

The baseline check exits 1 because it reports zero missing values for `temperature_c` and `ph`;
the candidate check exits 0. The report links the passing table check and the review to the
profile supplied to the baseline, which isolates the discrepancy to the summary in this example.
The native freeze, stage receipt, audit JSON, and review export already contain the checksums for
a manual join. The report makes the join explicit, including when the same path was later reused.
`tests/test_reviewed_handoff.py` exercises that replacement with identical faulty summary text:
the new profile fails its table check, the summary is faithful to the new profile, and the old
review still applies only to the old profile.

## Kosmos stage tasks

```bash
kestrel pipeline stage-task PKG discovery --param TRAIT_NAME="LDL levels"
kestrel pipeline stage-task PKG write-summary --handoff profile-table=path/to/freeze_dir
```

`stage-task` validates the package and compiles one stage into a `TaskInput`, without any
network call. The prompt is the instruction files joined in order with parameters substituted.
All declared parameters must be supplied and no placeholder may remain. `context.attachments`
lists the stage inputs from the package and, for each consumed output, the file named in that
earlier stage's `handoff.json` (`kestrel.handoff/v1`). The handoff must belong to that stage,
have no pending items, and pin a sha256 that matches the file bytes. The output includes
`input_checksums` for every attachment.

`KosmosAgentUnderTest.run` uploads those attachments and opens a new session with the prompt.
A matching digest in the prior handoff's `outputs[]` verifies the local bytes but does not make the
file readable in the new sandbox. Until Edison can reuse a verified storage entry across projects,
Kestrel uploads declared inputs even when their bytes are unchanged. Only the prior handoff's
`outputs[]` supplies expected carry-forward digests. Upload progress bars are suppressed when
stderr is not a terminal.
`kestrel pipeline run-stage` and `kestrel pipeline run` (and `run_pipeline_stage` /
`run_pipeline`) execute one or more stages using either an agent executor (including
`KosmosAgentUnderTest.from_env` with `--job-name`, `--deployment-suffix`, `--api-stage`,
`--service-uri`, `--deployment-revision`, and `--branch`) or a deterministic Python stage
(`python:<module>:<attr>`), freezing declared outputs into `kestrel.handoff/v1` and recording
per-stage USD, tokens, elapsed time, and provenance (`kestrel.pipeline_stage_run/v1`). Live
Kosmos verification is still pending an approved paid run. Other harnesses (Pi, Claude Code,
Codex) have no Kestrel stage adapter.

### Probe one Kosmos turn

```bash
kestrel pipeline probe probe.txt --api-stage dev --job-name JOB \
  --complete-log-dir NEW_DIR --observation-timeout-s 180 --allow-paid-api
```

The probe sends one message and does not reply to app gates. The observation timeout starts
after dispatch and stops local polling only; it does not cap spend or stop the turn. Add
`--cancel-on-first-child` only with explicit user approval for that invocation: it requests a
parent interrupt and cancellation of observed in-scope workers when the first project child
appears. If the threshold is not reached before the probe exits, no stop is requested.
The legacy `--cancel-when-child` and `--max-children` flags on `kestrel run agent` also require
explicit user approval because they request the same remote mutations.

The last stdout line is JSON. `posted_usd` is the scoped amount posted so far, a lower bound
that can be `null` if unavailable. A zero exit with `outcome: "max_children"` means the probe
reached the cancellation trigger and recorded no request error; `stop_confirmed` remains false
because the parent interrupt is not verified termination. Local timeout, permission errors,
and other failures exit nonzero. After an ambiguous send, inspect `NEW_DIR/launch.json` before
retrying in a new directory.

### Observe a fresh Kosmos stage

A fresh Kosmos stage requires `--allow-paid-api`. If `--observation-timeout-s` is omitted,
`--handoff-source` is required and Kestrel sends no automatic follow-up at an app gate. If
Edison ends the turn without a validated handoff, polling may continue until Ctrl-C because
a missing handoff does not establish turn status. A failed or ambiguous dispatch leaves `log/launch.json`; do not
retry the launch in a new directory until the prior dispatch is resolved. Kestrel refuses a
second fresh launch into the same stage log directory.

With `--api-stage dev`, the Kosmos executor requires `EDISON_DEV_API_KEY` and fails before login
if it is missing. Other stages use `EDISON_PLATFORM_API_KEY`. Kestrel does not read
`EDISON_API_KEY`. `provenance.deployment.api_key_env` records the variable name, and reattachment
selects credentials for the stage in the launch receipt.

`log/monitor.json` records the latest polled message count and scoped worker statuses while
the stage runs. Use `updated_utc` for the age of the last receipt write, including spend and
child updates; it does not establish that the remote turn is still active. After a handoff
validates, the launcher makes one read-only status and usage
refresh, bounded by five seconds and the remaining observation time. `handoff_settle`
preserves the observations at validation and after the refresh, including unposted usage and
whether the refresh completed. `edison_dispatch_status` remains the dispatch response;
`edison_status_at_exit` is null when the session read does not report a status, as with the
public Edison SDK session model. Neither a validated handoff nor a missing status proves
provider completion. After the stage freezes its outputs, `monitor.json` records the same
frozen directory and handoff digest as `stage_run.json`; `pipeline_run.json` indexes the directory.

Per-model stage usage uses scoped rows: USD is `usage.by_model[].cost.amount`, and counts are
under `usage.by_model[].tokens`. `tokens.total` is input plus output when both are present.
If Edison reports a model name without cost or counts, those fields stay null and missing
cost has `kind: "unknown"`; Kestrel does not allocate aggregate cost to individual models.

### Opt-in handoff-gated continuation (heuristic idle proxy)

`run_pipeline_stage(..., handoff_continuation=HandoffContinuationPolicy(...))` and
`kestrel pipeline run-stage --handoff-nudge TEXT --max-handoff-nudges N` (with optional
`--handoff-nudge-settle-s`, default 60s) enable bounded, same-session continuation when
`--handoff-source` is configured. The policy, settle tracker, lock-protected intent journal,
and `SupportsHandoffContinuation` protocol live in `kestrel.execution.handoff_continuation`, so
other agent adapters can reuse the same contract with either an authoritative turn-status gate
or a harness-specific idle proxy. On Kosmos, enabling this policy disables the legacy one-time
app-gate acknowledgment (`_maybe_continue_after_app_gate`) and uses only the caller-configured
nudge message and finite positive limit.

Because `edison-client` (0.18.0 and 0.19.0) exposes no parent-turn execution status endpoint,
this mechanism is gated on a **composite heuristic idle proxy**, not verified provider
completion (`handoff_continuation.completion_gate: "heuristic_idle_proxy"`,
`provider_completion_verified: false`):

1. `get_tasks(project_id=...)` succeeds and every listed project worker is in a terminal status.
2. `get_conversation` succeeds, there is no unanswered `send_message` / `wait_for_subagents`
   dispatch, and the transcript ends on either a plain assistant message or an acknowledged
   `channel=app` gate.
3. The turn fingerprint and worker statuses remain unchanged across `settle_seconds`.
4. Project storage discovery and harvest succeed without artifact-read errors (including GCS
   `signed_url` streaming for entries whose `get_data_storage_entry` payload returns
   `content: null`), and `select_splice_handoff` still reports a missing or invalid handoff.

When `get_data_storage_entry` returns `content: null` with a GCS `storage_locations[].storage_config.signed_url`,
Kestrel streams the body into `files/project_entries/{id}.content` up to `max_signed_url_bytes`
(default 128 MiB). Any required companion whose download is skipped, exceeds the byte cap, fails,
or lacks a `signed_url` is recorded under `manifest.json` (`errors` and
`undownloaded_project_entries`) and treated as an artifact-read error (`unreadable`), blocking
automatic nudges rather than nudging on a harvest gap.

For worker usage attribution, `harvest_kosmos_session` discovers child chat sessions (`chat:<uuid>`
handles and `/projects/{project_id}/subagents/<uuid>` paths) from the parent conversation, fetches
each child session's metadata and `get_job_event_usage(..., "session")`, and attributes sub-project
worker trajectories proven by either child-session `type_id` linkage or a
`/projects/{project_id}/subagents/` reference in the task payload. Attributed spend is deduplicated
strictly by `execution_id` without pulling in unrelated persona-tree trajectories; any known child
execution with missing or unposted usage is listed in `cost_usd.unposted_child_ids` with
`cost_usd.child_usage_status: "unknown"`.

If any worker/conversation/artifact read is active, unknown, or errored, Kestrel sends nothing.
Before calling `send_chat_message`, Kestrel acquires a per-log `.nudge-dispatch` lock, re-reads
`monitor.json`, captures the current scoped spend snapshot onto the dispatch record
(`handoff_continuation.dispatches[].pre_nudge_spend`, containing `posted_session_usd`,
`posted_project_trajectories_usd`, `posted_sub_project_children_usd`,
`posted_child_sessions_usd`, `posted_project_children_usd`, `posted_total_usd`, `usage_posted`,
`tokens`, `child_usage_status`, `unposted_child_ids`, and `captured_at`), and persists the
dispatch intent (`outcome: "pending"`). Both `monitor.json` and `manifest.json` derive a
`turn_spend` summary (`n_turns`, `n_confirmed_nudges`, `eventual_consistency_approximate: true`,
`posted_usd_is_lower_bound: true`, `note`, `turn_spend_snapshots`, and `turn_spend_deltas`)
covering Turn 1 (`session_start` to `pre_nudge_1`, or to `final` when 0 nudges were confirmed),
Turn `k` (`pre_nudge_{k-1}` to `pre_nudge_k`), and the final turn (last `pre_nudge_*` to `final`).
Unposted, missing, or non-monotonic endpoints are recorded as `null` (`delta_status: "unknown"`,
with `delta_reason` and `non_monotonic_fields`) rather than coerced or clamped to `0.0`. Because
Edison `get_job_event_usage` is eventually consistent, late-posting Turn-`k` events can land after
Turn `k+1` starts; per-turn deltas are approximate posted-spend snapshots (lower bounds), not
provider-invoiced turn ledgers. Passive `kestrel kosmos monitor` reattachment preserves prior
`pre_nudge_spend` records in `monitor.json` and updates `turn_spend` on each poll and harvest.
Confirmed dispatches (`confirmed_dispatches`) are counted separately from unknown outcomes
(`unknown_outcomes`). If a
dispatch response is lost or a prior dispatch outcome is unknown, Kestrel refuses to resend
automatically and exits `incomplete`. Reaching `max_nudges` without a valid handoff records a
terminal `incomplete` receipt (`observation_exit_reason: "handoff_nudge_limit_reached"`).
Observation deadlines remain strictly local and do not stop Edison or cap charges. Live Edison
behavior of this heuristic gate remains unverified until executed under an approved budget.

### Operator review for ambiguous handoff decisions

Setting `review_mode="ambiguous"` or `review_mode="always"` on `HandoffContinuationPolicy`
(or passing `--handoff-review-mode ambiguous|always` alongside `--handoff-nudge` and
`--max-handoff-nudges`) escalates ambiguous idle handoff states instead of dispatching a blind
nudge, while leaving the default `review_mode="none"` deterministic nudge policy unchanged.
Kestrel still owns all factual gates and dispatch: a valid handoff ends the stage without review,
and an active turn, failed dependency read, unresolved prior dispatch (`pending`/`unknown`), or
exhausted `max_nudges` allowance cannot be overridden by an operator recommendation. Escalation
applies only when judgment can help (`conflicting_handoff`, `incomplete_checkpoint`,
`repeated_lack_of_progress`, or `operator_review_requested` under `review_mode="always"`).

When an ambiguous case occurs, Kestrel writes a `kestrel.handoff_review/v1` record under
`handoff_continuation.reviews` in `monitor.json` (linked to `stage_id`, `session_id`, `turn_key`,
`checkpoint_digest`, `evidence_digest`, authorization counters, and transcript excerpts labeled
`untrusted_evidence_not_instructions`). If no in-loop reviewer is attached, Kestrel exits
`incomplete` (`observation_exit_reason: "handoff_review_required"`) and sends nothing; Kestrel
never invokes a second model on its own.

Both calling agents and human operators inspect the same persisted review record offline without
a model or network call:

```bash
kestrel pipeline handoff-review inspect RUN/extract/log/monitor.json [--json]
```

A calling agent can record an advisory recommendation (`kestrel pipeline handoff-review recommend`
or `record_handoff_review_recommendation`), which stores what the agent would do and why without
sending a nudge; any opt-in model call must be separately authorized for both cost and data access
(`ModelReviewAuthorization`). A human operator can submit an explicit decision
(`kestrel pipeline handoff-review decide` or `KosmosAgentUnderTest.decide_handoff_review`), which
refuses execution when `KESTREL_AGENT_SESSION=1` is set. `--action stop` records `decided_stop`
offline; `--action continue` requires `--allow-paid-api`, rechecks live turn, worker, and handoff
state against `evidence_digest` and `turn_key`, acquires `.nudge-dispatch`, persists
`outcome: "pending"` before sending, and dispatches at most once. Stale evidence, duplicate
submissions, unknown prior outcomes, and malformed or failed reviewer responses never dispatch.
Operator review records do not prove provider completion (`provider_completion_verified: false`).

### Recover a Kosmos pipeline stage

Keep the stage's `log/` directory on durable storage if the submitter runs in a job that may
be evicted. `run-stage` writes and prints the exact `monitor.json` path after Edison returns a
session ID and before polling. If the submitter exits, reattach passively with `kestrel kosmos
monitor --state PATH --allow-paid-api`. Passive reattachment issues session-scoped and
project-scoped GET requests only and never launches a turn or requests a stop. You can also
specify `--session-id` and `--project-id` instead of `--state`. Press Ctrl-C to detach locally,
or set `--observation-timeout-s` to end local polling and harvesting on a local deadline for
that invocation without stopping Edison.

Use `kestrel pipeline run --no-follow-up --handoff-source NAME` for one opening message
per fresh Kosmos stage. The flag suppresses legacy app-gate replies and overrides handoff nudge
and review settings. The stage still requires a valid handoff; an invalid handoff does not
become a completed stage just because the observer exits.

Collect a late handoff without reattaching or sending a message:

```bash
kestrel kosmos collect --state RUN/extract/log/monitor.json \
  --dest RECOVERY --allow-paid-api
```

Collection uses the saved session, project, deployment, and handoff binding. A `launch.json`
that records the returned session ID and binding also works; for older launches, use
`monitor.json`. The command makes bounded-scope read requests against Edison, including
project storage search, and refreshes scoped posted usage. It never dispatches or requests a stop.
It exits zero only after verifying the handoff and all companion checksums. It writes the
harvest to `RECOVERY/log`, the frozen handoff to `RECOVERY/handoff`, and the collection receipt
to `RECOVERY/collection.json`, leaving the original run intact. If verification fails, retry
with the same destination; no result is published. If it succeeds, retrying with the same
receipt and destination rechecks the frozen checksums and returns the saved result without
making new Edison requests.

Each harvested `manifest.json` records `capture_schema` and `kestrel_version`. Captures from
before `kestrel.kosmos_capture/v2` may lack the child-session ledger, so an empty or absent
`linked_child_session_ids` there does not mean the parent launched no child sessions. Check
saved captures offline:

```bash
kestrel kosmos audit-children RUN/extract/log [MORE_LOG_DIRS ...]
```

The command re-runs child-session discovery on each saved `conversation.json` and prints one
JSON row per log directory. `status` is `complete` when every `chat:<id>` or subagent handle
is in the ledger or was rejected for scope, `incomplete` when handles are missing, and
`ledger_not_captured` when the manifest has no ledger field. It exits nonzero unless every
row is complete. It makes no requests, so `missing_child_session_ids` still need scoped
usage reads before their spend can be reported. It covers child chat sessions only; trajectory
children come from project tasks.

When more than one distinct handoff passes validation, default collection reports `ambiguous`
with the observed storage entry IDs and SHA-256 digests and publishes nothing. After reviewing the
versions, select one explicitly into a fresh destination:

```bash
kestrel kosmos collect --state RUN/extract/log/monitor.json \
  --dest RECOVERY --allow-paid-api \
  --storage-entry-id "$ENTRY_ID" --expected-sha256 "$SOURCE_SHA256"
```

`SOURCE_SHA256` is the digest of the source manifest bytes, not of the derived `handoff.json`.
The entry must appear under the bound handoff name in the recorded project's storage search and
its manifest must identify the recorded session, project, and stage. The source and its companions
still have to pass normal validation; collection never falls back to another version. The receipt
records `selected_handoff` and `competing_handoffs` (other entries under the same name, with a null
digest if a body was unavailable). To reuse the same successful destination, supply the same
selection and bound receipt.

`observer_exit_reason` records the original local observer outcome. A `verified` handoff does
not establish that the provider turn ended, so `provider_completion` remains `unknown`.
`cost_usd.session_and_this_project` is a lower bound. The receipt lists unresolved child-session
lookups separately from known unposted children and excluded session IDs; a lookup error such
as HTTP 404 leaves child-session usage incomplete.

Kestrel separates parent interrupts from worker cancellations because live dev probes showed
that `POST /v0.1/chat/{session_id}/interrupt` does not stop worker trajectories and Edison
public APIs expose no independent parent execution status, whereas separate `cancel_task`
requests (`POST /v0.1/trajectories/{id}/cancel`, checked via `get_task`) transition known
this-project workers to `cancelled`. To request an explicit stop while the original Kestrel
launcher is still watching, send `SIGTERM` to the launcher process (or use the Edison chat Stop
control externally); Kestrel posts the parent chat interrupt (`stop_outcomes.parent_interrupt`
with `termination_verified: false`) and separately calls `cancel_task` with `get_task`
post-checks on known non-terminal this-project workers (`stop_outcomes.worker_cancellations`,
also recorded under `cancel.parent_interrupt` and `cancel.worker_cancellations` in
`manifest.json`). Pressing Ctrl-C (`SIGINT`) detaches locally without sending stop requests.
An accepted interrupt response, a quiet transcript, a sandbox claim, or a local exit never
confirms parent termination (`stop_confirmed` remains `false`).

Compatibility decision: because parent termination, automatic posted-spend stops, and automatic
local wall-watchdog stops are unverified, Kestrel removed `--max-usd`, `--max-wall-s`,
`--posted-spend-threshold-usd`, and `--stop-if-usage-unposted` from Kosmos commands (`kestrel
kosmos monitor`, `kestrel pipeline run-stage`, `kestrel pipeline run`, and `kestrel run-agent
--agent kosmos`) rather than keeping misleading aliases. Passing those removed flags exits with
CLI usage error 2 before connecting. Legacy `monitor.json` receipts containing `max_usd`,
`max_wall_s`, `posted_spend_threshold_usd`, or `stop_confirmed: true` remain readable for
passive reattachment and offline finalization: Kestrel ignores old thresholds and timers,
forces `stop_confirmed: false`, and preserves historical `cancel_attempts` and `stop_outcomes`.
Before resuming a stage, let the watcher exit and verify independently that the prior turn and
its workers are no longer running.

For offline finalization or same-session continuation, use the same pinned package, output
directory, parameters, runtime inputs, upstream handoffs, and `--handoff-source`. Kestrel checks the saved stage binding and matches
`session_id`, `project_id`, and `persona_id` against the harvest. Receipts written before stage
bindings were added cannot be used for recovery.

If the harvested handoff is complete, freeze it offline:

```bash
kestrel pipeline run-stage PKG extract --output-dir RUN \
  --handoff-source stage_handoff.json --finalize RUN/extract/log/monitor.json
```

Finalization validates the selected source manifest and output checksums and writes the frozen
`kestrel.handoff/v1` and `RUN/extract/log/stage_run.json`. It exits with status 0 only when the
stage receipt is complete. Finalization records handoff validity, not provider completion.

If the stage still needs work, send one explicit message to the existing session:

```bash
kestrel pipeline run-stage PKG extract --output-dir RUN \
  --handoff-source stage_handoff.json --resume-state RUN/extract/log/monitor.json \
  --executor kosmos --allow-paid-api --observation-timeout-s 900 --ttl-seconds 14400 \
  --continuation 'Continue the unfinished stage and upload its declared outputs.'
```

Paid Kosmos stage execution and continuation require `--allow-paid-api` (no per-session
`--max-usd` or `--max-wall-s` safeguard is required or accepted). Optional
`--observation-timeout-s` sets a local polling deadline for the current segment only and is not
forwarded to Edison as a turn `timeout` or runtime limit; when it expires, Kestrel harvests,
marks the segment `incomplete` (`observation_exit_reason: "observation_timeout"`,
`stop_requested: false`), and exits locally without stopping Edison. Separately, `--ttl-seconds`
overrides Edison's sandbox `ttl_seconds` (60 to 86400 seconds); otherwise the runner uses
the client's default. For multi-stage
(`kestrel pipeline run`) and multi-attempt (`kestrel run-agent --agent kosmos`) runs,
`--max-batch-usd` gates launching additional stages or replicates once observed posted spend
reaches the threshold; delayed posted spend is a lower bound, not a charge ceiling for an
in-flight turn. An ambiguous continuation send is recorded before the API call and is not
replayed; reattach the monitor to collect evidence.

`monitor.json` and `stage_run.json` both carry `segmented_run`, `resume_of` (the previous
segment ID), and `segments`. Segment wall times are local observations; a detached observation
can include time while the submitter was absent. `starting_posted_usd` and `ending_posted_usd`
are cumulative observations, and `posted_usd_delta` is their difference when both are known.
Late posts can appear in a later segment, so deltas are not exact turn costs. Treat segmented
runs separately from single-turn baselines.

### Linked child chat sessions and live usage attribution

Some Kosmos jobs spawn child chat sessions (`execution_type: "session"`) that are not listed by
`GET /v0.1/trajectories?project_id=...`. Because `edison-client` currently exposes no
project-scoped session listing endpoint, Kestrel discovers linked child chat sessions from two
sources during polling and harvest:

- a project-scoped `list_sessions(project_id=...)` endpoint when supported by the client
  (excluding the parent `session_id`); and
- transcript-linked discovery from `conversation.json` tool-call arguments and tool-result
  payloads (explicit `chat:<uuid>` handles, `/subagents/<uuid>` paths, and structured
  session-ID fields).

Discovered child session IDs are deduplicated and persisted to `spans.jsonl` (without
duplicating existing spans) and `monitor.json` (`linked_child_session_ids`). During polling,
Kestrel queries `get_job_event_usage(child_id, execution_type="session")` with polling-interval
(`child_usage_poll_interval_s`) and per-poll fan-out (`child_usage_max_per_poll`) throttling so
large fan-outs do not stall polling. Spend is deduplicated strictly by `execution_id` across
parent `usage_session.json`, project trajectories, and linked child sessions, and rolled into
`monitor.json` (`spend.posted_project_trajectories_usd`, `spend.posted_child_sessions_usd`,
`spend.posted_project_children_usd`, `spend.posted_total_usd`) and `stage_run.json`
(`usage.cost`, `usage.child_cost`, and `usage.extra`). Child sessions whose usage has not posted
or failed to read are listed explicitly in `unposted_child_session_ids` (and
`child_session_usage_errors`), with `child_sessions_usage_complete: false`, rather than being
assumed to cost `$0.00`.

Heuristic idle-proxy interaction: because Edison public APIs expose no live turn-status endpoint
for child chat sessions, `GET /v0.1/trajectories?project_id=...` returning zero active
trajectories does not establish that a project with linked child chat sessions is idle.
`KosmosAgentUnderTest.child_sessions_idle_proxy_state()` (backed by
`child_session_activity_state()`) classifies linked child sessions as `"active"` (when a
project-scoped session listing reports a non-terminal status) or `"unknown"` (when child
session status is unavailable), so heuristic idle checks such as `handoff_continuation.py`
must not classify the project as `"idle"` while active or unknown-status child sessions exist.

The Python API uses `run_pipeline_stage(..., resume_state=Path(...), continuation=...)`
with a fresh `KosmosAgentUnderTest` configured for the receipt's deployment and optional
local `timeout_s`. For offline finalization, pass `finalize_state=Path(...)` and omit
`executor`.

### Turn attribution and late replica reads

Every `kestrel.usage_snapshot/v1` record carries `turn`, with `turn.boundary` set to
`first_turn`, `fixed_round`, `whole_session`, or `unknown` and `turn.turn_index` (zero-based,
required for `fixed_round`), so a consumer can divide cost or time by a per-turn unit only when
the boundary matches that unit. The default is `unknown`, which collectors leave in place unless
they recorded the boundary, and Kestrel never infers it from totals or timestamps. `UsageStore` in
`kestrel.api.usage` returns `turn` beside `execution_id`; snapshots stored before this field
existed load as `unknown`.

A late read from the read replica is recorded as a separate `kestrel.usage_supplement/v1` record
(`UsageSupplement`) that sits beside the original snapshot instead of replacing it. Its fields are
`execution_id`, `source` (`replica`), `read_at`, `query_scope` (the exact `UsageQuery`, including
`execution_type`), `presence`, `absence_evidence`, and `snapshot`. `presence` is
`confirmed_present` when the replica returned usage events for that execution (then `snapshot`
holds them), `confirmed_absent` only when the caller supplies `absence_evidence` that zero events
is final, and `unverified` otherwise. `replica_supplement(collector, query)` in
`kestrel.integrations.sql_usage` builds one from a single `SqlUsageCollector` read and returns
`unverified` for zero events, because replica lag and unposted usage are indistinguishable to it.
A supplement is a separately authorized read; Kestrel never reruns a session or replays a send to
fill a usage gap.

`reconcile_execution_usage(receipt, supplements, expected)` in `kestrel.usage` returns one
`ReconciledExecution` per `execution_id` (`execution_id`, `status`, `origin`, `turn`,
`snapshot`), so a session receipt and any number of supplements for the same execution are
counted once, and an execution listed twice in the receipt is rejected with `ValueError`. A
`confirmed_present` supplement replaces a receipt snapshot that is not `complete`, the latest
confirmed supplement wins, and an `unverified` read never displaces a confirmed one or changes the
status it covers. `status` is `reported`, `zero_reported` (the receipt reported zero tokens and
zero cost without confirmation), `confirmed_absent`, `unresolved` (only an `unverified` read
exists), or `missing` (no record, or a record without counts), and these statuses are the same on
every rerun with the same inputs. `reconciled_total(entries)` sums only `reported` entries and
lowers a `complete` total to `partial` when any entry is `zero_reported`, `unresolved`, or
`missing`, so an endpoint that returned zero with unverified event presence never raises
completeness. Because reconciliation keys on `execution_id` alone, `reconciled_total` returns
`None` for more than one reported execution unless every one records `includes_children: false`,
since a session total may already contain a child execution listed beside it. A `confirmed_absent` supplement for an execution whose receipt reports usage is a
conflict and raises `ValueError`.
