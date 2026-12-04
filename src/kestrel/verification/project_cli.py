"""Explicit trusted-code extension driver: python -m kestrel.verification.project_cli."""

import argparse
import importlib
from collections.abc import Mapping
from pathlib import Path

from kestrel.verification import Project, Verifier, audit
from kestrel.verification.builtins import BUILTINS


def project_registry(spec: str | None = None) -> dict[str, Verifier]:
    """Import an explicitly authorized module attribute, never a manifest-supplied path.

    Import executes trusted Python code with the caller's privileges. This is not a sandbox.
    Built-in IDs cannot be replaced; changes need a new verifier ID.
    """
    registry = dict(BUILTINS)
    if spec is None:
        return registry
    module, separator, attribute = spec.partition(":")
    if not module or not separator or not attribute.isidentifier():
        raise ValueError("registry must be an importable module:attribute")
    supplied = getattr(importlib.import_module(module), attribute)
    if not isinstance(supplied, Mapping):
        raise ValueError("registry attribute must be a mapping")
    for name, verifier in supplied.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(verifier, Verifier):
            raise ValueError("registry entries must map nonempty IDs to Verifier instances")
        if name in registry:
            raise ValueError(f"registry cannot replace built-in verifier: {name}")
        registry[name] = verifier
    return registry


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audit using explicitly trusted project verifiers."
    )
    parser.add_argument("project", type=Path, help="Verification project JSON.")
    parser.add_argument(
        "--registry",
        metavar="MODULE:ATTRIBUTE",
        help="Import trusted Python code, with your privileges. Never use artifact-supplied code.",
    )
    parser.add_argument("--changed", type=Path, help="Select subjects naming this relative path.")
    args = parser.parse_args()
    try:
        registry = project_registry(args.registry)
        project = Project.model_validate_json(args.project.read_bytes())
        report = audit(project, args.project.resolve().parent, registry, changed_path=args.changed)
    except Exception as exc:
        # Evidence contents and arbitrary exception text may contain private research data.
        parser.exit(2, f"Audit could not run ({type(exc).__name__}). Check project and registry.\n")
    print(report.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
