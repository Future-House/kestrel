# Scientific provenance exports

Kestrel projects saved observations into linked scientific records and reviewable publication drafts. The Python interface is `kestrel.reports.provenance`; it consumes `ObservedSession` from the existing adapter and uses the existing accounting summary. It does not require runtime monitoring or a formal benchmark.

## Offline demonstration

Run the following from the repository root with Kestrel installed. The example performs the bundled synthetic artifact audit, writes a synthetic Pi-format source record under `.kestrel/`, and exports both projections. The synthetic tool event and usage values demonstrate the format; they are not measurements of an agent or an experiment. The findings come from executing the bundled deterministic verifiers. No provider or model is called.

Each destination must be new. Remove or rename the example's `.kestrel/provenance-demo` directory before repeating it.

```python
import json
from pathlib import Path

from kestrel.integrations.pi_session import read_pi_session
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
        "role": "assistant", "content": "Synthetic audit demonstration.",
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
write_research_export([session], demo / "publication")
write_research_export(
    [session], demo / "private", notes=notes, private=True,
    artifact_root=root, preserve_paths=["source.txt", "citation.json", "splits.json"],
)
retained = json.loads((demo / "private/research.json").read_text())
assert reproduce_research_record(retained) == build_research_record([session], notes=notes)
```

Inspect `.kestrel/provenance-demo/private/research.json` for exact observation references, linked findings, protocol identity and hash, evidence states and hashes, the explicitly attributed annotation, and resource coverage. The preserved files under `private/artifacts/` are the exact assessed versions. `publication/methods.md` is a methods disclosure draft; `publication/summary.csv` is a supplementary table, and `publication/publication.json` contains the per-session accounting summary. `manifest.json` pins the exported file bytes, excluding itself.

The example demonstrates software behavior on synthetic inputs. It does not demonstrate scientific validity, capture completeness, or DTO integration. Private DTO logs and scientific data require separate authorization.

## Scientific records and evidence

`build_research_record(sessions, notes=...)` creates a deterministic, versioned private projection. The three layers remain separate:

1. The original harness session remains the raw source. `read_record_bytes(session, observation_ref(...))` resolves one exact line and verifies its recorded SHA-256. Appending records does not change earlier references. Missing files raise `OSError`; missing or changed lines raise `ValueError`. Source availability is explicitly `not_checked` during projection, and the export never copies the original log.
2. The structured projection retains common observations and their original provenance labels, verification findings, protocol ID/version/hash, evidence paths/states/hashes, and caller-supplied scientific notes. A finding reference names its observation and finding index. Native observation IDs are scoped to their source session; matching bare IDs or timestamps never joins sessions.
3. Derived summaries cite their supporting observation references and the accounting method. `reproduce_research_record(json.loads(...))` rebuilds the projection from retained structured observations and notes, without trusting stored totals or reopening raw logs. This is reconstruction of the projection, not authentication of its contents.

`ResearchNote` supports objectives, hypotheses, designs, outcomes, decisions, negative results, interventions, uncertainties, and protocol deviations. Notes are supplied by the caller; they are never inferred from agent messages. `origin` distinguishes `human_annotation`, `agent_reported`, and `model_assisted`; the last requires a declared `method`. `revises` references an earlier supplied note. `observation_refs` must resolve within the selected sessions. Optional `EvidenceRef` values point to externally retained immutable evidence without fetching it or attesting its contents. An empty evidence list explicitly permits an unsupported annotation; it does not turn it into a verified fact.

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

## Interoperability and integration boundaries

JSON is the inspectable provenance package, CSV is the supplementary table, and Markdown is the reviewable draft. Raw Pi JSONL stays with the harness. This workload needs neither a second SQLite database nor Parquet, a database server, or another trace collector. Artifact identity reuses `Finding.evidence` and `EvidenceRef`; export staging reuses `reports.study`.

The existing [landscape review](../../docs/landscape.md#scientific-verification-design-references) provides the available comparison with Vibe Science, Pi Durable, Chord, OpenTelemetry, W3C PROV, Workflow Run RO-Crate, and experiment-tracking tools. It explicitly leaves Vibe Research Environment at metadata-level review. No new upstream implementation audit or standards-conformance validation is claimed here. PROV and RO-Crate exports remain deferred until a consumer requires their interchange contracts; this package does not claim conformance. OpenTelemetry remains a possible observation input rather than a source of scientific authority, and operational journals remain owned by their harnesses.

The export interface is currently Python-only. Existing trajectory v1 CLI and Python interfaces remain unchanged. The new projections are versioned as `kestrel.research_record/v1` and `kestrel.research_publication/v1`; they do not change common observation or accounting schemas.
