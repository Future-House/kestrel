"""Produce a passive revision receipt for the local synthetic review dossier."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from kestrel.models.evidence import EvidenceRef
from kestrel.models.scoped_evidence import (
    ClaimScope,
    ObservationSettings,
    ScopedHandoff,
    ScopedProposal,
    SourceAssertion,
)
from kestrel.verification import Project, Requirement, Status, Subject, audit
from kestrel.verification.builtins import BUILTINS
from kestrel.verification.protocols import evidence_protocol

HERE = Path(__file__).resolve().parent
DIRECTIONS = ("higher", "lower")


def load(name):
    return json.loads((HERE / name).read_text())


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def stage_sources(root, sources):
    """Stage original UTF-8 bytes with the native Kestrel audit contract."""
    subjects = []
    for source_id, source in sources.items():
        text_path = f"{source_id}.txt"
        identity_path = f"{source_id}.identity.json"
        citation_path = f"{source_id}.citation.json"
        data = source["text"].encode("utf-8")
        (root / text_path).write_bytes(data)
        ref = EvidenceRef(uri=text_path, sha256=digest(data))
        (root / identity_path).write_text(ref.model_dump_json())
        write_json(root / citation_path, {"quote": source["text"]})
        subjects.append(
            Subject(
                id=source_id,
                kind="quotation",
                evidence={
                    "artifact": text_path,
                    "identity": identity_path,
                    "citation": citation_path,
                    "source": text_path,
                },
            )
        )
    protocol = evidence_protocol()
    protocol.requirements.append(
        Requirement(
            id="source-identity",
            applies_to="quotation",
            obligation="Captured evidence must match the dossier's pinned source version.",
            verifier="artifact_identity/v1",
        )
    )
    return Project(
        schema_version="kestrel.verification_project/v1",
        objective="Check identity and quotation correspondence for the local review dossier.",
        protocol=protocol,
        subjects=subjects,
    )


def stage_handoff(root, dossier, review, snapshot, claim_id, value):
    """Prepare the approved-input proposal and verification project for one cress handoff."""
    root.mkdir()
    active = {key: dossier["sources"][key] for key in dossier["snapshots"][snapshot]}
    project = stage_sources(root, active)
    claim = review["conclusions"][claim_id]
    scope = ClaimScope(id=claim_id, context=claim["context"], outcome=claim["outcome"])
    artifact = "proposal.json"
    project.outputs = [artifact]
    project.scoped_handoff = ScopedHandoff(
        artifact=artifact, claim=scope,
        settings=ObservationSettings(
            system="NCBITaxon:33125", perturbation="blue shade", control="clear covers",
        ),
        evidence=[
            SourceAssertion(
                id=key,
                source=EvidenceRef(uri=f"{key}.txt", sha256=digest(item["text"].encode())),
                context=review["observations"][key]["context"],
                outcome=review["observations"][key]["outcome"],
                value=review["observations"][key]["direction"],
                group=review["observations"][key]["group"],
                quote=item["text"], start=0, attributed_to=review["reviewer"],
            )
            for key, item in active.items()
        ],
    )
    project.subjects.append(Subject(
        id=claim_id, kind="proposal", evidence={"proposal": artifact},
    ))
    project.protocol.requirements.append(Requirement(
        id="proposal-structure", applies_to="proposal", verifier="scoped_proposal/v1",
        obligation="The handoff must contain a typed scoped proposal.",
    ))
    (root / artifact).write_text(ScopedProposal(claim=scope, value=value).model_dump_json())
    project_path = root / "kestrel.verify.json"
    project_path.write_text(project.model_dump_json(indent=2))
    return project_path


def verified_sources(project, root):
    report = audit(project, root, BUILTINS)
    failures = [
        f"{f.subject_id}/{f.requirement.id}={f.status}"
        for f in report.findings
        if f.status != Status.PASSED
    ]
    if failures:
        raise ValueError("Source audit failed: " + ", ".join(failures))
    versions = {
        f.subject_id: "sha256:" + f.evidence["artifact"].sha256
        for f in report.findings
        if f.requirement.id == "source-identity"
    }
    return report.model_dump(mode="json", exclude={"elapsed_seconds"}), versions


def native_groups(active, observations, claim):
    groups = defaultdict(lambda: defaultdict(list))
    for source_id in active:
        item = observations[source_id]
        if (item["outcome"], item["context"]) == (claim["outcome"], claim["context"]):
            groups[item["direction"]][item["group"]].append(source_id)
    return {
        direction: {group: sorted(ids) for group, ids in lines.items()}
        for direction, lines in groups.items()
    }


def assess(groups, excluded, versions):
    applicable = sorted(
        {source_id for lines in groups.values() for ids in lines.values() for source_id in ids}
    )
    if not groups:
        direction, reason = "undetermined", "No directly applicable evidence in the dossier."
    elif len(groups) > 1:
        direction, reason = "undetermined", "Applicable reports give conflicting directions."
    else:
        direction = next(iter(groups))
        reason = "Applicable source groups report a single direction."
    return {
        "direction": direction,
        "reason": reason,
        "applicable_versions": {source_id: versions[source_id] for source_id in applicable},
        "out_of_scope_versions": {source_id: versions[source_id] for source_id in excluded},
        "source_groups_by_direction": groups,
        "group_count": len({group for lines in groups.values() for group in lines}),
    }


def make_receipt(dossier, review, *, use_magpie=False, audit_dir=None, timings=None):
    started = perf_counter()
    encoding_seconds = 0.0
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = stage_sources(root, dossier["sources"])
        report, versions = verified_sources(project, root)
        if audit_dir is not None:
            audit_dir.mkdir(parents=True, exist_ok=False)
            for path in root.iterdir():
                (audit_dir / path.name).write_bytes(path.read_bytes())
            (audit_dir / "project.json").write_text(project.model_dump_json(indent=2) + "\n")

    audit_finished = perf_counter()
    observations = review["observations"]
    conclusions = review["conclusions"]
    if use_magpie:
        from magpie_review import compare, compile_model, typed_groups

    snapshots = {}
    revisions = []
    previous_name = previous_model = None
    for name, active in dossier["snapshots"].items():
        if len(set(active)) != len(active):
            raise ValueError(f"Repeated evidence ID in snapshot {name}")
        if len({dossier["sources"][key]["publication"] for key in active}) != len(active):
            raise ValueError(f"Multiple active versions of a publication in snapshot {name}")
        for key in active:
            if key not in observations or observations[key]["direction"] not in DIRECTIONS:
                raise ValueError(f"Missing or unsupported reviewer interpretation for {key}")
        current_model = None
        if use_magpie:
            encoding_started = perf_counter()
            current_model = compile_model(active, dossier, review, versions)
            encoding_seconds += perf_counter() - encoding_started
        assessments = {}
        for key, claim in conclusions.items():
            excluded = [
                source_id
                for source_id in active
                if observations[source_id]["outcome"] == claim["outcome"]
                and observations[source_id]["context"] != claim["context"]
            ]
            groups = (
                typed_groups(current_model, claim)
                if use_magpie
                else native_groups(active, observations, claim)
            )
            assessments[key] = assess(groups, excluded, versions)
        snapshots[name] = {
            "active_versions": {key: versions[key] for key in active},
            "assessments": assessments,
        }
        if previous_name is not None:
            before = snapshots[previous_name]["assessments"]
            old_versions = snapshots[previous_name]["active_versions"]
            new_versions = snapshots[name]["active_versions"]
            changed = [
                key
                for key in conclusions
                if before[key]["direction"] != assessments[key]["direction"]
            ]
            revision = {
                "before": previous_name,
                "after": name,
                "added_source_versions": {
                    key: sha for key, sha in new_versions.items() if key not in old_versions
                },
                "removed_source_versions": {
                    key: sha for key, sha in old_versions.items() if key not in new_versions
                },
                "changed_conclusions": changed,
                "unchanged_assessments": [key for key in conclusions if key not in changed],
            }
            if use_magpie:
                revision["magpie_dependency_analysis"] = compare(previous_model, current_model)
            revisions.append(revision)
        previous_name, previous_model = name, current_model

    if timings is not None:
        timings.update(
            staging_and_audit_seconds=audit_finished - started,
            magpie_encoding_seconds=encoding_seconds if use_magpie else None,
            review_and_reasoning_seconds=perf_counter() - audit_finished - encoding_seconds,
        )
    return {
        "schema_version": "kestrel.cress_revision_receipt/v1",
        "dossier_id": dossier["id"],
        "method": "magpie_typed_evidence" if use_magpie else "native_rules",
        "recorded_sources": {
            key: {**source, "sha256": versions[key]} for key, source in dossier["sources"].items()
        },
        "reviewer_interpretations": review,
        "kestrel_audit": report,
        "snapshots": snapshots,
        "revisions": revisions,
        "limitations": [
            "Synthetic source facts and supplied reviewer annotations delimit the assessment.",
            "Byte identity and quotation checks establish correspondence to the dossier.",
            "The criteria assess reported directions. Effect size, study quality, "
            "causation and field transfer require separate evidence.",
            "A scoped direction can stay the same while its source set changes.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--magpie", action="store_true", help="Use an installed Magpie checkout.")
    parser.add_argument(
        "--audit-dir", type=Path, help="Export an audit project to a new directory."
    )
    parser.add_argument("--timing-file", type=Path, help="Write separate runtime measurements.")
    parser.add_argument("--stage-handoff", type=Path, help="Prepare a new handoff workspace.")
    parser.add_argument("--snapshot", default="original")
    parser.add_argument("--claim", default="tray_leaves")
    parser.add_argument("--value", default="higher", choices=DIRECTIONS)
    args = parser.parse_args()
    if args.stage_handoff is not None:
        print(stage_handoff(
            args.stage_handoff, load("dossier.json"), load("review.json"),
            args.snapshot, args.claim, args.value,
        ))
        return
    timings = {}
    result = make_receipt(
        load("dossier.json"),
        load("review.json"),
        use_magpie=args.magpie,
        audit_dir=args.audit_dir,
        timings=timings,
    )
    if args.timing_file:
        write_json(args.timing_file, timings)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
