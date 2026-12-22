# Scientific provenance exports

Kestrel projects saved observations into linked scientific records and reviewable publication drafts. The Python interface is `kestrel.reports.provenance`; it consumes `ObservedSession` from the existing adapter and uses the existing accounting summary. It does not require runtime monitoring or a formal benchmark.

## Offline demonstration

Run the following from the repository root with Kestrel installed. The example performs the bundled synthetic artifact audit, writes a synthetic Pi-format source record under `.kestrel/`, and exports both projections. The synthetic tool event and usage values demonstrate the format; they are not measurements of an agent or an experiment. The findings come from executing the bundled deterministic verifiers. No provider or model is called.

Each destination must be new. Remove or rename the example's `.kestrel/provenance-demo` directory before repeating it.

```python
import json
from hashlib import sha256
from pathlib import Path

from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.evidence import EvidenceRef
from kestrel.reports.provenance import (
    ResearchNote,
    build_research_record,
    observation_ref,
    reproduce_research_record,
    write_research_export,
)
from kestrel.verification import Project, audit
from kestrel.verification.builtins import BUILTINS

root = Path("examples/verification").resolve()
project = Project.model_validate_json((root / "kestrel.verify.json").read_bytes())
finding_report = audit(project, root, BUILTINS)
demo = Path(".kestrel/provenance-demo")
demo.mkdir(parents=True, exist_ok=True)
source = demo / "synthetic-session.jsonl"
entries = [
    {"type": "session", "version": 3, "id": "synthetic-provenance-demo"},
    {"type": "message", "id": "assistant", "message": {
        "role": "assistant", "content": [
            {"type": "toolCall", "name": "synthetic-audit", "id": "call-1"},
        ],
        "usage": {"totalTokens": 12},
    }},
    {"type": "message", "id": "tool", "parentId": "assistant", "message": {
        "role": "toolResult", "toolName": "synthetic-audit", "toolCallId": "call-1",
        "isError": False,
    }},
    {"type": "custom", "id": "verification", "parentId": "tool",
     "customType": "kestrel.audit/v1", "data": {
         "toolCallId": "call-1", "audit": finding_report.model_dump(mode="json"),
     }},
]
with source.open("x", encoding="utf-8") as stream:
    stream.writelines(json.dumps(entry) + "\n" for entry in entries)
session = read_pi_session(source)
notes = [ResearchNote(
    id="review-1", kind="uncertainty", origin="human_annotation",
    text="The bundled quotation check does not establish source authority or entailment.",
    observation_refs=[observation_ref(session.session_id, "verification")],
)]
for name, path, feature in (
    ("Quotation audit", "citation.json", "source-text-comparison"),
    ("Split audit", "splits.json", "split-membership-comparison"),
):
    notes.append(ResearchNote(
        id=path, kind="design", origin="human_annotation", text=name,
        method="synthetic-audit-codebook/v1",
        functional_features=["manifest-driven", feature],
        observation_refs=[observation_ref(session.session_id, "verification")],
        evidence=[EvidenceRef(uri=path, sha256="sha256:" + sha256((root / path).read_bytes()).hexdigest())],
    ))
write_research_export([session], demo / "publication")
write_research_export(
    [session], demo / "private", notes=notes, private=True, trajectory_html=True,
    artifact_root=root, preserve_paths=["source.txt", "citation.json", "splits.json"],
)
retained = json.loads((demo / "private/research.json").read_text())
assert reproduce_research_record(retained) == build_research_record([session], notes=notes)
```

Open `.kestrel/provenance-demo/private/trajectory.html` to follow the synthetic call, result, and verification. The two design notes share one of three feature labels, so the comparison plots an overlap of one third. Inspect `.kestrel/provenance-demo/private/research.json` for exact observation references, linked findings, protocol identity and hash, evidence states and hashes, the explicitly attributed annotation, and resource coverage. The preserved files under `private/artifacts/` are the exact assessed versions. `publication/methods.md` is a methods disclosure draft; `publication/summary.csv` is a supplementary table, and `publication/publication.json` contains the per-session accounting summary. `manifest.json` pins the exported file bytes, excluding itself.

The example uses synthetic inputs and demonstrates the export format, not scientific validity or capture completeness.

## Scientific records and evidence

`build_research_record(sessions, notes=...)` creates a deterministic, versioned private projection. The three layers remain separate:

