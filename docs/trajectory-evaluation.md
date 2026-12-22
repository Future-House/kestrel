# Scientific trajectory evaluation

Kestrel can build evaluation inputs from explicitly retained Pi message text, evaluate a reviewed ATIF request through Raven, and assemble a local dataset with sourced labels and evidence locations. These operations run after capture. Existing reports, accounting, deterministic verification, and preregistration keep their current interfaces.

## Raven quickstart

From a scientist's project directory, use the `kestrel` executable installed from this
checkout. The workflow starts with a saved session or a local ATIF file. Keep the export
and plan in a directory controlled by the project. Each output directory must be new.

### Export evidence

For Pi, create a private report with retained trace text. Start by previewing the chosen
project and roles. Use the session ID from that preview and include only authorized roles.

```sh
kestrel report --private --trace-project "$PWD" --trace-role user --trace-role assistant \
  --preview "$SESSION"
kestrel report --private --trace-project "$PWD" --trace-role user --trace-role assistant \
  --trace-session-id "$SESSION_ID" --out retained "$SESSION"
```

Review `retained/trace.json` locally. In `selection.json`, list the observation references
and block indices to include, and choose a tip on the same saved branch. For example:

```json
{
  "tip_ref": "pi-session:demo/observation/answer",
  "blocks": [
    ["pi-session:demo/observation/request", 0],
    ["pi-session:demo/observation/answer", 0]
  ]
}
```

```sh
kestrel raven export retained selection.json reviewed
```

For shared or public artifacts, add explicit UTF-8 excerpts to the same selection with
`"excerpts": [{"file": "public-note.txt", "start": 0, "end": 48}]`. Paths are relative
to the selection file. Offsets count Unicode code points, with an inclusive start and
exclusive end. Check the excerpt in the preview and preserve the original locally.

| Export source | Included when selected | Coverage limits |
| --- | --- | --- |
| Pi private research export | Visible message blocks on one saved branch. The local map links to the retained block and original Pi record. | Tool arguments, tool results, reasoning, other branches, and future audit output are omitted. |
| Kosmos saved conversation capture | String messages, assistant tool calls with recorded IDs and object arguments, and immediately following results matched by call ID. JSON-encoded argument objects are decoded. | Usage, task and reasoning records are omitted. Unsupported selected shapes and missing call-to-result links produce an export error. |
| Explicit excerpts | The selected character range and a local address with the whole-file checksum. | Artifact bytes outside the range, source file name, and local path are omitted from the provider request. |
| Caller-supplied ATIF | The supplied root trajectory. Review every field in the exact request. | Without a local source map, evidence inspection resolves against the submitted ATIF. |

