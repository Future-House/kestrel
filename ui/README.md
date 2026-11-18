# Kestrel review UI (`ui/`)

Local UI for Kestrel: run review **and** (opt-in) workspace writes, variant approval, jobs, and
chat replay. Research prototype (roadmap M3.5). It is **not** part of the Python wheel's source.
What is built vs planned: `INPUT_PLAN.md`.

- Talks only to the local API (`kestrel serve` / `python -m kestrel.api`) over the same
  versioned JSON/YAML the CLI uses. The UI holds no private state.
- Every view has a CLI equivalent (right-hand panel). Scientific approvals are panel/CLI only;
  chat has no approve/reject/lock message type.
- Writes are off unless `--workspace DIR --allow-writes`. Workspaces are refused inside this
  git checkout (fellow data must not land in the repo). Set identity once:
  `kestrel config set actor expert:<handle>`.
- Chat: `replay` (offline recorded events, no model); `ldp` (Kestrel engine, `--allow-chat`;
  scripted tests, live model not run here); `pi` (optional adapter, `--allow-chat`; **never run
  against real Pi here**). Nothing is spent until the UI budget checkbox. `[chat]` is an empty
  extra (Pi is npm, not pip); LDP needs `[ldp]`.
- No network access beyond `127.0.0.1`: fonts and icons are bundled, no analytics, no CDN.

## Quickstart

