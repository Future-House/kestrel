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

## Integrations

| Agent | Live audits | Session import |
| --- | --- | --- |
| Pi | CLI and ACP | CLI and ACP |
| Claude Code | CLI and ACP | CLI and ACP |
| Gemini CLI | Local CLI | CLI and ACP |
| Codex | Local `apply_patch` in CLI and ACP (`0.176.0-alpha.11`) | CLI and ACP |
| OpenCode | CLI and ACP | CLI and ACP |

See the [usage guide](docs/usage.md) for setup, or run `kestrel audit` to check local artifacts directly.

See [CLI and Python usage](docs/usage.md), [scientific verification examples](examples/scientific_verification), [provenance exports](examples/provenance), and [pipeline workflows](docs/pipelines.md).

Kestrel is distributed under the [Apache 2.0 license](LICENSE).
