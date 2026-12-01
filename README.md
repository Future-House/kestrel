# Kestrel

**Engineering better AI scientists.**

Kestrel is a Python library and CLI for evaluating and improving scientific AI agents and research pipelines. Define what a stage must do, grade its outputs on fixed inputs, and inspect the evidence before deciding whether to adopt a change. Run the pipeline in its existing harness and use Kestrel to version the evaluation, results, and review.

**[Usage](docs/usage.md)** · [Pipelines](docs/pipelines.md) · [Architecture](docs/architecture.md)

## Install

Use Python 3.11 or later. Install a locally built `fhkestrel` wheel in a virtual environment,
or install from a checkout:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

## Quick start

For an existing pipeline, follow the [assisted stage comparison](docs/usage.md#compare-a-stage-with-an-existing-coding-agent) or run the [offline GEPA example](docs/usage.md#offline-prompt-improvement-with-gepa) from a checkout. For evaluation design, start with the [offline recipe walkthrough](docs/usage.md#bring-your-own-designer-pi-in-zed). The offline examples require no API credentials.

## Develop

To distribute a wheel from a clean checkout, run `python -m pip wheel --no-deps --wheel-dir dist .`.
Install the resulting wheel with `python -m pip install /path/to/fhkestrel-0.1.0.dev0-py3-none-any.whl`.

To check the Bench runner itself, use the synthetic regression suite from the checkout. This smoke run skips variant execution and does not measure evaluation quality.

```bash
runs_dir=$(mktemp -d)
kestrel bench run --suite tests/fixtures/evaluation_design --runs-dir "$runs_dir" \
  --run-id dev --split dev --no-variants
kestrel bench report --run dev --runs-dir "$runs_dir" --no-write
```

The smoke run writes `run.json` and `report.md` under `$runs_dir/dev/`. To run the local checks:

```bash
python -m pip install -e ".[dev]"
pytest
ruff check src tests && ruff format --check src tests
```

## Project plans and evidence

- The [Roadmap](docs/roadmap.md) tracks implementation milestones. The [Research plan](docs/research_plan.md) defines hypotheses and proposed comparisons.
- The [M3 demo results](docs/m3_demo_results.md), [Hugging Face search notes](docs/hf_search_notes.md), and [integration experiments](docs/integration-experiments.md) record earlier tests, including failures and limits.
- The [Landscape](docs/landscape.md) describes related work.

## License

Apache-2.0 is proposed (`LICENSE`), matching Aviary/LDP. Name, license, and authorship must be confirmed before a public release. Nothing is published automatically.
