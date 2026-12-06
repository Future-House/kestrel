"""Check a column_profile.json against its CSV. Standard library only.

Usage: python check_profile.py measurements.csv column_profile.json
Exit 0 when the profile matches, 1 when it differs, 2 on a usage error.
"""

import csv
import json
import sys


def profile_table(stream):
    reader = csv.DictReader(stream)
    rows = list(reader)
    fields = list(rows[0]) if rows else []
    columns = {}
    for name in fields:
        values = [r[name] for r in rows if r[name] != ""]
        try:
            numbers = [float(v) for v in values]
        except ValueError:
            numbers = None
        columns[name] = {
            "n_missing": len(rows) - len(values),
            "min": min(numbers) if numbers else None,
            "max": max(numbers) if numbers else None,
        }
    return {"n_rows": len(rows), "columns": columns}


def expected_profile(csv_path):
    with open(csv_path, newline="", encoding="utf-8") as stream:
        return profile_table(stream)


def matches_profile(want, got):
    return got == want and list(got["columns"]) == list(want["columns"])


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    want = expected_profile(argv[1])
    with open(argv[2], encoding="utf-8") as fh:
        got = json.load(fh)
    if not matches_profile(want, got):
        print("profile differs from the table", file=sys.stderr)
        return 1
    print("profile matches the table")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
