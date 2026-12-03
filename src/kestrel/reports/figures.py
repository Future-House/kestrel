"""Public helpers for deterministic SVG/PNG rendering and standard publication figure sizes."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from io import StringIO
from pathlib import Path

from kestrel.reports.study import digest

STYLE = Path(__file__).with_name("publication.mplstyle")
PNG_DPI = 150

# Standard physical widths in inches (89 mm single column, 183 mm double column).
SINGLE_COLUMN_WIDTH = 3.5
DOUBLE_COLUMN_WIDTH = 7.2

FIGURE_ROLES: dict[str, tuple[float, float]] = {
    "single_column": (SINGLE_COLUMN_WIDTH, 2.6),
    "double_column": (DOUBLE_COLUMN_WIDTH, 4.2),
    "wide": (DOUBLE_COLUMN_WIDTH, 4.2),
    "two_panel": (DOUBLE_COLUMN_WIDTH, 3.6),
    "stacked": (DOUBLE_COLUMN_WIDTH, 4.4),
    "grid_2x2": (DOUBLE_COLUMN_WIDTH, 5.4),
}


def figure_size(
    role: str,
    *,
    rows: int | None = None,
    width: float | None = None,
    height: float | None = None,
) -> tuple[float, float]:
    """Return a target (width, height) in inches for a named publication layout role.

    Fixed-size roles share standard column widths so panels align without rescaling text.
    Dynamic roles (`bars`, `tall_grid`) scale height from `rows` at the double-column width.
    """
    if role in FIGURE_ROLES:
        w, h = FIGURE_ROLES[role]
    elif role == "bars":
        if rows is None or rows < 1:
            raise ValueError("Role 'bars' requires a positive rows count")
        w, h = DOUBLE_COLUMN_WIDTH, max(2.4, round(0.36 * rows + 1.1, 2))
    elif role == "tall_grid":
        if rows is None or rows < 1:
            raise ValueError("Role 'tall_grid' requires a positive rows count")
        w, h = DOUBLE_COLUMN_WIDTH, round(2.4 * rows + 0.6, 2)
    else:
        known = ", ".join(sorted((*FIGURE_ROLES, "bars", "tall_grid")))
        raise ValueError(f"Unknown figure role {role!r}; expected one of: {known}")
    return (w if width is None else float(width), h if height is None else float(height))


def font_files() -> set[Path]:
    """Return bundled DejaVu Sans font files used by Matplotlib."""
    import matplotlib as mpl

    return set(Path(mpl.get_data_path(), "fonts", "ttf").glob("DejaVuSans*.ttf"))


def renderer_versions(*, dpi: int = PNG_DPI, style_path: Path = STYLE) -> dict:
    """Return a deterministic identity mapping for the local Matplotlib rendering stack."""
    import matplotlib as mpl
    import numpy as np
    from matplotlib import font_manager, ft2font
    from PIL import __version__ as pillow_version

    return {
        "matplotlib": mpl.__version__,
        "numpy": np.__version__,
        "freetype": ft2font.__freetype_version__,
        "backend": "svg",
        "png_backend": "agg",
        "png_dpi": dpi,
        "pillow": pillow_version,
        "font": Path(font_manager.findfont("DejaVu Sans")).name,
        "style_sha256": digest(style_path),
    }


@contextmanager
def publication_style(
    *, rc: Mapping[str, object] | None = None, style_path: Path = STYLE
) -> Iterator[None]:
    """Apply Kestrel's default publication Matplotlib style inside a clean rc context."""
    import matplotlib as mpl
    from matplotlib import style

    with mpl.rc_context(rc=mpl.rcParamsDefault), style.context(str(style_path)):
        if rc:
            with mpl.rc_context(rc=dict(rc)):
                yield
        else:
            yield


def save_figure(fig: object, path: Path, *, dpi: int = PNG_DPI) -> tuple[Path, Path]:
    """Write a deterministic SVG and paired PNG at `path` (stem or `.svg` path)."""
    from matplotlib.backends.backend_svg import FigureCanvasSVG

    svg_path = path if path.suffix == ".svg" else path.with_suffix(".svg")
    png_path = svg_path.with_suffix(".png")
    buffer = StringIO()
    FigureCanvasSVG(fig).print_svg(buffer, metadata={"Date": None})
    svg = buffer.getvalue()
    # Matplotlib hashes unrounded clip geometry, even when the serialized paths match.
    ids = dict.fromkeys(re.findall(r'<clipPath id="(p[0-9a-f]+)"', svg))
    for i, key in enumerate(ids, 1):
        svg = svg.replace(f'id="{key}"', f'id="clip-{i}"').replace(
            f"url(#{key})", f"url(#clip-{i})"
        )
    svg_path.write_text(svg, encoding="utf-8")
    fig.savefig(png_path, backend="agg", dpi=dpi)
    return svg_path, png_path


__all__ = [
    "DOUBLE_COLUMN_WIDTH",
    "FIGURE_ROLES",
    "PNG_DPI",
    "SINGLE_COLUMN_WIDTH",
    "STYLE",
    "figure_size",
    "font_files",
    "publication_style",
    "renderer_versions",
    "save_figure",
]
