"""Deprecated alias for :mod:`kestrel.designers` (renamed in M1; removed after one release).

``BaselineAdapter`` is now ``EvalDesigner``; ``*Baseline`` classes are ``*Designer``.
"""

from __future__ import annotations

import warnings

from kestrel.designers import *  # noqa: F403
from kestrel.designers import (
    BenchmarkAgentDesigner,
    ComposerV0Designer,
    DesignerInfo,
    DesignerKind,
    DesignerUnavailable,
    DeterministicTemplateDesigner,
    EvalDesigner,
    ExpertImportDesigner,
    GenericLLMDesigner,
    UnsupportedDesigner,
)

warnings.warn(
    "kestrel.baselines is deprecated; use kestrel.designers (BaselineAdapter -> EvalDesigner).",
    DeprecationWarning,
    stacklevel=2,
)

BaselineAdapter = EvalDesigner
BaselineInfo = DesignerInfo
BaselineKind = DesignerKind
BaselineUnavailable = DesignerUnavailable
KestrelComposerBaseline = ComposerV0Designer
ExpertImportBaseline = ExpertImportDesigner
BenchmarkAgentBaseline = BenchmarkAgentDesigner
UnsupportedBaseline = UnsupportedDesigner
GenericLLMBaseline = GenericLLMDesigner
DeterministicTemplateBaseline = DeterministicTemplateDesigner
