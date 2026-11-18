---
pretty_name: Atlantis Human SRA RNA-seq Metadata Atlas (2012–2025)
license: cc-by-4.0
language:
  - en
size_categories:
  - 1M<n<10M
task_categories:
  - tabular-classification
  - text-classification
tags:
  - biology
  - bioinformatics
  - transcriptomics
  - rna-seq
  - metadata
  - sra
  - single-cell
  - bulk
  - annotation
  - cancer
---

# Atlantis Human SRA RNA-seq Metadata Atlas (2012–2025)

## Overview

This dataset contains standardized metadata for 1 037 214 human RNA-seq runs from 49 246 SRA studies published between 2012 and 2025. Each row represents one unique `run_accession`. The dataset combines run-, study- and sample-level information collected from SRA/ENA and BioSample records, followed by metadata reconstruction, normalization and biological ontology mapping.

All samples were annotated with Metappuccino *(Fiona Hak, Camille Marchet, Daniel Gautheret, Mélina Gallopin, Metappuccino: large language model-driven reconstruction of sequence read archive metadata for cancer research, Bioinformatics, Volume 42, Issue 5, May 2026, btag166, https://doi.org/10.1093/bioinformatics/btag166)*.

The resulting table provides harmonized descriptions of the sequencing protocol, biological material, anatomical origin, disease status, treatment and donor characteristics. It is intended to support large-scale RNA-seq dataset discovery, filtering, quality assessment and construction of biologically defined subsets.

## Main file

`1M_2012-2025_rnaseq_SRA_metadata_v1126.csv.gz`

The file contains:

- over 1 million unique RNA-seq runs
- 49 246 unique studies
- one row per `run_accession`

## Dataset construction

Human RNA-seq records published between 2012 and 2025 were collected from public SRA/ENA metadata. Information distributed across run, study and BioSample records was consolidated at the run level. Metadata values were then cleaned and normalized to reduce differences in spelling, formatting and terminology across studies.

Biological annotations include standardized biopsy sites, organs, cell lines, cell types, diseases, treatments and donor attributes. Anatomical terms were mapped to UBERON, cell types to the Cell Ontology, and diseases to the Disease Ontology whenever a sufficiently reliable mapping was available. Cell-line annotations were additionally standardized using Cellosaurus.

The dataset includes bulk, single-cell and spatial RNA-seq experiments. Single-cell samples were further classified as droplet-like, plate-like or unknown when the available protocol metadata allowed this distinction.

No biological subset is imposed in the main file. Healthy and diseased samples, primary tissues and cell lines, cancer and non-cancer samples, and different RNA-selection protocols are retained. 

## Metadata fields

The principal metadata fields are:

- `run_accession`: unique SRA run identifier
- `study_accession`: associated study or project identifier
- `instrument_platform`: sequencing platform
- `library_selection`: normalized R