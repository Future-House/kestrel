# Selected scientific assurance checks

These examples demonstrate artifact-audit contracts on fictional research records. They do not measure scientific verification accuracy or validate a real DTO relationship. The source and reference expectations are defined by the fixtures, not independently established ground truth.

## Run the examples

From the repository root, run the built-in evaluation checks:

```bash
kestrel verify audit examples/scientific_verification/evaluation.json --json
```

Both findings should be `passed`. This establishes exact split-ID disjointness and the declared effect-size responses for two synthetic controls. It does not establish reference independence, intervention activation, statistical power, construct validity, or absence of leakage through aliases. The four paired tasks are fixture metadata; no experiments are executed by this audit.

Run the DTO-style example with explicitly trusted project code:

```bash
PYTHONPATH=examples/scientific_verification python -m kestrel.verification.project_cli \
  examples/scientific_verification/dto.json --registry project_verifiers:REGISTRY
```

Both findings should be `passed`. The quotation is literal and the claim's declared mouse taxonomy ID occurs in the supplied source annotation. Changing `claim.json` to `NCBITaxon:9606` should fail the species check. Changing the annotation's `scope` to `ambiguous` should require review. Removing the annotation should leave the species check `unverified`. Restore the files after experimentation.

Changing only the claim's relationship to a causal relationship still passes these selected checks. This is a deliberate limitation: neither verifier establishes entailment or causal support. A domain reviewer must inspect gene and trait identities, biological context, causal interpretation, contradictions, and search coverage. The skill at `src/kestrel/skills/scientific_assurance/SKILL.md` guides that selection without fixing a research workflow.

## Protocol selection and evidence formats

`kestrel.verification.protocols` exports `evidence_protocol()`, `computational_protocol()`, and `evaluation_protocol()`. Each returns a fresh `Protocol`; `applies_to=` selects its subject kind. Projects can compose the returned requirements using the existing `Protocol` and `Project` models. Store the resulting protocol in the project manifest so its version and audit digest remain explicit. These are narrow families, not claims of conformance to a reporting standard. Statistical research currently requires project-specific requirements and qualified review.

| Verifier | Required evidence roles | What a pass establishes | Failure and remaining uncertainty |
| --- | --- | --- | --- |
| `exact_quote/v1` | `citation`, `source` | The supplied quotation occurs literally in captured UTF-8 source text. | A failure means literal correspondence is absent; source identity, context, and entailment remain open. |
| `split_disjoint/v1` | `splits` | Supplied development and confirmation IDs have no exact overlap. | A failure identifies overlapping IDs; aliases, near duplicates, exposure, and custody remain open. |
| `artifact_identity/v1` | `identity`, `artifact` | Captured artifact bytes match the declared SHA-256. | A failure identifies different bytes, not which version is scientifically appropriate. Authenticity and reproducibility remain open. |
| `measurement_correspondence/v1` | `measurement`, `reported`, `artifact` | Exact reported fields match an assessed point measurement and its captured outcome digest. | A failure identifies a field or digest mismatch; correctness of the measurement, dimensional validity, and uncertainty remain open. |
| `control_responses/v1` | `control_plan`, `control_results` | All planned directional and neutral responses meet a declared effect-size threshold. | A failure identifies a missed response, false alarm, inconsistent declared outcome, or plan/result mismatch. It does not locate the causal defect or validate the construct. |

`identity` uses the existing `EvidenceRef` fields `uri` and `sha256`, with the digest prefixed by `sha256:`. The URI is never resolved or executed. Capture the artifact separately under the `artifact` role. A reference to an existing resource does not grant access or prove source existence at that URI.

