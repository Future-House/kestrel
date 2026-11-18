"""Scientific approvals are refused inside agent sessions (KESTREL_AGENT_SESSION=1).

The refusal lives in the backend functions, so it holds for the CLI, the Python API, and the HTTP
API alike. Proposals (status: proposed) stay allowed: that is what an agent is for.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.agent_session import AgentSessionRefused, in_agent_session
from kestrel.cli import app
from kestrel.variants import VariantStatus, load_variant_set
from kestrel.variants import service as svc

from .conftest import SUITE_DIR

runner = CliRunner()


@pytest.fixture
def vfile(tmp_path: Path) -> Path:
    d = tmp_path / "v"
    shutil.copytree(SUITE_DIR / "variants", d)
    return d / "toy-science-agent.variants.yaml"


@pytest.fixture
def agent_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KESTREL_AGENT_SESSION", "1")


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("0", False), ("", False)])
def test_flag_parsing(monkeypatch: pytest.MonkeyPatch, value: str, expected: bool) -> None:
    monkeypatch.setenv("KESTREL_AGENT_SESSION", value)
    assert in_agent_session() is expected


def _first_id(vfile: Path) -> str:
    return load_variant_set(vfile, require_logged=False).variants[0].id


@pytest.mark.parametrize(
    "args",
    [
        ["approve"],
        ["reject"],
        ["review"],
        ["edit", "--split", "dev"],
    ],
)
def test_cli_variants_scientific_commands_refused(
    vfile: Path, agent_session: None, args: list[str]
) -> None:
    before = vfile.read_bytes()
    argv = ["variants", args[0], str(vfile), "--by", "expert:a"]
    if args[0] in ("reject", "edit"):
        argv += ["--id", _first_id(vfile)]
    argv += args[1:]
    r = runner.invoke(app, argv)
    assert r.exit_code != 0
    assert isinstance(r.exception, AgentSessionRefused)
    assert "agent session" in str(r.exception)
    assert vfile.read_bytes() == before  # nothing written, nothing logged


def test_python_functions_refuse(vfile: Path, agent_session: None) -> None:
    vid = _first_id(vfile)
    with pytest.raises(AgentSessionRefused):
        svc.approve_variants(vfile, "expert:a", [vid])
    with pytest.raises(AgentSessionRefused):
        svc.reject_variants(vfile, "expert:a", [vid])
    with pytest.raises(AgentSessionRefused):
        svc.review_variants(vfile, "expert:a")
    with pytest.raises(AgentSessionRefused):
        svc.edit_variant(vfile, "expert:a", vid, {"split": "dev"})
    from kestrel.variants.approval import review, set_status

    with pytest.raises(AgentSessionRefused):  # the lower-level functions are guarded too
        set_status(vfile, "expert:a", VariantStatus.REJECTED, [vid])
    with pytest.raises(AgentSessionRefused):
        review(vfile, "expert:a")


def test_prereg_lock_refused(tmp_path: Path, agent_session: None) -> None:
    from kestrel.prereg import lock_preregistration

    f = tmp_path / "p.yaml"
    f.write_text("not even read")
    with pytest.raises(AgentSessionRefused):
        lock_preregistration(f)
    r = runner.invoke(app, ["prereg", "lock", str(f)])
    assert isinstance(r.exception, AgentSessionRefused)


def test_review_gate_decisions_refused(tmp_path: Path, agent_session: None) -> None:
    from kestrel.recipes.verifier import approve, reject

    with pytest.raises(AgentSessionRefused):
        approve(None, "expert:a")  # type: ignore[arg-type]  # refused before the artifact is read
    with pytest.raises(AgentSessionRefused):
        reject(None, "expert:a")  # type: ignore[arg-type]


def test_proposals_still_allowed_and_force_is_not(tmp_path: Path, agent_session: None) -> None:
    out = tmp_path / "p.variants.yaml"
    vs = svc.propose_for_inputs(out, suite_dir=SUITE_DIR)
    assert vs.variants and all(v.status == VariantStatus.PROPOSED for v in vs.variants)
    with pytest.raises(FileExistsError):
        svc.propose_for_inputs(out, suite_dir=SUITE_DIR)
    with pytest.raises(AgentSessionRefused):  # --force would discard recorded approvals
        svc.propose_for_inputs(out, suite_dir=SUITE_DIR, force=True)


def test_humans_unaffected(vfile: Path) -> None:
    vid = _first_id(vfile)
    vs = svc.reject_variants(vfile, "expert:a", [vid])
    assert vs.by_id()[vid].status == VariantStatus.REJECTED


def test_cli_same_functions_as_api(vfile: Path) -> None:
    """The CLI and the API share one code path; CLI approval is logged and snapshot-able."""
    vid = _first_id(vfile)
    r = runner.invoke(app, ["variants", "reject", str(vfile), "--id", vid, "--by", "expert:a"])
    assert r.exit_code == 0, r.output
    assert "Logged 1 intervention" in r.output
    r = runner.invoke(
        app,
        ["variants", "edit", str(vfile), "--id", vid, "--by", "expert:a", "--target", "t1"],
    )
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["variants", "show", str(vfile), "--design-view"])
    assert r.exit_code == 0 and "heldout" not in r.output
    r = runner.invoke(app, ["variants", "show", str(vfile)])
    assert "heldout" in r.output
