# Usage

## Verify scientific work

Copy [`examples/verification/`](../examples/verification/) into a directory you control. In `kestrel.verify.json`, set the objective, requirements, and subjects for your study. A requirement applies to every subject with its `applies_to` kind. Evidence paths are relative to the manifest and must resolve within its directory. Kestrel reads regular files of up to 1 MiB; use a manifest you trust to select the right files.

| Verifier | Evidence roles | Meaning of a pass |
|---|---|---|
| `exact_quote/v1` | `citation`: JSON with a `quote` string. `source`: UTF-8 text. | The exact text occurs in the supplied source. Source identity, context, and entailment are separate questions. |
| `split_disjoint/v1` | `splits`: JSON with nonempty `development` and `confirmation` arrays of string IDs. | No exact ID occurs in both arrays. Aliases, near duplicates, and prior exposure are outside this check. |

```bash
kestrel verify audit kestrel.verify.json
kestrel verify audit kestrel.verify.json --json > audit.json
```

Change the example citation's count from `32` to `33` to obtain a failed finding. Remove the source file to obtain `unverified`; restore both files to recover. Unavailable or malformed evidence is `error`. Exit code `0` means an audit report was produced, even if findings failed; invalid projects exit with code `2`. Keep the JSON and the assessed versions of the evidence together for reproduction. Audit JSON includes local evidence paths, identifiers, and hashes; review it before sharing.

In Python, use `kestrel.verification.audit(project, root, registry)` with a validated `Project` and a mapping from versioned IDs to `Verifier` instances. Each verifier declares the artifact roles it receives and returns a `Result` from the captured bytes. Register custom code in a trusted Python caller; the JSON manifest cannot import it. The CLI uses the built-in registry.

### Monitor Pi writes

With Pi 1.8 and `kestrel` on the same `PATH`, load the trusted, bundled extension for one session:

```bash
pi -e "$(kestrel verify pi-extension)" --kestrel-project kestrel.verify.json
```

The extension checks subjects that declare the target of a successful Pi `write` or `edit`. It records scoped outcomes in the session and adds feedback to the tool result. That feedback enters model context; use this mode only when the selected provider may see the diagnostic labels. No installation into Pi's configuration is needed. Omit `-e` and `--kestrel-project` in subsequent sessions to stop loading the extension. Shell writes, path aliases, and other tools may escape observation; run a full audit afterward.

### Summarize a saved research trajectory

```bash
kestrel verify trajectory /path/to/session.jsonl --budget-usd 3
kestrel verify trajectory /path/to/session.jsonl --json > trajectory.json
kestrel verify trajectory /path/to/session.jsonl --publication > resource-summary.json
```

The reader covers all branches saved in one Pi v3 file. The private projection includes evidence paths, findings, and recorded model and tool labels but omits raw messages and tool payloads. Each observation links to its source line and hash. Re-run after an unterminated final line finishes. Do not add totals from files that share ancestors without resolving their overlap.

In Python, pass a `Path` to `kestrel.integrations.pi_session.read_pi_session()` to inspect the observations without building a report. Pass the result to `kestrel.reports.trajectory.build_pi_trajectory()` for the same private and aggregate formats as the CLI.

Assistant token totals are unavailable if any assistant message lacks an explicit total. Cost subtotals separate known catalog estimates from provider-reported amounts, retaining explicitly reported zero. The advisory budget compares their sum: `above` means the known subtotal exceeds it, `within_assistant_scope` requires a known cost for every assistant message, and `indeterminate` marks other cases. This is not billed spend or a budget guard. Separate audit and enclosing probe times describe recorded verification activity, not the added wall time a researcher experienced.

The publication projection keeps aggregate counts, scoped measurements, coverage, and the source fingerprint. Review disclosure even for aggregates. Keep private projections and source logs under access control.

## Reproduce and review an evaluation

The [starter recipe](../README.md#replay-an-evaluation-recipe) demonstrates offline lock, replay, and grading. Docker-backed Python recipe steps use a trusted Python image, a cleared environment, and a one-process limit, so transforms that need threads or subprocesses are not supported by that backend. To use an external designer with a study suite, put the replayed artifact at `<imports-dir>/recipe/<case-id>/artifact.json` and select `kestrel bench run --designer recipe-import --imports-dir <imports-dir> --suite <suite>`. Lock source revisions, graders, and comparison criteria before observing confirmation results. Use the development split for iteration and provide confirmation inputs only to the confirmatory run.

Install the `review` extra (`fhkestrel[review]`) for workbook export and import. For a stored run, prepare a versioned rubric and a separate evidence selection when including additional files. Paths in that selection are relative to `--runs-dir`. Export a workbook, fill in `review.xlsx`, then preview and confirm with the digest returned by the preview:

```bash
kestrel review export "$RUN_ID" --rubric rubric.json --runs-dir results --out review.zip
kestrel review import review.xlsx --runs-dir results
kestrel review import review.xlsx --runs-dir results --confirm "$CONFIRMATION"
kestrel review summary "$STUDY" "$RUBRIC_VERSION" --runs-dir results
```

A package may contain study content. Inspect it before sending it to reviewers. HTML attachments use a neutral extension by default; opt in with `--allow-html` only for trusted files. For frozen retrospective comparisons, use `review export-comparison` and, when registered, inspect `review coverage` before outcome judging. `review judge-prompts` exposes the inputs for model review; `review judge --replay` uses recorded responses. Live judging requires explicit authorization, a model, and USD and wall-time caps. Treat model scores as method-specific assessments and report agreement with independent reviewers separately.

## Read existing run records

Use `kestrel.models.run.load_bench_run()` to validate decoded `run.json` and `kestrel.api.store.RunStore` to open saved runs and artifacts. `kestrel.api.usage.UsageStore` projects saved measurements; `kestrel.api.run_review.run_review()` links saved execution and evidence records and may include excerpts. Keep those projections private unless their contents are cleared. See [Pipeline packages](pipelines.md) for existing stage execution and recovery commands.

The removed `kestrel serve` and chat schemas have no HTTP replacement. Use the CLI or Python readers for existing records and run Pi independently. The workspace and actor configuration commands were retired with the server; point commands at an existing suite or results directory. Workbooks replace browser submissions for new reviews; existing stored submissions remain readable. To replace `kestrel-builder`, use an external agent to draft a recipe and check, lock, and replay it with `kestrel recipe`. For exact reproduction of a retired workflow, use its pinned checkout and environment rather than silently substituting a new method.
