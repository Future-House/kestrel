"""M3.5 demo, step 1: pin the source (Hugging Face only, NO LLM). NOT RUN YET.

Requires explicit approval (``--approved``) and the ``hf`` extra. Network: Hub metadata for one
repo + one data file of at most ``--max-bytes``, through ``LiveHFClient`` (host allowlist,
Xet disabled, no token sent). Every contacted host is recorded.

    python src/kestrel/examples/builder_demo/step1_pin_source.py --approved

Writes into ``--out-dir`` (default ``.kestrel/builder_demo``):
    step1_record.json      resolved SHA, license, file list/sizes, file + row sha256, columns,
                           label counts, hosts contacted, bytes downloaded
    recipe.pinned.yaml     the draft with SHA/license/file filled in
    recipe.locked.yaml     + file/row hashes (kestrel recipe lock, offline from the cache)
    artifact.json          kestrel recipe replay (offline) + verifier review record
Stops (exit 2) instead of guessing if the repo layout differs from the draft's assumptions.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--approved", action="store_true", help="Confirms the user approved step 1.")
    ap.add_argument("--repo", default="qiaojin/PubMedQA")
    ap.add_argument("--config", default="pqa_labeled")
    ap.add_argument("--revision", default="main", help="Resolved to a commit SHA and recorded.")
    ap.add_argument("--max-bytes", type=int, default=10 * 1024 * 1024)
    ap.add_argument("--cache", type=Path, default=Path(".kestrel/cache"))
    ap.add_argument("--out-dir", type=Path, default=Path(".kestrel/builder_demo"))
    a = ap.parse_args(argv)
    if not a.approved:
        print(
            "Refusing: step 1 makes network calls to the Hugging Face Hub. Re-run with "
            "--approved once the user has approved it.",
            file=sys.stderr,
        )
        return 1

    from kestrel.designers import DesignContext
    from kestrel.recipes import dump_recipe, load_recipe, lock_recipe
    from kestrel.recipes.hf_client import LiveHFClient, file_sha256
    from kestrel.recipes.models import RowFormat, parse_recipe_yaml
    from kestrel.recipes.steps import read_rows, rows_sha256
    from kestrel.recipes.verifier import replay_and_verify, write_artifact

    a.out_dir.mkdir(parents=True, exist_ok=True)
    client = LiveHFClient(max_bytes=a.max_bytes)
    info = client.info(a.repo, a.revision)
    sha = info.sha
    cands = [
        f for f in info.files if f.path.startswith(f"{a.config}/") and f.path.endswith(".parquet")
    ]
    record: dict = {
        "repo_id": a.repo,
        "requested_revision": a.revision,
        "resolved_sha": sha,
        "license": info.license,
        "card_license": info.card_data.get("license"),
        "gated": info.gated,
        "private": info.private,
        "files": [f.model_dump() for f in info.files],
    }
    if len(cands) != 1 or not info.license:
        record["stopped"] = (
            f"expected exactly one parquet under {a.config}/ and a license; "
            f"found {[f.path for f in cands]} license={info.license!r}"
        )
        (a.out_dir / "step1_record.json").write_text(json.dumps(record, indent=1, default=str))
        print(record["stopped"], file=sys.stderr)
        return 2
    path = cands[0].path
    local = client.download(a.repo, sha, path, a.cache)
    rows = read_rows(local, RowFormat.PARQUET)
    record.update(
        {
            "file": path,
            "file_size": local.stat().st_size,
            "file_sha256": file_sha256(local),
            "hub_lfs_sha256": cands[0].sha256,
            "rows": len(rows),
            "columns": sorted(rows[0]) if rows else [],
            "content_sha256": rows_sha256(rows),
            "label_counts": dict(collections.Counter(str(r.get("final_decision")) for r in rows)),
            "hosts_contacted": sorted(set(client.hosts_contacted)),
            "bytes_downloaded": client.bytes_downloaded,
        }
    )
    (a.out_dir / "step1_record.json").write_text(json.dumps(record, indent=1, default=str))

    text = (HERE / "recipe.draft.yaml").read_text(encoding="utf-8")
    raw = parse_recipe_yaml(text)
    src = raw["sources"][0]
    src.update({"revision": sha, "files": [path], "license": info.license})
    pinned = a.out_dir / "recipe.pinned.yaml"
    import yaml

    pinned.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    locked = lock_recipe(load_recipe(pinned), cache_dir=a.cache, offline=True)
    locked_path = a.out_dir / "recipe.locked.yaml"
    dump_recipe(locked, locked_path)
    allow = DesignContext(pools={}, work_dir=Path(".")).license_allowlist
    res = replay_and_verify(
        locked,
        license_allowlist=allow,
        cache_dir=a.cache,
        offline=True,
        recipe_uri=str(locked_path.resolve()),
    )
    write_artifact(res.artifact, a.out_dir / "artifact.json")
    rv = res.artifact.review
    print(
        json.dumps(
            {
                k: record[k]
                for k in (
                    "resolved_sha",
                    "license",
                    "file",
                    "rows",
                    "label_counts",
                    "hosts_contacted",
                )
            },
            indent=1,
        )
    )
    print(
        f"tasks={len(res.artifact.tasks)} review={rv.status} failed={rv.failed_checks} "
        f"open={rv.open_items}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
