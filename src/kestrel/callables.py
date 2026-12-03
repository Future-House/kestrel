"""Trusted ``python:<module>:<attr>`` callable resolution."""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable
from typing import Any

_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_ATTR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def parse_python_callable_ref(ref: str, *, label: str = "callable") -> tuple[str, str]:
    """Validate and split ``python:<module>:<attr>`` without importing."""
    if not isinstance(ref, str) or not ref.startswith("python:"):
        raise ValueError(f"{label} must be 'python:<module>:<attr>', got {ref!r}")
    body = ref.removeprefix("python:")
    module_name, sep, attr_path = body.rpartition(":")
    if not sep or not _MODULE_RE.match(module_name) or not _ATTR_RE.match(attr_path):
        raise ValueError(f"{label} must be 'python:<module>:<attr>', got {ref!r}")
    return module_name, attr_path


def load_python_callable(ref: str, *, label: str = "callable") -> Callable[..., Any]:
    """Import and return a trusted ``python:<module>:<attr>`` callable."""
    module_name, attr_path = parse_python_callable_ref(ref, label=label)
    obj: Any = importlib.import_module(module_name)
    for part in attr_path.split("."):
        obj = getattr(obj, part)
    if not callable(obj):
        raise TypeError(f"{label} {ref!r} resolved to non-callable {type(obj).__name__}")
    return obj
