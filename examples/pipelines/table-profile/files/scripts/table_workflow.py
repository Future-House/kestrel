"""Run the table example with the Python standard library or as local pipeline stages."""

import argparse
import json
from pathlib import Path

from check_profile import expected_profile

MISSING_COUNT_KEY = "n_missing"


def _sentence(name, count, stats):
    low, high = stats["min"], stats["max"]
    span = f", with a range of {low} to {high}" if low is not None else ""
    noun = "value" if count == 1 else "values"
    return f"{name} has {count} missing {noun}{span}."


def _summary(profile, missing_key):
    return "".join(
        _sentence(name, stats.get(missing_key, 0), stats) + "\n"
        for name, stats in profile["columns"].items()
    )


def matches_summary(profile, summary):
    return summary == _summary(profile, "n_missing")


def profile_table_file(table):
    return json.dumps(expected_profile(table), indent=2) + "\n"


def summarize_profile_file(profile):
    return _summary(json.loads(profile.read_bytes()), MISSING_COUNT_KEY)


def profile_stage(context):
    return {"column_profile.json": profile_table_file(context.inputs["measurements.csv"])}


def summary_stage(context):
    return {"summary.md": summarize_profile_file(context.inputs["column_profile.json"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["profile", "summary", "check-summary"])
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    if args.stage == "check-summary":
        return 0 if matches_summary(
            json.loads(args.source.read_bytes()), args.target.read_text(encoding="utf-8")
        ) else 1
    run = profile_table_file if args.stage == "profile" else summarize_profile_file
    args.target.write_text(run(args.source), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
