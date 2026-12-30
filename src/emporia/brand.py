"""Emporia's look, in one place: the dashboard's colors, the wordmark's pixel face, the pixel star and the game marks.

The result card (`result_card`) and the replay page (`replay_page`) draw from here, and the front page takes its font
from here. The colors are the dashboard's own looks (data/card_looks.json, written by the dashboard's theme build), so
a card made from the dashboard's command matches the dashboard it was copied from. The game marks are the dashboard's
12×12 drawings (dashboard/src/badges/glyphs.ts, `GAME_*`); tests/test_brand.py holds the two copies equal.
"""

from __future__ import annotations

import base64
import functools
from pathlib import Path

#: The two signal colors a dark look shows (a light one writes them in its ink, with the words that say them).
WARN, BAD = "#f5c518", "#ff5a5a"

LOOKS_FILE = Path(__file__).parent / "data" / "card_looks.json"


@functools.lru_cache(maxsize=1)
def _looks() -> dict:
    """The dashboard's looks (`npm run build:theme` writes them from dashboard/src/theme/cardLooks.ts)."""
    import json
    return json.loads(LOOKS_FILE.read_text(encoding="utf-8"))


def looks() -> list[str]:
    """Every look's name, `<theme>-<tint>` (light, pastel, vivid, dark × the dashboard's seven tints)."""
    return list(_looks()["looks"])


def default_look() -> str:
    return str(_looks()["default"])


def _mix(a: str, b: str, share: float) -> str:
    """`share` of color a laid over color b."""
    x, y = (int(a[i:i + 2], 16) for i in (1, 3, 5)), (int(b[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(p * share + q * (1 - share)):02x}" for p, q in zip(x, y, strict=True))


def colors(look: str = "") -> dict[str, str]:
    """A look's colors for a card or a page: the dashboard's page, panel, line, ink and accent, and what a card adds
    from them (a dimmed ink; the warning and failure colors, which only a dark look shows in yellow and red). An
    unknown name gets the default look."""
    table = _looks()["looks"]
    name = look if look in table else default_look()
    c = dict(table[name])
    dark = name.startswith("dark-")
    c["dim"] = _mix(c["ink"], c["bg"], 0.68)
    c["warn"] = WARN if dark else c["ink"]
    c["bad"] = BAD if dark else ("#b3261e" if name.startswith(("light-", "pastel-")) else c["ink"])
    c["name"] = name
    return c


#: The wordmark's font family, as `font_css` names it.
PIXEL_FAMILY = "EmporiaPixel"


@functools.lru_cache(maxsize=1)
def font_css() -> str:
    """The wordmark's pixel face (Silkscreen, SIL OFL 1.1: static/OFL-Silkscreen.txt) as one @font-face rule with the font
    inlined, so a page or a card needs no second file. Empty if the file is missing: text falls back to mono."""
    try:
        data = (Path(__file__).parent / "static" / "Silkscreen-Regular.woff2").read_bytes()
    except OSError:
        return ""
    return (f'@font-face{{font-family:"{PIXEL_FAMILY}";font-display:swap;'
            f'src:url(data:font/woff2;base64,{base64.b64encode(data).decode()}) format("woff2")}}\n')


#: The star after the wordmark, 7×7 ("#" filled).
STAR = (
    "...#...",
    ".#.#.#.",
    "..###..",
    "#######",
    "..###..",
    ".#.#.#.",
    "...#...",
)


def pixels(rows: tuple[str, ...] | list[str], x: float, y: float, cell: float, ink: str, accent: str = "") -> str:
    """A pixel drawing as one SVG group of squares: "#" in `ink`, "+" in `accent` (or `ink`), "." left empty. A color
    written ".name" is a class instead (for a page whose style policy allows no inline style)."""
    out = ['<g shape-rendering="crispEdges">']
    for r, row in enumerate(rows):
        for c, ch in enumerate(row):
            if ch in "#+":
                fill = accent if ch == "+" and accent else ink
                paint = f'class="{fill[1:]}"' if fill.startswith(".") else f'fill="{fill}"'
                out.append(f'<rect x="{x + c * cell:g}" y="{y + r * cell:g}" width="{cell:g}" height="{cell:g}" {paint}/>')
    out.append("</g>")
    return "".join(out)


def star_svg() -> str:
    """The star as a small inline SVG in the text's color (the front page's heading draws the same one)."""
    rects = "".join(f'<rect x="{c}" y="{r}" width="1" height="1"/>' for r, row in enumerate(STAR) for c, ch in enumerate(row)
                    if ch == "#")
    return f'<svg viewBox="0 0 7 7" shape-rendering="crispEdges" aria-hidden="true">{rects}</svg>'


# ── the game marks (dashboard/src/badges/glyphs.ts, GAME_*) ────────────────────────────────────────────────────────────
GAME_MARKS: dict[str, tuple[str, tuple[str, ...]]] = {
    "blotto": ("Blotto", (
        "......#++...", "......#+....", ".....##.....", ".....##.....", ".##..##.....", ".##..##.....",
        ".##..##..##.", ".##..##..##.", ".##..##..##.", ".##..##..##.", "++++++++++++", "............")),
    "two-thirds": ("Guess 2/3", (
        "............", ".###........", "...#.....+..", ".###....+...", ".#.....+....", ".###..+.....",
        ".....+..###.", "....+.....#.", "...+....###.", "..+.......#.", "........###.", "............")),
    "bargain": ("Bargain", (
        ".#####......", "#.....#.....", "#.#.#.#.....", "#.....#.....", ".#####......", ".#....+++++.",
        "#....+.....+", ".....+.+.+.+", ".....+.....+", "......+++++.", "..........+.", "...........+")),
    "spillway": ("Spillway", (
        ".##......##.", ".##......##.", ".##########.", ".##......##.", ".##..++..##.", ".##..++..##.",
        ".##......##.", ".##..++..##.", ".##..++..##.", ".##......##.", ".##++++++##.", "............")),
    "tesseract": ("Tesseract", (
        "#######.....", "##....##....", "#.#....##...", "#..++++++++.", "#..+...#..+.", "#..+...#..+.",
        "#..+...#..+.", "######.#..+.", ".#.+....#.+.", "..#+.....#+.", "...++++++++.", "............")),
    "liars-dice": ("Liar's dice", (
        "............", "...######...", "..#......#..", ".#........#.", ".##########.", "............",
        "..########..", "..#+....+#..", "..#......#..", "..#..++..#..", "..#+....+#..", "..########..")),
    "measure": ("Measure", (
        "............", "............", ".#####......", "..###.......", "...#........", "............",
        "#......+++.#", "#######+++##", "#......+++.#", "............", "............", "............")),
    "cv-auction": ("Auction", (
        "....####....", "...######...", "...######...", "....####....", ".....##.....", ".....##.....",
        ".....##.....", ".....##.....", "............", "..++++++++..", ".##########.", "............")),
}


def game_mark(module: object) -> tuple[str, tuple[str, ...] | None]:
    """`emporia:spillway:v1` as (its title, its 12×12 mark); a game with no mark gets its id's own word and None."""
    parts = str(module or "").split(":")
    key = parts[1] if len(parts) == 3 and parts[0] == "emporia" else str(module or "")
    if key in GAME_MARKS:
        return GAME_MARKS[key]
    word = key.replace("-", " ").replace("_", " ").strip()
    return (word[:1].upper() + word[1:] if word else "Game"), None
