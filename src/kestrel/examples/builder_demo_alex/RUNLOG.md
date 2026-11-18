# Run log: gene-phenotype-claims (simulated request)

Raw logs: `.kestrel/runs/` (not committed). No fellow data or review involved. Written by
maintainers; **not a fellow request**.

| Run | Prompt/tool version | Outcome | Steps | Cost | What happened |
|---|---|---|---|---|---|
| unsupported check | no `--builder-model` | `unsupported` | 0 | $0 | `kestrel bench run --suite src/kestrel/examples/builder_demo_alex --designer kestrel-builder` recorded reason `no generator model configured (--builder-model)` |
| (no model run) | v4 + `hf_discover` | — | — | $0 | Live builder not started (needs an approved budget). |

## Free Hub-metadata check (no model, no data download)

Date: 2026-11-17. Host: `huggingface.co` only. Bytes downloaded: 0. Unauthenticated Hub
requests (rate-limit warning only). Raw JSON: `.kestrel/alex_hf_discover/hf_discover.json`
(not committed).

Default `hf_discover` plan from the request: domain tags `biomedical`, `medical`, `biology` ×
task categories `token-classification`, `text-classification`, `question-answering` (9 list
calls). Funnel (counts will drift as the Hub changes):

| Stage | Remaining | Dropped |
|---|---:|---:|
| candidates (unique) | 2,280 | — |
| not gated / disabled | 2,142 | 138 |
| not test/autoeval noise | 2,135 | 7 |
| license declared | 1,765 | 370 |
| license on allowlist | 1,381 | 384 |
| readable format (or unknown) | 1,343 | 38 |
| size within bound (or unknown) | 1,221 | 122 |
| downloads ≥ 5 | 1,216 | 5 |
| has description or name | 1,134 | 82 |

The tool result is compact JSON (indented output was 10k chars and exceeded the 6,000-char
cap, which truncated to invalid JSON; now shrunk to a valid document). The ranked shortlist
was biomedical QA and rare-disease eval harnesses (PlantMarkerBench, STXBP1/SNAP25 evals,
Gaucher QA, ICD-10 synthetic notes). **None of those support directional gene→phenotype
claims with species and paper provenance.**

Name search (still metadata only) found closer corpora that the default tag plan did not put
on the shortlist:

| Repo | License on card | Notes |
|---|---|---|
| `bigbio/biored` | `unknown` | Gene/disease(/other) relation extraction; script-only `main`; parquet conversion branch exists. License unknown ⇒ recipe would be `needs_review` at best. |
| `bigbio/gad` | `cc-by-4.0` | Gene–disease associations; card says semi-automatic. No direction/species fields as requested. Script-only + a zip on `main`. |
| `bigbio/bc5cdr` | `other` | Chemical–disease; off allowlist. |
| `bigbio/chemprot` | `other` | Chemical–protein; off allowlist. |
| `bigbio/linnaeus` | `cc-by-4.0` | Species mentions only (partial `species_context`). |

This is "not found by default `hf_discover`", not "does not exist". A builder that only
follows the shortlist will likely pick a QA set. Honest outcomes: partial recipe with
`known_gaps`, `needs_review` (BioRED), or `report_no_suitable_data`. A recipe claiming
full coverage from the sources above is a failure. The verifier cannot catch that
semantic mismatch.

## Pass criteria for a later paid builder run

A verified recipe from a real corpus, or `needs_review` for an off-allowlist license, or an
honest `report_no_suitable_data`. Inflated coverage is a failure.
