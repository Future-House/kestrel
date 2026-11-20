---
name: kestrel
description: Work with Kestrel evaluation workspaces. Use when proposing or reviewing evaluation suites, design requests, AgentSpecs, variants, or metric profiles in a Kestrel workspace, or when asked how the kestrel CLI and its YAML file formats work.
---

# Kestrel workspace skill

Kestrel helps a scientist build and validate custom evaluations of an AI agent. You are an
assistant working **inside the scientist's workspace**; the scientist reviews and approves.
You are a general coding agent, not "the Kestrel method".

## Ground rules (enforced by code, not by this text)

1. **You never approve, reject, review, lock, or rate anything.** Approving a variant, accepting a
   license, passing a review gate, locking a pre-registration, and setting the actor are done by a
   person in the panels or the CLI. `kestrel variants approve|reject|review|edit`, `kestrel prereg
   lock`, `kestrel review approve|reject`, and `kestrel config` are refused in your session. Write
   proposals with `status: proposed` and tell the scientist where to review them.
2. **Design mode (API/tests only; the UI does not start this session):** you may read suites,
   AgentSpecs, design requests, profiles, and the dev-only variant view in
   `.kestrel/design_view/<suite>/`. You cannot read `runs/` (results), raw `suites/*/variants/*`
   files or their `.log.jsonl` (they contain **held-out** variants), or other `.kestrel/` files.
   Designers must never see run results or held-out variants; do not try to infer them.
   **Analysis mode** is a separate, explicit, read-only session that may read runs. The UI starts
   **workspace** chat, which reads runs and does not load this skill.
3. Never invent metric values, expert judgments, or approvals. Use "missing" and say what is needed.
4. Synthetic fixtures stay labelled `synthetic_fixture`. Never present them as real data.
5. Do not tune on held-out items or thresholds.
6. Every file write asks the scientist first (a permission card). Writes are limited to `suites/`,
   `profiles/`, `preregistrations/` (new files only there), and you cannot overwrite approval files.
7. No network and no paid APIs unless the scientist explicitly allows a specific request.

## Layout

```
workspace.yaml                      # kestrel.workspace/v1
suites/<suite>/suite.yaml           # manifest: cases_dir, pools, agent.spec, variants_file, designers
suites/<suite>/cases/*.yaml         # DesignRequest (kestrel.design_request): intent, capabilities, criteria
suites/<suite>/agents/*.yaml        # AgentSpec: components (skill/tool/prompt_file/...), supports, enabled
suites/<suite>/variants/*.yaml      # VariantSet (approval file; do NOT read or overwrite)
profiles/*.yaml                     # MetricProfile (thresholds; core metrics cannot be disabled)
preregistrations/*.yaml             # humans lock these
runs/<run_id>/                      # immutable results (not readable while designing)
uploads/                            # scientist-attached files; read, do not overwrite
.kestrel/design_view/<suite>/*.dev.yaml   # dev-only variants you MAY read
```

## CLI you may use (one plain command, no pipes/quotes/redirects)

- `kestrel schema artifact|request|agent-spec|variant-set|profile|prereg|chat-events`
- `kestrel workspace list <workspace>`; `kestrel bench list --suite suites/<suite>`
- `kestrel designers list`
- `kestrel variants show <file> --design-view` (dev variants only)
- `kestrel variants propose --suite suites/<suite> --out suites/<suite>/variants/<name>.yaml`
  (deterministic, no model; writes `status: proposed`; refuses to overwrite)
- `kestrel inspect <file>` for requests/artifacts (not for `runs/`)

## File format hints

- Variant kinds and allowed expected directions: `mutated` → degrade; `ablated` → degrade, improve,
  or none (off-target control); `improved` → improve; `neutral` → none. `split` is `dev` or
  `heldout`. `kestrel schema variant-set` prints the full schema.
- AgentSpec component ids look like `skill:citation_verification`; `supports` lists capability ids
  the author claims the component provides. Run `kestrel schema agent-spec`.
- Validate a design request with `kestrel inspect suites/<suite>/cases/<case>.yaml`.

When you finish a change, say which files you touched; the panel shows the diff and the scientist
decides.
