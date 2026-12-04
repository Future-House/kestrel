# Kestrel

Kestrel checks scientific artifacts, accounts for recorded agent resources, and links findings to the observations that support them. It works alongside your coding agent; the agent still runs your tools and manages its own sessions.

## Install and run an audit

Kestrel requires Python 3.11 or later. The `fhkestrel` distribution is not yet published. From the repository root, install it with `uv` and audit a writable copy of the [synthetic verification example](examples/verification):

```sh
uv tool install .
example_dir=$(mktemp -d)
cp -R examples/verification/. "$example_dir/"
cd "$example_dir"
kestrel audit
```

The audit checks the quotation and the declared evaluation split without an agent. Change `32` to `33` inside the quotation in `citation.json`, then audit again. The quotation check fails; restoring `32` makes it pass. Neither result establishes that the source supports a scientific conclusion.

## Get feedback during a Pi session

With Pi 1.8, run `kestrel init --project` from the example directory to preview the user-wide adapter install and approval for this manifest. Repeat with `--apply`, then restart Pi in that directory. Ask Pi to replace the quotation with `invented quote`, then to correct it using `source.txt`. On supported writes and edits, Kestrel records an audit and adds advice to the tool result without blocking the edit. After the session:

```sh
kestrel findings
kestrel report --out .kestrel/exports/example
kestrel uninstall --apply
```

The export contains per-session aggregates, a checksummed manifest, and a draft methods disclosure. Review these before sharing. Use `--private` only for a controlled local directory: that export also includes linked observations and individual findings. Removal leaves the agent's sessions and existing exports in place.

To inspect existing Pi sessions without installing the adapter, run `kestrel usage` from the directory where Pi started, or pass session paths explicitly. The summary separates observed token counts, missing measurements, and estimated costs.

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

See [CLI and Python usage](docs/usage.md), [scientific verification examples](examples/scientific_verification), [provenance exports](examples/provenance), and [pipeline workflows](docs/pipelines.md).

Kestrel is distributed under the [Apache 2.0 license](LICENSE).
