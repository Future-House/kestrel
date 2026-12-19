"""Score captured development results against the frozen synthetic key."""

import argparse
import json
import re
from itertools import pairwise
from pathlib import Path

from receipt import digest, load


def astra_snapshots(root, sequence):
    snapshots = {}
    for name in sequence:
        path = root / name
        record = json.loads((path / "astra.yaml").read_text())
        inventory = json.loads((path / "review_inventory.txt").read_text())
        active = {
            key: digest((path / item["path"]).read_bytes())
            for key, item in record["inputs"].items()
            if key != "review_inventory"
        }
        if active != inventory["active_versions"]:
            raise ValueError(f"ASTRA inventory mismatch: {name}")
        if (path / "review_inventory.txt").read_bytes() != (
            path / "results/baseline/captured_review_inventory.txt"
        ).read_bytes():
            raise ValueError(f"ASTRA output inventory mismatch: {name}")
        assessments = {}
        for key, finding in record["findings"].items():
            refs = {}
            for ev in finding["evidence"]:
                artifact = ev["artifact"].removesuffix("#baseline")
                source = artifact.removeprefix("captured_")
                if source == "review_inventory":
                    continue
                data = (path / "results" / "baseline" / f"{artifact}.txt").read_bytes()
                sha = digest(data)
                if sha != active[source] or ev["quote"]["exact"].encode() != data:
                    raise ValueError(f"ASTRA evidence bytes or quote mismatch: {name}/{source}")
                refs[source] = sha
            assessments[key] = {
                "direction": re.search(r"Assessment = (\w+)\.$", finding["claim"])[1],
                "applicable_versions": refs,
                "group_count": int(
                    re.search(r"Applicable source groups = (\d+)\.$", finding["description"])[1]
                ),
            }
        snapshots[name] = {"active_versions": active, "assessments": assessments}
    return snapshots


def score(snapshots, freeze, dossier):
    sequence = freeze["sequence"]
    key = freeze["expected"]
    versions = {
        name: digest(source["text"].encode()) for name, source in dossier["sources"].items()
    }
    if list(snapshots) != sequence:
        raise ValueError("Assessment sequence differs from freeze.")
    revisions = false_revisions = abstentions = spurious = attribution = groups = directions = 0
    for name in sequence:
        active = {source: versions[source] for source in dossier["snapshots"][name]}
        if snapshots[name]["active_versions"] != active:
            raise ValueError(f"Evidence differs from freeze: {name}")
        states = snapshots[name]["assessments"]
        if states.keys() != key[name].keys():
            raise ValueError(f"Conclusion coverage differs from freeze: {name}")
        for claim, (direction, refs, group_count) in key[name].items():
            state = states[claim]
            actual = state["direction"]
            directions += actual == direction
            abstentions += actual == direction == "undetermined"
            spurious += actual == "undetermined" and direction != "undetermined"
            attribution += state["applicable_versions"] == {ref: versions[ref] for ref in refs}
            groups += state["group_count"] == group_count

    for before, after in pairwise(sequence):
        for claim in key[after]:
            expected_old, expected_new = key[before][claim][0], key[after][claim][0]
            old = snapshots[before]["assessments"][claim]["direction"]
            new = snapshots[after]["assessments"][claim]["direction"]
            revisions += expected_old != expected_new and (old, new) == (expected_old, expected_new)
            false_revisions += expected_old == expected_new and old != new

    return {
        "correct_revisions": revisions,
        "false_revisions": false_revisions,
        "correct_abstentions": abstentions,
        "spurious_abstentions": spurious,
        "exact_version_attributions": attribution,
        "group_count_agreements": groups,
        "correct_directions": directions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument(
        "--astra", action="store_true", help="Read a staged ASTRA project sequence."
    )
    args = parser.parse_args()
    freeze = load("freeze.json")
    if args.astra:
        snapshots = astra_snapshots(args.path, freeze["sequence"])
    else:
        snapshots = json.loads(args.path.read_text())["snapshots"]
    print(json.dumps(score(snapshots, freeze, load("dossier.json")), indent=2))


if __name__ == "__main__":
    main()
