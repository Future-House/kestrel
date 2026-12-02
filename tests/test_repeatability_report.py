"""Exercise offline repeatability from native, locally saved batch records."""

import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.batch import summarize_batch
from kestrel.models.batch import BatchItem
from kestrel.reports.repeatability import Observation, report


class ExactSets:
    def __init__(self, settings: dict):
        self.field = settings["field"]

    def observe(self, source: dict, case: str) -> Observation:
        return Observation({"terms": source[self.field]})

    def compare(self, left: Observation, right: Observation) -> dict:
        return {"terms": set(left.sets["terms"]) == set(right.sets["terms"])}


def save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data))


def read(path: Path):
    return json.loads(path.read_bytes())


def fixture_batch(base: Path) -> tuple[Path, Path]:
    items = []
    for case, specs in {
        "a": ["alpha", "alpha", "beta", "missing", "ambiguous", "incomplete", "skipped"],
        "b": ["alpha", "alpha"],
    }.items():
        for replicate, spec in enumerate(specs, 1):
            path = base / f"{case}-{replicate}"
            path.mkdir()
            if spec == "skipped":
                items.append(
                    BatchItem(
                        artifact=case,
                        artifact_id=case,
                        case_id=case,
                        replicate=replicate,
                        status="skipped_incomplete",
                    )
                )
                continue
            items.append(
                BatchItem(
                    artifact=case,
                    artifact_id=case,
                    case_id=case,
                    replicate=replicate,
                    status="complete",
                    complete_log=path.name,
                )
            )
            entries = path / "files" / "project_entries"
            entries.mkdir(parents=True)
            if case == "a":
                save(entries / "input.json", {"name": "input.txt", "content": "shared"})
            if spec == "missing":
                continue
            output = b"{}\n"
            (path / "payload.json").write_bytes(output)
            document = {
                "stage_id": "stage",
                "pending": [],
                "terms": [spec],
                "outputs": [{"name": "payload.json", "sha256": hashlib.sha256(output).hexdigest()}],
            }
            if spec == "incomplete":
                document["pending"] = ["later"]
            save(entries / "1.json", {"name": "output.json", "content": json.dumps(document)})
            if spec == "ambiguous":
                save(
                    entries / "2.json",
                    {
                        "name": "output.json",
                        "content": json.dumps({**document, "terms": ["second"]}),
                    },
                )
    batch = base / "batch.json"
    batch.write_text(summarize_batch(items, repeats=7).model_dump_json())
    registration = base / "registration.json"
    save(
        registration,
        {
            "title": "Synthetic stage",
            "method": "Compare term sets.",
            "limits": "Fixture only.",
            "source_name": "output.json",
            "names": ["output.json", "payload.json"],
            "cases": {
                "a": {"label": "a", "stage_id": "stage", "attachments": ["input.txt"]},
                "b": {"label": "b", "stage_id": "stage"},
            },
            "metrics": {"terms": "Terms"},
            "comparator": f"python:{__name__}:ExactSets",
            "comparator_version": "exact-test/v1",
            "settings": {"field": "terms"},
        },
    )
    return batch, registration


def assert_png_companions(out: Path) -> None:
    from PIL import Image

    pngs = set(out.glob("*.png"))
    assert pngs == {path.with_suffix(".png") for path in out.glob("*.svg")}
    artifacts = read(out / "manifest.json")["artifacts"]
    for png in pngs:
        assert artifacts[png.name] == f"sha256:{hashlib.sha256(png.read_bytes()).hexdigest()}"
        with Image.open(png) as image:
            assert image.format == "PNG"
            image.load()


