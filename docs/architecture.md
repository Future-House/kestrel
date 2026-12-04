# Architecture

Kestrel evaluates declared scientific evidence. The research harness owns execution, session capture, permissions, and artifact storage. The scientist owns the protocol, the interpretation of findings, and the decision to accept a result.

## Verification

`kestrel.verification.Project` binds a versioned `Protocol` to named subjects and evidence roles. `audit(project, root, registry)` selects requirements by subject kind, reads declared project-relative files, and passes captured bytes to explicitly registered `Verifier` instances. A `Finding` records the requirement, method, status, limitation, and evidence paths and hashes. Missing evidence is `unverified`; unavailable evidence or a verifier exception is `error`. A model-assisted verifier can request review but cannot assert pass or fail.

An `Audit` fingerprints the protocol and measures elapsed audit seconds. A fingerprint identifies the serialized protocol or captured bytes; it does not establish approval, authorship, or correctness. Files are read separately, so concurrent changes can yield a mixed snapshot. Retain the corresponding artifact versions for reproduction. The reader is not an OS sandbox; run trusted configurations on controlled artifacts.

## Sessions and resources

The Pi extension calls the same CLI after observed successful file writes or edits in an approved project. It filters unrelated evidence paths before spawning the CLI. It stores an audit or the reason a probe did not produce one and adds bounded feedback without blocking the write. Shell commands, other tools, and external writers can bypass this hook. A saved session is not independent evidence of complete coverage.

`kestrel.integrations.pi_session.read_pi_session()` projects one Pi v3 session into common `Observation` records, separately from aggregation and export. `read_pi_trajectory()` combines the reader with the existing private and publication reports. A reference identifies the raw line by number and SHA-256; a prefix hash identifies the complete lines read across all saved branches. The reader ignores an unterminated tail and rejects malformed complete JSON records or conflicting entry identities. A verification observation embeds its audit and links to a unique matching tool result when available. The session stays in Pi's storage.

Codex, Claude Code, and Gemini CLI readers project native JSONL into the same `ObservedSession` and `Observation` types. They choose one source row per captured response or message and retain the exact line reference without exporting payloads. Claude and Gemini project discovery checks native workspace identity before reading the rest of a transcript. Their input selectors reject shared native usage identities for aggregate accounting and allow separate provenance summaries. `read_opencode_session()` projects explicit step totals from one compact export; its line reference identifies the complete exported document.

Claude Code and Gemini CLI return advisory text through native post-tool events. Kestrel does not write those observations into the agents' logs, so the readers do not interpret advisory text as persisted findings. Configuration, live observation, and saved-session import do not depend on one another.

Resource reporting uses the same `UsageSnapshot`, `TokenCounts`, and `CostAmount` types as the evaluation acquisition adapters. Pi summaries count distinct assistant messages and preserve missing totals. They report catalog estimates and provider-reported USD separately. Tool and summary usage is excluded because nonoverlap is not established. Audit time and enclosing probe time overlap; neither sum estimates user-visible latency. The aggregate export omits paths, raw content, model and tool labels, and individual findings, but counts and fingerprints can still be identifying.

`kestrel.usage.accounting.summarize_resources()` takes the normalized sessions directly. It rejects combinations with a recorded fork and another session because ancestry can cause duplicate accounting. `kestrel.reports.provenance.build_research_record()` links the same observations to findings and explicitly attributed scientific notes. `write_research_export()` produces separate aggregate and private outputs without copying the raw log. It can preserve explicitly selected assessed bytes if their digest still matches; a digest alone does not preserve a historical version.

## Evaluation and review

Evaluation workflows are optional producers and consumers of scientific records. An external designer can supply a locked recipe or an `EvaluationArtifact`. Recipes pin source revisions and task inputs for replay; reviewers can inspect or approve the artifact before use. A grade establishes the result of the registered grader, not correctness beyond its scope. `kestrel bench` and `kestrel run-agent` retain local grading and recorded comparisons; agent execution adapters are optional. Pipeline stage receipts and scoped provider observations support recovery and resource attribution for existing studies. A pending execution receipt, partial harvest, or cancellation request is not proof of completion.

Review packages bind rubric versions and selected evidence to submissions. Human decisions, model opinions, deterministic grades, and scientific findings remain distinct. Comparison coverage gates count registered evidence groups; below confirmed coverage, the workflow withholds outcome judging. Attribution to an excerpt does not prove that two cases are scientifically comparable. Development feedback excludes held-out outcomes; protect confirmation material outside the process as well. External optimizers can consume development reports, but the scientist chooses the comparison and acceptance rule.

Use the [CLI and Python workflows](usage.md) for verification and review, and the [pipeline guide](pipelines.md) for existing stage records. The HTTP application and embedded chat are retired; their removal does not change the format of retained run and review records.
