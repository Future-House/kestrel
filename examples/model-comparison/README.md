# Compare several models with a reference

`kestrel compare-models` reports how much each arm adds to one reference arm's own value, an interval from redrawing whole cases, and a verdict against a non-inferiority margin. Rendering needs `fhkestrel[reports]`.

[`synthetic.json`](synthetic.json) shows the input format, `kestrel.model_comparison/v1`. All of its numbers are invented. It includes an arm with an unknown cost and an arm that lacks a case. Run this from the checkout root:

```sh
kestrel compare-models --input examples/model-comparison/synthetic.json --out path/to/new_dir
```

## Read a seqforge comparison

[`seqforge_compare.py`](seqforge_compare.py) reads the JSON that `seqforge study compare` writes. It does not need seqforge to be installed.

```sh
PYTHONPATH=examples/model-comparison kestrel compare-models \
  --input path/to/compare.json --importer seqforge_compare:read --out path/to/new_dir
```

`--importer MODULE:ATTRIBUTE` runs Python code with your privileges, so name only code you trust. The attribute must accept the file's bytes and return a `kestrel.reports.model_comparison.ModelComparison`.

The importer passes on seqforge's own means, intervals and `non_inferior` flags. Kestrel recomputes them from the per-study values and stops without writing a report if any differ.

- One case is one study. The studies are those that every replicate of the reference ended.
- Strict disagreement (`strict`) counts reworded values as different. Semantic disagreement (`meaning`) needs a judge, and is absent when none ran.
- Arms are labelled with the writer model's full name. Published parameter counts come from the `SIZES` table in the importer.
- Costs are what the answers cost when first paid. They include provider prompt-cache discounts, so they can be lower than list price.
- The file has no breakdown by label, so the report has no breakdown figure.

## Watch the seqforge passes first

[`seqforge-watch.json`](seqforge-watch.json) is a template for `kestrel watch-tasks`. Replace its cases, models, folders and versions, and set `registration.sha256` to the digest of your registration file. Start the watch before the first pass, because only then can it record that the registration came before every outcome.

```sh
PYTHONPATH=examples/model-comparison kestrel watch-tasks path/to/plan.json \
  --out path/to/watch_dir --importer seqforge_compare:read
```

The watch does not run `seqforge study compare`, because its judge costs money. Run that yourself and write its output to the plan's `comparison` path. The watch then writes the report to `comparison/` in its own directory.
