# Landscape audit: existing systems, overlap, and testable gaps

Audit date: 2026-11-16. Every claim below is labelled with how it was verified:

- **[src]** read in source code at the stated commit/version
- **[ran]** executed in this repository's tests
- **[paper]** from the paper text (arXiv PDF); not verified in code
- **[meta]** from repository/PyPI metadata (GitHub API, PyPI JSON)

Nothing here was verified by running paid APIs. Re-check items marked *re-check* before
experiments.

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
- Relevance: closest prior work on *scientific* agent benchmark generation. Its objective is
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
  inferring execution links from display order. See the [adapter boundaries](architecture.md#presentation-and-interoperability).
- **ToolUniverse** (Apache-2.0): 2,700+ scientific tools behind an "AI-Tool Interaction
  Protocol"/MCP. A tool source for agents under test and for tool-use tasks; not a benchmark
  designer. Kestrel must not duplicate a tool registry.

## 8. Overlap matrix

| Capability | Aviary/LDP | Benchmark-Agent | AutoSciBench | EvalBuilder | Inspect | Kestrel v0.1 |
|---|---|---|---|---|---|---|
| Execute agents on tasks | ✔ | – | ✔ (solvers) | ✔ (candidates) | ✔ | delegates to Aviary/LDP or plain callables |
| NL intent → task set | – | ✔ | ✔ | partial | – | rule-based composer only |
| Explicit constructs ↔ capabilities | – | subtasks | concepts | – | – | ✔ (schema + metrics) |
| Per-task provenance / license / revision | – | partial (dataset id) | ? | – | revision in loader | ✔ |
| Grading-semantics preservation | – | – (not exported) | recipes | verify.py | scorers | ✔ (tracked, checked) |
| Dedup / leakage / split checks | – | LLM verification | judge loop | – | – | ✔ (objective heuristics) |
| Known-defect (mutation) detection | – | – | – | held-out models | – | ✔ |
| Expert labels kept separate from automation | – | human eval in paper | quality ratings | – | – | ✔ (`missing_label`) |

## 9. Research gaps we can test experimentally

1. **Construct validity vs. difficulty.** Generators optimize difficulty or rank fidelity;
   none report whether tasks measure the *requested* capability rather than recall.
   *Test:* recall-task rate and expert construct-validity labels across baselines.
2. **Diagnostic sensitivity to known defects.** No system tests whether its benchmark
   detects controlled agent defects. *Test:* held-out mutation detection rate with a
   negative-control mutant (false alarms).
3. **Overfitting to the development agents.** AutoSciBench-style refinement uses solver
   feedback. *Test:* compare detection on dev vs held-out mutations and agents.
4. **Lost grading semantics and provenance.** Benchmark-Agent's export drops grading and
   licensing. *Test:* grading-semantics-preserved and provenance-complete rates.
5. **Executability against custom agents.** Generated tasks may require tools/IO the target
   agent lacks. *Test:* tool-compatibility and reference-run graded rates.
6. **Scientist effort.** No system reports researcher time or interventions. *Test:* logged
   minutes/interventions in a user study (expert-label metrics).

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
  (ambiguous POST can double-submit). Kestrel's adapter does not add its own create retry and
  does not call cancel.
- `JobNames` (0.18.0 [src]): `LITERATURE`, `LITERATURE_HIGH`, `ANALYSIS`, `PRECEDENT`,
  `MOLECULES`, plus aliases (`CROW`, `DUMMY`, …). **No Kosmos job name.** Platform docs
  (read 2026-11-16) still say Kosmos is not available via this API; re-check before a DTO AUT.
  Custom deployed jobs are called by name (the DPE notebook submits
  `job-futurehouse-data-analysis-heron-dpev2`).
- Modifying agents: (1) `Profile` on deploy, (2) per-call `RuntimeConfig` with `environment_config`
  keys `tool_names`, `prompting_config`, `llm_config`, `compaction_config`,
  `guidance_dag_overrides`, `data_storage_uris`, (3) directives bound without redeploy. The docs
  page marks these as enterprise/admin-gated; per-call overrides must be verified per account.
  These are natural ablation knobs for variants.
- Practical costs: platform API key, minutes-to-hours per run (DPE notebook uses a 12 h
  timeout), rate limits, non-deterministic output (repeat runs).
- The DPE agent (`directed_protein_evolution/`): guidance markdown files (biophysicist,
  engineer, evaluator roles), 44 `SKILL.md` skills under `files/.skills/`, a three-phase
  iterative workflow; outputs are files (briefings, mutation-set JSON), not short answers, so
  offline grading is limited to structural checks; scientific quality needs a judge/expert.
