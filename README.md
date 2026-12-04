# Kestrel

Kestrel is a Python library and CLI for checking scientific work against explicit requirements. It audits local artifacts without running the research and can report findings during a Pi session. Each finding records the evidence inspected and what the check can establish. Kestrel can also summarize recorded model usage, tool outcomes, and verification overhead from a saved Pi session, with a separate aggregate export for researcher review. An audit does not certify scientific correctness, and session usage does not establish billed spend.

The existing evaluation, recipe replay, pipeline grading, and review commands remain available. Use them when they fit the study, or audit artifacts produced elsewhere.

**[Usage](docs/usage.md)** · [Pipelines](docs/pipelines.md) · [Architecture](docs/architecture.md)

## Install

With Python 3.11 or later, install a locally built `fhkestrel` wheel in a fresh environment. Replace the wheel path below with the file you received or [built](#build-the-wheel).

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install /path/to/fhkestrel-0.1.0.dev0-py3-none-any.whl
```

## Quick start

From a checkout, audit the synthetic citation and evaluation artifacts without an agent or credentials:

```bash
kestrel verify audit examples/verification/kestrel.verify.json
kestrel verify audit examples/verification/kestrel.verify.json --json > audit.json
```

The human report lists two passing checks: the quotation occurs in the supplied excerpt, and the declared development and confirmation IDs do not overlap. The JSON report records the protocol fingerprint and a SHA-256 digest for each file read. See [audit and monitoring usage](docs/usage.md#verify-scientific-work) to adapt the project or load the Pi extension, and [trajectory usage](docs/usage.md#summarize-a-saved-research-trajectory) to inspect a saved session.

## Replay an evaluation recipe

With the environment still active, open an empty project directory. The installed CLI copies a synthetic citation recipe from the wheel into `starter.yaml`. The example runs offline without API credentials.

```bash
export KESTREL_SKIP_DOTENV=1
kestrel recipe starter
kestrel recipe lock starter.yaml --offline --out locked.yaml
kestrel recipe replay locked.yaml --offline --out artifact.json
kestrel review show artifact.json
```

Proceed when the review reports `status: verified` and `runnable: yes`.

```bash
kestrel run-agent --artifact artifact.json --agent toy --out result.json
```

The CLI prints one `graded` task with `score=1.0` and `mean_score=1.0`. Open `result.json` in your project directory to see the answer (`contradicted`) and the task grade (`passed: true`).

The [usage guide](docs/usage.md#adapt-the-starter-recipe) explains how to adapt the recipe and review results. For an existing pipeline, start with the [stage improvement example](docs/usage.md#offline-prompt-improvement-with-gepa), which runs GEPA with scripted reflection and produces a review report without model calls.

## Build the wheel

Maintainers can build the installable wheel from a checkout with Python 3.11 or later. The build writes the wheel to `dist/`.

```bash
python -m pip wheel --no-deps --wheel-dir dist .
```

## Develop

Install the checkout and its development tools with `python -m pip install -e ".[dev]"`.

To check the Bench runner itself, use the synthetic regression suite from the checkout. This smoke run skips variant execution and does not measure evaluation quality.

```bash
runs_dir=$(mktemp -d)
kestrel bench run --suite tests/fixtures/evaluation_design --runs-dir "$runs_dir" \
  --run-id dev --split dev --no-variants
kestrel bench report --run dev --runs-dir "$runs_dir" --no-write
```

The smoke run writes `run.json` and `report.md` under `$runs_dir/dev/`. To run the local checks:

```bash
pytest
ruff check src tests && ruff format --check src tests
```

## Project plans and evidence

The [roadmap](docs/roadmap.md) tracks implementation milestones. The [research plan](docs/research_plan.md) defines proposed comparisons. The [landscape](docs/landscape.md) describes related work, and the [integration experiments](docs/integration-experiments.md) record earlier checks and their limits.

## License

Apache-2.0 is proposed (`LICENSE`), matching Aviary/LDP. Name, license, and authorship must be confirmed before a public release. Nothing is published automatically.
