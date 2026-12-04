# Usage

## Verify scientific work

Copy [the verification example](../examples/verification) into a directory you control. In `kestrel.verify.json`, set the objective, requirements, and subjects for your study. A requirement applies to every subject with its `applies_to` kind. Evidence paths must resolve within the manifest directory. Kestrel reads regular files up to 1 MiB; review the manifest to ensure it selects the intended evidence.

```sh
kestrel audit
mkdir -p .kestrel
kestrel audit --json > .kestrel/audit.json
```

Change the example quotation's count from `32` to `33` for a failed finding. Remove the source file for `unverified`; restore both files to recover. Malformed or unavailable evidence can produce `error`. Exit code `0` means an audit was produced, even if findings failed; an invalid project exits with code `2`. Audit JSON includes local paths, identifiers, and hashes. Keep it and the assessed artifact versions in controlled storage.

In Python, use `kestrel.verification.audit(project, root, registry)` with a validated `Project` and a mapping from versioned IDs to `Verifier` instances. Each verifier declares the artifact roles it receives and returns a `Result` from the captured bytes. To load custom code, use a trusted Python caller or `kestrel audit --registry MODULE:ATTRIBUTE`. Passing this option authorizes Python module code to run with your privileges; an artifact or manifest cannot select imports. See [the built-in verifier families and custom example](../examples/scientific_verification).

## Monitor Pi writes

With Pi 1.8 and `kestrel` on the same `PATH`, run `kestrel init --project` in the study directory to preview approval, then repeat with `--apply` and restart Pi. Approval follows the manifest's absolute path, not its contents. It still requires Pi project trust. Installing without `--project` grants no manifest approvals. After upgrading the wheel, run `kestrel init --apply` to update the managed copy while retaining approvals. `kestrel uninstall --apply` removes the managed adapter and all approvals, leaving logs and other settings in place. A modified or unmanaged extension is left untouched.

A successful Pi `write` or `edit` triggers a scoped audit if a subject declares the target. A manifest edit triggers a full audit. The extension saves the outcome and appends bounded advisory text to the tool result. Shell writes and other tools may escape observation; run `/kestrel-verify` in Pi or `kestrel audit` afterward. To configure one session instead of installing, use `pi -e "$(kestrel verify pi-extension)" --kestrel-project kestrel.verify.json`. The explicit flag or `KESTREL_PROJECT` overrides manifest discovery. Pi can buffer a fresh session until the first assistant message, and a shutdown entry requires graceful teardown. Missing entries do not show that a session was inactive or closed.

Feedback can contain evidence details visible to your provider. Configure it only when that disclosure is authorized. The extension runs with Pi's permissions; it does not enforce requirements, isolate tools, or redact raw sessions. Kestrel leaves the agent's capture and retention policy unchanged. Use controlled storage for logs and private exports. `.kestrel/` is ignored in this repository; other repositories need their own ignore rules.

## Monitor Claude Code writes

From the project directory that contains `kestrel.verify.json`, preview with `kestrel init --agent claude-code --project`. Repeat with `--apply` to authorize automatic audits and model-facing feedback for that manifest. Kestrel updates the project's `.claude/settings.local.json`, preserving unrelated settings and hooks. Keep this machine-local file out of version control. Launch Claude Code normally from the project and use its usual project trust and tool approvals.

The managed `PostToolUse` hook matches `Write`, `Edit`, and `MultiEdit`. It returns advisory `additionalContext` without replacing the tool result or saving the observation. `kestrel status --agent claude-code` reports the configured hook. Repeat the init command to preview or apply an update after moving the wheel to a different environment. Run `kestrel uninstall --agent claude-code` to preview removal and repeat with `--apply` to remove only the unmodified managed hook. A changed managed entry is left in place for manual review.

## Monitor Gemini CLI writes

Gemini CLI 0.72.0 can run the advisory command from a trusted project. Add a `write_file` matcher to `hooks.AfterTool` in the project's `.gemini/settings.json`, preserving existing entries. Replace `/absolute/path/to/venv/bin/python` with the interpreter containing Kestrel and use the approved manifest's absolute path. Quote paths with spaces for the shell that runs the hook.

```json
{
  "hooks": {
    "AfterTool": [{
      "matcher": "^write_file$",
      "hooks": [{
        "name": "Kestrel verification",
        "type": "command",
        "timeout": 5000,
        "command": "/absolute/path/to/venv/bin/python -m kestrel.integrations.command_hooks --harness gemini --project /absolute/path/to/kestrel.verify.json"
      }]
    }]
  }
}
```

Use the agent's normal workspace trust and tool approvals. The hook scopes the audit to the explicitly selected project; it requires a successful `write_file` event whose input and result agree on the target. The hook returns advisory context without replacing or persisting the result. Remove only the Kestrel entry to disable it. Kestrel does not manage Gemini settings.

The command hook accepts at most 1 MiB of hook JSON and returns an empty response for malformed inputs without echoing the payload. Advice includes at most five finding messages, each truncated to 400 characters; run `kestrel audit` for the full report.

## Summarize saved research activity

```sh
kestrel usage
kestrel usage /path/to/session.jsonl --budget-usd 3
kestrel findings
kestrel report --out .kestrel/exports/revision-1
```

Without paths, these commands use Pi's default session directory for the launch directory. For custom locations, supply the files explicitly. `usage` refuses to combine known forks with other sessions because copied ancestors can inflate the totals. A single fork includes its captured history. `report` writes separate per-session summaries and does not sum them.

