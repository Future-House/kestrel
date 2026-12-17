# Kestrel

Kestrel checks scientific artifacts, accounts for recorded agent resources, and links findings to the records that support them. It uses existing agents and their native sessions. You can audit artifacts and analyze saved sessions without installing a runtime adapter.

## Install and run an audit

Kestrel requires Python 3.11 or later. The `fhkestrel` distribution is not yet published. From the repository root, install it with `uv` and audit a writable copy of the [synthetic verification example](examples/verification):

```sh
uv tool install .
example_dir=$(mktemp -d)
cp -R examples/verification/. "$example_dir/"
cd "$example_dir"
kestrel audit
```

The audit checks the quotation and the declared evaluation split. Change `32` to `33` inside the quotation in `citation.json` and rerun the audit to see a failed finding. Restoring `32` makes it pass. Neither result establishes that the source supports a scientific conclusion. Projects can supply their own versioned verifiers.

### Run a first check on your own files

From your current project, choose one criterion and use the corresponding files. Replace the example paths and values with yours.

```sh
kestrel verify first-check metric reported.json rerun.json --key results.mae --tolerance 0.0005
kestrel verify first-check split development.txt confirmation.txt
kestrel verify first-check quote excerpt.txt source.txt
kestrel verify first-check identity received.csv --expected "$APPROVED_SHA256"
```

- Choose the metric's inclusive absolute tolerance in advance, in the metric's units. Both JSON files use the same dotted object key.
- Put one stable ID per line in each UTF-8 split file. Exact matching is the default. Add `--normalize-ascii-hyphen-case` only if your protocol treats differences in ASCII letter case and ASCII hyphens as equivalent. Use authoritative canonical IDs for other aliases. Check that the declared rule keeps distinct entities separate.
- Save the literal excerpt and source as UTF-8. Kestrel removes one final LF or CRLF from the excerpt file and looks for the remaining text verbatim in the source.
- Set `APPROVED_SHA256` to the full digest saved when the intended version was approved. The check compares bytes, including line endings.

These checks run locally with the installed Kestrel CLI and accept evidence files up to 1 MiB each. The exit codes are `0` for a pass, `1` for a verified violation, `2` for a tooling or input error, and `3` for an unverified result such as missing evidence. Add `--json` for the audit record. For recurring checks with a saved evidence mapping, use `kestrel verify audit kestrel.verify.json`.

## Analyze existing sessions

```sh
kestrel usage /path/to/pi-session.jsonl
kestrel findings /path/to/pi-session.jsonl
kestrel report --out .kestrel/exports/revision-1 /path/to/pi-session.jsonl
```

Usage separates captured token counts, missing measurements, and cost estimates. Reports include per-session summaries, a checksummed manifest, and a draft methods disclosure. `findings` reads audits retained during a session; use `kestrel audit` for a retrospective check of local artifacts. `report --private` also includes linked observations and individual findings. Add `--trajectory-html` for a [local activity, evidence, and approach view](docs/usage.md#inspect-a-private-trajectory). Use controlled storage and review exports before sharing.

| Harness | Saved sessions | Optional runtime coverage |
| --- | --- | --- |
| Pi | CLI and ACP | Lifecycle entries; opt-in checks on native `write` and `edit` |
| Claude Code | CLI and ACP | Managed live audit on native writes and edits |
| Gemini CLI | CLI and ACP | Local `write_file` audit with explicit advisory feedback only |
| Codex | Local paginated rollouts | Scoped native `apply_patch` audit with locality and matching completion (`0.176.0-alpha.11`) |
| OpenCode | CLI and ACP exports | Native `write` audit linked through unsanitized tool metadata |

No adapter is required or installed by default. When enabled, Pi records lifecycle events for approved projects without automatically auditing writes. Live audits in Pi, Claude Code, Codex, and OpenCode can record findings without intentionally adding model-facing advice; the [usage guide](docs/usage.md) lists mode-specific validation, upgrade steps, and coverage limits. Live audits still add work to the tool path. Advice is an explicit experimental treatment and may disclose evidence to the provider.

## Compare changes to a workflow

Use [pipeline packages](docs/pipelines.md) to version stages and ordinary input files, freeze intermediate handoffs, compare instruction variants, and run the existing agent interface. [Evaluation and review](docs/usage.md#reproduce-and-review-an-evaluation) cover reproducible recipes, saved outcome evidence, and review against project-defined criteria. Confirm promising changes on independent inputs, and keep improvements in ordinary prompts, skills, scripts, or configurations so they can run without Kestrel.

See [scientific verification examples](examples/scientific_verification), [provenance exports](examples/provenance), and [measurement limits](docs/usage.md#measurement-coverage-and-limits).

Kestrel is distributed under the [Apache 2.0 license](LICENSE).

For project startup, scientist approval, Pi confirmation, and private browser review,
see the [protocol review workflow](examples/protocol-review/README.md).
