"""Optional protocol families, selected and composed by the consuming project."""

from kestrel.verification import Protocol, Requirement


def evidence_protocol(*, applies_to: str = "quotation") -> Protocol:
    return Protocol(
        id="scientific-evidence",
        version=1,
        requirements=[
            Requirement(
                id="quotation-correspondence",
                applies_to=applies_to,
                obligation="Quoted text must occur literally in the supplied source version.",
                verifier="exact_quote/v1",
            )
        ],
    )


def computational_protocol(*, applies_to: str = "reported-result") -> Protocol:
    return Protocol(
        id="computational-reporting",
        version=1,
        requirements=[
            Requirement(
                id="outcome-identity",
                applies_to=applies_to,
                obligation="Captured outcome bytes must match their declared version digest.",
                verifier="artifact_identity/v1",
            ),
            Requirement(
                id="measurement-correspondence",
                applies_to=applies_to,
                obligation="Reported point measurements must retain value, unit and attribution.",
                verifier="measurement_correspondence/v1",
            ),
        ],
    )


def evaluation_protocol(*, applies_to: str = "evaluation") -> Protocol:
    return Protocol(
        id="scientific-evaluation",
        version=1,
        requirements=[
            Requirement(
                id="split-integrity",
                applies_to=applies_to,
                obligation="Declared development and confirmation IDs must be disjoint.",
                verifier="split_disjoint/v1",
            ),
            Requirement(
                id="control-responses",
                applies_to=applies_to,
                obligation="Planned directional and neutral controls must show expected responses.",
                verifier="control_responses/v1",
            ),
        ],
    )
