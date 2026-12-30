# Usage

## Verify scientific work

Copy [the verification example](../examples/verification) into a directory you control. In `kestrel.verify.json`, set the objective, requirements, and subjects for your study. A requirement applies to every subject with its `applies_to` kind. Evidence paths must resolve within the manifest directory. Kestrel reads regular files up to 1 MiB; review the manifest to ensure it selects the intended evidence.

```sh
kestrel audit
mkdir -p .kestrel
kestrel audit --json > .kestrel/audit.json
```

Change the example quotation's count from `32` to `33` for a failed finding. Remove the source file for `unverified`; restore both files to recover. Malformed or unavailable evidence can produce `error`. Exit code `0` means an audit was produced, even if findings failed; an invalid project exits with code `2`. Audit JSON includes local paths, identifiers, and hashes. Keep it and the assessed artifact versions in controlled storage. Kestrel reads files separately, so stop concurrent writers if the audit must describe one consistent version of the project.

In Python, use `kestrel.verification.audit(project, root, registry)` with a validated `Project` and a mapping from versioned IDs to `Verifier` instances. Each verifier declares the artifact roles it receives and returns a `Result` from the captured bytes. To load custom code, use a trusted Python caller or `kestrel audit --registry MODULE:ATTRIBUTE`. Passing this option authorizes Python module code to run with your privileges; an artifact or manifest cannot select imports. See [the built-in verifier families and custom example](../examples/scientific_verification).

## Check a batch-confounding claim

At handoff, a project can use `batch_confounding/v1` with three evidence roles.
Use `methods` for the submitted UTF-8 report, `samples` for the CSV assignments
for the analyzed samples, and `contrast` for operator-selected JSON with
`condition_column`, two distinct `groups`, and `batch_column`. Bind the contrast
to the batch variable meant by the report and to the analyzed cohort.

The verifier looks for stand-alone categorical assertions such as “Condition is
fully confounded with batch.” It retains the sentence location in the finding.
Missing assignments produce `unverified`. With complete assignments, a shared
batch level across both groups contradicts complete confounding for that variable.
Separate levels support the claim for the supplied two-group contrast. An audit
without a recognized assertion is `not_applicable`.

The rule tests one declared factor. It does not judge other batch effects, identify
unknown assignments, or scan arbitrary prose for scientific errors. Run the audit
on the frozen report and evidence at submission to leave exploratory drafts alone.

## Check a reported subset denominator

Use `subset_fraction/v1` at handoff with a UTF-8 methods `report` and a trusted
JSON `projection`. The projection supplies `labels` such as `modeled repeat
keys`, plus `numerator` and `denominator`, each with `count` and `sha256`.
Generate each count with `kestrel.verification.subset.project_subset_count`
from the frozen CSV, its unique key column, and a regular expression describing
the intended subset. This binds the counts to the examined versions even when
the tables exceed the normal audit file-size limit.

The rule checks explicit statements such as “73 of 1,169 modeled repeat keys.”
It highlights a mismatch and reports the reproduced counts. The observer selects
the intended cohort and tables. Reports without a recognized fraction receive
`not_applicable`.

## Check a directional-balance claim

Use `paired_direction_balance/v1` to check a statement that lower and higher
paired observations are about even after allocating ties equally. Supply the
frozen UTF-8 `report`, a `table` CSV, and operator-authored JSON `binding`:

```json
{
  "claim": "If the ties are split evenly, the lower/higher split is about even.",
  "row_column": "class",
  "row_value": "Background",
  "lower_column": "n_lower",
  "higher_column": "n_higher",
  "tie_column": "n_ties",
  "total_column": "n_paired",
  "tolerance_pp": 5
}
```

Select the full assertion in its original context. Bind the row and the tolerance
to the scientific claim and define the tolerance in percentage points from
50%. The check confirms that the three counts sum to the paired total, splits
the ties equally, and reports the reproduced shares and the original sentence
location. If the selected assertion is absent, the requirement is
`not_applicable`. Ambiguous matches or insufficient count evidence are
`unverified`. The verifier checks internal consistency with the supplied table.
The researcher or observer still selects the correct evidence and independently
validates how the table was calculated when necessary.

## Verify a large dataset handoff

Use `StreamingVerifier` for checks that read large inputs incrementally. The
operator supplies custom verifiers through the existing trusted registry
option. The manifest names the verifier and supplies its evidence paths.

```sh
kestrel audit /path/to/kestrel.verify.json
```

