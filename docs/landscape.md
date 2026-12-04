# Landscape audit: existing systems, overlap, and testable gaps

Implementation audit date: 2026-11-16. The implementation audit uses these evidence labels; [scientific assessment and reference candidates](#14-scientific-assessment-and-reference-candidates) cites public sources directly:

- **[src]** read in source code at the stated commit/version
- **[ran]** executed in this repository's tests
- **[paper]** from the paper text (arXiv PDF); not verified in code
- **[meta]** from repository/PyPI metadata (GitHub API, PyPI JSON)

Nothing here was verified by running paid APIs. Re-check items marked *re-check* before
experiments.

## Scientific verification: design references

- [Vibe Science's gate engine](https://github.com/th3vib3coder/vibe-science/blob/0b9f29a65578a30ee735e05e6c5bcb26ab693ba8/plugin/lib/gate-engine.js) queries project-scoped gate records for claim checks and includes source validity and report synchronization checks. Its [hook configuration](https://github.com/th3vib3coder/vibe-science/blob/0b9f29a65578a30ee735e05e6c5bcb26ab693ba8/hooks/hooks.json) makes it a relevant baseline for runtime supervision. Kestrel starts with a post-hoc report so missing observations stay visible without requiring a particular claim lifecycle. This is a design choice, not an empirical advantage. No upstream code was copied.
- [Veritas's citation module](https://github.com/ChicagoHAI/veritas/blob/6059a376c592c8322bf5d699bc4c1e795230db56/src/veritas/core/citations.py) compares bibliographic records across catalogs. That addresses source identity, a different obligation from exact quotation correspondence. Prefer reusing tested source lookup if an authorized pilot needs that obligation.
- [RTK's Pi hook](https://github.com/rtk-ai/rtk/blob/c089965bb45fab320403b5f560969d92b22b4f65/hooks/pi/rtk.ts) delegates rewriting to a local CLI with a timeout. Kestrel uses the CLI boundary for offline and hook-driven checks, without altering the research command or taking formatted tool output as raw evidence.
- [Durable Harness's Pi Durable adapter](https://github.com/vercel-labs/durable-harness/blob/24a8871c99dc98ab318c770cf0ef6ea83af1e7f1/packages/durable-harness/src/pi-durable.ts) is an operational integration surface to assess when resumable monitoring is needed. Do not add it to the verification core or equate resumed execution with independent observation.
- [W3C PROV](https://www.w3.org/TR/prov-dm/) can relate artifacts, activities and agents; [Workflow Run RO-Crate](https://www.researchobject.org/workflow-run-crate/) can package workflow records for exchange. Evaluate an export when a pilot needs portable attribution beyond hashed local files. [OpenTelemetry's log model](https://opentelemetry.io/docs/specs/otel/logs/data-model/) is a candidate input envelope for timestamps and correlation, not an authority for scientific findings. [Open Policy Agent](https://www.openpolicyagent.org/docs) is a candidate external policy decision point when backed by trusted collection and enforcement. None is required for the first local audits.
- [PRISMA 2020](https://www.prisma-statement.org/prisma-2020) informs reporting requirements for systematic reviews. It does not turn an exploratory literature search into a systematic review. Choose obligations based on study design before borrowing a reporting checklist, and distinguish missing reporting from a demonstrated methodological defect.

These source comparisons do not establish same-task performance or integration compatibility. Vibe Research Environment, Vibe Science Codex, Eureka, Audit-Closed AI Scientist, Research Hound, AutoRepro, AI Scientist Pitfalls, and AuditOwl were identified from repository metadata but do not yet have an implementation comparison here. Select comparable releases and examine their run interfaces, fault models, and independent evaluation evidence before registering baselines. Recheck licensing and notices before reuse.

### Usage and provenance infrastructure

- [Pi session format](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/session-format.md) records assistant usage on messages and supports separate usage entries and nested tool usage. The implemented importer was exercised against a real Pi 1.8 JSONL file; it counts assistant messages only because other records may cover nested work. For controlled runs, retain catalog rates or billing records alongside the session. Pi Durable and Chord can preserve operational history; resuming a journal does not reconcile external charges or establish capture completeness.
- [LiteLLM usage](https://docs.litellm.ai/docs/completion/token_usage) normalizes provider responses for calls routed through it. It cannot backfill calls made through another client or recover an unknown historical price. Reuse it on existing model routes rather than adding a mandatory proxy. Keep verified invoices, provider telemetry, and calculated estimates as different sources.
- [OpenTelemetry GenAI spans](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/), [Phoenix traces](https://arize.com/docs/phoenix/tracing/llm-traces), and [Langfuse cost tracking](https://langfuse.com/docs/observability/features/token-and-cost-tracking) are candidate import or analysis surfaces when a study already records spans. Preserve their units, scope, and cost semantics rather than summing them with Pi's totals. These were checked at documentation level, not integrated. Use workload-specific process or accelerator profiling for compute metrics; an LLM usage record is not a hardware measurement. RTK's output rewriting is not a source of provider billing truth.

## 1. Summary

| System | Code | License | Runs offline here? | Relationship to Kestrel |
|---|---|---|---|---|
| Aviary (`fhaviary` 0.37.0, commit 24c8c5f) | yes | Apache-2.0 [meta] | yes [ran] | **Primary runtime.** Kestrel artifacts become Aviary `TaskDataset`s. |
| LDP (`ldp` 1.11.0, commit 585f223) | yes | Apache-2.0 [meta] | yes [ran] | **Primary agent runtime.** Any `ldp.Agent` can be the agent under test. |
| Benchmark-Agent (commit 3ceca32) | yes | **No LICENSE file**; `setup.cfg` says MIT [src] | no (paid LLM API required) | Baseline A (import-only). |
| AutoSciBench (arXiv 2610.05140v1) | **none found** | n/a | no | Baseline B (unsupported). |
| EvalBuilder (arXiv 2610.20099v1, commit e441d19) | yes (harness only) | **No LICENSE file** [src] | no (OpenCode + paid endpoints) | Related work only; **dropped as a baseline** (different problem). |
| Inspect AI (`inspect-ai` 0.3.290) | yes | MIT [meta] | not installed | Possible export target; do not duplicate. |
| ToolUniverse (`tooluniverse` 1.5.10) | yes | Apache-2.0 [meta] | not installed | Tool registry for agents under test; candidate **data-access layer for the builder agent**. |
| EvoSkill (commit 36f6f04) | yes | Apache-2.0 [meta] | no (paid agent CLIs) | Evolves agent prompts/skills from failures; source of *improved variants*; see §12. |
| edison-client 0.18.0 | yes | Apache-2.0 [meta] | no (platform API key) | Runtime for Edison jobs as agents under test; see §13. |

## 2. Aviary — environments, tasks, datasets [src, ran]

- `aviary.core.Environment[TEnvState]` (`src/aviary/env.py`): async `reset() -> (Messages, list[Tool])`,
  async `step(Message) -> (Messages, reward, done, truncated)`, `exec_tool_calls(...)`,
  `get_id()`, `export_frame()`, `from_task(str)`, registry via `Environment.from_name`.
- `TaskDataset[TEnvironment]`: `__len__`, `get_new_env_by_idx`, `get_new_env`,
  `get_new_env_by_args`, `iter_batches`; registry `TASK_DATASET_REGISTRY` + `TaskConfig`
  (train/eval/test kwargs).
- Tools: `Tool.from_function(fn)` builds schemas from docstrings; `Tool(tool_fn=..., info=FunctionInfo(...))`
  for hand-built schemas. `ToolRequestMessage`/`ToolResponseMessage`/`ToolCall.from_name`.
- Grading helpers (`aviary/utils.py`): `MultipleChoiceQuestion`, `MultipleChoiceEvaluation`,
  `eval_answer(..., eval_mode=EvalAnswerMode.{EXACT,CONTAINS,LLM,LLM_SCORE})`.
- Serving: `TaskDatasetServer` (FastAPI) and `TaskEnvironmentClient`/`EnvironmentClient` for
  remote environments.
- Functional envs: `aviary.functional.fenv` decorator, `DynamicState`.
- Hugging Face: packages `aviary.gsm8k`, `aviary.hotpotqa`, `aviary.labbench`
  (LitQA2, FigQA(2), TableQA(2) via `read_ds_from_hub`), `aviary.lfrqa`, `aviary.notebook`.
  **Observed gap:** these call `datasets.load_dataset(...)` **without a `revision`** argument,
  so dataset versions are not pinned by default (`labbench/task.py:read_ds_from_hub`,
  `gsm8k/env.py`, `hotpotqa/env.py` — the latter also uses `trust_remote_code=True`).

**Stable extension points Kestrel uses:** subclassing `Environment` and `TaskDataset`, `Tool`
construction, message types. Kestrel does **not** use registries (global mutable state) or the
server classes.

## 3. LDP — agents, rollouts, evaluation [src, ran]

- `ldp.agent.Agent[TAgentState]`: `init_state(tools)`, `get_asv(state, obs) -> (OpResult[Message], state, value)`;
  `Agent.wrap_action` wraps plain messages; subclasses auto-register by class name.
  Built-ins: `SimpleAgent`, `ReActAgent`, `MemoryAgent`, `TreeofThoughtsAgent`, `InteractiveAgent`,
  `HTTPAgentClient` (agent behind HTTP).
- `ldp.alg.RolloutManager(agent, callbacks, catch_*_failures).sample_trajectories(environments=..., max_steps=...)`
  returns `Trajectory` objects (`ldp.data_structures`: `Transition` with observation/action/reward/done/metadata).
- `ldp.alg.Evaluator(EvaluatorConfig, agent, dataset, callbacks)` runs an agent over a `TaskDataset`;
  metrics via `ComputeTrajectoryMetricsMixin` (reward, truncation, steps, failures, tool counts)
  and callbacks (`TrajectoryFileCallback`, `MeanMetricsCallback`, `WandBLoggingCallback`, ...).
- **Observed packaging issue [ran]:** `ldp` 1.11.0 imports `lmi.config` but declares `fhlmi`
  without a lower bound; a fresh resolve picked `fhlmi` 0.43.1 (no `lmi.config`) and failed at
  import. Kestrel's `ldp` extra adds `fhlmi>=1.10`. *Upstream fix candidate.*

**What Aviary/LDP do not provide** (verified by absence in source): a representation of
*why* a task set measures a capability (constructs ↔ tasks), provenance/licensing per task,
dataset version pinning policy, deduplication/contamination checks, grader-semantics tracking,
or mutation testing of agents. These are evaluation-*design* concerns, which is Kestrel's scope.

## 4. Benchmark-Agent ("Benchmark Everything Everywhere All at Once") [src, paper]

- Repo `Shiyun-x/Benchmark-Agent` @ 3ceca32 (2026-06-11), arXiv 2606.06462.
- Pipeline: design agent (subtasks) → grounding agent (dataset cards, transformability) →
  allocation agent (quotas) → sample realization (LLM rewrite tools + "pure" tools: TTS, OCR,
  image degradation, noise) → verification (schema, answer type, LLM semantic checks).
- Input: `{id, description, target_size}` user query + its own dataset cards
  (`data/dataset_cards/*.json`, mainly general NLP/vision/audio datasets, 18 cards shipped).
- Output: `cache/<id>/evaluation.json` = list of `{subtask_id, dataset_id, idx, id, sample}`
  (`tools/shared/export_results.py`). **The export carries no grading method, no license,
  and no dataset revision.**
- Requirements: paid LLM API for every stage (`utils/resources/models.yaml`), pinned
  `litellm==1.55.0` (conflicts with Aviary's `litellm>=1.80` dev pin — needs its own venv).
- License: GitHub reports none; no LICENSE file; `setup.cfg` declares MIT. *Ask authors
  before redistributing any outputs.*
- Kestrel support: **import-only**. `kestrel baselines prepare benchmark-agent` writes
  translated queries; outputs run externally (with approval) are normalized from
  `<imports_dir>/benchmark-agent/<case_id>/evaluation.json`. Information asymmetry: it does not
  see Kestrel task pools, so comparisons must state this.

## 5. AutoSciBench (arXiv 2610.05140v1, Genentech/KAIST) [paper]

- Represents a task as a **concept** (domain, data modality, reasoning approach) plus a
  **recipe** (how question, environment, and ground truth are built and verified). Solver
  trajectories and judge feedback revise recipes/concepts to close shortcuts; distilled
  experience guides new concepts. Domains: computational biology, materials science, clinical
  imaging. Reports lower solver accuracy than human-curated benchmarks and higher quality ratings.
- **Code:** no repository link in the v1 PDF (links inspected programmatically), GitHub
  search for "AutoSciBench" returned 0 results. *Re-check before experiments.*
- Relevance: prior work on *scientific* agent benchmark generation. Its objective is
  difficulty/anti-shortcut refinement against solver agents — which risks optimizing tasks to
  the specific solvers used (the over-fitting concern Kestrel's held-out mutations target).

## 6. EvalBuilder (arXiv 2610.20099v1) [src, paper]

- Repo `huaishengzhu/EvalBuilder` @ e441d19: a stdlib-only harness (`run.py`, `evaluate.py`,
  `verify.py` stub). An LLM agent (via OpenCode) builds a cheap **proxy** for an expensive
  reference benchmark (e.g. SWE-Bench Verified); judged by **rank fidelity**, efficiency, and
  robustness, including **held-out candidate models** blocked by a proxy.
- Ships no data/keys; needs Anthropic-compatible endpoints and real candidate trajectories.
  No LICENSE file.
- Relevance: different problem (proxy for an existing benchmark, not construction from a
  scientist's intent), but its **held-out-model generalization** protocol is directly
  reusable as a design for Kestrel's held-out agents/mutations.

## 7. Inspect AI and ToolUniverse [meta, src]

- **Inspect AI** (MIT): `Task(dataset, solver, scorer)`, many scorers, Docker sandboxes,
  log viewer; `hf_dataset(..., revision=..., trust=False)` supports pinned revisions.
  An optional Inspect-compatible export is planned only where task and grading semantics
  can be preserved. The [local compatibility probe](integration-experiments.md#offline-probes)
  exercised Inspect itself; Kestrel does not yet export to Inspect.
- **OpenTelemetry, OpenInference, and Phoenix** are candidates for trace transport, semantic
  conventions, and local visualization, respectively. Kestrel does not yet emit these traces.
  An adapter would link back to Kestrel evidence and preserve unknown attribution rather than
  inferring execution links from display order. See the [adapter boundaries](architecture.md#sessions-and-resources).
- **ToolUniverse** (Apache-2.0): 2,700+ scientific tools behind an "AI-Tool Interaction
  Protocol"/MCP. A tool source for agents under test and for tool-use tasks; not a benchmark
  designer. Kestrel must not duplicate a tool registry.

## 8. Overlap matrix

| Capability | Aviary/LDP | Benchmark-Agent | AutoSciBench | EvalBuilder | Inspect | Kestrel v0.1 |
|---|---|---|---|---|---|---|
| Execute agents on tasks | ✔ | – | ✔ (solvers) | ✔ (candidates) | ✔ | delegates to Aviary/LDP or plain callables |
| NL intent → task set | – | ✔ | ✔ | partial | – | thin recipe builder; demonstrated on narrow requests |
| Explicit constructs ↔ capabilities | – | subtasks | concepts | – | – | ✔ (schema + metrics) |
| Per-task provenance / license / revision | – | partial (dataset id) | ? | – | revision in loader | ✔ |
| Grading-semantics preservation | – | – (not exported) | recipes | verify.py | scorers | ✔ (tracked, checked) |
| Dedup / leakage / split checks | – | LLM verification | judge loop | – | – | ✔ (objective heuristics) |
| Known-defect (mutation) detection | – | – | – | held-out models | – | toy variants validated offline |
| Expert labels kept separate from automation | – | human eval in paper | quality ratings | – | – | separate post-run review records |

## 9. Research gaps we can test experimentally

1. **Construct validity vs. difficulty.** Difficulty and rank fidelity alone do not show that
   tasks measure the requested capability rather than recall. *Test:* recall-task rate and
   blinded expert construct ratings across baselines.
2. **Diagnostic sensitivity to known defects.** Test whether designed evaluations detect
   controlled defects in held-out agents without triggering on neutral changes.
3. **Overfitting to the development agents.** AutoSciBench-style refinement uses solver
   feedback. *Test:* compare detection on dev vs held-out mutations and agents.
4. **Lost grading semantics and provenance.** Benchmark-Agent's export drops grading and
   licensing. *Test:* grading-semantics-preserved and provenance-complete rates.
5. **Executability against custom agents.** Generated tasks may require tools/IO the target
   agent lacks. *Test:* tool-compatibility and reference-run graded rates.
6. **Scientist effort.** Test whether researchers spend less time building and repairing
   evaluations of comparable independently assessed quality.

## 10. Upstream contribution candidates (not done; require maintainer discussion)

- Aviary: optional `revision=` passthrough in HF-backed task datasets (LAB-Bench, GSM8k,
  HotPotQA) and recording of the resolved commit.
- LDP: declare `fhlmi` lower bound matching `lmi.config` usage.
- Aviary/LDP: a generic "submit answer + record tool calls" environment like
  `KestrelTaskEnv` may be broadly useful; propose only after it stabilizes here.

## 11. Licensing considerations

- Kestrel proposes Apache-2.0 (matches Aviary/LDP); confirm before release.
- Benchmark-Agent and EvalBuilder have no LICENSE file: do not vendor their code; imports of
  their outputs are user-provided files.
- Dataset licenses must be recorded per source; the composer excludes items whose license is
  unknown or not allowlisted (default allowlist: CC0-1.0, CC-BY-4.0, MIT, Apache-2.0).
- `kestrel` on PyPI is an unrelated project (0.9.2, inference engine); the distribution is
  `fhkestrel` (unregistered at audit time), import name `kestrel`. Installing both in one
  environment would conflict.

## 12. EvoSkill (sentient-agi/EvoSkill) [src, meta]

- Apache-2.0, Python >= 3.12, commit 36f6f04 (2026-07-06). CLI `evoskill init|run|eval|skills|diff|logs`
  and a Python API (`EvoSkill`, `EvalRunner`).
- Loop: base agent attempts benchmark -> proposer analyses failures -> generator writes skills
  (SKILL.md folders) or rewrites the system prompt -> evaluator scores on a held-out validation
  set -> top-N programs kept as git branches (`program/iter-skill-N`).
- Documented evolution modes: `prompt_only`, `skill_only`. A `tool_generator` schema exists in
  `src/schemas/`; **not verified to be wired in**, so tool evolution is not assumed.
- Harnesses: Claude Code, OpenCode, OpenHands, Goose, Codex CLI, Harbor.
- Benchmarks: CSV (question/answer) or Harbor containerized tasks; its README lists
  "evolution without a benchmark" as an open direction. Kestrel can supply the benchmark.
- Fit: adapter only; run on the dev split; evaluate evolved programs on held-out tasks and as
  improved variants. Paid model calls; needs approved budget. Tasks graded by tool-call or code
  checks do not fit CSV scoring.

## 13. Edison client and Edison agents [src, docs.edisonscientific.com read 2026-11-16]

- `EdisonClient.run_tasks_until_done / arun_tasks_until_done / create_task / get_task /
  cancel_task`; results carry `answer`, `formatted_answer`, `status`, `task_id`.
  `create_task` returns `trajectory_id`. `get_job_event_usage(execution_id, execution_type)`
  reads `GET /v0.1/job-events/usage`. `cancel_task` posts `/v0.1/trajectories/{id}/cancel`
  (live effect unverified). `create_task` is wrapped in tenacity retries on connection errors
  (ambiguous POST can double-submit). Kestrel's adapter does not add its own create retry.
  It requests cancellation once on cap or timeout; the effect on live work remains unverified.
- `JobNames` (0.18.0 [src]): `LITERATURE`, `LITERATURE_HIGH`, `ANALYSIS`, `PRECEDENT`,
  `MOLECULES`, plus aliases (`CROW`, `DUMMY`, …). **No Kosmos job name.** Platform docs
  (read 2026-11-16) did not list Kosmos as a named job. Kestrel uses the Aries chat
  adapter for Kosmos. Custom deployed jobs are called by name.
- Modifying agents: (1) `Profile` on deploy, (2) per-call `RuntimeConfig` with `environment_config`
  keys `tool_names`, `prompting_config`, `llm_config`, `compaction_config`,
  `guidance_dag_overrides`, `data_storage_uris`, (3) directives bound without redeploy. The docs
  page marks these as enterprise/admin-gated; per-call overrides must be verified per account.
  These are natural ablation knobs for variants.
- Named jobs require a platform API key. Runtime, rate limits, and nondeterministic output
  affect how many matched runs a study can collect.

## 14. Scientific assessment and reference candidates

Sam Gerard's [National Academies article](https://www.nationalacademies.org/news/ai-is-advancing-faster-than-it-can-be-tested-how-can-science-keep-up) (November 23, 2026) reports on a meeting of experts. Participants discussed saturation, repeated exposure, real-world generalization, the difficulty of assessing agent decisions and reproducibility, and the trade-off between refreshing tests and preserving longitudinal comparability. The article describes BEACON, the Benchmarking, Evaluation and Assessment Consortium for Science, as an effort discussed at the meeting to share approaches to leakage, blind testing, uncertainty, and continuous benchmarking. It is a meeting summary, not a consensus study; the report does not establish a Kestrel partnership or independently confirm a consortium program.

- [MLCommons Science Working Group](https://mlcommons.org/working-groups/research/science/) describes curation and distribution of scientific datasets and benchmarking against quantifiable targets. Shared provenance and reproducible benchmark packaging are complementary to Kestrel's proposed tests of how individual scientists define and validate task-specific measures.
- [CASP](https://predictioncenter.org/) uses blind protein structure prediction; [CAGI](https://genomeinterpretation.org/) runs periodic assessment of genome interpretation; [DREAM Challenges](https://dreamchallenges.org/) organizes community assessment on biomedical research questions. These provide precedents for independent target custody, review, and recurring rounds. A blind prediction target can provide prospective outcome evidence, but a bounded challenge is not evidence that an agent performs well across an entire workflow.
- [MT-Bench and Chatbot Arena](https://arxiv.org/abs/2306.05685) use human preference comparisons and study model-judge biases for open-ended chat outputs. They illustrate a way to collect and calibrate judgments without exhaustive answer keys; agreement with preferences does not validate scientific correctness. [BenchGuard](https://arxiv.org/abs/2604.24955v2) audits specifications, environments, and graders and reports checks on ScienceAgentBench and a BIXBench subset. Auditing an instrument and measuring performance with it are separate tasks. [EvalBuilder](https://arxiv.org/abs/2610.20099v1) evaluates proxy fidelity and held-out model generalization with a reference benchmark supplied to the builder; E7 instead varies what reference evidence the designer can see.
- [Dynabench](https://aclanthology.org/2021.naacl-main.324/) uses humans and models in the loop to collect hard NLP examples. [Generalization in Adaptive Data Analysis and Holdout Reuse](https://arxiv.org/abs/1506.02629) explains why adaptive reuse can overfit the holdout itself. These motivate independently checking replacements and preserving comparable anchors, not treating freshness as proof of validity. See the [historical lifecycle proposal](https://github.com/Future-House/kestrel/blob/c60b6d3/docs/architecture.md#evaluation-lifecycle-future).

Public release metadata and license declarations support the following shortlist. No gated rows or benchmark runs were needed to screen it.

| Reference | Version and access screen | Candidate use and limits |
|---|---|---|
| LABBench2 | [Harness `5eafca5`](https://github.com/EdisonScientific/labbench2/commit/5eafca562b9f162ff6074197396858a363083936) and [gated data `3678e7e`](https://huggingface.co/datasets/EdisonScientific/labbench2/tree/3678e7e38748477d0606407468db9cd7e2f2e667); published materials identify CC BY-SA 4.0. | Select a bounded evidence-interpretation family; audit attribution and uncertainty separately from short-answer agreement. Check source rights and grader dependencies. |
| BixBench3 | [Harness `d0e0bbb`](https://github.com/EdisonScientific/BixBench3/commit/d0e0bbb41222335b1b8878f533a58466a3a782dc) and [gated data `3be006a`](https://huggingface.co/datasets/EdisonScientific/BixBench3/tree/3be006a68327e1fd04cd2c5fc87a703e53ca67cd); published materials identify CC BY-SA 4.0. | Candidate for computational workflow reproduction or a scoped artifact audit; account for tool, data, and compute requirements separately. Do not treat artifacts from one study as independent studies. |
| Terminal-Bench-Science | [v0.1.0 repository](https://github.com/harbor-framework/terminal-bench-science/tree/v0.1.0) declares Apache-2.0 and has an [archived release](https://doi.org/10.5281/zenodo.22110253). | Consider a bounded non-biological analysis family; screen container and source assets separately, and audit whether graders accept valid alternative solutions. Oracle success validates one path only. |

Before selecting tasks, pin the allowed snapshots, confirm rights and independent access, and register scope, reference limitations, and acceptable grader behavior. Keep retrospective convergence distinct from prospective outcomes. Potential collaborations include seeking permissioned briefs and grader audit cases from benchmark maintainers, or discussing blind assessment and versioning practices with challenge organizers and scientific benchmarking groups. These are opportunities, not partnerships or dependencies.

## 15. Mechanistic evidence and external tools

Goodfire's [BioReason-Pro 2 study](https://www.goodfire.com/research/building-stronger-biological-reasoning-models) separately reports cited-sequence accuracy, internal intervention effects, and selected laboratory outcomes. The comparisons motivate testing whether an evaluation distinguishes reliance on one modality from a text shortcut. Effects from replayed prefixes are conditional on the replay protocol; generated explanations are not internal measurements, and a laboratory result supports the tested prediction rather than every step in its explanation. [Accelerating Interpretability](https://www.goodfire.com/blog/accelerating-interpretability) proposes scalable external experimentation and structured causal claims. It motivates retaining protocols, evidence, and disagreement, but is a research agenda rather than evidence that automated interpretability has been validated.

| Project and checked release metadata | Relevant interface, model scope, and dependencies |
|---|---|
| [NNsight 0.8.4](https://pypi.org/project/nnsight/0.8.4/), MIT | [`NNsight(module)` and `model.trace`](https://github.com/ndif-team/nnsight/blob/v0.8.4/src/nnsight/modeling/base.py) wrap a local PyTorch module and expose named activations. Its transformer wrappers and NDIF remote execution are separate options. Local use requires PyTorch and Transformers. |
| [TransformerLens 4.4.0](https://pypi.org/project/transformer-lens/4.4.0/), MIT | [`TransformerBridge`](https://github.com/TransformerLensOrg/TransformerLens) exposes transformer activations and hooks, including for GPT-2. Release metadata requires PyTorch ≥2.6 and Transformers ≥5.9; memory and accelerator needs depend on the selected checkpoint and cached activations. |
| [pyvene 0.1.8](https://pypi.org/project/pyvene/0.1.8/), Apache-2.0 | [`IntervenableModel`](https://github.com/stanfordnlp/pyvene) wraps PyTorch models with configured component interventions, including supported Hugging Face transformer architectures. It declares PyTorch ≥2.0 and Transformers ≥4.45.1. Check model component mappings and memory on the intended runtime. |
| [SAELens 6.56.1](https://pypi.org/project/sae-lens/6.56.1/), MIT | [SAE training and inference](https://github.com/jbloomAus/SAELens) on PyTorch activations, with TransformerLens integration. A pretrained SAE must match the model, hook, and representation. SAE training requires activation data and separate compute; feature activation alone is correlational. |
| [Neuronpedia client 1.2.1](https://pypi.org/project/neuronpedia/1.2.1/), Apache-2.0 | [External feature catalog, API, and visualization](https://github.com/hijohnnylin/neuronpedia) for published model and SAE sets such as GPT-2 and Gemma. Analysis depends on available indexed artifacts; self-hosted inference has separate model residency and accelerator requirements. Link to a versioned feature report instead of duplicating its viewer. |

## Optimization, diagnosis, and evaluation construction

The GEPA 0.1.4 wheel was installed and tested in a clean Python 3.12 environment. The other
entries below are source or documentation observations, not compatibility results. Repository
activity and licenses refer to public code checked on 2026-12-01, not service, model, or data terms.

| System | Evidence and decision |
|---|---|
| [GEPA 0.1.4](https://pypi.org/project/gepa/0.1.4/) (MIT) | [`optimize_anything`](https://github.com/gepa-ai/gepa/blob/v0.1.4/src/gepa/optimize_anything.py) accepts a text seed, datasets, and an evaluator returning `(score, side_info)`. `side_info` accepts structured feedback and a reserved `scores` key for Pareto objectives. The offline fixture exercises scalar ranking, structured feedback, callable reflection, and candidate history, without provider clients. Kestrel omits native Pareto scoring for this slice because critical grade minima gate the per-case reward. GEPA's `valset` participates in search; neither input is an independent confirmation split. Reuse GEPA and keep acceptance, capture, and custody in the study. |
| [DSPy](https://github.com/stanfordnlp/dspy) (MIT) and [EvoSkill](https://github.com/sentient-agi/EvoSkill) (Apache-2.0) | DSPy exposes a GEPA teleprompter for DSPy programs and signature/module-level optimization. EvoSkill discovers skills using harness evaluations and can compare distributed skill edits. Try the former for a DSPy-native pipeline and the latter only if skill discovery is needed; neither needs to sit between GEPA and one stage prompt. |
| [Agent Harness Optimizer](https://github.com/airbnb/agent-harness-optimizer) (Apache-2.0), [Meta-Agent](https://github.com/canvas-org/meta-agent) (MIT) | Agent Harness Optimizer documents benchmark-driven system-prompt and tool-interface edits with checkpointed acceptance; Meta-Agent documents persisting trace-derived changes. These are alternative end-to-end optimizers. Neither was tested on a scientific grader or audited for confirmation custody. |
| [ADAS](https://github.com/ShengranHu/ADAS) (Apache-2.0), [AFlow](https://github.com/FoundationAgents/AFlow) and [AutoAgent](https://github.com/HKUDS/AutoAgent) (MIT) | ADAS searches agent designs, AFlow searches code-represented workflows, and AutoAgent constructs workflows in its own framework. Their scope exceeds an instruction-only edit. `karpathy/autoresearch` documents a fixed-budget training loop that edits `train.py`; it is a protocol example, not a drop-in scientific evaluation API. Its redistribution terms were not verified. |
| [AgentRx](https://github.com/microsoft/AgentRx) (MIT) | Its CLI takes a trajectory JSON; the documented stages normalize traces, generate static and dynamic invariants, check them, and report candidate failure locations. Reuse those outputs as hypotheses if one trace mapping is needed. Establish causation through a controlled intervention with fixed upstream inputs and downstream checks. No AgentRx execution or scientific calibration was performed. |
| ProbeAgent | The name does not identify an unambiguous scientific diagnosis artifact. The [same-named public CLI](https://github.com/sumamovva/probeagent) documents red-team evaluation rather than scientific failure localization. It is not proposed for this workflow. |
| [EvalAgent](https://github.com/QW1128/Evalagent) (MIT), Benchmark Factory | The EvalAgent bundle documents sample selection based on evaluation value and prior weakness, but requires a separately mounted data bundle. It is a possible selection baseline if data rights and interface can be verified. The [public synthetic benchmark factory](https://github.com/miasaka-mikoto/synthetic-benchmark-factory) (MIT) generates and validates synthetic tasks, initially for long-term memory. Its fitness for authentic scientific evaluation and its identity as the intended Benchmark Factory are unverified. |
| AutoSciBench, Benchmark-Agent, and EvalBuilder | Sections 4–6 document distinct paper, source, and license evidence. Consider a pinned compatible builder as a BAESE comparison; use its artifacts as input only when source rights, grading, and exposure controls survive export. Integration is not needed for the first assisted pilot. |

Keep scientific constructs, evidence provenance, validated diagnostics, and acceptance rules in
Kestrel because they require domain review independent of the tools doing the search and
execution. Keep the existing lightweight grader runner and review records; defer a scheduler,
trace diagnosis engine, tool registry, fresh harness, or optimizer. Use external harnesses via
files or the existing Python boundary. Prefer an upstream contribution if a reusable export
meets the required semantics. The [research plan](research_plan.md#separate-studies-of-incremental-value-proposed)
tests the incremental benefit of Kestrel guidance and validators; if those add value without a
separate application, distribute them as a library and skills for existing agents.

## 16. Closed-loop integration decisions

GitHub metadata checked on 2026-11-25 showed the repositories below as unarchived and with pushes in 2026. That establishes recent repository activity, not support responsiveness or dependency compatibility. See the [pinned runtime audit and local probes](integration-experiments.md) for tested versus documented behavior. The local Aviary (`24c8c5f`), LDP (`585f223`) and PaperQA (`c692d0d`) snapshots target Python 3.11 or later. Before adoption, pin the release and verify its isolated install, transitive terms and observable behavior. Initial scoping requires no new packages.

| Candidate | Scope, integration surface and decision |
|---|---|
| Aviary and LDP (Apache-2.0) | Use `Environment` and `TaskDataset` for functional tools and `RolloutManager`/callbacks for compatible agents. Kestrel already uses these for static tasks and builder sessions but does not retain portable graded episodes. Own the evaluation binding, not rollout execution. Contribute loader pinning or a trace fix upstream if the fixture exposes a reusable gap. Check remote-code settings before using a loader. |
| Inspect AI (MIT) and Harbor (Apache-2.0) | Inspect supplies solver/scorer execution and logs; Harbor supplies containerized tasks and isolated verifiers. Both overlap runtime, not scientific specification. Try Inspect only for a concrete BYOH export requirement, and the existing Harbor-to-Inspect bridge before a separate Harbor adapter. Require parity for grades, missingness, permissions and evidence. |
| LangGraph, OpenHands and Pi (MIT) | LangGraph checkpoints and interrupts address workflow persistence; OpenHands SDK conversations and Pi RPC address coding-agent interaction. None supplies scientific state or independent scoring. Defer LangGraph until resumption across real approvals is required. Compare one isolated coding harness only if implementing reviewed specs is a demonstrated bottleneck. Kestrel's Pi chat bridge has fake coverage and is not an isolated AUT worker. |
| [PaperQA](https://github.com/Future-House/paper-qa) and Edison | PaperQA offers document indexing and query; use a frozen source packet first. Edison named jobs and Kosmos chat already have static adapters, not controlled experimental environments. Keep retrieval and execution upstream; Kestrel records sources, versions and visible answers. Check service permissions and live observability before any provider comparison. |
| [ToolUniverse](https://github.com/mims-harvard/ToolUniverse) (Apache-2.0) | The tool API can expose external databases, APIs and computation without a second registry. Add one allowlisted connector only for a demonstrated gap. Pin tool schemas and captured responses, track rights per source and replay recorded responses. Fix reusable provenance gaps upstream when possible. |
| [Ax](https://github.com/meta/Ax) and [BoTorch](https://github.com/meta-pytorch/botorch) (MIT) | Ax's `Client` manages trials and objectives; BoTorch supplies lower-level PyTorch optimization. Kestrel does not select quantitative trials and should not build a library for it. Choose at most one domain integration, favoring Ax if its constraint and trial APIs suffice. Verify finite-action selection and failed-trial handling against the benchmark before comparison. |
| EvoSkill (Apache-2.0) | Reuse prompt/skill evolution only after a compatible frozen dev export and isolation audit. Its own validation data must also come from Kestrel's development split. Kestrel binds the independent comparison. CSV answers do not encode trajectory or file-grade semantics. |
| [Ibis0](https://github.com/EdisonScientific/ibis0) and [Evo 2](https://github.com/ArcInstitute/evo2) (Apache-2.0 code) | Ibis0 is a reference for evidence-deliberation tasks and reward packaging, not a general experimental runtime or a validated grader for other tasks. Evo 2 is a sequence model with a different scope. Defer both as dependencies. Any later use needs a specific construct or prediction target, independent validation, and checks of data, checkpoint terms and compute. |
| External interpretability tools | Consider the §15 interfaces for a registered question and a permissioned checkpoint, with controls and independently verified intervention activation. |

For adjacent adapters, [Inspect's `EvalLog` and `EvalSample`](https://inspect.aisi.org.uk/reference/inspect_ai.log.html) and [Harbor's task format](https://harborframework.com/docs/tasks) provide execution exchange points. Map semantics explicitly, because a verifier reward or sample score does not capture evidence provenance or uncertainty on its own. Export observations through [OTLP](https://opentelemetry.io/docs/specs/otlp/) with [OpenInference conventions](https://openinf.dev/spec/semantic_conventions.html) for viewers such as [Phoenix](https://arize.com/docs/phoenix/tracing/llm-traces); keep that export distinct from mechanistic evidence. Reuse established numerical routines such as [SciPy bootstrap](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html) only with the registered resampling units, and use [Matplotlib](https://matplotlib.org/stable/api/_as_gen/matplotlib.pyplot.savefig.html) for figures from pinned scientific results. These are adapter targets, with parity checks and upstream fixes preferred over parallel formats.
