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
| Grading | deterministic only; judge tasks "ungraded" | + rubric/judge grader (separate model, expert-calibrated) |

`kestrel-composer-v0` reads tags that humans put in the case file; it does not interpret the
request, find data, or write tasks. Results where it beats the template are true by construction
and are **not** evidence for the Kestrel method.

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
| `GraderSpec` | exact, multiple choice, numeric, keyword rubric, tool-call predicate, AST-only code check; judge/human kinds report *ungraded*; rubric-judge grader [planned] |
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
`data/kosmos_logs/<run_id>/`). `run_artifact` always wall-clocks, optionally collects usage,
watches `BudgetThresholds` (including `child_cost` when present, unsummed), and calls
`complete_log` when the AUT implements it. Paid Kosmos/Edison default to a **$5** AUT USD
cap (`--max-usd` / `usd_cap` / `KESTREL_AUT_MAX_USD`). Kosmos/Edison POST `cancel_task` on
a cap or timeout (Crow trajectory cancel **observed** live; Aries session-id cancel 404s).
Invoice equality remains unsupported.
Details: `docs/usage.md`.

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
| `usage/` | AUT `UsageSnapshot` helpers, collectors, aggregation, soft budget watch (not the builder meter) |
| `mutations/` | toy agent, code-level mutations |
| `variants/` | variant model, deterministic proposer, approval file + intervention log, direction-aware detection |
| `metrics/` | `Metric` base, built-in metrics, acceptance criteria, `profile.py` (`MetricProfile`), `AggregationPolicy` |
| `prereg.py` | pre-registration lock and run check |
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
  put builder-meter logic in AUT usage or the reverse.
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
workspace. With `--workspace` (refused inside this checkout): workspace home, request/AgentSpec
review, variant approval, diffs, run launcher + jobs, SSE file/job events, chat panel. Writes
need `--allow-writes` (CSRF token, Origin check, JSON-only, sha256 409, atomic writes, audit log).
Chat: `--chat replay` (offline fixtures), `--chat ldp --allow-chat` (in-process LDP/Aviary;
scripted tests; **live model not run**), or `--chat pi --allow-chat` (optional; **tested only
against `tests/api/fake_pi.py`, never against real Pi**). Protocols: `kestrel.api_events/v1`,
`kestrel.chat/v1` (`kestrel schema chat-events|api-events|agent-spec`).

| Endpoint | Returns |
|---|---|
| `GET /api/health` | versions; supported schemas (run v3 + v2, artifact, agent-runs manifest) |
| `GET /api/runs` | run summaries (CLI: `kestrel runs list`) |
| `GET /api/runs/{run}` | `run.json` validated as `BenchRun`; v2 files migrated to v3 on read |
| `GET /api/runs/{run}/report` | `report.md` (CLI: `kestrel bench report --run R --no-write`) |
| `GET /api/runs/{run}/artifacts/{case}/{designer}` | validated `EvaluationArtifact` |
| `GET /api/runs/{run}/agent_runs/{case}/{designer}` | `{manifest, reference, variants: {variant_id: AgentRunResult}}`; file names come from the validated manifest and are id-checked and path-contained like client input |

Workspace (needs `--workspace`): session, file reads, variant propose/edit/approve/reject/review,
docs, diffs, history, jobs, `GET /api/events`, chat sessions/events. Writes also need
`--allow-writes` and `X-Kestrel-Token`.

`run.json` (`kestrel.bench_run/v3`, `kestrel schema run`) now carries structured `caveats`
(rendered into `report.md`), `inputs` (byte copies + sha256 of the case YAMLs, AgentSpec,
variant set + approval log, metric profile, pre-registration, `suite.yaml` under
`<run>/inputs/`), and `git_commit: null` unless it is a real SHA.

**[planned]** metric-profile editor, pre-registration lock UI, expert-rating form, an endpoint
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
- **Screens [built]:** runs + artifact viewer; workspace home; request/AgentSpec review; variant
  approval; launch/jobs; chat (replay + LDP). **[planned]:** metric profile, prereg lock, expert ratings.
- **Boundaries:** API binds to localhost; no secrets in the browser; long runs are jobs with
  status files; the UI ships as an optional built bundle (`[api]` extra), not in the base wheel.
- Chat and panels edit the same state, so either can drive the workflow.

