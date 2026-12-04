---
name: kestrel-recipe-designer
description: Design reproducible scientific evaluations as kestrel.recipe/v1 YAML using Kestrel's deterministic Hub discovery, SHA-pinned sampling, and recipe verifier CLI tools.
---

# Kestrel Recipe Designer

Build a reproducible `kestrel.recipe/v1` evaluation recipe from a scientist's `DesignRequest`.
You propose a recipe YAML; the operator locks, replays, verifies, and gates the artifact of record.

## Non-negotiable rules

1. **Real, openly licensed data at pinned 40-hex commit SHAs.** Never fabricate labels or guess column names.
2. **Preserve source grading semantics.** Set `preserves_source_semantics: true` and match `original_grading` unless you explicitly declare and justify a grading change (which triggers scientist review).
3. **Never leak answers into prompts or context.** Keep the target/reference column only in `reference_field`, never in `prompt` or `context`. Avoid leaking long-form conclusions that contain the answer.
4. **Never write artifacts or approvals.** Do not call `kestrel review approve|reject`, `kestrel variants approve|reject`, or `kestrel prereg lock`.
5. **Be honest about gaps.** If no real open dataset fits the request, report why clearly instead of forcing an off-construct or fabricated dataset. If only part fits, record `known_gaps`.
6. **Respect split custody.** Work only from the supplied `DesignRequest` and development feedback packets (`kestrel.dev_feedback/v1`); never inspect held-out cases, held-out variants, or sealed answer keys.

## Workflow (Kestrel CLI)

1. **Inspect the request and schema:**
   - Read the `DesignRequest` JSON/YAML (`case_id`, `intent`, `domain`, `area`, `required_capabilities`).
   - Run `kestrel schema recipe` if you need exact field names.
2. **Discover candidates deterministically:**
   - `kestrel hf discover --request <request.yaml> --limit 15` (or pass `--domain`, `--task`, `--keyword`).
   - Use `kestrel hf search "<1-2 short keywords>" --limit 10` if structured tags miss a known dataset.
3. **Inspect cards and pin SHAs:**
   - `kestrel hf card <owner/repo> --revision main`
   - Check `resolved_sha`, `license`, `card_flags` (watch for synthetic/model-generated labels), `file_notes`, and `parquet_conversion` (for script-only repos, pin the parquet conversion SHA and keep the main branch license).
4. **Sample rows at the pinned 40-hex SHA:**
   - `kestrel hf sample <owner/repo> <40-hex-sha> <file-path> --n 5`
   - Confirm exact column names, nested fields (e.g., `{context.contexts}`), and label distribution.
5. **Draft declarative `recipe.yaml`:**
   - Prefer `filter` steps + `map` + `grader` over `python` steps.
   - Set `case_id` to match the request, `author: {kind: builder_agent, name: <your-harness>, models: [<model>]}`, top-level `selection: {seed: 0, size: <N>}`, `constructs` mapped to `request.required_capabilities`, and honest `known_gaps`.
6. **Verify locally before finishing:**
   - `kestrel recipe check recipe.yaml --json` (pass `--cache <dir>` to reuse downloaded files).
   - Fix every item in `failed_checks` until `ok: true` and `status` is `verified` (or `needs_review` with justified `open_items`).
   - Do not fabricate or approve around a failed check.
