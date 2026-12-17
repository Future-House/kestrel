# Inventory split review

The example protocol checks exact membership in `inventory.csv`, exactly-once
assignment across the two cohorts, and three IDs in each cohort. The included
`splits.json` is the clean control.

```sh
kestrel verify audit examples/inventory-review/kestrel.verify.json
```

To review a delivery, run Pi with `kestrel run start` and retain its `run.json`
and `pi.jsonl`. Have the delivery harness pass a copy of the exact bytes it
delivered, stored outside the Pi workspace. In the trace, locate the
`kestrel.audit/v1` entry you intend to designate. Use the entry's Pi `id` and
the zero-based index of its finding.

```sh
kestrel run submit /harness/submission.json --run /harness/run/run.json \
  --artifact splits.json --delivered /harness/delivered/splits.json \
  --check AUDIT_ENTRY_ID --finding 0

kestrel run review /harness/review.html --run /harness/run/run.json \
  --submission /harness/submission.json
```

The harness provides the delivery copy and designates the check. Kestrel
records the delivery fingerprint and binds the receipt to the saved run and
audit record. Keep the harness copies and receipts under operator control.
The report shows the harness receipt alongside the retained Kestrel finding.
Any agent checklist or summary stays in the Pi trajectory.

The submission card compares the delivered split with the split fingerprint
in the audit. The check's scope includes the inventory used in that audit.
If you also need to bind the inventory bytes for protocol compliance, record
a separate receipt for `inventory.csv` against the same finding and repeat
`--submission` when exporting. A delivery mismatch without mutation evidence
leaves the content-changing action unknown.
