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

A successful Pi `write` or `edit` triggers a scoped audit if a subject declares the target. A manifest edit triggers a full audit. The extension saves the outcome and appends bounded advisory text to the tool result. Shell writes and other tools may escape observation; run `/kestrel-verify` in Pi or `kestrel audit` afterward. To configure one session instead of installing, use `pi -e "$(kestrel verify pi-extension)" --kestrel-project kestrel.verify.json`. The explicit flag or `KESTREL_PROJECT` overrides manifest discovery.

Feedback can contain evidence details visible to your provider. Configure it only when that disclosure is authorized. The extension runs with Pi's permissions; it does not enforce requirements, isolate tools, or redact raw sessions. Kestrel leaves the agent's capture and retention policy unchanged. Use controlled storage for logs and private exports. `.kestrel/` is ignored in this repository; other repositories need their own ignore rules.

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

## Testing the runtime adapters

With the development install on `PATH`, run the genuine scripted-provider checks:

```sh
KESTREL_TEST_PI=1 KESTREL_TEST_PI_ACP=1 KESTREL_TEST_CLAUDE=1 \
  pytest tests/test_runtime_integrations.py tests/test_verification.py tests/test_trajectory.py
```

These checks require Pi 1.8, `pi-acp`, and Claude Code on `PATH`. The ACP test verifies a handshake, prompt, file write, and client feedback; it does not exercise Zed UI startup or rendering. Claude Code can invoke `python -m kestrel.integrations.command_hooks --harness claude-code --project /absolute/path/kestrel.verify.json` from its `PostToolUse` hook using a Python interpreter with Kestrel installed. Register the `Write|Edit|MultiEdit` matcher in trusted Claude settings. The hook returns advisory `additionalContext` and does not save its observation. Codex has no validated installation or runtime path.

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
