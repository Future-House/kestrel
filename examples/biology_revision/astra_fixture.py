"""Stage authored ASTRA 0.1.0 reviews as independent local MySTRA projects."""

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from receipt import digest, load, write_json


def stage_input(path, source, content, inputs, outputs):
    filename = f"{source}.txt"
    output = f"captured_{source}"
    (path / filename).write_bytes(content)
    inputs[source] = {"path": filename}
    outputs[output] = {
        "type": "data",
        "format": "txt",
        "inputs": [source],
        "recipe": {"command": f"cp '{{inputs.{source}}}' '{{output}}'"},
    }
    # The recipe is an identity copy. Materialize it locally without an executor.
    result = path / "results" / "baseline" / f"{output}.txt"
    result.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path / filename, result)


def stage(root, dossier, review, authored, plugin):
    root.mkdir(parents=True, exist_ok=False)
    for name, active in dossier["snapshots"].items():
        path = root / name
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        inputs = {}
        outputs = {}
        active_versions = {}

        for source in active:
            content = dossier["sources"][source]["text"].encode()
            stage_input(path, source, content, inputs, outputs)
            active_versions[source] = digest(content)

        inventory = {
            "active_versions": active_versions,
            "source_records": {key: dossier["sources"][key] for key in active},
            "reviewer": review["reviewer"],
            "observations": {key: review["observations"][key] for key in active},
            "criteria": review["criteria"],
            "conclusions": review["conclusions"],
        }
        stage_input(
            path,
            "review_inventory",
            json.dumps(inventory, sort_keys=True).encode(),
            inputs,
            outputs,
        )

        findings = {}
        for claim, (direction, sources, count) in authored[name].items():
            item = review["conclusions"][claim]
            if not sources:
                description = (
                    "The local inventory contains tray studies. Direct field evidence is absent."
                )
                evidence = [{"artifact": "captured_review_inventory#baseline"}]
            else:
                description = (
                    "Reports on this outcome in trays were interpreted using "
                    "the recorded source groups."
                )
                evidence = [
                    {
                        "artifact": f"captured_{key}#baseline",
                        "quote": {"exact": dossier["sources"][key]["text"]},
                    }
                    for key in sources
                ]
                if direction == "undetermined":
                    description += " Independent groups report opposing directions."
            findings[claim] = {
                "claim": f"{item['statement']} Assessment = {direction}.",
                "description": f"{description} Applicable source groups = {count}.",
                "scope": item["context"],
                "evidence": evidence,
            }
        write_json(
            path / "astra.yaml",
            {
                "spec_version": "0.1.0",
                "label": f"Garden-cress evidence review ({name})",
                "inputs": inputs,
                "outputs": outputs,
                "universes": {"baseline": {}},
                "findings": findings,
            },
        )
        blocks = "\n\n".join(f":::{{astra}} findings.{key}\n:::" for key in findings)
        (path / "index.md").write_text(
            "---\nexports:\n  - format: md\n---\n# Garden-cress evidence review\n\n" + blocks + "\n"
        )
        (path / "myst.yml").write_text(
            "version: 1\nproject:\n  plugins: [mystra.mjs]\n  toc:\n    - file: index.md\n"
        )
        shutil.copyfile(plugin, path / "mystra.mjs")
        subprocess.run(
            [
                "git",
                "add",
                "astra.yaml",
                "index.md",
                "myst.yml",
                *(entry["path"] for entry in inputs.values()),
            ],
            cwd=path,
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("plugin", type=Path, help="Pinned MySTRA bundle.")
    args = parser.parse_args()
    stage(
        args.directory,
        load("dossier.json"),
        load("review.json"),
        load("astra_review.json"),
        args.plugin,
    )


if __name__ == "__main__":
    main()