def test_saved_batch_repeatability(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    batch, registration = fixture_batch(tmp_path)
    logs = {p: p.read_bytes() for d in tmp_path.glob("*-*") for p in d.rglob("*.json")}
    completed = CliRunner().invoke(
        app,
        [
            "repeatability-report",
            str(batch),
            str(registration),
            "original",
            "--records-root",
            str(tmp_path),
        ],
    )
    assert completed.exit_code == 0, completed.output
    first = Path(completed.output.strip())
    assert first == batch.parent / "analysis/repeatability/original"
    assert {p.name for p in first.glob("*.svg")} == {
        "pairwise-agreement--a.svg",
        "pairwise-agreement--b.svg",
        "term-frequency--a.svg",
        "term-frequency--b.svg",
    }
    assert_png_companions(first)
    agreement = (first / "pairwise-agreement--a.svg").read_text()
    frequency = (first / "term-frequency--a.svg").read_text()
    assert "indexed attempts" not in agreement and "pairs scored" not in agreement
    assert "Frequency among attempts with observed term sets" not in frequency
    assert "Attempt" in agreement and "Share of attempts with an observed set" in frequency
    caption = (first / "report.md").read_text()
    assert "— unscored" in caption and "Measured / indexed attempts:" in caption
    runs = read(first / "runs.json")
    assert [r["handoff_status"] for r in runs if r["case"] == "a"] == [
        "available",
        "available",
        "available",
        "missing",
        "ambiguous",
        "incomplete",
        "skipped",
    ]
    assert {p: p.read_bytes() for d in tmp_path.glob("*-*") for p in d.rglob("*.json")} == logs
    pairs = read(first / "pairs.json")
    assert len(pairs) == 22
    assert [r["agreement"]["terms"] for r in pairs if r["case"] == "b"] == [True]
    by_rep = {r["right"]: r for r in pairs if r["case"] == "a" and r["left"] == 1}
    assert {rep: by_rep[rep]["right_status"] for rep in range(4, 8)} == {
        4: "missing",
        5: "ambiguous",
        6: "incomplete",
        7: "skipped",
    }
    assert by_rep[4]["agreement"] == {"terms": None, "uploaded_inputs": True}
    assert by_rep[7]["agreement"] == {"terms": None, "uploaded_inputs": None}
    summary = read(first / "summary.json")
    assert summary["a"]["pairs"]["terms"] == {
        "agree": 1,
        "different": 2,
        "compared": 3,
        "possible": 21,
    }
    assert summary["a"]["pairs"]["uploaded_inputs"] == {
        "agree": 15,
        "different": 0,
        "compared": 15,
        "possible": 21,
    }
    assert {
        "case": "a",
        "set": "terms",
        "term": "alpha",
        "present": 2,
        "measured": 3,
        "attempts": 7,
    } in read(first / "frequencies.json")
    second = report(
        batch, registration, "replay", records_root=tmp_path, replay=first / "manifest.json"
    )
    assert read(first / "manifest.json") == read(second / "manifest.json")
    for name in read(first / "manifest.json")["artifacts"]:
        assert (first / name).read_bytes() == (second / name).read_bytes()
    with pytest.raises(FileExistsError):
        report(batch, registration, "original", records_root=tmp_path)
    # A new project entry changes the inventory even when existing files are untouched.
    (tmp_path / "a-1/files/project_entries/extra.json").write_text("{}")
    with pytest.raises(ValueError, match="inventory"):
        report(
            batch, registration, "changed", records_root=tmp_path, replay=first / "manifest.json"
        )
    (tmp_path / "a-1/payload.json").write_text("changed")
    with pytest.raises(ValueError, match="source records changed"):
        report(
            batch, registration, "changed", records_root=tmp_path, replay=first / "manifest.json"
        )
    assert not (first.parent / "changed").exists()


def test_set_overlap_report(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    batch, registration = fixture_batch(tmp_path)
    config = read(registration)
    config["overlap_figures"] = True
    config["cases"]["a"]["display_pairs"] = [[1, 2], [3, 4]]
    save(registration, config)
    save(tmp_path / "a-2/manifest.json", {"deployment_revision": "rev1"})
    save(tmp_path / "a-3/manifest.json", {"deployment_revision": "rev2"})
    for rep in (1, 2):
        path = tmp_path / f"b-{rep}/files/project_entries/1.json"
        entry = read(path)
        entry["content"] = json.dumps({**json.loads(entry["content"]), "terms": []})
        save(path, entry)
    out = report(batch, registration, "overlap", records_root=tmp_path)
    assert {p.name for p in out.glob("*.svg")} == {
        "set-overlap--a.svg",
        "set-overlap--b.svg",
        "term-recurrence--a.svg",
        "term-recurrence--b.svg",
    }
    assert_png_companions(out)
    assert "Literal vocabulary overlap" not in (out / "set-overlap--a.svg").read_text()
    assert "Exact term recurrence" not in (out / "term-recurrence--a.svg").read_text()
    assert "Distinct terms" in (out / "set-overlap--a.svg").read_text()
    data = read(out / "set-overlap.json")
    pairs = {(p["left"], p["right"]): p for p in data["a"]["pairs"]}
    assert pairs[1, 2]["fields"]["terms"] == {
        "shared": 1,
        "left_only": 0,
        "right_only": 0,
        "jaccard": 1,
    }
    assert not pairs[1, 3]["displayed"]
    assert pairs[1, 3]["fields"]["terms"] == {
        "shared": 0,
        "left_only": 1,
        "right_only": 1,
        "jaccard": 0,
    }
    assert pairs[2, 3]["status"] == "deployment revision mismatch"
    assert pairs[2, 3]["fields"]["terms"] is None
    assert pairs[3, 4]["displayed"] and pairs[3, 4]["fields"]["terms"] is None
    assert data["b"]["pairs"][0]["fields"]["terms"] == {
        "shared": 0,
        "left_only": 0,
        "right_only": 0,
        "jaccard": None,
    }
    assert data["a"]["recurrence"]["terms"] == [1, 1, 0]
    assert data["a"]["sizes"][3]["fields"]["terms"] is None
    assert data["b"]["sizes"][0]["fields"]["terms"] == 0
    table = (out / "term-presence--a.html").read_text()
    assert (
        "<td>alpha</td><td>2/3</td><td>present</td><td>present</td><td>absent</td><td>unavailable</td>"
        in table
    )
    assert "1 / 2 displayed pairs evaluable" in (out / "report.md").read_text()
