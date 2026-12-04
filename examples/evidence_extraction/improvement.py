"""Demonstrate a prompt-only comparison on synthetic evidence records."""

import json
import re
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

from examples.evidence_extraction import FIXTURE_DIR, evaluate_fixture

from kestrel.integrations.gepa import development_evaluator, optimize_text
from kestrel.models import MetricResult
from kestrel.pipelines.package import export_package, new_pipeline, pin_package, require_valid
from kestrel.pipelines.stage_task import build_stage_task
from kestrel.stages.promote import sha256_file

STAGE = "extract_evidence"
PROMPT = Path("files/stages") / f"{STAGE}.md"
BASELINE = "Quote a relevant sentence.\n"
REPAIR = "Quote the sentence reporting the measurement in mm."
MINIMUMS = dict.fromkeys(("source_id", "trait", "evidence_quote", "record_fields"), 1)
CORRECTIONS = {"evidence_quote": "Quote the complete sentence that reports the measurement."}


def confirmation_fixture(path: Path) -> Path:
    """This public fixture is used only after search; it is not a blind scientific holdout."""
    path.mkdir()
    copyfile(FIXTURE_DIR / "stages.yaml", path / "stages.yaml")
    artifact = json.loads((FIXTURE_DIR / "extraction.artifact.json").read_bytes())
    artifact["case_id"] = "confirmation"
    source = {"source_id": "synthetic-paper-2", "trait": "stem length"}
    quote = "The median stem length was 41 mm."
    artifact["tasks"][0]["split"] = "heldout"
    artifact["tasks"][0]["context"] = {
        **source,
        "passage": f"The plants were watered. {quote} The labels were blue.",
    }
    (path / "extraction.artifact.json").write_text(json.dumps(artifact), encoding="utf-8")
    (path / "reference.json").write_text(
        json.dumps({**source, "evidence_quote": quote}),
        encoding="utf-8",
    )
    return path


def downstream_can_read_measurement(handoff: Path) -> bool:
    record = json.loads(handoff.read_bytes())
    return re.search(r"\b\d+ mm\.$", record["evidence_quote"]) is not None


