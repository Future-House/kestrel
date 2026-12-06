"""Adapt the table example's portable checks to Kestrel's audit interface."""

import io
import json

from check_profile import matches_profile, profile_table

from kestrel.verification import Result, Status, Verifier


def check_profile(inputs):
    expected = profile_table(io.StringIO(inputs["table"].decode("utf-8")))
    ok = matches_profile(expected, json.loads(inputs["profile"]))
    return Result(
        status=Status.PASSED if ok else Status.FAILED,
        detail="Profile matches the table." if ok else "Profile differs from the table.",
    )


REGISTRY = {
    "table_profile/v1": Verifier(
        "deterministic",
        ("table", "profile"),
        "Checks CSV correspondence using the example parser.",
        check_profile,
    ),
}
