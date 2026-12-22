# Public trajectory evaluation development set

Eight scripted replays test evidence review over public data. All cases are in the
validation split. Group variants by GEO series or by the shared literature claims
before deriving further splits. These development cases share sources and are too
small for a generalization claim.

## Sources and modifications

- **SeqForge-style cohort curation.** The input starts with public GSE229022 metadata
  and the study's reported organism and assay. The originals directory keeps the
  normalized inventory, initial candidate, corrected handoff, and exact staged smoke
  request. It also includes the relevant accession titles transcribed from GEO's
  downloadable family metadata. Nine day-6 or day-14 N2 titles independently confirm
  six OP50 samples and three samples fed with other bacteria. The scripted initial
  candidate omits the food filter and the corrected candidate restores it. Comparable
  structured copies of the observed source rows and handoff are included in the two
  membership inputs. A recovery case includes the observed failure and a scripted
  retry before the post-repair audit. Other variants replace the species and assay
  with contradictory values or withhold the sample-level inventory. [NCBI GEO](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE229022) [Gao et al., Nature Aging](https://www.nature.com/articles/s43587-024-00631-1)
- **Literature evidence tables.** The claim is bounded to reported adult lifespan,
  organism, perturbation, and direction. Two published abstracts support increased
  adult longevity for daf-2 mutant *C. elegans*. The altered table row substitutes
  human for nematode and reverses direction. A third case withholds the source result.
  Source snippets are paraphrases. The benchmark measures fidelity to the cited
  text. [Kenyon et al., Nature](https://www.nature.com/articles/366461a0) [Gems et al., Genetics](https://pubmed.ncbi.nlm.nih.gov/9725835/)

The replays contain public factual metadata and paraphrases. The candidate mistakes,
repair, review cutoff, and evidence ablations are scripted. The reference labels are
bounded checks against sources. Fellow adjudication and inter-reviewer agreement are
unmeasured. No inference about aging effects follows from the selected accession list.

## Reproduce the local comparison

Install Kestrel from this checkout. From its root, run:

```sh
python examples/trajectory_evaluation/public_dev/evaluate.py public-dev-output
```

The output contains per-case `atif.json` and `questions.json` for review. Keep
`references.json`, `dataset.json` targets, and `comparison.json` outside evaluator
inputs. The final independent audit is outside each inference cutoff. The dataset
uses Kestrel's versioned decision and retrieval export with stable source hashes.
Benchmark labels are stored beside the development data for reproducibility.

The runner replays the existing fixed-food accession rule via Kestrel's deterministic
audit on two cases. The checker gets the same observed accession rows as a judge and
uses the independently transcribed six-accession allowlist as its fixed rule. The
lexical baseline ranks the same ATIF steps by distinct question-term overlap,
returning at most two steps, and produces no judgment. Its step coverage measures
localization against the references, while scientific citation support requires human
reading of the cited passages. Record abstentions separately from unsupported claims
and provider refusals.

To score already approved, collected Raven results, add
`--receipts PATH` with `PATH/<case-id>/result.json` for each available result. The
runner validates input and question identity. It records judgment correctness, reference
step coverage, unresolved citations, latency, token usage, and reported cost where
available. Ask a reviewer whether cited passages jointly support the judgment and record
that assessment independently of step coverage. The runner makes no API requests.
Scientific comparison requires separate authorization after live provider verification.


## Harbor and Inspect AI

Install `harbor==0.29.0` alongside the benchmark runner and add
`--validate-harbor` to validate each ATIF document during materialization. The
validator covers ATIF schema, references, and ordering. It does not adjudicate a
case, approve disclosure, or route a request to a provider.

The Inspect task replays the recorded comparison using public cases and separate
reference targets. With `inspect-ai==0.3.298` installed, run:

```sh
inspect eval examples/trajectory_evaluation/public_dev/inspect_task.py \
  --model mockllm/model -T comparison=public-dev-output/comparison.json \
  -T arm=deterministic --log-dir inspect-logs
```

The same task accepts `arm=lexical` or `arm=raven`. Use an existing comparison built
with `--receipts` to inspect recorded Raven judgments. The replay solver performs
no inference. Inspect logs retain the observed ATIF, target, recorded outcome,
evidence coverage, and any available timing and usage. The scores distinguish
judgments, abstentions, and missing results. The single public transport smoke
request uses a separate question and cutoff and does not enter this comparison.
