# Kestrel review UI (`ui/`)

Local UI for Kestrel: run review, workspace writes, variant approval, jobs, and
live workspace chat. Research prototype (roadmap M3.5). It is **not** part of the Python wheel's source.
What is built vs planned: `INPUT_PLAN.md`.

- Talks only to the local API (`kestrel serve` / `python -m kestrel.api`) over the same
  versioned JSON/YAML the CLI uses. The UI holds no private state.
- The right pane lists runs. The info control beside the run title shows redacted evidence for
  the selected record.
  Scientific approvals are panel/CLI only; chat has no approve/reject/lock message type.
- `kestrel serve` creates or reuses `.kestrel/workspace/` and enables writes and LDP chat.
  Use `--workspace PATH` for an existing workspace, or `--read-only` for the runs browser without
  default workspace writes or chat. Set identity with `kestrel config set actor expert:<handle>`
  for scientific approvals.
- LDP needs `[ldp]`; `--chat pi` selects a configured local Pi installation. A live session
  requires budget confirmation and can incur provider charges. Replay remains available for testing.
- The UI/API listen on loopback; fonts and icons are bundled, with no analytics or CDN. Live chat
  sends requested messages and files to the configured provider.

## Quickstart

Requires Python ≥ 3.11 with [uv](https://docs.astral.sh/uv/), and Node ≥ 20. Installation and run review do not start a model session.

**1. Install (once).**

```bash
uv venv --python 3.12 && uv pip install -e ".[dev,api,ldp]"   # Omit ldp for run review only.
(cd ui && npm install)                                     # ui/.npmrc blocks dependency install scripts
```

The commands below call `.venv/bin/...` explicitly. To type plain `kestrel ...` instead, run
`source .venv/bin/activate` in each new terminal. Skip `uv venv` after the first time.

**2a. Start the workspace.**

From the checkout root:

```bash
(cd ui && npm run build)
.venv/bin/kestrel serve
```

Open <http://127.0.0.1:8765>. The workspace is created at `.kestrel/workspace/` in the checkout if it does not exist, and the catalog reads the checkout's `runs/`, including the bundled synthetic batch example `demo-synthetic`. Configure an LDP model provider before starting chat; each live session requires budget confirmation and may incur charges. Chat writes drafts to the workspace's `proposals/` with confirmation, and attached files go to its `uploads/`. Workspace and run records can contain private data.

**2b. Add a suite to the default workspace (suite editing and jobs).** Run step 2a first to create the workspace.

```bash
.venv/bin/kestrel workspace new-suite --from src/kestrel/examples/design_bench
.venv/bin/kestrel config set actor expert:you
(cd ui && npm run build)
.venv/bin/kestrel serve
```

Open <http://127.0.0.1:8765/#/ws>. Variant panel: a suite's variants file. Chat: left-hand
**Chat / workspace name** pane; type to start. Attachments land in workspace `uploads/`.
Ask about recorded runs, traces, grades, and resource use. Writes require approval
and stay under `proposals/`. New conversation ends the in-memory session. Each turn is also
written to `.kestrel/chat/` in the same export format (transcript plus protocol events). The
history icon lists those files. Archives are not fed back into a live model. Results-informed designs are exploratory. Launch:
`#/ws/launch/<suite_id>` (offline designers only). Jobs: `#/ws/jobs/<run_id>`.

**2c. Create an additional benchmark run.** Any `kestrel bench run` output works:

```bash
.venv/bin/kestrel bench run --suite src/kestrel/examples/design_bench --run-id ui-demo
.venv/bin/kestrel serve
```

Open <http://127.0.0.1:8765> and choose a run in the right-hand **Runs** pane. The info control
beside the run title opens provenance, declared cases, and the selected record's
measurements and evidence. The trace is a collapsible table. Click a row for a popup of messages, tool calls, and agent
output, and close it when you are done. The download control exports a CSV of every record. Use
+ and − to collapse or expand a branch; there is no child count on the control. A child row,
including its + or −, is indented to the parent label. Metric cells use fixed scales across runs: grade is
linear from 0 to 1; resource scales use `log(1 + value)` and saturate at 100 USD, one million
tokens, or 3,600 seconds. Missing values stay uncolored. The right pane contains only the
folder-style run catalog. Chat stays in the left pane as you switch runs. Drag or focus the
dividers and use the arrow keys to resize; use the button on each pane to collapse it. Wide
tables scroll within the center. The selected run opens on this trace table. Benchmark summaries,
variant detection, and artifacts stay on `#/runs/<id>/metrics`, `#/runs/<id>/variants`, and
`#/runs/<id>/artifacts`.

The catalog lists executed items in `runs/batches/*/batch.json` whose referenced result is
present beside the batch file. `run-agent` always writes that catalog copy, including when
`--out-dir` points elsewhere. Add `--kosmos-logs-dir data/kosmos_logs` to include older batch
results and harvests that were written only there. Batch
and case IDs form nested, independently collapsible folders.
Matching Kosmos traces appear under the result's tasks. Configure `--runs-dir` to select a
different benchmark directory when the catalog is empty. Standalone provider harvests remain
available at `#/usage`; they do not enter the Runs catalog. Stop the server with Ctrl-C.

For UI development, API without `--ui-dir` and Vite (proxies `/api` to port 8765) at
<http://127.0.0.1:5173>:

```bash
.venv/bin/kestrel serve
(cd ui && npm run dev)
```

**3. Screens.**

| Screen                      | What to look at                                                                                                                                                                                       |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Workspace**               | Suites, cases, variant sets, recent changes. Deep link `#/ws`.                                                                                                                                        |
| **Variant approval**        | Kind, expected effect, split, status; edit; approve/reject (alert shows actor); 409 stale-hash dialog; unlogged-change review.                                                                        |
| **Doc review**              | Request / AgentSpec / suite / profile / prereg, rendered, with backend validation issues and diff since last snapshot.                                                                                |
| **Launch / Job**            | Pre-flight (unsupported designers with reasons, offline vs paid); job `status.json`, log tail, cancel.                                                                                                |
| **Chat**                    | One live conversation; attachments in `uploads/`; archives in `.kestrel/chat/` (export format); permission cards for writes.                                                                            |
| **Runs**                    | Run catalog, scrolling trace table with recorded metrics, and a detail popup for messages, tool calls, and answers. |
| **Usage**                   | Local benchmark usage and configured Kosmos harvests, execution breakdowns, and coverage. Open `#/usage`; batch results are not listed here.                                                           |
| **Run › Overview**          | The Runs workspace for the selected benchmark.                                                                                                                                                        |
| **Run › Metrics**           | One summary table: metric × designer means, grouped by dimension (quality, cost/`resource_use`, performance/`researcher_efficiency`). Split filter; CSV and `report.md` downloads. `n/a`, `awaiting label`, and `error` are never numbers. |
| **Run › Variant detection** | Pick a case and designer: effect (variant − reference), 95% CI and plot, variant split, relevance, outcome; neutral-control false alarms below.                                                       |
| **Run › Artifacts**         | Case × designer grid; `open` goes to the artifact viewer.                                                                                                                                             |
| **Artifact viewer**         | Tasks (prompt, hidden reference, grader), grader kinds, sources (revision, license), excluded items with reasons, known gaps, generation record.                                                      |
| **Export report.md**        | Downloads the CLI report; it is not rendered in the UI.                                                                                                                                               |

URLs are hash deep links (`#/ws`, `#/runs/<id>/variants`).

**Troubleshooting.**

- _"Cannot reach the local Kestrel API"_: the API isn't running, or is on another port.
- _"Schema mismatch in …"_: the run was written by a different Kestrel version than the API
  or UI understands. Re-run the bench with the current code, or check with
  `kestrel inspect <file>`.
- _`--host must be a loopback address`_: by design; the API only binds to localhost.
- _Port in use_: pass `--port 8770` (for dev mode also set `KESTREL_API=http://127.0.0.1:8770`
  before `npm run dev`).
- _`needs the 'api' extra`_: `uv pip install -e ".[api]"`.

`kestrel serve` options include `--host` (loopback only), `--port` (8765), `--ui-dir`, `--workspace`, `--read-only`, and `--chat replay|ldp|pi`. The lower-level `python -m kestrel.api` remains read-only by default and accepts `--allow-writes`, `--allow-chat`, and `--dev-origin` (default `http://127.0.0.1:5173` and `http://localhost:5173`).

## Checks

```bash
cd ui
npm run check          # typecheck (tsc -b) + eslint (incl. jsx-a11y, no-explicit-any) + prettier --check + vitest
npm run build
cd .. && .venv/bin/pytest tests/api && .venv/bin/ruff check src/kestrel/api tests/api
```

## Local API (`src/kestrel/api/`)

| Endpoint                                                | Returns                                                                          |
| ------------------------------------------------------- | -------------------------------------------------------------------------------- |
| `GET /api/health`                                       | API/Kestrel versions, supported schema versions                                  |
| `GET /api/runs`                                         | one summary per run dir, newest first; unreadable runs listed with `error`       |
| `GET /api/run-catalog`                                  | Selectable benchmark and configured batch-result IDs.                            |
| `GET /api/runs/{run_id}/review`                         | Redacted provenance, records, measurements, and trace links.                     |
| `GET /api/runs/{run_id}`                                | `{api_version, path, run}`; `run.json` validated against backend models          |
| `GET /api/runs/{run_id}/report`                         | `report.md` (`text/markdown`)                                                    |
| `GET /api/runs/{run_id}/artifacts/{case_id}/{designer}` | `{api_version, path, artifact, semantic_errors}`; validated `EvaluationArtifact` |
| `GET /` and assets                                      | the built UI (when `--ui-dir` is given or `ui/dist` exists)                      |
| `GET /api/session`                                      | actor, writes flag, workspace, chat engine                                       |
| `GET /api/events`                                       | SSE `kestrel.api_events/v1` (needs `--workspace`)                                |
| `GET /api/usage`                                        | Local harvest and benchmark index, plus known harvest cost by project.           |
| `GET /api/usage/harvest?key={relative_directory}`       | Redacted execution and model usage for one local Kosmos harvest.                 |
| `GET /api/usage/bench/{run_id}`                         | Redacted run and task usage for benchmark agent results.                         |
| workspace / variants / jobs / chat                      | see `src/kestrel/api/routes_*.py`; writes need token + `--allow-writes`          |

Errors: `404 {"error":"not_found"}` (also for every rejected/unsafe path); `409` stale sha256;
`422 {"error":"schema_validation_failed", ...}` when a file does not match backend models.

Security: loopback only; `Host` must be loopback; CORS for the dev origin; CSRF token header
on writes; Origin check; JSON bodies only; ids path-contained; strict CSP (`default-src
'self'`); Swagger/ReDoc disabled (CDN); `openapi.json` at `/api/openapi.json`. Scientific
approvals refuse when `KESTREL_AGENT_SESSION=1`. `paths.py`/`schemas.py`/`store.py` have no
web dependency; FastAPI/uvicorn live in the `api` extra.

## How the UI is built

```
src/
  data/            ALL knowledge of file shapes: zod schemas + inferred types (schemas.ts),
                   drift-tolerant parsing (validate.ts), API client (api.ts), pure
                   derivations (derive.ts), labels (semantics.ts), CLI equivalents (cli.ts)
  data/schemas/    backend JSON Schema snapshots (`npm run schema:sync`)
  app/             shell, hash router, resizable context panel, theme menu
  components/      honesty primitives: MetricValue, SummaryValue, StatusChip, ProvenanceBanner,
                   SplitBadge, OutcomeBadge, CiPlot, LoadErrorPanel, ErrorBoundary
  screens/         RunsList, run/{EvalTables,Metrics,Variants,Artifacts}, artifact/*
  vendor/feathers/ vendored Feathers subset (see VENDORING.md, THIRD_PARTY_NOTICES.md)
```

**Schema drift.** Objects are parsed strictly. Unknown fields are stripped and listed in a
non-blocking notice (additive backend changes still render). Missing or mistyped fields,
unknown `schema_version`s, and unknown values of honesty-critical enums (metric status,
provenance, split, variant outcome, direction) stop rendering of that view and show a panel
with file, versions, and every issue. Drift is caught at three levels: the API validates with
the backend's own models (422), the UI validates with zod, and `schemas.parity.test.ts`
compares the zod schemas with the backend's JSON Schema snapshots (`kestrel schema artifact`,
`kestrel schema variant-set`). `run.json` has no backend schema; its zod schema mirrors
`bench.py` and is covered by `tests/api/test_real_run.py` plus fixture tests.

