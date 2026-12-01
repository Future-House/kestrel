# Kestrel

Follow the shared `AGENTS.md` at the workspace root when present. This file is the Kestrel-specific contract. Human docs in this repository (`README.md`, `docs/`) are public product writing.

Kestrel is a CLI- and Python-first scientific evaluation library. Keep versioned scientific records and approval paths usable without the optional loopback HTTP API. Treat tables, figures, reports, and trace integrations as adapters over those records; do not add an application or a mandatory presentation dependency. Domain prompts, gold files, path templates, identifiers, and graders belong on the consuming project's suite, artifact `extra`, or a `python:` callable. Core does not import a sibling science checkout. Keep internal and fellow project names, paths, and study details out of public documentation. Use standalone synthetic examples and keep project bindings in the consuming workspace.

Log layout uses `--run-id`, `--complete-log-dir`, or artifact `extra.complete_log_id` (fields from `case_id`, `family`, `utc`, `replicate`, and task `reference` scalars). Default is `{case_id}/{utc}`. File scoring uses `kestrel.metrics.file_json.FileJsonScore` and `extra.score_fn`. Stage freeze uses `prepare_log_for_promote(..., names=..., source_name=...)`. Repeatable `--artifact` and `--repeats` write `kestrel.batch_run/v1` (`batch.json`). `--max-batch-usd` caps the observed sum for the command; default `--stop-on-incomplete` skips remaining replicates.

Pipeline improvement: Kestrel grades; the scientist edits one factor on the consuming suite; cheaper variants need a logged `VariantSet` and `kestrel stages decide`. Details: `docs/roadmap.md` (Pipeline improvement loop). GEPA text search is wired for trusted development-only callbacks; run `pytest tests/test_gepa.py` with `.[gepa]` to exercise actual GEPA using scripted reflection. That test does not sandbox the callbacks or authorize live use.

Optional dependent: Edison platform via `edison-client` and `EDISON_PLATFORM_API_KEY`. Live Kosmos or Edison needs `--allow-paid-api` and an explicit `--max-usd` / `--max-wall-s`. Do not `GET` org-wide task lists. `PYTHONUNBUFFERED=1` on Python commands.

Finish a session with `pytest` and `ruff check src tests`. Update `docs/architecture.md` and `docs/usage.md` when built vs planned status changes. Examples may show one consuming suite; they are not core APIs.

Pipeline packages (`kestrel pipeline`, `docs/pipelines.md`): imports read the source and never execute or write to it. Output goes to `.kestrel/pipelines/` or an explicit `--root`; never overwrite a package. `pin` after editing a package. `examples/pipelines/table-profile` is checked by `tests/test_pipelines.py`.
