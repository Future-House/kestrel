# Kestrel

Scientist-guided construction, validation, and execution of custom agent evaluations.

Kestrel turns a description of a scientific agent into a **versioned evaluation artifact**, then runs that agent (and scientist-approved variants) with deterministic graders and per-dimension metrics. The first milestone is **Kestrel Design Bench**: a benchmark for systems that *design* evaluations, including whether a designed eval detects known changes to the agent.

This is a **research prototype** (v0.1.0.dev0) in the FutureHouse ecosystem. It is not released on PyPI. The distribution name is `fhkestrel` (the PyPI name `kestrel` is unrelated); the import and CLI are `kestrel`.

> The bundled Design Bench suite is a **synthetic fixture** for testing. It is not a research result, and it contains no real researcher requests. No scientific agent evaluation has been published with Kestrel yet. Live model and platform calls require `--allow-paid-api` and a spend cap.

## Features

- Versioned schemas for design requests, evaluation artifacts, recipes, and bench runs
- Designers that see only a static agent spec (no live adapter handle); designs finish before any agent run
- Deterministic graders; LLM/human-judged tasks are reported as ungraded
- Scientist-approved agent variants and direction-aware detection
- Metrics in core / request / user tiers, plus AUT tokens, cost, and time (not mixed with designer generation cost)
- Replayable Hugging Face recipes, a review gate, and a sandbox for generated code
- Agents under test: a Python object, an LDP agent, an Edison named job (`--agent edison`), or Kosmos/Aries chat (`--agent kosmos`)
- Local CLI, JSON + Markdown reports, and an optional read-only UI (`kestrel serve`)

What is built vs planned is in `docs/architecture.md`. Do not treat planned items as working.

## Install

Python ≥ 3.11, from a checkout:

```bash
uv venv --python 3.12 && source .venv/bin/activate
uv pip install -e ".[dev]"          # core + tests
uv pip install -e ".[dev,ldp]"      # + Aviary/LDP
uv pip install -e ".[dev,ldp,api]"  # + local UI
uv pip install -e ".[hf,builder]"   # + pinned HF + builder agent
uv pip install -e ".[edison]"       # + Edison / Kosmos AUT
cp .env.example .env                # gitignored; CLI loads this file
```

## Quick start

```bash
kestrel bench list --suite src/kestrel/examples/design_bench
kestrel bench run --suite src/kestrel/examples/design_bench --runs-dir /tmp/kruns --run-id dev
kestrel bench report --run dev --runs-dir /tmp/kruns --no-write | less
```

Outputs go to `<runs-dir>/<run-id>/` (default `.kestrel/runs/`). Variants, metric profiles, pre-registration, recipes, and review are documented in `docs/architecture.md` and `kestrel --help`.

To browse a run locally: install the `api` extra, `npm run build` in `ui/`, then `kestrel serve --runs-dir /tmp/kruns` (loopback only).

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
kestrel run-agent --artifact eval.json --agent kosmos --allow-paid-api \
  --max-usd 5 --max-wall-s 720
```

Raw Kosmos dumps (conversation, usage, tasks, files) are written under gitignored `data/kosmos_logs/<run_id>/`. Parent and `subagent_*` usage are not summed. Details: `docs/usage.md`.

## Develop

```bash
pytest
ruff check src tests && ruff format --check src tests
```

## Documentation

- `docs/architecture.md` — design, invariants, [built] vs [planned]
- `docs/usage.md` — AUT tokens/cost/time, Edison and Kosmos adapters, spend caps
- `docs/landscape.md` — related systems
- `docs/research_plan.md` / `docs/roadmap.md` — hypotheses and milestones
- `AGENTS.md` — contributor conventions

## License

Apache-2.0 is proposed (`LICENSE`), matching Aviary/LDP. Name, license, and authorship must be confirmed before a public release. Nothing is published automatically.
