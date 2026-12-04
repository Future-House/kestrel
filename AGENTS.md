# Kestrel

Follow the shared `AGENTS.md` at the workspace root when present. This file is the Kestrel-specific contract. Human docs in this repository (`README.md`, `docs/`) are public product writing.

Kestrel is a CLI- and Python-first scientific verification library with existing evaluation and review workflows. Keep versioned scientific records and approval paths usable without the optional loopback HTTP API. Treat tables, figures, reports, and trace integrations as adapters over those records; do not add an application or a mandatory presentation dependency. Keep figure titles, subtitles, and explanatory captions in the accompanying report, outside the image. Keep axis labels, legends, and panel identifiers needed to read the figure. Do not use a middle dot as a text separator in figures; use parentheses for qualifiers or a line break for distinct fields. Domain prompts, gold files, path templates, identifiers, and graders belong on the consuming project's suite, artifact `extra`, or a `python:` callable. Core does not import a sibling science checkout. Keep internal and fellow project names, paths, and study details out of public documentation. Use standalone synthetic examples and keep project bindings in the consuming workspace.

## Branches

The GitHub default branch is `master`. Base independent work on freshly fetched `origin/master`, not on a branch from a squash-merged PR. For an existing PR, retain its published branch. Before pushing an integration, compare it with `origin/master` and run the offline checks on the integrated tree.

## Use Kestrel as a user

Do Kestrel work through the same supported interfaces a human or agent user would use: the CLI, the public Python API, or a supported HTTP API or MCP integration. Do not write one-off scripts or use private internals to bypass work Kestrel can do. Use supported configuration and extension points for project-specific needs. If a generally useful capability is missing, implement and test it in Kestrel, then rerun the original task through the supported interface and verify the resulting artifact there. Use internal code for diagnosis and regression tests, not to produce the final result. If a supported path remains blocked, report the gap instead of silently working around it.

## Development conventions

Log layout uses `--run-id`, `--complete-log-dir`, or artifact `extra.complete_log_id` (fields from `case_id`, `family`, `utc`, `replicate`, and task `reference` scalars). Default is `{case_id}/{utc}`. File scoring uses `kestrel.metrics.file_json.FileJsonScore` and `extra.score_fn`. Stage freeze uses `prepare_log_for_promote(..., names=..., source_name=...)`. Repeatable `--artifact` and `--repeats` write `kestrel.batch_run/v1` (`batch.json`). `--max-batch-usd` caps the observed sum for the command; default `--stop-on-incomplete` skips remaining replicates.

Pipeline improvement: Kestrel grades; the scientist edits one factor on the consuming suite; cheaper variants need a logged `VariantSet` and `kestrel stages decide`. Details: `docs/usage.md` (Spliced stages). GEPA text search is wired for trusted development-only callbacks; run `pytest tests/test_gepa.py` with `.[gepa]` to exercise actual GEPA using scripted reflection. That test does not sandbox the callbacks or authorize live use.

Optional dependent: Edison platform via `edison-client` and `EDISON_PLATFORM_API_KEY`. Live Kosmos or Edison needs `--allow-paid-api` and an explicit `--max-usd` / `--max-wall-s`. Do not `GET` org-wide task lists. `PYTHONUNBUFFERED=1` on Python commands.

Finish a session with `pytest` and `ruff check src tests`. On changes to the Pi monitor, run `KESTREL_TEST_PI=1 pytest tests/test_verification.py tests/test_trajectory.py` with Pi 1.8 and the checkout installed in the test environment; the fixture uses a scripted local provider. Update `docs/architecture.md` and `docs/usage.md` when built vs planned status changes. Keep unpublished study plans, notes, one-off scripts, and demo outputs under gitignored `.kestrel/` or in the consuming workspace. Public examples and regression fixtures must run without a sibling checkout.

Pipeline packages (`kestrel pipeline`, `docs/pipelines.md`): imports read the source and never execute or write to it. Output goes to `.kestrel/pipelines/` or an explicit `--root`; never overwrite a package. `pin` after editing a package. `examples/pipelines/table-profile` is checked by `tests/test_pipelines.py`.
