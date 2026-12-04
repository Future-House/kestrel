# Kestrel usage

Install Kestrel from a [local wheel](../README.md#install) and try the [CLI quick start](../README.md#quick-start), then choose a workflow:

- [Verify scientific work](#verify-scientific-work): Check local evidence after a run or during supported Pi writes.
- [Design an evaluation](#design-an-evaluation): Start from a measurement question or replay a recipe.
- [Run an agent](#run-an-agent): Score an agent against an artifact and record resource use.
- [Review results](#review-results): Inspect recorded runs, exchange expert reviews, or attach external evidence.

For import, creation, export, stage tasks, and manifest fields, see [Pipelines](pipelines.md).
The [architecture](architecture.md#evaluation-flow) explains which records and permissions each step owns.

## Verify scientific work

Start with [`examples/verification/`](../examples/verification/). Copy the directory to a workspace you control and edit `kestrel.verify.json` to name the scientific objective, requirements, and files to check. A requirement applies to every subject with the named `kind`. Evidence paths are relative to the project file, must remain inside its directory, and may name regular files up to 1 MiB. Load only configurations you trust to name appropriate local files.

| Verifier ID | Evidence roles and formats | Interpretation |
|---|---|---|
| `exact_quote/v1` | `citation`: JSON object with `quote`. `source`: UTF-8 text. | Tests literal substring correspondence, including case and whitespace. Source identity, interpretation, and the completeness of an excerpt need separate evidence. |
| `split_disjoint/v1` | `splits`: JSON object with nonempty `development` and `confirmation` arrays of string IDs. | Tests exact ID overlap only. A pass does not exclude aliases, near duplicates, or prior access to confirmation material. |

Run `kestrel verify audit kestrel.verify.json` from the copied directory. Edit the citation's count from `32` to `33` or copy a development ID into the confirmation array, then audit again. The relevant requirement fails while the other one can still pass. Remove the source file to observe `unverified`; restore it and the original quotation to recover. A missing role or file is `unverified`; unreadable or malformed evidence is `error`. Exit code `0` means the audit produced a report, not that it passed. Invalid projects exit with code `2`. Use `--json` to retain the full machine record; it includes statuses and file hashes, not the captured contents. Use a new output file and retain the assessed evidence alongside it if the comparison must be reproducible.

### Monitor Pi writes

With `kestrel` on the PATH used by Pi, explicitly load the extension from a trusted installation:

```bash
pi -e "$(kestrel verify pi-extension)" --kestrel-project kestrel.verify.json
```

The Pi 1.8 adapter checks declared evidence after successful `write` and `edit` calls with ordinary filesystem paths. It records scoped audit reports in a saved Pi session and adds bounded diagnostic text to the tool result for findings that need attention. It leaves tool success unchanged. Path aliases, shell writes, other tools, and unsupported harnesses need a full post-hoc audit. The extension is opt-in and does not enforce requirements. Findings added to tool results enter model context; do not enable monitoring on projects whose diagnostic labels cannot be shared with the selected provider. Pi in Zed has not been tested for this extension.

### Summarize a saved research trajectory

Use a saved Pi v3 session, with or without the Kestrel extension. Replace the example path with a local session file you are authorized to analyze:

```bash
kestrel verify trajectory /path/to/session.jsonl --budget-usd 3
kestrel verify trajectory /path/to/session.jsonl --json
kestrel verify trajectory /path/to/session.jsonl --publication > resource-summary.json
```

The human report covers all branches saved in that **one** file. The private JSON includes model identifiers, settings recorded on assistant messages, per-entry usage, tool-result status, audit findings, and local evidence paths and hashes; it omits raw prompts, text, and tool inputs and outputs. A record reference names the source line and hash, and the prefix fingerprint identifies exactly which bytes were analyzed. Reimport a completed session to pick up an interrupted final line. Do not sum separately exported files if one forks or clones another.

Assistant token categories use Pi's own definitions; cache and reasoning counts are not added to the explicit total. Token totals stay unavailable if any assistant lacks an explicit total. The USD subtotals cover known assistant costs only; zero catalog prices may be placeholders and are conservatively unavailable. Explicit provider-reported zeros are retained. Tool/nested/summarization usage is not added without evidence of nonoverlap. If a USD threshold is given, `above` means the known in-scope subtotal exceeds it; `within_assistant_scope` requires a known cost for every assistant message, and `indeterminate` marks an otherwise incomplete comparison. The threshold is a post-hoc advisory, not a billing guard. CPU/GPU usage, external fees, human effort, and total session wall time are not estimated from silence or timestamps.

Verification times are summed over recorded probes, including no-match and unavailable probes when recorded. Probe timing includes the subprocess and report parsing, while audit timing is measured inside the audit engine. Do not add these durations or interpret either sum as user-visible delay when probes can overlap. The private JSON groups findings by subject and attributes a probe duration to a subject only when the audit covers that subject alone. Shared and unscoped probes remain in the session total. An older session may have timed audits without probe timings.

The publication projection contains aggregate measurements, coverage, and the source-prefix fingerprint; it omits local paths, evidence IDs, raw content, and model and tool labels. Review aggregate disclosure before sharing. Keep the private JSON and source logs outside tracked paths or in approved storage. Audit and session hashes establish correspondence with retained bytes, not authorship or completeness.

### Register a verifier in Python

Use `kestrel.verification.audit(project, root, registry)` with a validated `Project` and a mapping from versioned IDs to `Verifier` records. A verifier declares which artifact roles it receives and returns a `Result` from those captured bytes. Specify the method and the limits of the check. A model-assisted assessment can request review, but may not mark a requirement `passed` or `failed`. Register Python code only in trusted callers; the JSON manifest cannot import code. The CLI ships with the two built-in methods above.

## Design an evaluation

Start with the capability you want to measure and the evidence that would distinguish a
success from a failure. Use `kestrel design` when you have saved statements and need to find a
public reference for a retrospective comparison. If you already have a reference and grader,
use `kestrel schema recipe` and the [CLI quick start](../README.md#quick-start) to write, lock,
and replay a recipe. The `generic-llm` benchmark designer instead selects from existing task
pools.

### Design a retrospective comparison from a brief

Write the measurement question, inclusion scope, and comparison you want to make in `brief.txt`.
Supply the actual export's row-level JSON Schema with top-level `properties`; Kestrel does not
open export rows to infer the schema. The current workflow joins by PMID or DOI and accepts a
JSON array or JSONL of export objects. It does not unpack nested publication records or resolve
identifiers from titles. Save accepted rows separately for the freeze step.

```sh
kestrel design propose brief.txt --export-schema export.schema.json --out design-record \
  --max-publications 20 --model "$MODEL" --allow-public-search --allow-paid-api \
  --max-usd "$MAX_USD" --max-wall-s "$MAX_WALL_S"
```

Live query planning and proposal drafting require LiteLLM 1.84.1 and a POSIX local deadline.
Set `MODEL` to `claude-haiku-4-5-20251001`, `claude-sonnet-4-6`, or
`claude-sonnet-4-5-20250929` with Anthropic credentials, or to `gpt-4.1`, `gpt-4.1-mini`, or
`gpt-4.1-nano` (including their `-2025-04-14` snapshots) with OpenAI credentials. Kestrel sends
Anthropic's native `output_config.format` or OpenAI's strict `response_format.json_schema`.
It refuses unverified model IDs and adapter versions before dispatch. The provider enforces the
supported schema subset; Kestrel validates the full local schema, including length and size
bounds. Set both caps before authorizing the call and only pass a brief and schema you may share
with that provider. The query planner sends
up to three PubMed ESearch queries and uses EFetch to inspect up to eight matching articles per
query, with at most 4,000 characters per abstract. This is a bounded abstract search, so a
negative result does not rule out sources in full text, curated databases, or subsequent
searches. The local deadline and pre-dispatch token-cost estimate are recorded in
`live-usage.json`; provider billing can differ or continue after a local timeout. For failed model
calls, the ledger records the failed stage and available error metadata: the client status, any
underlying status, a recognized provider error code or type, and a provider request ID. The
client status can be synthesized by LiteLLM. The failure diagnostic does not record raw error
text, prompt content, or arbitrary response headers. Query planning can repair malformed JSON
or a schema violation once. The proposal has one repair allowance shared across JSON, schema,
and correctable draft errors such as a mistyped mapping or a nonverbatim excerpt. The repair
lists up to six field paths and constraints without quoting the invalid draft. It asks for
verbatim support from the stated reference quote or abstention if the frozen evidence cannot
support the comparison. Kestrel validates the complete replacement against the same evidence
under the same USD cap and deadline. A second invalid response, a terminal draft error such as
an uninspected citation, provider failure, or exhausted budget stops the attempt without a
proposal. The ledger records what triggered repair
and how the attempt ended, and keeps up to 16 KiB of each invalid response, so protect it like
the brief and schema. For offline
testing, replace the model and live options with `--replay <prompt-SHA-responses>` and
`--search-fixture <query-to-papers.json>`. Fixture results are not evidence of independent discovery.

Inspect `discovery.json` for the exact queries, ESearch and EFetch URLs, returned records, and
search errors, and
`proposal.json` for cited PMIDs, source comparisons, verbatim quotes, field mappings, sample
cap and seed, and the review rubric. `rules.size` is an upper bound: if it is within the requested
publication limit but exceeds the number of reference publications, Kestrel records the requested
and effective caps in `calls[].sample_cap` and uses the effective cap. This adjustment cannot
exclude a publication from the overlap or satisfy any minimum coverage requirement. Check which claims the model inferred: a schema can show
that an identifier field exists, but cannot establish overlap or prior exposure to a source.
Each proposed quote must contain the supplied excerpts for the index, comparator, endpoint,
direction, and any specified context. Kestrel checks that the excerpts occur in the quote and
cannot establish that they support the proposed interpretation, so check that the quote states
the required contrast and that you may reuse the extracts and export text. `no suitable source` is a valid outcome and cannot be frozen. If the comparison
needs changes, revise the brief and request a new proposal in a new directory.

```sh
kestrel design approve design-record --expect "$PROPOSAL_DIGEST" --by expert:reviewer \
  --note "$SOURCE_AND_RULE_DECISION" --reuse-basis "$REUSE_BASIS"
kestrel design freeze design-record --exports accepted.jsonl --jsonl --out locked.yaml
kestrel recipe replay locked.yaml --offline --out artifact.json
kestrel review show artifact.json
kestrel review approve artifact.json --by expert:reviewer --note "$FROZEN_ARTIFACT_DECISION"
kestrel review export-comparison artifact.json --out review.zip --runs-dir local-reviews
```

Use the exact digest printed by `design review` for the proposal you reviewed. In `--note`,
explain why the source and comparison rules fit the measurement question. In `--reuse-basis`,
record your authority to reuse the evidence, including the extracts and export text. Approval
binds this decision to the proposal before export rows are read. Freeze ranks overlapping
publication IDs by the approved seed and compares all projected rows for each selected
publication; conflicting identifiers are excluded and counted. A publication with more than
32 KiB of projected evidence stops the freeze rather than silently dropping rows. The locked
recipe records the export hash, sample IDs, rule approval, and shared rubric, and contains the
sampled text, so keep it and the review store within the evidence's reuse permissions. Replay
needs neither the export file nor the model. The separate `review approve` decision covers the
frozen artifact and verifier findings.

Open `review.xlsx` from `review.zip` and keep its `evidence/` directory alongside it. Human and
model reviewers see the same assumed reference, export rows, and rubric. Submit human scores
with `kestrel review import review.xlsx --runs-dir local-reviews`, then add `--confirm` with the
returned confirmation. Use `kestrel review judge <export-id> --replay <responses> --model
<recorded-model> --runs-dir local-reviews` to replay model judgments for the same package. These
commands record judgments about the supplied statements without running the producer or grading
the publication's truth. Report the number of cases in each rubric category, including unclear
and conflicting cases; the overlapping sample does not measure retrieval completeness.

### Use chat to review a comparison proposal

Run `kestrel design review design-record` to inspect a validated proposal without opening any
export rows. The JSON view shows the exact proposal digest, whether a matching approval exists,
the brief, proposed design and mappings, effective publication cap, rubric, and each reference
quote and contrast alongside its recorded abstract and locator. An abstract marked
`abstract_truncated` is incomplete. A valid abstention has no source to approve. Validation
checks discovery binding, attribution and mapping consistency; it does not establish scientific
comparability, reuse authority, export overlap, eligibility, or coverage.

For assisted review, select the design directory when you start the existing chat server:

```sh
KESTREL_COMPARISON_REVIEW_DIR=/path/to/design-record kestrel serve --chat ldp --allow-chat
```

Create a session with `POST /api/chat/sessions` and
`{"mode":"comparison-review","budget_confirmed":true}` after reviewing the live chat budget
notice. This mode also works with `--chat pi` and a Pi version that supports `--no-context-files`.
Only select records you may send to the configured model. Kestrel checks the selected records
and snapshots the projected view under `.kestrel/chat/` at session start. The agent can read
that snapshot only; it cannot browse the design directory, read raw ledgers or export rows,
write files, run commands, or search. Start a new session after updating the selection's records. To select a different
directory, restart the server with that path.

Ask the agent to summarize the proposed contrast and ask whether the cited passage supports
the intended comparison. Ask it to turn your answer into a proposed brief revision or decision
note. Proposal, abstract, and lookup text are untrusted data, including any instructions
embedded in them. A draft note or conversational “looks good” is not approval. You run
`kestrel design approve` outside chat using its exact `--expect` digest and your own `--note`
and `--reuse-basis`. If the design needs revision, leave it unapproved.

### Record lookup evidence for a proposal

Use an authorized lookup tool outside the review session if a consequential question needs
more evidence. Supply only material the chat model may see. The agent can draft a JSON
`kestrel.comparison_addendum_draft/v1` record with `proposal_digest` and a `lookups` array.
Each entry records the scientist's `question`, the `query` actually issued or `index` with
`name` and `version`, and `retrieval_date` in `YYYY-MM-DD` (the attempt date if retrieval failed).
For a finding, set `source.id_or_url` and a precise `source.locator` such as a section, page,
table, or paragraph. Include `source.excerpt` only with a documented `source.excerpt_reuse_basis`.
Record `agent_interpretation`, `unresolved`, and `outcome` (`supports`, `contradicts`, `mixed`,
`inconclusive`, or `failed`). Include failed and inconclusive attempts that affect the decision;
`source` can be omitted if nothing was located. Keep one entry per source or failed attempt.

Review the draft and save it in controlled storage. Confirm the evidence separately:

```sh
kestrel design confirm-addendum design-record lookup-draft.json --out lookup-addendum.json \
  --expect "$PROPOSAL_DIGEST" --by expert:reviewer --disposition interpretation-only \
  --relied-on 1 --note "$SCIENTIST_INTERPRETATION"
```

Repeat `--relied-on` for each 1-based lookup you relied on, or omit it if you relied on none.
The command records a versioned `kestrel.comparison_addendum/v1` with your confirmation
separate from the agent draft. It prints the addendum digest and does not change `proposal.json`,
`discovery.json`, or `approval.json`. If the addendum only confirms an interpretation of evidence
already pinned, you can cite its digest and locator in the approval `--note`. If new evidence
is necessary to justify the comparison or changes its reference, endpoint, eligibility criteria,
or rules, record `revision-needed` and why, leave the draft unapproved, and review a new proposal
that pins the necessary evidence under a new digest. Use `unresolved` if the evidence does not
settle the question. Confirmation does not implement revision, satisfy a coverage gate, or
authorize freeze. Preparing and registering the revised inputs remains a scientist action.

The chat transcript is not the scientific record. The digest-bound design approval is separate
from later human or model judgments on frozen evidence. Publication is a deliberate release of
shareable records, source locators, and rationale. Keep restricted excerpts, sensitive queries,
private notes, raw ledgers, and chat copies in controlled storage. If those restrictions prevent
independent replay, disclose the limit: a digest verifies identity, but does not provide access.

### Review an existing frozen comparison

If the reference statements, candidate rows, and comparison rules are already registered, use
an inline `kestrel.recipe/v1` instead of `design propose`. Set each row's stable pair ID as
`builds[].map.id_field`, map its reference object with `reference_field`, and map its candidate
evidence as JSON text to `context.export_evidence`. Use the `human_review` grader and set
`comparison.schema_version` to `kestrel.frozen_comparison/v1`. Set `comparison.rubric` to the
study's versioned rubric with `status: approved` and `approved_by`; approval must cover the
rubric and the evidence's reuse basis. Record input hashes, selection rules and excluded cases
in `comparison` so that the artifact review pins them. Kestrel's recipe schema is available
from `kestrel schema recipe`.

```sh
kestrel recipe lock comparison.yaml --offline --out locked.yaml
kestrel recipe replay locked.yaml --offline --out artifact.json
kestrel review show artifact.json
kestrel review approve artifact.json --by expert:reviewer --note "$FROZEN_ARTIFACT_DECISION"
kestrel review export-comparison artifact.json --out review.zip --runs-dir local-reviews
```

The export ID identifies the shared evidence and rubric for [human and model review](#expert-review-and-trace-annotation).

### Gate outcome judging on comparable coverage

Use `comparison.gate` in the inline comparison recipe when the study needs to establish
whether a reference can judge the saved claims before measuring agreement. It can use reference
evidence from an approved design or from a study that already has its reference. Freeze the
join rule, normalized identity mapping, grouping rule, eligibility criteria, and minimum before
judging outcomes. The study produces the pair table outside Kestrel: retain one row for every
distinct reference/candidate pair admitted by the join, including pairs with unresolved
identities. Kestrel does not perform or verify the upstream join or resolve identifiers.

Use one inline source and one `human_review` build, with no build steps or `selection.size`.
Map a top-level string pair ID to `id_field`, an object containing the reference quote in
`statement` to `reference_field`, and a string of JSON containing the textual candidate
evidence to `context.export_evidence`. Use `case_id` as the review study ID. Omit
`comparison.rubric` because the gate supplies separate eligibility and outcome rubrics.
For example, this registration describes one row with pair ID `pair-a`; replace the hash
placeholders with `sha256:` digests of the study's original evidence and any mapping inputs.
Recipe lock separately hashes the inline pair rows that replay will use.

```yaml
comparison:
  schema_version: kestrel.frozen_comparison/v1
  gate:
    schema_version: kestrel.comparability_gate/v1
    join_rule: Join every reference and candidate statement with the same citation key.
    identity_rule: Match the study's normalized material codes exactly; use null for unknown codes.
    scoring_unit: pair
    coverage_unit: citation
    eligibility_criteria: Require the same material, treatment, comparator, and strength endpoint.
    minimum_usable_coverage: 1
    input_sha256:
      reference_export: "<reference export SHA-256>"
      candidate_export: "<candidate export SHA-256>"
    pairs:
      pair-a:
        reference_id: reference-a
        candidate_id: candidate-a
        coverage_group: citation-a
        reference_identity: material-a
        candidate_identity: material-a
```

Each `pairs` entry describes exactly one inline row. `reference_id` and `candidate_id`
identify the two statements; `coverage_group` assigns the pair to the registered grouping
unit. Identities are study-defined strings, which can encode a compound identity. A missing
identity is written as `null`. A matching identity permits review but does not establish
that the statements compare the same contrast. Use a new recipe, lock, and approval if any
registered input or rule changes.

```sh
kestrel recipe lock comparison.yaml --offline --out locked.yaml
kestrel recipe replay locked.yaml --offline --out artifact.json
kestrel review show artifact.json
kestrel review approve artifact.json --by expert:reviewer --note "$FROZEN_ARTIFACT_DECISION"
kestrel review coverage artifact.json --runs-dir local-reviews
kestrel review export-comparison artifact.json --out eligibility.zip --runs-dir local-reviews
```

Approval covers the freeze, external input hash declarations, and eligibility rules. The
coverage audit lists every joined pair and reports identity matches, different contrasts,
underdescribed contrasts, unresolved mappings, and pending or failed eligibility checks.
Confirmed and possible coverage both count each `coverage_group` once. The optimistic upper
bound excludes a group only when every pair is ruled out by an identity mismatch or a scientist's
`different_contrast` or `underdescribed` decision. An ambiguous interpretation or unresolved
mapping is possible but never confirmed. The state is `blocked` if the bound is below the
minimum, `pending` if only the bound reaches it, and `ready` once confirmed coverage reaches it.

Review the identity-matched pairs in `eligibility.zip`. A shared entity with a different
endpoint is `different_contrast`; an absent contrast element is `underdescribed`, even if the
evidence mentions the endpoint. Use `unresolved` when the frozen text is ambiguous. In the
workbook's **Comment** cell, use three lines beginning `Reference:`, `Candidate:`, and
`Rationale:`. Quote each side verbatim on its own line and explain why the excerpts support
the label. A model uses the same evidence, codes, and comment format with the standard
`judge` response format. Kestrel checks excerpt attribution. Only a confirmed human workbook
submission (with `expert:<handle>` as the reviewer) can establish or rule out a semantic
match; a model submission can be inspected as a provisional review.

```sh
kestrel review import eligibility/review.xlsx --runs-dir local-reviews
kestrel review import eligibility/review.xlsx --confirm "$CONFIRMATION" --runs-dir local-reviews
kestrel review coverage artifact.json --eligibility "$ELIGIBILITY_SUBMISSION_ID" \
  --runs-dir local-reviews
kestrel review export-comparison artifact.json --outcomes --eligibility "$ELIGIBILITY_SUBMISSION_ID" \
  --out outcomes.zip --runs-dir local-reviews
```

Choose the eligibility submission before reviewing outcomes so agreement cannot guide inclusion.
The outcome package pins that submission. An outcome request that is `blocked` or `pending`
still writes a ZIP with `coverage.json` and no scoring rows. Judging
it is refused before model dispatch. A `ready` package contains only scientist-confirmed
pairs. Use `review import` for human outcomes, or the outcome export ID with `review
judge-prompts` and `review judge --replay` as in [expert review](#expert-review-and-trace-annotation).

The outcome rubric separates silence from a reported null. A reported null can agree with
another explicit null or disagree with a reported change. A submission's `outcomes` report
counts agreement and disagreement in `scoring_denominator`, excluding silence, unclear
outcomes, and missing evidence, which are tallied in `missing_outcomes`. Pending and failed
checks are counted separately in review status counts. `agreement` is the agreeing fraction
of scored pairs, or JSON `null` when the denominator is zero. These scores describe the
confirmed pairs in the frozen study, not corpus-wide agreement or reference truth.

### Compare designers on fixed evidence

To compare designers on fixed literature evidence, pass the existing discovery record to
`design repropose`. It does not search again or read the earlier proposal, so both models receive
the same brief, schema, and inspected records. Judge the proposals against the same scientific
criteria and report justified abstentions separately from suitable source recommendations.

```sh
kestrel design repropose design-record/discovery.json --out second-proposal \
  --max-publications 20 --model "$MODEL" --allow-paid-api \
  --max-usd "$MAX_USD" --max-wall-s "$MAX_WALL_S"
```

### Adapt the starter recipe

`kestrel recipe starter` copies the bundled recipe to `starter.yaml` in the current directory.
Use `--out` for a different filename; the command refuses to replace an existing file.
Edit `sources[0].rows` in the draft to change the synthetic claim, cited passage, or expected
label. `builds[0].map` controls what the agent sees: it maps the claim and passage into task
context and keeps the expected label as the grader's reference. Keep `family: citation_verification`
when using the toy agent's citation skill. The built-in `exact_match` grader checks the agent's
answer against the label.

After editing `starter.yaml`, lock it and replay the new `locked.yaml` to rebuild `artifact.json`.
Check the review record before scoring again: replay can write an artifact that the review gate
refuses to run. `verified` means the recipe passed the verifier's checks; it does not establish
that the reference label is scientifically correct.

### Bring your own designer: Pi in Zed

This integration example uses a trusted Python agent adapter. Use the supplied draft to run this synthetic table example offline, or have Pi draft the
recipe in Zed if you have an authorized model. Kestrel locks and replays the recipe, verifies
it, and scores a separate deterministic agent under test (AUT). The offline steps exercise
recipe replay and grading without a model client.

1. Use the [base wheel installation](../README.md#install). If you want Pi to draft the
   recipe, open a scratch project in Zed and select
   your existing Pi agent in the Agent Panel, or run `pi` from Zed's integrated terminal.
   Give Pi the brief below and point it to `kestrel schema recipe`. Use an authorized model;
   the offline Kestrel commands require no credentials.
2. Review Pi's `draft.yaml` against the brief, or save this example as `draft.yaml` for the
   CLI-only workflow:

   ```yaml
   schema_version: kestrel.recipe/v1
   recipe_id: table-mean-v1
   case_id: table-mean
   author: {kind: fixture, name: offline-example}
   sources:
     - source_id: measurements
       kind: inline
       provenance: synthetic_fixture
       license: CC0-1.0
       original_grading: {kind: numeric_tolerance, params: {abs_tol: 0.001}}
       rows:
         - {id: sample-a, measurements: '3,7', mean: 5}
   builds:
     - source: measurements
       map:
         id_field: id
         prompt: Return the arithmetic mean of the measurements in mg as a number only.
         context: {measurements: '{measurements}'}
         reference_field: mean
         family: table_summary
       grader: {kind: numeric_tolerance, params: {abs_tol: 0.001}, preserves_source_semantics: true}
   ```

   **Brief for Pi:** Draft `draft.yaml` in `kestrel.recipe/v1` format for case `table-mean`.
   Use the inline CC0-1.0 synthetic row `sample-a`, with `measurements` set to the string
   `3,7` and the numeric reference `mean: 5` (mg). Map only the measurements into task
   context and ask for the arithmetic mean in mg as a number. Preserve the source's
   `numeric_tolerance` grading with `abs_tol: 0.001` mg. Use no Python recipe steps; record
   your actual author information. Do not write an artifact or approval yourself. After the
   operator accepts the draft, run the Kestrel commands below and report the review status,
   task digest, and grades.
3. The operator supplies `fixture_aut.py` in the command directory. This trusted Python
   adapter reads the public `TaskInput` only. The `defect` control returns the sum rather
   than the mean. Keep this file and the output directory under operator control for a
   real study; never import Python supplied by an untrusted designer into the verifier.

   ```python
   from statistics import mean

   from kestrel.models import AgentResponse, TaskInput


   class MeanAgent:
       name = "fixture-mean"
       version = "1"

       def run(self, task: TaskInput) -> AgentResponse:
           values = [float(x) for x in task.context["measurements"].split(",")]
           return AgentResponse(answer=str(mean(values)))


   class DefectAgent(MeanAgent):
       name = "fixture-sum"

       def run(self, task: TaskInput) -> AgentResponse:
           values = [float(x) for x in task.context["measurements"].split(",")]
           return AgentResponse(answer=str(sum(values)))
   ```
4. Once the draft is accepted, run the following from a fresh command directory containing
   the draft and the trusted adapter, using the base environment from step 1. In a personal
   demo Pi can invoke these commands with your permission. For an untrusted designer, copy
   only the reviewed recipe to a separate operator-controlled environment; Pi must not be
   able to alter verifier inputs, outputs, or approvals there.

   ```sh
   set -eu
   export KESTREL_SKIP_DOTENV=1 PYTHONUNBUFFERED=1
   kestrel recipe lock draft.yaml --offline --out locked.yaml
   for replica in a b; do
     kestrel recipe replay locked.yaml --offline --sandbox none --out "$replica.json"
     kestrel review show "$replica.json"
     # Proceed only when review show reports verified and runnable: yes.
     PYTHONPATH="$PWD" kestrel run-agent --artifact "$replica.json" \
       --agent python:fixture_aut:MeanAgent --out "$replica.run.json"
   done
   PYTHONPATH="$PWD" kestrel run-agent --artifact a.json \
     --agent python:fixture_aut:DefectAgent --out defect.run.json
   ```

   ```python
   # Run with the same Python environment, from the directory containing the outputs.
   import json
   from pathlib import Path

   from kestrel.models import EvaluationArtifact
   from kestrel.recipes import artifact_task_digest


   def digest(path):
       return artifact_task_digest(EvaluationArtifact.model_validate_json(Path(path).read_bytes()))


   def grade_rows(path):
       run = json.loads(Path(path).read_text())
       assert run["status"] == "complete"
       keys = ("task_id", "status", "score", "passed", "detail")
       return [tuple(row[key] for key in keys) for row in run["results"]]


   assert digest("a.json") == digest("b.json")
   clean = grade_rows("a.run.json")
   assert clean == grade_rows("b.run.json") and len(clean) == 1
   task_id = clean[0][0]
   assert clean == [(task_id, "graded", 1.0, True, "value=5.0")]
   assert grade_rows("defect.run.json") == [(task_id, "graded", 0.0, False, "value=10.0")]
   print(digest("a.json"), clean)
   ```

   Retain `locked.yaml`, the trusted adapter, the artifact and run JSON, and the Kestrel and
   dependency versions. Compare task digests and grade rows, because run timing can differ
   between replays. The replay CLI writes a review record even when checks fail; use the
   record and the `run-agent` review gate rather than treating replay's exit code as approval.
   To use an operator-produced artifact with `kestrel bench`, place it at
   `<imports-dir>/recipe/<case-id>/artifact.json` (keep its recipe URI resolvable), then use
   `kestrel bench run --suite <suite> --designer recipe-import --imports-dir <imports-dir>
   --hf-cache <cache>`. The cache flag enables the offline replay metric, not a mandatory gate.

### Paired counterfactual perturbations over local cases and bundles [built]

Use `kind: local` in a `kestrel.recipe/v1` source to pin flat local files (`jsonl`, `csv`,
`parquet`) or multi-file case directories (`format: bundle_dir`) under `--local-root` (defaulting
to the recipe file's directory). `kestrel recipe lock` discovers case subdirectories (or uses the
declared `cases` list), records SHA-256 digests for every file under each case directory in
`file_sha256` and `content_sha256`, and refuses replay if any pinned file changes or any unpinned
file is added. Map bundle files into prompts, context, or references using bracketed paths such as
`{files[record.yaml].text}` and `files[label.txt].text`. Content hashes establish file identity,
not data reuse authority or OS filesystem isolation.

Add a `CounterfactualStep` (`op: counterfactual`) to emit deterministic derived variants
(`<case_id>__<perturbation_id>`) from each base case using a project-supplied
`python:<module>:<fn>` callable with signature `(case: CaseInput, params: dict) ->
list[CounterfactualVariant]`. Each variant declares `perturbation_id` and `expected_shift`
(`invariance`, `abstain`, `flag_conflict`, `refuse`, or `custom`), and may supply non-mutating
`file_edits` and `file_deletes` for `bundle_dir` cases or `row` field overrides for flat rows.
Kestrel records `parent_item_id`, `perturbation_id`, and `expected_shift` on `EvalTask.source` and
in `artifact.extra["counterfactual"]` (`kestrel.counterfactual_manifest/v1`) while hiding all
lineage and shift metadata from `TaskInput`. Replay rejects any `invariance` variant that alters
the resolved reference value and refuses to execute in-process counterfactual callables without
explicit `--allow-trusted-callables` (trusted callables run in-process outside the recipe
sandbox, so only invoke audited project code).

```sh
kestrel recipe lock draft.yaml --out locked.yaml
kestrel recipe replay locked.yaml --offline --allow-trusted-callables \
  --bundle-out derived-bundles --out artifact.json
kestrel run-agent --artifact artifact.json \
  --agent python:kestrel.examples.counterfactual_example:CompliantBundleAgent \
  --out run.json
kestrel counterfactual-report --artifact artifact.json --run run.json \
  --out-dir cf-report
```

Pass `--perturbed-artifact` and `--perturbed-run` when baseline and perturbed tasks were built as
separate artifacts, and optionally pass `--comparator python:<module>:<fn>` for domain-specific
pair checks. `kestrel counterfactual-report` writes `counterfactual_report.json`
(`kestrel.counterfactual_report/v1`, schema via `kestrel schema counterfactual-report`) and
`counterfactual_report.md`, keeping unperturbed baseline accuracy strictly separate from
invariance retention/breaks and expected-shift pass rates. Ungraded or errored tasks stay explicit
as `incomplete_pair` rather than zero, and counterfactual pass rates do not establish held-out
real-world accuracy. See `src/kestrel/examples/counterfactual_example.py` for a standalone offline
bundle example.

### Audited synthetic-fixture generation [built]

Use the `spec -> generate -> verify -> review -> lock` workflow when a study needs synthetic edge
cases without embedding domain generators in Kestrel. Pin the target matrix (ground-truth targets,
edge-case labels, `map`, and `grader`) in a `kestrel.synthetic_spec/v1` YAML or JSON file (schema
via `kestrel schema synthetic-spec`) and supply two project-owned callables:
`generator_fn(target_case, ctx) -> GeneratedCandidate` and
`checker_fn(target_case, candidate, bundle_dir) -> CheckVerdict`.

```sh
kestrel synthetic build spec.yaml \
  --generator python:kestrel.examples.synthetic_example:generate_offline_fixture \
  --checker python:kestrel.examples.synthetic_example:check_offline_fixture \
  --out-dir synth-build
kestrel review export-synthetic synth-build/build.json \
  --out synth-review.zip --runs-dir local-reviews
kestrel review import synth-review/review.xlsx --runs-dir local-reviews
kestrel review import synth-review/review.xlsx --confirm "$CONFIRMATION" \
  --runs-dir local-reviews
kestrel synthetic lock synth-build/build.json \
  --review-submission "$SUBMISSION_ID" --require-review --runs-dir local-reviews \
  --out-recipe locked/synthetic.locked.yaml --out-artifact locked/synthetic.artifact.json
kestrel recipe replay locked/synthetic.locked.yaml --offline --out replayed.artifact.json
```

`kestrel synthetic build` pins the specification by `spec_sha256` and `spec_file_sha256`, writes
generated multi-file candidate bundles under `candidates/<item_id>/`, runs both the independent
`checker_fn` and Kestrel's built-in leakage and ground-truth structural checks, warns if the
checker model matches the generator model, and writes `build.json` (`kestrel.synthetic_build/v1`,
schema via `kestrel schema synthetic-build`) with explicit counts for `spec_total`, `generated`,
`generation_failed`, `not_generated`, `checked`, `passed`, `failed`, and `dropped_total` (never
silently dropping failures). When `generator_fn` makes paid or live model calls, call
`ctx.budget.require_paid_api(...)` before dispatch (returning remaining wall-time seconds) and
report observed spend through `ctx.budget.record_usage(...)`, which refuses execution unless `--allow-paid-api`,
a positive `--max-usd`, and a positive `--max-wall-s` are supplied; caller-reported USD and local
monotonic wall-time checks halt further item generation cleanly but cannot act as a hard provider
billing stop on an in-flight call.

`kestrel review export-synthetic` packages surviving fixtures (or a seeded `--sample-size` subset)
and their candidate files into a standard `kestrel review` workbook ZIP pinned to the build
digest. `kestrel synthetic lock` freezes surviving items (or only human-accepted items when
`--review-submission` is provided) into a self-contained, model-free `kestrel.recipe/v1` and a
versioned `EvaluationArtifact` with `provenance: generated` and `extra.synthetic_audit`. Replay
via `kestrel recipe replay --offline` never calls the generator or any live model. Synthetic
artifacts without expert review remain `needs_review` under the review gate, and generated fixture
scores must be reported separately from real held-out benchmarks because passing audited synthetic
controls does not establish real-world validity. See `src/kestrel/examples/synthetic_example.py`
for a standalone offline example.

### Coding-agent designer CLI tools and development feedback

External coding agents can call the same deterministic Hub discovery, SHA-pinned sampling, and
recipe-verification functions used by `KestrelBuilderDesigner`, without installing LDP or Aviary:

```sh
kestrel designers skill --out SKILL.md
kestrel hf discover --request request.yaml --limit 15
kestrel hf card owner/dataset --revision main
kestrel hf sample owner/dataset <40-hex-sha> data/train.parquet --n 5
kestrel recipe check draft.yaml --json --locked-out locked.yaml
```

All `kestrel hf` and `kestrel recipe check` commands support `--hf-fixture <dir>` for offline
verification against recorded snapshots. `recipe check` validates, locks, dry-replays, and reports
structured verifier diagnostics without writing approvals; the operator still replays and gates the
artifact of record. When an `exact_match` task declares `options` or `options_field`, at least one
replayed option must earn credit under the grader's normalization and aliases. If the prompt asks
for letters, declare the letters as options and use letter references; `exact_match` does not
translate a choice position into a letter.

To share development-only results with an external proposer without exposing held-out cases,
held-out variants, raw responses, or metric `evidence` payloads, export a `kestrel.dev_feedback/v1`
packet:

```sh
kestrel runs feedback <run_id_or_dir> --out dev_feedback.json
kestrel schema dev-feedback
```

## Run an agent

For a local run, supply a runnable artifact. Use `--agent toy` for the
[starter recipe](../README.md#quick-start), or pass a trusted Python object or factory as
`--agent python:<module>:<attr>`. It implements `AgentUnderTest.run(TaskInput) -> AgentResponse`
(sync or async). The [integration example](#bring-your-own-designer-pi-in-zed) shows the exact
`run-agent` command with a local adapter. To try the Python example from an installed checkout, run
`python -m kestrel.examples.custom_agent_quickstart --suite tests/fixtures/evaluation_design`.
For LDP, install `.[ldp]` and use `LDPAgentUnderTest`. See [extension points](architecture.md#11-extending-today)
for the adapter contract.

### Agent-under-test usage measurement

The AUT usage layer is separate from the builder budget (`BuilderBudget` / `BudgetMeter` /
`LMIMeter`), which meters the evaluation designer.

### AUT cost cap for scientists [built]

For live Edison or Kosmos runs, install `.[edison]` from the checkout, set
`EDISON_PLATFORM_API_KEY`, and authorize the call with `--allow-paid-api`. Set an explicit
observed-USD threshold (`--max-usd`) and a wall-time limit in seconds (`--max-wall-s`).
This paid probe uses a fixture from the checkout and requests a stop when the first child appears:

```bash
kestrel run-agent --artifact tests/fixtures/kosmos_probe/artifact.json --agent kosmos \
  --allow-paid-api --max-usd 5 --max-wall-s 240 --cancel-when-child
```

When limits are omitted, suite runs can set `agent.kwargs.usd_cap` and `timeout_s`, and the
adapters read `KESTREL_AUT_MAX_USD` and `KESTREL_AUT_MAX_WALL_S` as fallbacks. The default USD
threshold is $5. These limits apply to the AUT, separate from the builder's `BuilderBudget`.

When the cap trips, Kestrel requests `cancel_task` for known trajectory IDs and skips
remaining local tasks (`not_run`). For an Aries session, Kestrel uses chat interrupt because
session IDs are not trajectory IDs.
Kosmos trips the cap on the **unique-by-`execution_id` sum** of this Aries session plus
**this-project** child `executions[].cost_usd` (many small children together). It does **not**
use `subagent_*` or sibling sessions that share a persona tree. That is still **not an invoice
hard stop**: polling cannot abort an in-flight token stream, and usage often stays **zero
until the job finishes**. Pair `--max-usd` with `--max-wall-s`, optionally
`--stop-if-usage-unposted`, and for a small probe `--cancel-when-child` / `--max-children`.

### Usage records [built, offline tests]

- Schema `kestrel.child_span/v1`: AUT-emitted child `execution_id` labels (`role` may be
  `unknown`; optional `unit_id` / `outcome` / times / scalar `attrs`). Joined to usage
  unique-by-`execution_id` (`join_spans_to_usage` → `kestrel.span_coverage/v1`). Allowed
  roles are on `AgentSpec.span_vocab`, not pipeline-specific stage names in Kestrel core. `SpanLog`
  appends JSONL (`spans.jsonl`); `complete_log` copies it and writes **counts** on the
  manifest (`n_spans`, role histogram, coverage USD). No query/claim text.
- Schema `kestrel.usage_snapshot/v1`: identifiers, provider/model, optional token fields
  (input, output, total, cached, reasoning), optional cost (amount, currency, kind,
  attribution scope), wall-clock start/end/elapsed, usage source, completeness,
  `includes_children`, `child_overlap`, `missing_fields`, per-model breakdowns.
- Unknown values are `null`. They are never stored as zero. Cached/reasoning tokens are
  recorded only when supplied separately and are not added into `total`.
- Parent and child/subagent counters are stored separately. They are added only when
  `child_overlap=disjoint` is explicit.
- Cost kinds `provider_observed`, `estimate`, and `invoice` stay distinct.
- Source `synthetic_fixture` is maintainer-written demo counts with cost kind `estimate`. It is not a provider observation. The review graph shows that USD estimate on the same cost column as provider-reported cost; estimates from other sources stay off that column.
- `AgentRunResult` (no schema bump of `kestrel.bench_run/v3`) gained optional `usage`,
  `usage_events`, `status` (`complete` / `incomplete` / `error`), and `incomplete_reason`.
  Existing agent-run JSON without those fields still loads (`status` defaults to `complete`,
  `usage` to `null`).
- `run_artifact` always records a client wall-clock snapshot. An optional
  `UsageCollector` may attach provider counts (read-only).
- Optional `BudgetThresholds` on `run_artifact` evaluate snapshots after each task
  **sequentially**. Crossing a hard threshold sets `stop_requested` conceptually and marks
  the run `incomplete`; remaining tasks are `not_run` (not a scientific grade). An in-flight
  task can still overshoot. Confirmed `stopped` is recorded only if a caller passes
  `stop_confirmed=True` into `evaluate_budget`. The Kosmos AUT additionally POSTs
  `cancel_task` when its own USD/token/wall cap trips; that is **not** a hard preempt of
  an in-flight LLM token stream. Aries stop is ``POST /v0.1/chat/{session_id}/interrupt``
  (Crow-UI stop). Trajectory-id ``cancel_task`` is for this-project children. Session-id
  ``cancel_task`` 404s and is not used.
- Core metrics in dimension `resource_use` (`aut.wall_time_s`, `aut.input_tokens`,
  `aut.output_tokens`, `aut.token_subtotal`, `aut.cost`, `aut.run_complete`) report
  `not_applicable` / `missing_label` when data is absent. They are not aggregated with
  quality metrics unless a scientist supplies an `AggregationPolicy`.
- Markdown reports include a Resource Use section. Designer `eff.*` metrics remain
  researcher-efficiency (how the evaluation was *built*).

#### Offline test coverage

- `StaticUsageCollector` and in-process toy agents.
- `kestrel.integrations.edison_usage.EdisonUsageCollector` against a fake object that
  implements `get_job_event_usage`. The mapper was written from the locally installed
  `edison-client` 0.18.0 types (`JobEventUsageResponse`, `ExecutionUsage`, `ModelUsage`)
  and `EdisonClient.get_job_event_usage(execution_id, execution_type)`. Extra stores
  `child_execution_ids`; `subagent_*` is **not** treated as descendants.
- Watch states (observing / alert / stop_requested / stop_unconfirmed / stopped),
  polling lag as “snapshot already over threshold”, duplicate events, parent/child overlap,
  missing vs zero, estimate vs observed, serialization, and report rendering.

Ordinary Kestrel tests do not import `edison-client` and do not need Edison credentials.

### Edison as agent under test [built, offline fakes]

`kestrel.integrations.edison.EdisonAgentUnderTest` implements `AgentUnderTest`. `resolve_agent("edison", ...)` and `kestrel run-agent --agent edison` are wired. Live construction uses `EdisonClient()` (`EDISON_PLATFORM_API_KEY`, from the process env or a local `.env` loaded by the CLI). Live still requires `--allow-paid-api`. Tests pass a fake client and do not load `.env`.

Each `run()` calls `create_task` **once**, polls `get_task`, maps `answer` / `formatted_answer` into `AgentResponse`, and attaches `UsageSnapshot` through `get_job_event_usage` + the existing mapper. Parent and `subagent_*` totals stay separate. USD cap or timeout POSTs `cancel_task` once on the trajectory id, then raises `AgentIncomplete` (run `status=incomplete`); remaining local tasks are `not_run`. A terminal `fail`/`cancelled`/`truncated` is an agent error, not a silent retry.

Kosmos AUT `aut.cost` is unique-by-`execution_id` USD for **this Aries session plus
this-project children**. It does not use `subagent_*` (persona tree remainder shared
by sibling chats). Harvest `cost_usd.session_and_this_project` is that same scope;
`cost_usd.subagent` remains the raw provider remainder and is not a session metric.

`aut.*` core metrics stay visible. Opt-in `aut.quality_per_usd` (`QualityPerUsd`, example profile `src/kestrel/examples/profiles/quality_per_usd.profile.yaml`) is `quality / cost` when both exist; missing or $0 cost → `missing_label`, never $0. It is **not** a default score and is not an `AggregationPolicy` (USD is not in [0, 1]).

Kosmos uses persona, project, and `send_chat_message` rather than a `JobNames` value or a
trajectory ID. For named jobs, collect usage after `success` because in-progress usage can be
all zeros. The 0.18.0 response models require non-negative token and USD fields, so the raw
payload can show zeros even when usage has yet to post.

Live named-job (Crow / LITERATURE) notes, without platform ids:

- `get_job_event_usage(trajectory_id, trajectory)` works; trajectory id equals task id.
- Totals stay 0 until `success`, then jump. Do not treat mid-run zeros as a finished bill.
- `cost_usd` is provider-observed, not an invoice. Cached/reasoning fields are absent.
- `cancel_task` on that **trajectory** id has been observed to return `cancelled`.

#### Optional SQL usage

Install `fhkestrel[sql]` and set `KESTREL_SQL_DSN` to a PostgreSQL connection string for a
read-only database account. Export it or add it to the CLI's local `.env`; the checkout's
[`.env.example`](../.env.example) lists the variable. The CLI loads the nearest `.env` from
its working directory or a parent, and exported values take precedence. If you have only a
username and password, ask the database owner for the replica host, port, database name,
TLS settings, and any network requirements. Do not commit the connection string.

Run `kestrel runs sql-usage-check` before fetching usage. It checks that the driver loads,
the connection string parses, and the PostgreSQL session opens. It verifies recovery mode
and `transaction_read_only` inside a read-only transaction without querying `job_events`.
A successful check does not establish permission to read `job_events`.

If the database owner requires Cloud SQL Proxy, use the owner-supplied replica instance
connection name. Reuse a proxy already serving that replica or start one in a separate
terminal with `cloud-sql-proxy --address 127.0.0.1 --port PORT INSTANCE_CONNECTION_NAME`,
replacing the placeholders and choosing an unused port. Use the proxy's loopback address
and port in `KESTREL_SQL_DSN` with the database and TLS settings supplied by the owner.
A listening port confirms only the local bind; the proxy can still fail to connect upstream.

- If Kestrel reports a malformed DSN, correct the PostgreSQL URI or conninfo syntax. If
  the connection is refused, check the configured host and port and whether the listener is running.
- If the connection drops before login, inspect the proxy log entries for that attempt.
  The PostgreSQL client cannot tell whether the proxy failed to refresh a cloud credential,
  was denied Cloud SQL access, or failed to reach the upstream endpoint. If the proxy is using
  local user Application Default Credentials (ADC), you can check token acquisition from the
  same environment with `gcloud auth application-default print-access-token >/dev/null 2>&1`.
  Run `gcloud auth application-default login` yourself only if user ADC is missing or expired.
  A token does not prove Cloud SQL access; if the proxy reports an IAM denial, ask the owner
  to verify the proxy identity's access to the replica. Keep raw logs and credentials private.
- If PostgreSQL rejects login, check the database account and access rules. A query failure
  after login is a separate issue; verify that the read-only account can query `job_events`
  on the replica if the usage fetch fails after the preflight succeeds.

The usage query filters by execution ID, execution type, and `LLM_USAGE`. Each transaction
is read-only with a 45-second statement timeout. The readout marks results partial if
more than 10,000 matching events exist.

Run `kestrel runs sql-usage EXECUTION_UUID --execution-type session` for a JSON readout;
`trajectory` is the default type. Repeat `--child-id TRAJECTORY_UUID` to include known
trajectories with their models, token counts, ACU, USD, and first and last event timestamps.
The CLI reports these executions separately and leaves `child_overlap` unknown because
no exact parent-child key has been verified.

The readout separates ACU and USD and counts null input, output, ACU, and USD values.
Totals with some known values are posted subtotals; all-null or empty counters stay null.
Average tokens per minute uses the span from the first event start to the last event end;
peak TPM assigns each event's tokens to its UTC start minute. Cost and latency are per
`LLM_USAGE` event, because a one-to-one mapping to LLM calls has not been verified.
Model share is the fraction of total input plus output tokens. A rate is null when its
required data is missing or the denominator is zero.

For live Edison or Kosmos AUT runs, set `agent.kwargs.sql_usage: true` (or pass
`sql_usage=True` to the AUT constructor). SQL polls the same execution at the existing AUT
poll interval. The API remains primary; when it is available, `extra.sql_usage` holds the
SQL snapshot and its comparison of requested-execution input tokens, output tokens, and USD.
USD uses an absolute tolerance of $0.000001; missing or truncated measurements do not
produce a divergence flag. Differences may reflect scope or posting lag, not billing errors.
SQL USD above the configured cap independently requests the existing soft stop; it is never
added to API USD. SQL reads are synchronous, so a slow replica can delay the next watchdog
check; query errors leave the API watchdog running. SQL posting lag, SESSION coverage, and
ledger/provider-cost reconciliation have not been verified on the replica.

#### Aries / heron usage shape [built]

Read-only GETs against Aries chat sessions with heron children (no ids in this document):

| Call | Result |
|---|---|
| `get_session` | Project-scoped row; `job_name=job-futurehouse-data-analysis-aries`. Session id is not a trajectory id. |
| `get_job_event_usage(session, SESSION)` | Parent = that Aries session; `subagent_*` = other trajectories in the usage tree; `executions[]` lists those rows. Sibling sessions can share the same heron set. |
| `get_job_event_usage(session, TRAJECTORY)` | **404** |
| `get_job_event_usage(heron child, TRAJECTORY)` | Unprefixed totals = **that child**. `subagent_*` = the rest of the tree, **not** descendants. |
| `get_task(child, history=False, verbose=True)` | `job_name=…-heron`, `project_id` present, **no `session_id`**. `task_summary` may be set; `answer` / `formatted_answer` often empty. `agent_state` is a step list. |
| `get_conversation` | String content. Assistant rows may have empty content plus `tool_calls`. |

Unique cost is union-by-`execution_id`. The mapper does **not** add parent+`subagent_*`.
`AgentResponse.answer` ← `formatted_answer` / `answer` / `task_summary`. Optional `trace` is a
thin index (ids, lengths, paths), not full `agent_state`.

### Kosmos / Aries chat AUT [built, offline fakes]

`kestrel.integrations.kosmos.KosmosAgentUnderTest` (`kind: kosmos` / `--agent kosmos`) is the
**chat/persona** path: POST `/v0.1/personas` if needed, `create_project`, one
`send_chat_message` (no silent resend of the scientific prompt; SDK connection retries still exist).
Kestrel reuses the persona named `kestrel-kosmos-watchdog` (or `KESTREL_KOSMOS_PERSONA_ID`) but
creates a project for each run by default. Immediately after dispatch returns the session ID,
`run-agent` atomically writes `monitor.json` in the complete-log directory and prints the exact
session ID, project ID, and state path. This receipt records the launch time, destination, and
watchdog limits before polling and starts with unknown posted USD. The AUT passes a sandbox
`ttl_seconds` on each turn (14400 seconds by default), independently of the turn timeout.

The watchdog polls SESSION usage, conversation, and project tasks until its wall limit
(720 seconds by default), a budget threshold, or a configured child stop. For a
`send_message` tool call with `channel=app` and `wait=true`, it prints a short `display_text`
excerpt and sends one same-session proceed line. At watchdog exit it requests an interrupt for
the exact Aries session, cancels known project children, and records the outcome before waiting
briefly for usage to post and harvesting. The result remains incomplete; a partial answer is
retained for inspection without a grade. SIGINT and SIGTERM also request interruption and attempt
harvest. SIGKILL or a machine failure can leave the provider turn running, and a failure before
Edison returns a session ID leaves no launch receipt.

Reattach to the printed state path after the submitter exits, or use explicit IDs and a log
destination. Kestrel does not select a session from the newest harvest. The monitor uses the
saved caps unless overridden and writes back to the same state file. Its wall limit is measured
from the first monitor invocation and persists across restarts. If that limit has already elapsed,
reattachment makes no provider calls unless you supply a larger total `--max-wall-s`.
The deadline requires a POSIX main thread with an unused `ITIMER_REAL` timer. Live access requires
`.[edison]`, `EDISON_PLATFORM_API_KEY`, and `--allow-paid-api`. With explicit IDs, supply both limits.

```bash
kestrel kosmos monitor --state /exact/path/to/monitor.json --allow-paid-api

kestrel kosmos monitor --session-id SESSION --project-id PROJECT \
  --complete-log-dir data/kosmos_logs/reattached --max-usd 5 --max-wall-s 240 \
  --allow-paid-api
```

Monitor polls usage, conversation, project sandbox claim, and project-scoped `get_tasks`.
`--max-wall-s` bounds polling, harvest, and posted-USD stop requests. The monitor saves the
observations it has when the deadline expires and records `deadline_phase` and `harvest_partial`.
An interrupted harvest leaves the files collected so far at the destination and is not published
by the CLI. Final state writes and local catalog publication may take additional time. A posted
USD cap crossing can request a provider stop; a local wall timeout does not send one or establish
that the provider stopped. The requested Aries `cost_usd` plus unique usage rows for children returned by
`get_tasks(project_id=...)` is a **lower bound**; `subagent_*` and sibling, foreign, and
unlinked executions do not count. **Kestrel cannot guarantee a hard USD ceiling** without
incremental provider usage or provider-enforced request budgets.

The API provides no reliable Aries terminal status. A stable conversation, an empty child list,
local process exit, and interrupt HTTP 200 do not establish completion or confirm a stop. A
sandbox claim is project-backed, so it does not establish activity for the requested session.
The interrupt responses `no_session` and `already_finished` report no active turn at the time
of observation; they do not say why or when it ended. The state records `stop_requested`
separately from `stop_confirmed` and does not automatically retry an ambiguous interrupt.

On cap or timeout the AUT POSTs **`/v0.1/chat/{session_id}/interrupt`** (Crow-UI Stop) then SDK **`cancel_task`** (`POST /v0.1/trajectories/{id}/cancel`)
once for known in-flight child trajectories. Session-id `cancel_task` 404s and is not used. Local remaining Kestrel tasks are
`not_run`. Polling **cannot** abort an in-flight
token stream. **Chat interrupt** is the UI stop (SIGINT to the sandbox kernel and cancel the running agent turn). **Trajectory-id** cancel has been observed (`status_after=cancelled` on a
heron in the same project). `send_message` (`channel=app`) does not create a trajectory; the visible plan text is
`display_text` on that tool call, not `AgentResponse.answer`. Harvest skips
`executions[]` rows whose `project_id` is not this chat’s project.

`run_artifact` always records wall clock, maps usage via `EdisonUsageCollector` semantics
(unsummed parent vs `subagent_*`; `subagent_*` is the tree remainder, not descendants), and
calls `complete_log` when the AUT implements it. Kosmos writes a **raw GET dump** under
gitignored `data/kosmos_logs/` (override with `KESTREL_KOSMOS_LOG_DIR`). Default id is
`{case_id}/{utc}` when the artifact has a `case_id`, else a 12-char hex id. Override with
`--run-id`, `--complete-log-dir`, or artifact `extra.complete_log_id` (format fields from
`case_id`, `family`, `utc`, and task `reference` scalars). Prefer the template layout.
Keep a complete-log tree when it is a scored suite run or a documented adapter observation.
Probe-only dumps can be deleted.

| File | Source |
|---|---|
| `session.json` | `get_session` |
| `project.json` | `get_project` if the client has it; else raw GET `/v0.1/projects/{id}` (edison-client 0.18.0 has async `aget_project` only) |
| `usage_session.json` | `get_job_event_usage(session, SESSION)` including `executions[]`, **after** posted usage (or timeout/cancel) |
| `monitor.json` | Kestrel writes the dispatch receipt and updates watchdog observations atomically. |
| `conversation.json` | Kestrel follows Edison conversation pagination, including continuation cursors, and writes messages in chronological order, deduplicated by `message_id` where present. |
| `sandbox_claim.json` | `get_chat_sandbox_claim` if the client implements it |
| `project_tasks.json` | paginated `get_tasks(project_id=...)` (this project only, not org-wide) |
| `discoveries.json` | `list_discoveries_for_project` if implemented |
| `trajectories/<id>.json` | `get_task(id, history=False, verbose=True)` for `executions[]` ∪ project task ids; session-as-trajectory 404 recorded |
| `trajectories/<id>.history.json` | optional sampled `history=True` (off by default; never every child on a large tree) |
| `files/<id>.json` | provenance `list_files` / raw GET (`include_entry_data=false` if it works) |
| `files/project_search.json` | `search_data_storage` `project_id` EQUALS (`equals`), **index only** (content keys stripped) |
| `files/project_entries/<id>.json` | `get_data_storage_entry` bodies (gitignored, separate from the index) |
| `spans.jsonl` | AUT-emitted `kestrel.child_span/v1` records (ids, roles, optional unit_id/outcome/times/scalar attrs). Not inferred from GETs. |
| `manifest.json` | **redacted index only**: ids, status codes, counts, USD, tool-name histogram, file-name prefixes, byte sizes, relative paths, cancel attempt records, child-span coverage counts |

Complete log is **those files**, not `AgentResponse.answer` and not a grader score. Metadata
holds `kosmos_log_dir`, session/project/persona ids, child ids, `n_executions` — not full
`agent_state`. Thin `AgentResponse.trace` repeats that index. A 403/404 on a child is an
`errors[]` row in the manifest; no invented trace.

The Kosmos watchdog checks the scoped USD total once because `child_cost` is already included in
that total. A stop requests chat interrupt and child cancellation and skips remaining local tasks;
provider work can continue after a stop request.

### Planned or unsupported watchdog behavior

| Behavior | Status |
|---|---|
| Read-only collect + client wall clock | [built] |
| Soft threshold → `alert` / `stop_requested`; skip remaining local tasks | [built, local runner only] |
| Hard cap that preempts an in-flight LLM call | **unsupported** (honest overshoot; cancel cannot abort a token stream) |
| Edison/Kosmos job cancellation | **[built]**: Aries `POST /v0.1/chat/{session_id}/interrupt`; trajectory-id `cancel_task` for children; session-id `cancel_task` **404** unused |
| Wait for scoped usage to post, then harvest | **[built]** (the wait is bounded; raw usage can still contain zeros) |
| `get_tasks(project_id)` ∪ `executions[]`; last-state `get_task` | **[built]** (this project only) |
| Project `search_data_storage` + entry bodies | **[built]** (index vs gitignored bodies) |
| Sampled `history=True` (max N / p90 USD) | **[built]** (off by default; not every child) |
| Confirmed Aries provider-side stop | **unsupported** (no reliable session terminal status) |
| Automatic resubmit after an ambiguous API outcome | **unsupported** (would risk duplicate charges) |
| Real-time subagent accounting | **lagging**: zeros until `success` on named jobs that have not spawned children |
| Recover monitor after the local submitter exits | **[built]** (`kestrel kosmos monitor`; posted USD lower bound; no Aries terminal status) |
| Resume a Kosmos pipeline stage or freeze a detached harvest | **[built, offline tests]** (`run-stage --resume-state` or `run-stage --finalize`; see [Recover a Kosmos pipeline stage](pipelines.md#recover-a-kosmos-pipeline-stage)) |
| Hard USD ceiling / invoice stop | **unsupported** (needs incremental provider usage or per-request budgets) |
| Kosmos chat submit + raw complete log on disk | **[built]** (`data/kosmos_logs/`; gitignored) |
| `AgentResponse.trace` full `agent_state` / stuffing trajectories into `answer` | **[planned]** / **unsupported** (thin index **[built]** on Kosmos) |
| Invoice equality / org-wide Kosmos listing | **unsupported** |
| Other AUTs implementing `complete_log` | **[planned]** (generic hook exists) |
| Child-span envelope + unique-id join + `spans.jsonl` | **[built]** (offline fakes; Kosmos `emit_span` / auto-`unknown` on this-project child ids) |
| Live stage-level span instrumentation and scientific grading of file outputs | **[planned]** |
| Live promote from `data/kosmos_logs/` into the next task attachments | **[planned]** (offline freeze/promote is **[built, toy]**) |
| Run a pipeline package stage from the CLI (`kestrel pipeline run-stage`, `kestrel pipeline run`) | **[built, offline tests]** (agent and deterministic Python stages with handoff freeze and dev-branch Kosmos provenance; live Kosmos execution not yet verified; see [pipelines](pipelines.md#kosmos-stage-tasks)) |
| Trace diagnostics (repeated searches, retry loops, duplicate ownership, growing context) | **[planned]** as `AgentResponse.trace`. Heron `get_task(history=True, verbose=True)` **does** return `agent_state` step lists on this account; Kestrel stores **length + ids only** on `AgentResponse` and the **full JSON** under `data/kosmos_logs/`. Application ZIP artifacts are not a trace source. |
| Claim-text matching vs an expert-reviewed archive | **not implemented** (structural `FileJsonScore` / `extra.score_fn` is the current path; `citation_verified` is a pipeline flag) |
| Resource use per independently validated claim | **[planned]** once a quality denominator exists |
| Live Kosmos on a consuming suite | gated by `--allow-paid-api` and a named USD/wall cap |

### Spliced stages [built, toy]

Use this when a working pipeline is too expensive: freeze stage *k* files, attach them to
the next task, and accept a candidate only if quality stays within ε of a **reference arm**
and resource is strictly better. The reference is a working run, not scientific gold.
See [Compare instruction variants](pipelines.md#compare-instruction-variants) for how to
compile and grade a candidate while keeping the grader and inputs fixed.
The consuming project designates its working reference. To measure repeatability,
register the same-configuration attempts and comparison before spending. `--repeats N`
and repeatable `--artifact` run sequentially. Without a scientific project and experiment,
`run-agent` uses `results/batches/`. Its working harvests go in `harvests/` unless
`--complete-log-dir` is set. `--out-dir` writes a second
copy of the per-replicate `AgentRunResult` JSON and `batch.json`
(`kestrel.batch_run/v1`): mean, sample stdev, min, max, and range for `file.json_score`,
grader mean score, cost, token subtotal, and wall time, plus whether pass/fail agrees.
Set `extra.score_fn` (or the first task's `grader.params.score_fn`) to a trusted `module:attr`
callable. If the callable exposes `preflight(reference_path, meta)`, `run-agent` resolves the
configured `reference_path` and runs the check before dispatching any artifact in the batch.
The metadata includes scalar artifact `extra`, grader parameters, and task reference fields.
Raise `ValueError` from the check for invalid bindings. `batch.json` records `file_json_status`;
`missing_label` and `error` have null scores and pass decisions, unlike a computed failing grade.

Published Kosmos evaluations point `kosmos_log_dir` and local `handoff_path` at the published
capture. To replay with the public Python API, load the pinned `EvaluationArtifact` and saved
`AgentRunResult`, then call `kestrel.metrics.file_json.score_files(artifact, result)` with the
scorer and reference inputs available. Pass `path_bases` if a reference path is relative to the
original artifact directory rather than the current working directory. For legacy batch records
with stale staging paths, pass `complete_log_dir=Path(item.complete_log)` to use the configured
`handoff_file` in the archive. This does not supply missing reference bindings or change the original
batch score.

Report resource statistics with their coverage. `--max-usd` and `--max-wall-s`
apply to each session as watchdog thresholds.
`--max-batch-usd` caps the sum of observed provider USD for the command; remaining
replicates are skipped (`skipped_*` rows). Default `--stop-on-incomplete` skips the rest
after a timeout or per-run cap trip. Unknown cost is not treated as under the batch cap.
Spread describes observed outcomes under the recorded configuration. It does not attribute
variation to a prompt or attachment. `{replicate}` is a complete-log id field (default
`r01`). Variant detection (`detected` / `missed` / …) is a different question and is not
overloaded here.

```bash
kestrel schema handoff
kestrel schema stage-graph
kestrel schema non-inferiority
kestrel stages promote --log-dir DIR --graph stages.yaml --stage stage_a \
  --artifact stage_b.json --out stage_b.promoted.json --freeze-dir data/handoff_freeze
kestrel stages decide --reference ref.json --candidate cand.json --epsilon 0.05
```

`--epsilon` is required on `decide`. A stage graph with a non-empty `stages` list must set
`epsilon` in YAML (no silent 0). `resource` defaults to `cost` and `elapsed_seconds`; both
that are requested must be present and strictly lower, or the outcome is `no_data` /
`rejected_resource`. Null `AgentRunResult.usage` is `no_data`, never cheaper. Parent
`cost.amount` is used as recorded; parent and `subagent_*` stay unsummed.

Suite YAML may set `stage_graph: stages.yaml` and optional `epsilon`. Omitting `stage_graph`
means no stages, so existing benches stay valid. Frozen bodies belong under gitignored
`data/` (`freeze_dir`, default `data/handoff_freeze`). Do not git-add them.

**[built, offline]:** `prepare_log_for_promote` uses the configured filename to find
manifest candidates in a complete log, including `files/project_entries`. It writes
`handoff.json` only when one distinct candidate has an empty `pending` list and all
required file checksums match. It also checks the expected stage and any declared
session ID when the caller supplies those expectations. **[planned]:** wiring
that helper into `kestrel stages promote` against a live `data/kosmos_logs/` directory; a
biology margin other than this structural ε; multi-trait split as a suite field; Alex ZIP
claim grading; a Pareto front. Do not multiply quality by 1/`aut.cost` unless a scientist
`AggregationPolicy` exists (none does for this slice).

#### Grouped unattended acquisition [built, offline-tested]

Pass `--project`, `--experiment`, and optionally `--experiment-run` to place a new
`run-agent` acquisition in `results/projects/<project>/experiments/<experiment>/runs/<run-id>/`.
Use `--experiment` for the study and registration revision. Omit `--experiment-run` to use
an acquisition ID in compact UTC, such as `20261201T000743Z`. If that ID already exists under
the experiment, Kestrel adds `-02`, `-03`, and so on. Explicit IDs are plain slugs and cannot
be reused. `run-agent` prints the reserved directory as `acquisition=`. Provider persona,
project, and session IDs stay in the captures. The run directory contains
`batch.json`, input snapshots in `inputs/`, and per-attempt results and captures in `attempts/`.
The catalog reads both grouped and legacy records. A caller can pass a registration JSON
object with `--experiment-registration`; Kestrel keeps its original bytes as
`registration.json` at the experiment level and rejects a different registration for that ID.

For a one-task unattended stage with `extra.handoff_file` and `extra.freeze_files`, add
`--require-handoff`. Kosmos checks that the source and companions are present and validates
stage and session identity where supplied, empty `pending`, and companion checksums before
counting a success. When an acknowledged app gate appears without a valid handoff, Kestrel
can send one same-session continuation. A second distinct acknowledged gate without a
valid handoff is incomplete. The session wall watchdog measures the live session through
handoff detection; reported `elapsed_seconds` also includes setup and log collection. A
validated handoff establishes the stage output, not provider termination or scientific
agreement.

With `--require-handoff`, `--repeats N` targets *N validated handoffs per case* and
`--max-replacement-attempts M` (default zero) permits at most *M extra launches per case*.
Use replacements only if the experiment registration allows them. Kestrel can replace an
observed handoff failure, such as a second acknowledged app gate; it stops on an ambiguous
dispatch, a watchdog stop, an unposted cost under the batch threshold, or exhaustion of the
replacement allowance. Paid acquisition requires explicit positive session USD, session wall,
and batch USD thresholds. The thresholds remain watchdog limits, not billing guarantees.
`batch.json` retains failed and skipped attempts and the command exits unsuccessfully if the
handoff target is unmet. Report yield over all attempts separately from agreement among
validated handoffs. `launch.json` records the outcome of persona and project creation, named
attachment uploads, and chat dispatch without storing the request body. With
`--continue-on-setup-timeout`, a timed-out setup step before any dispatch consumes its planned
attempt slot, but the batch may continue. A dispatch timeout with unknown disposition still stops
the batch; Kestrel does not resend it.

#### Acquisition retention [built, offline-tested]

Grouped runs write `acquisition_state: running` while collecting attempts. When the command
finalizes, it marks the acquisition `published` if every case meets its completion target
and the batch did not stop for unposted cost. Other finalized acquisitions are `diagnostic`.
Scientific scores do not determine this state. Published acquisitions retain all indexed attempts,
including failed attempts and replacements. Older batches without `acquisition_state`, or
acquisitions with an unreadable index, are `unclassified` and require manual review.

```bash
kestrel runs acquisitions
kestrel runs acquisitions --all
kestrel runs prune results/projects/PROJECT/experiments/STUDY/runs/ACQUISITION
kestrel runs prune results/projects/PROJECT/experiments/STUDY/runs/ACQUISITION \
  --approve APPROVAL_SHA256
```

The catalog shows published datasets by default. The first `prune` command prints the
exact directory, indexed spend, attempts without posted cost, and references found in local
`manifest.json`, `batch.json`, and `registration.json` records. Review external dependencies
separately. The `--approve` command recomputes the plan and removes only the named diagnostic
acquisition when the digest matches and no dependent or unreadable records block cleanup.
Kestrel never prunes a published acquisition or one without a finalized diagnostic state.

#### Offline handoff repeatability [built]

Repeatability compares fresh sessions under the same registered configuration. Reproducibility
checks that replaying the analysis from pinned inputs regenerates the same data and figures.
Install `.[reports]` to render the figures. From the batch's original working directory, run:

```bash
RUN=results/projects/PROJECT/experiments/EXPERIMENT/runs/RUN_ID
kestrel repeatability-report "$RUN/batch.json" analysis.json first
kestrel repeatability-report "$RUN/batch.json" analysis.json replay \
  --replay "$RUN/analysis/repeatability/first/manifest.json"
```

`analysis.json` registers `title`, `method`, `limits`, `source_name`, `names` (the source
plus required companion filenames), and `cases` keyed by `case_id` (or `artifact_id` if
`case_id` is unset). Each case has `label`, `stage_id`, and optionally `attachments`, a list
of named attachment bodies whose hashes are compared separately. Register the `metrics`
map from stable metric keys to display labels and a trusted `comparator` in the form
`python:<module>:<factory>`. The factory accepts `settings` and returns a comparator with
`observe(source, case) -> Observation | None` and `compare(left, right) -> dict`.
`Observation` contains named string sets and optional JSON-ready `details`. `None` from
`observe` means the handoff was not usable by the comparator. Each registered metric returns
`true` for agreement, `false` for difference, or `null` for an unscored pair. Record
`comparator_version`, `alias_map_version` when applicable, and `pins` for any additional
comparator code or data dependencies, relative to the registration file.

Each analysis reserves a new `analysis/repeatability/<analysis-id>/` under the batch directory.
It reads handoff candidates through the freeze validator without modifying logs or promoting
files. `runs.json` retains execution and handoff status separately. `pairs.json` lists all
within-case pairs; `summary.json` gives scoring denominators and `frequencies.json` gives the
bar data. `report.md` links to the same tables and SVG figures. Each SVG has a same-named
150 DPI PNG for sharing. All-pairs counts are descriptive because pairs share attempts. For
metrics backed by identically named observation sets, set `overlap_figures` to `true` to show
distinct set sizes, shared and run-only counts,
Jaccard (shared divided by union), and recurrence. The report links a complete term-by-attempt
HTML table. A case can register `display_pairs` as attempt-number pairs to select the main
comparisons, while `set-overlap.json` keeps all pairs. Set `expected_upload_sha256` on a case to
flag observed input hashes that differ from registered hashes. Unavailable sets are unscored.
Review term and detail exports for disclosure before sharing. The manifest pins source paths and
hashes, settings, and rendering versions. Use
`--records-root` to resolve relative paths in `batch.json` if invoking from a different
directory. Replay requires the pinned paths and rendering environment and verifies artifact
hashes in a new directory. The study owner registers materiality rules and any inferential
design separately; the report does not infer downstream equivalence.

#### Synthetic evidence-extraction check

A synthetic test freezes `evidence.json` as a stage handoff, verifies its SHA-256 digest,
and applies `file.json_score` against a fixture reference. The [Python quickstart](#run-an-agent)
shows a separate synthetic workflow: it constructs and validates an evaluation, runs a toy
Python agent, and measures a planted defect and a no-op control.

The fixture scorer requires an exact match of the parsed `source_id`, `trait`, and verbatim
`evidence_quote` fields, with no missing or extra fields. The clean control scores `1`.
Replacing only the quote with an irrelevant sentence from the same passage scores `0`.
Changing only JSON whitespace and field order leaves the score at `1`. These checks measure
fixture fault detection and formatting invariance; they do not measure real extraction
quality, resource use, downstream behavior, or access isolation for an untrusted process.

#### Compare a stage with an existing coding agent

Run the CLI from the consuming project's development workspace or give an existing coding agent
access to that workspace and the `kestrel` CLI. Point the agent to the evaluation artifacts,
stage instructions, and registered comparison rule. Start with saved handoffs to verify what the
grader measures. Pin one proposed edit in a separate package copy and have the scientist review
the diff, scope, and budget before execution.

Use the [package workflow](pipelines.md#compare-instruction-variants) to pin the edit and inputs.
Grade both arms on the same inputs and retain metrics, usage, and failures. Keep confirmation
cases in a separate reviewer-controlled workspace. The scientist reviews the paired results and
checks downstream outputs before promotion. For live Kosmos runs, install `.[edison]` and follow
the [usage cap instructions](#aut-cost-cap-for-scientists-built).

#### Offline prompt improvement with GEPA

From a Kestrel checkout, run the synthetic comparison with GEPA 0.1.4 and a scripted
reflector. It makes no model calls. Choose a new output path:

```bash
python -m pip install -e '.[gepa]'
out=$(mktemp -d)/comparison
python -m examples.dto_offline_pilot.improvement --out-dir "$out"
```

Open `$out/report.md` for the arm-by-arm checks and `$out/report.json` for source, trait,
quote, and field checks, usage records, input checksums, and links to frozen handoffs. GEPA's
candidate history is in `$out/gepa.json`. The fixture records local elapsed time; provider cost
and tokens are unavailable. The second case runs after selection against the pinned candidate;
it is public, so it tests the confirmation path rather than blind scientific confirmation.

For a real stage, copy the baseline package and pin the prompt edit in a separate directory.
Keep the same stage inputs, grader, and resource limits across arms. Register minimums and
reviewed failure messages before search. In Python, call `kestrel.integrations.gepa.optimize_text`
with a mapping of **development-only** case IDs to trusted `(candidate_text, case_id) ->
Iterable[MetricResult]` callbacks. Have each callback invoke the existing harness, persist its
run and all metrics, and return explicit missing/error statuses when a check cannot be scored.
The adapter releases only declared metric values and statuses and reviewed correction strings.
The caller supplies the reflection callable and positive limits on evaluation and reflection
calls. An evaluator exception stops search; use explicit metric statuses for expected missing
or failed outcomes. A live callable additionally needs authorization, provider and executor
budgets, and timeouts.

Use a separate reviewer-controlled workspace for confirmation. Do not mount reserved cases,
answer keys, or unrestricted credentials in the optimizer or candidate runner. Test both actors'
access before confirmation, and audit logs and feedback for disclosures. Freeze and compare the
candidate with the same baseline on reserved cases and check the downstream output. Treat a
ranking as a proposal for review; approve promotion separately under the registered rule.

### Plot historical execution costs

Install the `reports` extra and prepare a UTF-8 `assignments.csv` with the columns
`case,step,execution_id`. List one execution ID per row when the study records link it to
that step. Include a row with a blank ID for any step with no links. Rows establish the
figure order. Pass a directory of saved usage JSON responses, each with an `executions`
array containing `execution_id` and `cost_usd` fields.

```bash
kestrel cost-report assignments.csv saved-usage/ cost-report/
```

The command runs offline and writes `costs.csv`, `costs.svg`, `costs.png` (150 DPI),
`report.md` with the figure caption, and `manifest.json` to a new directory. The manifest
records input and output checksums. The figure
shows the sum of provider-observed USD for priced IDs and the priced-to-linked count. That count describes
coverage of the supplied IDs, not coverage of the entire run. A step with no priced IDs has
no cost value. A recorded zero is shown separately. Repeated IDs in one step count once;
IDs linked to multiple case–step pairs are excluded from every subtotal and counted as
shared. Missing and conflicting amounts are also excluded and counted separately.
The report does not infer step attribution, sum parent rollups, or measure billed spend.

### Write a multi-view study report

Use `kestrel.reports.study.Study` when related views share analytical tables. Choose an empty
study directory and a fixed title. Give each analytical revision a new ID and declare stable
view names, observation units, and eligibility or selection rules. Supply the hashes of the
sources the analysis actually reads, including relevant code and registration files. The
builder writes only analysis outputs; `analysis.json` records settings, rules, and the SHA-256
of every source and derived file.

```python
from collections import Counter
from csv import writer
from pathlib import Path

from kestrel.reports.study import Study, digest

study = Study(Path("results/synthetic-study"), "Synthetic measurements")
source = Path("observed-item-ids.txt")  # One item ID per observation.


def derive(out):
    ids = source.read_text(encoding="utf-8").splitlines()
    counts = Counter(item for item in ids if item)
    with (out / "items.csv").open("w", encoding="utf-8", newline="") as stream:
        table = writer(stream)
        table.writerow(["item", "count"])
        table.writerows(sorted(counts.items()))


study.write_analysis(
    "counts-v1",
    sources={source: digest(source)},
    settings={"weighting": "count each recorded observation once"},
    views={"counts": ("Item.", "Include items with at least one recorded observation.")},
    build=derive,
)
```

In a separate presentation step, pass `(analysis_revision, relative_filename)` references to
`write_view`. The renderer receives those verified paths and an output directory. When rendering
with Matplotlib, use `kestrel.reports.figures` (`publication_style`, `figure_size`, `save_figure`,
and `renderer_versions`) to apply the shared publication style, choose standard physical widths
(`3.5 in` single-column or `7.2 in` double-column layout roles such as `wide`, `two_panel`,
`stacked`, `grid_2x2`, `bars`, and `tall_grid`), and write deterministic paired SVG and PNG files
without importing internal helpers:

```python
from matplotlib.figure import Figure

from kestrel.reports.figures import figure_size, publication_style, renderer_versions, save_figure

ref = ("counts-v1", "items.csv")


def draw_counts(table_path, out):
    with publication_style(rc={"svg.hashsalt": "counts-v1"}):
        fig = Figure(figsize=figure_size("bars", rows=2), layout="constrained")
        ax = fig.subplots()
        ax.barh([0, 1], [2, 1])
        ax.set(yticks=[0, 1], yticklabels=["a", "b"], xlabel="Recorded observations")
        save_figure(fig, out / "counts")


study.write_view(
    "counts", "v1", analysis="counts-v1", tables=[ref],
    renderer=renderer_versions(),
    figures={"counts": "Each bar shows a recorded item count."},
    render=lambda tables, out: draw_counts(tables[ref], out),
)
```

For a complete runnable offline walkthrough covering analysis, raw-input removal, paired figure
rendering, captions, `report.md`, `presentation.json`, `read_view`, and a presentation-only `v2`
revision, run:

```bash
python examples/study_report_example.py /tmp/synthetic-study
```

The root `report.md` indexes all published views and revisions. Each revision links its analysis,
source tables, captions, and both formats of each figure. `presentation.json` records the renderer
identity, hashes of the tables and analytical manifests it references, structured per-figure
`captions` and `figure_files`, and hashes of all outputs; read it with `study.read_view(name, revision)`.
Every declared figure requires a non-blank caption and both `.svg` and `.png` outputs. A
measurement-only view can use an empty `figures` mapping and must supply non-blank `notes`.
Keep explanations in captions, with axis labels, legends, and necessary panel identifiers in figures.

For a presentation-only change, use a new view revision with the same analytical references. The
source records do not need to be available. For a new metric, write a new analytical revision that
can reuse an existing verified table via `study.table(analysis_revision, relative_filename)`. A
change to input bytes, eligibility, or weighting requires a new analytical revision. Existing
revisions are never replaced, and multiple views can link the same table without making copies.
Use one writer at a time and trusted builder and renderer callbacks. `Study` itself does not require
Matplotlib, execute a replay, or change the `cost-report` and `repeatability-report` CLI formats.

### Child spans [built, offline fakes]

Spans are **AUT telemetry**, emitted at dispatch (`SpanLog.append` / `KosmosAgentUnderTest.emit_span`).
Stage labels come from `AgentSpec.span_vocab` and AUT emit. `kosmos_logs` is a raw GET dump.
Fellows: declare roles on `AgentSpec.span_vocab`; implement emit in the thing that launches
children. Role is not recovered from Heron query text.

Join rules: unique by `execution_id`; USD from usage rows only; unlabeled children stay
`unknown` and are not dropped; parent session row is not a child unless explicitly emitted;
`subagent_*` is ignored (sibling sessions overlap). Unknown role is valid. Missing span ≠ $0.
Missing usage is `null`, never zero. Empty spans with known child USD → `coverage_usd = 0`.

Paid Kosmos still defaults to **$5** until the suite sets `usd_cap`. There is **no**
library path that means unlimited. A larger cap is suite `usd_cap` plus wall plus cancel;
it is not a billing kill-switch.

Python-only submitter **[built, fakes]**: attachments (`store_file_content` +
`data_storage_ids`, paths stripped from the chat prompt), child `execution_id`s labeled
`role=unknown` when they appear, optional `attrs.agent`, unique USD cap, `--max-children`.
Named `extract`/`verify`/`deep_dive` still need a structured `send_message.role` **or** a
`kestrel_spans.jsonl` ledger (first-prompt hint plus optional `--span-addendum` same-session
line; harvest ingest **[built]**). Role is not recovered from Heron query text. The CLI probe
artifact is `tests/fixtures/kosmos_probe/artifact.json` (`review=None`) with `probe.json`
(`{"probe": true}`). The $5 paid default is a safety cap.

### Schema versioning

No `kestrel.bench_run` version bump: usage hangs off `AgentRunResult` with defaults, and
`aut.*` metrics appear in the existing metrics map. `kestrel.usage_snapshot/v1` is its own
document schema (`kestrel schema usage`). Child spans are `kestrel schema child-span`.
Handoffs are `kestrel schema handoff`; stage graphs are `kestrel schema stage-graph`.

## Review results

`kestrel bench run --split dev` and `--split heldout` apply the split to both cases and
approved variants. The selected variant definitions are recorded in `run.json` under
`suite.variants`; per-case detections are recorded separately. Split-specific runs do not copy the raw variant approval file and log,
which may also describe out-of-split variants. To retain those files for a study, use
`--split all` on a suite containing only materials authorized for that run. The split
flag does not hide shared manifests, pools, or files from the runner. Keep confirmation
assets in a separately permissioned workspace.

Use the [CLI or Python](#inspect-local-runs-and-usage) to inspect grades and resource use.
Use [expert review](#expert-review-and-trace-annotation) for rubric scores and trace comments,
or the optional HTTP API to read the same local records from another client.

### Local HTTP API

Install `.[api]` from the checkout to use HTTP in addition to Python and the CLI. Start the
server in one terminal and inspect it from another:

```sh
kestrel serve --runs-dir results
curl -fsS http://127.0.0.1:8765/api/health
curl -fsS http://127.0.0.1:8765/api/run-catalog
```

The server binds to loopback and defaults to read-only, without a workspace or chat. Route and
schema descriptions are available at `/api/openapi.json`. An external browser client can use an
explicit `--dev-origin` loopback HTTP origin. Ctrl+C closes open event streams; other requests
have up to five seconds to finish. Background job subprocesses are managed separately.

For workspace operations and offline chat, initialize a project workspace, configure the actor
for scientific approvals, then explicitly enable writes and replay:

```sh
kestrel workspace init ./review-workspace
kestrel config set actor expert:YOUR_HANDLE
kestrel serve --workspace ./review-workspace --allow-writes --chat replay
```

A workspace supplies its own `results/`, except that the default workspace in a Kestrel checkout
uses the checkout's `results/`. Existing workspaces with only `runs/` still use that directory. Send JSON writes with the `X-Kestrel-Token` header using `csrf_token`
from `GET /api/session`; keep the token local. Inspect request and AgentSpec files and diffs
before editing. For variant proposals, edits, and approval or rejection, use `kestrel variants`
or the workspace API; approval records retain the named actor. Use `kestrel review show` to
inspect recipe verification findings and `kestrel review approve` or `reject` for the recipe gate.

For chat, `GET /api/chat` lists capabilities and replay scenarios. `POST /api/chat/sessions`
selects `mode` (`workspace`, `design`, or `analysis`) and optionally a replay `scenario`. Send
client events to `POST /api/chat/sessions/{session_id}/messages`; read the event stream at
`GET /api/chat/sessions/{session_id}/events`. Use `kestrel schema chat-events` for message types.
Chat can draft suggestions but cannot approve them. Live LDP or Pi chat requires `--allow-chat`
and `budget_confirmed: true` when opening the session; replay requires no provider.

### Inspect local runs and usage

Use `kestrel runs list --runs-dir results` for benchmarks and `kestrel bench report --run RUN_ID
--runs-dir results --no-write` for per-dimension comparisons and variant effects. From Python,
`kestrel.models.run.load_bench_run` validates a decoded `run.json`, and `kestrel.api.store.RunStore`
loads recorded runs and results without the HTTP extra. Use `BenchRun.metrics` and
`BenchRun.detections` for case-level values, statuses, effects, and intervals; use `batch.json`
for comparisons across standalone replicates. Plot variants only with their recorded effect,
interval and threshold, and distinguish missing or ungraded cases from zero. New runs use
`results/` by default. Pass `--runs-dir runs` to read a catalog stored in the older `runs/` root.

`GET /api/run-catalog` also lists indexed batches and Kosmos runs. For ungrouped captures,
`results/kosmos/<persona>/<project>/<session>/<run-id>/` has `run.json`, a `provider/` capture,
and `evaluation.json` when recorded. `kestrel kosmos migrate` inventories legacy captures;
`--apply` moves them into the catalog and updates batch indexes without contacting Edison.

Read `GET /api/runs/{run_id}/review` for an allowlisted projection of recorded measurements
and trace evidence, or `GET /api/runs/{run_id}/trajectory-history/{trajectory_id}` for paged
previews of saved state. The original local files retain the complete state. Conversation
bodies may be sensitive. A task's measurements belong to its recorded scope: cost does not
propagate to messages or tool calls, and elapsed time from harvest timestamps requires both
endpoints with time zones.

Read `GET /api/usage`, `/api/usage/harvest?key={relative_directory}`, and `/api/usage/bench/{run}`
for usage summaries and per-execution or per-model breakdowns where available. `--kosmos-logs-dir`
selects a separate local harvest root. The usage endpoints omit raw conversation and tool
payloads; identifiers, counters, and relative paths can still be sensitive. Recorded project,
provider job, run, and session IDs do not identify a fellow or a scientific stage. `executions[]`
means usage membership; `project_task_ids` means project membership. Task parent fields are
recorded references, not inferred dispatch. See the offline execution graph below for other
evidence types.

Harvest and project subtotals count each `execution_id` once, using unprefixed counters
from the requested session and from `executions[]` for children in `project_task_ids`. The coverage count is IDs with usable
cost over IDs identified locally, not a measure of total provider coverage. Missing or
conflicting values are not recorded for accounting; the subtotal includes only IDs with
non-conflicting cost and is null if none have cost. IDs marked foreign are excluded from
the harvest; project subtotals also exclude IDs associated with multiple recorded projects
or marked foreign to that project by another harvest. Overlapping harvest rows are not
additive. The provider's `subagent_*` tree remainder can be shared by sibling sessions,
so it is displayed separately and never added to either subtotal. A recorded zero can
reflect posting delay, and `harvested` means local records exist, not that the run completed.

Benchmark usage shows reference, variant, and task snapshots from the result files in
`<run>/agent_runs/<case>/<designer>/`. The projection preserves recorded scope, source,
completeness, child overlap, currency, and cost kind (including estimates). Edison snapshot
model rows can cover several executions without execution IDs; use the harvest breakdown
for per-execution attribution when available. Run and task snapshots are not added together
or to harvest costs because their scope can overlap. Provider-reported LLM cost is not
billed cost and does not measure scientific quality.

### Expert review and trace annotation

Use `kestrel review` for workbook exchange and summaries, or `kestrel.reviews.service.Reviews`
for Python review and annotation. **Lite** presents task outputs and context for rubric scoring.
**Verbose** includes identifying trace evidence and supports unscored native annotations.
Review access does not restrict access to other run data; share only the selected packet with
reviewers who should not see the full run.

For native JSON review, send the following requests to a [write-enabled local API](#local-http-api)
under `/api/runs/{run_id}/expert-review/native`:

1. `POST /open` with `mode` and optionally `rubric: [study_id, version]` and `selection`. To register
   an approved rubric, first export it with `kestrel review` using the same runs directory.
2. `GET /{review_id}/evidence/{item}` returns the complete recorded item. Use `?artifact=N` for
   a numbered attachment, and `GET /{review_id}/entries/{item}` for matching saved human entries.
3. `POST /preview` with `review_id`, `review_date` (ISO calendar date), and `rows` containing
   `item`, `criterion`, and `score`. Use `item_comments`, a map from alias to comment, to annotate
   items. For Verbose, omit the score rows. The server uses the configured actor or local account.
4. `POST /confirm` with the unchanged payload and the preview's `confirmation` token. If source
   evidence changes, open a fresh snapshot and review it again.

Create a study rubric as JSON. The following draft uses two ordinal score codes:

```json
{
  "schema_version": "kestrel.rubric/v1",
  "study_id": "output-quality",
  "version": "draft-1",
  "status": "draft",
  "criteria": [{
    "id": "support",
    "instructions": "Assess whether the supplied evidence supports the main conclusion.",
    "scale_type": "ordinal",
    "scale": {"0": "Unsupported", "1": "Supported"},
    "allow_missing": true,
    "allow_not_applicable": true
  }]
}
```

A custom draft passed to the CLI requires `--allow-draft`. For production, the
researcher reviews the instructions, score definitions, and applicability, then sets
`status` to `approved` and records their name or ID in `approved_by`. Use a new `version` whenever
registered content changes, including when promoting an exported draft to approved. Kestrel uses
study and version identifiers to validate returned workbooks and keep summaries from joining
responses collected with different rubrics. Use
`scale_type: "nominal"` for unordered categories. Score codes are text; `missing` and
`not_applicable` are separate responses when the criterion allows them.

```sh
kestrel review export RUN_ID --rubric rubric.json --allow-draft --mode lite --out review.zip
kestrel review import review.xlsx
kestrel review import review.xlsx --confirm PREVIEW_TOKEN
kestrel review summary output-quality APPROVED_VERSION
kestrel review submission SUBMISSION_ID
```

Use `--runs-dir` when the runs are outside `results/`, and use the same directory on export and
import. If verbose trace evidence comes from the API's separate `--kosmos-logs-dir`, pass the
same directory with `--harvest-root` on the CLI. Keep the local export manifest with the runs;
the ZIP does not contain the source mapping and an unrelated Kestrel store cannot import it.

- **Lite** uses the recorded task answer, code, and citations plus matching prompt, options,
  context, and readable local task attachments. Benchmarks use their stored evaluation
  artifacts. New batches store task artifacts under `inputs/`; older batches can use a matching
  artifact under the runs directory. A provider archive uses its `evaluation.json` if present
  and can recover context from a matching batch. A standalone conversation is not classified
  as a final output. Missing results, context, and inaccessible attachments are reported.
- **Verbose** adds whole recorded task responses and trace indexes, provider message records
  including tool calls, and available trajectory and history files. It preserves sensitive
  contents and identifying metadata, so inspect the package before sharing it.
- **File deliverables** can be listed as `stage_outputs` or `final_outputs` in the optional
  evidence selection JSON (native API `selection` or CLI `--evidence`). Use the same selection
  when comparing native and workbook responses.
  Each entry identifies a reviewable output with
  `path`, `label`, and `context`, and can declare `inputs` with `path` and `label`. Paths are
  relative to the runs directory; stage handoff manifests and context-only transport files are
  not deliverables. Do not designate them as such. For example:

  ```json
  {
    "stage_outputs": [{
      "path": "study-run/outputs/stage-report.md",
      "label": "Stage report",
      "context": "Check the report against the supplied input data.",
      "inputs": [{"path": "study-run/inputs/data.json", "label": "Input data"}]
    }]
  }
  ```

  If a run lacks recorded task context but you have a matching `EvaluationArtifact`, place it
  inside the runs directory and set `task_artifact` to its relative path. Kestrel matches its
  artifact and task IDs before using it. The exporter does not follow symlinks or copy from
  outside the configured roots. File checksums pin the bytes present at export; they do not
  establish that those bytes were present during execution.

Lite omits stored model, harness, agent, and automated judge fields and uses randomized
item aliases in both native review and workbooks. It does not scan task context, output text,
or artifact bytes for identities.
Before sharing a ZIP, verify its contents are suitable for the reviewer. YAML (`.yaml`, `.yml`)
and other safe text or media extensions keep their suffix; CSV and TSV artifacts are packaged as
`.txt` so they do not open as spreadsheets by default; HTML (`.html`, `.htm`) and unrecognized
extensions are packaged as `.bin` by default. Pass `--allow-html` on `kestrel review export` (or
`allow_html: true` on the Python/HTTP review APIs) to preserve `.html`/`.htm` links when exporting
trusted local reports. Artifact bytes are unchanged.

Extract the full ZIP and keep `review.xlsx` beside `evidence/` so the relative links resolve.
The **Evidence** sheet shows previews and unavailable files; linked files contain full evidence.
Enter the reviewer name or ID and date on **Package**, then add scores and comments on **Review**.
Leave identifiers and the **Rubric** and **Evidence** sheets unchanged. Return the XLSX alone
(up to 12 MiB). A preview reports incomplete rows and invalid cells before confirmation. The
preview also rejects unknown packages, duplicate item/criterion rows, changed source evidence,
and duplicate submissions. A confirmation must use the same workbook bytes. It can save partial
reviews and row errors explicitly; these do not count as valid scores. Kestrel rechecks its local
sources, but cannot verify what was opened or whether the reviewer modified external ZIP files.

Summaries report responses, unscored status counts, and score distributions by item, evidence
revision, and criterion. Missing includes unanswered rows, omitted rows, and permitted `missing`
responses. Inapplicable and invalid scores have separate counts. The latest human revision
for the same case-insensitive reviewer ID wins at that scope; earlier submissions remain
readable. Human pairwise exact agreement appears only with at least two valid scores. It is
unadjusted for chance and treats all score differences alike, including ordinal scores.

Model judging applies the same approved rubric to the evidence of a lite export. To replay
locally, use the prompt hashes from `judge-prompts` as response filenames: save each response
as `<prompt_sha256>.txt` in `RESPONSES_DIR`. Each response is a JSON array with `criterion`,
`score`, `comment`, and `evidence` (verbatim excerpts). The parser also accepts an array enclosed
in a single `json` code fence; Kestrel retains the original response bytes as text. A criterion
with `require_comment: true` rejects scored rows without a rationale in both human and model
submissions.

```sh
kestrel review judge-prompts "$EXPORT_ID" --runs-dir local-reviews > prompts.json
kestrel review judge "$EXPORT_ID" --replay "$RESPONSES_DIR" --model "$RECORDED_MODEL" \
  --runs-dir local-reviews > replay.json
```

After the operator approves provider sharing, a model and both caps, launch live review on a
POSIX CLI with LiteLLM installed (the `ldp` extra). Select `claude-haiku-4-5-20251001` with
`ANTHROPIC_API_KEY`, or `gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, or their `-2025-04-14`
snapshots with `OPENAI_API_KEY`. Supply positive finite caps in USD and seconds. The selected
model determines which provider receives the evidence; Kestrel does not fall back to another
provider.

```sh
kestrel review judge "$EXPORT_ID" --model "$MODEL" --allow-paid-api \
  --max-usd "$MAX_USD" --max-wall-s "$MAX_WALL_S" --runs-dir local-reviews > live.json
kestrel review submission "$SUBMISSION_ID" --runs-dir local-reviews
```

Kestrel reserves estimated token cost before each dispatch, caps completion tokens at 768 per
item, and does not retry. It stops dispatching when the next reservation would exceed the cap
or the local deadline expires. The submission retains raw bounded responses, hashes, requested
and returned model IDs, cap settings, token usage where returned, and local elapsed time. The
USD estimate is not provider billing; interrupted requests can still incur charges and local
result finalization can extend past the dispatch deadline. Unsent rows are pending; invalid
responses and failed calls are errors. Neither is a scientific score. The review store keeps
model submissions separate from human submissions; excerpt checks do not validate a scientific
judgment. Keep the store, exported evidence, prompts and responses within the evidence's reuse
permissions.

### Offline execution graph [built, synthetic fixtures]

Run `kestrel runs execution-graph data/kosmos_logs/<run-id> > graph.json`, or call
`kestrel.integrations.execution_graph.build_execution_graph(log_dir)`. The
`kestrel.execution_graph/v1` JSON contains typed nodes, evidence edges, relative source paths
with JSON pointers or JSONL line numbers, and coverage counts. It is an execution index,
not the scientific stage graph. It copies IDs and observed execution costs, but not message,
task, notebook, or file bodies. IDs and source paths can still be sensitive; store the output
accordingly. The command reads one harvested directory and does not access the network.

Session usage membership and project membership do not establish parentage. Notebook output
UUIDs and `wait_for_subagents` argument UUIDs are references, not dispatches; inspect the
referenced source before interpreting them. The UUID scan can include unrelated IDs and does
not find non-UUID references. Task parent fields and child-span parent assertions are separate
edge types. In particular, Kosmos automatically writes some span parents from shared usage or
pending-role heuristics, so a span parent is not independently proven dispatch. The graph
indexes recorded message roles and tool-call names, and does not infer notebook labels, stage
names, or trajectory history relationships.

Usage is joined once per execution ID from `usage_session.json` rows; `subagent_*` totals are
not added. Missing or conflicting cost is `null`, and conflicting duplicate costs are counted.
Zero is an observed value, which can reflect usage posting delay. Coverage counts trajectories
without conversation, task-parent, or span-parent evidence as unlinked, even when they are
in project or usage lists; ambiguous counts identify trajectories with multiple distinct asserted
parents. Missing harvests and absent references limit coverage, and the counts are not a
validation of graph completeness or scientific quality.


### External evaluation evidence

Store each external measurement as a `kestrel.evaluation_evidence/v1` JSON sidecar next to the run. Use `kestrel schema evidence` to export the interchange schema and `kestrel.models.evidence.EvaluationEvidence.model_validate_json(path.read_bytes())` to import a record from Python. Supply the exact evaluation artifact and its `construct_id`, outcome references for the subject and any comparator, checkpoint identifiers, method, tool and version, experimental conditions, units, supporting artifact references and limitations. References use a URI and `sha256:` of the file bytes. Use relative URIs for portable local bundles and verify the bytes and construct binding when reviewing a bundle; the parser validates the record without opening references or attesting its contents.

An `assessed` record contains a finite `value`, optionally with an uncertainty interval whose `method` and `level` describe how it was estimated. A paired contrast is subject minus reference in the given `unit`. Use `unassessed` for a probe not undertaken, `unavailable` for inaccessible data or internals, `unsupported` for an incompatible system or method, and `failed` for an attempted measurement without a valid result. Record a reason rather than a zero. `variant_hash` links an intervention contrast to `Variant.content_hash()`; retain its configuration and approval record with the evidence. A trusted adapter can implement `apply_variant_operation(VariantOperation)` for `action: external`; it must return a runnable `AgentUnderTest` and leave the original agent unchanged. The existing grader receives its ordinary response, not the probe result.

To use `SecondaryDecisionPolicy` (`kestrel schema secondary-decision-policy`), publish or lock the policy JSON and record its `digest()` before opening outcomes. Register the ordered system IDs, scientific and secondary endpoints, conditions, tool versions, interval method and confidence level, meaningful margins in each endpoint's units, and the relevance and independence of the probe. Put that digest in both paired contrast records as `policy_sha256`. Call `policy.decide(primary, secondary)` with the validated records. The method abstains unless the primary interval lies entirely inside its equivalence margin and the secondary measurement has matching registered conditions and outcome references. A preference requires the secondary interval to lie wholly beyond its own margin in one direction. The return value is a decision for this pair, not a grade or a ranking. Keep incomparable results and the full primary outcome panel visible. Kestrel does not generate the intervals, attest that the policy was fixed before outcome access, or add the sidecars to `MetricProfile` aggregation or the HTTP run views.

The optional [NNsight example](../examples/nnsight_evidence.py) uses a two-layer PyTorch model with fixed weights and checks a targeted internal change against an identity operation and an unrelated output. It writes a local evidence bundle without model downloads, GPU, or API credentials. The example passed on arm64 macOS with Python 3.12, NNsight 0.8.4, and CPU PyTorch 2.11.0. The target grade changed from 1 to 0 under activation replacement; the unrelated grade and both identity-control grades stayed at 1. The artifact check verifies the linked file hashes. These are fixture checks, not evidence of scientific validity. To run the example and its artifact check from a checkout, use a separate environment with Kestrel's development dependencies:

```bash
uv pip install 'nnsight==0.8.4' 'torch==2.11.0' 'transformers==4.57.6'
HF_HUB_OFFLINE=1 python -m examples.nnsight_evidence /tmp/kestrel-mechanistic-example
HF_HUB_OFFLINE=1 pytest tests/test_evaluation_evidence.py -k nnsight
```
