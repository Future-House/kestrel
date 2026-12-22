# Kestrel agent instructions

Do not use dot separators in user interfaces. This includes middle dots and inline bullet glyphs between fields. Use natural wording, whitespace, separate lines, or table columns.

Use Kestrel’s existing tree dashboard for run reviews and demos. Add missing evidence, interactions, and harness coverage to that dashboard, with regression coverage. Do not create another run-review page to fill a dashboard gap.

## Provenance exports

Keep research observation passive by default. Require explicit opt-in for
advisory feedback and evaluate it separately from recording.

Use the native report and evidence models for observations, limitations, and
scientific annotations. Keep format integrations optional and outside capture
and evaluation. ASTRA supplements index aggregate files as publication inputs.
Preserve the origin of decisions and rationale, and require directly recorded
execution lineage before writing an execution provenance record.

Run focused report and verification tests before the full suite. Validate ASTRA
declarations with the matching upstream validator in a separate environment.
