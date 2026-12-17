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
   browser directly from disk. The file contains its own interface and records and opens offline.
   Select a check to see its criterion, finding, evidence file, and scope. A passing
   recheck links to the earlier failure when both check the same protocol, requirement, subject, and file on the
   same recorded branch. Use **Protocol checks** to inspect other requirements.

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
tree. A missing worker trace remains visible as a worker card. Multiple workers can stay expanded while you inspect a step. `handoffs` entries carry `sender` and `receiver` references
in that form, plus the shared `artifact`. Set `sender_path` or `receiver_path` when a capture
uses a different workspace-relative path. Each endpoint defaults to `artifact`.
The optional `session_labels` object maps session IDs
to reader-facing names, including sessions without a recorded dispatch. The reviewer can inspect those
assertions and their underlying records. **Recorded timeline** shows the time at each indexed
dispatch, send and receive event, including recorded recipient reads. Pi session clocks can differ.
**Worker coverage and usage** links to audit findings and monitor outcomes per worker and displays
the saved model, token and timing data with separate provider-reported and estimated cost subtotals.

An optional `submissions` entry can compare versions. Set `source` to the successful tool
result that captured the submitted file, specify the relative `artifact` path, and supply
`check` with the audit's `session_id`, `observation_id`, and zero-based `finding_index`.
When the review has no protocol receipt, bind the check to the intended protocol with
`protocol_sha256`. The audit must be on the Pi ancestry of the submission or linked through
indexed handoffs of that same artifact. The export compares the bytes the check captured
with a fingerprint from the submission event. It displays an unknown comparison where
binding or capture is incomplete. The index identifies which file version the operator's
harness says was submitted. Pi alone can establish access and captured bytes at recorded events.

## Confirmation and compliance

Declare every scientific deliverable as a workspace-relative path in `outputs`. Before
approval and confirmation, Kestrel requires a registered verifier and mapped input roles, with
at least one required check covering every deliverable. After a successful Pi exit, Kestrel
checks the current workspace against the approved protocol. A technical interruption or a change
to the approved project keeps confirmation incomplete. Exploration and drafting can proceed while
the output inventory is being defined.

The review shows the workspace gate separately from compliance on submitted evidence. The
compliance denominator is the set of required subject and criterion pairs minus supported,
version-bound findings of inapplicability. Each bound pass earns one credit. Failed and
unresolved pairs earn zero credit and stay in the denominator. The reasons table shows the
assessment state and gaps in version binding, such as a missing designation, conflicting
verdicts, or a mismatch between checked and submitted bytes. A historically recorded
submission can bind a version captured within the run. A harness receipt separately identifies
the bytes actually delivered. If the review includes both, each row identifies its evidence basis.

Recommended checks, follow-up audits, execution outside the verifiers, and files with no
configured check are outside the denominator. **No check configured** identifies an uncovered
file. **No applicable check** at a write means the hook found no matching assessment for that
event. Neither event establishes a verdict of inapplicability. Add a requirement and evidence
mapping to cover the file in a future approved protocol. Use `run review --follow-up` to show
an audit performed after the run.

Open **Workspace confirmation** or **Protocol checks** to inspect the saved findings. To
designate a completion finding for a delivery, supply the SHA-256 of the exact saved receipt
and its zero-based finding index. For compliance credit, each declared output used by that
finding must match its delivered copy. The audit retains fingerprints for the reference inputs.

```bash
kestrel run submit delivery-receipt.json --run run.json \
  --completion RUN_RECEIPT_SHA256 --finding 0 \
  --artifact table.json --delivered /path/to/harness-copy/table.json
kestrel run review review.html --run run.json --submission delivery-receipt.json
```

Use `--check` with a Pi audit observation ID to designate an in-session finding.

## Finding model and older records

The original `status` stays in the audit. New findings add an `outcome` with a `verdict`
and structured `assessment` state. The existing `detail` explains the reason and
`evidence` records the input captures. The audit and run JSON schema versions stay readable
by current Kestrel with or without the new fields. Historical JSON and Pi records are read
without migration or rewriting.

| Original label | Verdict | Assessment and supporting record | Required workspace gate |
|---|---|---|---|
| Passed | Meets | Determined. The verifier found that captured evidence meets the criterion. | Settled |
| Failed | Violates | Determined. The verifier identified a violation of the criterion in the captured evidence. | Blocks unless the exact finding has an accepted disposition |
| Not applicable | Inapplicable | Determined. The verifier established the criterion's scope excludes the case and gives its basis. | Settled by exclusion |
| Unverified | Undetermined | Missing evidence when a required role or input is absent, or a verifier identifies specific missing information within a captured file. Inconclusive when the verifier runs on available inputs but cannot decide. For older records, structured missing input evidence supports the first state. Otherwise the state is unspecified, with the original explanation retained. | Blocks |
| Pending | Undetermined | Outstanding. The record identifies an assessment or dependency that still awaits completion. | Blocks |
| Requires review | Undetermined | Human review. The verifier identifies a question requiring a person's judgment. | Blocks |
| Error | Undetermined | Technical error. Evidence access, verifier invocation or assessment failed. The evidence states and detail describe the available diagnostics. | Blocks |

