# Cost model (estimate; assumptions explicit)

## Step 1: Hugging Face only
No model tokens. Network: about 3–6 metadata requests plus one parquet file of ≤ 10 MB (cap).
Cost: $0.

## Step 2: LLM builder (per run)

`ldp.agent.SimpleAgent` resends the whole history at every step, so input tokens grow
quadratically with the number of steps.

Assumptions:
- Initial context (system prompt + designer-view request + recipe guide + 5 tool schemas):
  about 2,000 tokens.
- Each step adds about 1,200 tokens (tool result + the agent's action). Tool results are capped
  at 6,000 characters; card text at 4,000 characters; sampled rows are about 400 tokens per
  abstract.
- Output: about 300 tokens per step, plus about 1,500 for the recipe YAML.
- Price: a mid-tier model at **$3 / M input, $15 / M output** (assumption; LiteLLM's price table
  is authoritative at run time). No prompt caching assumed.

| Steps N | Input tokens ≈ 2k·N + 1.2k·N(N−1)/2 | Output | USD |
|---|---|---|---|
| 10 (typical) | 74k | 4.5k | ≈ $0.29 |
| 15 | 156k | 6k | ≈ $0.56 |
| 30 (step cap) | 582k | 10.5k | ≈ $1.90 |

Hard limits enforced in code (`BuilderBudget`), checked before every tool call:
`max_steps 30`, `max_usd 2.00`, `max_tokens 600,000`, `max_wall_s 900`,
`max_rows_sampled 200`, `max_bytes_sampled 100 MB`, `max_submissions 3`. The call in flight
when a limit is crossed can overshoot by at most one LLM call. At step 30 the context is
≈ 2k + 1.2k·29 ≈ 37k tokens, so one call is ≤ ≈ $0.17 (37k in + ≤ 4k out, capped by
`max_tokens_per_call` 4,096). Worst case per run ≈ $2.17.
Caveat: `lmi`'s cost tracker reports $0 for models missing from LiteLLM's price table, so the
token cap is the backstop.

Requested ceiling: 3 runs × ($2 cap + $0.17 overshoot) ≈ $6.5, plus margin for one re-run after
a crash → **$9 total**.
