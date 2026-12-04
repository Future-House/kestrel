---
name: scientific-assurance
description: Select bounded scientific obligations, prepare local evidence, and interpret Kestrel findings without treating audit passes as scientific correctness.
---

# Scientific assurance

Start with the claim or decision that could be wrong. Identify the scientific design, intended population or species, construct, and consequences of error. Select obligations that could expose that error; leave exploration open. Reporting standards apply only to the study designs they address.

## Select checks and prepare evidence

Use `kestrel.verification.protocols` to obtain optional evidence, computational-reporting, or evaluation requirements. Compose requirements into a project protocol and select subject kinds explicitly. A protocol lists selected checks, not a complete certification scheme.

- For quotations, supply `citation` JSON with `quote` and a UTF-8 `source`. Verify source identity separately. A literal match does not establish claim support.
- For version identity, supply `identity` as an `EvidenceRef` and captured `artifact` bytes. The reference URI is descriptive; the verifier does not fetch it.
- For exact point measurements, supply an existing `EvaluationEvidence` as `measurement`, a `ReportedMeasurement` as `reported`, and the underlying `artifact`. Retain construct, measurement ID, outcome reference, numeric value, and unit. Do not use this check for rounded values, conversions, or contrasts.
- For evaluation controls, justify directional and neutral responses before inspecting results. Supply `control_plan` and existing `VariantDetection` records as `control_results`; keep failed and missing runs. Preserve the external plan commitment when prespecification matters. Use the existing evaluation tooling to execute controls rather than building another runner.

## Escalate judgments the checks cannot establish

For DTO-style extraction, resolve gene and trait identifiers, source version, tested species, tissue, intervention or observational context, and relationship direction. Compare the claim against the experiment, not just the abstract. Ask whether the evidence supports association, intervention-specific causation, or neither. Retain contradictory findings and name coverage limits. The bundled species example checks supplied annotations, not the underlying biology.

For evaluations, state what the score means and what decisions it can support. Obtain independently reviewed reference examples where feasible. Include known defects, valid examples, and scientifically neutral transformations. Measure false acceptance and false rejection on those references with uncertainty and missingness; do not interpret a few synthetic controls as a population error rate. Under incomplete ground truth, report the observable disagreement or defect sensitivity rather than labeling unknown examples correct.

For statistical claims, identify the sampling unit, dependence, confounders, missingness, assumptions, uncertainty method, multiplicity, and whether analysis was exploratory or confirmatory. Use a suitable scientific library with the justified design. Escalate disputed assumptions and causal interpretation to a qualified reviewer; the bundled protocols do not assess them.

## Interpret findings and correct deficiencies

A `passed` finding establishes only its named check. A `failed` finding establishes a violation of that check, not necessarily a false scientific claim. `unverified` means evidence is missing or insufficient; `pending` means an assessment awaits completion. `not_applicable` is a scope decision, not an exemption from the scientific obligation. `requires_review` leaves a scientific judgment unresolved. `error` means evidence access, execution, or assessment failed.

Fix attribution, evidence, methods, or reporting as appropriate, retain the earlier evidence in controlled storage, and audit again. Do not delete negative results to obtain a pass. Keep model-assisted concerns distinguishable from established facts and human adjudication. When review remains unresolved, state the exact uncertainty and the evidence or expertise needed next.
