# Kestrel

Base independent work on freshly fetched `origin/master`. Preserve the published branch for work on an existing PR. Follow the shared workspace `AGENTS.md` when present.

## Parallel work

- Before starting parallel work, name one integration owner, one landing branch or PR, the current base commit, and who owns each shared file. Record explicit commit and merge permissions.
- Use temporary worktrees. Each worker hands off a scoped commit, test evidence, and any unmerged dependency. If commits are not authorized, ask before starting dependent work; do not leave the only copy of completed work in a dirty checkout.
- Integrate small changes promptly. The owner reconciles shared files, tests the combined candidate, and records which topic changes landed or were superseded. Retire branches only after verifying the intended changes on the base, confirming the worktree is clean, and checking for unmerged dependents. Preserve dirty or user-owned work, ask before removing a user-owned checkout, and do not rewrite published history.

## Repository contracts

Kestrel verifies scientific work through the CLI and Python library. Keep requirements, evidence, findings, grades, and judgments distinct. Preserve versioned records and historical replay. Do not add a harness, UI, or workflow engine. Keep domain prompts, identifiers, data, and graders in the consuming workspace. Use the CLI or public Python API for workflows and standalone synthetic fixtures in the tests. Tests and their fixtures must not name consuming projects or depend on sibling checkouts. Paper and query bodies, private logs, and unpublished evidence belong in controlled storage or gitignored `.kestrel/`.

Install `.[dev,review]` and run `pytest` and `ruff check src tests`. For monitoring or trajectory changes, run `KESTREL_TEST_PI=1 pytest tests/test_runtime_integrations.py tests/test_verification.py tests/test_trajectory.py` with Pi 1.8 and the installed CLI on `PATH`; this starts Pi with a scripted local provider. Set `KESTREL_TEST_PI_ACP=1` and `KESTREL_TEST_CLAUDE=1` when those local programs are available. Test GEPA changes with `.[gepa]` and `pytest tests/test_gepa.py`. Update `docs/architecture.md` and `docs/usage.md` when public contracts change.

Live Edison or Kosmos requires approved `--allow-paid-api`, `--max-usd`, and `--max-wall-s`. Do not fetch org-wide task lists. Repeatable `--artifact` and `--repeats` produce `kestrel.batch_run/v1` (`batch.json`); `--max-batch-usd` limits the observed sum, and `--stop-on-incomplete` skips remaining replicates. Use `--run-id`, `--complete-log-dir`, or `artifact.extra.complete_log_id` for log layout; the default is `{case_id}/{utc}`. Use `FileJsonScore` and `extra.score_fn` for file scoring and `prepare_log_for_promote` for stage freeze. Pipeline import is read-only at the source and must not overwrite a package. Pin edited packages before use (see `docs/pipelines.md`).
