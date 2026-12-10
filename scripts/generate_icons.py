"""Generate the SCOPE (巡界) application icon assets.

Single source of truth for every tracked icon file: img/logo*.{png,ico,svg} and
img/logo2*.{png,ico,svg}. The mark is a paper squircle with ink viewfinder
brackets and a single signal dot.

Rendering notes
---------------
Brackets are built from three primitives per corner — a rounded horizontal arm,
a rounded vertical arm, and a quarter sector band — instead of a stroked
polyline. Stroking a polyline in Pillow leaves hairline seams where the arc
meets the arms; the sector construction is gapless and stays crisp at 16px.
Everything is drawn at 8x supersample and downsampled with LANCZOS.
"""

from __future__ import annotations

import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
IMG_DIR = ROOT / "img"

SIZES = (16, 24, 32, 48, 64, 128, 256)
SS = 8

CANVAS = 256.0
PLATE_INSET = 10.0
PLATE_RADIUS = 56.0
CORNER_R = 26.0
STROKE = 26.0
STROKE_SMALL = 34.0
DOT_R = 21.0
DOT_R_SMALL = 25.0

VARIANTS = {
    "logo": {
        "plate": (242, 244, 248),
        "glyph": (18, 20, 26),
        "dot": (255, 159, 28),
        "svg_plate_1": "#f2f4f8",
        "svg_plate_2": "#e9ecf2",
        "svg_glyph": "#12141a",
        "svg_dot": "#ff9f1c",
    },
    "logo2": {
        "plate": (11, 12, 16),
        "glyph": (255, 255, 255),
        "dot": (255, 158, 28),
        "svg_plate_1": "#12141c",
        "svg_plate_2": "#07080c",
        "svg_glyph": "#ffffff",
        "svg_dot": "#ff9e1c",
    },
}

# (arm_start, corner_entry, corner_centre, corner_exit, arm_end) in the 256 canvas.
BRACKETS = (
    ((99.0, 46.0), (74.0, 46.0), (74.0, 72.0), (48.0, 72.0), (48.0, 97.0)),
    ((157.0, 46.0), (182.0, 46.0), (182.0, 72.0), (208.0, 72.0), (208.0, 97.0)),
    ((99.0, 210.0), (74.0, 210.0), (74.0, 184.0), (48.0, 184.0), (48.0, 159.0)),
    ((157.0, 210.0), (182.0, 210.0), (182.0, 184.0), (208.0, 184.0), (208.0, 159.0)),
)

# Literal vector source, kept in sync with BRACKETS by hand (readable + editable).
SVG_ARMS = (
    "M99 46H74a26 26 0 0 0-26 26v25",
    "M157 46h25a26 26 0 0 1 26 26v25",
    "M99 210H74a26 26 0 0 1-26-26v-25",
    "M157 210h25a26 26 0 0 0 26-26v-25",
)


def _stroke_for(size: int) -> tuple[float, float]:
    """(stroke width, dot radius) tuned per size bucket for small-size legibility."""
    return (STROKE, DOT_R) if size >= 48 else (STROKE_SMALL, DOT_R_SMALL)


