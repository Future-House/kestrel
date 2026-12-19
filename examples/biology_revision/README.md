# Offline biology revision review

This example follows a fictional garden-cress study through a correction, unchanged replay, duplicated report, and independent conflicting report. The synthetic source text is CC0-1.0. `dossier.json` records the source text and active versions. `review.json` records the human-supplied contexts, directions, observation groups, and criteria. `freeze.json` is the development key and scoring rule. Keep it out of any reviewer workspace during a blinded study.

Use the Kestrel checkout with its installed dependencies. Run the commands from this example directory. Set `PYTHONPATH=../../src` if Kestrel is being run directly from source.

```sh
shasum -a 256 -c SHA256SUMS
python receipt.py --audit-dir /tmp/cress-audit --timing-file /tmp/native-timing.json > /tmp/native.json
kestrel audit /tmp/cress-audit/project.json --json
python score.py /tmp/native.json
```

`--audit-dir` creates a new directory containing the native verification project and captured evidence. It requires a fresh destination. The receipt records source versions and digests, the Kestrel protocol and findings, the human interpretations, and the scoped assessments. A missing or altered capture blocks the receipt while the audit identifies the failed or unverified obligation. A lack of applicable evidence or reports with conflicting directions yields an undetermined assessment. The duplicate changes attribution but preserves the independent-group count.

If you have access to Magpie, make its checkout and dependencies available to the same Python interpreter. The adapter uses its typed evidence ledger and revision-impact APIs.

```sh
python receipt.py --magpie --timing-file /tmp/magpie-timing.json > /tmp/magpie.json
python score.py /tmp/magpie.json
```

The adapter calls Magpie's typed evidence ledger and revision-impact API. The receipt records the solver's dependency analysis separately from its assessment directions. A dependency flagged by the solver can merit review even when the direction or abstention holds.

## External comparison

Supply the built MySTRA bundle from commit `7f4d2aec9888befb8e56807db59d5ae8147e0164`. Install ASTRA Tools 0.3.0 with ASTRA specification 0.1.0 in a separate environment. The checked-in `astra_review.json` contains the unblinded authored baseline judgments. The scripts preserve those judgments as version-specific ASTRA findings with local artifact references. They do not derive judgments from the score key.

```sh
python astra_fixture.py /tmp/cress-astra /absolute/path/to/mystra.mjs
for state in original corrected no_change duplicate conflict; do
  (cd "/tmp/cress-astra/$state" && astra validate astra.yaml --offline --verify-evidence)
  node mystra_check.mjs "/tmp/cress-astra/$state"
done
python score.py /tmp/cress-astra --astra
```

The public MySTRA directive and transform resolve the referenced findings and evidence into document nodes without downloading a theme. `astra validate` reports local artifact quotes as skipped. The score command independently checks artifact bytes and quotes in this synthetic fixture. A comparison of ASTRA's published-paper evidence tools needs an openly licensed DOI-backed dossier.

## Tested versions

| Component | Version or revision |
| --- | --- |
| clingo for the optional typed engine | 5.8.3 |
| ASTRA specification | 0.1.0, `473b9e97d0ef3d5079f36e39565f7d7a79082787` |
| ASTRA Tools | 0.3.0, `d495b983ea1f2ec7b5265f9c03e2aed1530244ae` |
| MySTRA | `7f4d2aec9888befb8e56807db59d5ae8147e0164`, ASTRA SDK 0.2.0 |
| MyST and Node | 1.15.0 and 26.13.0 |
| Python | 3.12.16 |
| Kestrel runtime libraries | Pydantic 2.14.4, Typer 0.29.1, PyYAML 6.0.5 |
