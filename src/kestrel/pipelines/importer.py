"""Inspect a local project and import an explicit mapping into an owned package.

Neither function executes source code. ``inspect_source`` reads names, Python syntax trees,
and instruction text to propose a mapping. ``import_pipeline`` copies only mapped regular
files into a new package and never writes to the source directory.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

from pydantic import Field

from kestrel import __version__
from kestrel.models.common import StrictModel
from kestrel.pipelines.package import (
    FILES_DIR,
    PackageFile,
    PipelineError,
    PipelineManifest,
    PipelineStage,
    Provenance,
    Requirements,
    SourceInfo,
    StageInput,
    StageParameter,
    check_destination,
    create_new_dir,
    secret_like,
    utc_now,
    validate_package,
    write_package_metadata,
)

SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        "node_modules",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".idea",
        ".vscode",
    }
)
TEXT_SUFFIXES = frozenset({".md", ".txt"})
PLACEHOLDER = re.compile(r"\[([A-Z][A-Z0-9_]{2,63})\]")
CREDENTIAL_HINT = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL")
FILE_LIKE = re.compile(r"^[\w./-]+\.[A-Za-z0-9]{1,8}$")
MAX_SCAN_BYTES = 2_000_000


class ImportProposal(StrictModel):
    mapping: PipelineManifest
    findings: list[str] = Field(default_factory=list)


class ImportReport(StrictModel):
    pipeline_dir: str
    n_files: int
    total_bytes: int
    requirements: Requirements
    warnings: list[str] = Field(default_factory=list)


def _source_root(source: Path) -> Path:
    real = Path(source).expanduser().resolve()
    if not real.is_dir():
        raise PipelineError(f"{source} is not a directory")
    return real


def _walk(root: Path) -> tuple[list[str], list[str], list[str]]:
    """Regular files, skipped symlinks, and secret-like paths. Reads names only."""
    files: list[str] = []
    links: list[str] = []
    secrets: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            rel = (base / name).relative_to(root).as_posix()
            if name in SKIP_DIRS:
                dirnames.remove(name)
            elif (base / name).is_symlink():
                links.append(rel)
                dirnames.remove(name)
            elif secret_like(rel):
                secrets.append(rel)
                dirnames.remove(name)
        for name in filenames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                links.append(rel)
            elif secret_like(rel):
                secrets.append(rel)
            elif p.is_file():
                files.append(rel)
    return sorted(files), sorted(links), sorted(secrets)


class _ScriptScan(ast.NodeVisitor):
    def __init__(self) -> None:
        self.strings: list[str] = []
        self.imports: set[str] = set()
        self.env: set[str] = set()

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and len(node.value) <= 300:
            self.strings.append(node.value.strip())

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        # f-string fragments are not file names on their own.
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                self.visit(value)

    def visit_Import(self, node: ast.Import) -> None:
        self.imports.update(a.name.split(".")[0] for a in node.names)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and not node.level:
            self.imports.add(node.module.split(".")[0])

    def visit_Call(self, node: ast.Call) -> None:
        name = ast.unparse(node.func)
        if name in {"os.getenv", "os.environ.get", "getenv", "environ.get"} and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                self.env.add(arg.value)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if ast.unparse(node.value) in {"os.environ", "environ"}:
            key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                self.env.add(key.value)
        self.generic_visit(node)


def scan_script(path: Path) -> _ScriptScan | None:
    """Parse (never run) a Python file."""
    try:
        tree = ast.parse(path.read_bytes()[:MAX_SCAN_BYTES])
    except (OSError, SyntaxError, ValueError):
        return None
    scan = _ScriptScan()
    scan.visit(tree)
    return scan


def _requirements_from_scripts(
    root: Path, scripts: list[str], local_modules: set[str]
) -> Requirements:
    req = Requirements()
    pkgs: set[str] = set()
    creds: set[str] = set()
    env: set[str] = set()
    for rel in scripts:
        scan = scan_script(root / rel)
        if scan is None:
            continue
        pkgs |= {
            m for m in scan.imports if m not in sys.stdlib_module_names and m not in local_modules
        }
        for name in scan.env:
            (creds if CREDENTIAL_HINT.search(name) else env).add(name)
    req.packages = sorted(pkgs)
    req.credentials = sorted(creds)
    req.environment = sorted(env)
    return req


def _resolve_ref(ref: str, near: str, files: set[str], by_name: dict[str, list[str]]) -> str | None:
    """A referenced name -> a source path, preferring the referencing file's directory."""
    ref = ref.removeprefix("./")
    parent = Path(near).parent.as_posix()
    parent = "" if parent == "." else parent
    for cand in (f"{parent}/{ref}" if parent else ref, ref):
        if cand in files:
            return cand
    hits = by_name.get(Path(ref).name, [])
    if len(hits) == 1:
        return hits[0]
    for hit in hits:
        if Path(hit).parent.as_posix() == (parent or "."):
            return hit
    return None