def _draw_bracket(draw: ImageDraw.ImageDraw, spec, k: float, w: float, fill) -> None:
    arm_s, entry, centre, exit_, arm_e = spec
    radius = w / 2.0

    x0 = min(arm_s[0], entry[0]) * k - radius
    x1 = max(arm_s[0], entry[0]) * k + radius
    y0 = entry[1] * k - radius
    y1 = entry[1] * k + radius
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill)

    ya = min(exit_[1], arm_e[1]) * k - radius
    yb = max(exit_[1], arm_e[1]) * k + radius
    xa = exit_[0] * k - radius
    xb = exit_[0] * k + radius
    draw.rounded_rectangle([xa, ya, xb, yb], radius=radius, fill=fill)

    cx, cy = centre[0] * k, centre[1] * k
    r_mid = CORNER_R * k
    r_out = r_mid + radius
    r_in = r_mid - radius

    a_entry = math.degrees(math.atan2(entry[1] - centre[1], entry[0] - centre[0])) % 360.0
    a_exit = math.degrees(math.atan2(exit_[1] - centre[1], exit_[0] - centre[0])) % 360.0
    delta = (a_exit - a_entry) % 360.0
    start = a_entry if abs(delta - 90.0) < 1.0 else a_exit

    draw.pieslice(
        [cx - r_out, cy - r_out, cx + r_out, cy + r_out],
        start,
        start + 90.0,
        fill=fill,
    )
    if r_in > 0:
        draw.ellipse(
            [cx - r_in, cy - r_in, cx + r_in, cy + r_in],
            fill=None,
            outline=None,
        )
        # punch the inner disc back to plate colour; caller paints it after
        return r_in


def _render(size: int, variant: dict) -> Image.Image:
    px = size * SS
    k = px / CANVAS
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    inset = PLATE_INSET * k
    plate_rgba = variant["plate"] + (255,)
    draw.rounded_rectangle(
        [inset, inset, px - inset, px - inset],
        radius=PLATE_RADIUS * k,
        fill=plate_rgba,
    )

    stroke, dot_r = _stroke_for(size)
    w = stroke * k
    glyph_rgba = variant["glyph"] + (255,)

    for spec in BRACKETS:
        r_in = _draw_bracket(draw, spec, k, w, glyph_rgba)
        if r_in:
            cx, cy = spec[2][0] * k, spec[2][1] * k
            draw.ellipse(
                [cx - r_in, cy - r_in, cx + r_in, cy + r_in],
                fill=plate_rgba,
            )

    c = 128.0 * k
    rr = dot_r * k
    draw.ellipse([c - rr, c - rr, c + rr, c + rr], fill=variant["dot"] + (255,))
    return img.resize((size, size), Image.LANCZOS)


def _png_to_ico(png_paths: list[Path], ico_path: Path) -> None:
    entries, blobs = [], []
    offset = 6 + 16 * len(png_paths)
    for path in png_paths:
        data = path.read_bytes()
        blobs.append(data)
        size = int(path.stem.rsplit("-", 1)[-1])
        dim = 0 if size >= 256 else size
        entries.append(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    ico_path.write_bytes(
        struct.pack("<HHH", 0, 1, len(png_paths)) + b"".join(entries) + b"".join(blobs)
    )


def _write_svg(path: Path, stem: str, variant: dict) -> None:
    arms = "\n".join('    <path d="' + a + '"/>' for a in SVG_ARMS)
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="plate-__STEM__" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{variant["svg_plate_1"]}"/>
      <stop offset="1" stop-color="{variant["svg_plate_2"]}"/>
    </linearGradient>
  </defs>
  <rect x="10" y="10" width="236" height="236" rx="56" fill="url(#plate-__STEM__)"/>
  <g fill="none" stroke="{variant["svg_glyph"]}" stroke-width="26"
     stroke-linecap="round" stroke-linejoin="round">
{arms}
  </g>
  <circle cx="128" cy="128" r="21" fill="{variant["svg_dot"]}"/>
</svg>
'''
    path.write_text(svg.replace("__STEM__", stem), encoding="utf-8")


def main() -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    for stem, variant in VARIANTS.items():
        png_paths = []
        for size in SIZES:
            png_path = IMG_DIR / f"{stem}-{size}.png"
            _render(size, variant).save(png_path, "PNG", optimize=True)
            png_paths.append(png_path)
        _render(256, variant).save(IMG_DIR / f"{stem}.png", "PNG", optimize=True)
        _png_to_ico(png_paths, IMG_DIR / f"{stem}.ico")
        _write_svg(IMG_DIR / f"{stem}.svg", stem, variant)


if __name__ == "__main__":
    main()
