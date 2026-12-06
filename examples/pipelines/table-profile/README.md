# Table profile and summary

Profile a small measurement table, then summarize the profile in plain language. Use when a scientist wants a checked description of a CSV before analysis.

This directory holds the instructions and files for this pipeline. Run the stages in order. Start each stage in a new context and give it only its instruction files, its input files, and the named outputs of earlier stages it uses. Do not continue the conversation from a previous stage. Paths are relative to this directory.

## Stages

### 1. `profile-table`

Profile each column of the table. A person can check the output with `python files/scripts/check_profile.py files/data/measurements.csv column_profile.json`, which needs only the Python standard library. The portable `profile` command in `files/scripts/table_workflow.py` writes the same JSON format.

- Instructions (send as one message, in this order): `files/stages/profile-table.md`
- Input `measurements.csv`: `files/data/measurements.csv`
- Produces: `column_profile.json`

### 2. `write-summary`

Describe the profile in plain language. Run `python files/scripts/table_workflow.py summary column_profile.json summary.md` to produce the deterministic example output, and repeat with `check-summary` to check it.

- Instructions (send as one message, in this order): `files/stages/write-summary.md`
- Input `column_profile.json`: output of stage `profile-table`
- Produces: `summary.md`

## Supporting files

- `files/scripts/check_profile.py`
- `files/scripts/table_workflow.py`
- `files/scripts/table_verifiers.py`
- `files/checks/kestrel.verify.json`
- `files/checks/review-evidence.json`
- `files/checks/review-rubric.json`

Scripts are copied for reference and optional use. Read one before running it.

## Requirements not bundled

- Environment: Python 3 to run the optional check script

## Kestrel metadata

`kestrel/pipeline.yaml` declares the stages and pins each file's sha256. `kestrel/provenance.json` records the source and the changes made since the copy. Tools other than Kestrel can ignore this directory. This README and `SKILL.md` are generated from `kestrel/pipeline.yaml`; edit the manifest or the files under `files/`, then run `kestrel pipeline pin`.
