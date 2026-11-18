"""Deterministic Hub discovery: structured queries, local prefilter, ranking, card risk flags.

Why (see ``docs/hf_search_notes.md``): the Hub's free-text ``search`` matches substrings of
repository names only (phrases return nothing, ``geo`` matches ``geospatial``), results mix in
test fixtures and spam, and licenses are only visible with extra expansion. The Hub's *tag
filters*, by contrast, are structured and AND-combinable, and ``expand=`` returns the card
metadata for every hit in one call. So discovery is:

1. ``plan_filters``: a small set of (domain tag x task category) filter lists (a few Hub calls);
2. ``prefilter``: pure, ordered, counted stages that drop what Kestrel cannot use (gated,
   undeclared or off-allowlist license, unreadable formats, huge, near-zero use, test/autoeval
   noise). Every stage reports how many it removed and examples, so nothing disappears silently;
3. ``rank``: word-boundary term scoring from the request, with ambiguity guards (``geo``);
4. ``card_flags``: regex risk flags on card text (model-generated labels, synthetic data,
   weak supervision) that a model must weigh before building on a dataset.

Nothing here calls a model or the network; clients supply candidates.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from pydantic import Field

from kestrel.models.common import StrictModel


class Candidate(StrictModel):
    """Card-level metadata for one Hub dataset, as returned by one expanded list call."""

    repo_id: str
    downloads: int = 0
    likes: int = 0
    gated: bool = False
    disabled: bool = False
    license: str | None = None
    tags: list[str] = Field(default_factory=list)
    pretty_name: str = ""
    description: str = ""

    def tag_values(self, prefix: str) -> list[str]:
        return [t.split(":", 1)[1] for t in self.tags if t.startswith(prefix + ":")]

    @property
    def task_categories(self) -> list[str]:
        return self.tag_values("task_categories")

    @property
    def size_categories(self) -> list[str]:
        return self.tag_values("size_categories")

    @property
    def formats(self) -> list[str]:
        return self.tag_values("format")


def clean_text(text: str | None, limit: int = 400) -> str:
    """Hub descriptions are markdown with tab/newline runs; collapse them."""
    return re.sub(r"\s+", " ", text or "").strip()[:limit]


def normalize_license(value: Any) -> str | None:
    """Cards give a string, a list, ``other``, or ``unknown``; only real ids are usable."""
    if isinstance(value, list):
        value = value[0] if len(value) == 1 else None
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    return None if v in {"", "unknown", "other", "none"} else v


# ------------------------------------------------------------------ plan


# Request domain/area words -> Hub free tags (author-supplied, so only a hint, never trusted).
DOMAIN_TAGS: dict[str, tuple[str, ...]] = {
    "genomics": ("genomics", "bioinformatics", "biology", "biomedical"),
    "biomedicine": ("biomedical", "medical", "biology"),
    "biomedical": ("biomedical", "medical", "biology"),
    "molecular biology": ("biology", "bioinformatics", "biomedical"),
    "chemistry": ("chemistry",),
    "clinical": ("medical", "biomedical"),
    "neuroscience": ("neuroscience", "biology"),
    "proteomics": ("proteomics", "bioinformatics", "biology"),
}
# Capability/intent words -> Hub task categories (structured tags).
TASK_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("extract", ("token-classification", "text-classification", "question-answering")),
    ("entity", ("token-classification",)),
    ("annotat", ("token-classification", "text-classification")),
    ("classif", ("text-classification",)),
    ("categor", ("text-classification",)),
    ("question", ("question-answering",)),
    ("reason", ("question-answering", "text-classification")),
    ("yes/no", ("text-classification", "question-answering")),
    ("summar", ("summarization",)),
)


def suggest_plan(
    domain: str, area: str = "", intent: str = "", *, max_domains: int = 4, max_tasks: int = 5
) -> tuple[list[str], list[str]]:
    """Deterministic (domain tags, task categories) suggestions from the request text."""
    text = f"{domain} {area}".casefold()
    domains: list[str] = []
    for key, tags in DOMAIN_TAGS.items():
        if key in text:
            domains += [t for t in tags if t not in domains]
    domains = domains[:max_domains] or ["biology"]
    blob = f"{area} {intent}".casefold()
    tasks: list[str] = []
    for needle, hinted in TASK_HINTS:
        if needle in blob:
            tasks += [t for t in hinted if t not in tasks]
    return domains, (tasks[:max_tasks] or ["text-classification", "question-answering"])


def plan_filters(domains: Sequence[str], tasks: Sequence[str]) -> list[list[str]]:
    """One Hub filter list per (domain, task); tags in a list are AND-combined by the Hub."""
    return [[d, f"task_categories:{t}"] for d in domains for t in tasks]


# ------------------------------------------------------------------ prefilter


class DiscoveryPolicy(StrictModel):
    license_allowlist: list[str]
    readable_formats: list[str] = Field(default_factory=lambda: ["parquet", "json", "csv"])
    # size_categories strictly above this bound are dropped (rows). Unknown sizes are kept.
    max_size_category: str = "100K<n<1M"
    min_downloads: int = 5
    noise_id_patterns: list[str] = Field(
        default_factory=lambda: [
            r"(^|/)autoeval-eval-",
            r"^hf-internal-testing/",
            r"(^|[-_/])test[-_]",
            r"(^|/)(dummy|sample)[-_]",
        ]
    )


SIZE_ORDER = [
    "n<1K",
    "1K<n<10K",
    "10K<n<100K",
    "100K<n<1M",
    "1M<n<10M",
    "10M<n<100M",
    "100M<n<1B",
    "1B<n<10B",
    "10B<n<100B",
    "100B<n<1T",
    "n>1T",
]


def _too_big(c: Candidate, max_cat: str) -> bool:
    bound = SIZE_ORDER.index(max_cat) if max_cat in SIZE_ORDER else len(SIZE_ORDER)
    return any(s in SIZE_ORDER and SIZE_ORDER.index(s) > bound for s in c.size_categories)


class Stage(StrictModel):
    name: str
    remaining: int
    dropped: int
    examples: list[str] = Field(default_factory=list)


def prefilter(
    cands: Iterable[Candidate], policy: DiscoveryPolicy
) -> tuple[list[Candidate], list[Stage]]:
    """Ordered, deterministic stages. Each reports remaining/dropped counts and 3 examples."""
    allow = {x.lower() for x in policy.license_allowlist}
    seen: dict[str, Candidate] = {}
    for c in cands:  # dedupe by id, first occurrence wins (stable)
        seen.setdefault(c.repo_id, c)
    cur = sorted(seen.values(), key=lambda c: c.repo_id)
    stages = [Stage(name="candidates", remaining=len(cur), dropped=0)]
    noise = [re.compile(p) for p in policy.noise_id_patterns]
    rules: list[tuple[str, Any]] = [
        ("not gated, disabled", lambda c: not c.gated and not c.disabled),
        ("not test/autoeval noise", lambda c: not any(p.search(c.repo_id) for p in noise)),
        ("license declared", lambda c: normalize_license(c.license) is not None),
        ("license on allowlist", lambda c: normalize_license(c.license) in allow),
        (
            "readable format (or format unknown)",
            lambda c: not c.formats or bool(set(c.formats) & set(policy.readable_formats)),
        ),
        ("size within bound (or unknown)", lambda c: not _too_big(c, policy.max_size_category)),
        (f"downloads >= {policy.min_downloads}", lambda c: c.downloads >= policy.min_downloads),
        ("has description or name", lambda c: bool(c.description or c.pretty_name)),
    ]
    for name, keep in rules:
        kept = [c for c in cur if keep(c)]
        dropped = [c.repo_id for c in cur if not keep(c)]
        stages.append(
            Stage(name=name, remaining=len(kept), dropped=len(dropped), examples=dropped[:3])
        )
        cur = kept
    return cur, stages


# ------------------------------------------------------------------ ranking


# A term that is ambiguous on its own counts only if a companion word also appears.
AMBIGUOUS: dict[str, frozenset[str]] = {
    "geo": frozenset(
        {"omnibus", "expression", "ncbi", "gse", "rna", "sample", "series", "genomic", "seq"}
    ),
    "sra": frozenset({"sequence", "read", "rna", "ncbi", "run", "seq", "metadata"}),
}
# Descriptions that mean something else entirely by the same words.
OFF_TOPIC = re.compile(
    r"generative engine optimi[sz]ation|ai search|geospatial|geographic|geolocation|seo\b", re.I
)


# Words that say little about a dataset's subject; they still count, but weakly.
GENERIC_TERMS = frozenset(
    {
        "sample",
        "samples",
        "extraction",
        "annotation",
        "annotated",
        "data",
        "literature",
        "knowledge",
        "corpus",
        "claims",
    }
)
NON_TEXT_MODALITIES = frozenset({"image", "audio", "video", "timeseries", "3d", "geospatial"})
SHORT_KEEP = frozenset({"geo", "gse", "sra", "rna", "dna", "gene", "cell", "omic", "seq", "atac"})
STOPWORDS = frozenset(
    re.split(
        r"\s+",
        """
        about above after again agent also another associated available
        because been before being between both build built care
        choosing contain could data dataset datasets description disagree does
        each evaluation evaluations exists field fills from guessing have
        human instead into invent known label labels licensed more
        most must needs openly other over paper papers plain public
        provided excerpts abstracts excerpt abstract memorized extracts
        recovering famous memory grade recall pairs statements rejecting
        unsupported association absent identifier supporting specific
        increase decrease change form supported reported experimental
        system actually cover inflate coverage recover attach return
        shape fields claim context measured
        read reads real recognition record records right same saying
        should some source sources state states style such suitable
        supports terms test tests text than that their them
        then there these they this those through under until
        value values very what when where which while with
        without would your
        """.strip(),
    )
)


def intent_terms(text: str, cap: int = 40) -> list[str]:
    """Candidate ranking words from free request text: lower-cased words of 5+ letters (or short
    domain words like geo/cell/rna), minus stopwords, in first-seen order."""
    words = re.findall(r"[a-z][a-z0-9]{2,}", text.casefold())
    keep = [w for w in dict.fromkeys(words) if (len(w) >= 5 or w in SHORT_KEEP)]
    return [w for w in keep if w not in STOPWORDS][:cap]


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


def score_candidate(c: Candidate, terms: Sequence[str]) -> tuple[float, list[str]]:
    """Word-boundary scoring: name/tags weigh more than the description."""
    name_t = tokens(f"{c.repo_id} {c.pretty_name}")
    tag_t = tokens(" ".join(t for t in c.tags if not t.startswith(("license:", "size_"))))
    desc_t = tokens(c.description)
    all_t = name_t | tag_t | desc_t
    total, hit = 0.0, []
    for term in dict.fromkeys(t.casefold() for t in terms):
        parts = term.split()
        if not parts:
            continue
        need = AMBIGUOUS.get(term)
        if need and not (all_t & need):
            continue
        scale = 0.4 if term in GENERIC_TERMS else 1.0
        for tokset, w in ((name_t, 3.0), (tag_t, 2.0), (desc_t, 1.0)):
            if all(p in tokset for p in parts):
                total += w * scale
                hit.append(term)
                break
    if OFF_TOPIC.search(f"{c.repo_id} {c.description}"):
        total -= 3.0
    modalities = set(c.tag_values("modality"))
    if total > 0 and modalities and "text" not in modalities and modalities & NON_TEXT_MODALITIES:
        total -= 2.0
    return total, hit


def rank(
    cands: Sequence[Candidate], terms: Sequence[str], top: int = 15
) -> list[tuple[Candidate, float, list[str]]]:
    scored = [(c, *score_candidate(c, terms)) for c in cands]
    scored = [s for s in scored if s[1] > 0]
    scored.sort(key=lambda s: (-s[1], -s[0].downloads, s[0].repo_id))
    return scored[:top]


# ------------------------------------------------------------------ card text risk flags

_FLAGS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "model_generated_labels",
        re.compile(
            r"large language model|\bLLM(s)?\b|\bGPT-?\d|chatgpt|\bclaude\b|\bgemini\b|"
            r"llm[- ](driven|based|annotat|generated)|annotated (by|with) (a )?(model|llm)",
            re.I,
        ),
        "card mentions language models; check whether labels are model-generated "
        "(forbidden when the request says no model-generated labels)",
    ),
    (
        "synthetic_or_simulated",
        re.compile(r"\bsynthetic(ally)?\b|\bsimulated\b|machine[- ]generated", re.I),
        "card says data is synthetic/simulated/machine-generated",
    ),
    (
        "weak_labels",
        re.compile(
            r"silver[- ]standard|distant supervision|weak(ly)? (supervis|label)"
            r"|auto-?(annotat|label)|heuristic (confidence|label)",
            re.I,
        ),
        "card mentions weak/automatic/heuristic labels, not gold human annotation",
    ),
    (
        "derived_values_only",
        re.compile(r"\b(normali[sz]ed|standardi[sz]ed|harmoni[sz]ed) metadata\b", re.I),
        "may contain only post-processed values, without the source text to extract from",
    ),
)


def card_flags(card_text: str) -> list[dict[str, str]]:
    """Deterministic risk flags with the evidence sentence; informational, not a verdict."""
    out = []
    for flag, pattern, why in _FLAGS:
        m = pattern.search(card_text or "")
        if m:
            s = max(0, m.start() - 60)
            out.append(
                {
                    "flag": flag,
                    "why": why,
                    "evidence": clean_text(card_text[s : m.end() + 60], 160),
                }
            )
    return out


def file_flags(files: Sequence[tuple[str, int | None]], max_bytes: int) -> list[str]:
    """Layout facts the builder must know before sampling (data files vs scripts, size, gz)."""
    paths = [p for p, _ in files]
    data = [p for p in paths if re.search(r"\.(parquet|jsonl?|csv)$", p)]
    out = []
    if any(p.endswith(".py") for p in paths) and not data:
        out.append(
            "script_only: no data files at this revision (loading script). Kestrel never runs "
            "scripts; look for the parquet conversion branch (see parquet_conversion)."
        )
    sized = [(p, sz) for p, sz in files if sz]
    if sized:
        largest, size = max(sized, key=lambda x: x[1])
        if re.search(r"\.(csv|jsonl?|tsv|parquet)\.gz$|\.zip$|\.tar(\.|$)|\.tgz$", largest):
            out.append(
                f"main_data_compressed: the largest file {largest} ({size} bytes) is gz/zip/tar, "
                "which Kestrel cannot read"
            )
    big = [p for p, s in files if s and s > max_bytes and re.search(r"\.(parquet|jsonl?|csv)$", p)]
    if big:
        out.append(f"files_over_byte_budget ({max_bytes} bytes): {big[:3]}")
    return out