`measurement` uses `kestrel.models.evidence.EvaluationEvidence`. `reported` uses `kestrel.verification.scientific.ReportedMeasurement` with `construct_id`, `measurement_id`, `value`, `unit`, and `outcome` (`EvidenceRef`). The verifier compares numeric values exactly, without tolerance, rounding, or conversion, and compares unit labels exactly. It hashes `artifact` against `measurement.subject.outcome.sha256`. An unassessed measurement is `unverified`; subject-reference contrasts are `not_applicable`. Existing evidence policies for contrasts remain separate. This check does not recompute a measurement from raw data.

`control_plan` uses `ControlPlan`: `construct_id`, `rationale`, a positive finite `threshold`, and `controls` containing unique `variant_id` and `direction` (`degrade`, `improve`, or `none`). At least one directional and one neutral control are required. `control_results` is a JSON list of existing `VariantDetection` records from Kestrel's evaluation tooling. The verifier reuses `variants.detection.classify`, rather than duplicating permutation tests, bootstrap statistics, mutation execution, or metric aggregation. Degradation requires `effect <= -threshold`; improvement requires `effect >= threshold`; neutrality requires `abs(effect) < threshold`. Equality at the neutral boundary is a false alarm. The effect is supplied evidence, not recomputed from task grades.

A missing planned control or paired data is `unverified`; an explicit execution error is `error`; a directional control declared irrelevant requires review. Known execution errors take precedence over response failures, followed by incomplete evidence and relevance review. The complete captured results remain hash-linked for inspection. Unplanned results are not assessed by this requirement. The threshold and rationale require scientific justification; their presence does not prove prespecification or appropriateness. A neutral transformation need not be scientifically neutral in every domain.

All verifiers use the common `audit()` evidence capture, project-relative path restrictions, byte limits, findings, and protocol digest. Missing files or roles are `unverified`; inaccessible or malformed evidence is `error`. The existing model-assisted guard prevents model opinions from asserting deterministic pass or fail. The status set also retains `pending`, `not_applicable`, and `requires_review`; none should be collapsed into a pass.

## Trusted extensions

The Python interface accepts an explicit registry:

```python
from kestrel.verification import Project, audit
from kestrel.verification.project_cli import project_registry

registry = project_registry("project_verifiers:REGISTRY")
# report = audit(project, root, registry)
```

The module CLI uses the same loader and emits the existing `Audit` JSON. Its `--changed` option selects subjects naming the project-relative path. Exit status 0 means the audit ran, even when findings fail; exit status 2 means it could not run. Consumers must inspect individual finding statuses rather than use process success as scientific acceptance.

`--registry MODULE:ATTRIBUTE` explicitly authorizes a normal Python import with the caller's privileges. Only use reviewed project code on the Python search path. It is not a sandbox. Manifests and scientific artifacts cannot select imports; artifact paths and URIs are never used as module names. Extensions map new IDs to existing `Verifier` instances and cannot replace built-in IDs through this loader. The supplied species verifier is project code, not a DTO dependency of the general core.

The module driver avoids changes to shared CLI registration. Integration can expose the same explicit registry argument through `verify audit`; acceptance should exercise a trusted registry through that command and confirm that a manifest cannot request an import. Root usage and architecture documentation should link this surface when that shared change lands. No shared model or persistence changes are requested. The work depends on coordination commit `2fd258d` until that commit lands in the base branch.

## Scientific interpretation and validation

Procedural integrity, evidential validity, empirical correctness, reproducibility, scientific competence, and uncertainty are distinct. A faithfully reported number can measure the wrong construct. An unchanged artifact can reproduce a mistaken result. A quoted paper can fail to support its attributed claim. These checks provide bounded evidence about selected obligations, not a numerical scientific quality score.

`tests/test_scientific_verifiers.py` and `tests/test_scientific_workflows.py` exercise synthetic successes, defects, missing and malformed evidence, review states, control execution failures, misleading declared successes, neutral reorderings, species mismatch, and recovery through public audit interfaces. These tests establish software semantics. They do not estimate false acceptance or false rejection on authentic research. Independent validation still requires permissioned DTO and evaluation cases, separately adjudicated source and scope annotations, blinded valid and invalid examples, justified control interventions, missingness accounting, and uncertainty over disagreement rates. Live harness loading and external scientific libraries' inferential validity are not established by these artifact audits.

