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
   browser. Select a finding to inspect the verifier, evidence paths and hashes, and any linked
   tool result. The stage view expands one worker at a time and shows the recorded Pi branches
   and a record index.

Keep the approval, run receipts and held-out data outside the Pi workspace. The launcher enforces
that directory separation and delays path disclosure. An OS or harness policy must enforce
separate filesystem permissions if the agent could otherwise read or write those paths. A
local digest establishes content identity. The approval record is an operator attestation under
that access policy. Kestrel does not authenticate the operator or block writes that fail the audit.

The review embeds saved Pi records, including prompts and tool payloads. Keep the HTML private.
For multiple workers, supply each saved Pi session with `--session` and pass a trusted harness
index with `--layout`. The demo shows the index format. Stage rows list explicit session IDs.
Worker relationships name a parent session and observation and an expected child session ID.
Handoffs reference both saved endpoints and name an artifact. The reviewer can inspect those
assertions and their underlying records. Pi's native entry IDs and parent IDs supply the
within-session tree. Independent Kestrel findings and submitted measurements appear separately.

## Offline demo

From a source checkout with Kestrel on `PATH`, run
`python examples/protocol-review/demo.py /tmp/kestrel-protocol-demo` with a new output directory.
The demo exercises Pi's real write tools and Kestrel audit hook using the scripted test provider.
`linear.html` shows the failed split and the repaired pass. `explore.html` shows successful writes
with audit unavailability. `workers.html` uses simulated multi-agent records to show a failed
branch, a handoff and an expected worker whose trace is missing. The demo uses a simulated
scientist approval and synthetic held-out input to exercise launch behavior.

The Pi hook observes successful native `write` and `edit` calls inside the project. Other write
routes and uncollected workers require additional harness coverage. The cohort verifier checks
exact ID overlap. It cannot infer aliases, data leakage, or whether held-out data was previously
accessed. The standalone viewer uses the Feathers light palette and wordmark, and D3's
`d3-hierarchy` tree layout, distributed with its license.