The built-in `fluorescence_sft_handoff/v1` compares the `reference` CSV with a
`delivered` training JSONL. See
[the sequence handoff contract](../examples/scientific_verification#sequence-handoff)
for the required schema.

Kestrel captures streaming evidence into private temporary snapshots, records a
SHA-256 fingerprint while copying each input, and gives the checks read-only
streams over those snapshots. The same capture backs checks that share an
evidence path. Streaming captures allow up to 256 MiB per file and 512 MiB per
audit. Files that exceed either budget, or change during capture, are reported
as unavailable. Existing byte-based checks still have their 1 MiB limit.
`artifact_identity/v1` streams the file it fingerprints.

## Check a tabular handoff

Run the following commands from the Kestrel checkout to check the local Python stage at handoff.
[Table-profile example](../examples/pipelines/table-profile)

```sh
run_dir=$(mktemp -d)
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=examples/pipelines/table-profile/files/scripts \
  kestrel pipeline run-stage examples/pipelines/table-profile profile-table \
    --executor python:table_workflow:profile_stage --output-dir "$run_dir" \
    --csv-row-count measurements.csv column_profile.json

kestrel run review "$run_dir/review.html" \
  --stage-run "$run_dir/profile-table/log/stage_run.json"
```

`--csv-row-count INPUT OUTPUT` selects a named stage input and a declared output.
The check runs at handoff and records a finding in `stage_run.json` alongside
the executor identity, execution ID, and input and output checksums. The
output is checked from the frozen handoff. Use a fresh stage log directory
for each attempt so earlier output cannot be attributed to a new execution.
Repeat `--stage-run` to plot the original and repaired runs together. Select a plot point
to inspect its saved finding. Add `--review` to the stage command to write
`review.html` beside `stage_run.json` automatically on each run.

`csv_row_count/v1` independently counts data records in a rectangular UTF-8 CSV
with a unique, nonempty header. Empty lines are skipped and quoted multiline
fields count as one record. A JSON profile must report `n_rows` as a nonnegative
integer. The comparison uses exact equality in rows. Missing or unsupported
evidence leaves the result `unverified`. Unavailable evidence, including a
version that changed since runner capture, produces `error`. A verified
mismatch produces `failed` without affecting the stage exit status. Add
`--advisory` to print repair advice to stderr for an agent invoking the command.

The check trusts the local runner and its retained receipts. It records the
input supplied to the stage and the output frozen at handoff. It cannot
establish what the executor read, attribute how a number was produced, or
follow arbitrary analysis or sensitivity variants. A passing count covers
the selected table and profile, and exploratory work needs no analysis plan.
Keep the receipt and assessed files together to retain their exact versions.
Standalone audits can also use `csv_row_count/v1` with `table` and `profile`
roles. In that mode, a pass establishes correspondence between the two
supplied artifacts.

The check supports independent computational reproduction and leaves exploratory
work available without preregistration. [TOP 2025](https://www.cos.io/initiatives/top-guidelines),
[COS preregistration guidance](https://www.cos.io/initiatives/prereg)

Interpreting statistical tests requires full reporting. This runner cannot assess that coverage.
[ASA statement on p-values](https://www.amstat.org/asa/files/pdfs/P-ValueStatement.pdf)

Findings describe observable discrepancies. Misconduct determinations require additional evidence.
[ORI federal policy](https://ori.hhs.gov/federal-research-misconduct-policy)

## Record Pi activity

With Pi 1.8 and `kestrel` on the same `PATH`, run `kestrel init --project` in the study directory to preview approval, then repeat with `--apply` and restart Pi. Managed approval follows the manifest's absolute path, not its contents, and requires Pi project trust. Installing without `--project` grants no manifest approvals. To select a project for one session without installing, use `pi -e "$(kestrel verify pi-extension)" --kestrel-project kestrel.verify.json`. The explicit flag or `KESTREL_PROJECT` overrides managed discovery.

The default records lifecycle events without auditing writes. Use `/kestrel-verify` for a researcher-facing notification and a session audit, or run `kestrel audit` afterward. When intermediate evidence would otherwise be overwritten, start Pi with `--kestrel-live-audit` (or set `KESTREL_LIVE_AUDIT=1`). Successful native `write` or `edit` calls are checked when their target matches declared evidence; a manifest edit triggers a full audit. This mode stores findings in native session entries, without appending them to tool results. Shell writes and other tools are outside this path. Use `--kestrel-advisory` or `KESTREL_ADVISORY=1` only to intentionally add advice to tool results; it also turns on live audits.

Upgrading the wheel does not replace a copied adapter. If `kestrel status` reports a different bundle, run `kestrel init` to preview replacing it with the lifecycle-only default, repeat with `--apply`, and restart Pi. Approvals are retained. Remove unmanaged copies from Pi's configuration or replace them explicitly; Kestrel does not overwrite them. Older adapters may still send advice, and existing session history can contain that advice. Use a fresh session for a comparison without it. `kestrel uninstall --apply` removes the managed copy and approvals while leaving logs and other settings in place.

Pi can buffer a fresh session until the first assistant message, and a shutdown entry requires graceful teardown. Missing entries do not establish that a session was inactive or closed.

With pi-acp 0.0.35, start the bridge in the same project using the same Pi installation, agent directory, and executable `PATH`. It launches Pi RPC with extensions enabled and uses Pi's native session store. The ACP transport was tested independently of editor rendering.

Feedback can contain evidence details visible to your provider. Configure it only when that disclosure is authorized. The extension runs with Pi's permissions; it does not enforce requirements, isolate tools, or redact raw sessions. Kestrel leaves the agent's capture and retention policy unchanged. Use controlled storage for logs and private exports. `.kestrel/` is ignored in this repository; other repositories need their own ignore rules.

## Observe local harness sessions across projects

Run `kestrel watch-sessions --out /path/to/private/session-review` on POSIX
to refresh the existing tree dashboard and a JSON coverage report every
30 seconds. Add `--once` for a single snapshot or `--interval 60` for less
frequent polling. The destination must be new or an existing private watch
directory. Reload `review.html` to inspect a newer scan.

The watcher discovers saved main-session records for Codex, Claude Code,
Pi, Gemini CLI and Antigravity. It also observes message and tool metadata
in OpenCode's local `session_v2` database with read-only queries. It uses
the harnesses' default local stores and supports `CODEX_HOME`,
`CLAUDE_CONFIG_DIR`, `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR`,
`GEMINI_CLI_HOME`, `XDG_DATA_HOME` and `OPENCODE_DB` for custom locations.
Scope follows the selected stores, including projectless sessions.
The watcher leaves native files in place. The dashboard retains normalized
observations and existing Kestrel findings. It omits raw messages, reasoning,
tool commands and tool payloads.

The coverage panel reports missing stores and unreadable, unsupported or
conflicting sources. `capture.json` identifies affected files. OpenCode native
database coverage currently excludes token accounting and receipt import.
Remote or unsaved activity requires a native local record before Kestrel can
observe it. Project hooks and approval still control scientific audits and
feedback. Stop the watcher with Ctrl-C to retain its last saved view.

## Monitor Claude Code writes

From the project directory that contains `kestrel.verify.json`, preview with `kestrel init --agent claude-code --project`. Repeat with `--apply` to explicitly authorize synchronous, record-only audits for that manifest. Add `--advisory` only to intentionally enable model-facing advice. Kestrel updates the project's `.claude/settings.local.json`, preserving unrelated settings and hooks. Keep this machine-local file out of version control. Launch Claude Code normally from the project and use its usual project trust and tool approvals.

The managed `PostToolUse` hook matches `Write`, `Edit`, `MultiEdit`, and `NotebookEdit`. An installation made before notebook support keeps its older matcher until `kestrel init --agent claude-code --project --apply` is repeated; include `--advisory` if advice was enabled. Claude Code stores successful audit output in its transcript, where Kestrel links it to the native tool result. Advisory mode additionally returns `additionalContext`. Record-only and advisory CLI behavior were exercised with Claude Code 2.1.321 and a local scripted endpoint. Permission, record-only, removal and reinstall behavior were exercised with Claude Code 2.1.353 through the same kind of endpoint. Prior Claude Agent ACP validation used advisory mode, version 0.114.0 with the Claude Code 2.1.333 backend and no client filesystem capabilities.

`kestrel status --agent claude-code` reports the managed hook. Repeat `kestrel init --agent claude-code --project` to preview migrating a legacy installation or updating the Python path. Applying without `--advisory` selects record-only mode. Restart Claude Code afterward; an older process or interpreter may still send advice until replaced. Run `kestrel uninstall --agent claude-code` to preview removal and repeat with `--apply` to remove only the unmodified managed hook. A changed managed entry is left in place for manual review. Removal also deletes a settings file that holds nothing else, and its directory when empty.

Claude Code matches file writes against `Edit` rules. To approve one output without broader access, add a rule such as `"Edit(/confirmation.json)"` to `permissions.allow` in the project's settings, where the leading slash is relative to the project. Kestrel does not add permission rules. The review shows a refused write as "Permission denied" when the transcript includes Claude Code's `toolDenialKind`, and as an execution error otherwise. No audit runs because the file did not change.

A write with no matching check or an audit that could not run leaves a `kestrel.monitor/v1` receipt in the transcript. Kestrel also reports a managed hook that failed to launch. An audit still running four seconds after the hook starts reports itself as unavailable, before Claude Code's five-second timeout. If Python takes more than about a second to start, Claude Code can still cancel the hook. It saves that cancellation without the hook's command, so Kestrel does not attribute it and the write shows no audit.

The hook does not observe files changed through `Bash`, because Kestrel does not parse shell commands to guess which files they change. The review's audit coverage states how many Bash commands ran in each Claude Code session. Run `kestrel audit` after commands that write declared evidence.

Claude Code saves each subagent in its own transcript under `<session>/subagents/`. `kestrel watch-sessions` reads these files and shows each subagent under the tool call that launched it, including nested subagents. The link comes from the `.meta.json` file saved beside the transcript; without it, the subagent is listed without a parent action. The managed hook also audits subagent writes. Commands that discover transcripts for the current directory, such as `kestrel usage --claude`, still read main sessions only, so pass subagent files explicitly to include them.

The review reports session tokens and cost from Claude Code's last cumulative `cost-state` record. In offline tests with Claude Code 2.1.353, this total included foreground, background, and nested subagent requests, so do not add subagent tokens to it. Claude Code [computes the cost locally from list prices](https://code.claude.com/docs/en/costs), so it is not a billed amount, including on subscription plans. A session without that record shows no cost. The record format is undocumented and can change between Claude Code versions. If a total cannot be read, the review marks it as unavailable and still shows the rest of the session.

### Verify Claude Code handoffs

In a trusted project, declare the handoff files in `outputs` and use each output
as evidence for a built-in verifier. Opt in with:

```sh
kestrel init --agent claude-code --project --handoff
kestrel init --agent claude-code --project --handoff --apply
```

Start a fresh Claude Code session. The managed `Stop` hook audits the pinned
manifest at turn completion, including files written by scripts through Bash.
It saves an audit receipt in Kestrel's user state directory and reports failed
or incomplete checks as a warning to the user. It runs without model-facing
advice and does not block Claude Code. Reapply the setup after an intentional
manifest change. The normal project uninstall removes both managed hooks.

On macOS and Linux the default receipt location is
`~/.local/state/kestrel/claude-handoffs`. If `XDG_STATE_HOME` is set, Kestrel
uses that base directory. Open an audit using the existing review UI:

```sh
kestrel run review review.html --follow-up /path/to/handoff-receipt.json
```

Claude Code dispatches the hook. An independent `kestrel audit` at the point
that consumes the artifact can verify the data even if the session is interrupted
or the hook never runs.

### Verify Antigravity handoffs

In a trusted project with declared `outputs` backed by built-in verifiers, opt in
to project-scoped Antigravity handoff audits with:

```sh
kestrel init --agent antigravity --project --handoff
kestrel init --agent antigravity --project --handoff --apply
```

Add `--approval APPROVAL` to require an external operator approval receipt, and
add `--advisory` only to opt in separately to model-facing advice. `kestrel init`
adds sealed `Stop` and `PreInvocation` handlers under `kestrel-verification` in
`.agents/hooks.json` alongside the existing `PostToolUse` native write/edit
watcher while preserving unrelated user hooks. `kestrel status --agent antigravity`
reports both the live hook and handoff audit state, and
`kestrel uninstall --agent antigravity --apply` removes only the unmodified
`kestrel-verification` entry.

Antigravity App (`~/.gemini/antigravity/brain/`) and Antigravity CLI
(`~/.gemini/antigravity-cli/brain/`) both dispatch `.agents/hooks.json` `Stop` at
turn completion. The managed `Stop` hook audits all declared outputs, including
files over 1 MiB produced by Bash or child processes, writes a standalone `Audit`
JSON under `~/.local/state/kestrel/antigravity-handoffs` (or `$XDG_STATE_HOME`),
binds a `HandoffReceipt` in `transcript.kestrel/` beside the native transcript,
and returns `{}` so it never forces continuation or sends advice to the model.
Because Antigravity `Stop` cannot render a passive inline warning on its own,
Kestrel records a deduplicated notification in `notifications.jsonl` under the
handoffs state directory and delivers an inline user-only warning
(`metadata.user_markdown` with empty `systemMessage`) on the next `PreInvocation`
turn. If `PreInvocation` never runs, or if the manifest changed, approval fails,
or local transcript binding is unavailable, `read_antigravity_session()` exposes
an explicit incomplete-verification or undelivered-warning state. Open standalone
receipts or transcripts with the existing review UI:

```sh
kestrel run review review.html --antigravity-session /path/to/transcript.jsonl \
  --follow-up /path/to/handoff-audit.json
```

When a surface cannot run `Stop` or establish local completion, run the
operator-side completion audit directly:

```sh
python -m kestrel.integrations.antigravity_handoff --project kestrel.verify.json \
  --transcript /path/to/transcript.jsonl
```

## Monitor Gemini CLI writes

Gemini CLI 0.72.0 can run the advisory command from a trusted project. Live recording requires advisory mode because the receipt is linked through a marker sent to the model. With no explicit `--mode advisory`, the updated command does not run Gemini audits. For non-steering use, remove any old Gemini hook and use session import with `kestrel audit`. From the project directory, preview with `kestrel init --agent gemini --project --advisory` and repeat with `--apply`. Kestrel adds one sealed entry to `hooks.AfterTool` in the project's `.gemini/settings.json`, preserving other settings and hooks. `kestrel status --agent gemini` reports it, and `kestrel uninstall --agent gemini --apply` removes only the unmodified managed entry. Kestrel refuses to rewrite a settings file that is not plain JSON, such as one with comments. To configure it manually instead, add a `write_file` matcher to `hooks.AfterTool` in the project's `.gemini/settings.json`, preserving existing entries. Replace `/absolute/path/to/venv/bin/python` with the interpreter containing Kestrel and use the approved manifest's resolved absolute path. Quote paths with spaces for the shell that runs the hook.

```json
{
  "hooks": {
    "AfterTool": [{
      "matcher": "^write_file$",
      "hooks": [{
        "name": "Kestrel verification",
        "type": "command",
        "timeout": 5000,
        "command": "/absolute/path/to/venv/bin/python -m kestrel.integrations.command_hooks --harness gemini --mode advisory --project /absolute/path/to/kestrel.verify.json"
      }]
    }]
  }
}
```

Use the agent's normal workspace trust and tool approvals. Start the local CLI with `KESTREL_GEMINI_LOCAL=1 gemini`; set this variable only for a launch that writes to the same filesystem as Kestrel. The hook requires a successful `write_file` event whose input and result agree on a target inside the approved project. It adds advice without replacing the tool result and saves the audit separately. Remove only the Kestrel entry to disable it.

Gemini CLI 0.72.0 in ACP mode saves main-session JSONL, but the tested write path does not dispatch `AfterTool`. Its ACP client can also supply the filesystem, so ACP updates cannot establish local write scope. Use `kestrel audit` explicitly for local artifacts after changes from that path.

The command hook accepts at most 1 MiB of hook JSON and returns an empty response for malformed inputs without echoing the payload. Advice includes at most five finding messages, each truncated to 400 characters; run `kestrel audit` for the full report.

## Summarize saved research activity

```sh
kestrel usage
kestrel usage /path/to/session.jsonl --budget-usd 3
kestrel findings
kestrel report --out .kestrel/exports/revision-1
```

Without paths, these commands use Pi's default session directory for the launch directory. For custom locations, supply the files explicitly. `usage` refuses to combine known forks with other sessions because copied ancestors can inflate the totals. A single fork includes its captured history. `report` writes separate per-session summaries and does not sum them.

Complete totals require explicit token counts for all captured assistant messages. Cost subtotals retain their basis and currency. `usage --budget-usd` applies only to catalog-estimated assistant USD, and missing measurements can make the comparison indeterminate. This is not billing or enforcement. Pi totals exclude usage attributed to tools and summaries because it can overlap assistant usage. Audit and enclosing probe times measure overlapping intervals; neither measures user-visible latency.

The reader covers all branches saved in a Pi v3 file. By default, even `--private` includes paths, findings, and recorded model and tool labels without copying raw messages or tool payloads. Observations link to source line numbers and digests, and the source-prefix digest covers complete lines only. Re-run after an unterminated final line finishes; a malformed complete line is rejected. Aggregate outputs omit individual findings, but fingerprints and small counts can still identify a session. Review any export before sharing.

### Link commits to captured sessions

```sh
kestrel init --commit-trailers            # preview
kestrel init --commit-trailers --apply
kestrel findings --claude /path/to/session.jsonl --commits main..HEAD
```

Run `init --commit-trailers` inside the study repository. It installs a `prepare-commit-msg` hook in the directory Git uses, including one set by `core.hooksPath`. An existing hook is moved to `prepare-commit-msg.kestrel-previous` and runs first. A failure in that hook still stops the commit, while Kestrel's own step always exits successfully. Kestrel refuses to change a hook file that is tracked by Git. `kestrel status --commit-trailers` reports the hook. `kestrel uninstall --commit-trailers --apply` restores the previous hook and deletes the session markers. Trailers already in history remain.

Once the hook is installed, each delivery to a Claude Code, Codex, Gemini CLI, or OpenCode command hook records its session ID under `$(git rev-parse --git-path kestrel/sessions)`. The Pi extension does not record session markers. The commit hook adds one `Kestrel-Session: <session id>` trailer for each session recorded in the last 12 hours, so concurrent sessions each get a trailer.

`findings --commits` reads trailers from the given revision range and links each tagged commit to the selected sessions. A failure counts as open at a commit when the latest finding for the same protocol, subject, and requirement in that session failed and was recorded at or before the committer date. Findings without a timestamp are listed separately as unordered. Sessions named in a trailer but not supplied on the command line are reported as not selected. A trailer is an association that Kestrel recorded while the session was active. It does not establish that the commit contains the bytes a check examined.

To ask an agent why an artifact or commit looks the way it does, give it the bundled [`provenance-explanation` skill](../src/kestrel/skills/provenance_explanation/SKILL.md). It works read-only from trailers, `research.json`, and review coverage files, and it checks every recorded hash against the current file before citing a finding.

### Draft a protocol at Claude Code startup

Run `kestrel init --agent claude-code --draft-protocol --apply` from the study
directory, then start a fresh Claude session and give it the research task. The
project-local SessionStart hook requests a manifest draft and a stop for scientist
review. It sends guidance and cannot gate the agent's tools. It never writes or
approves a manifest. After reviewing the proposed manifest and evidence paths,
run `kestrel init --agent claude-code --project --apply` to replace drafting
mode with live auditing for a new session.

For approved-only Claude audits, record the reviewed project headlessly with
`kestrel run approve APPROVAL --reviewed-digest PROJECT_SHA256 --by OPERATOR`.
Use the digest reported by `kestrel run status` and an approval path outside the
agent workspace. Install with
`kestrel init --agent claude-code --project --approval APPROVAL --apply`
(add `--advisory` to enable feedback). The hook revalidates approval on each
eligible write and skips the audit if the manifest or receipt no longer matches.
An authorised write can still complete. Setup without an explicit approval
option keeps a receipt already configured on an installed audit hook.

### Review Claude Code in the tree dashboard

```sh
kestrel run review review.html --claude-session /path/to/session.jsonl
```

The tree follows the saved order of tool results in each Claude Code thread. Select a
write to review its criterion, checked evidence and linked recheck. The dashboard
shows advisory text when Claude records matching model-facing context for the
Kestrel audit. The managed hook audits writes against a manifest supplied before
launch. A recheck shows a later verdict for the same requirement and evidence path.

The tree folds consecutive results that have no failure, recheck, error or monitor
label into one node that states how many saved results it holds; select it, or
**Show all results**, to expand them. Failures, their rechecks, the tool results
between them, and any selected step stay expanded. In Pi traces the recorded branch
ancestors of those steps also stay expanded. Outcome counts include folded results.

A finding shows a checked span, such as the line and UTF-8 byte range where
`exact_quote/v1` found the quotation in `source.txt`, only when its record lists a
`spans` entry for read evidence with a sha256. Records without spans, including
those saved before this field existed, show the evidence path as before. The span
is a location in the captured version; the dashboard does not embed the bytes.

**Undeclared activity** lists observations from the trace, not inferred agent
decisions: writes to paths outside the declared evidence, and the tool results
recorded between a failed check and its passing recheck. For Claude Code, a write
is listed when it has no saved Kestrel audit and its path is absent from the
evidence of every saved check, so a write made while the hook was not installed is
also listed. For Pi, the list uses the monitor's `path_undeclared` records.

Opening a finding's **Evidence and limits** marks each read evidence file of that
finding as viewed at its recorded sha256. Folding, expanding, or selecting a node
marks nothing. The page keeps marks in memory only; **Download review coverage**
saves them as `review-coverage.json`:

```json
{"schema_version": "kestrel.review_coverage/v1",
 "viewed": [{"finding": "completion/finding/0", "role": "splits",
             "path": "splits.json", "sha256": "<64 hex characters>"}]}
```

Pass the file back when rendering the review again:

```sh
kestrel run review review.html --run reviewed.json --coverage review-coverage.json
```

The new page starts with those marks. Each scientific disposition then states
whether its evidence was viewed at the current checksum, viewed only at a different
checksum, or not viewed. A mark applies to one finding and evidence role, so
viewing a file under another finding does not cover it. A finding counts as viewed
only when every read evidence file was viewed at its current checksum. Kestrel
rejects a coverage file with another schema version, missing or extra fields, or a
malformed sha256. A mark records that the evidence table was opened, not that the
reviewer read or judged the evidence.

### Inspect a private trajectory

```sh
kestrel report --private --trajectory-html \
  --out .kestrel/exports/trajectory-1 "$SESSION"
```

Open `trajectory.html` locally. The report works with the existing saved-session adapters for Pi, Claude Code, Gemini CLI, Codex, and OpenCode. Use the same format flags as for `report`. Select a recorded parent or matching tool call to jump to its activity, and use `research.json` to resolve exact source records and full verification findings. The timeline follows saved observation order and shows recorded timestamps when available. Pi assistant rows include saved call IDs and names; a tool named `subagent` records a dispatch request, but does not establish a child session or its work. No parallelism, idle time, durations, or cross-session ancestry are inferred from timestamps.

Each session retains its existing assistant token coverage, cost subtotals by basis, and Kestrel audit and probe times. Tool counts describe saved results, including unknown outcomes; they are not counts of unique attempts. Shared history is not summed across sessions. The report runs after capture and does not register a hook, call a model, or change agent execution.

Use `--notes notes.json` with `--private` to attach a JSON array of [`ResearchNote` objects](../examples/provenance/README.md#scientific-records-and-evidence). For comparisons, supply linked design notes with `functional_features` and a common task and codebook ID in `method`. The report plots the fraction of feature labels shared for each pair: the size of the intersection divided by the size of the union. Different codebooks and uncoded notes are not compared. This retrospective comparison is a diagnostic of caller-supplied labels, not basin detection or a scientific score. See the [evaluation protocol](trajectory-study.md) for proposed validation.

The HTML is standalone and checksummed, and it does not load external resources. It includes notes, tool labels, and evidence paths and hashes, so keep it under the same privacy policy as `research.json`. It does not include raw message or reasoning blocks, tool payloads, or artifact bytes. Export selected trace text separately.

### Retain selected Pi message text

Install and use Kestrel as usual to leave trace retention off. To authorize local retention, select one native Pi v3 file (including from Pi ACP), its exact project directory, and the message roles you want to keep. Add `--trace-role assistant` separately to retain assistant text and the native block indexes for assistant tool calls. Preview shows the source, native session ID, roles, counts, and proposed destination without showing message bodies or writing files.

```sh
kestrel report --private --trace-project "$PROJECT" --trace-role user \
  --preview "$SESSION"
kestrel report --private --trace-project "$PROJECT" --trace-role user \
  --out "$PRIVATE_DIR/revision-1" "$SESSION"
```

A trace report includes `trace.json` alongside `research.json`, both pinned by `manifest.json`. It omits tool arguments and results, images, reasoning blocks, compaction summaries, and raw error payloads. Findings and recorded failure flags remain in `research.json`. Ordinary reports do not retain these text blocks. See [provenance exports](../examples/provenance/README.md#retaining-and-sharing-trace-text) for the schema, externally scheduled snapshots, and a reviewed HTTPS handoff.

### Claude Code and Gemini CLI session import

```sh
kestrel usage --claude
kestrel usage --gemini
kestrel findings --claude --json
kestrel report --gemini --out .kestrel/exports/gemini
```

Run these commands from the directory where the agent started, or pass selected files explicitly. Claude discovery uses `$CLAUDE_CONFIG_DIR/projects` or `~/.claude/projects` and checks the saved `cwd` rather than trusting the encoded directory name. Gemini discovery uses `.gemini/projects.json` under `$GEMINI_CLI_HOME` or the user's home, and checks the native project hash. Neither reader searches nested subagent logs.

Claude keeps one resource row per saved assistant response, preferring the most complete recorded output snapshot. Its input counter is uncached; the total needs input, output, cache reads, and cache writes. Gemini keeps one latest measured row per assistant message and counts explicit saved token totals, including physical history retained after a rewind. Neither format supplies a Kestrel cost estimate or invoice. A resumed file includes its recorded appended work. Identical copies are counted once, and `usage` rejects transcripts with known shared identities rather than combining inherited history. `report` keeps such sessions separate. `kestrel findings --claude` reads structured audits retained in successful hook attachments. It cannot reconstruct audits from old advisory text.

`kestrel findings --gemini` links saved tool results to private receipts alongside the native session. When copying `session-*.jsonl`, retain its matching `session-*.kestrel/` directory under the same stem. Usage can still be imported without the receipts, but a missing receipt does not produce a finding. The provider receives advisory text and a receipt identifier, not the structured audit.

### Codex local patch audits and rollout import

With Codex `0.176.0-alpha.11` or `0.180.0-alpha.5.1`, Kestrel can audit a successful native `apply_patch` that adds or updates one file in the study root. The hook requires an explicit local target and a matching completed `FileChange` in the active paginated rollout before opening the project manifest or evidence. It does not audit shell writes, nested paths, moves, deletions, patches to the manifest, or changes that resolve through a symlink.

From the study root, preview with `kestrel init --agent codex --project` and repeat with `--apply`. Kestrel adds one sealed entry to `PostToolUse` in the project's `.codex/hooks.json`, preserving other entries; `kestrel status --agent codex` reports it and `kestrel uninstall --agent codex --apply` removes only the unmodified managed entry. Add `--advisory` only to intentionally enable model-facing advice. The installer writes the entry below with the current interpreter and manifest path. To configure it manually instead, add the following entry to `PostToolUse` in the trusted project's `.codex/hooks.json`, preserving existing entries. Replace `/abs/python` with the absolute path to the interpreter containing Kestrel and use the canonical absolute path to the approved manifest. Quote paths inside `command` if they contain spaces. Approve the project and this hook through Codex's normal trust controls. To remove the hook, remove only the entry you added.

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "^apply_patch$",
        "hooks": [
          {
            "type": "command",
            "command": "/abs/python -m kestrel.integrations.command_hooks --harness codex --project /abs/study/kestrel.verify.json"
          }
        ]
      }
    ]
  }
}
```

The command records qualifying audits without model-facing output by default. Adding `--mode advisory` sends advice to the model's next request without replacing the native tool result. Advisory delivery was verified on macOS ARM64 with Codex `0.176.0-alpha.11` in the CLI and through Codex ACP `2.13.0`. For ACP, set `CODEX_PATH` in the bridge's launch environment to the absolute path of that Codex binary. Editor rendering is unverified. Codex `0.174.0` omits target locality in both launch paths, so the hook does not open evidence. Use `kestrel audit` explicitly when live verification is unavailable or when the patch is outside this scope. With an older manual hook, check which interpreter the command uses; point it to the updated wheel or remove the hook before passive use.

Select local paginated rollouts from Codex `0.174.0` or `0.176.0-alpha.11` explicitly. Kestrel does not search session directories or change Codex's retention settings.

```sh
kestrel usage --codex /path/to/rollout.jsonl
kestrel findings --codex /path/to/rollout.jsonl
kestrel report --codex --out .kestrel/exports/codex /path/to/rollout.jsonl
```

The reader counts per-response `token_usage_record.usage`, not cumulative thread and turn snapshots. Assistant counts refer to captured provider responses. Tool provenance links saved calls and typed file-change and command completions; the raw rollout is not copied. A resumed rollout includes its appended records. Identical complete snapshots count once, and conflicting snapshots of one session are rejected. `usage` rejects combining a known fork with other sessions; `report` keeps separate summaries without loading parent history. Cost and billed spend are unavailable. `findings` reads private Kestrel receipts next to the rollout, linked to completed native writes. Keep the matching `rollout-*.kestrel/` directory under the same stem when moving or copying a rollout. A rollout without its receipts still supplies usage and tool provenance, but advisory text alone does not reconstruct findings.

### Codex handoff verification

In a local project with a reviewed `kestrel.verify.json`, declare the files that constitute the
handoff in `outputs`. Each output must be evidence used by one of the manifest's verifiers.
For fluorescence training exports, `artifact_identity/v1` can check the source bytes and
`fluorescence_sft_handoff/v1` can compare all variant IDs, full sequences, and exact scores.
Both verifiers stream large evidence within Kestrel's capture limits.

```sh
kestrel init --agent codex --project --handoff
kestrel init --agent codex --project --handoff --apply
kestrel status --agent codex
```

The preview displays the project registration. Applying it pins the manifest's exact bytes and
installs project-local `UserPromptSubmit` and `Stop` hooks alongside the native patch hook.
Start a fresh local Codex session and use [Codex's hook trust controls](https://developers.openai.com/codex/hooks)
to approve the installed definitions. Add `--approval /path/outside/project/approval.json`
when an independent `kestrel run approve` receipt is required. After reviewing a manifest change,
repeat the explicit handoff setup and renew trust for any changed hooks. Uninstall with
`kestrel uninstall --agent codex --apply` to remove Kestrel's unmodified managed hooks.
The existing rollout and audit receipts remain available.

At `Stop`, Kestrel checks the declared deliverables regardless of how they were created. The local
sidecar records the Codex session and turn IDs, the pinned manifest and rollout header digests,
the Stop payload digest, and the existing audit findings with input and output evidence digests.
The saved Codex `task_complete` binds the receipt to a completed turn in the review. A successful
`apply_patch` can additionally have its own audit linked to the native file-change result.

A confirmed integrity violation produces a Codex hook warning. Missing evidence or a handoff
that the hook could not record produces a verification-incomplete warning. Kestrel deduplicates
identical warning requests within a session. `--handoff-advisory` is a separate opt-in that can
continue Codex once with advice after a confirmed violation. `--advisory` still controls patch
advice independently.

Open the [existing Kestrel run review](#compare-claude-code-codex-and-antigravity-in-the-tree-dashboard)
with the rollout and its matching `rollout-*.kestrel/` sidecar together:

```sh
kestrel run review review.html --codex-session /path/to/rollout.jsonl
```

If an expected turn has no usable Stop receipt, the review shows **Verification incomplete**.
When neither hook runs, coverage is unknown. The review can confirm saved output evidence and
turn provenance. Display of warnings depends on the Codex client. On the tested
`0.180.0-alpha.5.1` build, the terminal UI rendered the warning, and the desktop app-server
protocol exposed it in `hook/completed`. The noninteractive `codex exec` streams did not carry
the warning text in the tested runs.

### OpenCode writes and saved sessions

In a trusted OpenCode 1.19.6 project, preview with `kestrel init --agent opencode --project` and repeat with `--apply`. Kestrel appends the installed plugin's absolute `file:` URI to the `plugin` array in `opencode.json`, preserving existing entries, and prints the launch environment described below. Other Kestrel plugin URIs, such as one from an older manual installation, are reported and left unchanged. `kestrel uninstall --agent opencode --apply` removes only the managed URI. To add the entry manually, use the Python interpreter containing Kestrel to obtain the URI:

```sh
python -c 'from pathlib import Path; import kestrel; print((Path(kestrel.__file__).parent / "integrations/opencode.ts").resolve().as_uri())'
```

Set `KESTREL_PYTHON` to that interpreter's absolute path and `KESTREL_PROJECT` to the approved manifest's resolved absolute path in the environment launching `opencode` or `opencode acp`. Start from the approved project. Do not pass `--pure` when auditing writes because it disables plugins. Remove the plugin entry to disable monitoring; saved findings remain in existing sessions.

The plugin audits completed native `write` calls only when the input and completed paths agree within the approved project. It stores the audit in the completed tool's metadata. It leaves tool output text unchanged unless you launch with `KESTREL_ADVISORY=1`. Record-only delivery through the real harness has not been revalidated; use offline import and `kestrel audit` if that boundary is required. For an older manual installation, replace the plugin URI and interpreter with the updated versions or remove the plugin before passive use. Run `kestrel audit` for shell writes and other changes outside the monitored tool.

With OpenCode 1.19.6, export one selected session to a controlled directory. Compact JSON keeps the complete export on one source line, and `--sanitize` reduces exposure without making the export public.

```sh
mkdir -p .kestrel
opencode export --sanitize SESSION_ID | python -m json.tool --compact > .kestrel/opencode.json
kestrel usage --opencode .kestrel/opencode.json
```

The reader counts explicit token totals from saved `step-finish` parts and does not add the message or session totals. It accepts one session at a time because cross-session ancestry is outside its scope. Per-category counts and cost are unavailable because the export can contain default zeros.

`--sanitize` strips tool metadata, including the audits. To review findings, export without `--sanitize` into controlled storage because the file can contain raw prompts and tool payloads. Use `kestrel findings --opencode .kestrel/opencode.json` or `kestrel report --opencode --private --out .kestrel/exports/opencode .kestrel/opencode.json` on that private compact export.

## Measurement coverage and limits

| Source | What Kestrel projects from native records | What runtime instrumentation adds |
| --- | --- | --- |
| Pi v3 | Saved messages, model and thinking metadata, tool results and failure flags, user shell records, compaction and branch entries, and recorded assistant usage | Lifecycle and UI prompt boundaries for configured projects; optional linked audit and probe duration on supported file changes |
| Claude Code | Main-thread messages, tool calls and results, and usage per saved assistant response | Structured audits retained as hook attachments and linked by tool call ID |
| Gemini CLI | Main-session assistant usage and saved tool results, including captured older history | In advisory mode, local-write audit receipts linked through the native tool result |
| Codex | Per-response usage, saved tool calls, and typed file-change and command completions | Audit receipts for qualifying local file changes linked to native completions |
| OpenCode | Assistant step token totals from a selected export | Write audit metadata associated with the native tool call when preserved by export |
| Antigravity | Per-response assistant token counters (including `cache_read_tokens` and optional provider-reported cost), user turns, and inferred or uniquely matched native tool results, including physical history retained after a rewind | Private `transcript.kestrel/` audit receipts for qualifying `write_file` and `edit_file` actions, with optional `PreInvocation` advisory delivery |

The source records may contain text or tool payloads that a Kestrel report only references. These projections do not reconstruct effective instructions, the exact provider request, pre- and post-transformation payload pairs, every retry, delegated subagent history, or intermediate artifact versions that were never retained. Lifecycle events are Kestrel observations of harness callbacks, not proof of an uninterrupted session. Audit hashes describe the evidence read at the time of the audit; they do not retain that evidence or establish that a record was not deliberately changed. Freeze needed artifact versions separately. Pipeline stages and handoffs are identified by explicit run records rather than inferred from transcript text.

`usage --json` keeps assistant usage separate from `audit_seconds_sum` and `probe_seconds_sum`. The audit timer is inside the live probe where both are recorded. The Pi probe covers routing within the check and, when used, the verification subprocess; it omits work outside the check such as entry persistence. The probe sum can also include manual or overlapping checks, so it does not measure exclusive critical-path time. The model interval union, when timestamps exist, is not end-to-end elapsed time. The session report does not subtract these quantities or estimate uninstrumented duration. Tool compute, instrumentation CPU and memory, network effects, and human review time are unknown without separate measurements.

To compare added observations and local runtime cost in the Pi test fixture, run `KESTREL_TEST_PI=1 pytest tests/test_runtime_integrations.py::test_pi_recording_preserves_provider_context -o junit_family=xunit1 --junitxml=/tmp/kestrel-pi.xml` with Pi 1.8 and Kestrel on `PATH`. The test runs native, lifecycle-only, and record-only live audit conditions over the same two scripted writes. It compares the context delivered to the scripted provider, ignoring timestamps and tool elapsed metadata, and records process elapsed seconds, session bytes, and summed live probe seconds. It uses real Pi tool execution without paid inference. These measurements do not establish interference or scientific utility for other workloads, harnesses, or real providers. Claude CLI tests separately exercise a local scripted HTTP endpoint. See the respective setup sections for other adapters' validation limits.

### External measurements

If you already use [RTK](https://github.com/rtk-ai/rtk), keep its report as separate evidence with the RTK version, project selection, and collection time. RTK 1.2.0 exposes a project-filtered JSON summary via `rtk gain --project --format json`. The tested `--history --format json` invocation returned the same summary rather than per-delivery rows. This output reports command counts, estimated input, output and saved tokens, and RTK command time in milliseconds. It does not identify Kestrel sessions, native tool call IDs, or provider responses in the JSON summary. Kestrel does not import it into assistant totals or treat its savings as billed token reductions. Use independently measured provider usage, task outcomes, and retry behavior under controlled RTK-on and RTK-off conditions to assess those effects.

Preserve Git revisions and ordinary inputs in the pipeline package, and keep native session or profiler records in controlled storage under their own identifiers and units. Associate external measurements with a run only when an explicit run or call identity or the experimental setup establishes the link. Do not add overlapping measurements across sources.

## Reproduce and review an evaluation

Existing evaluation commands remain available by name. The synthetic recipe and toy grader run offline in an empty directory:

```sh
export KESTREL_SKIP_DOTENV=1
kestrel recipe starter
kestrel recipe lock starter.yaml --offline --out locked.yaml
kestrel recipe replay locked.yaml --offline --out artifact.json
kestrel review show artifact.json
kestrel run-agent --artifact artifact.json --agent toy --out result.json
```

Docker-backed Python recipe steps use a trusted Python image, a cleared environment, and a one-process limit. Transforms that need threads or subprocesses are not supported by that backend. For an external designer, put the replayed artifact at `<imports-dir>/recipe/<case-id>/artifact.json`, then use `kestrel bench run --designer recipe-import --imports-dir <imports-dir> --suite <suite>`. Lock source revisions, graders, and comparison rules before observing confirmation results. Keep confirmation inputs out of development runs.

Install the `review` extra for workbook export and import. Prepare a versioned rubric and, when including additional files, a separate evidence selection relative to `--runs-dir`. Export and fill in the workbook, then preview and confirm with the digest returned by the preview:

```sh
kestrel review export "$RUN_ID" --rubric rubric.json --runs-dir results --out review.zip
kestrel review import review.xlsx --runs-dir results
kestrel review import review.xlsx --runs-dir results --confirm "$CONFIRMATION"
kestrel review summary "$STUDY" "$RUBRIC_VERSION" --runs-dir results
```

Inspect review packages before sending them to reviewers. HTML attachments use a neutral extension by default; opt in with `--allow-html` only for trusted files. For retrospective comparisons, inspect `review coverage` before outcome judging. `review judge-prompts` exposes inputs for model review, and `review judge --replay` uses recorded responses. Live judging requires prior authorization and a model, USD cap, and wall-time cap. Report model scores separately from independent reviewer judgments.

## Compare two arms with publication figures

Install the `reports` extra (`fhkestrel[reports]`) to render deterministic SVG and PNG figures alongside the canonical comparison JSON and Markdown summary. Run `kestrel compare-report` on two arm JSON files or Kestrel run directories, or re-render directly from a saved `kestrel.ab_comparison/v1` JSON file with `--input`:

```sh
kestrel compare-report \
  --arm-a path/to/arm_a_run \
  --arm-b path/to/arm_b_run \
  --label-a "Arm A" --label-b "Arm B" \
  --anchor path/to/anchor.json \
  --audit path/to/blinded_audit.json \
  --title "Head-to-head comparison" \
  --out path/to/comparison_out

# Re-render report.md and figures from a canonical comparison.json
kestrel compare-report --input path/to/comparison_out/comparison.json --out path/to/rerender_out
```

The command requires a fresh `--out` directory and writes `comparison.json` (`kestrel.ab_comparison/v1`, with SHA-256 output checksums), `report.md`, and paired `*.svg` / `*.png` figures (`overlap_and_anchor`, `deterministic_checks`, `blinded_support`, and `cost_and_yield`, each generated when its corresponding input section is present). Pass `--no-figures` to write only `comparison.json` and `report.md` without Matplotlib. Working-anchor agreement metrics (recall, precision, F1, Jaccard, and overlap concordance) measure concordance against a reference set rather than primary-source ground truth, so supply `--audit` for blinded primary-source support rates with 95% Wilson score confidence intervals. Unposted spend remains `null` in `comparison.json` and is never plotted at `$0` in `cost_and_yield`; lower-bound, upper-bound, multi-turn, and incomplete child-usage caveats are carried through to both the Markdown table and figure annotations.

## Compare several models with one reference

`kestrel compare-models` reports how far each arm of a model comparison departs from one reference arm, and what each arm cost. The input is a `kestrel.model_comparison/v1` JSON file with a value and an optional cost for every arm, case and measure, where lower values are better. See [an example input and a seqforge importer](../examples/model-comparison).

```sh
kestrel compare-models --input comparison-input.json --out path/to/new_dir
```

Add `--importer MODULE:ATTRIBUTE` to read another format. The attribute receives the file's bytes and returns a `ModelComparison`. This option runs Python code with your privileges, so name only code you trust. `--no-figures` writes the JSON and Markdown without Matplotlib; otherwise install `fhkestrel[reports]`.

An arm's added value, `excess` in the JSON, is its value minus the reference's value on the same case. The interval on its mean comes from redrawing whole cases, with the draws, seed and quantiles given in the input. The default quantiles are 5% and 95%, so the upper end is a one-sided 95% bound and the pair is not a 95% confidence interval. With a margin, an arm is non-inferior when the upper end is below it, beyond the margin when the lower end is above it, and inconclusive otherwise. An arm that lacks a case gets no verdict. Each measure keeps its own verdict.

Kestrel computes these results itself. If the input also reports them, a difference above 1e-9 stops the command before it writes anything.

The new directory holds `comparison.json` with SHA-256 checksums of the input and outputs, `report.md`, and paired SVG and PNG figures: `added_by_arm`, `added_by_cost`, one `added_by_case_N` per arm, and `differences_by_kind` or `breakdown` when the input supplies them. Passing the written `comparison.json` back as `--input` renders it again and checks its saved results. `report.md` names each figure that was left out and why. An arm's cost is unknown when any of its completed cases has no cost, and unknown cost is never drawn as $0. The cost basis comes from the input and is printed on the figure.

The values measure distance from a reference arm. They are not error rates, because the reference can be wrong too. The interval covers variation between cases only; it does not cover variation between replicates beyond what each case's mean already contains.

## Watch labllm tasks while they run

`kestrel watch-tasks` checks the task folders that labllm writes, such as those of seqforge passes, against a plan made beforehand. It polls because these passes write from their own process, where agent hooks do not see them.

```sh
kestrel watch-tasks plan.json --out path/to/watch_dir
```

The plan is `kestrel.task_watch/v1` JSON. It names the task kind and version, the cases, the task folders of each arm with one folder per replicate, the model for each role, the only models a restricted role may use, a ceiling per pass, a stall time, and the path and SHA-256 of a registration file. See [the plan template](../examples/model-comparison/seqforge-watch.json). Relative paths start at the plan's directory.

The command polls every 30 seconds, or every `--interval` seconds, until every planned case has an ending and no process holds a task. `--once` polls one time. To continue after a restart, pass the same plan and `--out`.

Findings come in three groups. `harness` covers models, versions, spend, stopped passes, missing or unexpected cases, and stalls. `results` lists refused and unsettled cases and failed answer checks, which are outcomes to review and not harness failures. `study` covers version differences between tasks, the registration and the comparison report.

The output directory holds these files:

- `findings.jsonl` has one line each time a finding's status or detail changes, with the time of the poll.
- `audit.json` has all current findings. `kestrel run review review.html --follow-up path/to/watch_dir/audit.json` opens them in the review dashboard.
- `snapshots/` has the small JSON files that were checked, without answers. They keep the first 300 characters of reasons and failed-check messages, which can quote source text. Inspect them before sharing.
- `kestrel.verify.json` repeats the checks with `kestrel audit --registry kestrel.integrations.labllm_watch:REGISTRY`.

If the plan names a `comparison` file, the watch makes the `compare-models` report once, after every task has finished and the file can be read. `--importer` works as it does for `compare-models`. Only the command line can name an importer, because it runs code with your privileges. The watch never makes the comparison file itself.

The watch opens each database read-only, in one short transaction per poll, and never stops, repairs or writes to a run. These limits follow from what labllm records:

- The database has no times. The registration is shown to precede the outcomes only if the watch saw the planned file while no task had an outcome. Otherwise the order cannot be established.
- A pass records its spend when it ends. Until then the spend is reported as unknown, not zero.
- A held task without new outcomes for the stall time is reported as possibly stalled. One slow case looks the same.
- Models are compared by provider and name, not by settings such as effort.
- Only database layout 3 is read. A database with another layout, one that is busy, one left in the middle of a write, and a deleted folder each get their own finding.

## Run a campaign of agent tasks

`kestrel campaign` runs declared tasks through agents that speak the [Agent Client Protocol](https://agentclientprotocol.com) (ACP) and keeps a durable record in one SQLite file. Checking work with `kestrel audit` does not use it. Install the `acp` extra (`fhkestrel[acp]`) and an ACP agent, then write a plan:

```yaml
schema_version: kestrel.campaign/v1
id: binding-review
objective: Decide whether the reported affinity holds.
limits: {max_usd: 10, max_attempts: 6, attempt_seconds: 1800}
agents:
  reader: {command: [my-acp-agent], env: [MY_AGENT_API_KEY]}
investigations:
  - id: affinity
    objective: Extract and check the measurements.
    tasks:
      - id: extract
        agent: reader
        workspace: extract
        prompt: Read paper.txt and write the measurements to values.csv.
        outputs: [values.csv]
        reserve_usd: 3
      - id: check
        agent: reader
        workspace: check
        prompt: Check the units in values.csv and write your findings to report.md.
        depends_on: [extract]
        outputs: [report.md]
        reserve_usd: 3
```

Create each workspace directory first. `env` lists the names of variables to pass to the agent, because the store must not hold secret values.

```sh
kestrel campaign create plan.yaml
kestrel campaign run binding-review
kestrel campaign status binding-review
```

`create` starts nothing. `run` starts each ready task once, and the agents can spend money. Tasks run one at a time unless you set `max_parallel` in `limits`. With `max_parallel: 3`, one `run` keeps up to three attempts in progress, each in its own workspace. Two `run` commands on the same campaign each apply the limit separately. A task succeeds when the agent ends its turn normally and every file in `outputs` exists. List a file that the task may be unable to make, such as a figure that needs an uncertain package, in `optional_outputs` instead: the task succeeds without it, and `status` and the workspace say that it is missing. Kestrel archives the files that were made by SHA-256 and places the same bytes in the workspace of each dependent task. Success does not mean that the science is correct. Add a [check](#hold-dependent-tasks-until-a-check-passes) to test the outputs.

Task IDs have the form `campaign/investigation/task`, and attempts add a number, such as `binding-review/affinity/extract#1`. An attempt ends in one of four states:

| State | Meaning | Next step |
|---|---|---|
| `succeeded` | The turn ended and the required outputs were archived. | None |
| `failed` | The agent reported an error, a required output is missing, or a limit stopped the turn. | `kestrel campaign retry TASK` |
| `cancelled` | The agent confirmed that it stopped after `kestrel campaign cancel TASK`. | `retry` to run it again |
| `unknown` | The controller or agent stopped during the turn, so work may have happened. | Check what the attempt did, then `kestrel campaign resolve ATTEMPT --outcome failed --by NAME --reason TEXT` |

Kestrel records the intent to send a prompt before sending it and never repeats an `unknown` attempt by itself. An attempt that ends before its prompt is sent does not count, and the next `run` starts the task again. A task may set `model` to one that its agent offers. Kestrel chooses it before sending the prompt, and the attempt fails without cost if the agent does not offer it or does not switch. Without `model` the agent uses its own default, which can cost much more. `retry --resume` continues the agent's earlier session if the agent supports that, and otherwise fails before sending. `retry --agent NAME` uses another agent from the plan. A retry without `--resume` refuses to start while old outputs are in the workspace; `--set-aside` moves them into the campaign store. `--message TEXT` tells the agent what to correct. A resumed session receives only the message, and a new session receives the task's prompt followed by the message.

`max_usd` is enforced by reservation: an attempt starts only if its `reserve_usd` fits within the limit, and Kestrel asks the agent to stop once its reported cost passes the reservation. The agent may spend more before it stops. A resumed session is charged everything the agent reports for it, because some agents, Claude Code among them, count from zero again when a session resumes. For an agent that does not, this counts earlier spending twice and can stop a resumed attempt early; retry without `--resume` then. An agent that reports no cost is charged its whole reservation, and Kestrel cannot detect that it spent more, so also set a limit with the provider.

Kestrel denies every permission request and records it. An agent may be set to decide without asking, as Claude Code's auto mode does, and Kestrel then sees no request; each attempt records the permission mode that the agent reports. Apart from the permissions in a [plan that you approve](#open-the-workspace), Kestrel grants nothing, so an agent acts only within the permissions its own configuration grants. The agent runs with your user account, and a workspace directory does not confine it. Keep the store outside every workspace. It contains prompts, replies, tool titles, agent logs, and outputs, so keep it private. When an attempt ends, Kestrel stops every process left in the agent's process group. If the controller is killed while the agent or one of its commands keeps running, the attempt stays `running`, and `status` shows the process group to stop. Campaigns require macOS or Linux. The automated tests use a scripted agent. We also ran short campaigns with Claude Code 2.1.353 through `claude-agent-acp` 0.120.1, among them plans that Claude Code proposed in the workspace, and have not tried other agents.

To use Claude Code, install [`@agentclientprotocol/claude-agent-acp`](https://github.com/agentclientprotocol/claude-agent-acp) and set the agent's command to `[claude-agent-acp]`. If the agent's log says that it found no Claude program, set `CLAUDE_CODE_EXECUTABLE` to the path of `claude` and list that name in `env`. The agent loads your Claude Code settings, so commands that those settings allow run without asking Kestrel. To make it ask, and so be denied, add an `ask` rule to `.claude/settings.json` in the workspace.

### Hold dependent tasks until a check passes

A task can name a [verification project](#verify-scientific-work) that checks its outputs:

```yaml
      - id: extract
        agent: reader
        workspace: extract
        prompt: Copy the sentence that reports the sample size into quote.json.
        outputs: [quote.json]
        check: checks/kestrel.verify.json
```

When the agent's turn succeeds, Kestrel audits the archived outputs. If a required check does not pass, the task is `held` and its dependent tasks stay `blocked`. A check that is unverified or cannot run also holds the task. `kestrel campaign status` lists the checks that did not pass and the path of the full audit report. To continue, use `kestrel campaign retry TASK`. Kestrel does not tell the agent why the check failed, and no command overrides a held task. Set `on_failed_check: record` to keep the result without holding anything.

`create` stores the project and every reference file beside it, so an agent cannot change them during the campaign. Later edits to those files have no effect. Each evidence path must name one of the task's `outputs`, one of the `outputs` of a task it directly depends on, or a file beside the project. It cannot name an optional output. Only the built-in verifiers are available, and most of them read files up to 1 MiB; a larger output is held. A passed check establishes only what its verifier states.

### Abandon an investigation

```sh
kestrel campaign abandon binding-review/affinity --by NAME \
  --reason "The assay cannot resolve the difference." \
  --reopen-when "A calibrated assay is available."
```

Kestrel then starts no attempts in that investigation, and `run` no longer waits for its tasks. Its results, costs, reason, and reopening condition stay in the record. Kestrel does not evaluate the condition; a person runs `kestrel campaign reopen INVESTIGATION --by NAME --reason TEXT` when it is met. Cancel any active attempt before abandoning. Both commands refuse to run in an agent session marked with `KESTREL_AGENT_SESSION=1`.

Opening a store from an earlier version upgrades it in place, after which the earlier version refuses to use it. Finish running campaigns before you upgrade Kestrel.

## Open the workspace

The workspace shows campaigns in your browser and lets you run them. Install the `workspace` extra (`fhkestrel[workspace]`), then start it with the store you want to see:

```sh
kestrel workspace --store .kestrel/campaigns --code path/to/project
```

The command prints a link and opens it. The middle of the page is one map with two depths:

- **Tasks** come first. The map draws each investigation with its tasks. A dotted line is a dependency that the plan declares. A green line means that the later task received the exact files that the earlier one produced. Kestrel draws no line between an agent and any helper agents it starts, because the agents do not report them.
- **Code** is inside a task. Double-click a task, or press **Open code**, to map the Python code in its workspace. The path at the top leads back to the campaign. The `--code` folder belongs to no task, so it has its own entry, **Project code**, on the left. The map shows the files as they are now. Links are read from the source, so they do not show what ran. The code map needs Node.js 20 or later.

To start a campaign, press **New campaign** and say what you want to find out. An agent reads the folder you name and proposes investigations, tasks, and spending limits, which the page draws before anything exists. Approve the plan, ask for changes, answer the agent's questions, or reject it. Approval covers only the version you read, and it creates the campaign without starting it. The page lists the files that the plan requires and those that may be missing. The planning agent makes that list, so check that every file you asked for is in it. For each task the page lists the model, the files it writes, and what it must read, run, or contact. The agent picks the model from those that it offers, and the page says so if it picked none. The plan sets no agent or variables: every task uses the agent that planned it, in a new folder that Kestrel chooses. If Kestrel could not create the plan, the page says why and offers that as your next message. Every version, your messages, and your decision stay in the store. The planning agent spends from its own limit, $1 unless you change it. It runs in the folder you name, so the store must be outside that folder, and no other task can use the folder meanwhile. Kestrel starts Claude Code there with only its tools for reading and searching files, and in the mode that asks before it reads elsewhere, so it cannot change a file or run a command whatever your own settings allow. If Claude Code does not switch to that mode, the attempt fails before its prompt is sent. Your own Claude Code hooks still run. Any other agent plans under its own settings, which may let it act. You can also write the plan yourself, in the page or as a file.

With Claude Code, approval also gives each task those permissions. The approval keeps them in the store, and Kestrel sends them with every session of the task. Claude Code then ignores the settings files and `CLAUDE.md` in the task's folder, so a command that writes there cannot change the permissions. To change them, propose a new plan. Campaigns approved by an earlier version of Kestrel keep their permissions in `.claude/settings.local.json`, start only if that file is unchanged, and run without the sandbox described below. A task may then read and write in its own folder, read the listed files, run the listed commands exactly as written, and fetch from the listed hosts. Kestrel adds the approved commands to each task's prompt, because a command that differs in any character is refused. Kestrel also sets the mode in which Claude Code asks about everything else, and denies what it asks. If Claude Code does not switch to that mode, the attempt fails before its prompt is sent. Your own Claude Code settings still apply, so anything they allow stays allowed. Kestrel refuses a plan that asks for wildcards, shell operators, missing files, or a folder that holds the work of other tasks. Claude Code runs the listed commands in its own [sandbox](https://code.claude.com/docs/en/sandboxing), and does not run them if the sandbox is unavailable; on Linux it needs `bubblewrap` and `socat`. There a command can write only in the task's folder and Claude Code's temporary folder, and contact only the listed hosts. It cannot read your home folder, other disks, the folder you named, or the store, except for the task's own folder, the files that the plan lists, and the Python installation of a listed command, which the page shows before you approve. It can read other files on the computer as you can. A plan must list any other folder in your home folder that a command needs, such as a package installed elsewhere. `sandbox` entries in your own Claude Code settings can widen these limits, and `excludedCommands` there turns the sandbox off for the commands it names. Claude Code does not call its sandbox a security boundary, and Kestrel's use of it was tested only on macOS. So treat a listed command as if it had the access of your account. For other agents Kestrel sets no permissions and says so; allow the permissions in the agent's own settings. A task shows any request that was denied.

Select a task to follow its agent, read what each check found and which file versions it read, open archived files, and stop, correct, or retry it. Select an investigation to abandon or reopen it with your reasons. The page shows the state of the work, the result of the checks, and unknown costs separately. Kestrel has no field for a scientific conclusion, so the page never shows one.

Each run is a separate process. Closing the page or stopping the workspace does not stop it, and the page shows its progress when you return. You cannot send a message while an agent is working, because Kestrel starts one turn for each attempt. Stop the attempt, then continue its session with a message.

The workspace listens only on `127.0.0.1`. The link holds a secret token that changes each time you start the workspace, and your browser remembers it so that you can reopen the page. Anyone who has the link can start agents with your user account, so do not share it. The command refuses to start in an agent session marked with `KESTREL_AGENT_SESSION=1`. An agent runs with your user account and could still find the token, so the workspace is not a barrier against an agent you do not trust.

## Read existing run records

`kestrel.models.run.load_bench_run()` validates decoded `run.json`, and `kestrel.api.store.RunStore` opens saved runs. `kestrel.api.usage.UsageStore` projects saved measurements, and `kestrel.api.run_review.run_review()` links execution and evidence records that may contain excerpts. Keep these projections private unless cleared for disclosure. See [pipeline packages](pipelines.md) for stage execution and recovery. To reproduce software retired from a frozen study, use the pinned historical revision and environment rather than substituting a new method.


### Compare Claude Code, Codex and Antigravity in the tree dashboard

Give each run the same reviewed `kestrel.verify.json` when the goal is to
compare monitoring modes. Approve the exact project digest with
`kestrel run approve` and keep the approval receipt outside the agent workspace.
Keep the CLI's native recording local. Supply any combination of the supported
recordings to the existing tree dashboard:

```sh
kestrel run review comparison.html \
  --claude-session /path/to/claude-session.jsonl \
  --codex-session /path/to/codex-rollout.jsonl \
  --antigravity-session /path/to/conversation-uuid/transcript_full.jsonl \
  --layout comparison-layout.json
```

Repeat each session option for multiple runs. A layout can group sessions by
scenario and assign human-readable labels using their native session IDs.
The offline dashboard includes normalized observations, audit findings and
recorded advice. Review its contents before sharing.

Use the project-local Claude Code setup described above. On Codex with the
supported paginated rollout, a trusted project `PostToolUse` command for
`apply_patch` can invoke `python -m kestrel.integrations.command_hooks --harness
codex --project ABSOLUTE_MANIFEST --approval ABSOLUTE_APPROVAL --mode record`.
For advisory use `--mode advisory`. Keep the rollout with the Kestrel receipt
file written next to it. The adapter audits completed local patches with one
monitored root-level output, including a patch that also writes unmonitored
files. Shell writes are outside this hook's coverage.

On Antigravity App or Antigravity CLI, run `kestrel init --agent antigravity --project`
from the trusted project root to preview adding a sealed `kestrel-verification` entry
to `.agents/hooks.json`, then repeat with `--apply` (add `--advisory` only to
intentionally enable `PreInvocation` model-facing advice, and `--approval APPROVAL` to
require an external operator approval receipt). `kestrel status --agent antigravity`
reports the managed hook, and `kestrel uninstall --agent antigravity --apply` removes
only the unmodified `kestrel-verification` entry while preserving other hooks. Receipts
are written to `transcript.kestrel/` beside the native Antigravity transcript
(`~/.gemini/antigravity/brain/<uuid>/.system_generated/logs/`,
`~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/`, or
`~/.gemini/antigravity-ide/brain/<uuid>/.system_generated/logs/`), outside the project
workspace. `kestrel watch-sessions` scans all three roots under Antigravity, prefers
`transcript_full.jsonl` over compact `transcript.jsonl`, and deduplicates byte-identical
transcript copies while preferring the copy with bound Kestrel receipts. Each
`PLANNER_RESPONSE` counts `input_tokens`, `cache_read_tokens` (separate from
`input_tokens` and included in `total`), `output_tokens`, and optional
`reasoning_tokens`/`thinking_tokens`; provider-reported cost is recorded only when
explicitly present in the transcript (Antigravity App 2.38.0 emits token counters without
a USD cost field, so cost stays unavailable rather than estimated from a local price
table). Rewound turns retained in an append-only transcript keep their physical token and
tool history, and Kestrel refuses to bind a receipt ambiguously across repeated step
indices. For manual CLI runs with explicit receipt directories, invoke
`python -m kestrel.integrations.antigravity_session --event post-tool --project
ABSOLUTE_MANIFEST --approval ABSOLUTE_APPROVAL --receipts ABSOLUTE_RECEIPT_DIRECTORY`
(and `--event pre-invocation` for advisory mode). Keep Antigravity's
`transcript_full.jsonl` in a directory named with its native conversation UUID. The
dashboard recognizes delivered advice when the matching system message appears in the
native recording.

[`examples/agent-comparison`](../examples/agent-comparison/README.md) automates
this setup: it launches each agent on the same reviewed tasks in fresh
workspaces and writes the offline comparison dashboard and a CSV of runs.
