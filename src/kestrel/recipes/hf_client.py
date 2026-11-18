"""Hugging Face Hub access behind an interface, so tests and replays never need the network.

- ``HFClient`` protocol: ``search``, ``info``, ``card``, ``sample_rows``, ``download``.
- ``RecordedHFClient``: serves a recorded directory (``search.json``, and per repo/revision
  ``info.json``, ``README.md``, ``files/...``). Used by all tests and by offline demos.
- ``LiveHFClient`` (``fhkestrel[hf]``, lazy import): ``huggingface_hub.HfApi`` +
  ``hf_hub_download`` at a commit SHA. Enforces a **host allowlist** on every HTTP request
  (redirects included) through ``huggingface_hub.set_client_factory``, disables the Xet
  transfer path (it bypasses the HTTP client), never sends a token, records every host it
  contacted, and refuses files larger than ``max_bytes``. It never imports ``datasets`` and has
  no way to execute repository code (there is no ``trust_remote_code`` anywhere in Kestrel).

Fetching is trusted Kestrel code; generated code never has network access (``kestrel.sandbox``).
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import Field, JsonValue

from kestrel.models.common import StrictModel
from kestrel.recipes.hf_discovery import Candidate, clean_text, normalize_license
from kestrel.recipes.models import COMMIT_SHA, RowFormat, UnpinnedSourceError

# Hosts the live client may contact. huggingface.co serves the API and small files; LFS files
# redirect to CDN hosts. The CDN names are from huggingface_hub's docs/behaviour and are
# UNVERIFIED against live traffic: the first live run records the hosts actually contacted.
DEFAULT_HOST_ALLOWLIST = (
    "huggingface.co",
    "hf.co",
    "cdn-lfs.huggingface.co",
    "cdn-lfs-us-1.huggingface.co",
    "cdn-lfs-eu-1.huggingface.co",
    "cdn-lfs.hf.co",
    "cdn-lfs-us-1.hf.co",
    "cdn-lfs-eu-1.hf.co",
    "cas-bridge.xethub.hf.co",
    "*.cdn.hf.co",  # HF CDN (e.g. us.aws.cdn.hf.co); approved by the user after step 1 hit it
)


class HostNotAllowed(PermissionError):
    pass


class FileTooLarge(ValueError):
    pass


class DatasetHit(StrictModel):
    repo_id: str
    sha: str | None = None
    license: str | None = None
    downloads: int | None = None
    tags: list[str] = Field(default_factory=list)
    description: str = ""


class RepoFile(StrictModel):
    path: str
    size: int | None = None
    sha256: str | None = Field(default=None, description="LFS sha256 if the Hub reports it.")


class DatasetInfo(StrictModel):
    repo_id: str
    sha: str = Field(description="Commit SHA the info was resolved at.")
    license: str | None = None
    card_data: dict[str, JsonValue] = Field(default_factory=dict)
    files: list[RepoFile] = Field(default_factory=list)
    gated: bool | str | None = None
    private: bool | None = None


class ConvertBranch(StrictModel):
    """The Hub's auto-generated parquet conversion of a (script-based) dataset. It is a branch
    with its own commit SHA, so it can be pinned; its card carries no license (use the main
    branch's), and it was produced by Hub infrastructure, not by Kestrel."""

    ref: str
    sha: str
    files: list[RepoFile] = Field(default_factory=list)


@runtime_checkable
class HFClient(Protocol):
    name: str

    def search(self, query: str, limit: int = 10) -> list[DatasetHit]: ...

    def info(self, repo_id: str, revision: str) -> DatasetInfo: ...

    def card(self, repo_id: str, revision: str) -> str: ...

    def download(self, repo_id: str, revision: str, path: str, dest_dir: Path) -> Path: ...


def _check_sha(revision: str) -> None:
    if not COMMIT_SHA.match(revision or ""):
        raise UnpinnedSourceError(f"revision {revision!r} is not a 40-hex commit SHA")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def _cache_path(dest_dir: Path, repo_id: str, revision: str, path: str) -> Path:
    if path.startswith("/") or ".." in Path(path).parts:
        raise ValueError(f"bad repo path {path!r}")
    return Path(dest_dir) / "hf" / repo_id.replace("/", "__") / revision / path


# ---------------------------------------------------------------- recorded (offline)


class RecordedHFClient:
    """Serves ``<root>/search.json`` and ``<root>/<org>__<name>/<sha>/{info.json,README.md,
    files/<path>}``. ``revision`` may be a branch name only if ``refs.json`` maps it; ``info``
    resolves branches the way the Hub would, but ``download`` accepts commit SHAs only."""

    name = "recorded"

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.calls: list[tuple[str, str]] = []

    def _repo_dir(self, repo_id: str) -> Path:
        return self.root / repo_id.replace("/", "__")

    def _resolve(self, repo_id: str, revision: str) -> str:
        if COMMIT_SHA.match(revision or ""):
            return revision
        refs = self._repo_dir(repo_id) / "refs.json"
        if refs.exists():
            mapping = json.loads(refs.read_text())
            if revision in mapping:
                return mapping[revision]
        raise FileNotFoundError(f"no recorded revision {revision!r} for {repo_id}")

    def search(self, query: str, limit: int = 10) -> list[DatasetHit]:
        self.calls.append(("search", query))
        p = self.root / "search.json"
        hits = (
            [DatasetHit.model_validate(h) for h in json.loads(p.read_text())] if p.exists() else []
        )
        words = [w for w in re.findall(r"[a-z0-9]+", query.casefold()) if len(w) > 2]

        def score(h: DatasetHit) -> int:
            text = f"{h.repo_id} {h.description} {' '.join(h.tags)}".casefold()
            return sum(w in text for w in words)

        ranked = sorted((h for h in hits if score(h) > 0), key=lambda h: (-score(h), h.repo_id))
        return ranked[:limit]

    def list_candidates(self, filters: list[str], limit: int = 1000) -> list[Candidate]:
        """Recorded Hub metadata (``candidates.json``); tag filters are AND-combined, as live."""
        self.calls.append(("list_candidates", ",".join(filters)))
        p = self.root / "candidates.json"
        allc = (
            [Candidate.model_validate(c) for c in json.loads(p.read_text())] if p.exists() else []
        )
        want = [f.casefold() for f in filters]
        return [c for c in allc if all(w in {t.casefold() for t in c.tags} for w in want)][:limit]

    def convert_branch(self, repo_id: str) -> ConvertBranch | None:
        self.calls.append(("convert_branch", repo_id))
        p = self._repo_dir(repo_id) / "convert.json"
        return ConvertBranch.model_validate(json.loads(p.read_text())) if p.exists() else None

    def info(self, repo_id: str, revision: str) -> DatasetInfo:
        self.calls.append(("info", f"{repo_id}@{revision}"))
        sha = self._resolve(repo_id, revision)
        p = self._repo_dir(repo_id) / sha / "info.json"
        if not p.exists():
            raise FileNotFoundError(f"no recorded info for {repo_id}@{sha}")
        return DatasetInfo.model_validate(json.loads(p.read_text()))

    def card(self, repo_id: str, revision: str) -> str:
        self.calls.append(("card", f"{repo_id}@{revision}"))
        sha = self._resolve(repo_id, revision)
        p = self._repo_dir(repo_id) / sha / "README.md"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def download(self, repo_id: str, revision: str, path: str, dest_dir: Path) -> Path:
        _check_sha(revision)
        self.calls.append(("download", f"{repo_id}@{revision}:{path}"))
        src = self._repo_dir(repo_id) / revision / "files" / path
        if not src.is_file():
            raise FileNotFoundError(f"no recorded file {path} for {repo_id}@{revision}")
        dest = _cache_path(dest_dir, repo_id, revision, path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        return dest


# ---------------------------------------------------------------- live (network; never in tests)


def host_allowed(host: str, allowlist: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(host.lower(), pat) for pat in allowlist)


def _card_dict(card: object) -> dict:
    """``huggingface_hub`` returns a ``CardData`` object (not a mapping)."""
    if card is None:
        return {}
    to_dict = getattr(card, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    return dict(card) if isinstance(card, dict) else {}


class LiveHFClient:  # pragma: no cover - network; requires explicit approval to run
    name = "live"

    def __init__(
        self,
        *,
        allowlist: tuple[str, ...] = DEFAULT_HOST_ALLOWLIST,
        max_bytes: int = 50 * 1024 * 1024,
        offline: bool = False,
    ):
        try:
            import huggingface_hub
            from huggingface_hub import constants
            from huggingface_hub.utils import _http
        except ImportError as exc:
            raise ImportError("Install the 'hf' extra: pip install 'fhkestrel[hf]'") from exc
        if offline:
            raise RuntimeError("LiveHFClient constructed with offline=True; use the cache")
        endpoint_host = constants.ENDPOINT.split("://", 1)[-1].split("/", 1)[0]
        if not host_allowed(endpoint_host, allowlist):
            raise HostNotAllowed(f"HF_ENDPOINT host {endpoint_host!r} not in allowlist")
        constants.HF_HUB_DISABLE_XET = True  # Xet transfers bypass the HTTP client/allowlist
        self.allowlist = allowlist
        self.max_bytes = max_bytes
        self.hosts_contacted: list[str] = []
        self.bytes_downloaded = 0
        import httpx2

        def guard(request: httpx2.Request) -> None:
            host = request.url.host
            self.hosts_contacted.append(host)
            if not host_allowed(host, self.allowlist):
                raise HostNotAllowed(f"request to {host!r} blocked by Kestrel host allowlist")
            request.headers.pop("authorization", None)  # never send credentials

        def factory() -> httpx2.Client:
            return httpx2.Client(
                event_hooks={"request": [guard, _http.hf_request_event_hook]},
                follow_redirects=True,
                timeout=60,
            )

        huggingface_hub.set_client_factory(factory)
        self.api = huggingface_hub.HfApi(token=False)
        self._hf = huggingface_hub

    def search(self, query: str, limit: int = 10) -> list[DatasetHit]:
        out = []
        for d in self.api.list_datasets(search=query, limit=limit, full=True):
            card = getattr(d, "card_data", None) or {}
            lic = card.get("license") if hasattr(card, "get") else None
            out.append(
                DatasetHit(
                    repo_id=d.id,
                    sha=getattr(d, "sha", None),
                    license=lic if isinstance(lic, str) else None,
                    downloads=getattr(d, "downloads", None),
                    tags=list(getattr(d, "tags", None) or []),
                    description=(getattr(d, "description", None) or "")[:500],
                )
            )
        return out

    LIST_EXPAND = (
        "downloads",
        "likes",
        "cardData",
        "gated",
        "disabled",
        "tags",
        "description",
    )

    def list_candidates(self, filters: list[str], limit: int = 1000) -> list[Candidate]:
        """One expanded Hub list call: card metadata for every hit (no per-repo requests).
        ``filters`` are tags, AND-combined by the Hub (e.g. ``["biology", "license:mit"]``)."""
        out = []
        for d in self.api.list_datasets(
            filter=list(filters), limit=limit, expand=list(self.LIST_EXPAND)
        ):
            card = _card_dict(getattr(d, "card_data", None))
            tags = list(getattr(d, "tags", None) or [])
            lic = normalize_license(card.get("license")) or normalize_license(
                next((t.split(":", 1)[1] for t in tags if t.startswith("license:")), None)
            )
            out.append(
                Candidate(
                    repo_id=d.id,
                    downloads=getattr(d, "downloads", None) or 0,
                    likes=getattr(d, "likes", None) or 0,
                    gated=bool(getattr(d, "gated", False)),
                    disabled=bool(getattr(d, "disabled", False)),
                    license=lic,
                    tags=tags,
                    pretty_name=str(card.get("pretty_name") or ""),
                    description=clean_text(getattr(d, "description", None)),
                )
            )
        return out

    def convert_branch(self, repo_id: str) -> ConvertBranch | None:
        """The Hub's ``refs/convert/parquet`` branch for a dataset, if any (pinned by SHA)."""
        refs = self.api.list_repo_refs(repo_id, repo_type="dataset")
        if not refs.converts:
            return None
        b = refs.converts[0]
        d = self.api.dataset_info(repo_id, revision=b.target_commit, files_metadata=True)
        files = [
            RepoFile(path=s.rfilename, size=getattr(s, "size", None)) for s in d.siblings or []
        ]
        return ConvertBranch(ref=b.ref, sha=b.target_commit, files=files)

    def info(self, repo_id: str, revision: str) -> DatasetInfo:
        d = self.api.dataset_info(repo_id, revision=revision, files_metadata=True)
        card = _card_dict(getattr(d, "card_data", None))
        lic = card.get("license")
        files = [
            RepoFile(
                path=s.rfilename,
                size=getattr(s, "size", None),
                sha256=("sha256:" + s.lfs.sha256) if getattr(s, "lfs", None) else None,
            )
            for s in (d.siblings or [])
        ]
        return DatasetInfo(
            repo_id=repo_id,
            sha=d.sha,
            license=lic if isinstance(lic, str) else (",".join(lic) if lic else None),
            card_data=json.loads(json.dumps(card, default=str)),
            files=files,
            gated=getattr(d, "gated", None),
            private=getattr(d, "private", None),
        )

    def card(self, repo_id: str, revision: str) -> str:
        _check_sha(revision)
        p = self._hf.hf_hub_download(
            repo_id, "README.md", repo_type="dataset", revision=revision, token=False
        )
        return Path(p).read_text(encoding="utf-8")

    def download(self, repo_id: str, revision: str, path: str, dest_dir: Path) -> Path:
        _check_sha(revision)
        sizes = {f.path: f.size for f in self.info(repo_id, revision).files}
        if path not in sizes:
            raise FileNotFoundError(f"{path} not in {repo_id}@{revision}")
        size = sizes[path]
        if size is None or size > self.max_bytes:
            raise FileTooLarge(f"{path}: size {size} exceeds max_bytes {self.max_bytes}")
        dest = _cache_path(dest_dir, repo_id, revision, path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        p = self._hf.hf_hub_download(
            repo_id,
            path,
            repo_type="dataset",
            revision=revision,
            token=False,
            local_dir=str(dest_dir / "hf_local" / repo_id.replace("/", "__") / revision),
        )
        shutil.copyfile(p, dest)
        self.bytes_downloaded += dest.stat().st_size
        return dest


__all__ = [
    "DEFAULT_HOST_ALLOWLIST",
    "DatasetHit",
    "DatasetInfo",
    "FileTooLarge",
    "HFClient",
    "HostNotAllowed",
    "LiveHFClient",
    "RecordedHFClient",
    "RepoFile",
    "RowFormat",
    "file_sha256",
    "host_allowed",
]
