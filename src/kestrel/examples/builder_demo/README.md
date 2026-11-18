# Builder demo (M3.5) — run once (see `docs/m3_demo_results.md`)

Goal: one real, openly licensed scientific dataset at a pinned revision, keeping its original
grading. Candidate: `qiaojin/PubMedQA`, config `pqa_labeled` (≈1,000 expert-labelled
yes/no/maybe questions). **Run on 2026-11-17: step 1 and four builder runs (3 accepted); the
commands below are what was run, results are in `docs/m3_demo_results.md`.** Re-running spends
money and needs a fresh approved budget. Note: the expected-output tables below were written
before the runs; where they differ, the results doc is authoritative. The pinned facts: commit
`9001f285…`, license `mit`, one 1 MB parquet, 1,000 rows (552/338/110).

| File | What |
|---|---|
| `suite.yaml`, `cases/pubmedqa-reasoning.yaml` | the design request (`public_dataset`: written by the maintainers for this demo, about a public dataset) |
| `recipe.draft.yaml` | hand-written recipe with `<FILL …>` placeholders (SHA, file, license); refuses to replay until pinned |
| `step1_pin_source.py` | step 1 (HF only, no LLM); refuses to run without `--approved` |
| `expected_outputs.md` | what each step should produce, and what would make us stop |
| `cost_model.md` | token/step/USD estimate and assumptions |

## Step 0 — dependencies (PyPI only, no HF/model calls)

```bash
uv pip install -e ".[dev,ldp,api,hf,builder]"     # adds pyarrow; huggingface_hub>=2.4 already present
.venv/bin/pytest                                  # must still pass offline
```

## Step 1 — pin the source (Hugging Face only, no LLM) — needs approval

```bash
.venv/bin/python src/kestrel/examples/builder_demo/step1_pin_source.py --approved \
    --repo qiaojin/PubMedQA --config pqa_labeled --max-bytes 10485760 \
    --cache .kestrel/cache --out-dir .kestrel/builder_demo
```

What it does: `HfApi.dataset_info(revision="main", files_metadata=True)` → records the commit
SHA, license, file list/sizes → downloads the single `pqa_labeled/*.parquet` file at that SHA
(refuses if it is larger than `--max-bytes`, or if the layout is not exactly one parquet file plus
a license) → reads it with pyarrow → fills `recipe.draft.yaml` → `recipe lock` (file and row
sha256) → `recipe replay --offline` → verifier review record. Network goes only through
`LiveHFClient`: host allowlist on every request including redirects, Xet disabled, no token sent,
contacted hosts recorded in `step1_record.json`.

Then review by hand: `kestrel inspect .kestrel/builder_demo/recipe.locked.yaml`,
`kestrel review show .kestrel/builder_demo/artifact.json`, and check that the column names and
labels match the draft's assumptions (`step1_record.json`). If the license is not on the
allowlist, the gate requires `kestrel review approve … --by expert:<you>`. Kestrel never approves.

Replay check (offline, no network): run `kestrel recipe replay .kestrel/builder_demo/recipe.locked.yaml
--out /tmp/a2.json --cache .kestrel/cache --offline` twice and compare the outputs (`cmp`).

## Step 2 — LLM builder (paid model API + HF) — needs a separate approval

```bash
export <PROVIDER>_API_KEY=...        # supplied by you; Kestrel never stores it
for s in 1 2 3; do
  .venv/bin/kestrel bench run --suite src/kestrel/examples/builder_demo --designer kestrel-builder \
      --builder-model <MODEL> --allow-paid-api \
      --builder-max-steps 30 --builder-max-usd 2 --builder-max-tokens 600000 \
      --builder-max-wall-s 900 --hf-cache .kestrel/cache \
      --runs-dir .kestrel/runs --run-id builder-demo-s$s
done
```

The builder gets only the request's designer view (no agent, no variants). Its tools are
`hf_search`, `hf_read_card`, `hf_sample_rows` (commit SHA required; ≤200 rows, ≤100 MB per
episode), `run_python` (Seatbelt sandbox on this Mac: no network, no secrets, stdlib only) and
`submit_recipe`. The artifact is rebuilt from the accepted recipe by replay, then verified and
gated. The suite has no agent under test, so no AUT run happens. Generator ≠ judge ≠ AUT is
checked and recorded; the demo has no judge model and no AUT model.

Outputs: `.kestrel/runs/builder-demo-s<N>/` → `run.json`, `report.md`,
`artifacts/pubmedqa-reasoning/kestrel-builder.json` (with `extra.builder`: steps, stop reason,
cost, tokens, every tool call's args hash/preview, submissions, contacted hosts, model ids, prompt
id + sha256), and `work/builder/pubmedqa-reasoning/{recipe.yaml, builder_log.json, cache/}`.
Compare each builder recipe with `recipe.locked.yaml` from step 1: source choice, pin, grading,
and leakage (long answer withheld).
