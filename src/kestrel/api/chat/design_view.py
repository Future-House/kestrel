"""Dev-only variant projections for design mode.

Raw variant files (and their approval logs) hold held-out variants, which designers and the
design-mode chat agent must never see. Before a design session (and before every turn) the engine
regenerates ``.kestrel/design_view/<suite>/<name>.dev.yaml`` from each variant set using the
backend projection (``kestrel.variants.service.design_view``); the containment policy lets the
agent read only this directory, never the raw files.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from kestrel.api.chat.policy import DESIGN_VIEW_DIR as DESIGN_VIEW_REL
from kestrel.api.files import atomic_write_text
from kestrel.variants import service as vsvc

HEADER = (
    "# DESIGN VIEW (generated, read-only): dev variants only. Held-out variants are withheld.\n"
    "# Edits here are ignored; the real file is suites/<suite>/variants/.\n"
)


def materialize(workspace: Path) -> list[Path]:
    """Rewrite the projections; returns the files written. Unreadable sets are skipped."""
    out_root = workspace / DESIGN_VIEW_REL
    if out_root.exists():
        shutil.rmtree(out_root)
    written: list[Path] = []
    for f in sorted((workspace / "suites").glob("*/variants/*.y*ml")):
        suite = f.parent.parent.name
        try:
            vs, _, _ = vsvc.read_variant_set(f)
        except Exception:
            continue  # a broken file is shown to the human in the panel, not to the agent
        proj = vsvc.design_view(vs)
        name = f.name.rsplit(".", 1)[0] + ".dev.yaml"
        dest = out_root / suite / name
        body = yaml.safe_dump(proj.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
        atomic_write_text(dest, HEADER + body)
        written.append(dest)
    return written