## Methodological references and implementation decisions

The following references motivate boundaries; they are not evaluated baselines, dependencies, or reproduced methods. No upstream source code was copied.

- [Vibe Science's gate engine at `0b9f29a`](https://github.com/th3vib3coder/vibe-science/blob/0b9f29a65578a30ee735e05e6c5bcb26ab693ba8/plugin/lib/gate-engine.js) separates claim gates and source-validity records and checks report/JSON numeric synchronization. Kestrel's measurement check instead uses explicit measurement IDs, outcome digests, and unit labels; it does not adopt the upstream research lifecycle.
- [Veritas's citation verifier at `6059a37`](https://github.com/ChicagoHAI/veritas/blob/6059a376c592c8322bf5d699bc4c1e795230db56/src/veritas/core/citations.py) parses references and compares external bibliographic records. That is source identity verification, not quotation entailment. Source lookup remains a candidate integration rather than another catalog client in this change.
- [Research Hound's claim auditor at `eb4108b`](https://github.com/AlveeeRahman/research-hound/blob/eb4108b2eb3bf3292ba083aedb0fbca5a9727160/scripts/writing/audit_claims.py) audits claim/evidence mappings and citation markers. Mapping completeness and a working citation are separate from scientific support.
- [Audit-Closed AI Scientist's public-log acceptance at `1e844d1`](https://github.com/kadubon/audit-closed-ai-scientist/blob/1e844d1bca18d7bb298aa198e1250bb07bd7ea44/audit_protocol/audit_closed_update.py) and [e-process implementation](https://github.com/kadubon/audit-closed-ai-scientist/blob/1e844d1bca18d7bb298aa198e1250bb07bd7ea44/audit_protocol/e_process.py) address adaptive statistical decisions with explicit protocol assumptions. Merely supplying a local control plan does not reproduce their commitments or sequential error guarantees.
- [EUREKA's citation assessments at `954b386`](https://github.com/droidddddddddddd/EUREKA/blob/954b386cf5f16800c19b6f6761dcff2a05732f4a/citation_assessments.py) distinguish human judgments of source existence and support and bind them to evidence digests. This repository is the EUREKA candidate inspected here; the name alone does not uniquely identify a scientific system. Its assessments are not an independently validated scientific oracle.
- [Cronbach and Meehl, *Construct validity in psychological tests*](https://doi.org/10.1037/h0040957) and [*Measurement in Science*, Stanford Encyclopedia of Philosophy](https://plato.stanford.edu/entries/measurement-science/) motivate keeping numeric correspondence separate from validity of the construct interpretation.
- [*Metamorphic Testing*, ACM Computing Surveys](https://doi.org/10.1145/3143561) motivates testing justified relations under transformations when full ground truth is unavailable. Existing mutation and neutral-control primitives are reused; these fixtures do not establish that every chosen transformation preserves scientific meaning.
- [NIH rigor and reproducibility guidance](https://grants.nih.gov/policy-and-compliance/policy-topics/reproducibility), [OECD Good Laboratory Practice](https://www.oecd.org/en/topics/sub-issues/testing-of-chemicals/good-laboratory-practice-and-compliance-monitoring.html), [PRISMA 2020](https://www.prisma-statement.org/prisma-2020), [STROBE](https://www.strobe-statement.org/), and [ARRIVE](https://arriveguidelines.org/arrive-guidelines) are scope-specific guidance candidates, not implemented compliance checks. STROBE addresses observational-study reporting; PRISMA concerns systematic reviews; ARRIVE concerns animal research. NIH, OECD, ARRIVE, and the BMJ PRISMA article endpoints denied automated access during this review, so their detailed requirements were not independently inspected here.