def _slug(text: str) -> str:
    return (
        re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:64] or "pipeline"
    )


def inspect_source(source: Path) -> ImportProposal:
    """Propose a mapping for review. Writes nothing and runs nothing."""
    root = _source_root(source)
    files, links, secrets = _walk(root)
    fileset = set(files)
    by_name: dict[str, list[str]] = {}
    for rel in files:
        by_name.setdefault(Path(rel).name, []).append(rel)
    findings = [f"symlink skipped: {r}" for r in links]
    findings += [f"excluded (secret-like or VCS path, contents not read): {r}" for r in secrets]
    scripts = [r for r in files if r.endswith(".py")]
    local_modules = {Path(r).stem for r in scripts} | {Path(r).parts[0] for r in scripts}

    refs: dict[str, set[str]] = {}
    missing: set[str] = set()
    for rel in scripts:
        scan = scan_script(root / rel)
        if scan is None:
            findings.append(f"could not parse (not executed): {rel}")
            continue
        found: set[str] = set()
        for s in scan.strings:
            if not FILE_LIKE.fullmatch(s) or s.endswith(".py"):
                continue
            hit = _resolve_ref(s, rel, fileset, by_name)
            if hit:
                found.add(hit)
            elif "/" not in s and not s.startswith("."):
                missing.add(s)
        refs[rel] = found

    prompts = sorted(r for r in files if Path(r).suffix in TEXT_SUFFIXES and "prompt" in r.lower())
    referenced_prompts = [p for p in prompts if any(p in v for v in refs.values())]
    prompts = referenced_prompts or prompts
    stages: list[PipelineStage] = []
    include: set[str] = set()
    used_ids: set[str] = set()
    for prompt in prompts:
        owners = sorted(s for s, v in refs.items() if prompt in v)
        include.update(owners)
        inputs = set().union(*(refs[s] for s in owners)) if owners else set()
        text = (root / prompt).read_bytes()[:MAX_SCAN_BYTES].decode("utf-8", "replace")
        for name in by_name:
            if name != Path(prompt).name and name in text:
                hit = _resolve_ref(name, prompt, fileset, by_name)
                if hit:
                    inputs.add(hit)
                else:
                    findings.append(
                        f"ambiguous: {prompt} names {name!r}, which exists at "
                        f"{by_name[name]}; choose one"
                    )
        inputs.discard(prompt)
        inputs = {i for i in inputs if not i.endswith(".py")}
        names: dict[str, str] = {}
        for rel in sorted(inputs):
            name = Path(rel).name
            if name in names:
                findings.append(f"ambiguous input name {name!r}: {names[name]} and {rel}")
                continue
            names[name] = rel
        params = sorted(set(PLACEHOLDER.findall(text)))
        sid = _slug(Path(prompt).stem)
        while sid in used_ids:
            sid = _slug(f"{sid}-{len(used_ids)}")
        used_ids.add(sid)
        stages.append(
            PipelineStage(
                stage_id=sid,
                description=f"Proposed from {prompt}. Declare produces before import.",
                instructions=[prompt],
                parameters=[StageParameter(name=p, placeholder=f"[{p}]") for p in params],
                inputs=[StageInput(name=n, path=r) for n, r in sorted(names.items())],
            )
        )
    if not stages:
        findings.append("no instruction file found; add stages to the mapping by hand")
        stages = [PipelineStage(stage_id="stage-1", instructions=["REPLACE_ME.md"])]
    for hits in by_name.values():
        if len(hits) > 1:
            digests = {hashlib.sha256((root / h).read_bytes()).hexdigest() for h in hits}
            if len(digests) > 1:
                findings.append(f"same name, different contents: {hits}")
    req = _requirements_from_scripts(root, sorted(include), local_modules)
    req.data = [f"{m} (referenced, not found under the source)" for m in sorted(missing)]
    findings += [f"referenced but not found: {m}" for m in sorted(missing)]
    if req.credentials:
        findings.append(f"credentials read by scripts (names only): {req.credentials}")
    findings.append("declare external services and each stage's produces before import")
    mapping = PipelineManifest(
        pipeline_id=_slug(root.name),
        title=root.name,
        description=f"Imported from {root.name}. Review this mapping before import.",
        stages=stages,
        include=sorted(include),
        requirements=req,
    )
    return ImportProposal(mapping=mapping, findings=findings)


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout


def source_info(root: Path, rels: list[str]) -> SourceInfo:
    commit = (_git(root, "rev-parse", "HEAD") or "").strip() or None
    dirty: list[str] = []
    if commit:
        top = (_git(root, "rev-parse", "--show-toplevel") or "").strip()
        status = _git(root, "status", "--porcelain", "--untracked-files=all", "--", *rels) or ""
        prefix = root.relative_to(Path(top).resolve()).as_posix() if top else ""
        for line in status.splitlines():
            path = line[3:].strip().strip('"')
            if prefix and prefix != ".":
                path = path.removeprefix(prefix + "/")
            dirty.append(path)
    return SourceInfo(path=str(root), git_commit=commit, git_dirty_paths=sorted(dirty))


def _check_source_file(root: Path, rel: str) -> Path:
    path = root / rel
    if not os.path.lexists(path):
        raise FileNotFoundError(rel)
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise PipelineError(f"{rel} is a symlink, is under a symlinked directory, or is not a file")
    return path


def import_pipeline(source: Path, mapping: PipelineManifest, root: Path) -> ImportReport:
    """Copy the mapped files into ``root/<pipeline_id>``. The source is only read."""
    src = _source_root(source)
    if mapping.files:
        raise PipelineError("a mapping must not list files; Kestrel computes them during import")
    root_real = Path(root).expanduser().resolve()
    for path in (root_real, root_real / mapping.pipeline_id):
        if path == src or path.is_relative_to(src):
            raise PipelineError(f"output {path} is inside the source {src}; choose another --root")
    final = check_destination(root_real / mapping.pipeline_id, forbidden=[src])
    rels = mapping.referenced_paths()
    missing: list[str] = []
    paths: dict[str, Path] = {}
    for rel in rels:
        try:
            paths[rel] = _check_source_file(src, rel)
        except FileNotFoundError:
            missing.append(rel)
    if missing:
        raise PipelineError("mapped files missing from the source:\n  " + "\n  ".join(missing))
    prov_source = source_info(src, rels)

    def build(tmp: Path) -> None:
        entries: list[PackageFile] = []
        for rel in rels:
            target = tmp / FILES_DIR / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with paths[rel].open("rb") as fin, target.open("xb") as fout:
                for chunk in iter(lambda f=fin: f.read(1 << 20), b""):
                    digest.update(chunk)
                    fout.write(chunk)
            entries.append(
                PackageFile(
                    path=rel, sha256="sha256:" + digest.hexdigest(), bytes=target.stat().st_size
                )
            )
        manifest = mapping.model_copy(update={"files": entries})
        prov = Provenance(
            origin="import",
            created_utc=utc_now(),
            kestrel_version=__version__,
            source=prov_source,
            source_files={e.path: e.sha256 for e in entries},
        )
        write_package_metadata(tmp, manifest, prov)
        rep = validate_package(tmp)
        if not rep.ok:
            raise PipelineError("imported copy failed validation:\n  " + "\n  ".join(rep.errors))

    create_new_dir(final, build)
    total = sum((final / FILES_DIR / r).stat().st_size for r in rels)
    warnings: list[str] = []
    scripts = [r for r in rels if r.endswith(".py")]
    detected = _requirements_from_scripts(src, scripts, {Path(r).stem for r in scripts})
    for key in ("packages", "credentials", "environment"):
        declared = " ".join(getattr(mapping.requirements, key))
        for item in sorted(i for i in getattr(detected, key) if i not in declared):
            warnings.append(f"copied script uses {key[:-1]} {item!r}, not declared in requirements")
    if prov_source.git_dirty_paths:
        warnings.append(f"copied from uncommitted source files: {prov_source.git_dirty_paths}")
    if prov_source.git_commit is None:
        warnings.append("source is not a git checkout; provenance has no commit")
    return ImportReport(
        pipeline_dir=str(final),
        n_files=len(rels),
        total_bytes=total,
        requirements=mapping.requirements,
        warnings=warnings,
    )
