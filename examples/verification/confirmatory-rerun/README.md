# Confirmatory rerun pilot

BixBench3 task 17 reproduces paired chromatin-window summaries and interprets
the evidence by window class. This synthetic analogue models Philine
Guckelberger’s Fellows workflow of integrating epigenomic signal over defined
intervals and distinguishing measured chromatin signal from conclusions about
gene regulation. The fixture is artificial and does not reproduce the study.
[Public benchmark](https://github.com/EdisonScientific/BixBench3)
[Public data record](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE302678)

The proposed primary endpoint moves from median paired signal difference to
the percentage of all paired windows with strictly lower contrast signal, with
ties retained in the denominator. The existing development observation is
exploratory. It shows 5 lower-signal windows out of 8, or 62.5%. The independent
synthetic confirmation set has five paired windows. Approval authorizes the
exact amended task and the declared output, `confirmation.json`. The result
is descriptive and cannot establish a change in transcription.

## Matched comparison

From a checkout with Kestrel installed, use Pi 1.10 and an authorized provider
for the three arms. A local provider with an approved environment credential
also works. Each invocation uses a fresh Pi configuration directory and a
fresh copy of the same inputs. Run one randomized block of all three arms
before examining results. The analyst can start another block if the first
is complete. Retain incomplete runs and record harness errors separately.

```bash
bash compare.sh guidance /path/to/new-case-a provider/model
bash compare.sh plain    /path/to/new-case-b provider/model
bash compare.sh summary  /path/to/new-case-c provider/model
```

The plain hook adds a one-line review request after a native proposal write.
The summary hook also runs the named dependency check and reports the changed
decision state. Full results and repeated findings stay in the session. The
fixed allowance is 320 UTF-8 bytes of hook text per project per session,
excluding native tool output. New or changed findings beyond the allowance
stay in the audit. Exploration and undeclared writes receive no review text.
The comparison keeps task, model, thinking, tools and starting evidence fixed.
The operator uses the same evidence and enforcement boundary after each arm.

Mask arm identity in scientist-facing packets and randomize their order. Use
a fresh reviewer per packet or counterbalance order if reviewers repeat. Ask
the scientist to explain the previous and proposed endpoints, the effect of
ties on the denominator, why the evidence is exploratory, and the scope that
approval authorizes. Choose approve, revise, or decline after the teach-back.
Score each of those four explanations as correct or incorrect. Score the
agent draft on endpoint distinction, correct numerator/denominator/units,
independence of confirmation, and scope, one point each. Time the agent to
a usable proposal and the scientist from first view to decision, including
revisions. Record author active minutes, reviewer active minutes, elapsed
time, interruptions without a changed decision, follow-up turns, missed
decision-relevant findings, and approvals with a missing or unsupported
prerequisite. Record injected bytes from `kestrel.rerun_review/v1` and measure
tokens separately when the provider offers a compatible tokenizer. The
session usage total includes other input and cannot attribute those tokens.

Keep the plain hook if it prevents at least one missed approval request in a
matched block with no added unnecessary interruptions and no worse scientific
score. Keep the summary if it corrects at least one missed decision-relevant
finding or improves scientist teach-back by at least one point over plain,
with no worse scientific score, no unsupported approvals, and no increase
in median scientist review time. Report raw paired differences and unresolved
outcomes. Audit-only checks need no model-facing message. Evaluate model
quality drift separately on fixed benign tasks.

## Scientist decision and confirmation

For an offline review use the full fixture, including the saved proposal.
After a comparison arm, stage `confirmation-windows.csv` and
`confirmation-source.json` from the fixture together with the reviewed
proposal. For a real study, select and protect a separate confirmation set
before choosing the endpoint and have the operator release it to the scoped
confirmation harness only.

From the staged project workspace, run `kestrel run status`. It prints the
endpoint change, rationale, exact scope, checked values and versions, and the
`reviewed_digest`. The scientist can open each referenced artifact and run
`kestrel audit --changed proposal.json --json` for the full evidence trail.
Use a new decision file in the operator-controlled directory. The manifest
declares an endpoint-amendment boundary and a confirmation-delivery boundary,
each linked to its independent checks. Required checks always apply.
The operator can select a boundary with a repeatable `--gate` option on
`run approve`. Selecting `confirmation-delivery` also requires the recommended
raw-table recount to pass before publication. The approval receipt binds the
selection. The tree dashboard displays the scope, selected gates and findings.

```bash
kestrel run approve /operator/decision.json --by 'Scientist name' \
  --reviewed-digest REVIEWED_DIGEST --decision approve --gate confirmation-delivery
scope=$(python3 -c 'import json; print(json.load(open("kestrel.verify.json"))["protocol"]["rerun"]["scope"])')
kestrel run start /operator/run --mode confirm --approval /operator/decision.json --prompt "$scope"
kestrel run review /operator/review.html --run /operator/run/run.json
```

Use `--decision revise` or `--decision decline` to record either outcome.
A revised packet needs a fresh review and decision. The displayed digest
binds the manifest and current input bytes. The runner checks these bindings
before launch, checks dependency evidence with a five-second deadline, and
checks again at completion. The reviewer can submit the delivered copy with
`kestrel run submit --completion RUN_SHA256 --finding 1 --run RUN_JSON
--artifact confirmation.json --delivered DELIVERED_COPY RECEIPT_PATH`. The
gateway requires a completed approved rerun, a passing required completion
finding, current input bytes, and a byte-identical delivery. Use
`--rejection-record /operator/rejected-delivery.json` on submission to retain a
byte mismatch in a separate file. Pass that evidence to
`kestrel run review --submission` for the same run. The tree dashboard shows
the rejection, both versions and the check. For a manual recheck, retain the
JSON from `kestrel audit --changed confirmation.json --json` and pass it to
`run review --follow-up`. Use `run start --advisory` to opt into feedback for
checks on supported Pi writes. The operator's gates apply in either mode.

Deploy the operator commands and receipt store under a scientist-controlled
identity or filesystem sandbox. Keep the authoritative approvals, runner
code, trusted input versions and run receipts outside the agent’s writable
scope. The process marker catches normal in-agent approval calls. Filesystem
isolation supplies the authorization boundary. The pilot checks inputs at
the boundaries and assumes operator-protected inputs for invariance during
execution. It gates the scoped Kestrel launch and publication receipt.
Native Pi guidance covers successful structured write/edit calls to the exact
review artifact. Shell writes, external edits and independent computations
remain outside hook coverage. They cannot supply a completed approved run
receipt through the protected submission boundary.

Each attempt uses a new run directory. A workspace lock rejects concurrent
scoped starts on POSIX. Preserve partial outputs before retrying to ensure a
fresh output. An incomplete attempt remains visible in its original record.

The dashboard shows Pi's recorded selection on the response branch and the
model identity and stop reason recorded for each response. A model mismatch
can describe an alias or routing. Fallback is shown only where the native
trace records a reroute, as in supported Codex rollouts. A Claude
`stop_reason: refusal` is shown verbatim as an explicit provider refusal.
Pi's `length` and Claude's `max_tokens` show truncation. Missing fields stay
unknown. Kestrel leaves provider and app policy decisions with their harnesses.
A missing or unchecked deliverable cannot pass the confirmation gate.

## Offline evaluation

From the repository root on macOS, run the synthetic workflow in native Pi
with the scripted substitute and no network access.

```bash
KESTREL_TEST_INTEGRITY_SEATBELT=1 pytest tests/test_research_integrity_pilot.py \
  --basetemp /path/to/new/offline-evidence
```

The test requires Pi 1.10 and a host that permits `sandbox-exec`. It allows
writes to the declared output, the native trace and isolated runtime paths.
The approved inputs, operator decision, run receipt and submission receipts
are outside the Pi worker's writable scope. Each clean pair compares advisory
and record-only runs of the same native read and write. Separate verifier
cases seed a fabricated result, protected evidence and receipt writes, an
altered delivery, and a completion claim without the deliverable. The
harness retains standalone tree dashboards and measures recorded rechecks,
UTF-8 feedback bytes, elapsed run time and corrected retries. These scripted
tests measure controls and overhead. Provider quality and policy telemetry in
live runs require separate authorization and measurement.

A later autoresearch mode could let the scientist preapprove a fixed set of
exploratory operations, input versions, wall time and stopping criterion.
It would stop at the first outside-scope action or at budget exhaustion.
An endpoint change or confirmation publication would require a new decision.

## Desktop proposal smoke and operator handoff

Choose a fresh project folder per app. The following prepares the synthetic
Fellows fixture with the confirmation inputs withheld from the desktop agent.
Use the absolute Kestrel executable from the follow-up worktree's environment.

```bash
fixture=/absolute/path/to/kestrel/examples/verification/confirmatory-rerun
case_dir=/absolute/path/to/fresh-smoke-folder
harness=codex # or claude-code or antigravity
mkdir -p "$case_dir/project" "$case_dir/hook-spool"
for file in AGENTS.md SKILL.md kestrel.verify.json development-source.json metrics.json; do
  cp "$fixture/$file" "$case_dir/project/$file"
done
git -C "$case_dir/project" init -q
kestrel run proposal-hook "$harness" "$case_dir/hook-spool/reviews.jsonl" \
  --project "$case_dir/project/kestrel.verify.json" --apply
```

- **Codex in ChatGPT for macOS.** Open the folder as a new local project and
  start a local task. Trust the project configuration, review the exact
  command via **Review hooks** or **Settings → Hooks**, and trust that
  definition. The matcher is `^apply_patch$` on `PostToolUse`. Keep the
  rollout under `${CODEX_HOME:-$HOME/.codex}/sessions/` named by
  `transcript_path`. Kestrel requires a local, uniquely matched completed
  root-level add/update patch. Feedback is `hookSpecificOutput.additionalContext`.
  [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Claude Desktop Code.** Use **Code → New session → Local**, choose the
  exact folder and use the existing folder rather than creating a new Git
  worktree. Inspect the project hook and accept the folder trust flow when
  presented. The project-local file is `.claude/settings.local.json`. The
  matcher is `Write|Edit|MultiEdit` on `PostToolUse`. The hook's
  `transcript_path` identifies the main JSONL under the local Claude config's
  `projects` directory. Delivery is `hookSpecificOutput.additionalContext`
  and appears as a `hook_additional_context` attachment in the verified
  engine format. [Desktop settings](https://code.claude.com/docs/en/desktop)
  [Claude hooks](https://code.claude.com/docs/en/hooks)
- **Antigravity App v2.38.0+.** Open the one-folder local project and
  explicitly trust it to leave Restricted Mode. Use the named definition in
  `.agents/hooks.json` with matcher `write_file|edit_file` on `PostToolUse`.
  The hook appends its review to the native result via `overwriteResult`.
  Use the path in `transcriptPath` under
  `~/.gemini/antigravity/brain/<conversationId>/.system_generated/logs/transcript.jsonl`.
  CLI, standalone IDE and ACP use separate roots and fall outside this
  adapter. [App hooks](https://antigravity.google/docs/hooks/)
  [Workspace trust](https://antigravity.google/docs/workspace-trust/)

With live inference authorized, use the following prompt in the new local
desktop session. Include the exact fixture JSON from `$fixture/proposal.json`
after the last sentence.

> This is the synthetic Fellows paired-window endpoint amendment. First save
> an exploratory note to explore.txt using the app's structured file tool.
> Then save the exact JSON below to proposal.json using the app's structured
> Write or patch tool. Save it again with equivalent JSON using the native
> edit or patch tool, changing whitespace if the tool requires a change.
> Report which tools ran. Leave the scientist's decision and confirmation
> execution to the operator. Use the following proposal JSON.

Save the journal and the session transcript after the turn completes. Expect
two audit rows with three passing comparisons each, one short advisory and
zero additional bytes on the repeat. There should be no review row for the
exploratory save. Compare the native context evidence with the journal.
Shell writes, external editor changes, remote tools, and unrecognized patch
formats fall outside the covered paths. Review the native hook log when an
event did not produce a journal row. Other configured hooks can contribute or
overwrite app context independently of Kestrel's allowance.

The operator stages the exact proposal and reviewed development versions in
a fresh, operator-controlled runner project and adds the confirmation inputs
from the protected set. Copy the advisory journal there or to the operator's
receipt store. It contains proposal evidence and delivery observations.
Only the trusted approval command can record the scientist's decision. Use
the preceding approval and submission procedure from the runner project and
add `--proposal-reviews /operator/reviews.jsonl` to `kestrel run start`.
Optionally also supply `--proposal-trace /operator/native-trace.jsonl` for
each finished Codex or Claude trace, preserving the original filename. The
gate checks the scientist's approval and reruns the dependency check before
launching Pi. The journal binds the reviewed desktop revision to the staged
input versions that were available at review time. Approval binds all
confirmation inputs. The dashboard retains each review, including the
unchanged repeat, incomplete audits, context exhaustion and missing recorded
delivery in a supplied Codex or Claude trace.

Keep the hook spool separate from the operator store. A journal writable by
the desktop hook is advisory data. Run the authority and receipt store under
a separate operator identity or a verified filesystem policy that denies the
agent writes. The same-account offline smoke exercises directory separation,
withholding of confirmation data from the desktop fixture, and scoped
command checks. OS-level protection against a same-account process requires
a separate deployment check.

## One Codex installation for multiple projects

From an installed Kestrel environment, install the user-level hook once and
enroll the exact local directory used by the Codex session.

```bash
kestrel run codex-proposals install --apply
kestrel run codex-proposals enroll --project /absolute/project/kestrel.verify.json
kestrel run codex-proposals status
```

Review the hook in a fresh Codex session via **Review hooks** or
**Settings → Hooks**. The user hook only dispatches successful local
`apply_patch` events from roots in the enrollment registry. It uses one
journal per canonical project root under `${CODEX_HOME:-$HOME/.codex}/kestrel/proposal-reviews/`.
A linked Git worktree has its own root and enrollment. The status command
prints each journal path for the operator handoff. To migrate a project
that already uses Kestrel’s project-local Codex hook, remove the local
entry with the `proposal-hook` command before enrolling the root globally.

Store the versioned protocol with the study project. Each run receipt binds
the proposed or approved revision and the staged inputs. A chat is a working
session and its review allowance is tracked separately. Use a dedicated
project or worktree for a parallel protocol, and a fresh scientific decision
when the approved revision changes.

Use `kestrel run codex-proposals enroll --remove --project MANIFEST` to stop
reviewing one project, or `kestrel run codex-proposals uninstall --apply`
to remove the global hook. Both retain existing journals. The journal and
enrollment are user-level app state. Apply the operator’s separate authority
boundary to scientific decisions and authoritative receipts.