1. The original harness session remains the raw source. `read_record_bytes(session, observation_ref(...))` resolves one exact line and verifies its recorded SHA-256. Appending records does not change earlier references. Missing files raise `OSError`; missing or changed lines raise `ValueError`. Source availability is explicitly `not_checked` during projection, and the export never copies the original log.
2. The structured projection retains common observations and their original provenance labels, verification findings, protocol ID/version/hash, evidence paths/states/hashes, and caller-supplied scientific notes. A finding reference names its observation and finding index. Native observation IDs are scoped to their source session; matching bare IDs or timestamps never joins sessions.
3. Derived summaries cite their supporting observation references and the accounting method. `reproduce_research_record(json.loads(...))` rebuilds the projection from retained structured observations and notes, without trusting stored totals or reopening raw logs. This is reconstruction of the projection, not authentication of its contents.

`ResearchNote` supports objectives, hypotheses, designs, outcomes, decisions, negative results, interventions, uncertainties, and protocol deviations. Notes are supplied by the caller; they are never inferred from agent messages. `origin` distinguishes `human_annotation`, `agent_reported`, and `model_assisted`; the last requires a declared `method`. `revises` references an earlier supplied note. `observation_refs` must resolve within the selected sessions. `EvidenceRef` values point to immutable evidence without fetching it or attesting its contents. An empty evidence list explicitly permits an unsupported annotation; it does not turn it into a verified fact.

A design can supply `functional_features`, a nonempty list of unique, case-sensitive labels. A coded design requires a `method` identifying the task and versioned codebook, at least one observation reference, and at least one evidence reference. The HTML report compares only notes with the same `method`. Omit features for an uncoded design, or attach an uncertainty note where the code is ambiguous. Notes are retained verbatim as scientific assertions; the report neither resolves methodological differences nor chooses which revision to use.

Persist notes through the consuming application's existing records. This module does not maintain a scientific state database or infer rationale, causality, lifecycle completion, human contributions, or hidden reasoning.

Supply one snapshot per native session. Identical repeated inputs collapse; conflicting snapshots are rejected. Re-read the growing source to replace a partial snapshot with its recovered version. The adapter collapses exact duplicate source records and ignores an unterminated tail. The projection preserves that coverage flag. Per-session accounting is retained without cross-session summation because different sessions can observe overlapping work. Session IDs are not evaluation run IDs; linking them to `BenchRun`, pipelines, or external investigations requires an explicit caller-owned mapping.

## Artifact preservation

`write_research_export(..., private=True, artifact_root=root, preserve_paths=[...])` optionally retains assessed versions in a new export directory. The default allowlist is empty. Only evidence marked `read` with a captured SHA-256 is eligible. Every selected path must have been assessed, stay within the supplied root, and match its assessed digest. One root applies to the selected sessions; select sessions from that artifact workspace, or export different roots separately.

Files are bounded by `max_artifact_bytes`, which defaults to 1,048,576 bytes across unique preserved contents. Identical content is copied once by hash. Each assessed path/version gets a receipt with state `not_requested`, `preserved`, `missing`, `unavailable`, `version_unavailable`, or `size_limit`. Findings also retain originally missing and unavailable evidence. A later changed file cannot recover its historical bytes; retain an assessed version before replacing it, or use the existing version-control or artifact storage reference. The exporter does not copy directories, resolve remote URIs, or create a new artifact service. Existing evaluation `RunStore` manifests and pinned pipeline packages remain their authoritative stores.

## Privacy, retention, and interruptions

Aggregate export is the default. It excludes raw messages, session IDs, source paths, model/provider/tool labels, individual findings, and all note text and external evidence URIs. The existing aggregate format retains source-prefix hashes, line counts, outcome counts, timing and measured usage coverage. Fingerprints, small counts, and timing can still be sensitive; inspect every output before sharing. The draft deliberately leaves model/tool identity disclosure for researcher review rather than exposing private labels automatically.

Private export requires `private=True` and includes evidence paths, detailed findings, usage labels, notes, and optionally selected artifact bytes. These may contain unpublished or restricted information. Excluding raw message bodies is not a guarantee of redaction: findings, annotations, artifact bytes, and labels can contain secrets. The package remains private even though it also contains an aggregate projection.

