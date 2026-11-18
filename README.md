# Kestrel

**Scientist-guided construction, validation, and execution of custom agent evaluations.**
Research prototype (v0.1.0.dev0) developed in the FutureHouse ecosystem. Not released.

Kestrel helps a scientist go from *"I built a custom scientific agent but don't know how to
evaluate it rigorously"* to a validated, reproducible evaluation they can run against that
agent. The first milestone is research infrastructure: **Kestrel Design Bench**, a benchmark
for systems that *design* evaluations, with per-dimension metrics and scientist-approved
agent variants that check whether a designed evaluation actually detects known changes.

> **Status:** the included suite is a **synthetic fixture** written by the maintainers for
> testing. It contains no real researcher requests, and its numbers are not research results.

> **Read first:** `docs/architecture.md` separates what is built from what is planned. The
> runnable designers are rule-based fixtures and imports; `kestrel-composer-v0` is a rule-based
> filter, **not** the Kestrel method. The builder agent (M3) has been run live on the Hub with
> `claude-sonnet-4-6` (about $3.55 total): it built verified recipes for a well-known dataset
> (PubMedQA) in 3 of 4 runs and failed twice on a harder simulated request. See
> `docs/m3_demo_results.md` for what that does and does not show. No agent under test has been
> evaluated with Kestrel yet. Live calls need explicit opt-in and an approved budget.

## What works today

- Typed, versioned schemas: design requests (`kestrel.design_request/v2`, with a static
  `AgentSpec`), evaluation artifacts (`kestrel.evaluation_artifact/v2`, with recipe and review
  records), runs (`kestrel.bench_run/v3`); older versions migrate on load.
- A common designer interface (`EvalDesigner`); unavailable designers are recorded with reasons:
  - `kestrel-composer-v0` — rule-based, validity-constrained selection (no model; ablatable)
  - `deterministic-template` — naive infrastructure fixture
  - `expert-import` — import a curated evaluation from a file
  - `benchmark-agent` — import-only (runs externally; needs paid APIs)
  - `generic-llm` — single prompted call; replayable; live calls need `--allow-paid-api`
  - `autoscibench`, `evalbuilder` — recorded as unsupported (see `docs/landscape.md`)
- Designers see only `request.designer_view()` (static spec, no adapter handle) and a
  `DesignContext`; all designs finish before any agent or variant runs.
- Deterministic graders (exact, multiple choice, numeric, keyword rubric, tool-call
  predicate, AST-only code checks). LLM/human-judged tasks are reported as ungraded.
- Variants of the agent under test (mutated / ablated / improved / neutral) with an expected
  effect and direction, proposed deterministically from the AgentSpec, approved by a named
  scientist in an approval file with an append-only intervention log; direction-aware
  detection (paired Δ, bootstrap CI, two-sided sign-flip test).
- Metrics in seven dimensions (including `resource_use` for the agent under test) and three
  tiers (core, request, user); acceptance criteria compiled to checks; metric profiles;
  pre-registration lock. Expert metrics report `missing_label` until real labels exist. No
  aggregate score unless you supply a policy. AUT tokens/cost/time are not mixed with
  designer `eff.*` generation cost; missing counts stay missing (`docs/usage.md`).
- Aviary/LDP integration: run any `ldp.Agent` on a Kestrel artifact via `RolloutManager`, or
  expose an artifact as an Aviary `TaskDataset`. Edison named jobs as AUT (`kind: edison`):
  fake-client tests plus one live LITERATURE usage ping (2026-11-17; see `docs/usage.md`).
- Recipes (`kestrel.recipe/v1`, M3): replayable build descriptions pinned to HF commit SHAs
  with file and row hashes. `kestrel recipe replay` rebuilds the artifact with no agent and no
  model, byte-identically. A deterministic verifier and a scientist review gate
  (`kestrel review`) block unreviewed license or grading changes from `bench`.
- A sandbox for generated code: macOS Seatbelt (tested) or Docker (untested here); no
  network, read-only inputs, empty environment. With no backend it refuses to run.
- Builder agent (M3): Aviary environment + LDP agent with `hf_search`,
  `hf_read_card`, `hf_sample_rows`, `run_python`, `submit_recipe`, `hf_discover` (deterministic
  Hub prefiltering), with budgets enforced in code. Run live on two small demos (PubMedQA,
  GEO metadata; about $3.55; see `docs/m3_demo_results.md`); the `hf_discover` tool has not been
  run with a model yet. Raw logs live in `.kestrel/runs/` (not committed). Demos:
  `src/kestrel/examples/builder_demo/`, `builder_demo_geo/`, and `builder_demo_alex/`
  (the last is a simulated request; Hub metadata check only, no model run yet).
