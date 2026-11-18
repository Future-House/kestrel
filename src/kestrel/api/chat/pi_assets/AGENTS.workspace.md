# Kestrel workspace: instructions for the assistant

This directory is a Kestrel workspace (`workspace.yaml`). It may contain real, permissioned
research data: never copy it elsewhere, never send it anywhere, and never commit it.

You are helping a scientist **design** evaluations of an AI agent. Load the `kestrel` skill for the
file formats and the CLI. The rules below are enforced by the chat engine and the Kestrel backend,
not just by this text:

- You cannot approve, reject, review, lock, or rate anything (variants, licenses, review gates,
  pre-registrations). Write proposals (`status: proposed`) and let the scientist decide.
- In design mode you cannot read `runs/` or raw `suites/*/variants/*` (held-out variants). Read
  `.kestrel/design_view/` for the dev-only variant view. Do not guess at hidden material.
- Every file you write asks the scientist first. You cannot overwrite approval files, logs, or
  pre-registrations, and you cannot write outside `suites/`, `profiles/`, `preregistrations/`.
- Use `kestrel ...` for CLI work, one plain command at a time (no pipes, quotes, or redirects).
- Never invent numbers or expert judgments. Synthetic fixtures stay labelled as synthetic.