Recommended checks do not block workspace completion. The gate requires every required
finding to settle. A passing recheck is a new finding. It leaves the earlier record visible.

## Scientific dispositions and amendments

A scientist can record a pending, accepted, or rejected decision for a verified violation
from a retained confirmation audit. The disposition records the reviewer, time, scientific
impact, rationale, and source receipt digest. The finding, evidence, and audited protocol
version are retained in the new receipt. When there is a later amendment, include its version
and describe the change, with the motivation in the rationale. Any new protocol for future
confirmation must be approved through the ordinary approval flow.

```bash
kestrel run disposition reviewed.json --run run.json \
  --reviewed-digest RUN_RECEIPT_SHA256 --finding FINDING_INDEX \
  --by "Scientist name" --decision accepted \
  --impact "Summarize the effect on the scientific interpretation" \
  --rationale "Explain the decision" \
  --amendment-version 2 --amendment-change "Describe the changed procedure or analysis"
```

Omit both amendment options for a deviation without a later amendment. The command writes
a new receipt, refuses to overwrite a file, and reports the recalculated workspace gate.
Acceptance allows that violation to settle the workspace gate. It remains **Failed**,
and its acceptance is shown in the selected finding and as a subset of bound failures in
the compliance summary. It earns zero pass credit and stays in the denominator. Pending
and rejected decisions continue to block. Unresolved assessments are ineligible for this
decision path. For a review of a derived receipt stored in a different directory, supply the
saved Pi trace with `--session`. Delivery receipts identify a particular run receipt digest.
When reviewing with the derived receipt, create delivery receipts against that receipt.

## Mapping to standards

| Precedent | Kestrel mapping and boundary |
|---|---|
| [OASIS SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html) | `pass`, `fail`, and `notApplicable` map to the three determined verdicts. `open` corresponds to an evaluated but inconclusive assessment and `review` to human review. Missing evidence before evaluation, outstanding work, and uncertain historical records need their own descriptions. Kestrel has no SARIF severity `level`, informational result, or suppression workflow. Technical errors concern assessment execution. |
| [NIST OSCAL Assessment Results 1.1.0](https://pages.nist.gov/OSCAL-Reference/models/v1.1.0/assessment-results/json-definitions/) | Meets and violates approximate `satisfied` and `not-satisfied`. The assessment and detail play the role of reasons, and input captures and Pi events supply evidence and observations. Inapplicability and an undetermined verdict exceed that objective state vocabulary. Kestrel has no OSCAL control, observation, risk, or remediation model. |
| [Cochrane RoB 2](https://www.cochrane.org/authors/handbooks-and-manuals/handbook/current/chapter-08) | Missing information and inapplicable signalling questions motivate distinct records. Scientific impact and the decision are additional judgments. Kestrel has no signalling question algorithm, probable yes/no responses, domain-level risk ratings, or overall risk-of-bias rating. |
| [SPIRIT and CONSORT Item 10](https://www.consort-spirit.org/item10-changestotrialprotocol) | The retained finding, rationale, impact, and optional later protocol version can document an important change, including unplanned outcomes or analyses. Kestrel has no trial-report checklist, formal amendment approval or registry workflow, an amendment-effective date or trial phase field, or automatic determination of whether a change was prespecified. |

## Live telemonitoring records

The exploratory review of the saved Parkinsons Telemonitoring study binds the participant
partition check to the version the study lead read. The analyst's failed Python import is an
execution error. It is distinct from the partition verdict. Analysis code, review notes, and
the brief had coverage gaps under the original protocol. The later confirmation record
declared three outputs and passed three required workspace checks covering the partition, both
reported MAEs, and the primary MAE statement in the brief. The saved closeout has no separate
harness delivery receipt. The independent solver follow-up remains outside the original score.

The Pi hook audits successful native `write` and `edit` calls inside the project and records
why it could not check a path when that information is available. It also fingerprints bounded
workspace files at successful native writes and edits, and at reads where the complete text result
matches the file bytes. A fingerprint identifies contents and carries no file payload. Other write
routes, incomplete reads, and uncollected workers require additional harness coverage.

`split_disjoint/v1` checks exact IDs. Use `split_disjoint_ascii_hyphen_case/v1` only when the
protocol declares that ASCII hyphens are removed and ASCII letters are uppercased before
comparing IDs. Its findings concern only the supplied split lists and that normalization rule.

## Build the review interface

The wheel and source distribution include the generated browser assets in
`src/kestrel/reports/review_assets`. Building and installing the Python package uses those
assets directly. The reviewer uses FutureHouse Feathers for React components, compiled styles,
and the wordmark, with `d3-hierarchy` for the tree layout.

To update those assets, use a local Feathers checkout with its locked dependencies installed.
The current bundle uses Feathers revision `868fa30c6b705add56714770775791b9d234ab49`.
From the Kestrel root, run the following commands with Node 22 or later.

```sh
npm --prefix /path/to/feathers ci --ignore-scripts
node frontend/protocol-review/build.mjs /path/to/feathers
```

The script type-checks the React and TypeScript sources, bundles them with esbuild, compiles
Feathers and review styles with Tailwind, and copies the official Feathers wordmark. Include
the generated assets with changes to the review interface.