- JSON results + Markdown reports; CLI and Python API; local API + UI (`kestrel serve`; writes
  and chat are opt-in, see `ui/README.md`). Chat engines: replay (offline), LDP (`[ldp]` extra;
  scripted tests; live model not run), optional Pi (`[chat]` extra empty: Pi is npm, not pip,
  **never run against real Pi**).

## Install

Requires Python ≥ 3.11. From a checkout (the PyPI name `kestrel` belongs to an unrelated
project; this distribution is `fhkestrel`, imported as `kestrel`):

```bash
uv venv --python 3.12 && source .venv/bin/activate
uv pip install -e ".[dev]"          # core + tests
uv pip install -e ".[dev,ldp]"      # + Aviary/LDP adapters
uv pip install -e ".[dev,ldp,api]"  # + local API (kestrel serve)
uv pip install -e ".[hf,builder]"   # + pinned HF access (pyarrow) and the builder agent
uv pip install -e ".[edison]"       # + Edison job AUT (live calls need --allow-paid-api)
cp .env.example .env                # then fill keys; gitignored; CLI loads this file
```

## Run the example bench

```bash
kestrel bench list --suite src/kestrel/examples/design_bench
kestrel bench run --suite src/kestrel/examples/design_bench --runs-dir /tmp/kruns --run-id dev
kestrel bench report --run dev --runs-dir /tmp/kruns --no-write | less  # print; never rewrites
kestrel runs list --runs-dir /tmp/kruns                                # newest first
kestrel inspect /tmp/kruns/dev/artifacts/dev-lit-evidence/kestrel-composer-v0.json
kestrel inspect src/kestrel/examples/design_bench/cases/dev-lit-evidence.yaml
kestrel run-agent --artifact /tmp/kruns/dev/artifacts/dev-lit-evidence/kestrel-composer-v0.json \
    --variant-file src/kestrel/examples/design_bench/variants/toy-science-agent.variants.yaml \
    --variant trust_citations
kestrel designers list
```

