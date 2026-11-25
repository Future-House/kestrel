# Kestrel

Kestrel is a Python library and CLI for designing, running, and reviewing scientific AI evaluations. It records tasks, sources, and graders in versioned evaluation artifacts and scores agents and scientist-approved variants. [BAESE](docs/research_plan.md#2-baese), the **Benchmark for Agentic Engineering of Scientific Evaluations**, is a planned study of how well AI systems build evaluations for scientific workflows. The `kestrel bench` runner is available today.

**[Usage](docs/usage.md)** · [Pipelines](docs/pipelines.md) · [Architecture](docs/architecture.md)

## Install

From a checkout with Python 3.11 or later:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

## Quick start

Start with the [offline recipe walkthrough](docs/usage.md#bring-your-own-designer-pi-in-zed) to lock a recipe, replay it, and grade a deterministic agent. No API credentials are needed for the CLI steps.

Use the [usage guide](docs/usage.md) to run your own agent or review results, and the [pipeline guide](docs/pipelines.md) to import, create, or export a pipeline package.

## Develop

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