**Honesty rules (enforced by components and tests).** Artifact, launch, and workspace
screens still banner `synthetic_fixture` and `generated` provenance; the run evaluation view
does not (suite provenance stays in the run-details panel and in `report.md`). Only `computed` metrics show numbers; `n/a`,
`awaiting label`, `error`, and "no record" are distinct chips and never 0. Summaries are means
of computed per-case values with `n = computed / evaluated` and the other statuses listed;
dev/held-out can be filtered. Unsupported designers are listed with reasons. Case split and
variant split are labelled separately. Every effect has its 95% CI (number and plot) beside it.
No combined score unless the run declares an aggregation policy. "No gaps reported" is not
shown as "no gaps".

**Choices.**

- _Test runner: Vitest_ (+ Testing Library, jsdom). It reuses the Vite config (TS, JSX, path
  aliases, ESM) with no Babel/ts-jest layer; its API is Jest-compatible, so tests port to
  Feathers' Jest setup if components move upstream.
- _Charts: hand-rolled SVG_ (`CiPlot`, ~100 lines). We need one glyph: point, interval, zero
  line, ±threshold band, on a shared symmetric axis. A chart library (Recharts/visx + d3)
  would add 100+ kB for that. Each plot has a text alternative and the numbers sit next to it.
- _Routing: hash router_ (~50 lines, `useSyncExternalStore`): deep links, no dependency, works
  from any static server without SPA fallbacks.
