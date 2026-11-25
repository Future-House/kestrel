# Kestrel

Scientist-guided construction, validation, and execution of custom agent evaluations.

Kestrel turns a description of a scientific agent into a **versioned evaluation artifact**, then runs that agent (and scientist-approved variants) with deterministic graders and per-dimension metrics. The first milestone is **Kestrel Design Bench**: a benchmark for systems that *design* evaluations, including whether a designed eval detects known changes to the agent.

This is a **research prototype** (v0.1.0.dev0) in the FutureHouse ecosystem. It is not released on PyPI. The distribution name is `fhkestrel` (the PyPI name `kestrel` is unrelated); the import and CLI are `kestrel`.

> The bundled Design Bench suite is a **synthetic fixture** for testing. It is not a research result, and it contains no real researcher requests. No scientific agent evaluation has been published with Kestrel yet. Live model and platform calls require `--allow-paid-api` and a spend cap.

## Features

- Versioned schemas for design requests, evaluation artifacts, recipes, and bench runs
- Designers that see only a static agent spec (no live adapter handle); designs finish before any agent run
- Deterministic task graders. Human and model rubric judgments are recorded separately in post-run review.
- Scientist-approved agent variants and direction-aware detection
- Metrics in core / request / user tiers, plus AUT tokens, cost, and time (not mixed with designer generation cost)
- Replayable Hugging Face recipes, a review gate, and a sandbox for generated code
- Agents under test: a Python object, an LDP agent, an Edison named job (`--agent edison`), or Kosmos/Aries chat (`--agent kosmos`)
- Stage handoffs (`kestrel.handoff/v1`) and non-inferiority against a working reference (`kestrel stages`), tested with toy stages; live-log promotion is not wired
- Pipeline packages (`kestrel pipeline`): import a local pipeline without executing it, or create one, as a checksummed directory of portable instructions; validate and export it. Kosmos stage execution is tested only with a fake client (`docs/pipelines.md`)
- Scientist-in-the-loop improvement: measure, change one factor on the consuming suite, freeze when `stages decide` accepts (`docs/roadmap.md`, Pipeline improvement loop)
- Sequential batch agent runs (`kestrel run-agent --repeats`, repeatable `--artifact`) with `batch.json` spread on score, cost, tokens, and wall time
- Python and CLI workflows for constructing, inspecting, reviewing, and running evaluations, with optional loopback HTTP access to traces, metrics, usage, workspace operations, and chat.
- Versioned JSON and YAML records, Markdown reports, and XLSX expert-review packets. [External adapters](docs/architecture.md#presentation-and-interoperability) for evaluation execution, trace viewing, and reproducible figures are planned; Kestrel's records remain authoritative.

## Install

Python ≥ 3.11, from a checkout:

```bash
uv venv --python 3.12 && source .venv/bin/activate
uv pip install -e ".[dev]"          # core + tests
uv pip install -e ".[dev,ldp]"      # + Aviary/LDP
uv pip install -e ".[dev,api]"      # + optional loopback HTTP API
uv pip install -e ".[hf,builder]"   # + pinned HF + builder agent
uv pip install -e ".[edison]"       # + Edison / Kosmos AUT
cp .env.example .env                # gitignored; CLI loads this file
```

## Quick start

```bash
kestrel bench list --suite src/kestrel/examples/design_bench
kestrel bench run --suite src/kestrel/examples/design_bench --runs-dir /tmp/kruns \
  --run-id dev --split dev --no-variants
kestrel bench report --run dev --runs-dir /tmp/kruns --no-write | less
```

Outputs go to `runs/<run-id>/` by default. The checkout includes the synthetic batch example `runs/batches/demo-synthetic/`. Default `run-agent` results are indexed under `runs/batches/`. Other run directories are gitignored because runs can contain private data. Variants, metric profiles, pre-registration, recipes, and review are documented in `docs/architecture.md` and `kestrel --help`.

Use `kestrel inspect` and `kestrel review show` to inspect an evaluation and its verifier results, and `kestrel review approve` or `reject` to record a scientist's decision on a recipe-built artifact. [Expert review](docs/usage.md#expert-review-and-trace-annotation) covers post-run evidence, rubric scores, and comments. For HTTP clients, install `[api]`, run `kestrel serve --runs-dir /tmp/kruns`, and request `http://127.0.0.1:8765/api/runs`. The [local API guide](docs/usage.md#local-http-api) describes how to opt into workspace writes and chat.

## Evaluate an agent

Implement `AgentUnderTest` (sync or async):

```python
from kestrel.models import AgentResponse, TaskInput

class MyAgent:
    name, version = "my-agent", "0.1"
    def run(self, task: TaskInput) -> AgentResponse:
        return AgentResponse(answer="...")
```

See `src/kestrel/examples/custom_agent_quickstart.py`. Wrap an LDP agent with `LDPAgentUnderTest`. In a suite manifest, reference agents as `python:<module>:<attr>`.

### Edison and Kosmos (paid)

`--agent edison` submits a **named job** (`create_task`; Crow / LITERATURE and other `JobNames`). `--agent kosmos` is **Aries chat** (`send_chat_message`). Kosmos is not a job name in edison-client 0.18.0.

Live use needs `fhkestrel[edison]`, `EDISON_PLATFORM_API_KEY`, `--allow-paid-api`, and a **provider-USD cap**. Paid Edison/Kosmos default to **$5** (`--max-usd`, suite `agent.kwargs.usd_cap`, or `KESTREL_AUT_MAX_USD`). That is observed usage, not an invoice, and it cannot abort an in-flight token stream—pair it with `--max-wall-s`. When the cap or wall limit trips, Kestrel requests `cancel_task` on known **trajectory** ids and skips remaining local tasks. Chat **session** ids are not trajectory ids and 404 on cancel.

```bash
kestrel run-agent --artifact tests/fixtures/kosmos_probe/artifact.json --agent kosmos \
  --allow-paid-api --max-usd 5 --max-wall-s 240 --cancel-when-child
```

After Kosmos dispatch, `run-agent` saves `monitor.json` in the complete-log directory and immediately prints the session ID, project ID, and state path. If the local process exits, reattach with `kestrel kosmos monitor --state /exact/path/to/monitor.json --allow-paid-api`, or supply explicit IDs, a destination, and both caps. Kestrel harvests the paginated conversation, usage, tasks, and files. A watchdog stop leaves the run incomplete. Posted USD is a lower bound on session and project-child cost; Kestrel cannot guarantee a hard USD ceiling without incremental provider usage or provider-enforced request budgets. See [usage measurement](docs/usage.md#kosmos--aries-chat-aut-built-offline-fakes).

## Develop

```bash
pytest
ruff check src tests && ruff format --check src tests
```

## Documentation

- `docs/architecture.md` — design, invariants, [built] vs [planned]
- `docs/usage.md` — AUT tokens/cost/time, Edison and Kosmos adapters, spend caps
- `docs/pipelines.md` — pipeline package import, creation, export, and stage tasks
- `docs/landscape.md` — related systems
- `docs/research_plan.md` / `docs/roadmap.md` — hypotheses and milestones, including the
  [planned agent-assisted DTO pilot](docs/roadmap.md#agent-assisted-dto-pilot-planned)
- `AGENTS.md` — contributor conventions

## License

Apache-2.0 is proposed (`LICENSE`), matching Aviary/LDP. Name, license, and authorship must be confirmed before a public release. Nothing is published automatically.
