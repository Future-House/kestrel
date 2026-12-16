# Protocol review with Pi

Install Kestrel and Pi, then run the commands from the project workspace. The manifest is
`kestrel.verify.json` by default. Its directory becomes Pi's working directory.

1. Run `kestrel run status` to see the startup modes and the current protocol and project
   digests. Start open-ended work with
   `kestrel run start ../exploration --prompt "Inspect the development data"`. To draft the
   protocol with Pi, use `--mode draft` with a new run directory. Review the resulting objective,
   requirements, evidence paths, verifier versions, and acceptance criteria in the manifest.
2. From the scientist's terminal, run
   `kestrel run approve ../study-approval.json --by "Scientist name" --reviewed-digest PROJECT_SHA256`.
   Use the project digest printed by `run status` after reviewing the manifest. The approval
   records the named operator, timestamp, exact manifest digest, and the normalized protocol digest
   that appears in Kestrel audits. Each revised manifest requires a fresh approval file.
3. Start confirmation with
   `kestrel run start ../confirmation --mode confirm --approval ../study-approval.json --held-out ../held-out.csv --prompt "Apply the approved procedure"`.
   Kestrel validates the approval before spawning Pi or adding the held-out path to its prompt.
   The run receipt captures the approved digests and records manifest drift at exit when possible.
4. Generate a private local review with
   `kestrel run review ../confirmation.html --run ../confirmation/run.json`. Open the HTML in a
   browser. Select a check to see its criterion, finding, evidence file, and scope. A passing
   recheck links to the earlier failure when both check the same requirement on the same
   recorded branch. Use **Protocol checks** to inspect other requirements.

Within a Pi session, the tree shows tool results, failed events, and audit or monitor records
without a matching tool result. Matching checks appear on the tool result. When there are no
such events, the tree shows recorded user and assistant messages. Edges follow the recorded
parent IDs through intervening entries. For a technical export with linked records, use
`kestrel report --private --trajectory-html --out DIRECTORY SESSION`.

Keep the approval, run receipts and held-out data outside the Pi workspace. The launcher enforces
that directory separation and delays path disclosure. An OS or harness policy must enforce
separate filesystem permissions if the agent could otherwise read or write those paths. A
local digest establishes content identity. The approval record is an operator attestation under
that access policy. Kestrel does not authenticate the operator or block writes that fail the audit.

The review embeds saved Pi records, including prompts and tool payloads. Keep the HTML private.
For multiple workers, supply each saved Pi session with `--session` and pass a trusted harness
index with `--layout`. The index uses `stages` entries with `name` and `sessions`.
`workers` entries carry `parent`, `child_session_id`, and an optional `label`. A `parent`
identifies a `session_id` and `observation_id`. The stage counts listed workers without a
supplied session. Select a worker card to expand or collapse its recorded steps in the same
tree. Multiple workers can stay expanded while you inspect a step. `handoffs` entries carry `sender` and `receiver` references
in that form, plus the shared `artifact`. The reviewer can inspect those
assertions and their underlying records. Pi's native entry IDs and parent IDs supply the
within-session tree. Kestrel findings and results reported by the agent appear separately.

## Live verification

Use a configured Pi provider. Add `--print` to any launch to run a single live turn in the terminal.
For a small verification, copy the example manifest into a fresh workspace. Ask Pi to write a
`splits.json` with one overlapping test ID. Ask it to run `kestrel audit` and repair the split
with a second write. The two write events should show a failed and then passed check under the same
protocol digest. Run `kestrel audit` to check the final file independently.

Try confirmation before recording approval, and again after changing the approved protocol
version. Both attempts should exit before creating the run directory or exposing a held-out path.
With no manifest, an exploratory Pi launch should still complete a native write and record
audit unavailability. Use separate workspaces for these checks.

The Pi hook observes successful native `write` and `edit` calls inside the project. Other write
routes and uncollected workers require additional harness coverage. The cohort verifier checks
exact ID overlap. It cannot infer aliases, data leakage, or whether held-out data was previously
accessed. The standalone viewer uses the Feathers light palette and wordmark, and D3's
`d3-hierarchy` tree layout, distributed with its license.
