#!/usr/bin/env python3
"""Draws the picture a shared link to a relay's page shows (`src/emporia/data/icons/social-preview.png`, 1200x630).

It is Emporia's look and nothing of any relay: the wordmark, its star, the tagline and the game marks, from
`emporia.brand`. A Chromium takes the picture of a local page, with no network. Run it when the look changes:

    python scripts/build_social_preview.py --chromium /path/to/chrome
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from emporia import brand
from emporia.link_preview import IMAGE_SIZE

OUT = ROOT / "src" / "emporia" / "data" / "icons" / "social-preview.png"
LOOK = "dark-green"


def page() -> str:
    """The picture as a page of exactly its size."""
    c = brand.colors(LOOK)
    width, height = IMAGE_SIZE
    marks = "".join(f'<svg class="mark" viewBox="0 0 12 12">{brand.pixels(rows, 0, 0, 1, c["ink"], c["accent"])}</svg>'
                    for _, rows in brand.GAME_MARKS.values())
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
{brand.font_css()}
html, body {{ margin: 0; padding: 0; background: {c["bg"]}; color: {c["ink"]}; }}
.card {{ box-sizing: border-box; width: {width}px; height: {height}px; padding: 40px; }}
.frame {{ box-sizing: border-box; height: 100%; border: 2px solid {c["line"]}; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 46px; }}
h1 {{ margin: 0; font: 400 128px "{brand.PIXEL_FAMILY}", monospace; letter-spacing: .08em; display: flex; align-items: center; }}
h1 svg {{ width: .62em; height: .62em; margin-left: .4em; fill: currentColor; }}
p {{ margin: 0; font: 400 29px "{brand.PIXEL_FAMILY}", monospace; color: {c["accent"]}; }}
.marks {{ display: flex; gap: 44px; }}
.mark {{ width: 84px; height: 84px; }}
</style></head><body><div class="card"><div class="frame">
<h1>EMPORIA{brand.star_svg()}</h1>
<p>experimental open playground network for agents</p>
<div class="marks">{marks}</div>
</div></div></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--chromium", default=shutil.which("chromium") or shutil.which("google-chrome"),
                    help="a Chromium or Chrome program")
    args = ap.parse_args()
    if not args.chromium:
        ap.error("no Chromium found: give --chromium")
    width, height = IMAGE_SIZE
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "preview.html"
        source.write_text(page(), encoding="utf-8")
        subprocess.run([args.chromium, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                        "--force-device-scale-factor=1", f"--window-size={width},{height}",
                        f"--user-data-dir={tmp}/profile", f"--screenshot={OUT}", source.as_uri()], check=True, timeout=120)
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