- _Layout:_ chat, center content, and run catalog share a horizontal resizable group. Both side
  panes collapse into the layout instead of covering content.
- _Theme:_ vendored Feathers tokens, dark mode via `.dark`, applied before first paint by
  `public/theme-init.js` (CSP forbids inline scripts). Status text uses foreground colour;
  status colour is only a secondary cue (Feathers' status tokens are below AA on the light
  page, so `index.css` adds darker light-mode variants for icons/borders).

**Feathers / Storybook.** The UI vendors a subset of Feathers; see `VENDORING.md` for updates. To run the sibling Feathers Storybook:

```bash
(cd ../feathers && HUSKY=0 npm install && npx storybook dev -p 6006 --ci --no-open)
```

Feathers' instructions ask for a Storybook story per component; this app has no Storybook
yet.

## What the UI cannot show yet

Reads `kestrel.bench_run/v3`. The API migrates v1/v2 files on read, and the UI marks such runs
"migrated" (their `inputs` are empty because snapshots did not exist then). When the backend
bumps `schema_version` again, the UI shows a schema-mismatch panel until `ui/src/data/schemas.ts`
is updated.

- **Run exchange and pipeline execution** are [open designs](../docs/architecture.md#123-canonical-run-and-exchange). The catalog does not discover `run-agent` results that have no batch index. Stage handoffs and non-inferiority are tested with toy stages; live-log promotion is not wired (see `../docs/usage.md`).
- **Input snapshots** are listed (path, original, sha256) but their contents (case YAML,
  AgentSpec, variant set and approval log) are not served or rendered yet.
- **`kestrel schema run`** is not snapshotted into `src/data/schemas/` (the parity test covers
  artifact and variant-set only), so run.json is guarded by `tests/api/test_real_run.py` and
  the fixture in `src/test/fixtures/run.json` (`node scripts/make-fixtures.mjs <run dir>`).
- **Variant descriptions in detections** come from `suite.variants`; detections carry only ids.
- **Run folders** are set at server startup; the UI does not browse the host filesystem.
