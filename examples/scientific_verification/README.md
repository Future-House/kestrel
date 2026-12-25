# Scientific verification examples

These examples exercise artifact checks on fictional records. A pass applies to the declared requirement and captured files; it does not establish scientific correctness.

## Run the examples

From the repository root, run the built-in evaluation checks:

```sh
kestrel audit examples/scientific_verification/evaluation.json --json
```

Both findings should be `passed`: the supplied split IDs do not overlap exactly, and the supplied effect sizes meet the expectations for the two synthetic controls. The audit does not run the experiment or detect leakage through aliases.

Run the species-scope example with explicitly trusted project code:

```sh
PYTHONPATH=examples/scientific_verification kestrel audit \
  examples/scientific_verification/species_scope.json --registry project_verifiers:REGISTRY --json
```

Both findings should be `passed`. In a writable copy, change the taxonomy ID in `claim.json` to `NCBITaxon:9606` to fail the species check, change the annotation's `scope` to `ambiguous` to require review, or remove the annotation to leave species scope `unverified`. Restore the files between checks. Changing only the relationship to a causal claim can still pass: the examples check literal quotation and declared species scope, not causal support.

## Choose a protocol and supply evidence

`kestrel.verification.protocols` exports `evidence_protocol()`, `computational_protocol()`, and `evaluation_protocol()`. Each returns a fresh `Protocol`; use `applies_to=` to select the subject kind. Compose requirements in a `Protocol` and store it in the `Project` manifest to retain its version and audit digest.

| Verifier | Evidence roles | What a pass establishes |
| --- | --- | --- |
| `exact_quote/v1` | `citation`, `source` | The quotation occurs literally in captured UTF-8 source text. The check does not identify the source or test entailment. |
| `split_disjoint/v1` | `splits` | The supplied development and confirmation IDs have no exact overlap. The check does not detect aliases or near duplicates. |
| `artifact_identity/v1` | `identity`, `artifact` | Captured artifact bytes match the declared SHA-256. The check does not establish authenticity. |
| `measurement_correspondence/v1` | `measurement`, `reported`, `artifact` | The reported value, unit label, and supplied outcome digest correspond to the assessed measurement. The check does not recompute the measurement. |
| `control_responses/v1` | `control_plan`, `control_results` | The supplied directional and neutral effects meet the declared threshold. The check does not validate the controls or recompute effects. |

`identity` uses `EvidenceRef` fields `uri` and `sha256`, with the digest prefixed by `sha256:`. The URI is not resolved; provide the artifact separately under the `artifact` role.

`measurement` uses `kestrel.models.evidence.EvaluationEvidence`. `reported` uses `kestrel.verification.scientific.ReportedMeasurement` with `construct_id`, `measurement_id`, `value`, `unit`, and `outcome` (`EvidenceRef`). The verifier compares values and unit labels exactly, without rounding, conversion, or tolerance, and checks the captured `artifact` against `measurement.subject.outcome.sha256`. An unassessed measurement is `unverified`; a subject-reference contrast is `not_applicable`.

`control_plan` uses `ControlPlan`: `construct_id`, `rationale`, a positive finite `threshold`, and controls with unique `variant_id` values and `direction` of `degrade`, `improve`, or `none`. Include at least one directional and one neutral control. `control_results` is a JSON list of `VariantDetection` records. Degradation requires `effect <= -threshold`, improvement requires `effect >= threshold`, and neutrality requires `abs(effect) < threshold`. Known execution errors take precedence over failed responses, followed by missing data (`unverified`) or a directional control declared irrelevant (`requires_review`). Unplanned results are not assessed.

## Load a trusted verifier

`--registry MODULE:ATTRIBUTE` imports Python code with your privileges. Use only reviewed code on the Python search path. The registry maps new IDs to `Verifier` instances and cannot replace built-in IDs. A manifest or artifact cannot select modules to load.

```python
from kestrel.verification import audit
from kestrel.verification.builtins import project_registry

registry = project_registry("project_verifiers:REGISTRY")
# report = audit(project, root, registry)
```

Use `kestrel audit --changed PATH` to check subjects that name the project-relative path. Exit status `0` means an audit ran, even when findings fail; `2` means it could not run. Read the finding statuses before accepting the result.


## Sequence handoff

The streaming example checks the preservation step in protein-variant modeling
work such as [Soojung Yang’s FutureHouse fellowship](https://www.futurehouse.org/fellows/soojung-yang).
It is designed around published GFP fluorescence records packaged for local
supervised analysis.

Declare the built-in `fluorescence_sft_handoff/v1` in your project. Assign `reference` to a CSV
with columns `variant_id`, `sequence`, and `fluorescence_score` in that
order, and `delivered` to a JSONL export in lexicographic ID order. The export
has one JSON object per variant with `variant_id` and a `messages` array.
The user message contains the fixture question and full sequence, and the
assistant message contains the original score string. The exact prompt text
is in [the verifier](../../src/kestrel/verification/sequence_handoff.py).
