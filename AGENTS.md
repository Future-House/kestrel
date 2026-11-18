# AGENTS.md — instructions for Pi sessions and contributors

## Project

Kestrel: scientist-guided construction, validation, and execution of custom agent
evaluations. Research prototype. Read `docs/research_plan.md` and `docs/architecture.md`
before changing behaviour.

## Commands

```bash
uv venv --python 3.12 && uv pip install -e ".[dev,ldp,api]"  # setup (ldp/api extras optional)
.venv/bin/pytest                                           # all tests (offline)
.venv/bin/ruff check src tests && .venv/bin/ruff format src tests
.venv/bin/kestrel bench run --suite src/kestrel/examples/design_bench --runs-dir /tmp/kruns --run-id dev
```

Tests must pass with and without the `ldp` extra (Aviary tests use `importorskip`).

## Conventions

- Python ≥ 3.11, pydantic v2 `StrictModel` (extra="forbid") for schemas, Typer CLI, ruff (line 100).
- Schemas are versioned (`schema_version`, metric `version`). Changing semantics ⇒ bump version.
- Base deps stay at pydantic/pyyaml/typer. Anything else goes in an extra and is imported lazily.
- Small, typed, pure functions; tests for every new grader, metric, mutation, and adapter.

## Invariants (do not break)

1. Designers (`EvalDesigner`; pre-M1 name: baselines) receive `request.designer_view()` (intent, capabilities, constraints, acceptance criteria, the AUT's static `AgentSpec` without its adapter handle) and a `DesignContext` (candidate data and configuration only). They never see agent run results, variants/mutations, detections, or held-out tuning signals; `bench` runs every design before any agent or variant (see `designers/base.py`). A study arm granting behavioural feedback must be declared explicitly and checked on held-out variants; none exists.
2. Agents never see reference answers or grader specs (`TaskInput` only).
3. Never execute agent-, benchmark-, recipe-, or builder-supplied code in-process. Code graders are AST-only. Generated code runs only in `kestrel.sandbox` (no network, no env, read-only inputs); with no sandbox backend it refuses to run.
4. Never fabricate metric values or expert judgments: use `missing_label` / `not_applicable`.
5. No default single score; aggregation only via an explicit `AggregationPolicy`.
6. Synthetic fixtures stay labelled `synthetic_fixture`; never present them as real data.
7. Pin data: local pools by content hash; HF by commit (unpinned loads refuse to run).
8. Unsupported designers are recorded with reasons, never silently skipped or claimed.
9. Held-out cases/mutations and `detection_threshold` must not be tuned on.

## Safety and approvals

- No network calls in tests. No paid API calls without explicit user approval
  (`--allow-paid-api`). No publishing, pushing, or package registration.
- No secrets in the repo. Do not commit `.kestrel/` run outputs or fellow/internal data.
  CLI/`kestrel serve` load a local `.env` (existing env vars win). Pytest does not load it.
- Ask before: spending money, using credentials, deleting user files, publishing, or major
  scope changes.

## Planned work

Read `docs/roadmap.md` and `docs/architecture.md` (marks [built] vs [planned]). M1 (designers, AgentSpec, variants) and M2 (metric profile, acceptance criteria, pre-registration) are done; M3 (sandbox, recipes, verifier/review gate, builder agent) is built and was run live once (builder on PubMedQA: 3/4 runs verified; GEO request: 2/2 failed; simulated gene→phenotype request written with a free Hub-metadata `hf_discover` check; results and limits in `docs/m3_demo_results.md`; `hf_discover` not yet run with a model; no agent under test evaluated yet); `kestrel.baselines` and `kestrel baselines` are deprecated aliases. `kestrel-composer-v0` is a rule-based filter, not the Kestrel method; do not describe it as one. Any live model-API or Hugging Face call needs an explicitly approved budget first.

## UI (M3.5: workspace writes + chat replay built; remaining panels planned)

The UI is a separate React app in `ui/` built on Feathers (`../feathers`, github `Future-House/feathers`). Feathers' Storybook MCP is often unavailable in these sessions: if it is not listed, read component sources under `ui/src/vendor/feathers` and `../feathers` instead of inventing APIs. Do not hand-edit `ui/src/vendor/feathers`. The UI must only read/write the same versioned JSON/YAML state the CLI uses via a localhost API; every UI action needs a CLI/Python equivalent. Write paths need `kestrel serve --workspace DIR --allow-writes` (refused inside this checkout). Chat: `--chat replay` (offline fixtures), `--chat ldp --allow-chat` (Kestrel LDP engine; scripted tests; live model needs an approved budget), or `--chat pi --allow-chat` (optional adapter; **never run against real Pi in this project**). An empty `[chat]` extra documents that Pi is npm, not pip; LDP needs the `[ldp]` extra.

## Where things live

`src/kestrel/{models,benchmarks,datasets,designers,composer,execution,usage,mutations,variants,metrics,integrations,reports,api,sandbox,recipes,builder}`
(`baselines/` is a deprecated shim), `validity.py`, `prereg.py`, `bench.py`, `cli.py`;
fixtures in `src/kestrel/examples/design_bench/`; the builder demos (run live; logs in
`.kestrel/runs/builder-demo-*` and `builder-geo-*`, not committed) in
`src/kestrel/examples/builder_demo/`, `builder_demo_geo/`, and `builder_demo_alex/` (simulated gene→phenotype request; no model run yet); external-output, legacy-schema, recorded-HF (synthetic), recipe, and
recipe-suite fixtures in `tests/fixtures/`.

## Handoff prompts

Never write a handoff / next-session prompt to a file (no `docs/next_session_prompt.md`, no
other `.md`, no files at all). Send it only in the chat reply, inside a single fenced code
block (use a four-backtick ```` ```text ```` fence so inner backticks are safe) so it renders as a
copyable text box. Not as loose prose, not split across blocks. Do not create such a file even
if asked to "prepare" a prompt; delete any that exist.

## When finishing a session

Run tests + ruff, update `docs/` to reflect what actually works (mark planned vs done), and
summarise: implemented, tests, stubs/unsupported, upstream reuse, open assumptions, next step.