Complete totals require explicit token counts for all captured assistant messages. Cost subtotals retain their basis and currency. `usage --budget-usd` applies only to catalog-estimated assistant USD, and missing measurements can make the comparison indeterminate. This is not billing or enforcement. Audit and enclosing probe times are separate, overlapping measurements of recorded verification activity.

The reader covers all branches saved in a Pi v3 file. Private outputs include paths, findings, and recorded model and tool labels, but omit raw messages and tool payloads. Observations link to source line numbers and digests. Re-run after an unterminated final line finishes. Aggregate outputs omit individual findings, but fingerprints and small counts can still identify a session. Review any export before sharing.

### Claude Code and Gemini CLI session import

```sh
kestrel usage --claude
kestrel usage --gemini
kestrel findings --claude --json
kestrel report --gemini --out .kestrel/exports/gemini
```

Run these commands from the directory where the agent started, or pass selected files explicitly. Claude discovery uses `$CLAUDE_CONFIG_DIR/projects` or `~/.claude/projects` and checks the saved `cwd` rather than trusting the encoded directory name. Gemini discovery uses `.gemini/projects.json` under `$GEMINI_CLI_HOME` or the user's home, and checks the native project hash. Neither reader searches nested subagent logs.

Claude keeps one resource row per saved assistant response, preferring the most complete recorded output snapshot. Its input counter is uncached; the total needs input, output, cache reads, and cache writes. Gemini keeps one latest measured row per assistant message and counts explicit saved token totals, including physical history retained after a rewind. Neither format supplies a Kestrel cost estimate or invoice. A resumed file includes its recorded appended work. Identical copies are counted once, and `usage` rejects transcripts with known shared identities rather than combining inherited history. `report` keeps such sessions separate. A live Claude or Gemini advisory does not become a Kestrel finding in an imported transcript.

### Codex rollout usage and provenance

Select local Codex 0.174.0 paginated rollout files explicitly. Kestrel does not search Codex's session directories or change its retention settings.

```sh
kestrel usage --codex /path/to/rollout.jsonl
kestrel report --codex --out .kestrel/exports/codex /path/to/rollout.jsonl
```

The reader counts per-response `token_usage_record.usage`, not cumulative thread and turn snapshots. Assistant counts refer to captured provider responses. Tool provenance links saved calls and typed file-change and command completions; the raw rollout is not copied. A resumed rollout includes its appended records. Identical complete snapshots count once, and conflicting snapshots of one session are rejected. `usage` rejects combining a known fork with other sessions; `report` keeps separate summaries without loading parent history. Cost and billed spend are unavailable. Hook output is not imported as a Kestrel finding.

Codex 0.174.0 delivers PostToolUse for native `apply_patch` and for Bash, but the patch payload does not distinguish a local filesystem from a remote target. Kestrel therefore does not open evidence or install a Codex feedback hook. Use `kestrel audit` explicitly on a local project when the evidence is available.

### OpenCode session token totals

With OpenCode 1.19.6, export one selected session to a controlled directory. Compact JSON keeps the complete export on one source line, and `--sanitize` reduces exposure without making the export public.

```sh
mkdir -p .kestrel
opencode export --sanitize SESSION_ID | python -m json.tool --compact > .kestrel/opencode.json
kestrel usage --opencode .kestrel/opencode.json
```

The reader counts explicit token totals from saved `step-finish` parts and does not add the message or session totals. It accepts one session at a time because cross-session ancestry is outside its scope. Per-category counts and cost are unavailable because the export can contain default zeros. Kestrel does not install an OpenCode plugin or copy its session storage.

## Testing the runtime adapters

With the development install on `PATH`, run the genuine scripted-provider checks:

```sh
KESTREL_TEST_PI=1 KESTREL_TEST_PI_ACP=1 KESTREL_TEST_CLAUDE=1 \
KESTREL_TEST_CODEX_BIN=/path/to/codex KESTREL_TEST_OPENCODE_BIN=/path/to/opencode \
KESTREL_TEST_GEMINI_BIN=/path/to/gemini \
  pytest tests/test_runtime_integrations.py tests/test_verification.py tests/test_trajectory.py \
    tests/test_claude_session.py tests/test_codex_session.py tests/test_gemini_session.py \
    tests/test_opencode_session.py
```

The checks use Pi 1.8, `pi-acp`, and Claude Code 2.1.321 on `PATH`, and the pinned Codex, Gemini CLI, and OpenCode versions above. The ACP test verifies a handshake, prompt, file write, and client feedback. Zed's discovery of `pi-acp` and `kestrel`, launch from the editor project, and UI rendering of feedback have not been verified. The Codex process check verifies hook delivery, the unavailable advisory for a patch without local target identity, and saved usage. Automatic audit and repair are unsupported until Codex establishes local target ownership.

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

## Read existing run records

`kestrel.models.run.load_bench_run()` validates decoded `run.json`, and `kestrel.api.store.RunStore` opens saved runs. `kestrel.api.usage.UsageStore` projects saved measurements, and `kestrel.api.run_review.run_review()` links execution and evidence records that may contain excerpts. Keep these projections private unless cleared for disclosure. See [pipeline packages](pipelines.md) for stage execution and recovery. To reproduce software retired from a frozen study, use the pinned historical revision and environment rather than substituting a new method.
