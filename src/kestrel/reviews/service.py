"""Local evidence manifests, human review confirmation, revision history, and summaries."""

from __future__ import annotations

import secrets
import sqlite3
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from kestrel.api.files import sha256_bytes
from kestrel.api.store import NotFound, RunStore, SchemaDrift
from kestrel.reviews.evidence import ReviewError, collect
from kestrel.reviews.models import (
    EvidenceSelection,
    Mode,
    Rubric,
    default_rubric,
    digest,
    encoded,
    read_json,
    review_rows,
    reviewer_metadata,
)
from kestrel.reviews.workbook import MAX_ROWS, package, parse

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rubrics (
    study TEXT NOT NULL, version TEXT NOT NULL, content BLOB NOT NULL,
    PRIMARY KEY (study, version)
);
CREATE TABLE IF NOT EXISTS exports (
    id TEXT PRIMARY KEY, study TEXT NOT NULL, version TEXT NOT NULL, content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, export_id TEXT NOT NULL,
    kind TEXT NOT NULL, identity TEXT NOT NULL, fingerprint TEXT UNIQUE NOT NULL,
    content BLOB NOT NULL
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat()


class Reviews:
    def __init__(self, store: RunStore, harvest_root: Path | None = None):
        self.store = store
        self.harvest_root = harvest_root

    @contextmanager
    def _db(self, *, write=False):
        folder = self.store.root / ".kestrel-reviews"
        path = folder / "reviews.sqlite3"
        if path.resolve() != path or any(
            Path(str(path) + s).is_symlink() for s in ("-journal", "-wal", "-shm")
        ):
            raise ReviewError("unsafe review store path")
        if not write and not path.is_file():
            yield None
            return
        if write:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(path if write else path.as_uri() + "?mode=ro", uri=not write)
        try:
            if write:
                db.executescript(_SCHEMA)
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def export(
        self,
        run_id: str,
        mode: Mode,
        rubric: Rubric,
        selection: EvidenceSelection,
        *,
        allow_draft: bool = False,
    ) -> tuple[str, bytes]:
        if rubric.status == "draft" and not allow_draft:
            raise ReviewError("draft rubric requires explicit testing opt-in")
        manifest, aliases = self._snapshot(run_id, mode, rubric, selection)
        data, manifest["evidence_sheet_sha256"] = package(manifest, aliases, rubric)
        self._store_manifest(manifest, rubric)
        return manifest["export_id"], data

    def _snapshot(self, run_id, mode, rubric, selection):
        items = collect(self.store, run_id, mode, selection, self.harvest_root)
        if (
            len(items) * len(rubric.criteria) > MAX_ROWS
            or sum(1 + len(i.files) for i in items) > MAX_ROWS
        ):
            raise ReviewError("the review exceeds the evidence or response row limit")
        if mode == "lite":
            secrets.SystemRandom().shuffle(items)
        aliases = {f"I{i:04d}": item for i, item in enumerate(items, 1)}
        export_id = uuid4().hex
        manifest = {
            "schema_version": "kestrel.review_export/v1",
            "export_id": export_id,
            "exported_at": now(),
            "run_id": run_id,
            "mode": mode,
            "rubric": rubric.model_dump(mode="json"),
            "selection": selection.model_dump(mode="json"),
            "items": {alias: item.snapshot(run_id) for alias, item in aliases.items()},
        }
        return manifest, aliases

    def _store_manifest(self, manifest, rubric):
        content = encoded(manifest["rubric"])
        key = (rubric.study_id, rubric.version)
        with self._db(write=True) as db:
            existing = db.execute("SELECT content FROM rubrics WHERE study=? AND version=?", key)
            row = existing.fetchone()
            if row and row[0] != content:
                raise ReviewError(
                    "rubric version already exists with different content; bump version"
                )
            db.execute("INSERT OR IGNORE INTO rubrics VALUES (?, ?, ?)", (*key, content))
            db.execute(
                "INSERT INTO exports VALUES (?, ?, ?, ?)",
                (manifest["export_id"], *key, encoded(manifest)),
            )

    def approved_rubrics(self):
        with self._db() as db:
            if db is None:
                return []
            return [
                {"study_id": study, "version": version}
                for study, version, content in db.execute(
                    "SELECT study, version, content FROM rubrics ORDER BY study, version"
                )
                if read_json(content)["status"] == "approved"
            ]

    def open_review(self, run_id, mode, selection, rubric_key):
        rubric = default_rubric(mode)
        if rubric_key is not None:
            with self._db() as db:
                row = db and db.execute(
                    "SELECT content FROM rubrics WHERE study=? AND version=?", rubric_key
                ).fetchone()
            if not row or read_json(row[0])["status"] != "approved":
                raise ReviewError("unknown approved study or rubric version")
            rubric = Rubric.model_validate_json(row[0])
        manifest, aliases = self._snapshot(run_id, mode, rubric, selection)
        # Project evidence explicitly: manifest sources and file paths can identify the system.
        items = []
        for alias, item in aliases.items():
            text = encoded({"context": item.context, "output": item.output}).decode()
            items.append({
                "id": alias,
                "kind": item.kind,
                **({"source": item.source} if mode == "verbose" else {}),
                "notes": item.notes,
                "preview": text[:4000],
                "truncated": len(text) > 4000,
                "artifacts": [
                    {"id": i, "label": file.label, "available": file.data is not None}
                    for i, file in enumerate(item.files, 1)
                ],
            })
        self._store_manifest(manifest, rubric)
        return {"review_id": manifest["export_id"], "rubric": manifest["rubric"], "items": items}

    def _native_manifest(self, review_id, run_id):
        manifest = self.manifest(review_id, run_id)
        if "evidence_sheet_sha256" in manifest:
            raise ReviewError("open a native review before submitting responses")
        return manifest

    def evidence(self, run_id, review_id, alias, artifact_id):
        manifest = self._native_manifest(review_id, run_id)
        snapshot = manifest["items"].get(alias)
        if snapshot is None or (
            artifact_id is not None and not 1 <= artifact_id <= len(snapshot["files"])
        ):
            raise NotFound(alias)
        items, changed, added = self.current_items(manifest)
        if changed or added:
            raise ReviewError("Source evidence changed. Open a new native review.")
        item = items[alias]
        if artifact_id is None:
            return encoded(item.body()), f"{alias}.json"
        file = item.files[artifact_id - 1]
        if file.data is None:
            raise NotFound(alias)
        return file.data, f"{alias}-{artifact_id}{file.download_suffix()}"

    def manifest(self, export_id: str, run_id: str | None = None) -> dict:
        with self._db() as db:
            row = (
                db and db.execute("SELECT content FROM exports WHERE id=?", (export_id,)).fetchone()
            )
        manifest = read_json(row[0]) if row else None
        if not manifest or (run_id is not None and manifest["run_id"] != run_id):
            raise ReviewError("unknown package for this review store or run")
        return manifest

    def current_items(self, manifest):
        """Re-read exactly the declared evidence, binding it to the exported item snapshots."""
        run_id = manifest["run_id"]
        selection = EvidenceSelection.model_validate(manifest["selection"])
        items = collect(self.store, run_id, manifest["mode"], selection, self.harvest_root)
        by_source = {item.source: item for item in items}
        old = manifest["items"]
        changed = [
            key
            for key, snapshot in old.items()
            if snapshot["source"] not in by_source
            or by_source[snapshot["source"]].snapshot(run_id) != snapshot
        ]
        added = len(by_source.keys() - {s["source"] for s in old.values()})
        return (
            {
                key: by_source[val["source"]]
                for key, val in old.items()
                if val["source"] in by_source
            },
            changed,
            added,
        )

    def _preview(self, workbook: bytes, run_id: str | None = None):
        manifest, reviewer, reviewed_at, rows = parse(
            workbook, lambda key: self.manifest(key, run_id)
        )
        return self._check(
            manifest, reviewer, reviewed_at, rows, sha256_bytes(workbook), "workbook"
        )

    def native_preview(self, run_id, review_id, reviewer, reviewed_at, responses, item_comments):
        manifest = self._native_manifest(review_id, run_id)
        responses = list(responses)
        if item_comments.keys() - manifest["items"].keys():
            raise ReviewError("unknown item in review comments")
        item_comments = {alias: text for alias, text in item_comments.items() if text.strip()}
        if not responses and not item_comments:
            raise ReviewError("enter a review response before submitting")
        try:
            reviewer, reviewed_at = reviewer_metadata(reviewer, reviewed_at)
            if manifest["mode"] == "verbose":
                if responses:
                    raise ValueError("Verbose native reviews accept comments only")
                rows = []
            else:
                rubric = Rubric.model_validate(manifest["rubric"])
                reviewed_items = item_comments.keys() | {row[0] for row in responses}
                rows = review_rows(rubric, reviewed_items & manifest["items"].keys(), responses)
        except ValueError as exc:
            raise ReviewError(str(exc)) from exc
        # Preserve the stored surface name for existing native review records.
        return self._check(
            manifest, reviewer, reviewed_at, rows, None, "browser", item_comments=item_comments,
        )

    def _check(self, manifest, reviewer, reviewed_at, rows, workbook_hash, surface,
               *, item_comments=None):
        identity = reviewer.casefold()
        for row in rows:
            snapshot = manifest["items"][row["item"]]
            row.update(item_id=snapshot["item_id"], evidence_sha256=snapshot["evidence_sha256"])
        rb = manifest["rubric"]
        stable_rows = [{k: v for k, v in row.items() if k != "item"} for row in rows]
        stable_rows.sort(key=lambda r: (r["item_id"], r["criterion"]))
        fingerprint_parts = [
            "human", rb["study_id"], rb["version"], identity, reviewed_at, stable_rows,
        ]
        if item_comments:
            def comment_key(alias):
                snapshot = manifest["items"][alias]
                # Comment-only revisions have no score rows to bind the evidence digest.
                return (snapshot["item_id"],) if rows else (
                    snapshot["item_id"], snapshot["evidence_sha256"],
                )

            fingerprint_parts.append(sorted(
                (*comment_key(alias), text) for alias, text in item_comments.items()
            ))
        fingerprint = digest(fingerprint_parts)
        with self._db() as db:
            duplicate = db.execute(
                "SELECT id FROM submissions WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
        errors = []
        if duplicate:
            errors.append("This reviewer submission is already stored.")
        try:
            _, changed, added = self.current_items(manifest)
            if changed or added:
                action = (
                    "Export a new workbook."
                    if surface == "workbook"
                    else "Open a new native review."
                )
                errors.append(f"Source evidence changed. {action}")
        except (NotFound, SchemaDrift, ReviewError, OSError, ValueError, RecursionError):
            changed, added = list(manifest["items"]), 0
            errors.append("The source run or evidence is no longer readable.")
        result = {
            "export_id": manifest["export_id"],
            "study_id": rb["study_id"],
            "rubric_version": rb["version"],
            "rubric_status": rb["status"],
            "reviewer": reviewer,
            "review_date": reviewed_at,
            "rows": rows,
            "counts": dict(Counter(r["status"] for r in rows)),
            "errors": errors,
            "changed_items": changed,
            "added_items": added,
        }
        if surface == "browser":
            result["surface"] = surface
        if item_comments:
            result["item_comments"] = item_comments
        if not errors:
            result["confirmation"] = digest([workbook_hash, result])
        return result, identity, fingerprint

    def preview(self, workbook: bytes, *, run_id: str | None = None) -> dict:
        return self._preview(workbook, run_id)[0]

    def confirm(self, workbook: bytes, confirmation: str, *, run_id: str | None = None) -> dict:
        return self.confirm_preview(self._preview(workbook, run_id), confirmation)

    def confirm_preview(self, checked, confirmation):
        preview, identity, fingerprint = checked
        if preview["errors"]:
            raise ReviewError(" ".join(preview["errors"]))
        if not secrets.compare_digest(preview.pop("confirmation").encode(), confirmation.encode()):
            raise ReviewError("preview is stale or does not match this submission")
        return self.record("human", identity, preview, fingerprint)

    def record(self, kind, identity, submission, fingerprint):
        record = {
            "schema_version": "kestrel.review_submission/v1",
            "submission_id": uuid4().hex,
            "kind": kind,
            **submission,
            ("imported_at" if kind == "human" else "judged_at"): now(),
        }
        try:
            with self._db(write=True) as db:
                db.execute(
                    "INSERT INTO submissions VALUES (NULL, ?, ?, ?, ?, ?, ?)",
                    (
                        record["submission_id"],
                        submission["export_id"],
                        kind,
                        identity,
                        fingerprint,
                        encoded(record),
                    ),
                )
        except sqlite3.IntegrityError:
            raise ReviewError("This submission is already stored.") from None
        return record

    def submission(self, submission_id: str) -> dict:
        with self._db() as db:
            row = (
                db
                and db.execute(
                    "SELECT content FROM submissions WHERE id=?", (submission_id,)
                ).fetchone()
            )
        if not row:
            raise ReviewError("unknown submission")
        return read_json(row[0])

    def _human_records(self, run_id, mode):
        with self._db() as db:
            if db is None:
                return
            sql = (
                "SELECT s.content, e.content FROM submissions s "
                "JOIN exports e ON e.id=s.export_id WHERE s.kind='human' ORDER BY s.seq DESC"
            )
            for content, snapshot in db.execute(sql):
                manifest = read_json(snapshot)
                if self._matches_run(manifest, run_id, mode):
                    yield read_json(content), manifest

    def human_history(self, run_id, mode):
        return [
            {k: record[k] for k in (
                "submission_id", "reviewer", "review_date", "imported_at", "counts",
                "study_id", "rubric_version", "rubric_status",
            )} | {"surface": record.get("surface", "workbook")}
            for record, _ in self._human_records(run_id, mode)
        ]

    def item_entries(self, run_id, review_id, alias):
        manifest = self._native_manifest(review_id, run_id)
        item = manifest["items"].get(alias)
        if item is None:
            raise NotFound(alias)
        mode = manifest["mode"]
        entries = []
        for record, saved in self._human_records(run_id, mode):
            saved_alias = next((key for key, candidate in saved["items"].items() if (
                candidate["item_id"] == item["item_id"]
                and candidate["evidence_sha256"] == item["evidence_sha256"]
            )), None)
            if saved_alias is None:
                continue
            comment = record.get("item_comments", {}).get(saved_alias)
            rows = [row for row in record["rows"] if row["item"] == saved_alias]
            entry = {"submission_id": record["submission_id"], "comment": comment}
            if mode == "verbose":
                comments = [text for text in [comment, *(r["comment"] for r in rows)] if text]
                if comments:
                    entries.append({**entry, "comment": "\n\n".join(comments), "rows": []})
            else:
                responses = [
                    {k: row[k] for k in ("criterion", "status", "raw_score", "comment")}
                    for row in rows
                    if row["comment"] or row["status"] not in {"unanswered", "row_missing"}
                ]
                if responses or comment:
                    entries.append({
                        **entry, "rows": responses,
                        "rubric": {k: record[k] for k in ("study_id", "rubric_version")},
                    })
        return entries

    @staticmethod
    def _matches_run(manifest, run_id, mode):
        return manifest["run_id"] == run_id and manifest["mode"] == mode

    def human_revision(self, run_id, mode, submission_id):
        record = self.submission(submission_id)
        if record["kind"] != "human" or not self._matches_run(
            self.manifest(record["export_id"]), run_id, mode
        ):
            raise ReviewError("unknown human review revision for this run and view")
        return record

    def summary(self, study: str, version: str, *, run_id: str | None = None) -> dict:
        groups: dict = {}
        latest: dict = defaultdict(dict)
        history: list[dict] = []
        with self._db() as db:
            rubric = (
                db
                and db.execute(
                    "SELECT content FROM rubrics WHERE study=? AND version=?", (study, version)
                ).fetchone()
            )
            if rubric is None:
                raise ReviewError("unknown study or rubric version")
            rubric = Rubric.model_validate(read_json(rubric[0]))
            exports = {}
            for key, content in db.execute(
                "SELECT id, content FROM exports WHERE study=? AND version=?", (study, version)
            ):
                manifest = read_json(content)
                if run_id is not None and manifest["run_id"] != run_id:
                    continue
                exports[key] = manifest
                for item in manifest["items"].values():
                    for c in rubric.criteria:
                        group = item["item_id"], item["evidence_sha256"], c.id
                        groups[group] = {
                            "item": item,
                            "run_id": manifest["run_id"],
                            "criterion": c.id,
                            "scale_type": c.scale_type,
                            "allowed_scores": sorted(c.scale),
                        }
            sql = (
                "SELECT s.kind, s.identity, s.content FROM submissions s "
                "JOIN exports e ON e.id=s.export_id WHERE e.study=? AND e.version=? ORDER BY s.seq"
            )
            for kind, identity, content in db.execute(sql, (study, version)):
                record = read_json(content)
                if record["export_id"] not in exports:
                    continue
                history.append(
                    {
                        k: record[k]
                        for k in (
                            "submission_id",
                            "export_id",
                            "kind",
                            "counts",
                            *(
                                ("reviewer", "review_date", "imported_at")
                                if kind == "human"
                                else ("judge", "judged_at")
                            ),
                        )
                    }
                )
                for row in record["rows"]:
                    group = row["item_id"], row["evidence_sha256"], row["criterion"]
                    latest[group][kind, identity] = row
        result = []
        for key, group in groups.items():
            for kind in ("human", "llm"):
                rows = [v for (method, _), v in latest[key].items() if method == kind]
                counts = Counter(r["status"] for r in rows)
                scores = Counter(r["score"] for r in rows if r["status"] == "scored")
                group[kind] = {
                    "responses": len(rows),
                    "scored": counts["scored"],
                    "missing": sum(counts[s] for s in ("missing", "unanswered", "row_missing")),
                    "status_counts": dict(counts),
                    "score_distribution": {s: scores[s] for s in group["allowed_scores"]},
                }
                n = counts["scored"]
                if kind == "human" and n >= 2:
                    pairs = n * (n - 1) // 2
                    same = sum(v * (v - 1) // 2 for v in scores.values())
                    group[kind]["agreement"] = {
                        "exact_pairs": same,
                        "scored_pairs": pairs,
                        "fraction": same / pairs,
                    }
            result.append(group)
        return {
            "rubric": rubric.model_dump(mode="json"),
            "groups": result,
            "history": history,
            "method": (
                "Latest human submission per case-insensitive reviewer, item, evidence "
                "revision, and criterion. Model configurations are counted separately. The "
                "denominator is submitted reviews; Kestrel does not track invited reviewers. "
                "Human agreement is descriptive exact matching for nominal or ordinal scores "
                "among distinct reviewers with valid scores for the same item and criterion. "
                "It excludes missing, inapplicable, and invalid scores, ignores ordinal distance, "
                "and does not correct for chance. It is omitted with fewer than two scores."
            ),
        }