def run_improvement(out: Path) -> dict:
    out.mkdir(parents=True)
    out = out.resolve()
    baseline = new_pipeline(
        out,
        "baseline",
        title="Synthetic extraction",
        description=("Extract a verbatim measurement sentence with its source identity."),
        stages=[STAGE],
    )
    (baseline / PROMPT).write_text(BASELINE, encoding="utf-8")
    pin_package(baseline)
    baseline_pins = require_valid(baseline).files
    (out / "candidates").mkdir()
    (out / "attempts").mkdir()
    dev_inputs = out / "development-inputs"
    dev_inputs.mkdir()
    for name in ("stages.yaml", "extraction.artifact.json", "reference.json"):
        copyfile(FIXTURE_DIR / name, dev_inputs / name)

    def input_pins(path: Path) -> dict[str, str]:
        return {child.name: sha256_file(child) for child in sorted(path.iterdir())}

    dev_pins = input_pins(dev_inputs)

    def package(prompt: str) -> Path:
        if prompt == BASELINE:
            return baseline
        dest = out / "candidates" / sha256(prompt.encode()).hexdigest()
        if not dest.exists():
            export_package(baseline, dest)
            (dest / PROMPT).write_text(prompt, encoding="utf-8")
            pin_package(dest)
        return dest

    def observe(prompt: str, label: str, fixture: Path) -> dict:
        pkg = package(prompt)
        candidate = build_stage_task(pkg, STAGE)
        directory = out / "attempts" / label
        metric, run, handoff = evaluate_fixture(
            directory,
            "instruction",
            fixture_dir=fixture,
            prompt=candidate.task.prompt,
        )
        failures = metric.evidence.get("failures", [])
        checks = [
            MetricResult(
                metric_id=name,
                metric_version="1",
                dimension=name,
                method="objective",
                status=metric.status,
                value=float(name not in failures) if metric.value is not None else None,
                detail="Exact fixture field check.",
            )
            for name in MINIMUMS
        ]
        (directory / "run.json").write_text(run.model_dump_json(indent=2), encoding="utf-8")
        return {
            "package": str(pkg.relative_to(out)),
            "handoff": str(handoff.relative_to(out)),
            "run": str((directory / "run.json").relative_to(out)),
            "metrics": [m.model_dump(mode="json") for m in [metric, *checks]],
            "usage": run.usage.model_dump(mode="json") if run.usage else None,
        }

    def metrics(row: dict) -> list[MetricResult]:
        return [MetricResult.model_validate(value) for value in row["metrics"]]

    search_rows = []

    def develop(prompt, _case):
        row = observe(prompt, f"search-{len(search_rows):02d}", dev_inputs)
        search_rows.append(row)
        return metrics(row)

    def reflect(feedback: str) -> str:
        # Scripted stand-in tests integration without treating model behavior as evidence.
        assert CORRECTIONS["evidence_quote"] in feedback
        return f"```\n{REPAIR}\n```"

    result = optimize_text(
        BASELINE,
        {"dev": develop},
        minimums=MINIMUMS,
        corrections=CORRECTIONS,
        reflection_lm=reflect,
        max_evaluations=8,
        max_proposals=1,
    )
    (out / "gepa.json").write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    candidate = result.best_candidate
    if not isinstance(candidate, str):
        raise TypeError("expected a single instruction candidate")
    frozen = package(candidate)
    candidate_pins = require_valid(frozen).files

    def compare(prompt, label, fixture):
        row = observe(prompt, label, fixture)
        project = development_evaluator(
            {"case": lambda *_: metrics(row)}, minimums=MINIMUMS, corrections=CORRECTIONS
        )
        reward, info = project(prompt, "case")
        return {**row, "reward": reward, **info}

    development = {
        name: compare(prompt, f"dev-{name}", dev_inputs)
        for name, prompt in (
            ("baseline", BASELINE),
            ("candidate", candidate),
            ("neutral", candidate + "\n"),
        )
    }
    held_back = confirmation_fixture(out / "confirmation-inputs")
    confirmation_pins = input_pins(held_back)
    confirmation = {
        name: compare(prompt, f"confirmation-{name}", held_back)
        for name, prompt in (
            ("baseline", BASELINE),
            ("candidate", candidate),
        )
    }
    confirmation["downstream"] = {
        name: downstream_can_read_measurement(out / confirmation[name]["handoff"])
        for name in ("baseline", "candidate")
    }
    if (
        require_valid(baseline).files != baseline_pins
        or require_valid(frozen).files != candidate_pins
        or input_pins(dev_inputs) != dev_pins
        or input_pins(held_back) != confirmation_pins
    ):
        raise RuntimeError("comparison inputs changed")

    def repaired(rows: dict) -> bool:
        before = [check["passed"] for check in rows["baseline"]["checks"].values()]
        return None not in before and False in before and rows["candidate"]["reward"] == 1

    eligible = (
        all(repaired(rows) for rows in (development, confirmation))
        and development["neutral"]["checks"] == development["candidate"]["checks"]
        and confirmation["downstream"]["candidate"]
    )
    report = {
        "method": "Scripted GEPA reflection on one synthetic development case; a second case "
        "is scored only after the candidate is frozen. Each field must match exactly.",
        "limits": "This public fixture tests software behavior. It provides no independent "
        "scientific evidence, provider cost or token measurements, or sandbox guarantee.",
        "artifacts": {"baseline": baseline_pins[0].sha256, "candidate": candidate_pins[0].sha256},
        "input_pins": {"development": dev_pins, "confirmation": confirmation_pins},
        "minimums": MINIMUMS,
        "development": development,
        "confirmation": confirmation,
        "optimization_evaluations": search_rows,
        "eligible_for_review": eligible,
        "promotion": "not promoted",
    }
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    rows = [
        "| Split | Arm | Source ID | Trait | Quote | Fields | Downstream |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for split in ("development", "confirmation"):
        for arm, row in report[split].items():
            if arm == "downstream":
                continue
            display = {True: "pass", False: "fail", None: "ungraded"}
            checks = [display[row["checks"][key]["passed"]] for key in MINIMUMS]
            downstream = display.get(report[split].get("downstream", {}).get(arm), "—")
            rows.append(f"| {split} | {arm} | {' | '.join(checks)} | {downstream} |")
    table = "\n".join(rows)
    decision = "Eligible for review" if eligible else "Criteria not met"
    (out / "report.md").write_text(
        f"# Synthetic evidence extraction comparison\n\n{report['method']}\n\n"
        f"{table}\n\n{decision}; no promotion. {report['limits']}\n\n"
        "[Per-arm metrics and run records](report.json) · [GEPA history](gepa.json)\n",
        encoding="utf-8",
    )
    return report


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()
    run_improvement(args.out_dir)
    print(args.out_dir / "report.md")


if __name__ == "__main__":
    main()
