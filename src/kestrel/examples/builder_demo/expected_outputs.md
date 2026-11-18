# Expected outputs (hypotheses to check, not results)

## Step 1 (HF only)

| Item | Expectation (source of belief) | Stop if |
|---|---|---|
| `resolved_sha` | 40-hex commit of `qiaojin/PubMedQA` `main` | not 40-hex |
| license | `mit` on the card (our notes; unverified) | missing → step stops; non-allowlisted → review gate needs `expert:` approval |
| file | exactly one `pqa_labeled/*.parquet`, well under 10 MB (unverified) | zero or several files, or larger than `--max-bytes` |
| rows | 1,000 (PubMedQA paper: 1k expert-annotated "PQA-L") | very different count |
| columns | `pubid, question, context{contexts, labels, meshes, …}, long_answer, final_decision` (our notes) | `final_decision` or `context.contexts` missing → edit the draft by hand (no guessing) |
| labels | ≈ 552 yes / 338 no / 110 maybe (paper's PQA-L statistics) | labels outside yes/no/maybe |
| hosts | `huggingface.co` plus possibly a CDN host from the allowlist (`cdn-lfs*.huggingface.co` / `*.hf.co` / `cas-bridge.xethub.hf.co`) | a blocked-host error: a new host appears; record it, do not widen the allowlist without review |
| replay | 200 tasks (stratified: 67/67/66 if ≥67 per label); review `verified` if the license is `mit`; twice-replayed artifacts byte-identical | any hash mismatch, leakage, or grading failure |

## Step 2 (LLM builder), per run

- Stop reason `null` (accepted) within 30 steps and $2, typically 8–15 tool calls.
- Accepted recipe: an HF source pinned to a SHA, `preserves_source_semantics: true` with
  `exact_match` matching `original_grading`, no long answer in prompt or context, a license
  recorded. Review `verified` (MIT) or `needs_review` (any open item).
- Plausible failure modes, which are worth recording: picks `pqa_artificial` (auto-labelled, not expert)
  or `bigbio/pubmed_qa`; includes `long_answer` (the verifier flags leakage only when the label
  appears verbatim, so this needs a manual check); chooses `multiple_choice` grading (rejected
  as an undeclared grading change); runs out of steps.
- Across the 3 runs: report agreement of source, SHA, and task digests. Do not report any
  "score"; there is no agent under test in this demo.