Outputs go to `<runs-dir>/<run-id>/` (default `.kestrel/runs/`): `run.json` (`kestrel schema
run`), `report.md`, `artifacts/`, `agent_runs/<case>/<designer>/manifest.json` + run files, and
`inputs/` snapshots. To browse runs in the read-only UI: install the `api` extra, build `ui/`
(`npm run build`), then `kestrel serve --runs-dir /tmp/kruns` (loopback only; http://127.0.0.1:8765).

Useful `bench run` options: `--split dev|heldout|all`, `--designer NAME` (repeatable),
`--case ID`, `--seed`, `--imports-dir DIR` (externally produced designer outputs),
`--llm-replay DIR`, `--aggregation policy.yaml`, `--profile profile.yaml`,
`--prereg prereg.yaml`, `--no-variants`.

## Variants, metric profiles, pre-registration

```bash
# Propose variants from the suite's AgentSpec (no model), edit, approve; every step is logged.
kestrel variants propose --suite src/kestrel/examples/design_bench --out /tmp/kt/v.yaml
kestrel variants approve /tmp/kt/v.yaml --by expert:<you> --id noop_control
kestrel variants review /tmp/kt/v.yaml --by expert:<you>     # log hand edits to the file
kestrel inspect /tmp/kt/v.yaml

# Metric profile: which metrics a case gets (core metrics cannot be disabled).
kestrel profile show src/kestrel/examples/profiles/example.profile.yaml \
    --suite src/kestrel/examples/design_bench --case dev-lit-evidence

# Pre-register a study, lock it, check it, and run against it.
kestrel prereg init --suite src/kestrel/examples/design_bench --out /tmp/kt/prereg.yaml --study-id demo \
    --profile src/kestrel/examples/profiles/example.profile.yaml
kestrel prereg lock /tmp/kt/prereg.yaml
kestrel prereg check /tmp/kt/prereg.yaml --suite src/kestrel/examples/design_bench \
    --profile src/kestrel/examples/profiles/example.profile.yaml
kestrel bench run --suite src/kestrel/examples/design_bench --runs-dir /tmp/kruns --run-id prereg-demo \
    --prereg /tmp/kt/prereg.yaml --profile src/kestrel/examples/profiles/example.profile.yaml
```

## Recipes, review gate, builder (offline, on synthetic fixtures)

```bash
# Fill the source cache from the recorded-HF fixture (hand-made; not real Hub data) and lock.
kestrel recipe lock tests/fixtures/recipes/tiny_yesno.recipe.yaml --out /tmp/kt/locked.yaml \
    --hf-fixture tests/fixtures/hf_recorded --cache /tmp/kt/cache
# Replay (no agent, no model, no network) -> artifact + verifier review record.
kestrel recipe replay tests/fixtures/recipes/tiny_yesno.recipe.yaml --cache /tmp/kt/cache \
    --offline --out /tmp/kt/imports/recipe/fixture-yesno-qa/artifact.json
kestrel review show /tmp/kt/imports/recipe/fixture-yesno-qa/artifact.json
kestrel inspect tests/fixtures/recipes/tiny_yesno.recipe.yaml
# Run it through the bench (gate + offline re-replay for repro.recipe_replay_reproducible).
kestrel bench run --suite tests/fixtures/recipe_suite --designer recipe-import \
    --imports-dir /tmp/kt/imports --hf-cache /tmp/kt/cache --runs-dir /tmp/kruns --run-id recipe
# The builder is recorded as unsupported unless a model AND --allow-paid-api are given.
kestrel bench run --suite src/kestrel/examples/builder_demo --designer kestrel-builder \
    --runs-dir /tmp/kruns --run-id builder-unconfigured
```

Artifacts with open review items (e.g. a license off the allowlist, a declared grading change)
are not executed until `kestrel review approve ARTIFACT --by expert:<handle>`; Kestrel never
approves anything itself. The live demo (`src/kestrel/examples/builder_demo/README.md`) needs approval.

## Evaluate your own agent (Python)

```python
from kestrel.models import AgentResponse, TaskInput

class MyAgent:
    name, version = "my-agent", "0.1"
    def run(self, task: TaskInput) -> AgentResponse:        # may be async
        return AgentResponse(answer="...", tool_calls=[], code=None)
```

See `src/kestrel/examples/custom_agent_quickstart.py` (compose → validate → run → detect an injected
defect). For LDP agents:

```python
from kestrel.integrations.aviary_env import LDPAgentUnderTest
agent = LDPAgentUnderTest(my_ldp_agent, name="my-ldp-agent")
```

Edison named jobs (`kind: edison` / `--agent edison`) are the `create_task` AUT (LITERATURE
ping tested live). Kosmos/Aries chat is `kind: kosmos` (persona/project/`send_chat_message`);
Kosmos is **not** a `JobNames` value in edison-client 0.18.0. Live use needs
`fhkestrel[edison]`, `EDISON_PLATFORM_API_KEY` (in `.env` or the environment),
`--allow-paid-api`, and an AUT spend cap. Paid Edison/Kosmos default to **$5** provider USD
(`--max-usd`, suite `agent.kwargs.usd_cap`, or `KESTREL_AUT_MAX_USD`). That is not an
invoice cap and cannot stop an in-flight token stream; add `--max-wall-s` as backup.
Complete logs land in gitignored `data/kosmos_logs/<run_id>/`. See `docs/usage.md`.

```bash
kestrel run-agent --artifact eval.json --agent kosmos --allow-paid-api \
  --max-usd 5 --max-wall-s 720
```

In a suite manifest, reference agents and mutations as `python:<module>:<attr>`.

## Extend

- **Add a design request:** copy a file in `src/kestrel/examples/design_bench/cases/`; set
  `provenance.kind` honestly (`synthetic_fixture`, `public_dataset`, `real_permissioned`, ...).
  Put real, permissioned requests in a *separate* suite outside this repo unless publication
  is approved.
- **Add a task pool:** YAML with `pool_id`, `license`, `provenance`, `items` (see the fixture
  pool). For a Hugging Face dataset, write a recipe (`kestrel schema recipe`; example:
  `src/kestrel/examples/builder_demo/recipe.draft.yaml`) and `kestrel recipe lock` it.
- **Add a designer / metric / variant / grader:** see `docs/architecture.md` §11.
- **Expert labels:** `experts/labels/<case>__<designer>.yaml` (see `src/kestrel/examples/design_bench/experts/README.md`).

## Develop

```bash
pytest                       # offline, deterministic; passes with and without the ldp extra
ruff check src tests examples && ruff format --check src tests examples
```

## Documentation

- `docs/landscape.md` — verified audit of Aviary, LDP, Benchmark-Agent, AutoSciBench, EvalBuilder, Inspect, ToolUniverse
- `docs/architecture.md` — design, invariants, ownership boundaries ([built] vs [planned])
- `docs/usage.md` — AUT tokens/cost/time vs the builder budget; Edison mapper limits
- `docs/research_plan.md` — hypotheses, designers compared, metrics, experiments, ablations
- `docs/roadmap.md` — milestones
- `AGENTS.md` — conventions for coding agents and contributors

## License

Apache-2.0 is proposed (`LICENSE`), matching Aviary/LDP. Name, license, and authorship must
be confirmed before any public release. Nothing is published automatically.