Use controlled storage under the existing gitignored `.kestrel/`, or an equivalently protected location. The exporter creates its final directory with mode `0700` on POSIX, never uploads or commits files, and does not automatically ignore arbitrary destinations, encrypt files, or schedule deletion. Researchers control retention of both original logs and exports; deleting a source does not delete its exports. Do not stage private packages. The public example contains only synthetic inputs and public bundled evidence.

Export uses the existing staged-directory helper and a final rename. Ordinary exceptions remove staging, leave no partial destination, and permit retry. Existing destinations are rejected. Use one writer per destination. Process termination may leave a temporary staging directory that needs manual removal; power-loss durability is not guaranteed. These APIs assume trusted local inputs and are not an isolation boundary against concurrent hostile filesystem changes.

## Export interfaces

Use `kestrel report` for a CLI export. Use `--private --notes` or the Python `notes` argument to attach annotations. Use `write_research_export()` in Python to preserve selected artifact bytes. The private and aggregate JSON projections are versioned as `kestrel.research_record/v1` and `kestrel.research_publication/v1`, respectively.

## ASTRA publication supplement

Add `--astra` to an aggregate `kestrel report` export, or pass `astra=True` to
`write_research_export()`. Kestrel writes an ASTRA 0.1.0 declaration next to the
native files and records its SHA-256 in `manifest.json`. ASTRA, MySTRA, and
Lightcone CLI are optional tools. Report generation uses the installed Kestrel
and its existing dependencies.

```sh
kestrel report --astra --out "$SUPPLEMENT" "$SESSION"
```

The declaration indexes `publication.json`, `summary.csv`, and `methods.md` as
inputs to a publication supplement. Each describes the selected saved sessions.
The export generates no ASTRA recipes, result provenance, decisions, or
scientific claims. Keep human-authored rationale and alternatives in the
author's ASTRA analysis, with their own evidence. Preserve detailed
observations and audit receipts in the native research record. This flag is
available for aggregate reporting only.

After reviewing the aggregate for sensitive fingerprints or measurements,
track the files in the supplement's own local Git repository. ASTRA validates
from the root of a repository. For an existing analysis, review and declare the
supplement as a sub-analysis at a suitable path, keeping the input files beside
its declaration.

```sh
git -C "$SUPPLEMENT" init
git -C "$SUPPLEMENT" add -- astra.yaml publication.json summary.csv methods.md manifest.json
git -C "$SUPPLEMENT" commit -m "Record reviewed research supplement"
uvx --with astra-spec==0.1.0 --from astra-tools==0.3.0 \
  astra validate --offline "$SUPPLEMENT"
```

