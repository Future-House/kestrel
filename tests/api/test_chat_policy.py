"""Containment policy: the Python reference against the shared case table, plus filesystem
edge cases (symlinks) that need a real tree. The Pi extension's JS port runs the same table in
tests/api/test_chat_policy_js.py."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kestrel.api.chat.policy import DENY_PREFIX, Policy, decide, redact

TABLE = json.loads((Path(__file__).parent / "policy_cases.json").read_text())


def make_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    for rel in TABLE["fs"]:
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")
    return ws.resolve()


@pytest.mark.parametrize("case", TABLE["cases"], ids=[c["name"] for c in TABLE["cases"]])
def test_case_table(case: dict, tmp_path: Path) -> None:
    ws = make_ws(tmp_path)
    policy = Policy.for_workspace(ws, case["mode"], review_path=case.get("review_path"))
    raw = json.dumps(case["input"]).replace("$WS", str(ws))
    d = decide(policy, case["tool"], json.loads(raw))
    assert d.action == case["action"], d
    if "kind" in case:
        assert d.kind == case["kind"]
    if "summary" in case:
        assert d.summary == case["summary"]
    if case["action"] == "deny":
        assert d.reason.startswith(DENY_PREFIX)
        assert case["reason"].lower() in d.reason.lower(), d.reason


@pytest.mark.parametrize("c", TABLE["redact"])
def test_redaction_table(c: dict) -> None:
    ws = Path("/tmp/ws-not-used")
    assert redact(Policy(ws, c["mode"]), c["tool"], c["input"]) == c["output"]


def test_symlink_escape_is_resolved(tmp_path: Path) -> None:
    ws = make_ws(tmp_path)
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "token.txt").write_text("s")
    os.symlink(secret, ws / "suites" / "link")
    p = Policy.for_workspace(ws, "design")
    assert decide(p, "read", {"path": "suites/link/token.txt"}).action == "deny"
    assert decide(p, "write", {"path": "suites/link/new.yaml", "content": "x"}).action == "deny"
    # a symlink into runs/ cannot be used to read results while designing
    os.symlink(ws / "runs", ws / "suites" / "bench" / "shortcut")
    assert decide(p, "read", {"path": "suites/bench/shortcut/r1/run.json"}).action == "deny"
    # ...and a symlink into the variants dir cannot read held-out variants
    os.symlink(
        ws / "suites/bench/variants/a.variants.yaml", ws / "suites" / "bench" / "cases" / "v.yaml"
    )
    assert decide(p, "read", {"path": "suites/bench/cases/v.yaml"}).action == "deny"


def test_analysis_mode_is_read_only_and_labelled(tmp_path: Path) -> None:
    ws = make_ws(tmp_path)
    p = Policy.for_workspace(ws, "analysis")
    for tool, inp in [
        ("write", {"path": "profiles/x.yaml", "content": "x"}),
        ("edit", {"path": "profiles/p.yaml"}),
        ("bash", {"command": "kestrel schema artifact"}),
    ]:
        assert decide(p, tool, inp).action == "deny"
    with pytest.raises(ValueError):
        Policy.for_workspace(ws, "yolo")


def test_no_decision_ever_allows_a_scientific_command(tmp_path: Path) -> None:
    ws = make_ws(tmp_path)
    p = Policy.for_workspace(ws, "design")
    for cmd in [
        "kestrel variants approve f --by expert:a",
        "kestrel variants approve f",
        "kestrel   variants   approve   f",
        "kestrel prereg lock f",
        "kestrel review approve f --by expert:a",
        "kestrel review reject f --by expert:a",
        "kestrel config set actor expert:a",
    ]:
        assert decide(p, "bash", {"command": cmd}).action == "deny", cmd
