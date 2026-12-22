# Compare several models with a reference

`kestrel compare-models` reports each arm's excess over one reference arm, an interval from redrawing whole cases, and a verdict against a non-inferiority margin. Rendering needs `fhkestrel[reports]`.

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
- `strict` counts reworded values as different. `meaning` needs a judge, and is absent when none ran.
- Costs are what the answers cost when first paid. They include provider prompt-cache discounts, so they can be lower than list price.
- The file has no breakdown by label, so the report has no breakdown figure.
