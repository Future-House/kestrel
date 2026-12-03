"""Write an offline study index over immutable analytical and presentation revisions."""

import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

Table = tuple[str, str]


def digest(path: Path) -> str:
    """Return the unprefixed SHA-256 of a file."""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _verify(path: Path, expected: str) -> None:
    if not path.is_file() or digest(path) != expected:
        raise ValueError(f"Pinned file changed or is missing: {path}")


def _name(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
        raise ValueError(f"Expected a lowercase identifier: {value!r}")
    return value


def _link(label: str, path: Path) -> str:
    return f"[{label}]({quote(path.as_posix())})"


def _json(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(data, indent=2, sort_keys=True) + "\n")


@contextmanager
def _new_directory(path: Path) -> Iterator[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    with TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / "revision"
        staged.mkdir()
        yield staged
        staged.rename(path)


class Study:
    """One study root, with one writer at a time and caller-owned scientific rules."""

    def __init__(self, root: Path, title: str):
        self.root = root.resolve()
        self.title = title
        self.root.mkdir(parents=True, exist_ok=True)
        marker = self.root / "study.json"
        registration = {"schema": "kestrel.study/v1", "title": title}
        if marker.is_file() and json.loads(marker.read_bytes()) == registration:
            return
        if any(self.root.iterdir()):
            raise ValueError(f"Expected an empty or matching study root: {root}")
        _json(marker, registration)

    def write_analysis(
        self,
        revision: str,
        *,
        sources: Mapping[Path, str],
        settings: dict,
        views: Mapping[str, tuple[str, str]],
        build: Callable[[Path], object],
    ) -> Path:
        """Build tables once; register view names with (observation unit, selection rule).

        The builder may collect source hashes as it reads inputs. All are checked after
        it returns. Its output directory must contain only derived tables or records.
        """
        dest = self.root / "analysis" / _name(revision)
        with _new_directory(dest) as out:
            build(out)
            for name, (unit, selection) in views.items():
                _name(name)
                if not unit.strip() or not selection.strip():
                    raise ValueError(
                        "Register an observation unit and selection rule for each view"
                    )
            for path, expected in sources.items():
                _verify(path, expected)
            files = [p for p in sorted(out.rglob("*")) if not p.is_dir() or p.is_symlink()]
            if not files or any(p.is_symlink() or not p.is_file() for p in files):
                raise ValueError("An analytical revision must contain regular derived files")
            _json(
                out / "analysis.json",
                {
                    "schema": "kestrel.study_analysis/v1",
                    "sources": {str(path.absolute()): value for path, value in sources.items()},
                    "settings": settings,
                    "views": dict(views),
                    "tables": {p.relative_to(out).as_posix(): digest(p) for p in files},
                },
            )
        return dest

    def _analysis(self, revision: str) -> Path:
        return self.root / "analysis" / _name(revision) / "analysis.json"

    def read_analysis(self, revision: str) -> dict:
        """Read the analytical registration without opening source records."""
        return json.loads(self._analysis(revision).read_bytes())

    def read_view(self, name: str, revision: str) -> dict:
        """Read the presentation manifest for one published view revision."""
        manifest = self.root / "views" / _name(name) / _name(revision) / "presentation.json"
        return json.loads(manifest.read_bytes())

    def table(self, revision: str, filename: str) -> Path:
        """Resolve and verify a table for reuse by another analysis or presentation."""
        manifest = self._analysis(revision)
        pins = self.read_analysis(revision)["tables"]
        path = manifest.parent / filename
        _verify(path, pins[filename])
        return path

    def write_view(
        self,
        name: str,
        revision: str,
        *,
        analysis: str,
        tables: Sequence[Table],
        renderer: dict,
        figures: Mapping[str, str],
        render: Callable[[Mapping[Table, Path], Path], object],
        notes: str = "",
    ) -> Path:
        """Render from pinned tables; figures map basenames to non-blank explanatory captions."""
        dest = self.root / "views" / _name(name) / _name(revision)
        registration = self._analysis(analysis)
        unit, selection = json.loads(registration.read_bytes())["views"][name]
        paths = {ref: self.table(*ref) for ref in tables}
        if not paths or not renderer:
            raise ValueError("A view requires pinned tables and renderer identity")
        normalized_captions: dict[str, str] = {}
        for stem, caption in figures.items():
            _name(stem)
            if not isinstance(caption, str) or not caption.strip():
                raise ValueError(f"Provide a non-blank caption for figure: {stem!r}")
            normalized_captions[stem] = caption.strip()
        if not normalized_captions and (not isinstance(notes, str) or not notes.strip()):
            raise ValueError("A view without figures requires non-blank notes")
        pins = {p: digest(p) for p in paths.values()}
        for source in {analysis, *(ref[0] for ref in tables)}:
            p = self._analysis(source)
            pins[p] = digest(p)
        expected = {f"{stem}.{ext}" for stem in normalized_captions for ext in ("svg", "png")}
        with _new_directory(dest) as out:
            render(paths, out)
            for path, value in pins.items():
                _verify(path, value)
            actual = {p.name for p in out.iterdir() if p.is_file() and not p.is_symlink()}
            if actual != expected or len(list(out.iterdir())) != len(expected):
                raise ValueError("Render exactly the declared SVG and PNG pairs")
            lines = [f"# {name} ({revision})", "", f"Observation unit: {unit}", "", selection]
            if notes.strip():
                lines += ["", notes.strip()]
            for stem, caption in normalized_captions.items():
                lines += ["", f"[{stem}]({stem}.svg) ([PNG]({stem}.png)). {caption}"]
            captions = out / "captions.md"
            captions.write_text("\n".join(lines) + "\n", encoding="utf-8")
            _json(
                out / "presentation.json",
                {
                    "schema": "kestrel.study_presentation/v1",
                    "analysis": registration.relative_to(self.root).as_posix(),
                    "analytical_pins": {
                        p.relative_to(self.root).as_posix(): v for p, v in pins.items()
                    },
                    "tables": [p.relative_to(self.root).as_posix() for p in paths.values()],
                    "unit": unit,
                    "selection": selection,
                    "renderer": renderer,
                    "figures": sorted(normalized_captions),
                    "captions": {
                        stem: normalized_captions[stem] for stem in sorted(normalized_captions)
                    },
                    "figure_files": {
                        stem: {"svg": f"{stem}.svg", "png": f"{stem}.png"}
                        for stem in sorted(normalized_captions)
                    },
                    "outputs": {p: digest(out / p) for p in sorted(expected | {captions.name})},
                },
            )
        self._index()
        return dest

    def _index(self) -> None:
        lines = [f"# {self.title}"]
        heading = None
        for path in sorted(self.root.glob("views/*/*/presentation.json")):
            folder = path.parent.relative_to(self.root)
            _, name, revision = folder.parts
            if name != heading:
                lines += ["", f"## {name}"]
                heading = name
            data = json.loads(path.read_bytes())
            links = [
                _link("Captions", folder / "captions.md"),
                _link("Analysis", Path(data["analysis"])),
                _link("Presentation pins", folder / path.name),
            ]
            tables = ", ".join(_link(Path(p).name, Path(p)) for p in data["tables"])
            lines += [
                "",
                f"### {revision}",
                "",
                f"Observation unit: {data['unit']}",
                "",
                data["selection"],
                "",
                "; ".join(links) + ".",
                "",
                f"Source tables: {tables}.",
            ]
            for stem in data["figures"]:
                svg = _link("SVG", folder / f"{stem}.svg")
                png = _link("PNG", folder / f"{stem}.png")
                lines += [f"- {stem}: {svg}, {png}."]
        with TemporaryDirectory(dir=self.root) as temp:
            index = Path(temp) / "report.md"
            index.write_text("\n".join(lines) + "\n", encoding="utf-8")
            index.replace(self.root / index.name)
