# Plan: panels and chat (user input in the UI)

Status: **M0–M2 of this plan are built** (workspace writes, variant panel, request/AgentSpec
review, jobs, chat replay). LDP chat is **built and tested with a scripted agent** (no live
model). Pi RPC is **built and tested only with a fake Pi** (never a live model). M3 panels
remain **planned**. Roadmap M3.5 steps 4–5 (partial).

## Shape of the solution

Panels and chat are two clients of **one file layer**. Neither holds state the CLI cannot see.

```
 scientist ─► panels (review, diff, approve) ─┐
                                              ├─► local API ─► workspace files (YAML/JSON)
 scientist ─► chat ─► agent process ──────────┘        ▲              ▲
                      (edits files via files/CLI)      │              │
                                                 file-change    CLI / Python
                                                 events (SSE)   (same functions)
```

- **Agents and humans both edit files.** Panels are therefore the **review-and-approve
  surface**: diff since the last approved/seen version, who changed it, then Approve/Reject
  stamped with the user's identity. Forms are secondary.
- **Chat is a front end for an agent that works in the workspace.** Engines plug in behind
  `kestrel.chat/v1` (`ChatEngine`). **Replay** (recorded JSONL) is the offline UI engine.
  **LDP chat** (Aviary tools + `ldp.agent`, same protocol) is Kestrel's engine (`--chat ldp`;
  scripted tests; live model not run). **Pi RPC** (`pi --mode rpc`) is an optional adapter,
  finished against fakes only, kept as a comparison arm. The M3 builder agent designs
  evaluations in `BuilderEnv`; it is not a workspace chat assistant. A general coding agent is
  not "the Kestrel method".
- **Two kinds of approval, never mixed.**
  1. _Permission_ approvals let the agent do something (run a command, write a file, use the
     network, spend money). They appear as approval cards in chat.
  2. _Scientific_ approvals are the human judgments Kestrel records (variant approved,
     license accepted, review gate, pre-registration lock). They happen **only** via panel
     buttons by a person. The backend refuses `variants approve|reject|review`, `prereg lock`,
     and similar when invoked from an agent session (`KESTREL_AGENT_SESSION=1` set by the
     chat engine), so an agent cannot approve its own proposal even by shelling out.

## Ground rules

1. **Files are the contract.** The API writes through the backend's own save/approve
   functions, never its own YAML writer, so validation and the intervention log match the CLI.
2. **Writes are opt-in:** `kestrel serve --workspace <dir> --allow-writes`. Runs are
   immutable; edits happen in the workspace.
3. **CSRF protection for writes** beyond Host/CORS: per-process token header, `Origin`
   check, JSON bodies only.
4. **Validate at the boundary; atomic writes; optimistic concurrency** (sha256 of the version
   the user saw; mismatch returns 409). External edits (agent, editor, CLI) are expected:
   the UI learns of them from file-change events and shows a diff, never overwrites.
5. **Guards live in the backend, not the UI**: validation, "approvals must be logged",
   lock checks, agent-session refusal above.
6. **Never invent identity or judgments.** The approver is the actor from local config
   (below); the UI never defaults a split, direction, or approval.
7. **Honesty guards stay on.** Held-out items labelled; locked files read-only; no combined
   score without an explicit aggregation policy; paid/networked actions gated by an explicit
   confirm that shows cost; off unless started with `--allow-paid-api`.
8. **Information boundary applies to the chat agent** (AGENTS.md invariant 1): an agent
   that helps _design_ an evaluation must not see run results or held-out variants. The chat
   engine runs in a scoped mode (see "Chat containment"). Analysis mode (read-only on runs)
   is a separate, labelled session.
9. **Stale runs are flagged:** v3 runs record `inputs` with sha256; the run view says
   "inputs changed since this run" when workspace files differ.
10. **No live model calls in tests**; chat is tested with recorded event replays.
11. **No secrets in the browser.** Model credentials stay in the user's Pi config, server-side.

## Decisions (resolved)

- **Order:** panels and chat together, on one event/file layer (this plan).
- **Real workspace directory.** `kestrel workspace init <dir>`:
  ```
  <workspace>/
    workspace.yaml        # schema_version, name, created
    suites/<suite_id>/    # suite.yaml, cases/, agents/, variants/, pools/, experts/
    profiles/  preregistrations/
    runs/<run_id>/        # immutable run records
    uploads/              # scientist-attached files for workspace chat
    .kestrel/history/     # content-addressed snapshots (baseline for diffs), events
    .kestrel/chat/        # archived chat exports; assistant cannot read them
  ```
  `kestrel workspace new-suite --from examples/design_bench` copies a fixture suite
  (fixtures are copy-on-edit). Existing `--suite` / `--runs-dir` flows keep working.
- **Identity:** set once in `~/.kestrel/config.yaml` (`kestrel config set actor
expert:<handle>`), read by the server at startup, stamped on every scientific approval,
  never defaulted or settable per request. No config: those writes are refused with
  instructions.
- **No remote jobs soon:** local subprocesses with a `status.json` in the run directory.
- **Raw YAML:** allowed (it is just files); no YAML editor built first. Agents are the more
  likely editors; the backend validates on load.
- **No fellow/real data in the repo, enforced:** default workspace `~/kestrel-workspace`;
  `serve --workspace` refuses a path inside a Kestrel checkout; workspaces carry a
  `.gitignore` of `*`; UI banner on `real_permissioned` data.

## Event and chat protocols (define first; both tracks build against them)

