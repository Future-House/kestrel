# Expert imports (synthetic suite)

`<case_id>.yaml` files here are read by the `expert-import` baseline. In this synthetic
suite they are **format examples written by Kestrel maintainers**, not expert judgments.

Expert labels for expert-method metrics go in `labels/<case_id>__<baseline>.yaml`:

```yaml
rater: expert:<handle>          # who provided the label
labels:
  construct.expert_validity: 0.75
  eff.researcher_minutes: 42
```

No label files are shipped: metrics that need them report `missing_label`.
