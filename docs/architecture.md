# Architecture and ownership boundaries

This page describes Kestrel's records, integration contracts, and trust boundaries. For commands,
see [Usage](usage.md).

## Scientific verification

The research agent or workflow produces evidence and owns its operational state. Kestrel checks explicit scientific obligations over declared artifacts. The verification library does not call, schedule, or resume an agent and does not need an evaluation runner. The existing evaluation flow below is an optional producer of scientific artifacts, not the runtime for verification.

`kestrel.verification.Project` binds an objective and versioned `Protocol` to named subjects and evidence roles. Requirements select a subject kind and a versioned verifier ID. `audit()` selects obligations, reads each named evidence path once per invocation, and provides read-only captured bytes to explicitly registered verifiers. Findings carry the requirement, method, status, limitations, and evidence paths and content digests. One verifier's error does not stop unrelated checks. A timed audit reports verification cost in seconds, excluding CLI startup and hook overhead.

The project manifest declares the scientific scope; findings are snapshots of assessment, not a workflow or an approval state machine. The protocol fingerprint helps compare two runs, but does not establish approval or prevent the researcher from changing the manifest. Files are captured separately, so parallel writers can produce a mixed snapshot. Audit fixed inputs for reproducible comparisons. Raw evidence stays in the workspace; hashes cannot recover overwritten files. Retain the corresponding inputs and audit JSON under the scientist's control when versions matter.

The CLI performs a full post-hoc audit or checks the subjects that name a changed file. The Pi extension translates successful write/edit results into those same scoped audits, stores reports as custom session entries, and adds non-blocking feedback. Session entries store observations but confer no independent authority. A shell tool, an external worker, or a process with access to the workspace can bypass the hook. Neither the path checks nor Pi constitute a sandbox. Enforcement and independent evidence collection require an externally controlled protocol, evidence store, and acceptance decision.

### Resource accounting and trajectory provenance

Kestrel separates raw observation, scientific interpretation, and derived reporting:

1. **Raw records.** Pi owns its local session JSONL and artifact storage stays with the study. Kestrel retains file and record references rather than duplicating sessions or artifact bytes. The Pi reader fingerprints the accepted prefix and references each observation by the raw line number and SHA-256. It reads all saved branches in one file, ignores an unterminated final line, and rejects malformed complete records or conflicting record identities. A complete line is evidence that Pi stored an entry, not that the session captured all activity.
2. **Scientific records.** The private `kestrel.research_trajectory/v1` projection links session observations to their raw records and their parent entries. A monitoring event links to a unique tool result when available and embeds the existing audit, whose subjects, requirements and artifact hashes identify the scientific work. Pi records and Kestrel assessments have distinct origins. The projection does not infer hypotheses, intent, contribution, or undocumented deviations from messages. Future annotations should name their human, agent, or model origin and link to the underlying observations.
3. **Derived records.** The summary aggregates unambiguous assistant-message usage separately from excluded tool, extension and summary usage records. It reports missingness and advisor thresholds within this scope. Core audit seconds and monitor probe seconds overlap and are reported separately; neither is end-to-end user latency. The `kestrel.trajectory_publication/v1` export allowlists aggregates and a source fingerprint. It does not release messages, paths, model and tool labels, or individual findings. Review even aggregate exports before deposit: timing, counts, and fingerprints can be identifying. Use privately reviewed records to prepare methods and model disclosures.

The implementation reuses `UsageSnapshot`, `TokenCounts`, `CostAmount` and existing aggregation for compatible token counters. It distinguishes Pi's catalog estimates from explicitly provider-reported charges; neither establishes invoice spending. A placeholder zero without evidence of measurement remains unavailable. Provider and task metrics elsewhere in Kestrel retain their scope: SQL and provider collectors, child-span joins, pipeline timings and evaluation designer budgets are not implicitly combined with Pi session accounting. Keep parent versus child and wall-clock versus summed activity time separate before combining external measurements.

No new database, dashboard, or hosted trace transport is needed. Configure capture, permissions and retention in the source harness, and keep session files and private projections in a nontracked, access-controlled location. Retain authorized artifact versions separately if a result must be reproducible. Future cross-session accounting needs lineage and explicit nonoverlap rules; future exports to provenance or columnar standards need a real consumer and a release review.

### Compatibility

Keep recipe locks and replay for building and reproducing evaluation inputs, review records for human decisions, and mutation/detection tests for measuring defect sensitivity. Keep existing CLI and Python paths while downstream consumers migrate voluntarily. Do not translate prior approvals or grades into verification passes: a recipe check, a grade, and a scientific finding address different obligations. Existing integrations with evaluation and optimization tools remain optional. New runtime, optimizer, trace store, and scheduler work is deferred unless an audited workflow demonstrates a gap.

## Evaluation flow

1. **Request.** The scientist defines a capability and its constraints in a `DesignRequest`.
   A designer receives the request's static view of the `AgentSpec`, without the live adapter handle.
2. **Artifact.** The designer produces an `EvaluationArtifact` with tasks, references, and graders.
   Recipe-based designs can be locked and replayed before execution, then verified and reviewed
   if the recipe gate requires a scientist's decision.
3. **Run.** An `AgentUnderTest` receives `TaskInput` and returns `AgentResponse`. Kestrel grades
   the response against the artifact and records results and available resource use. The suite
   runner (`kestrel bench`) can also measure whether an evaluation detects approved variants.
