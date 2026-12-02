"""Read-only projection of a locally validated comparison proposal."""

from __future__ import annotations

from pathlib import Path

from kestrel.designers.comparison import Proposal, _check_proposal, matches_approval
from kestrel.designers.comparison_discovery import Discovery
from kestrel.models import ManualIntervention

VALIDATION_LIMITS = (
    "Kestrel checks discovery binding, quote attribution, field mappings, and rubric consistency. "
    "These checks do not establish scientific comparability, reuse authority, export overlap, "
    "eligibility, or coverage."
)


def read_records(directory: Path) -> tuple[Discovery, Proposal]:
    return (
        Discovery.model_validate_json((directory / "discovery.json").read_bytes()),
        Proposal.model_validate_json((directory / "proposal.json").read_bytes()),
    )


def review_view(directory: Path) -> dict:
    try:
        discovery, proposal = read_records(directory)
        _check_proposal(discovery, proposal, allow_abstention=True)
    except (ValueError, OSError) as exc:
        # Validation errors can contain rejected input, including raw model data.
        raise ValueError("cannot review missing, invalid, or mismatched design records") from exc

    design = proposal.design
    status = "no_source" if design.selected is None else "unapproved"
    if status != "no_source":
        try:
            approval = ManualIntervention.model_validate_json(
                (directory / "approval.json").read_bytes()
            )
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            status = "invalid_or_unreadable_approval"
        else:
            status = "approved" if matches_approval(approval, proposal) else "nonmatching_approval"

    papers = discovery.papers()
    return {
        "schema_version": "kestrel.comparison_review_view/v1",
        "proposal_digest": proposal.sha256(),
        "approval_status": status,
        "validation_limits": VALIDATION_LIMITS,
        "brief": discovery.brief,
        "effective_sample_cap": (
            min(design.rules.size, len(design.statements)) if design.rules else 0
        ),
        "proposed_design": design.model_dump(mode="json"),
        "rubric": proposal.rubric.model_dump(mode="json") if proposal.rubric else None,
        "reference_abstracts": [
            {**papers[s.pmid].model_dump(mode="json"), "source": discovery.citation_url(s.pmid)}
            for s in design.statements
        ],
    }