In a [MySTRA 0.1.0 report](https://github.com/astra-project/MySTRA/tree/v0.1.0)
rooted at the supplement, use the inputs by address.

```markdown
:::{astra} inputs.publication
:::
```

The ASTRA validator checks the declaration and its references. Compare the
exported bytes with the native manifest for integrity. Retain the separately
recorded evidence and check results for protocol and scientific review.

## Retaining and sharing trace text

[Select roles and preview the scope](../../docs/usage.md#retain-selected-pi-message-text) before exporting. The separate `kestrel.research_trace/v1` file, `trace.json`, uses the same source format, session ID and complete-prefix digest as the private report. Each event has the source line and SHA-256 and joins `research.json` by `observation_ref`. Use the private record for parent links, timestamps, failure flags, usage and audits. `text_blocks` and `tool_calls` preserve native content indexes; `null` means no supported block was recorded for that field. Unselected roles do not get trace events. Text is recorded content, not verified fact or an inferred correction. The export is a partial research record, not a complete notebook or a record of work outside the saved session.

The single explicit input must have a Pi v3 header whose `cwd` equals the canonical project directory. A native fork with `parentSession` is rejected for text retention because its copied history may have come from a different project. Branches within one file keep their native parent links. Pi's header is a scope check, not proof of data origin: resumed agents, tool calls, or messages can refer to other projects. Do not opt in an unreviewed source or a session used across project boundaries.

### Schedule local snapshots

Use a trusted external scheduler such as `launchd`, cron, or a systemd timer to run the following one-shot command. Use absolute paths for Kestrel and all inputs in the job. Create the archive in controlled storage with `mkdir -m 700 "$PRIVATE_ARCHIVE"` and copy `SESSION_ID` from the preview. Adding a project, changing roles, or switching to a new session requires editing the job explicitly. Kestrel neither discovers additional files for this command nor installs a job. Disable the scheduler entry to pause or stop collection. Stopping the job does not delete prior snapshots.

```sh
kestrel report --private --trace-project "$PROJECT" --trace-role user \
  --archive "$PRIVATE_ARCHIVE" --trace-session-id "$SESSION_ID" "$SESSION"
```

Run one writer per archive. A new complete prefix produces a new immutable snapshot; an exact copy of a file or a repeated run with the same selection and coverage returns `unchanged` after checking the exported file hashes. Append `--preview` to see whether a snapshot already exists without writing it. The command emits scope and status as JSON on success and exits nonzero on failure; keep any scheduler logs private because they can include paths and identifiers. A partial final line is not retained; after it completes the next run can export it. A malformed complete line fails the run without replacing previous snapshots. The job rereads at most 8 MiB per run and publishes full snapshots rather than deltas. Keep at most 32 snapshots per archive and rotate or move reviewed revisions before the next export. When comparing snapshots, count a repeated `observation_ref` and record SHA-256 only once; a different checksum on the same reference means conflicting source versions, not an independent observation. Filesystem hashes detect byte changes, not the identity or intent of the writer.

Keep the scheduled command, executable, and archive outside the writable project. A protected directory does not isolate an agent running under the same account: use OS isolation that prevents the agent from editing the job or accessing the archive, or run the export manually. Treat the session and all its fields as untrusted data. Use the same isolation for destination configuration and credentials, and do not store approval or credentials in a project manifest.

### Send reviewed records to an approved HTTPS destination

Kestrel never sends reports. To retain a remote copy, make a separate handoff directory under a trusted account, remove restricted material from the copy, and inspect the exact files you intend to send. Review paths, tool labels, findings, identifiers and free text; exclusions by role do not scrub passwords pasted into a message. An external scanner such as [Gitleaks](https://github.com/gitleaks/gitleaks) can flag known credential patterns (`gitleaks stdin --redact=100 < "$REPORT_FILE"`). Do not send on a finding, scan error, or unresolved review concern. A clean scan does not establish that text or research data is safe to share. Do not edit the original checksummed snapshot or reuse its manifest for redacted bytes. If sharing both projections, keep the cross-file references consistent.

For a receiver that supports authenticated HTTPS `PUT` by content hash, set `ARCHIVE_HTTPS` to its approved base URL, without a trailing slash. Set `REPORT_FILE` to a frozen, redacted JSON file in the protected handoff directory, and `APPROVED_SHA256` to its independently reviewed SHA-256. Set `AUTH_HEADER_FILE` to a protected file outside the project containing the receiver's authorization header. Do not put credentials in the URL or use shell tracing. Run this separately for each approved file:

```sh
(
  set -eu
  actual=$(openssl dgst -sha256 -r < "$REPORT_FILE")
  test "${actual%% *}" = "$APPROVED_SHA256"
  status=$(curl --disable --silent --show-error --fail --proto '=https' \
    --noproxy '*' --max-time 30 --request PUT \
    --header "@$AUTH_HEADER_FILE" --header 'Content-Type: application/json' \
    --data-binary "@$REPORT_FILE" --output /dev/null --write-out '%{http_code}' \
    "$ARCHIVE_HTTPS/records/$APPROVED_SHA256")
  case "$status" in 200|201|204) ;; *) exit 1 ;; esac
)
```

This command does not follow redirects or read `.curlrc`. Keep the approved file unchanged through the upload. The receiver must authenticate callers, verify the body hash, make repeated writes to the same record idempotent, and define what success means for storage and retention. On failure, review authorization and retry the same approved bytes after resolving the failure. Kestrel does not manage delivery receipts or retries. Retaining a trace does not authorize training, employment monitoring, cross-organization sharing, or publication; record applicable policy references as caller-owned notes and verify permissions, agreements and provider terms before reuse.

### Format and next scope

[OpenTelemetry GenAI conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/) and [OpenInference](https://openinf.dev/spec/semantic_conventions.html) describe operation spans and message attributes. [Harbor ATIF](https://docs.harborframework.com/agents/atif) describes agent trajectories as steps and observations. These are useful downstream mappings, but replacing the saved-session projection with spans or steps would require separate rules for native branches, record hashes and versioned scientific findings. The initial format stays with JSON and the existing observation references, with no SDK or collector dependency. Add another content adapter when its native format and project-scope checks are testable. Unattended remote transmission needs an isolated approval mechanism and a receiver-specific disclosure policy; scheduling local snapshots does not authorize it.
