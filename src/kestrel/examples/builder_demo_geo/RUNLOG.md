# Run log: geo-metadata-extraction (simulated request; claude-sonnet-4-6, temperature 0)

Raw logs: `.kestrel/runs/builder-geo-g{1,2}/` (not committed). No fellow data or review involved.

| Run | Prompt/tool version | Outcome | Steps | Cost | What happened |
|---|---|---|---|---|---|
| g1 | v2 | failed: max_steps | 30 | $0.42 | 30 `hf_search` calls, 0 cards read. The Hub matches keywords against repo names, so almost every multi-word query returned `[]` (tool defect, fixed: per-word fallback + short-keyword guidance) |
| g2 | v3 (search fallback) | failed: max_steps | 30 | $1.77 (584k tokens) | 24 searches, 6 cards read (bigbio/*, PubMedQA, EMBO/BLURB, a Lots-of-LoRAs dataset), 1 sample (PubMedQA again); never submitted. Long search output inflated tokens |

Total for this suite: about $2.19. Neither run produced a recipe; no claim is made about whether
suitable open data exists on the Hub.

After g2 (not yet run live): added `report_no_suitable_data` (episode ends as `unsupported`
with the reason), trimmed search output (8 tags, 160-char descriptions), and prompt text asking
for efficiency and for known_gaps instead of invented labels. Prompt id is `kestrel-builder/system/v3`.

## Survey after g2 (no model; Hub metadata only)

`docs/hf_search_notes.md` records a manual survey (about 200 metadata requests, 3 README reads,
no data downloads). It found no open dataset supporting the request as written; the closest
(`Atlantis_Human_SRA_RNA-seq_Metadata_Atlas`) has LLM-generated labels. Partial coverage (cell
line / cell type / tissue NER) exists in `OTAR3088/CeLLaTe-ner-2class-iob_final` and the
`bigbio/*` corpora. Findings fed into `hf_discover` (prompt `kestrel-builder/system/v4`), which
has not been run live yet.