**File/job events** (`GET /api/events`, SSE, workspace-scoped): `file_changed {path, sha256,
by: "api"|"external"}`, `job_status {run_id, state}`, `heartbeat`. Panels refetch on events.

**Chat events** (`kestrel.chat/v1`, relayed from the engine): `user_message`,
`assistant_delta`, `assistant_message`, `tool_call {id, name, args_summary, state,
result_summary}`, `permission_request {id, kind: write|run|network|paid, summary, cost?}`,
`files_touched {paths}` (links to the diff in the panel), `error`, `turn_end`. UI replies:
`user_message`, `permission_response {id, allow|deny}`, `cancel`. There is deliberately **no**
chat event for scientific approvals.

## Tracks and milestones

Backend (**B**), panels (**P**), chat (**C**) proceed in parallel against the two protocols
above. Earliest usable slice is M1.

**M0, foundations (B). [built]** Workspace + config/identity; write plumbing (token, sha256,
atomic, audit); snapshot history; `/api/events` SSE; agent-session refusal for
scientific-approval commands; `--workspace` / `--allow-writes`. Callable
approve/reject/review returning the updated set.

**M1, first usable slice. [built]**

- P1: workspace home; reusable **diff view**; **variant approval panel** (kind, description,
  expected effect, split, targets, status; edit; approve/reject with actor; log; propose from
  AgentSpec). CLI: `kestrel variants ...`.
- C1: chat panel: transcript, streaming, tool-call cards, permission cards, files-touched,
  cancel. Tested against **recorded replay** (`kestrel.chat/v1`); no model.

**M2, real chat + request/AgentSpec + runs. [built, with the Pi caveat]**

- C2: **Pi RPC engine** (`kestrel.api.chat`, empty `[chat]` extra): spawn `pi --mode rpc`,
  translate events, Kestrel skill + workspace `AGENTS.md`, policy extension + detective
  `policy.decide`, session/turn/cost caps. **[built, never run against real Pi]**. Tests use
  `tests/api/fake_pi.py` and `tests/fixtures/pi/*.jsonl`.
- P2: request + AgentSpec **review** (rendered, diff, backend errors); run launcher
  (pre-flight, offline-only) and **jobs** (status, log tail, cancel) via `status.json`.

**M3, remaining panels. [planned]** Metric profile, pre-registration draft/lock/check,
expert rating form for E4.

**Later. [planned]** Live LDP chat against a real model (approved budget, `--allow-chat`, UI
budget confirmation); plug the M3 builder into chat if useful; model-backed variant proposer;
remote jobs. Do not extend Pi further. LDP `ChatEngine` is **[built]** (scripted; live not run).

## Chat containment (workspace UI vs API-only design/analysis)

|             | Workspace (UI default)                         | Design (API/tests only)                        | Analysis (explicit)        |
| ----------- | ---------------------------------------------- | ---------------------------------------------- | -------------------------- |
| Can read    | runs, reports, `uploads/`                      | suites (static), AgentSpec, requests, profiles | runs (read-only), reports  |
| Cannot read | `.kestrel/chat/`, registered-rule writes       | `runs/`, held-out variants and results         | writes outside workspace   |
| Can write   | notes under `proposals/`                       | suite/profile/variant _proposals_              | nothing (read-only)        |
| Tools       | read, ls, grep, find, write, edit              | those plus `kestrel` / bash allowlist          | read, ls, grep, find       |
| Never       | approvals, locks, eval-designer skill          | approvals, locks, labels, paid runs            | same                       |

Enforced by `api/chat/policy.decide` (and the Pi extension JS port) plus backend refusals
(`KESTREL_AGENT_SESSION=1`), not by prompt text. Design-mode variants are a **dev-only
projection** (`design_view.materialize`); raw variant files still contain held-out rows.
Pi containment is a seatbelt, not an OS sandbox (see Pi `security.md`). An LDP engine must
call the same `decide` on every tool.

## Risks and open questions

1. **Pi as an engine** ties live chat to a Pi install and the user's model account. Decision:
   keep the adapter behind `ChatEngine`, do not invest further; next engine is in-process LDP
   (scripted tests, live model only with an approved budget).
2. **Design-mode scoping** must be enforced mechanically; a prompt that says "don't look" is
   not a control. Held-out variants live in the same variant file as dev ones today, so the
   scoped view needs a backend projection (dev-only variants for the design agent).
3. **Cost.** Chat uses paid model calls; needs an explicit budget and visible per-session cost
   before first live use (AGENTS.md: ask before spending).
4. **Snapshot history** is our own small store; if workspaces become git repos later, revisit.
5. **Real data in chat transcripts.** Transcripts live in the workspace (`.kestrel/`), never in
   the repo or `.kestrel/runs`; document that they may contain fellow data.

## Backend asks for M0-M2 (for the backend agent)

`kestrel workspace init|new-suite|list`; `kestrel config get|set` (`~/.kestrel/config.yaml`);
`serve --workspace/--allow-writes`; callable variant approve/reject/review/propose returning
the updated set; refusal of scientific-approval commands when `KESTREL_AGENT_SESSION=1`;
dev-only variant projection for design mode; `kestrel schema agent-spec`; validate-without-
write for request/AgentSpec/profile; content hashes on reads; snapshot history; `/api/events`
SSE; `status.json` for background runs; `kestrel.api.chat` engine interface + replay engine + Pi RPC adapter (empty extra `chat`,
never live); jobs/`status.json`.

## Not planned

Hosted/multi-user mode, auth beyond the local token, in-UI trace viewer (use Inspect/Phoenix),
editing runs or artifacts after the fact.
