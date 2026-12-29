# Kestrel

**Runtime verification for research agents.** Declare the checks your workflow needs, run your agent as usual, and review each finding against the artifact version Kestrel checked.

[![Checks](https://github.com/Future-House/kestrel/actions/workflows/checks.yml/badge.svg)](https://github.com/Future-House/kestrel/actions/workflows/checks.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-2563EB)](LICENSE)

[Quickstart](#quickstart) &nbsp; [Review a run](#review-a-run) &nbsp; [Agent support](#agent-support) &nbsp; [Documentation](#documentation)

| Use Kestrel to | What you get |
| --- | --- |
| **Monitor an agent as it works** | Checks triggered by supported writes to declared evidence, with the finding retained alongside the tool event. |
| **Review a run** | A local HTML review that connects failures and rechecks to criteria, artifacts, and recorded tool actions. |
| **Run a campaign of agent tasks** | Optional [durable task runs](docs/usage.md#run-a-campaign-of-agent-tasks) with hashed handoffs, spending limits, and recovery after a crash. |
| **See and steer research in a browser** | An optional [local workspace](docs/usage.md#open-the-workspace) that shows investigations, agents, checks, and files on one graph, and a map of the code behind them. |
| **Check an artifact on its own** | A deterministic audit of local evidence such as quoted text, evaluation splits, or approved file digests. |

## Quickstart

Install from source with [uv](https://docs.astral.sh/uv/). Kestrel supports Python 3.11 and later.

```sh
git clone https://github.com/Future-House/kestrel.git
cd kestrel
uv tool install --python 3.12 .
```

### Watch a check run in Pi

This example uses [Pi](https://pi.dev/) with a configured model provider. Pi uses your provider credentials and billing. From the Kestrel checkout, start a session on a disposable copy of the synthetic verification project.

```sh
run_dir=$(mktemp -d)
cp -R examples/verification "$run_dir/study"
cd "$run_dir/study"

pi -e "$(kestrel verify pi-extension)" \
  --kestrel-project kestrel.verify.json \
  --kestrel-live-audit \
  --session "$run_dir/session.jsonl"
```

Ask Pi to use its `edit` tool to change `32` to `33` in `citation.json`, then restore `32` in a separate edit. Keep `source.txt` as the reference. Kestrel records a failed quotation check and then a passing recheck. The edits proceed, and Kestrel keeps its findings in the session record.

## Review a run

After exiting Pi, list the recorded findings and build a standalone HTML review.

```sh
kestrel findings "$run_dir/session.jsonl"
kestrel run review "$run_dir/review.html" --session "$run_dir/session.jsonl"
```

Open `review.html` locally. Select a check to inspect its criterion, captured evidence, and related tool action. Each finding applies to the bytes and criterion recorded for that check. Review session data before sharing an export.

### Run a standalone check

From the Kestrel checkout, this example needs only the Kestrel CLI and the files in the repository.

```sh
kestrel audit examples/verification/kestrel.verify.json
```

The supplied quotation and split checks both pass. See [scientific verification examples](examples/scientific_verification) for custom verifiers and additional evidence types.

## Agent support

| Agent | Supported runtime checks |
| --- | --- |
| [Pi](docs/usage.md#record-pi-activity) | Opt-in audits of native writes and edits. |
| [Claude Code](docs/usage.md#monitor-claude-code-writes) | Project-local hook for native writes and edits. |
| [Codex](docs/usage.md#codex-local-patch-audits-and-rollout-import) | Scoped audits of native patches. |
| [OpenCode](docs/usage.md#opencode-writes-and-saved-sessions) | Native write audits linked through tool metadata. |
| [Gemini CLI](docs/usage.md#monitor-gemini-cli-writes) | Local write audits with explicit model-facing advice. |

See the [usage guide](docs/usage.md) for configuration, saved-session imports, and coverage by adapter.

## Documentation

- [Protocol review](examples/protocol-review) covers scientist approval, confirmation runs, and evidence review.
- [Pipeline packages](docs/pipelines.md) cover stage definitions, handoffs, and workflow variants.
- [Inventory split review](examples/inventory-review) compares a checked artifact with a delivered version.
- [Provenance exports](examples/provenance) explain how to retain and share research records.
- [ASTRA publication supplements](examples/provenance#astra-publication-supplement) show how to reference saved aggregate evidence from MyST.
- [Issues](https://github.com/Future-House/kestrel/issues) is the place to report a bug or propose a change.

**Citation.** If you use Kestrel in research, cite [this repository](https://github.com/Future-House/kestrel) and record the commit SHA you ran.

**License.** [Apache 2.0](LICENSE).
