"""Build the bounded model-facing advisory text shared by agent adapters."""

from kestrel.verification import Audit


def advisory_text(audit: Audit) -> str | None:
    notes = [f for f in audit.findings if f.status not in {"passed", "not_applicable"}]
    if not notes:
        return None
    message = "Kestrel verification (advisory):\n" + "\n".join(
        f"{f.subject_id}: {f.status} — {f.detail} {f.next_action or ''}"[:400] for f in notes[:5]
    )
    if len(notes) > 5:
        message += f"\n{len(notes) - 5} additional findings; request a full Kestrel audit."
    return message