Requires Python ≥ 3.11 with [uv](https://docs.astral.sh/uv/), and Node ≥ 20. These commands are
offline and make no model/API calls. Workspaces must live **outside** this checkout.

**1. Install (once).**

```bash
uv venv --python 3.12 && uv pip install -e ".[dev,api]"   # `api` extra = fastapi + uvicorn
(cd ui && npm install)                                     # ui/.npmrc blocks dependency install scripts
```

The commands below call `.venv/bin/...` explicitly. To type plain `kestrel ...` instead, run
`source .venv/bin/activate` in each new terminal. Skip `uv venv` after the first time.

**2a. Workspace (writes, variants, chat replay).**

```bash
.venv/bin/kestrel workspace init ~/kestrel-workspace
.venv/bin/kestrel workspace new-suite --from src/kestrel/examples/design_bench --workspace ~/kestrel-workspace
.venv/bin/kestrel config set actor expert:you
(cd ui && npm run build)
.venv/bin/kestrel serve --workspace ~/kestrel-workspace --allow-writes --chat replay --ui-dir ui/dist
```

Open <http://127.0.0.1:8765/#/ws>. Variant panel: a suite's variants file. Chat: right-hand
**Chat** tab, start a recorded scenario (no model). Launch: `#/ws/launch/<suite_id>` (offline
designers only). Jobs: `#/ws/jobs/<run_id>`.

**2b. Runs only (read-only).** Any `kestrel bench run` output works:

```bash
.venv/bin/kestrel bench run --suite src/kestrel/examples/design_bench --run-id ui-demo --runs-dir .kestrel/runs
.venv/bin/python -m kestrel.api --runs-dir .kestrel/runs --ui-dir ui/dist
```

Open <http://127.0.0.1:8765>. Stop with Ctrl-C.

For UI development, API without `--ui-dir` and Vite (proxies `/api` to port 8765) at
<http://127.0.0.1:5173>:

```bash
.venv/bin/kestrel serve --workspace ~/kestrel-workspace --allow-writes --chat replay
(cd ui && npm run dev)
```

**3. Screens.**

| Screen                      | What to look at                                                                                                                                                                                       |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Workspace**               | Suites, cases, variant sets, recent changes. Deep link `#/ws`.                                                                                                                                        |
| **Variant approval**        | Kind, expected effect, split, status; edit; approve/reject (alert shows actor); 409 stale-hash dialog; unlogged-change review.                                                                        |
| **Doc review**              | Request / AgentSpec / suite / profile / prereg, rendered, with backend validation issues and diff since last snapshot.                                                                                |
| **Launch / Job**            | Pre-flight (unsupported designers with reasons, offline vs paid); job `status.json`, log tail, cancel.                                                                                                |
| **Chat (replay)**           | Transcript, streaming, tool cards, permission cards. Recorded fixtures; no model.                                                                                                                     |
| **Runs**                    | Every run directory, newest first, with suite, provenance, dev/held-out case counts, designers. Unreadable runs are listed with the error.                                                            |
| **Run › Overview**          | Provenance banner (synthetic data is flagged), suite/run metadata, caveats, which designers ran or were unsupported and why, cases by split.                                                          |
| **Run › Metrics**           | Summary per dimension (mean of computed values, `n = computed/evaluated`), filterable to Dev or Held-out; below it, raw results for one case. `n/a`, `awaiting label`, and `error` are never numbers. |
| **Run › Variant detection** | Pick a case and designer: effect (variant − reference), 95% CI and plot, variant split, relevance, outcome; neutral-control false alarms below.                                                       |
| **Run › Artifacts**         | Case × designer grid; `open` goes to the artifact viewer.                                                                                                                                             |
| **Artifact viewer**         | Tasks (prompt, hidden reference, grader), grader kinds, sources (revision, license), excluded items with reasons, known gaps, generation record.                                                      |
| **report.md**               | The CLI's report, verbatim.                                                                                                                                                                           |

The right-hand panel is chat (when `--chat` is set) plus CLI hints. Theme menu: light/dark/system.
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

API options: `--host` (loopback only), `--port` (8765), `--ui-dir`, `--workspace`,
`--allow-writes`, `--chat replay|ldp|pi`, `--allow-chat` (live LDP or Pi), `--dev-origin`
(default `http://127.0.0.1:5173` and `http://localhost:5173`).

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
| `GET /api/runs/{run_id}`                                | `{api_version, path, run}`; `run.json` validated against backend models          |
| `GET /api/runs/{run_id}/report`                         | `report.md` (`text/markdown`)                                                    |
| `GET /api/runs/{run_id}/artifacts/{case_id}/{designer}` | `{api_version, path, artifact, semantic_errors}`; validated `EvaluationArtifact` |
| `GET /` and assets                                      | the built UI (when `--ui-dir` is given or `ui/dist` exists)                      |
| `GET /api/session`                                      | actor, writes flag, workspace, chat engine                                       |
| `GET /api/events`                                       | SSE `kestrel.api_events/v1` (needs `--workspace`)                                |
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
  screens/         RunsList, run/{Overview,Metrics,Variants,Artifacts,Report}, artifact/*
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

**Honesty rules (enforced by components and tests).** Synthetic-fixture and generated
provenance get a non-dismissible banner. Only `computed` metrics show numbers; `n/a`,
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
- _Layout room:_ the main area is a resizable split (`autoSaveId="kestrel-layout"`). The right
  panel is chat (when enabled) plus CLI equivalents.
- _Theme:_ vendored Feathers tokens, dark mode via `.dark`, applied before first paint by
  `public/theme-init.js` (CSP forbids inline scripts). Status text uses foreground colour;
  status colour is only a secondary cue (Feathers' status tokens are below AA on the light
  page, so `index.css` adds darker light-mode variants for icons/borders).

**Feathers / Storybook MCP.** Call it when the server is running. If no Storybook MCP tool is
listed in the session, read `ui/src/vendor/feathers` (and `../feathers`) directly; do not
hand-edit the vendor tree. To run Storybook:

```bash
(cd ../feathers && HUSKY=0 npm install && npx storybook dev -p 6006 --ci --no-open)
pi mcp add storybook-feathers --url http://localhost:6006/mcp    # user-level; `pi mcp list` to check
```

Feathers' instructions ask for a Storybook story per component; this app has no Storybook
yet.

## What the UI cannot show yet

Reads `kestrel.bench_run/v3`. The API migrates v1/v2 files on read, and the UI marks such runs
"migrated" (their `inputs` are empty because snapshots did not exist then). When the backend
bumps `schema_version` again, the UI shows a schema-mismatch panel until `ui/src/data/schemas.ts`
is updated.

- **Per-task agent results.** The API serves `GET /api/runs/{id}/agent_runs/{case}/{designer}`
  (manifest), but no screen uses it yet.
- **Input snapshots** are listed (path, original, sha256) but their contents (case YAML,
  AgentSpec, variant set and approval log) are not served or rendered yet.
- **`kestrel schema run`** is not snapshotted into `src/data/schemas/` (the parity test covers
  artifact and variant-set only), so run.json is guarded by `tests/api/test_real_run.py` and
  the fixture in `src/test/fixtures/run.json` (`node scripts/make-fixtures.mjs <run dir>`).
- **Variant descriptions in detections** come from `suite.variants`; detections carry only ids.
- **Runs dir location** is not reported to the UI; CLI hints assume `.kestrel/runs`.
