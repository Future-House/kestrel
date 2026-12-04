# Kestrel

Kestrel helps researchers and agent developers check scientific work against explicit requirements. The Python library and CLI audit local artifacts, including those produced by other tools. An optional Pi extension observes supported file edits; a session reader summarizes recorded model usage, tool outcomes, and verification overhead. Findings name the evidence inspected and what the check can establish. An audit does not certify scientific correctness, and session usage does not establish billed spend.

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

See [evaluation and review](docs/usage.md#reproduce-and-review-an-evaluation) to use an external designer or collect expert judgments.

## Build the wheel

Maintainers can build the installable wheel from a checkout with Python 3.11 or later. The build writes the wheel to `dist/`.

```bash
python -m pip wheel --no-deps --wheel-dir dist .
```

## Develop

From a checkout, run:

```bash
python -m pip install -e ".[dev,review]"
pytest
ruff check src tests
```

With Pi 1.8 installed, set `KESTREL_TEST_PI=1` and run `pytest tests/test_verification.py tests/test_trajectory.py` to exercise the real Pi process with a scripted local provider. These tests establish software behavior, not scientific effectiveness.

## License

Apache-2.0 is proposed (`LICENSE`), matching Aviary/LDP. Name, license, and authorship must be confirmed before a public release. Nothing is published automatically.
