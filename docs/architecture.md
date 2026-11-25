# Architecture and ownership boundaries

Legend: **[built]** exists and is tested in v0.1.0.dev0. **[planned]** is a decided design that
does not exist yet. **[open]** is an undecided question. Do not describe planned items as working.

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
provenance, deterministic grades, mutation testing, Design Bench, and review policy. The base
install requires neither an agent framework nor a model client. The `[builder]` extra provides
LDP/Aviary as the optional default for researchers who need a designer.

- An **external designer** can submit a declarative recipe for trusted replay, or implement
  `EvalDesigner` for trusted in-process integration.
- An **external AUT** keeps its existing harness and connects through `AgentUnderTest`; the
  runner passes `TaskInput` and receives `AgentResponse`.
- An **external executor** would schedule trials and return results with Kestrel's grading and
  provenance semantics intact. The native runner is built; Inspect export is open, and Harbor
  interoperability is conditional on a concrete executable-task requirement.

The [BYOH plan](architecture-refactor.md) defines the interfaces and the conditions for adding
an optional MCP transport. The [Pi-in-Zed walkthrough](usage.md#bring-your-own-designer-pi-in-zed)
uses files and the CLI.

## 1. Where we are vs. the target

| | v0.1.0.dev0 [built] | Target [planned] |
|---|---|---|
| Designer | rule-based filter over hand-written pools; recipe import; LLM builder agent (Aviary env + LDP `SimpleAgent`; run live with `claude-sonnet-4-6`: PubMedQA 3/4 verified, GEO request 0/2; see `docs/m3_demo_results.md`) | live builder runs; Kestrel method (M6) |
| Data | 39 synthetic fixture items; recipe replay from pinned HF commits (offline tests use recorded-HF fixtures; live demos contacted the Hub, see `docs/m3_demo_results.md`) | more sources via Aviary loaders, ToolUniverse |
| Untrusted code | sandbox: Seatbelt backend (tested on macOS), Docker backend (command line tested; never executed: no Docker here), refusing `NullSandbox` otherwise | — |
| Agent input | text description + static `AgentSpec` (component inventory, adapter handle hidden from designers) | + Edison / CLI adapters |
| Variants | 16 scientist-approved variants (mutated/ablated/improved/neutral) proposed deterministically from the toy AgentSpec; direction-aware detection | variants for real agents (Edison `environment_config`, CLI config, EvoSkill) |
| Metrics | 36 built-in (26 core, 5 request, 5 user) + `accept.*` from acceptance criteria + `MetricProfile` additions/thresholds; AUT `aut.*` resource metrics are a separate dimension from designer `eff.*` | judge-based and expert-calibrated metrics |
| Agents | Python object, LDP; Edison job AUT adapter (offline fakes); AUT usage snapshots + read-only Edison usage mapper | live Edison verification; sandboxed CLI coding agents |
| Grading | Deterministic task grades and separate post-run expert and model rubric results. | Researcher-guided rubric drafting and expert calibration. |

`kestrel-composer-v0` reads tags that humans put in the case file; it does not interpret the
request, find data, or write tasks. Results where it beats the template are true by construction
and are **not** evidence for the Kestrel method.

## Agent-assisted studies [planned]

The [offline DTO evidence fixture](usage.md#offline-dto-evidence-extraction) exercises the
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
with those specific benchmark revisions. Keep the pinned, hash-checked recipe path for
benchmark inputs. Use approved local documents first, and add PubMed or other connectors when
an evaluation requires them.

Save the allowed study context, artifact and recipe versions, proposed edits and rationale,
approvals and rejections, resolved run configurations, results, and human corrections. Preserve
null and failed attempts and distinguish missing observations from zeros. These records may
support future training of a pipeline or eval designer if source rights and training consent
permit it. Training permission is separate from study participation. Any training export must
exclude confirmatory holdouts and preserve project or source-family grouping across splits.
A stage-improvement study does not provide examples of designing whole pipelines from scratch.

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
agent and Python/LDP adapters, core/request/user metrics with profiles, OUT, and the M3 builder
path of §3 (offline tests plus the small live demos in `docs/m3_demo_results.md`). Planned: other
non-LLM/retrieval designers, Edison/CLI adapters, an LDP-based chat engine (Pi RPC is an optional
adapter, tested with a fake Pi only).

## 3. Builder agent [built, M3; run live on small demos; see `docs/m3_demo_results.md`]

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
| `HFClient` protocol; `RecordedHFClient` (offline fixture); `LiveHFClient` (host allowlist, Xet off, no token, byte cap) | `recipes/hf_client.py` | recorded built + tested; live used for the demos (Hub metadata + one 1 MB file); found 2 real-Hub bugs offline tests missed |
| Recipe schema, lock, replay (cache-first, pinned, hash-verified, deterministic) | `recipes/models.py`, `replay.py`, `steps.py` | built + tested; `kestrel recipe lock\|replay` |
| Deterministic verifier + review gate | `recipes/verifier.py` | built + tested; `kestrel review show\|approve\|reject`; gate enforced in `bench` and `run-agent` |
| `repro.recipe_replay_reproducible` | `metrics/builtin.py` | built (needs `bench run --hf-cache`) |
| `recipe-import` designer (replayed + reviewed artifact from `<imports>/recipe/<case>/artifact.json`) | `designers/adapters.py` | built |
| `BuilderSession` (tools, budget, log), `BuilderEnv` (Aviary), `ScriptedBuilderAgent` / live `SimpleAgent` (LDP), `KestrelBuilderDesigner` | `builder/` | built; scripted runs tested (incl. adversarial); live `SimpleAgent` run on 2 requests (results: `docs/m3_demo_results.md`) |
| Deterministic Hub discovery (`hf_discover`: structured tag filters, counted prefilter stages, whole-word ranking, card/file risk flags; pinned parquet-conversion branch for script-only repos); see `docs/hf_search_notes.md` | `recipes/hf_discovery.py`, `recipes/hf_client.py`, `builder/core.py` | built; tested on a recorded Hub-metadata snapshot (`tests/fixtures/hf_metadata_snapshot`); live metadata calls only so far; not yet compared with model-only search |
| Demo: PubMedQA request, draft recipe, step-1 script, runbook, cost model | `src/kestrel/examples/builder_demo/` | run live: step 1 by hand, then 4 builder runs (3 verified); GEO variant (`builder_demo_geo`, simulated) failed 2/2; gene→phenotype variant (`builder_demo_alex`, simulated) written, Hub metadata `hf_discover` only, no model yet — see `docs/m3_demo_results.md` |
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
task digest. Replay itself raises on undeclared reference changes by any step, unknown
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
| `DesignRequest` | One Design Bench case (`kestrel.design_request/v2`): intent, agent description + optional `AgentSpec`, datasets/tools, capabilities, constraints, acceptance criteria (with a `check` they compile to `accept.*` metrics; without one they report `missing_label`), split, provenance |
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
    `prompting_config`, `llm_config`, `guidance_dag_overrides`, `data_storage_uris`; the
    DPE notebook already passes guidance/data URIs this way. Docs mark layers 1–3 as
    enterprise/admin-gated: verify per account.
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
continuation pages in chronological order without duplicate message IDs. Posted USD is a lower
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
does **not** invent DTO stages from Edison GETs. `SpanLog` writes `spans.jsonl` under
the complete-log dir; the manifest holds counts and USD coverage only.

Kosmos **[built, fakes]**: local file attachments (`store_file_content`, `data_storage_ids`;
paths not copied into the chat prompt). Unique-`execution_id` USD cap and `aut.cost` for this session plus
this-project children (`subagent_*` / sibling persona sessions are excluded). `--cancel-when-child`
/ `--max-children`. Persona name is reused; each splice still creates a project.
`send_message channel=app wait=true` gets one proceed line, not a wall-clock wait.
Python-only child spans are `role=unknown` until structured `send_message.role`
or `kestrel_spans.jsonl` (prompt-addendum ingest).

Live ≤$5 first-child cancel probe **[observed 2026-11-17]** (`cancel_task` on a this-project
trajectory id, `status_after=cancelled`; Aries `session_id` `get_task` 404). Paid Kosmos on a
consuming suite needs `--allow-paid-api` and a named cap. `examples/dto_spliced_stages` is
one binding (`FileJsonScore` / `extra.score_fn`). No billing kill-switch: cancel cannot abort
an in-flight token stream.

### 5.2 Spliced stages and non-inferiority [built, toy]

The splice loop is a Kestrel pattern: freeze stage *k* outputs, keep quality within ε of a
**working reference arm**, and require strictly lower `cost.amount` and/or `elapsed_seconds`.
Domain prompts, gold, and match rules stay on the consuming suite. Variant detection still
answers whether quality moved; this path answers constrained improvement. A working reference
is a working run, not scientific gold. The scientist-in-the-loop sequence is in
`docs/roadmap.md` (Pipeline improvement loop).

| Piece | Status |
|---|---|
| `kestrel.handoff/v1` (producer, `stage_id`, `run_id`, input checksums, output name+sha256, `n_completed` / `n_pending`, scalar `extra`) | **[built]** (`kestrel schema handoff`) |
| `kestrel.stage_graph/v1` (ordered `stage_id`s, artifact path/glob, required `consumes`, `produces`, `epsilon`, `reference_run`, `resource`) | **[built]** (`kestrel schema stage-graph`). Suites without `stage_graph` stay valid (no stages). |
| Freeze/promote into gitignored `data/handoff_freeze/` and rewrite next `context.attachments` `{path, name}` | **[built, toy]** (`kestrel stages freeze\|promote`). Bodies are not git-added. Attachment paths stay stripped from Edison/Kosmos query text. |
| Non-inferiority (`accepted` / `rejected_quality` / `rejected_resource` / `no_data`) | **[built]** (`kestrel.stages.non_inferiority`; `kestrel stages decide`). ε is required; there is no silent 0. Null usage is `no_data`, never “cheaper.” No quality×(1/cost) product. |
| Two-stage echo/python AUT (write JSON ledger → promote → read attachment) | **[built, toy]** (`src/kestrel/examples/stage_splice/`, `tests/fixtures/stage_splice/`) |
| Repeated / multi-artifact `run-agent` (`--repeats`, repeatable `--artifact`, `kestrel.batch_run/v1`) | **[built]** sequential; `batch.json` means and spread; `--max-batch-usd` skips remaining |
| Live Kosmos freeze from `data/kosmos_logs/` | **[planned]** |
| DTO binding (prompts, gold extracts, biology ε vs structural score) | **[planned]** (other repo); Kestrel stores ids/paths/checksums only |
| Multi-trait / in-loop vs held-out **case** split as a first-class suite field | **[planned]** (variant `dev`/`heldout` still exists) |
| Alex ZIP / claim-matcher grader; Pareto front | **[planned]** |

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

## 7. Invariants

1. Designers may see the AUT's **static spec** (components, tools, I/O). They never see AUT
   **run results** or the variants used for validation, unless a declared study arm allows
   behavioural feedback and is checked on held-out variants (AutoSciBench-style feedback
   risks overfitting to the solver).
2. The AUT never sees references or grader specs (`TaskInput` only).
3. No agent-, benchmark-, recipe-, or builder-supplied code runs in-process. Code graders are
   AST-only; untrusted code runs only in `kestrel.sandbox` (§3.2), which refuses when no
   backend works. HF access never executes repository code (no `datasets`, no
   `trust_remote_code`).
4. Never fabricate metric values or expert judgments.
5. No default single score; aggregation needs an explicit policy.
6. Synthetic fixtures stay labelled; real/generated data is never labelled synthetic.
7. Data is pinned: local pools by content hash, HF by commit; unpinned HF loads refuse to run.
8. Unsupported designers are recorded with reasons, never silently skipped or claimed.
9. Held-out cases, variants, and thresholds are never tuned on.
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
| `recipes/` | `kestrel.recipe/v1` schema, `HFClient` (recorded/live), steps + perturbation library, replay/lock, verifier + review gate, `check_replay` |
| `builder/` | `BuilderSession` (tools, budget, log), `BuilderEnv` (Aviary), scripted/live LDP agents, `KestrelBuilderDesigner` |
| `composer/` | rule-based composer v0 (ablatable policy flags) |
| `validity.py` | shared dedup / leakage / ground-truth checks |
| `execution/` | `AgentUnderTest` protocol, runner (optional usage collector + local budget watch), deterministic graders |
| `usage/` | AUT `UsageSnapshot` helpers, collectors, aggregation, soft budget watch (not the builder meter), child-span JSONL + unique-`execution_id` join |
| `mutations/` | toy agent, code-level mutations |
| `variants/` | variant model, deterministic proposer, approval file + intervention log, direction-aware detection |
| `metrics/` | `Metric` base, built-in metrics, acceptance criteria, `profile.py` (`MetricProfile`), `AggregationPolicy` |
| `prereg.py` | pre-registration lock and run check |
| `pipelines/` | `kestrel.pipeline_package/v1`: inspect and import a local project without executing it, create, validate, pin, export, and compile a stage to a `TaskInput` ([pipelines](pipelines.md)) |
| `integrations/` | Aviary env/dataset, LDP agent adapter, Edison named-job AUT, Kosmos chat AUT + raw log harvest (lazy `[edison]` extra; fake client in tests), read-only Edison usage mapper |
| `reports/`, `bench.py`, `cli.py` | rendering (caveats from `run.json`), orchestration (writes `run.json` via `BenchRun`, `inputs/`, agent-runs manifests), CLI |
| `api/` | local API (`[api]` extra): runs (read), workspace files, write plumbing, SSE events, jobs, chat (`kestrel.chat/v1` replay + optional Pi RPC adapter). `paths.py`/`schemas.py`/`store.py` have no web deps. `app.py` + `__main__.py` (FastAPI/uvicorn, lazy). Empty `[chat]` extra documents Pi as npm, not pip |

Planned additions: CLI adapters (Edison job AUT lives in `integrations/edison.py`). Top-level `ui/` is the React app (not part
of the Python package source).

## 9. Ownership

| Concern | Owner |
|---|---|
| Environments, tools, rollouts, trajectories, agent definitions | Aviary / LDP (reuse) |
| Scientific database/tool access | ToolUniverse, HF `HfApi`, user environments (reuse) |
| Sandboxing, log viewers | Docker / OS sandboxes; Inspect/Phoenix for viewers. Kestrel keeps only a minimal runner (§3.2), not a platform |
| Skill/prompt evolution of agents | EvoSkill (reuse via adapter; Apache-2.0) |
| HF revision pinning in Aviary datasets | Aviary (upstream PR candidate) |
| Evaluation-design schemas, provenance, recipes, verifiers, variants, design metrics | **Kestrel** |

## 10. Dependency boundaries

Base: `pydantic`, `pyyaml`, `typer`. Extras: `[aviary]`, `[ldp]` (`fhlmi>=1.10`),
`[hf]` (`huggingface_hub>=2.4,<3` for the `httpx2` client-factory hook used by the host allowlist,
`pyarrow` for parquet; **no `datasets`**, so no loading scripts or remote code),
`[builder]` (Aviary + LDP + LMI/LiteLLM + `[hf]` deps), `[api]` (FastAPI, uvicorn; **[built]**,
imported lazily by `kestrel serve` / `python -m kestrel.api`; the built UI bundle is not yet in
the wheel, see `docs/ui_packaging_proposal.md`), `[chat]` (**[built]** as an empty extra: the Pi
adapter is in `kestrel.api.chat`; Pi itself is `npm i -g @earendil-works/pi-coding-agent`, never
run live here). The sandbox needs no Python extra (Docker CLI or macOS `sandbox-exec`).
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
- Recipe-built artifact into a bench run: `kestrel recipe replay` → (review) →
  `<imports>/recipe/<case>/artifact.json` → `bench run --designer recipe-import --imports-dir
  <imports> --hf-cache <cache>`.
- Real cases: a separate suite with `provenance: real_permissioned`, kept outside this repo
  unless publication is authorized.

## 12. Local API and UI [partly built: workspace writes + chat replay + LDP chat; see roadmap M3.5]

Status: **[built]** local API `src/kestrel/api/` (`[api]` extra; `kestrel serve`; loopback only)
and UI in `ui/` on a vendored Feathers subset; see `ui/README.md`. Runs remain readable without a
workspace. `kestrel serve` creates or reuses the default workspace, enables writes, and selects LDP chat; `--read-only` starts the runs browser without those defaults. The default workspace is `.kestrel/workspace/` in the checkout and uses the checkout's `runs/`; other workspaces use their own `runs/`. Workspace data is gitignored on creation. Workspace features include request/AgentSpec review, variant approval, diffs, run launcher + jobs, SSE file/job events, and chat. The lower-level API requires `--allow-writes` (CSRF token, Origin check, JSON-only, sha256 409, atomic writes, audit log).
Chat: `--chat replay` (offline fixtures), `--chat ldp` (in-process LDP/Aviary;
scripted tests; **live model not run**), or `--chat pi` (optional; **tested only
against `tests/api/fake_pi.py`, never against real Pi**). Protocols: `kestrel.api_events/v1`,
`kestrel.chat/v1` (`kestrel schema chat-events|api-events|agent-spec`). The browser starts one live
workspace conversation on the first send, without choosing a task mode. The agent can read workspace
runs and scientist files under `uploads/`, and draft under `proposals/` after a write approval, but
it cannot execute shell commands or modify registered rules. The live session is in server memory (one at a time). After each turn, and when the session
closes, Kestrel writes the export format to `.kestrel/chat/<session_id>.txt`. That directory is
not readable by the assistant. Archives are records, not resumable model sessions. The UI chat
session is workspace analysis of recorded runs; it does not start eval-designer tools or prompts.
The API still accepts explicit design and analysis modes for existing clients and offline tests.

| Endpoint | Returns |
|---|---|
| `GET /api/health` | versions; supported schemas (run v3 + v2, artifact, agent-runs manifest) |
| `GET /api/runs` | run summaries (CLI: `kestrel runs list`); `?catalog=true` omits directories without a readable benchmark header and matching run ID |
| `GET /api/runs/{run}/review` | `kestrel.run_review/v1`, the allowlisted manifest, measurements, and evidence links for the Runs workspace |
| `POST /api/runs/{run}/expert-review/{export,preview,confirm}` | ZIP export, workbook validation preview, and explicit confirmation using the local JSON write guard. |
| `POST /api/runs/{run}/expert-review/native/{open,preview,confirm}` | Browser evidence snapshot, response validation preview, and explicit confirmation using the same write guard. |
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

The Usage screen reads these dedicated endpoints, which omit raw responses, conversation
bodies, and source material. The harvest root is opt-in, and these endpoints do not collect
new provider data. See [usage accounting](usage.md#inspect-local-usage-in-the-ui) for scope and
attribution limits.

Workspace (needs `--workspace`): session, file reads, variant propose/edit/approve/reject/review,
docs, diffs, history, jobs, `GET /api/events`, chat sessions/events. Writes also need
`--allow-writes` and `X-Kestrel-Token`.

`run.json` (`kestrel.bench_run/v3`, `kestrel schema run`) now carries structured `caveats`
(rendered into `report.md`), `inputs` (byte copies + sha256 of the case YAMLs, AgentSpec,
variant set + approval log, metric profile, pre-registration, `suite.yaml` under
`<run>/inputs/`), and `git_commit: null` unless it is a real SHA.

**[planned]** metric-profile editor, pre-registration lock UI, chat-assisted rubric drafting and workbook upload, an endpoint
serving `inputs/` snapshot *contents*, shipping the bundle in the wheel (proposal:
`docs/ui_packaging_proposal.md`, awaiting approval), and live LDP chat against a real model
(needs an approved budget). Request/AgentSpec *forms* are still secondary: review + file edits first.

```
Kestrel core (Python)  ──►  local API (FastAPI, localhost only)  ──►  ui/ (React + Feathers)
       ▲                              ▲
 CLI / Python API              chat engine (replay / LDP / optional Pi)
```

- **Shared state is the contract.** Requests, AgentSpecs, artifacts, recipes, variants,
  approvals, and run results are versioned JSON/YAML files. The API is a thin layer over them;
  the UI never holds state the CLI cannot see. Every UI action has a CLI/Python equivalent.
- **UI stack:** React 19 + TypeScript + Tailwind 4 + Feathers (FutureHouse component library,
  Radix/shadcn-based, dark mode, Storybook). Feathers has no chat transcript, streaming, tool-call
  card, chart, or diff components: those are built in `ui/`. Follow Feathers' `CLAUDE.md`: call
  its Storybook MCP server before UI work when that server is listed; otherwise read vendored
  sources. Do not hand-edit `ui/src/vendor/feathers`.
- **Screens [built]:** runs, artifact viewer, and local usage; workspace home; request/AgentSpec review; variant
  approval; launch/jobs; chat (replay + LDP); and browser and workbook expert review. **[planned]:** metric profile and pre-registration lock.
- **Boundaries:** API binds to localhost; no secrets in the browser; long runs are jobs with
  status files; the UI ships as an optional built bundle (`[api]` extra), not in the base wheel.
- Chat and panels use the same workspace files, but only the human can record a scientific approval.

### 12.1 Runs workspace [built, offline fixtures]

The right pane is only a folder-style catalog of Kestrel benchmarks and validated results named
by batch indexes under `runs/` or the configured legacy harvest root. `runs/batches/demo-synthetic/` is a bundled synthetic batch result; other runs and chat proposals are gitignored. Batch and case identifiers form nested collapsible folders. The center shows a placeholder until a run is selected. **Verbose** opens on the trace table, where + and − collapse or expand a branch and selecting a row shows its messages, tool calls, and output beside the review form. **Lite** opens the output-evidence editor. **Export** downloads one workbook and its evidence in the selected mode; **Import** opens the file picker and shows a preview inline.
Provenance and the selected record's measurements and evidence live in a
panel opened from the info control beside the run title. Metric summaries, variant detection, and artifacts remain at their hash routes. Case and designer IDs come
from `config` and represent declared benchmark work. Agent results, per-task grades, and
provider trace nodes are observations. The workspace keeps agent chat mounted across run and
view changes. **Metrics** is one metric × designer summary (quality, cost, and performance as
dimension groups), a split filter, and CSV / `report.md` downloads.

A task can attach a Kosmos graph through its recorded `kosmos_complete_log_index`.
The API accepts the recorded location only inside `runs/` or the configured harvest root, rejects symlink
aliases, and requires the task and harvest manifest to agree on `session_id` and `project_id`.
An attachment is evidence about an existing Kestrel run. A Kosmos catalog entry uses a
`kestrel.kosmos_run/v1` record under `runs/kosmos/<persona>/<project>/<session>/<run-id>/`,
whose provider IDs must match the sibling `provider/manifest.json`. Live and post-hoc entries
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
ordinal score codes. Each study/version identifies immutable rubric content with explicit draft
or approval status. Opening a browser review or exporting a workbook records a
`kestrel.review_export/v1` manifest with aliases, source paths, and selected-evidence
fingerprints in `.kestrel-reviews/reviews.sqlite3` under the runs directory. The Lite browser
scoring area identifies the built-in draft and can select an approved rubric registered in that
store. Both Lite surfaces use per-snapshot aliases and omit run provenance, model, harness, agent, and
automated judge metadata from the evidence projection. Task context, outputs, and selected
file bytes are included without identity scanning. The selected view also sets the workbook
export mode. Verbose exposes identifying trace evidence and includes source references so the
browser can match a trace row to its own evidence. Its modal navigates the visible trace rows
and allows comments only on rows with a matching item.

The browser retrieves complete evidence by snapshot and item alias, and attachments by ordinal
within that item. The service resolves those identifiers against the manifest and checks the
current source before returning bytes. Artifact responses use attachment disposition and the
browser renders full item JSON as text, because selected evidence can contain active content.
The workbook importer validates the package, rubric, and evidence sheets without evaluating
formulas or extracting ZIP entries. Workbook and Lite browser scores use the same criterion
validation; blank, explicitly missing, omitted, inapplicable, and invalid responses remain
distinct. Both submission paths recheck the source at preview and confirmation. Confirmation
binds to the exact workbook bytes or validated browser responses and appends a
`kestrel.review_submission/v1` record. The browser submits the current card, with optional
`item_comments` bound to the evidence snapshot. Verbose browser submissions contain no score
rows. The server records the configured actor or local account, and the browser supplies the
local calendar date at preview; neither field appears in native forms, previews, or saved entries.
Workbook metadata is still supplied by the reviewer.

For saved entries, the service resolves the card alias within the open manifest and matches
`item_id` and `evidence_sha256` within the same run and mode. The collapsed **Comments** or
**Reviews** section counts saved human submissions with a response for that card, including
matching workbook imports. Verbose displays comments only, while Lite groups scores and any
comment by submission. Model judgments do not enter either section.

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
The general proposal below stays open.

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

Use the configured workspace as the fixed working directory. UI chat stays workspace analysis of
recorded runs; do not add eval-designer tools to it. The next launch tool should accept a structured suite, designer, split,
and run specification, then delegate to the existing `JobManager` preflight and launch path.
Present the resolved command, write scope, estimates or caps, and expected effects before a
one-shot human confirmation; show the result via job events and use the returned ID for the job
and Runs links. Do not turn a browser message into a shell endpoint. A future Bash tool needs
OS-enforced file/process isolation, a scrubbed environment, no network by default, no inherited
credentials, bounded output and runtime, and explicit writable roots for proposals. The existing
Pi policy controls tool calls but is not an OS sandbox. Do not expand it on the strength of a
command classifier alone. Destructive operations need separate human action, and overwriting a
run or approval record remains prohibited. Changes to registered evaluation rules require human
review and a new lock. Paid jobs need explicit USD and wall-time caps and an approval bound to
those exact parameters before spawning.

