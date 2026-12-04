# Kestrel

Kestrel checks scientific artifacts, accounts for recorded agent resources, and links findings to the observations that support them. It works alongside your coding agent; the agent still runs your tools and manages its own sessions.

## Install and inspect a session

Install a local release wheel with Python 3.11 or later. The `fhkestrel` distribution is not yet published.

```sh
uv tool install /path/to/fhkestrel-0.1.0.dev0-py3-none-any.whl
kestrel init
kestrel init --apply
```

`init` previews a user-wide Pi adapter install. `--apply` installs it without editing Pi settings. Start Pi 1.8 as usual from your research directory, then run:

```sh
kestrel status
kestrel usage
```

`usage` reads Pi's existing saved sessions for that launch directory. It needs no scientific protocol and can run without installing the adapter. It separates observed token counts, missing measurements, and estimated costs. Pass session paths explicitly for a custom session directory.

## Check an artifact and review the record

[Try the synthetic quotation example](examples/verification). From a writable copy of that directory, `kestrel audit` checks both the quotation and the declared evaluation split. Change `citation.json` to quote text absent from `source.txt`, then run it again. The quotation check fails; restoring the quotation resolves that check. Neither result establishes that the source supports a scientific conclusion.

To get that feedback during a Pi session, run `kestrel init --project --apply` from the example directory and restart Pi. Ask Pi to replace the quotation with `invented quote`, then to correct it using `source.txt`. On supported writes and edits, Kestrel records an audit and adds advice to the tool result without blocking the edit. After the session:

```sh
kestrel findings
kestrel report --out .kestrel/exports/example
kestrel uninstall --apply
```

The export contains per-session aggregates, a checksummed manifest, and a draft methods disclosure. Review these before sharing. Use `--private` only for a controlled local directory: that export also includes linked observations and individual findings. Removal leaves the agent's sessions and existing exports in place.

## Integrations and limits

| Integration | What works | Limits |
| --- | --- | --- |
| Pi 1.8 | Saved v3 session import, resource accounting, linked audits, and advisory feedback on `write` and `edit`. | Genuine offline process tests. Shell-created changes need an explicit audit. |
| Pi via `pi-acp` | Same runtime extension, with feedback sent as ACP client updates. | Genuine offline ACP exchange tested; the Zed UI and its executable environment are unverified. |
| Claude Code 2.1.321 | Managed project-local `PostToolUse` feedback and main-thread transcript usage and provenance. | Genuine loopback repair, resume, and fork checks. Live advice is not a saved Kestrel finding. |
| Codex 0.174.0 | Local paginated rollout import for usage and provenance, including resumed sessions. | Genuine loopback process tests. Native patch and Bash hooks fired, but the patch event did not establish a local target, so live audits and managed setup are unavailable. |
| Gemini CLI 0.72.0 | Manually configured `AfterTool` advice for `write_file` and main-session JSONL import. | Genuine loopback repair and resume checks. Managed setup, legacy formats, and editor hosts are unverified. |
| OpenCode 1.19.6 | Token totals from one explicitly selected session export. | Genuine loopback process and export test. No live hook, provenance export, or cost measurement. |
| Cursor, Pi Durable, and other agents | An operator can audit local artifacts with the CLI. | No validated native integration or session import. |

Kestrel's built-in checks cover declared artifact properties, including quotation presence, split overlap, content identity, exact reported measurements, and expected responses to declared controls. Missing evidence is not a pass. Reports cover recorded activity only; they do not establish comprehensive scientific correctness, capture completeness, or billed expenditure. The runtime adapter does not upload records, but model-facing feedback may be sent to your agent's provider.

See the [ranked integration matrix](docs/integrations.md), [usage and trust boundaries](docs/usage.md), [architecture and Python interfaces](docs/architecture.md), [scientific verification examples](examples/scientific_verification), and [provenance exports](examples/provenance). Existing [pipeline workflows](docs/pipelines.md) and evaluation commands remain available for existing projects.

## Develop

```sh
uv venv
uv pip install -e '.[dev,review]'
. .venv/bin/activate
ruff check src tests
pytest
```

The CI workflow tests Python 3.11 and 3.12 and pulls the Docker image for isolation tests. The optional agent process checks use scripted providers; see [usage](docs/usage.md#testing-the-runtime-adapters). This repository contains an [Apache 2.0 license](LICENSE).