For Kosmos, use `kestrel raven export CAPTURE selection.json reviewed --kosmos` with
`{"messages": [0, 1, 2]}`. Positions are zero-based and chronological. The capture
directory contains the saved `manifest.json` and `conversation.json`. Include the
assistant call and its immediate result messages together. Parent and child IDs
remain in the local map. A v2 parent export lists linked children omitted from its
input. A child can be exported from the parent capture using
`{"child_id": "CHILD_ID", "messages": [0, 1]}` when the child is in the v2 ledger
and its separately saved conversation is available as
`child_sessions/CHILD_ID.conversation.json` with the matching `session_id`.
The stock capture can contain only child metadata. The exporter reports absent
conversation bytes and makes no fetch. Prepare and approve the child separately.
Raven ignores embedded child trajectories. [Raven ATIF fields](https://docs.langchain.com/langsmith/trajectory-model-openrouter#atif)

Validate an export against the same pinned Harbor version used for Kestrel's Pi and
Kosmos interoperability checks:

```sh
uv run --no-project --with harbor==0.29.0 python -m harbor.utils.trajectory_validator reviewed/atif.json
```

### Review, approve, submit, and inspect

Save a question list as `questions.json`. Choose a categorical rubric when insufficient
evidence is a valid scientific judgment.

```json
[
  {
    "id": "source_match",
    "version": 1,
    "type": "choice",
    "instructions": "Does the cited source substantiate the handoff's cohort and assay?",
    "criteria": {
      "supported": "The cited evidence substantiates the fields.",
      "contradicted": "The cited evidence conflicts with a required field.",
      "insufficient": "A source required to judge the fields is missing."
    }
  }
]
```

```sh
kestrel raven prepare reviewed/atif.json questions.json plan --source-map reviewed/source-map.json
kestrel raven preview plan
```

Review every field in `plan/request.json` and the export scope in `plan/scope.json`.
The former is the exact HTTP body. The latter holds the local source map and question
versions. The project custodian records authorization for the exact disclosure to
OpenRouter's Decisions API and any associated charge. Use both digests shown by
preview and the custodian's receipt ID:

```sh
kestrel raven approve plan --request-sha256 "$REQUEST_SHA256" \
  --scope-sha256 "$SCOPE_SHA256" --consent-ref "$CONSENT_RECEIPT"
kestrel raven run plan
kestrel raven inspect plan --json
```

Use `--json` on any step for a versioned status document. The access policy for the
local receipt is the custodian's responsibility. CLI approval checks digest identity.
Preparation does not consult credentials or create an approval. Changes to reviewed
trajectory bytes, question wording or versions, or the recorded export scope require
fresh review. Do not edit an existing plan. Create a new plan for a new revision.

A successful response writes a versioned Kestrel `Evaluation` to `plan/result.json`.
`inspect` reports the saved judgment, citation path, original excerpt, and source
address. Pi citations also report native availability using the recorded line
digest. Provider refusal is separate from the model choosing insufficient evidence.
The JSON status distinguishes missing credentials, absent or stale approval, provider
failure, partial answers, unresolved citations, missing local evidence, and a response
without citations. Evidence paths use zero-based indices and half-open Unicode spans.
A resolved path establishes where the evidence came from. Review whether it actually
supports the judgment.

A submission reserves `plan/attempt.json` before the POST. Provider errors write
`plan/failure.json`; a plan with an interrupted attempt can lack either result.
The CLI issues one POST per plan. Check provider activity before creating a new approved
plan after an uncertain outcome.

### Credential lookup

Only `run` loads credentials, after verifying approval. Kestrel uses the nearest
`.env` walking up from the invocation directory, through the home directory when it
is an ancestor. It does not search relative to the executable. A set
`OPENROUTER_API_KEY` in the process takes precedence, including when its value is empty.
To use the original checkout's `.env` from a scientist's project or isolated checkout,
select that exact file with `KESTREL_DOTENV`.

```sh
KESTREL_DOTENV=/path/to/original/kestrel/.env kestrel raven run plan
```

An explicit `KESTREL_DOTENV` replaces discovery. A relative value resolves from the
invocation directory. `KESTREL_SKIP_DOTENV=1` and pytest disable automatic file loading.
Preview, export, and offline tests work without credentials. A configured credential
provides API access. Approval to disclose the payload and incur any charge is separate.

The default request requires OpenRouter zero-data-retention routing. Provider fallback
is disabled on both routes. For a public or scripted fixture whose custodian accepts
standard provider retention, prepare a separate plan with `--public-test`:

```sh
kestrel raven prepare reviewed/atif.json questions.json public-plan \
  --source-map reviewed/source-map.json --public-test
kestrel raven preview public-plan
```

The public-test plan uses OpenRouter's `langchain/raven-1:free` model and does not
require zero data retention. OpenRouter still applies account privacy settings and
guardrails. The exact request digest includes the model and routing fields, so obtain
a new approval for this plan. Review the destination's data handling as part of approval. [Raven API](https://docs.langchain.com/langsmith/trajectory-model-openrouter) [OpenRouter Decisions schema](https://openrouter.ai/docs/guides/features/decisions-schema)

## Scope and interoperability

| Area | Starting point | First implementation and remaining gap |
| --- | --- | --- |
| Capture and provenance | Saved-session adapters for Pi, Claude Code, Gemini CLI, Codex, and OpenCode. Pi deduplicates byte-identical entries, retains parent links and tool identities, and attaches audits. Kosmos separately records linked child chats, handoffs, spend, and capture coverage. | Pi uses the authorized `trace.json`. Kosmos uses saved conversation files with identities from the local capture ledger. |
| Evidence | The research record has source line digests, stable observation references, audit findings, artifact hashes and optional preservation, scientific notes, and snapshots. The workbook judge evaluates rubric evidence. | Keep reference identities and attach Unicode text spans. Findings from Raven stay post-session judgments. The artifact verifier and experimental evidence schemas retain their distinct semantics. |
| Interchange | Harbor supplies ATIF models, a validator, and runner integration. ASTRA describes analysis inputs, methods, and evidence. | Use ATIF for the message projection and the Kestrel research record for provenance. A later ASTRA adapter should join versioned experiment artifacts by digest. |
| Retrieval and supervision | Kestrel has deterministic checks, evaluation suites, and versioned provenance. Raven selects evidence across long trajectories and answers multiple questions with source spans. | Add single-path projection and sourced decision and retrieval examples. Compare provenance-aware retrieval against inexpensive baselines before adding a learned component. |

The Pi text projection emits ATIF v1.8 with one step per selected text block. The local map records the original observation reference, source line digest, and block index. Path selection follows saved parents from a caller-supplied tip. A sibling branch needs its own projection. Session IDs, local file paths, reasoning blocks, tool payloads, audit findings, and unselected artifacts stay outside the Pi text projection. Native ordering, forks, verification, and resource accounting remain available in the research record. Instructions or evidence absent from the input set a limit on the judgment. A model's reference to absent evidence can require human review.

Harbor ATIF can represent embedded subagent trajectories and continuations. Raven reads root steps and ignores embedded child trajectories, metrics, and extension fields. Evaluate a child separately if its own bytes are eligible and its identity is known, then join findings to the parent locally. An observed dispatch alone gives no identity for the resulting child work. Caller-supplied ATIF supports evidence paths into nested arguments and tool results. A citation there resolves to the reviewed ATIF document unless the caller has a native source map. The local projection has no importer for arbitrary Harbor runs. [Harbor ATIF RFC](https://github.com/harbor-framework/harbor/blob/main/rfcs/0001-trajectory-format.md) [ASTRA specification](https://astra-spec.org/0.1.0rc1/) [Raven input formats](https://docs.langchain.com/langsmith/trajectory-model-openrouter#supported-trajectory-formats)

## Local collection for FutureHouse research sessions

1. Before enabling collection, give the researcher the capture scope, purpose, reviewers, storage location, retention deadline, and withdrawal contact. Record independent decisions for observation, retention, local export, external evaluation, internal training, collaborator sharing, and publication. Keep the consent ledger under project access controls. Use an opaque receipt ID in Kestrel metadata.
2. Use the team's existing approved harness and verification setup. Choose a single Pi v3 session and its exact project root for text retention. Preview the scope without retaining an export, then add the session ID from the preview when exporting. Include `--trace-role assistant` only when that text is in scope. Use `kestrel report --private --out …` for metadata and audit evidence when message retention is unnecessary.

   ```sh
   kestrel report --private --trace-project "$PROJECT" --trace-role user \
     --preview "$SESSION"
   kestrel report --private --trace-project "$PROJECT" --trace-role user \
     --trace-session-id "$APPROVED_SESSION_ID" --out "$PRIVATE_DIR/revision-1" "$SESSION"
   ```
3. Inspect retained blocks locally before choosing what an evaluator or dataset may see. The projection accepts an explicit set of `(observation_ref, block_index)` pairs. Omit whole blocks containing secrets, private paths or identifiers, proprietary material, or unpublished content outside the approved scope. Review question instructions and rubrics too. Partial text replacement would need a new transformed artifact and a validated offset map. The native Pi log and trace export can contain more data than the projection, so enforce access controls and retention on those files separately.
4. Include successful, failed, abandoned, recovered, rigorous negative, and uncertain runs under the same intake criteria. Use verification and human review to record the source and scope of each label. Keep disagreements and revisions. Missing input can yield insufficient evidence, and a scientifically unresolved claim can remain unresolved.
5. Before training or release, recheck applicable grants and revocations against the current consent ledger. Remove affected cases and their derived examples, inspect shared sources before deleting them, then build a new manifest and record the superseded version. Dataset copies, backups, prior releases, and learned weights require separate downstream handling. Kestrel does not track or undo those copies.

Kestrel's existing trace preview reports scope and counts. Block selection is whole-block exclusion. There is no automatic secret detector, trusted consent registry, identity attestation, or automated withdrawal handling. The Python API checks purpose and a digest, while the project custodian controls who can issue approvals and which destination is permitted. Keep the reviewed payload, manifest, and consent receipts in controlled storage. The pipeline exposes no new capture defaults or automatic upload route.

## Python workflow

Load a checksummed private export with `load_trace_export(directory)`. Call `project_trace(research, trace, tip_ref=..., selected_blocks=...)` from `kestrel.trajectory.atif`. Inspect `projection.state` for the ATIF input and `projection.anchors` for the local map. `resolve_native(read_pi_session(path), location)` reads the original source line through the existing digest check. Missing files, changed bytes, and invalid ranges surface as errors. The trace cap is inherited from the Pi reader and currently limits the source to 8 MiB.

Create versioned `Question` objects with a stable ID, instructions, and criteria. The common evaluator callable accepts a projection and questions and returns an `Evaluation`. Existing verification runs through the existing artifact interface. A new local judge can implement the callable directly. Preserve `origin`, model or method, usage if available, and the evidence coverage limitations when joining results. Keep externally reported cost in provider units until the accounting basis is verified.

For Raven, call `prepare_request(projection, questions)` and inspect the returned exact JSON bytes locally. After checking provider terms, scope, and budget, obtain a separate approval for that digest and destination. The only credential required is an OpenRouter key. Neither importing the module nor preparing the request reads a key or opens a network connection.

```python
import os
from kestrel.trajectory import raven

body, request_sha256 = raven.prepare_request(projection, questions)
# Review body locally and retrieve a recorded release approval for request_sha256.
approval = raven.ExternalApproval(
    purpose="openrouter_raven",
    request_sha256=approved_request_sha256,
    consent_ref=external_evaluation_receipt,
)
result = raven.evaluate(
    projection, questions, api_key=os.environ["OPENROUTER_API_KEY"], approval=approval,
)
```

The request uses OpenRouter's Decisions API with fallback disabled and ZDR routing requested. Review OpenRouter and LangChain data handling before approving the transfer. LangChain documents US processing for Raven. One request supports up to ten questions with boolean probability (`noul`), categorical choice, or expected ordinal score. A categorical rubric can explicitly include insufficient evidence. Provider refusal, absent answer, invalid answer, and unavailable citation each remain visible. The adapter records observed local call latency and provider-reported usage when supplied. Probabilities and confidence require independent calibration. HTTP failures leave delivery or billing uncertain and the adapter performs one POST without an automatic retry. Check provider activity before submitting a new request after an ambiguous error. LangChain advertises a 5-million-token limit subject to the 40 MB request cap and a possible lower gateway limit. The implementation checks body bytes and leaves token enforcement to the provider. [Raven API and handling](https://docs.langchain.com/langsmith/trajectory-model-openrouter) [OpenRouter Decisions schema](https://openrouter.ai/docs/guides/features/decisions-schema)

For a dataset, create a `DatasetCase` with the reviewed projection, a versioned research record reference, task and family, split, grouping keys, declared inference boundary, license metadata, and explicit `Annotation` records. Each annotation references its source and records its method, status, supporting and contradictory evidence, and any revision. An independent audit or expert review can supply a target if it has the required provenance. A model-generated label stays weak supervision. An evidence locator verifies a path and range, while the label source establishes why that evidence bears on the question.

`DatasetCase.digest()` identifies the candidate contents for review. `build_dataset` requires a local dataset export receipt for each digest and a distinct internal training receipt for train cases. It returns deduplicated ATIF inputs, decision examples, retrieval examples, and a manifest with per-section digests. Only inputs and question rubrics should enter model input. Use the question rubric as of the declared inference boundary. Do not join targets, evaluator findings, future outcomes, or provenance receipts into that context. Select the tip before downstream validation when modeling prefix decisions. The exporter separates these fields structurally. Curators must still inspect text that may quote future outcomes or labels. Preferences and alternative artifact-aware inputs can be derived from retained revisions and versioned evidence later.

Build on source/project/task/lineage group keys, adding dataset and publication groups where applicable. The builder rejects exact step-content matches and shared group, task, or record identities across splits. Apply near-duplicate and overlapping-artifact checks before freezing a scientific benchmark. Case and data-section hashes use Kestrel canonical JSON. For a file hash, hash the original bytes and record that distinction in the source metadata.

Run the fixture with `python examples/trajectory_evaluation/demo.py /path/to/new-directory`. A scripted agent extracts and writes a sample-count citation. A native-format synthetic session carries the observed steps and a real deterministic audit. The mocked Raven response points back to the saved answer, and the exporter builds one decision example and one retrieval example. Provider results in this fixture are mocked, and the underlying research material is synthetic. Fixture receipts are examples of API fields.

## Public development set

The [public development set](../examples/trajectory_evaluation/public_dev/README.md)
contains frozen GEO and literature replays, independent reference fields, and an
offline comparison runner. It can validate the inputs with Harbor and replay the
recorded comparison arms through Inspect AI. Two accession checks match the applicable structured
membership judgments. The set also exercises recovery, contradictions, and missing
evidence. The vendor's benchmark is separate from these science questions.

## Benchmark protocol proposal

Register this as a separate development pilot. Keep the [saved trajectory study](trajectory-study.md) and locked confirmation rules in their existing roles. Use the Kestrel evaluation suite's development cases and independent verifier results when they actually establish the construct. TRACE covers process and evidence grounding, SCI-AGENT-EXAM supplies task and capability diversity, and ResearchFlow-Eval provides a multi-claim execution setting. Start by auditing available trajectories, artifact licenses, contamination, and label independence. Use non-sensitive tasks in the first pilot. [TRACE](https://arxiv.org/abs/2602.21230) [SCI-AGENT-EXAM](https://arxiv.org/abs/2610.32441) [ResearchFlow-Eval](https://arxiv.org/abs/2610.18088)

1. Freeze task groups, file hashes, labels, intended inference cutoffs, and model revisions before assessing candidates. Group by source publication, project, underlying task, source dataset, near duplicates, and lineage through connected components of those relationships. Reserve held-out task families, harnesses, and agent models where supported. Retain forks and repeated attempts with their group. Run duplicate checks on normalized content and artifact hashes, then review borderline matches.
2. Build a question set for evidence integrity, methodology, reasoning process, and efficiency. Check general questions such as whether the agent reran a failing method and domain questions such as whether a control supports a claim. Have two reviewers independently mark reference evidence and adjudicate disagreements while retaining the original labels. Track scientific correctness, outcome quality, method and protocol adherence, novelty, and efficiency as different endpoints. A rigorous negative result can satisfy methodology while leaving an outcome unresolved.
3. Compare deterministic Kestrel verification where applicable, Raven, a frontier judge, a compact local judge, a structured provenance evaluator, and a deterministic-semantic hybrid. First give comparable arms the same observed input at a frozen cutoff and budget. Separately vary access to structured records, artifacts, and verified evidence. Compare metadata and event filtering, BM25, embeddings, reranking, and provenance traversal at identical evidence budgets. Defer agentic retrieval and learned projection until cheap methods show an identified recall or efficiency limit. Run a reference-evidence arm with the same decision model to help distinguish retrieval from decision errors.
4. Report class precision and recall, balanced accuracy, macro-F1, false-positive and false-negative rates, citation/span agreement, evidence precision and recall, coverage versus selective risk, and Brier score and calibration error where scores are available. Report time, tokens, measured spend per question and trajectory, runtime overhead, and bytes retained. Bootstrap by task group for intervals. For accuracy per dollar and incremental gain per additional dollar, state scope, price basis, and denominator. Report downstream scientific outcomes in a separate experiment.
5. Before a live comparison, first approve a single public or synthetic request with one pinned key and budget. Stop after one request. Pass if the answer parses, any returned source resolves to the submitted ATIF, and observed status and usage are retained. An answer with no citation demonstrates transport only. Extend to a matched small pilot only after this check and the research owner approves the scope and spending. Offline fixture scores do not enter the comparison.

## Training and collaboration roadmap

LangChain reports a 70M-parameter projector scoring 128-token chunks and a decision model built from Qwen3.6-35B-A3B. It removed eight of 40 layers, routed four experts on trajectory tokens and eight on question tokens, and reused trajectory KV state across questions. These are vendor-reported architecture details and their benchmark is not a science validation. Hosted APIs and public Qwen weights are documented. A public release of Raven's trained components, training code, or serving infrastructure could not be verified. [Raven announcement](https://www.langchain.com/blog/raven-1-evaluating-agent-trajectories) [Raven technical report](https://www.langchain.com/blog/how-we-built-raven-1-million-token-trajectories) [Qwen3.6 model card](https://huggingface.co/Qwen/Qwen3.6-35B-A3B)

| Path | First test and decision |
| --- | --- |
| Specialize Raven | If access and terms permit, compare adapter tuning of each component and both together. Compare cost and recall at fixed token budgets and question counts. Treat hosted Raven as a comparison arm while weight access is unresolved. |
| Adapt an open-weight model | Use a compact dense instruction model such as Qwen3.5-4B as the local decision baseline and Qwen3.6-35B-A3B as a larger MoE reference. Measure batch throughput, peak memory including the model weights and KV cache, localization, and abstention on identical excerpts. Start with parameter-efficient tuning. Compare full tuning only with sufficient gain, data, and budget. [Qwen release and serving notes](https://github.com/AlibabaCloud-Official/Qwen3.6) |
| Build a modular evaluator | Compare BM25 and graph traversal through claim, source, data, computation, artifact, and contradictory evidence links with a small pretrained reranker such as Qwen3-Reranker-0.6B. Cross general versus science-tuned projection with general versus science-tuned decision models. Vary weak versus independently verified labels, traffic diversity, model size, and retrieval budget. [Qwen reranker card](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B) |
| Train a component from initialization | Estimate projected scale and cost from measured learning curves and compute per example. Consider a small projector or classifier if transfer or licensing limits the other arms. Keep foundation-model pretraining outside the current scope. |

First establish an authorized pilot, a stable annotation process, and blinded agreement. Next compare retrieval on a fixed decision model to isolate the value of scientific provenance. Then compare open-weight, hosted, and hybrid decisions with matched evidence. Tune only on development data and use learning curves stratified by question type and trajectory lineage. Validate calibration after model and retrieval choices freeze. Keep training code and weights outside Kestrel's core.

Five possible contributions need different evidence. A benchmark needs construct validity, repeatability, and an explicit comparison with the published research-agent suites. A dataset needs independent label and rights audits. A provenance retriever needs same-budget evidence recall gains against lexical and embedding baselines. A specialized evaluator needs accuracy, grounding, and inference gains against matched-input models. A process–outcome study needs blinded independent outcomes, project-level controls, and an analysis that distinguishes associations from causal claims. Seek alignment with LangChain on span semantics and matched evaluation, with FutureHouse and Edison Scientific on independently verified outcomes and permissioned case intake, and with ASTRA on experimental artifact identifiers. Harbor already supplies trajectory exchange and evaluation execution. No novelty or collaboration is assumed.
