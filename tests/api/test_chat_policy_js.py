"""Runs the shared policy case table against the Pi extension's JavaScript port (needs Node)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_js_policy_matches_the_shared_case_table() -> None:
    r = subprocess.run(
        [NODE, "--test", str(ROOT / "tests/api/js/policy.test.mjs")],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=ROOT,
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-1000:]