4. **Review.** Inspect run records and reports or collect rubric scores and trace comments through
   [expert review](usage.md#expert-review-and-trace-annotation). These post-run judgments are
   separate from deterministic task grades and from pre-run recipe approval.

For [retrospective statement comparisons](usage.md#design-a-retrospective-comparison-from-a-brief),
`kestrel design` uses a brief and export schema in place of a `DesignRequest` and task pool.
Discovery records the public literature queries and inspected abstracts; the proposal pins that
record and specifies reference quotes, join fields, selection rules, and a rubric. Live planning
and drafting require verified LiteLLM 1.84.1 routes that send native Anthropic or strict OpenAI
structured output, with full local schema validation. Each stage has one repair allowance.
Proposal repair shares that allowance across JSON, schema, and correctable policy failures, and
passes at most six diagnostics in deterministic order, prioritizing nonverbatim excerpt paths.
Terminal policy failures stop the attempt before repair. A replacement must pass all checks
against the same discovery record. Passing those checks establishes neither scientific
comparability nor eligibility. A scientist's approval pins the
proposal before freeze opens the export. Freeze writes a locked recipe with
only the sampled evidence, and offline replay reproduces the artifact. A registered study can
also supply its own inline comparison recipe. Expert review packages the approved artifact
directly, so workbook reviewers and model judges use the same evidence without an agent execution
step. The judge CLI replays recorded responses or calls a selected model under explicit USD and
wall-time caps, and retains rubric-bound model submissions separately from human responses.

`kestrel design review` validates the proposal against its pinned discovery and renders a
projection with the digest, matching approval status, design, rubric, and cited abstracts. It
omits queries, raw model responses and ledgers, and private approval details. The existing LDP
and Pi chat engines use the same projection in `comparison-review` mode. The server operator
selects a directory through `KESTREL_COMPARISON_REVIEW_DIR`; a session may read only its validated
snapshot, with neither discovery nor commands, writes, or lookup tools exposed. Python and Pi
apply the same exact-path policy. Record text is untrusted tool data. This policy is not OS
isolation and live chat sends the selected material to the configured model. Agent suggestions
stay in chat until the scientist copies them out; chat does not record design decisions.

The scientist can confirm drafted lookup evidence with `kestrel design confirm-addendum`.
The separate `kestrel.comparison_addendum/v1` record binds the draft and human confirmation to
one proposal digest. It separates source locators and permitted excerpts, the agent's
interpretation, and the scientist's assessment and relied-on entries. Neither approval, freeze,
nor coverage consumes this addendum. A scientist may cite corroboration in the existing
decision note; a design that depends on new evidence needs a new proposal that pins it. Lookup,
reuse verification, and preparation of revised inputs remain manual. Publication releases only
shareable evidence and rationale, with any limits on independent replay stated explicitly.

An inline comparison can register a [coverage gate](usage.md#gate-outcome-judging-on-comparable-coverage)
in `Recipe.comparison.gate`. The study supplies distinct prejoined pairs, normalized identities,
coverage groups, and the feasibility rules. Recipe lock records the inline source content hash;
replay preserves all pair rows, and the artifact approval binds the recipe hash and task digest,
which includes the registered rules and external input hash declarations. This contract keeps
join and identity normalization outside Kestrel. Gated comparisons use expert review rather
than agent execution.

The comparison review service builds separate eligibility and outcome scopes over the same pair
evidence. Both eligibility surfaces check excerpt attribution to each side. Model labels remain
provisional because attribution does not establish a semantic match. Coverage uses the chosen
eligibility submission and counts each group at most once for confirmed coverage and the optimistic
upper bound. The review store pins the audit, eligibility submission, and scoped evidence in the
package manifest. The shared judge entry point reconstructs that scope and refuses outcome dispatch
until confirmed group coverage reaches the registered minimum. Below that minimum, the package
still records coverage but contains no outcome rows. The outcome submission's denominator counts
scored pairs rather than coverage groups. The comparison path without a gate retains its existing
rubric and review behavior.

Kestrel owns the link between scientific intent, evaluation evidence, and the decision to
adopt a change. It maintains evaluation schemas, a lightweight runner for local grading and
replay, and review records. Existing harnesses execute pipelines, and external optimizers
propose changes. The consuming project owns scientific inputs, domain graders, and agent
implementation. The scientist owns evaluation and variant approval. See [extension points](#11-extending-today) for adapter interfaces, and
[invariants](#7-invariants) for data and execution boundaries. In particular, the `TaskInput`
projection omits references and grader specs but does not isolate the process or filesystem.

In the sections below, **[built]** denotes implemented behavior, **[planned]** denotes future work,
and **[open]** denotes an undecided design.

## 0. Terminology

- **Designer** [built] (`kestrel.designers.EvalDesigner`; pre-M1 name `BaselineAdapter`,
  kept as a deprecated alias in `kestrel.baselines`): any system that turns a `DesignRequest`
  into an `EvaluationArtifact` (Kestrel's builder, a coding agent, an LLM prompt, a human expert
  import, Benchmark-Agent output, a rule-based fixture).
- **Agent under test (AUT)**: the scientist's agent that the designed evaluation is for.
- **Variant**: a modified copy of the AUT used as a measuring instrument: *mutated* (defect
  injected), *ablated* (component removed), or *improved* (e.g. an EvoSkill output).
- **Recipe** [built, M3: `kestrel.recipe/v1`]: a replayable build description (sources pinned
  to commit SHAs with file and row hashes, filters, perturbations, sandboxed python steps,
  mappings, graders). The recipe, not the agent that wrote it, is what makes an artifact
  reproducible.

## Bring your own harness

Kestrel owns the scientific evaluation: versioned requests and artifacts, recipe replay and
provenance, deterministic grades, mutation testing, suite execution, and review policy. The base
install requires neither an agent framework nor a model client. The `[builder]` extra provides
LDP/Aviary as the optional default for researchers who need a designer.

- An **external designer** can use the shared deterministic Hub and verifier CLI tools
  (`kestrel hf discover|search|card|sample`, `kestrel recipe check --json`, and the portable skill
  from `kestrel designers skill`) to draft a `kestrel.recipe/v1` file for operator-controlled
  locking, replay, and review. `kestrel bench` loads the resulting artifact through `recipe-import`.
  External proposers inspecting development runs should read only a `kestrel.dev_feedback/v1`
  projection (`kestrel runs feedback`), which omits held-out cases, held-out variants, raw agent
  outputs, and raw metric `evidence` payloads. A trusted in-process designer can implement
  `EvalDesigner` and supply a registry to `run_bench`.
- An **external AUT** keeps its existing harness and connects through `AgentUnderTest`; the
  runner passes `TaskInput` and receives `AgentResponse`. The projection omits the reference
  and grader fields but does not isolate the agent's process or workspace.
- An **external executor** can keep control of a research loop. The native static runner is
  built; grading imported episode evidence is proposed below. No external executor export is
  implemented.

The [Pi-in-Zed walkthrough](usage.md#bring-your-own-designer-pi-in-zed) uses files and the CLI.
Its offline steps run without a model client.

An optional MCP transport remains open. Consider it only when a client needs discovery or
cannot use the CLI. Limit it to schema discovery and declarative replay against configured
sources and operator-owned paths. A transport must reject arbitrary paths, Python steps,
provider calls, approval writes, and access to held-out evidence; it provides no isolation by itself.

## 1. Where we are vs. the target

| | v0.1.0.dev0 [built] | Target [planned] |
|---|---|---|
| Designer | Rule-based selection from task pools, recipe import, and the optional builder agent (Aviary and LDP). | — |
| Data | Recipe replay from pinned Hugging Face commits, inline rows, or local flat files and multi-file `bundle_dir` case bundles (`kind: local`). | Additional remote connectors. |
| Counterfactual & synthetic | Paired counterfactual perturbation steps (`op: counterfactual`) with parent lineage and paired reports (`kestrel.counterfactual_report/v1`); audited synthetic-fixture builder (`spec -> generate -> verify -> review -> lock`) with paid-API caps and model-free locked replay. | Automated multi-run longitudinal calibration. |
| Untrusted code | sandbox: Seatbelt backend (tested on macOS), Docker backend (command line tested; never executed: no Docker here), refusing `NullSandbox` otherwise | — |
| Agent input | text description + static `AgentSpec` (component inventory, adapter handle hidden from designers) | evaluate intermediate artifacts and ordered episode evidence |
| Variants | 16 scientist-approved variants (mutated/ablated/improved/neutral) proposed deterministically from the toy AgentSpec; direction-aware detection | variants for real agents (Edison `environment_config`, CLI config, EvoSkill) |
| Metrics | 36 built-in (26 core, 5 request, 5 user) + `accept.*` from acceptance criteria + `MetricProfile` additions/thresholds; AUT `aut.*` resource metrics are a separate dimension from designer `eff.*` | judge-based and expert-calibrated metrics |
| Agents | Python object, LDP; Edison named-job and Kosmos chat AUTs (mostly offline coverage); AUT usage snapshots and read-only Edison usage mapper | controlled live adapter checks and sandboxed CLI coding agents |
| Grading | Deterministic task grades and separate post-run expert and model rubric results. | Researcher-guided rubric drafting and expert calibration. |

`kestrel-composer-v0` reads tags that humans put in the case file; it does not interpret the
request, find data, or write tasks. Results where it beats the template are true by construction
and are **not** evidence for the Kestrel method.

### Development search and confirmation

The [GEPA adapter](../src/kestrel/integrations/gepa.py) evaluates one text artifact at a time
through caller-owned development callbacks. Each callback returns `MetricResult` values; the
adapter projects only declared checks and reviewed corrections. Every minimum must pass for a
case to receive reward `1`. A missing or failed check earns zero reward without converting an
unavailable grade to a scientific failure. GEPA can still rank candidates with failed cases;
its ranking is separate from the scientist's acceptance rule.

The [offline comparison](usage.md#offline-prompt-improvement-with-gepa) uses pinned
`PipelineManifest` instructions, `build_stage_task`, `EvaluationArtifact`, and
`HandoffManifest`. It retains original metrics, run records, and candidate history. There is no
new pipeline format or optimizer worker. Real confirmation requires separately controlled
inputs, graders, and execution. Restricting the adapter's case map is an interface boundary,
not filesystem isolation. `kestrel bench run --split dev` now filters execution, `run.json`, and `inputs/variants/` snapshots
to development variants only, and `kestrel runs feedback` exports a dev-only `kestrel.dev_feedback/v1`
packet. These are interface boundaries rather than filesystem isolation; keep confirmatory suites
in a separately permissioned workspace.

### Closed-loop readiness

| Capability | Evidence in the checkout | Gap and priority |
|---|---|---|
| Static design and execution | [`EvaluationArtifact`](../src/kestrel/models/artifact.py), [`arun_artifact`](../src/kestrel/execution/runner.py) and `EvalDesigner` support independent tasks. `tests/test_models.py` and `tests/test_designers.py` exercise local inputs and recorded responses. | Keep the static contract. A final-response wrapper can grade a final deliverable but cannot establish which observations informed decisions. |
| Sources and replay | `RecipeSource` supports pinned HF files, inline rows, and local flat files or multi-file `bundle_dir` case directories (`kind: local`); `TaskPool` reads local structured pools. `test_recipes.py`, `test_counterfactual.py`, `test_hf_discovery.py` and `test_sandbox.py` cover recorded sources and local checks; Docker invocation is covered without executing Docker. | Keep local bundles under operator control. Hashes establish identity, not data rights, measurement validity or OS isolation. |
| Episodes | [`KestrelTaskEnv`](../src/kestrel/integrations/aviary_env.py) records tool arguments instead of executing scientific tools. `test_aviary_integration.py` uses a scripted agent. `LDPAgentUnderTest` returns step count and submission status, not the trajectory. `ArtifactTaskDataset` maps ungraded scores to zero reward; the static LDP wrapper can return an empty answer after a capped rollout. | First import one bounded episode, retain missingness and distinguish truncation from an agent decision. Defer a native scheduler. |
| Adapters and telemetry | `EdisonAgentUnderTest` submits named jobs; `KosmosAgentUnderTest` uses Aries chat. `test_edison_aut.py`, `test_kosmos_logs.py` and `test_execution_graph.py` cover fake clients or recorded/synthetic data. The documented Edison ping establishes a narrow live path. | Neither provider path verifies live stage portability, guaranteed cancellation or complete action–observation capture. Provider usage polling cannot enforce experimental budgets. |
| Pipelines and study state | `PipelineManifest`, `build_stage_task`, `StageGraph` and `HandoffManifest` support packaging and file-level splices. `test_pipelines.py` checks standalone export, handoffs and fake Kosmos upload; synthetic tests check public task projection and evidence extraction. | Generation of executables from objectives, conditional loops, resumable scientific state and approvals for external actions are missing. Start with one external loop and reuse handoffs. |
| Grades, outcomes and improvement | `GraderSpec`, `MetricProfile`, `accept.*` and `kestrel.rubric/v1` cover task grades, acceptance checks and separate review. `test_graders.py`, `test_metrics.py`, `test_variants.py` and `test_stages.py` use fixtures. `stages decide` applies an ε rule to point estimates, not a statistical non-inferiority test. | Enforce split isolation outside the runner before confirmation. Calibrate review independently and add trajectory grading for a concrete construct. GEPA text search is tested on a scripted fixture; broader skill optimization is deferred. |

## Agent-assisted studies [planned]

The [synthetic evidence-extraction check](usage.md#synthetic-evidence-extraction-check) exercises the
execution and scoring boundary before study tooling is added. The runner sends a `TaskInput`
containing the source passage to a deterministic extractor. The example freezes its JSON
output using `kestrel.stage_graph/v1` and `kestrel.handoff/v1`, then scores the frozen file
using the reference from the evaluation artifact. An Aviary test checks the same public task
projection and submission interface. These checks cover what is passed to the agent, not
filesystem isolation or the evaluation designer's view.

A scientist can start or resume a study in ordinary workspace chat. The agent selects an
intake skill from the request, asks for missing inputs, and proposes a study record containing
an objective, source references and permissions, decisions, and unresolved questions. A new
conversation does not imply a new study. If the workspace context is ambiguous, the agent asks
which study to use. The study record, not the chat transcript, is the durable state. Structured
question cards can follow if ordinary messages are insufficient.

The agent can map an existing pipeline or draft a new one, design evaluations, run authorized
development checks, and propose an edit with a rationale and diff. Chat has one user-facing
surface, but tools receive different inputs: the evaluation designer sees the portable task
contract and cleared development material, not candidate harness prompts, traces, outputs, or
reserved labels; the optimization tool can see development failures and resource use but cannot
change the locked grader or inspect held-out material. A harness snapshot can inform adapter
binding without being supplied to the designer. The backend enforces these boundaries. The
scientist owns approvals, locks, paid-run authorization, and reference corrections.

### Pipeline, evaluation, and validation templates

YAML is useful for short, human-edited manifests because a stage or handoff change can be
reviewed as a small diff. Use a JSON-compatible subset and reject duplicate keys. Versioned
Pydantic schemas define the contract independently of serialization. Resolved run inputs and
results use JSON, with checksums for referenced files. Skills guide agent behavior; they are not
executable pipeline definitions. Reuse the linear `kestrel.stage_graph/v1` and checksummed
handoffs for the first pilot. Bind harness-specific execution separately. A checkpoint can be
observed if it exposes an output; it is independently runnable only if the harness can consume
the declared handoff. A general graph executor is deferred until a study requires one.

Templates are reusable starting points. A recipe records how a specific evaluation was built,
including source versions, selection, transformations, scoring, and provenance. The proposed
catalog contains three composable template families:

| Family | Responsibility | Candidate templates |
|---|---|---|
| Pipeline | Declare stages, dependencies, artifacts, and checkpoints. | Literature to structured database; data ingestion and harmonization; candidate discovery and prioritization; reproducible computational analysis; hypothesis generation and evidence synthesis; design–build–test–learn; model training and validation; result verification and replication. |
| Evaluation | Define the skill, observable evidence, scoring, and limits of the score. | Literature retrieval; screening and classification; evidence extraction; entity resolution; scientific normalization; source-grounded verification; scientific computation; hypothesis evaluation; experimental prioritization; model generalization. |
| Validation | Test a measurement claim with a controlled comparison and an audit. | Grader mutation; metamorphic invariance; capability intervention; difficulty ladders; reliability and ranking stability; benchmark contamination checks; expert-audit calibration; predictive validity. |

A template declares input formats, sources, tools and constraints, upstream dependencies,
required evidence, named output artifacts and their schemas, scientific invariants, and known
failure modes. An evaluation template links these to deterministic checks, judge or reviewer
criteria where needed, and conditions under which an outcome is ungraded. A validation template
identifies valid mutations or transformations, what must stay fixed, expected responses and
negative controls, and how to audit the result. A study supplies source permissions, case splits,
scoring and acceptance rules, and reviewer instructions. For novel hypotheses, a rubric can
assess evidential support, methodological quality, and falsifiability; empirical correctness
remains unknown until there is evidence.

### Foundations and records

Use Aviary `Environment` and `TaskDataset` for task interaction and LDP for Kestrel chat and
compatible agents. [`ArtifactTaskDataset`](../src/kestrel/integrations/aviary_env.py) already
exposes artifacts to Aviary. Kestrel owns study records, recipe provenance, handoffs,
comparison rules, and review. External systems implement the Kestrel runner contract and need
not use LDP. Review the exact LAB-Bench 2 and BixBench 3 revisions for patterns in case
packaging, tool constraints, grading, and trajectory capture before adopting their interfaces.
The Aviary checkout has Hugging Face-backed loaders; that does not establish compatibility
with those specific benchmark revisions. Keep the pinned, hash-checked recipe path for benchmark inputs. Start with approved local
tables, supplements and source documents. Normalize units and row identifiers while retaining
original bytes, measurement conditions and lineage. For a connector, snapshot query parameters,
tool version, response bytes, timestamps, source permissions and digests; ingest through the
same verifier and human review. Keep hidden observations and licensed corpora out of agent
workspaces, tool caches and telemetry. Keep untrusted transformations sandboxed. Add a reusable
local-file source or connector only when the first study cannot use pinned inputs safely
through existing entry points.

Save the allowed study context, artifact and recipe versions, proposed edits and rationale,
approvals and rejections, resolved run configurations, results, and human corrections. Preserve
null and failed attempts and distinguish missing observations from zeros. These records may
support future training of a pipeline or eval designer if source rights and training consent
permit it. Training permission is separate from study participation. Any training export must
exclude confirmatory holdouts and preserve project or source-family grouping across splits.
A stage-improvement study does not provide examples of designing whole pipelines from scratch.

## Closed-loop evaluation [proposed]

The same objective can yield three distinct instruments. **Atomic tasks** reuse `EvaluationArtifact`, `TaskInput` and the static runner for bounded evidence, constraints or prediction checks. **Sequential evaluations** measure actions conditional on prior observations; grade intermediate artifacts and the whole episode from an independently captured record. **Prospective validation** links a frozen recommendation to a later independently obtained measurement. Pending, failed and unavailable outcomes remain visible. Passing one level does not validate the next.

For an imported episode, Aviary `Environment.reset`/`step` and `TaskDataset` can own initialization and interaction; LDP `RolloutManager` and callbacks can capture steps for compatible agents. Conventional policies and bring-your-own harnesses can emit the same evidence without LDP. Kestrel validates records and binds them to frozen grading, split and reporting rules. Keep `AgentUnderTest` unchanged: a final-response wrapper can evaluate final output but cannot establish observation order, resource debits or termination. Revisit an optional episode driver only if another harness needs common scheduling or approval behavior. Do not store the authoritative trajectory in `AgentResponse.metadata`.

The exchange should identify the objective and case, environment and data digests, initial-state reference and seed, policy/tool versions and ordered actions, observations, decisions and artifact references. Record quantities and units, remaining budget, invalid or failed attempts, and termination reason (acceptance, voluntary stop, limit or failure). An evaluator-owned ledger may reference hidden state; the agent sees only what it was permitted to observe at each step. Persist partial records after interruption. Replay recorded actions against the pinned initialization where possible, and regrade saved evidence without rerunning the policy. Replay does not imply regenerating stochastic decisions or repeating a physical measurement. Document limits when a service or state cannot be reproduced.

| Environment | What it can establish | Limit |
|---|---|---|
| Historical lookup | Adaptive choice within a documented panel of comparable recorded actions with outcomes revealed on demand. | No outcomes for unobserved actions. Audit units, conditions, replicates, selection and time of reveal. A fixed trajectory supports analysis of that trajectory, not counterfactual policy ranking. |
| Validated surrogate | Performance inside a stated, independently checked simulation domain. | Separate fitting, surrogate validation and final policy confirmation data. Audit out-of-domain and optimizer-selected proposals; predictions are not measurements. |
| Synthetic | Known transitions, reproducible controls and deterministic software tests. | Supports plumbing and bounded measurement checks, not utility on real scientific work. |
| Prospective | Independently measured outcomes for approved proposals. | Requires expert governance and resources. Preserve pending outcomes and account for selective follow-up. Test rank transfer instead of assuming it. |

### Study state and pipeline construction [proposed]

Start with a pinned study manifest and linked records. The manifest identifies the objective, approved design-space revision, permissions, evaluation and pipeline versions, resource limits and split custody. Link hypotheses and revisions, proposals and observations (including nulls and failures), decisions with rationale, tools, artifacts, expert consultations, approvals, corrections and unresolved questions. A correction refers to the original rather than replacing it. Scientific state records what is known and approved; a trace records what happened; chat and short-term memory are neither authoritative nor sufficient to resume. If a harness supports resumption, validate the checkpoint, reconcile pending actions and prevent duplicate effects. Episode import does not require resumable execution.

Separate four responsibilities: (1) draft a reviewable specification of typed inputs, outputs, tools, constraints, state and stop rules; (2) bind it to a reviewed implementation with pinned models and tools; (3) execute in an external runtime under explicit approvals; (4) evaluate and improve the frozen system independently. Package instructions and requirements with `kestrel.pipeline_package/v1`; keep loop conditions, checkpoints and tool implementations in the benchmark harness, using existing handoffs where stage splicing matters.

Keep study data, permissions, environments, graders, constraints, and baselines in the consuming workspace. Separate reference policies and experimental adapters from graders. The consuming benchmark should retain its own entry point for execution and scoring; Kestrel owns the reusable evaluation contracts.

### Scientific durability and execution recovery

A durable runtime can resume work; a scientific record lets a reviewer reconstruct what was known, what changed, and why a result was accepted. Keep the Python API, CLI, and versioned Kestrel records authoritative for evidence and decisions. A Pi Durable extension can supply tools, waits, and a projected study view. Its registry, task state, transcript, and document database remain runner-owned; a study must still open without them. See the [pinned Pi Durable specification](https://github.com/earendil-works/pi/blob/v1.7.0/packages/durable/docs/spec.md) and [recovery probe](integration-experiments.md#pi-durable-recovery-probe).

| Runtime abstraction | Scientific use and boundary |
|---|---|
| Versioned, extensible document | Store draft questions, review queues, or compact views of a study in the runner. Put authorized source IDs, versions, evidence digests, and reviewer decisions in Kestrel records, with typed project extensions and explicit migrations where needed. Allow drafts to change; retain locked snapshots and corrections as linked revisions. |
| Atomic commit and checkpoint | A host can atomically link its receipt, task checkpoint, and pending review in one store. File writes, remote submissions, and Kestrel review actions cross that store's transaction boundary. Checkpoint intent, use a stable operation ID, verify the external receipt, then commit the outcome. If completion is unknown and no receipt or idempotent provider lookup is available, surface the uncertainty rather than retrying blindly. |
| Durable task and signal | Park a stage while waiting for an authorized result or scientist review. A signal is a delivery mechanism; the host must authenticate the sender, and acceptance must bind the exact artifact, grader, comparison rule, and decision scope. Resuming a task does not authorize promotion or a change to the registered rule. |
| Conversation fork and historical document view | Explore a new hypothesis, grader, or stage variant from a pinned parent. Record the parent artifact and split exposure, preserve the baseline, and authorize the child independently. A rewindable conversation is neither scientific rollback nor isolation: external files, permissions, provider outcomes, and previously seen evidence do not rewind. |
| Minimal extension surface | Prefer a task wrapper that uses existing handoff, review, and reporting entry points to a new storage abstraction or workflow engine. Pin extension versions for runs that need replay; mutable tools and prompts are useful during design but must not alter a frozen comparison. |

For a cross-runtime handoff, first reuse `kestrel.handoff/v1`, evaluation artifacts, and review decisions. Add a narrow operation-to-receipt binding only if an interrupted workflow cannot otherwise be reconciled. Keep only authorized references in runtime state; do not copy hidden grades or restricted evidence into transcripts, forkable documents, or telemetry. Full study branching and a new event store remain proposals until users need a decision that existing records cannot reconstruct.

## 2. Target data flow

```mermaid
flowchart LR
    SCI([Scientist]) --> REQ[DesignRequest + AgentSpec<br/>intent, capabilities, components, tools, I/O]
    REQ --> DES
    subgraph DES[Designers]
        K[Kestrel builder: LLM + verifier]
        CA[Coding agents: Claude Code / Codex / Pi<br/>same model]
        GL[Generic LLM prompt]
        EX[Expert import]
        BA[Benchmark-Agent import]
        NL[Non-LLM: random / stratified / as-is]
    end
    SRC[(Sources: HF at pinned rev · Aviary loaders ·<br/>ToolUniverse · local pools)] --> DES
    DES --> ART[EvaluationArtifact + recipe]
    ART --> VAL[Deterministic validation]

    REQ --> PROP[Variant proposer<br/>from component inventory]
    PROP --> APP([Scientist approves variants<br/>+ expected effect/direction])
    APP --> VAR[Variants: mutated · ablated · improved<br/>subset held out from designers]

    AD[Agent adapters<br/>Python · LDP · Edison job · sandboxed CLI] --> RUN
    VAL --> RUN[Run AUT and variants, grade]
    VAR --> RUN
    RUN --> MET[Metrics: core + request + user profile]
    VAL --> MET
    MET --> OUT[run.json + report.md]
```

Built today: REQ with `AgentSpec`, the rule-based/import designers (generic-llm only with
recorded replies), VAL, the deterministic variant proposer + approval file + log, RUN with a toy
agent and Python/LDP adapters, core/request/user metrics with profiles, OUT, and the builder
path of §3. Edison named-job and Kosmos chat adapters are built, with mainly offline coverage.
LDP chat is built with scripted tests; Pi RPC is tested against a fake. Other non-LLM/retrieval
designers and sandboxed CLI AUT adapters remain planned.

## 3. Builder agent [built]

```mermaid
flowchart LR
    REQ[Request + AgentSpec] --> B
    subgraph B[Builder agent: LLM in an Aviary Environment]
        T1[hf_search · read card · license · schema · sample rows]
        T2[ToolUniverse / database APIs]
        T3[write code, run in sandbox]
    end
    B --> RC[Recipe<br/>pinned revisions, filters, mappings, graders]
    RC --> SBX[Sandbox executes recipe<br/>host allowlist · read-only data · no secrets · no remote code]
    SBX --> CAND[Candidate tasks + lineage]
    CAND --> VER[Deterministic verifier<br/>license · dedup · leakage · split · schema · grader semantics]
    VER --> GATE([Scientist review gate: licenses, grading changes])
    GATE --> ART[EvaluationArtifact + replayable recipe]
```

Principles:
1. **Models propose; code verifies.** All guarantees (provenance, license, dedup, leakage,
   split, pinned revisions) are enforced by deterministic code the agent cannot skip.
2. **Grounded over generated.** Prefer tasks derived from real sources: retrieved/computed
   answers, programmatic perturbations of real items (remove a control, flip a finding's
   direction), extraction from papers. From-scratch generation is optional, off by default,
   labelled `generated`, and needs expert review before counting as ground truth.
3. **Recipes are the artifact of record.** Rerunning a recipe (without the agent) must
   reproduce the same tasks.
4. **Generator, judge, and AUT should be different models** (avoid self-grading).
5. **Generated code is untrusted**: sandbox only (see invariants); HF loads never enable
   `trust_remote_code`.
6. Reuse upstream: HF `HfApi`, `aviary.labbench` and other Aviary loaders, ToolUniverse for
   scientific database access. Kestrel adds provenance, verification, and reproducibility.

### 3.1 What exists (M3)

| Piece | Module | Status |
|---|---|---|
| Sandbox protocol, `NullSandbox` (refuses), Seatbelt + Docker backends | `sandbox/` | built; Seatbelt tested on macOS; Docker untested (no Docker on the dev machine) |
| `HFClient` protocol; `RecordedHFClient` (offline fixture); `LiveHFClient` (host allowlist, Xet off, no token, byte cap) | `recipes/hf_client.py` | offline tests use a recorded client |
| Recipe schema, lock, replay (cache-first, pinned, hash-verified, deterministic) | `recipes/models.py`, `replay.py`, `steps.py` | built + tested; `kestrel recipe lock\|replay` |
| Deterministic verifier + review gate | `recipes/verifier.py` | built + tested; `kestrel review show\|approve\|reject`; gate enforced in `bench` and `run-agent` |
| `repro.recipe_replay_reproducible` | `metrics/builtin.py` | built (needs `bench run --hf-cache`) |
| `recipe-import` designer (replayed + reviewed artifact from `<imports>/recipe/<case>/artifact.json`) | `designers/adapters.py` | built |
| `BuilderSession` (tools, budget, log), `BuilderEnv` (Aviary), `ScriptedBuilderAgent` / live `SimpleAgent` (LDP), `KestrelBuilderDesigner` | `builder/` | built; offline tests use scripted episodes |
| Deterministic Hub discovery (`hf_discover`: structured tag filters, counted prefilter stages, whole-word ranking, card/file risk flags; pinned parquet-conversion branch for script-only repos) | `recipes/hf_discovery.py`, `recipes/hf_client.py`, `builder/core.py` | built; offline tests use synthetic Hub metadata |
| Local flat files, multi-file `bundle_dir` sources, `CounterfactualStep`, and paired reports (`kestrel.counterfactual_report/v1`) | `recipes/bundles.py`, `recipes/counterfactual.py`, `reports/counterfactual.py` | built + tested (`--allow-trusted-callables` opt-in; offline examples in `examples/counterfactual_example.py`) |
| Audited synthetic-fixture builder (`kestrel.synthetic_spec/v1`, `kestrel.synthetic_build/v1`, review export, model-free lock) | `synthetic/models.py`, `synthetic/builder.py`, `reviews/service.py` | built + tested (paid-API opt-in + USD/wall caps; offline examples in `examples/synthetic_example.py`) |
| Source-discovery quality vs retrieval baselines | — | planned (no interfaces yet) |

Flow: `BuilderSession` gets `request.designer_view()` + `DesignContext` only. Its tools are
`hf_discover`, `hf_search`, `hf_read_card` (branch allowed; returns the resolved SHA, card/file risk flags, and a pinned parquet-conversion branch for script-only repos), `hf_sample_rows`
(SHA only; row/byte budget), `run_python` (sandbox), and `submit_recipe`, which parses, pins,
locks, dry-replays, and verifies, then stores the recipe. It never produces the artifact. After
the episode, `KestrelBuilderDesigner` replays the stored recipe offline (`replay_and_verify`),
which yields the artifact of record. It records the builder's `GenerationRecord` (models,
prompt id + sha256, sampling, cost, steps) and `extra.builder` (tool-call log, violations,
contacted hosts, model separation). Budgets (steps, USD via `lmi` cost tracker, tokens, wall
time, rows, bytes, submissions) are checked before every tool call; exceeding one ends the
episode with `stop_reason`. A tool call carrying `trust_remote_code` is refused and logged.

Verifier outcomes: `failed_checks` lead to `rejected` (not approvable): missing tasks, recipe
hash mismatch, unpinned/unlocked source, missing split or license, a claim of
`preserves_source_semantics` that the recipe contradicts or cannot document, ground-truth
structure, verbatim answer leakage. `open_items` lead to `needs_review`: license off the
allowlist, declared grading change, `generated` source, a build that dropped > 50% of rows,
near-duplicates. With neither, the status is `verified`. The gate runs `verified`, and runs
`approved` only when an `expert:<handle>` decision covers exactly the current open items and
task digest. The Python execution functions do not call `review_gate`; callers must apply it
before execution. A submitted artifact's review fields do not establish who verified or
approved it. For untrusted submissions, replay under operator control and record approval
against the resulting digest. Replay itself raises on undeclared reference changes by any step, unknown
perturbations, hash mismatches, or python steps without a sandbox. Its checks reuse
`validity.py`, so recipe artifacts pass those integrity metrics by construction (regression
checks, not evidence).

### 3.2 Sandbox decision

Options checked (2026-11-16):
- Aviary has no general sandbox. `aviary.envs.notebook` (`env.py::start_container`) runs Docker
  through `aiodocker` with a writable `work_dir:/workspace` bind, and sets no `NetworkMode`, no
  read-only mounts, and no limits. Its non-Docker path is an unisolated local Jupyter kernel.
- Inspect AI's `local` sandbox is a host subprocess with no isolation. Its `docker` sandbox is
  compose-based and heavy (`network_mode: none`).

Decision: a minimal own runner behind a `Sandbox` protocol (`sandbox/base.py`). Kestrel needs
exactly one primitive: run a stdlib-only Python file over read-only inputs and get back checked
output files. Depending on Inspect for that is disproportionate, and Aviary's container is not
isolating.
- `docker` (preferred): `--network none`, `--read-only`, inputs and code `:ro`, a single
  writable output mount, `--cap-drop ALL`, `no-new-privileges`, `--pids-limit`, memory = swap,
  `--cpus 1`, ulimits, user `nobody`, no host environment. The image should be pinned by digest.
- `seatbelt` (macOS fallback, best effort: `sandbox-exec` is deprecated by Apple): deny-default
  profile. Exec is allowed only for the interpreter binary, and fork is not allowed at all. Reads
  are limited to the interpreter prefix, system libraries, and the job's input and code copies;
  `stat` is allowed only on their ancestors. Writes go only to the output dir. There is no
  network rule. The code runs with `python -S -s -B`, empty env, `RLIMIT_CPU/FSIZE/NOFILE/CORE`,
  a wall clock enforced by killing the process group, and an RSS watchdog for memory.
- `NullSandbox` is the default when neither works. It raises; there is no in-process or
  plain-subprocess fallback.
- In all backends, outputs are checked by trusted code: symlinks, hard links, and special files
  are rejected, file count and total size are capped, and outputs of failed runs are discarded.

The sandbox has no network. Trusted Kestrel code fetches pinned files (`LiveHFClient`) and
mounts them read-only.

## 4. Core objects [built unless noted]

```mermaid
classDiagram
    class DesignRequest {
      case_id, split: dev|heldout
      provenance
      intent
      agent: AgentDescription
      available_datasets, available_tools
      required_capabilities[]
      constraints, acceptance_criteria
      target_num_tasks
    }
    class AgentSpec {
      components: skills, tools, prompt files, subagents, phases
      adapter handle (hidden from designers)
      claimed capabilities
    }
    class Variant {
      kind: mutated|ablated|improved|neutral
      expected_effect: capability + direction
      split: dev|heldout
      status, approved_by (logged)
    }
    class EvaluationArtifact {
      constructs[], tasks[], sources[]
      selection, generation, known_gaps
      recipe: RecipeRef, review: ReviewRecord
    }
    class EvalTask {
      task_id (content hash), prompt, context, options
      reference (hidden), grader, source lineage
    }
    DesignRequest "1" o-- "0..1" AgentSpec
    AgentSpec "1" o-- "*" Variant
    EvaluationArtifact "1" o-- "*" EvalTask
    EvalTask ..> TaskInput : projected (no reference/grader)
    TaskInput ..> AgentResponse : agent.run()
```

| Object | Meaning |
|---|---|
| `DesignRequest` | One evaluation-design case (`kestrel.design_request/v2`): intent, agent description + optional `AgentSpec`, datasets/tools, capabilities, constraints, acceptance criteria (with a `check` they compile to `accept.*` metrics; without one they report `missing_label`), split, provenance |
| `Capability` | One thing to measure; `construct_kind` (reasoning, recall, coding, tool_use...) and tags |
| `EvaluationArtifact` | The designed evaluation: constructs, tasks, sources (URI, revision, license), selection record incl. excluded items with reasons, generation record, self-reported gaps |
| `EvalTask` | One task with content-derived id, hidden reference, grader spec, source lineage, transformations |
| `TaskInput` / `AgentResponse` | What the AUT sees / returns. Optional `trace` is a **small index** (ids, lengths, paths) [built for Kosmos]; full `agent_state` stays on disk. `artifacts` [planned]. AUT resource use is `UsageSnapshot` (`kestrel.usage_snapshot/v1`) on `AgentRunResult`, not on the designer `GenerationRecord` |
| `UsageSnapshot` | [built] provider-neutral tokens/cost/time for the **agent under test**. Unknown is `null`, never zero. See `docs/usage.md`. |
| `GraderSpec` | Exact, multiple choice, numeric, keyword rubric, tool-call predicate, and AST-only code checks. The in-run judge and human kinds report `ungraded_requires_judge`. Post-run submissions are separate records and do not rewrite `TaskResult`. |
| `DataSource` | where tasks came from, with revision and license |

Provenance values: `synthetic_fixture` (maintainer-written test data; never used by fellows),
`public_dataset`, `expert_authored`, `real_permissioned`, and `generated` [built: a `generated`
`DataSource` must carry `GeneratorInfo` (model, prompt id, seed); unreviewed generated tasks are
counted by `integrity.generated_unreviewed_rate`].

## 5. Execution, variants, and the scientist in the loop

```
agent spec (components) + request capabilities
   → Kestrel proposes variants, each a testable hypothesis:
        "removing skill X should reduce capability Y"   (degrade | improve | neutral)
   → scientist edits/approves (logged as a manual intervention)
   → approved variants run on the artifact; a held-out subset is never shown to designers
Δ = mean(AUT) − mean(variant) on paired tasks, bootstrap 95% CI
```

- Built: `Variant` / `VariantSet` (`kestrel.variant_set/v1`) with kind, expected effect
  (capability + direction), split, status; deterministic proposer from the AgentSpec
  (`kestrel variants propose`, no model); approval file + append-only `*.log.jsonl` of
  `ManualIntervention`s (`variants approve|reject|review`; `bench` refuses unlogged edits);
  `Mutation` kept as a variant operation (`Mutation.to_variant`).
- Built: direction-aware detection (`variants/detection.py`): paired Δ with bootstrap CI and a
  two-sided sign-flip test; outcomes `detected | missed | wrong_direction | false_alarm |
  no_false_alarm | no_data | error`; improved variants count as detected only when Δ is
  positive.
- Ablation knobs for real agents:
  - **Edison jobs** (per-call `runtime_config.environment_config`): `tool_names`,
    `prompting_config`, `llm_config`, `guidance_dag_overrides`, `data_storage_uris`. Verify which overrides
    the account is permitted to use.
  - **CLI coding agents**: config files (CLAUDE.md/AGENTS.md), skills folders, MCP tools,
    model flag.
  - **Improved variants**: EvoSkill programs (evolved prompt + skills).

### 5.1 AUT usage and watchdog [built: measurement + local soft stop; Edison LITERATURE ping 2026-11-17]

The evaluation builder's `BuilderBudget` / `BudgetMeter` still apply only to the designer
episode. AUT accounting is `kestrel.usage` (`UsageCollector`, `UsageSnapshot`, optional
`BudgetThresholds` on `run_artifact`). Reports keep quality metrics and `resource_use`
side by side; there is no default efficiency×quality score.

Read-only Edison mapping lives in `kestrel.integrations.edison_usage` (no `edison-client`
import). The M4 job AUT is `kestrel.integrations.edison.EdisonAgentUnderTest` **[built,
offline fakes; live LITERATURE usage ping 2026-11-17]** (`create_task` named jobs only).
Kosmos/Aries chat is `kestrel.integrations.kosmos.KosmosAgentUnderTest` **[built, offline
fakes]** plus a gitignored raw harvest (`kestrel.integrations.kosmos_logs`,
`data/kosmos_logs/{case_id}/{utc}/` unless `extra.complete_log_id` or `--run-id` is set).
`run_artifact` always wall-clocks, optionally collects usage,
watches `BudgetThresholds` (including `child_cost` when present, unsummed), and calls
`complete_log` when the AUT implements it. Paid Kosmos/Edison default to a **$5** AUT USD
cap (`--max-usd` / `usd_cap` / `KESTREL_AUT_MAX_USD`). Kosmos POSTs
`/v0.1/chat/{session_id}/interrupt` (Crow-UI stop) then `cancel_task` on this-project
children on a cap, timeout, or SIGINT/SIGTERM (Aries interrupt is the UI Stop control;
Crow trajectory cancel **observed** live; session-id `cancel_task` 404s and is unused).
After dispatch returns the authoritative session ID, `run-agent` atomically writes
`monitor.json` in the complete-log destination before it polls and prints the IDs and state path.
`kestrel kosmos monitor --state PATH` uses that exact receipt, or accepts explicit session and
project IDs, a complete-log destination, and both caps. It persists observations to the same state
file, polls only session and project endpoints, and harvests the conversation across Edison
continuation pages in chronological order without duplicate message IDs. The local monitor
wall deadline covers both polling and harvest; it preserves observations already collected and
does not imply remote termination. Posted USD is a lower
bound: it counts the requested Aries `cost_usd` and unique execution rows for children returned
by `get_tasks(project_id=...)`, excluding `subagent_*` and unlinked executions.

The optional `kestrel.integrations.sql_usage` collector reads posted LLM events for one
execution ID in a bounded read-only transaction. Edison and Kosmos AUTs can poll it alongside
the API and apply the existing soft stop if observed SQL USD alone exceeds the cap. The SQL
snapshot remains separate from the API totals because source parity and exact child linkage
have not been verified.

The wall watchdog leaves the result incomplete and records the interrupt request and outcome.
Stable messages, missing children, local process exit, and interrupt HTTP 200 do not establish
completion. A sandbox claim belongs to the project and does not establish session activity.
`no_session` and `already_finished` describe the turn when observed, so Kestrel records them
separately from `stop_confirmed`. SIGKILL cannot run the shutdown handler. Kestrel cannot
guarantee a hard USD ceiling without incremental provider usage or provider-enforced request
budgets.
Details: `docs/usage.md`.

Pipeline stages bind `monitor.json` to the pinned package, stage ID, run ID, parameters, input
checksums, and upstream handoff digests before polling. An explicit continuation reuses the
session, project, and deployment after validating this binding against the requested stage
and the harvest IDs. Kestrel journals dispatch intent before sending because a lost response
does not establish whether Edison accepted the message. Both `monitor.json` and
`kestrel.pipeline_stage_run/v1` preserve per-segment observations and link resumed segments to
prior ones; provider spend remains cumulative. Local finalization uses the same handoff and
SHA-256 checks as foreground execution and does not infer provider completion. Resume and
post-monitor finalization are **[built, offline tests]** (see
[Recover a Kosmos pipeline stage](pipelines.md#recover-a-kosmos-pipeline-stage)).

#### Execution graph (`kestrel.execution_graph/v1`) [built, synthetic fixtures]

`kestrel.integrations.execution_graph` derives a redacted, provenance-linked execution index
from one harvested Kosmos directory, exposed by `kestrel runs execution-graph`. Usage membership,
conversation references, task parent fields, and span parent assertions remain distinct evidence;
shared usage and automatically emitted span parents do not prove dispatch. Missing or conflicting
execution costs remain null. Coverage and inference limits are described in `docs/usage.md`.
This execution graph is distinct from the scientific stage graph.

#### Child spans (`kestrel.child_span/v1`) [built, offline fakes]

AUTs label child `execution_id`s at dispatch. Kestrel core stores a generic envelope
(`execution_id`, optional `parent_id`, `role`, optional `unit_id` / `outcome` / times /
scalar `attrs`) and joins unique-by-`execution_id` usage rows to those spans
(`join_spans_to_usage`). Allowed `role` strings live on `AgentSpec.span_vocab` (Kosmos
adapter may suggest `extract`, `verify`, `deep_dive`, `paperqa`). Out-of-vocab roles
become `unknown` plus `attrs.role_original`. Unknown role is valid. A missing span is
unlabeled, not $0; missing usage stays `null`. `subagent_*` is never added. Parent
session rows are not children unless a span was emitted for them. `kosmos_logs` still
does not infer scientific stages from Edison usage records. `SpanLog` writes `spans.jsonl` under
the complete-log dir; the manifest holds counts and USD coverage only.

Kosmos **[built, fakes]**: local file attachments (`store_file_content`, `data_storage_ids`;
paths not copied into the chat prompt). Unique-`execution_id` USD cap and `aut.cost` for this session plus
this-project children (`subagent_*` / sibling persona sessions are excluded). `--cancel-when-child`
/ `--max-children`. Persona name is reused; each splice still creates a project.
`send_message channel=app wait=true` gets one proceed line, not a wall-clock wait.
Python-only child spans are `role=unknown` until structured `send_message.role`
or `kestrel_spans.jsonl` (prompt-addendum ingest).

Paid Kosmos on a consuming suite needs `--allow-paid-api` and a named cap. File-based scoring uses
`FileJsonScore` and `extra.score_fn`. A scorer's optional preflight validates the reference
binding before dispatch. On publication, Kosmos capture paths in the saved evaluation are
rebased to the archived directory so file scoring can replay after staging is removed.
No billing kill-switch: cancel cannot abort an in-flight token stream.

### 5.2 Spliced stages and non-inferiority [built, toy]

The splice loop is a Kestrel pattern: freeze stage *k* outputs, keep quality within ε of a
**working reference arm**, and require strictly lower `cost.amount` and/or `elapsed_seconds`.
Domain prompts, gold, and match rules stay on the consuming suite. Variant detection still
answers whether quality moved; this path answers constrained improvement. A working reference
is a working run, not scientific gold. See [Spliced stages](usage.md#spliced-stages-built-toy)
for commands and the decision rule.

| Piece | Status |
|---|---|
| `kestrel.handoff/v1` (producer, `stage_id`, `run_id`, input checksums, output name+sha256, `n_completed` / `n_pending`, scalar `extra`) | **[built]** (`kestrel schema handoff`) |
| `kestrel.stage_graph/v1` (ordered `stage_id`s, artifact path/glob, required `consumes`, `produces`, `epsilon`, `reference_run`, `resource`) | **[built]** (`kestrel schema stage-graph`). Suites without `stage_graph` stay valid (no stages). |
| Freeze/promote into gitignored `data/handoff_freeze/` and rewrite next `context.attachments` `{path, name}` | **[built, toy]** (`kestrel stages freeze\|promote`). Bodies are not git-added. Attachment paths stay stripped from Edison/Kosmos query text. |
| Non-inferiority (`accepted` / `rejected_quality` / `rejected_resource` / `no_data`) | **[built]** (`kestrel.stages.non_inferiority`; `kestrel stages decide`). ε is required; there is no silent 0. Null usage is `no_data`, never “cheaper.” No quality×(1/cost) product. |
| Two-stage echo/python AUT (write JSON ledger → promote → read attachment) | **[built, toy]** (`src/kestrel/examples/stage_splice/`, `tests/fixtures/stage_splice/`) |
| Repeated / multi-artifact `run-agent` (`--repeats`, repeatable `--artifact`, `kestrel.batch_run/v1`) | **[built]** sequential; `batch.json` means and spread; `--max-batch-usd` skips remaining |
| Freeze a harvested Kosmos pipeline stage | **[built, offline tests]** (`run-stage --finalize` for a stage-bound receipt with a verified handoff). |
| Isolation of development and held-out cases and variants | **[planned]**; split labels alone do not enforce isolation |
| Claim matching for file outputs and Pareto analysis | **[planned]** |

Do not treat a second scientific pipeline as a finished Kestrel product until it can bind this
graph without forking core.

## 6. Metric tiers

| Tier | Depends on | Examples | User can disable? |
|---|---|---|---|
| Core (fixed, versioned) | nothing | schema, duplicates, leakage, provenance, pinned sources, stable ids, offline-gradable | No: always reported, prevents cherry-picking |
| Request-driven | the request | capability coverage, recall-vs-requested-kind, tool compatibility | parameters come from request |
| User/agent-driven | scientist | chosen variants and expected effects, thresholds, acceptance criteria, weights | Yes |

Built: 36 metrics in `metrics/builtin.py` tagged by tier (26 core, 5 request, 5 user; M3 added
`repro.recipe_replay_reproducible` and bumped `integrity.answer_leakage_rate` to v2; AUT
`aut.*` resource metrics added as core in dimension `resource_use`);
acceptance criteria compiled to `accept.*` metrics (`metrics/acceptance.py`); `MetricProfile`
(`kestrel.metric_profile/v1`: extra metrics, disable non-core metrics, thresholds, weights;
core metrics cannot be disabled; `kestrel profile show`); `AggregationPolicy` is opt-in.
Pre-registration (`prereg.py`, `kestrel prereg init|lock|check`, `bench run --prereg`) locks the
suite fingerprint, variant set, threshold, held-out ids, arms, and profile hash before a study.

Metric status values: `computed`, `not_applicable`, `missing_label`, `error`. Nothing is
fabricated; no default single score.

For episodes, report scientific outcomes, constraints and investigation quality separately. Deterministic checks can verify units, allowed actions, resource accounting and evidence links; they cannot turn a prediction or an expert assessment into verified correctness. Grade intermediate decisions against evidence available at the time. Calibrate model judges against independently adjudicated cases before relying on them. Preserve unsupported, ambiguous, missing and ungraded observations and state assigned and graded denominators separately.

Start with outcomes in native units, constraint violations, assigned coverage and experimental attempts or cost at fixed budgets. Report time or attempts to acceptance with nonattainment visible, calibration when independent probability targets exist, and adaptation and repeatability across paired episodes. Hypervolume needs predeclared directions, scales and a reference point; regret needs an attainable comparator under the same information and budget. Report experiment counts, material use and experimental spend separately from inference cost, tokens, grader and designer spend, human effort and wall time.

### Evaluation evidence

An evidence type describes what supports a claim; a grading mode describes who or what makes the assessment. The taxonomy below guides study design; the evidence sidecar records external measurements without implementing all of these checks. It applies to literature synthesis, database construction, measurement extraction and normalization, metadata curation, computational analysis, hypothesis prioritization, and multistage workflows where comprehensive human answer keys may not exist. Modes are **D** (deterministic), **S** (statistical), **M** (model-assisted, calibrated), and **H** (human).

| Evidence | What it supports and where it stops | Assumptions and likely bias | How to check it; possible modes |
|---|---|---|---|
| Direct ground truth | Agreement with verified answers or measurements for the covered cases; it does not establish coverage of other cases or the quality of the investigation. | The target, units, conditions, and uncertainty must match; measurement error, selection, or a narrow answer key can distort agreement. | Audit provenance, tolerances, and alternate valid answers; remeasure or adjudicate a subset. D, S, H. |
| Partial ground truth | Correctness on audited cases, or an estimate for a defined population under a valid sampling design; it does not verify unreviewed items individually. | A usable sampling frame and known inclusion probabilities are needed for population estimates; easy-to-review cases and nonresponse can bias estimates. | Independently re-review a sample, report strata and missingness, and use design-weighted estimates and sensitivity bounds where warranted. D, S, M, H. |
| Source-grounded verification | Whether a claim, value, or attribution is supported by a cited source; it does not establish the source's truth or completeness of the search. | Sources must be accessible and in scope; selective citations, ambiguity, and shared extraction errors can hide defects. | Check excerpts in context against originals and use plausible wrong-source controls. D, M, H; S for sampled audits. |
| Scientific constraints | Consistency with declared biological, physical, mathematical, or statistical requirements; a consistent result can still be wrong. | The constraint must hold in scope; overly strict assumptions penalize valid exceptions and easy invariants can reward shortcuts. | Review derivation and test boundary cases, valid alternatives, and known violations. D, S, H. |
| Perturbation testing | Sensitivity to planted faults or known improvements and stability on neutral controls; it does not establish the frequency of real failures or full construct coverage. | The change must activate the intended effect without altering unrelated dimensions; designer-authored or unrealistic probes can favor one arm. | Independently verify activation, direction, severity and neutrality; confirm on held-out mechanisms or real regressions. D, S, M, H. |
| Independent replication | Whether an independent procedure reproduces a computational finding within a declared tolerance; it does not establish validity of shared assumptions or external generalization. | Inputs must be comparable and implementations sufficiently independent; shared code, data, or confounding can reproduce the same error. | Document lineage, blind to target values where possible, and compare methods and uncertainty as well as outputs. D, S, H. |
| Expert judgment | Structured assessment of investigation quality, evidential warrant, or usefulness for a stated decision; agreement is not proof of truth. | The rubric and expertise must fit the context; anchoring, identity cues, and disciplinary preferences can bias ratings. | Calibrate on separate cases, randomize and blind review where feasible, and retain disagreements and adjudication. H, S; M as a calibrated aid. |
| Prospective validation | Agreement with subsequently obtained independent outcomes or prediction of quality on genuinely new objectives; it does not establish causal benefit or usefulness outside the sampled setting. | Predictions, outcome rules, and follow-up must be fixed independently; selective follow-up and delayed or missing outcomes can bias results. | Timestamp and freeze the instrument, blind outcome assessment, compare to prespecified baselines, and account for incomplete follow-up. D, S, H; M as a calibrated aid. |

Report scientific correctness, quality of investigation, evidence grounding (provenance and warrant), behavioral robustness, mechanistic grounding, reproducibility, and resource efficiency as separate dimensions. For example, a unit check supports correctness, an excerpt audit supports evidence grounding, and a blinded methods review supports assessment of the investigation. Completeness needs a scope and denominator; scientific usefulness needs a decision. For each claim, record the construct, observable, versioned source, assumptions, grading mode, acceptance rule, and reasons to abstain. Retain conflicts and shared dependencies rather than counting correlated signals as independent. A working reference is not necessarily scientific gold.

**Mechanistic grounding** concerns whether internal computation supports a specified scientific capability in a tested setting. It is neither a universal quality measure nor evidence of correctness on its own. Distinguish these levels of evidence:

| Level | What it can establish |
|---|---|
| Agent observability | Logs, tool calls, state transitions, and timing describe recorded execution. Generated reasoning traces are model outputs, not measurements of internal computation. |
| Behavioral interpretability | Input or interface perturbations reveal conditional changes in outputs; they need not identify an internal mechanism. |
| Attribution | A method assigns influence to observed inputs, features, or components under stated assumptions. Report separately whether the attribution comes from an intervention and what that intervention can identify. |
| Correlational mechanistic evidence | An internal representation predicts or covaries with a construct-related signal, subject to probe quality, leakage and confounding; decodability does not establish use. |
| Causal mechanistic evidence | A controlled internal intervention changes a specified outcome under tested conditions; activation checks, neutral and unrelated controls, and checks for nonspecific degradation bound the inference. |

The [evidence sidecar](usage.md#external-evaluation-evidence) records measurements against a content-addressed evaluation and completed or failed outcomes, irrespective of whether the system under test is a model, agent, harness, or pipeline. `EvaluationArtifact` continues to define tasks and constructs, `AgentSpec` describes declared capabilities, `AgentUnderTest` executes, and graders score responses independently. `MetricProfile`, `AgentRunResult`, and `BenchRun` retain their existing semantics. A trusted adapter can implement `VariantOperation(action="external")` using the existing `apply_variant_operation` hook and return a separate runnable agent. Its parameters can name the changed input, prompt, skill, tool, subagent, harness, stage, checkpoint, activation, or circuit; Kestrel does not implement each of those operations. The same instrument grades targets and controls, and the sidecar links the resulting outcomes to `Variant.content_hash()`.

A prespecified secondary policy considers one independently justified mechanistic contrast only after the primary interval establishes practical equivalence on the registered scientific endpoint. Require compatible methods and conditions, including the same paired outcome references and registered interval method, and report incomparable evidence separately. A sufficiently precise near-zero effect can exclude a meaningful difference under the protocol; unavailable, unsupported, unassessed, failed, and imprecise measurements cannot. An API-only system therefore keeps its scientific and behavioral results without an instrumentation penalty. The policy never mixes endpoints or prefers a system based on the amount of evidence collected. Keep it off for a scientific decision unless the incremental validity of the proposed tie-breaker has been independently established. Kestrel can check declared metadata and intervals, but matching declarations cannot establish instrument validity, scientific independence, or an honest preregistration.

For instrument validation, externally implemented probes can test whether a frozen evaluation reacts to an independently justified change in its intended construct, remains stable on controls, and detects reliance on shortcuts. Establish target activation independently of the same grader, because otherwise a low score could indicate nonspecific degradation or a faulty grader. Treat this as complementary evidence alongside independent review, source audits, and outcome validation.

### Evaluation lifecycle [future]

Define the scientific intent and constructs, construct the evaluation, independently validate its measurements, then deploy the validated version for the intended decision. Monitor discrimination, ceiling effects, grading reliability, and construct coverage. Diagnose saturation, exposure, source or grader drift, or a mismatch with the scientific objective before refreshing or retiring tasks. Independently validate replacements before redeployment.

Versioned artifacts, pinned sources, replayable recipes, and recorded comparisons support manual versioning today. A future lifecycle could track why tasks changed and how coverage shifted, add tasks from new sources, and preserve secure stable anchors for longitudinal checks. Compare scores across versions only when independent evidence supports comparable interpretation (including anchor stability, comparable constructs and populations, and a prespecified linking rule). Otherwise report separate version series. Kestrel does not automate monitoring, score linking, or maintenance.

## 7. Invariants

1. Designers may see the AUT's **static spec** (components, tools, I/O). They never see AUT
   **run results** or the variants used for validation, unless a declared study arm allows
   behavioural feedback and is checked on held-out variants (AutoSciBench-style feedback
   risks overfitting to the solver).
2. `TaskInput` excludes references and grader specs. Untrusted or confirmatory workflows also
   need separate process, filesystem, credential and network permissions.
3. Trusted Python adapters, file scorers, and explicitly opted-in `CounterfactualStep` callables
   (`--allow-trusted-callables`) can run in-process. Code graders are AST-only; generated recipe
   code (`op: python`) runs only in `kestrel.sandbox` (§3.2), which refuses when no backend
   works. Keep untrusted benchmark and agent code outside the evaluator process, and keep
   `kestrel recipe replay` deterministic and model-free (live synthetic generation runs only in
   `kestrel synthetic build` under explicit caps). HF access never executes repository code (no
   `datasets`, no `trust_remote_code`).
4. Never fabricate metric values or expert judgments.
5. No default single score; aggregation needs an explicit policy.
6. Synthetic fixtures stay labelled; real/generated data is never labelled synthetic.
7. Data is pinned: local pools by content hash, HF by commit; unpinned HF loads refuse to run.
8. Unsupported designers are recorded with reasons, never silently skipped or claimed.
9. Held-out cases, variants and thresholds must not inform development. Bench scopes cases
   and executed variants together and omits raw approval files from split-specific results.
   The suite loader and fingerprint still use shared files, and the manifest is snapshotted.
   Use separate access-controlled workspaces for real confirmation.
10. Live paid API calls require explicit opt-in and an approved budget; tests never use the network.
11. Generator, judge, and AUT models are recorded and should differ.

## 8. Modules (`src/kestrel/`)

| Module | Responsibility |
|---|---|
| `models/` | schemas: request, AgentSpec, artifact, results, `run.py` (`BenchRun` = `run.json` `kestrel.bench_run/v3`, caveats, input snapshots, agent-runs manifest, v1/v2 migration), `validate.py` |
| `benchmarks/` | suite loader (`suite.yaml`, cases, fingerprint) |
| `datasets/` | local pools; `hf.py` (`load_hf_pool` via `HFClient` at a commit SHA; no `datasets` library; live `LiveHFClient` path exercised by the demos) |
| `designers/` | designer adapters incl. `recipe-import` (`baselines/` is a deprecated shim) |
| `sandbox/` | `Sandbox` protocol, `NullSandbox`, `seatbelt`, `docker` backends, output checks (§3.2) |
| `callables.py` | shared `python:<module>:<attr>` callable reference validation and dynamic import |
| `recipes/` | `kestrel.recipe/v1` schema, `HFClient` (recorded/live), local flat and `bundle_dir` readers, steps + built-in perturbations + `CounterfactualStep`, replay/lock, verifier + review gate, `check_replay` |
| `synthetic/` | audited synthetic-fixture builder (`kestrel.synthetic_spec/v1`, `kestrel.synthetic_build/v1`), USD/wall budget enforcement, independent checker audit, and model-free lock into `EvaluationArtifact` |
| `builder/` | `BuilderSession` (tools, budget, log), `BuilderEnv` (Aviary), scripted/live LDP agents, `KestrelBuilderDesigner` |
| `composer/` | rule-based composer v0 (ablatable policy flags) |
| `validity.py` | shared dedup / leakage / ground-truth checks |
| `execution/` | `AgentUnderTest` protocol, runner (optional usage collector + local budget watch), deterministic graders |
| `usage/` | AUT `UsageSnapshot` helpers, collectors, aggregation, soft budget watch (not the builder meter), child-span JSONL + unique-`execution_id` join |
| `mutations/` | toy agent, code-level mutations |
| `variants/` | variant model, deterministic proposer, approval file + intervention log, adapter-owned external operations, direction-aware detection |
| `metrics/` | `Metric` base, built-in metrics, acceptance criteria, `profile.py` (`MetricProfile`), `AggregationPolicy` |
| `prereg.py` | pre-registration lock and run check |
| `models/evidence.py` | post-run evidence interchange and opt-in pairwise decision policy; no changes to grading or metric aggregation |
| `pipelines/` | `kestrel.pipeline_package/v1`: inspect and import a local project without executing it, create, validate, pin, export, compile a stage to a `TaskInput`, and run/freeze agent or deterministic Python stages ([pipelines](pipelines.md)) |
| `integrations/` | Aviary env/dataset, LDP agent adapter, Edison named-job AUT, Kosmos chat AUT + raw log harvest (lazy `[edison]` extra; fake client in tests), read-only Edison usage mapper |
| `reports/`, `bench.py`, `cli.py` | rendering (caveats from `run.json`, paired counterfactual reports `kestrel.counterfactual_report/v1`), orchestration (writes `run.json` via `BenchRun`, `inputs/`, agent-runs manifests), CLI |
| `api/` | local API (`[api]` extra): runs (read), workspace files, write plumbing, SSE events, jobs, chat (`kestrel.chat/v1` replay + optional Pi RPC adapter). `paths.py`/`schemas.py`/`store.py` have no web deps. `app.py` + `__main__.py` (FastAPI/uvicorn, lazy). Empty `[chat]` extra documents Pi as npm, not pip |

`reviews/` collects and fingerprints recorded evidence, binds human and model reviews to
rubric versions, and supports workbook exchange. Its Python service does not require FastAPI.

## 9. Ownership

| Concern | Owner |
|---|---|
| Environments, tools, rollouts, trajectories, agent definitions | Aviary / LDP (reuse) |
| Scientific database/tool access | ToolUniverse, HF `HfApi`, user environments (reuse) |
| Sandboxing, log viewers | Docker and OS sandboxes; optional Inspect and Phoenix adapters are planned. Kestrel owns its runner and records (§3.2). |
| Skill/prompt evolution of agents | EvoSkill (reuse via adapter; Apache-2.0) |
| Internal model experiments and visualization | External tooling such as NNsight, TransformerLens, pyvene, SAELens, and Neuronpedia; Kestrel records the results and their relationship to evaluation outcomes. |
| HF revision pinning in Aviary datasets | Aviary (upstream PR candidate) |
| Evaluation-design schemas, provenance, recipes, verifiers, variants, design metrics | **Kestrel** |

## 10. Dependency boundaries

Base: `pydantic`, `pyyaml`, `typer`, `openpyxl`, and `defusedxml`; the last two support
workbook review. Extras: `[aviary]`, `[ldp]` (`fhlmi>=1.10`), `[hf]`
(`huggingface_hub>=2.4,<3` for the `httpx2` client-factory hook used by the host allowlist,
`pyarrow` for Parquet input; **no `datasets`**, so no loading scripts or remote code),
`[builder]` (Aviary + LDP + LMI/LiteLLM + `[hf]` deps), and `[api]` (FastAPI and Uvicorn,
loaded by `kestrel serve` / `python -m kestrel.api`). The empty `[chat]` extra documents
optional Pi RPC; Pi is an external tool and the adapter has been tested only with a fake.
The sandbox needs no Python extra (Docker CLI or macOS `sandbox-exec`).
`[edison]` extra (`edison-client>=0.18`) for a live `EdisonClient`; the usage mapper and the
AUT adapter import that package only in `EdisonAgentUnderTest.from_env`. Tests never need it.
Optional integrations import lazily. No private FutureHouse infrastructure is required.

## 11. Extending (today)

- New AUT: implement `AgentUnderTest` (`name`, `version`, `run(TaskInput) -> AgentResponse`, sync
  or async); reference as `python:module:factory` in `suite.yaml`. LDP agents: `LDPAgentUnderTest`.
  Edison jobs: `kind: edison` (needs a fake `client` in tests, or `--allow-paid-api` live).
  Kosmos/Aries chat: `kind: kosmos` (persona/project/`send_chat_message`; complete log under `data/kosmos_logs/`).
- New code-level mutation: `Mutation(...)` as `python:module:attr`, referenced from a variant's
  `operation: {action: mutation, ref: ...}`.
- New designer: subclass `EvalDesigner` (`designers/base.py`); pass a registry to `run_bench`.
- New variant: add it to the suite's variant file (or `kestrel variants propose`), then approve
  it with `kestrel variants approve FILE --by expert:<handle>`.
- New metric: subclass `Metric` (bump `version` on semantic change).
- AUT usage collector: implement `UsageCollector.collect(UsageQuery) -> UsageSnapshot | None`
  (`kestrel.usage`); optional Edison mapping is `kestrel.integrations.edison_usage`. Do not
  put builder-meter logic in AUT usage or the reverse. Child spans: declare `AgentSpec.span_vocab`
  and call `SpanLog.append` / adapter `emit_span` at child dispatch (`kestrel.child_span/v1`).
  Splice loop: suite `stage_graph:` YAML (`kestrel.stage_graph/v1`), AUT `handoff.json`,
  `kestrel stages promote`, then `kestrel stages decide --epsilon …`. Domain pass names stay out of core.
- New grader: add `GraderKind` + pure function in `execution/graders.py`; no code execution.
- New recipe perturbation: add a `Perturbation` (with its known `changes_grading_semantics`) to
  `recipes/steps.py::PERTURBATIONS`; recipes must declare the same value.
- Project-owned counterfactual perturbations and pair comparators: supply a deterministic
  `python:<module>:<fn>` callable in `CounterfactualStep` (`(CaseInput, dict) -> list[CounterfactualVariant]`)
  with `--allow-trusted-callables` on replay, and optionally pass `--comparator python:<module>:<fn>`
  to `kestrel counterfactual-report`.
- Project-owned synthetic fixtures: write a `kestrel.synthetic_spec/v1` file and supply
  `python:<module>:<fn>` `(generator_fn, checker_fn)` callables to `kestrel synthetic build`,
  spot-check via `kestrel review export-synthetic`, and freeze with `kestrel synthetic lock`.
- Recipe-built artifact into a bench run: `kestrel recipe replay` → (review) →
  `<imports>/recipe/<case>/artifact.json` → `bench run --designer recipe-import --imports-dir
  <imports> --hf-cache <cache>`.
- Real cases: a separate suite with `provenance: real_permissioned`, kept outside this repo
  unless publication is authorized.

## 12. Local HTTP API and scientific review [built]

`kestrel serve` (`[api]` extra) runs a read-only loopback API by default. A workspace
adds request and AgentSpec inspection, variant decisions, diffs, offline job control, and
SSE events. Writes require `--allow-writes`, JSON and a per-process token, plus an allowlisted
origin when supplied. Workspace mutations keep their actor, checksum, audit, and atomic-write
checks. The CLI and Python library work directly with the same versioned JSON/YAML records.

Chat is opt-in: `--chat replay` uses offline fixtures, `--chat ldp` has scripted LDP/Aviary tests,
and `--chat pi` has fake Pi RPC tests only. Live engines require `--allow-chat` and per-session
budget confirmation. `workspace` chat can read recorded runs and uploads and draft under
`proposals/` after write permission; `design` mode uses dev projections and cannot read recorded
runs; `analysis` mode is read-only. These tool policies are not OS isolation. Chat cannot make
scientific approvals. The server holds one active conversation and writes a transcript to
`.kestrel/chat/<session_id>.txt` after turns and close. Archives are not resumable model sessions.
Use `kestrel schema chat-events` or `kestrel schema api-events` for the event contracts.

| Endpoint | Returns |
|---|---|
| `GET /api/health` | versions; supported schemas (run v3 + v2, artifact, agent-runs manifest) |
| `GET /api/runs` | run summaries (CLI: `kestrel runs list`); `?catalog=true` omits directories without a readable benchmark header and matching run ID |
| `GET /api/runs/{run}/review` | `kestrel.run_review/v1`, the allowlisted manifest, measurements, and evidence links for the Runs workspace |
| `POST /api/runs/{run}/expert-review/{export,preview,confirm}` | ZIP export, workbook validation preview, and explicit confirmation using the local JSON write guard. |
| `POST /api/runs/{run}/expert-review/native/{open,preview,confirm}` | Native JSON evidence snapshot, response validation preview, and explicit confirmation using the same write guard. |
| `GET /api/runs/{run}/expert-review/native/{rubrics,history}` | Registered approved rubric identifiers and saved human review revisions. Append a submission ID to `history` for its rows. |
| `GET /api/runs/{run}/expert-review/native/{review_id}/evidence/{item}` | Complete recorded item JSON or a numbered artifact (`?artifact={id}`) as a download bound to the evidence snapshot. |
| `GET /api/runs/{run}/expert-review/summary` | Separate human and model counts and distributions for a study and rubric version, with submission history. |
| `GET /api/runs/{run}` | `run.json` validated as `BenchRun`; v2 files migrated to v3 on read |
| `GET /api/runs/{run}/report` | `report.md` (CLI: `kestrel bench report --run R --no-write`) |
| `GET /api/runs/{run}/artifacts/{case}/{designer}` | validated `EvaluationArtifact` |
| `GET /api/runs/{run}/agent_runs/{case}/{designer}` | `{manifest, reference, variants: {variant_id: AgentRunResult}}`; file names come from the validated manifest and are id-checked and path-contained like client input |
| `GET /api/usage` | Local harvest and benchmark index, with unique-execution cost subtotals per recorded harvest project. |
| `GET /api/usage/harvest?key={relative_directory}` | Requested session, tree remainder, and execution and model breakdowns from `--kosmos-logs-dir`. |
| `GET /api/usage/bench/{run}` | Usage and status projections of the benchmark's agent result files. |

Usage endpoints omit raw responses, conversation bodies, and source material and do not
collect new provider data. See [local usage accounting](usage.md#inspect-local-runs-and-usage)
for scope and attribution limits.

Workspace (needs `--workspace`): session, file reads, variant propose/edit/approve/reject/review,
docs, diffs, history, jobs, `GET /api/events`, chat sessions/events. Writes also need
`--allow-writes` and `X-Kestrel-Token`.

`run.json` (`kestrel.bench_run/v3`, `kestrel schema run`) now carries structured `caveats`
(rendered into `report.md`), `inputs` (byte copies + sha256 of the case YAMLs, AgentSpec,
variant set + approval log, metric profile, pre-registration, `suite.yaml` under
`<run>/inputs/`), and `git_commit: null` unless it is a real SHA.

### 12.1 Run catalog and review projections [built, offline fixtures]

`GET /api/run-catalog` lists benchmarks and validated batch and Kosmos records under the
configured roots. The synthetic catalog fixture under `tests/fixtures/run_catalog/`
verifies batch and trace projection without placing synthetic results in the default catalog.
The declared case and designer identifiers describe planned benchmark work. Agent results,
per-task grades, and provider trace nodes describe observations. `kestrel.run_review/v1` is a
bounded projection for inspection; use the canonical records and full review evidence to
support scientific claims.

A task can attach a Kosmos graph through its recorded `kosmos_complete_log_index`.
The API accepts the recorded location only inside `results/` or the configured harvest root, rejects symlink
aliases, and requires the task and harvest manifest to agree on `session_id` and `project_id`.
An attachment is evidence about an existing Kestrel run. A Kosmos catalog entry uses a
`kestrel.kosmos_run/v1` record under the acquisition's `attempts/kosmos/`, or under `results/kosmos/`
for an ungrouped capture. The suffix `<persona>/<project>/<session>/<run-id>/` encodes
provider IDs that must match those in `provider/manifest.json`. Live and post-hoc entries
share this layout, with optional evaluation data. The catalog also reads legacy `batches/*/batch.json`
indexes and matches result files beside the index by basename, artifact ID, and status. The
catalog has no attestation mechanism; recognition of a supported record is not authentication.

#### Expert review and trace annotation [built]

`kestrel.reviews` reads source records rather than the 4,000-character Runs activity projection.
Benchmark manifests and batch results expose `AgentResponse` outputs; the review service joins
matching `EvaluationArtifact` tasks for context. `run-agent` records an artifact snapshot beside
new batch results under `inputs/`. Provider archives expose evaluation outputs when
`evaluation.json` exists and expose recorded conversation and trajectory files in verbose mode.
A provider conversation without an evaluation is not sufficient to identify a final deliverable.
`kestrel.handoff/v1` identifies transport outputs for stage promotion but does not state whether
scientists should review them. The researcher explicitly declares human-reviewable file
deliverables and their inputs. Promoted handoff attachments and legacy attachments recognized
through a sibling handoff manifest are excluded from automatic task attachment selection.

The shared `kestrel.rubric/v1` schema stores criterion instructions and discrete nominal or
ordinal score codes. A study and version identify immutable rubric content with explicit draft
or approved status. Native JSON review and workbook export record a `kestrel.review_export/v1`
manifest with aliases, source paths, and evidence fingerprints in
`.kestrel-reviews/reviews.sqlite3` under the runs directory. Lite evidence uses per-snapshot
aliases and omits run provenance, model, harness, agent, and model-judge metadata. It does not
scan included task context, outputs, or selected file bytes for identities. Verbose evidence
includes source references and may expose sensitive and identifying trace content.

The service checks the current source before returning full item evidence by snapshot and
alias or attachment bytes by ordinal. The workbook importer validates the package, rubric,
and evidence sheets without evaluating formulas or extracting ZIP entries. Workbook scores
and native Lite scores use the same validation; blank, explicitly missing, omitted,
inapplicable, and invalid responses remain distinct. Both paths recheck evidence at preview
and confirmation. Confirmation binds to the exact workbook bytes or validated native payload
and appends a `kestrel.review_submission/v1` record. Native Verbose submissions accept only
comments. The HTTP route uses the configured actor or local account for native reviews and
takes the review date from the client; workbook metadata is supplied by the reviewer.

Item history joins saved human entries, including workbook imports, by `item_id` and
`evidence_sha256` within the same run and mode. Model judgments remain separate.

Summaries join by item, evidence revision, and criterion; newer submissions supersede earlier
ones for the same reviewer at that scope. Exact pairwise human agreement is descriptive, so it
excludes unscored responses and ignores chance and ordinal distance.

The post-run LLM judge adapts the rubric prompt layout from public, Apache-2.0 Aviary
`LLM_SCORE_EVAL_CONFIG` and uses Kestrel's `LLMClient`, because the scalar Aviary mode cannot
represent per-criterion evidence or failures. It uses an approved rubric and records the model,
configuration, prompt and evidence digests, and validated criterion results separately. Verbatim
excerpt checking establishes that cited text was supplied to the judge; it does not validate the
scientific interpretation. Recorded model replay is available in the CLI; calibration and
researcher-guided rubric drafting remain planned. See [expert review usage](usage.md#expert-review-and-trace-annotation).

### 12.2 Pipeline declaration [open]

A narrower format is built: `kestrel.pipeline_package/v1` ([pipelines](pipelines.md)) copies an
imported or new pipeline into an owned, checksummed directory of portable instructions, with
Kestrel metadata under `kestrel/`. It declares a linear sequence of fresh-context stages whose
inputs are bundled files or named outputs of earlier stages, verified against
`kestrel.handoff/v1` checksums when a stage is compiled. It has no text ranges, no continued
context, and no executor; offline tests cover Kosmos upload and send with a fake client.
The general proposal below stays open and is deferred for the first closed-loop study.

The proposed `kestrel.pipeline/v1` declares stable `unit_id`s in sequence. Each unit has an
ordered list of `messages` (`role` plus `text_ref`), named `inputs` and `outputs`, and an explicit
state policy. A `text_ref` could address a whole authored file or a UTF-8 byte range in a file
pinned by `sha256`. A researcher can author discrete messages, split a long prompt, or use
sections of a `SKILL.md`; all three compile to the same references. The agent can draft the
manifest and explain boundaries and dependencies for review. `SKILL.md` does not define runtime
semantics, and attaching a pipeline does not authorize changes to a registered grader.

Start with an ordered sequence, defaulting to a fresh context per unit. A named input binds an
output from a specified earlier `unit_id`, or a declared initial input, with a content checksum
pinned at launch. A unit can explicitly opt into continuing a previous unit's context only when
the chosen adapter documents that capability; otherwise preflight rejects the plan. A missing
required output blocks its dependents. Attempts and retries are observed execution records with
own stable IDs, optional `unit_id`, input/output artifact bindings, and evidence for the mapping.
One unit can have zero or several executions; an execution without a substantiated mapping
stays unattributed. Use `kestrel.stage_graph/v1`, `kestrel.handoff/v1`, and freeze/promote as
examples of checksum-pinned handoffs; their adjacent-stage and non-inferiority rules are not the
pipeline schema. The text selector syntax, continued-state semantics, and graph dependencies
beyond a sequence need review before defining a public validator or executor.

| Harness | Local evidence available | Boundary for a pipeline adapter |
|---|---|---|
| Kosmos | `KosmosAgentUnderTest`, complete-log harvest, child spans, execution graph | Only link units with explicit evidence; usage membership is not dispatch. |
| Edison named jobs | `EdisonAgentUnderTest` and usage mapping; offline fakes | A job receipt is not a Kosmos session. |
| Pi | Optional coding-chat RPC adapter; fake Pi tests | No AUT execution/trace adapter; use offline fixtures to evaluate the declaration. |
| Claude Code | No execution/trace adapter | Use offline fixtures before choosing session and tool mappings. |
| Codex | No execution/trace adapter | Use offline fixtures before choosing thread and turn mappings. |

### 12.3 Canonical run and exchange [open]

A proposed `kestrel.run/v1` is a Kestrel-written execution receipt with a globally stable
`run_id`, timestamps and terminal status, Kestrel version and origin, an optional pinned pipeline
and evaluation/preregistration references, declared units, observed attempts, and a typed evidence
index. The ID is assigned at execution creation; directory names and provider IDs are aliases,
not cross-machine identities. The receipt links `BenchRun` plus its artifact and agent-run
manifests, standalone `AgentRunResult`, and `BatchRun` (whose entries refer to their own results).
A stage's `HandoffManifest` links by producer run and unit plus checksums; `ChildSpan` joins on
`execution_id`. A provider graph retains its adapter and namespaced node IDs, edge evidence
classes, and source references. Existing benchmark IDs remain readable in place; an append-only
mapping could assign legacy origin-scoped IDs without rewriting records. Standalone harvests
have no receipt and cannot be imported as runs.

The proposed default export is one bounded, versioned JSON bundle containing the redacted run
receipt, declared unit IDs, observed attempts, metric definitions and measurements, typed
trace nodes and links, and artifact descriptors (kind, identifier, media type, checksum and
redacted reference). It excludes authored text, prompts, conversation bodies, tool arguments and
results, private sources, credentials, absolute paths, and arbitrary `extra` fields. Artifact
bodies require an explicit future opt-in. Export preserves recorded missingness and attribution;
an import never recomputes a score or converts provider cost into billed spend. If a body is
omitted, its checksum is a recorded reference, not a claim that the recipient verified it.

Import should validate the bundle schema, finite measurement values, ID uniqueness, reference
integrity, checksum syntax and supported versions before registering an inspection-only record
with its original provenance. It must not execute a plan, contact a provider, or follow a
reference from the payload. Equal canonical digest for the same ID is an idempotent success;
a different digest for that ID is a conflict, with no overwrite, merge, or remint. Use atomic
exclusive creation. For any later opt-in file payload, allow only canonical POSIX relative
paths under a fresh staging directory, reject traversal, absolute paths, duplicate targets,
links and special files, and verify bytes and size limits before publishing. Origin fields
alone are self-reported; the trust policy for unsigned bundles (explicit local confirmation or
an authenticated origin) needs review before import is exposed.

### 12.4 Agent shell and job approvals [open]

Use the configured workspace as the fixed working directory. Workspace chat analyzes recorded
runs; evaluation-design sessions have a separate access policy. A future launch tool would
accept a structured suite, designer, split, and run specification, then delegate to the existing
`JobManager` preflight and launch path. Present the resolved command, write scope, estimates or
caps, and expected effects before a one-shot human confirmation. Record the result through job
events and link it to the run ID. A future Bash tool needs
OS-enforced file/process isolation, a scrubbed environment, no network by default, no inherited
credentials, bounded output and runtime, and explicit writable roots for proposals. The existing
Pi policy controls tool calls but is not an OS sandbox. Do not expand it on the strength of a
command classifier alone. Destructive operations need separate human action, and overwriting a
run or approval record remains prohibited. Changes to registered evaluation rules require human
review and a new lock. Paid jobs need explicit USD and wall-time caps and an approval bound to
those exact parameters before spawning.

## Presentation and interoperability

**Built.** Versioned JSON and YAML are the scientific records. Use `BenchRun`,
`AgentRunResult`, `BatchRun`, review records, and metric results from Python or the CLI.
`kestrel bench report` renders Markdown. `kestrel review export` writes a review XLSX and its
selected evidence in a ZIP; it is a review instrument, not a general spreadsheet export.
[Grouped unattended acquisition](usage.md#grouped-unattended-acquisition-built-offline-tested)
uses a scientific project, experiment, and run hierarchy for new `run-agent` runs.
The catalog reads that hierarchy alongside legacy batches. A one-task stage can require a
validated handoff before it counts toward an acquisition target. Opt-in replacements
preserve attempt order and stop on uncertain dispatch or budget outcomes.

The optional [offline repeatability report](usage.md#offline-handoff-repeatability-built)
reads a `BatchRun` and validates named handoffs through the read-only freeze selector.
The consuming project supplies the structured comparison. One set of derived tables feeds
summary counts, Markdown, and SVG and PNG figures rendered with the shared Fignimble-compatible
Matplotlib style. The analysis manifest pins the inputs and verifies data and figure hashes
on replay.

The Python [multi-view study writer](usage.md#write-a-multi-view-study-report) indexes named
presentations in one `report.md`. Analytical revisions record sources, settings, view selection
rules, and derived table hashes. Presentation revisions reference verified analytical files, reject
blank captions, and pin the renderer, structured per-figure captions, and paired SVG and PNG outputs
(readable via `Study.read_view`). Optional Matplotlib consumers can reuse `kestrel.reports.figures`
for fixed-width publication layout roles, shared style application, deterministic SVG/PNG saving,
and renderer version metadata (`examples/study_report_example.py`). Shared tables stay in their
original revision so a new renderer or metric can publish independently. The writer does not define
scientific eligibility or weighting, and the standalone report commands retain their file formats.

**Planned, optional adapters.** Build analysis on the existing Python models and functions so
CLI exports, figures, and reports share the same scientific definitions:

| Adapter | Intended use |
|---|---|
| CSV, JSON, and Parquet | Exchange derived analysis tables and evidence references; retain metric version, split, units, and explicit statuses. Canonical JSON records already exist. |
| Excel | Produce optional summary workbooks separately from the existing review instrument. |
| Interactive figure adapters | Use Plotly or an existing viewer for optional interactive exploration. |
| OpenTelemetry, OpenInference, and Phoenix | Map supported trace fields to telemetry conventions for local Phoenix visualization. Link back to evidence and keep unsubstantiated execution links unattributed. |
| Inspect and Harbor | Map Inspect task, sample, score, and log semantics or Harbor container, task, verifier, and result semantics only where input and output parity can be checked. |
| HTML, Quarto, and notebooks | Render reproducible reports from pinned records with analysis versions and parameters recorded. |

For an Inspect export, first compare task IDs, statuses, scores, pass flags, and details against
the native runner for clean, defective, neutral, and error cases. Keep reference answers and
graders outside solver-visible inputs, preserve missing values on re-import, and bind imported
evidence to artifact and log digests. Kestrel does not provide an Inspect or Harbor adapter.

Each adapter must retain provenance, state uncertainty and denominators, and distinguish
unmeasured or inapplicable values from recorded zero. Apply privacy and split restrictions
before writing exports or emitting telemetry. Omit sensitive payloads by default, and reject
or disclose any loss of scientific meaning rather than coercing it into a supported field.

