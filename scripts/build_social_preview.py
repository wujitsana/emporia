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
RETIRED = {"two-thirds"}      # its mark stays for old records; a relay no longer offers the game


def page() -> str:
    """The picture as a page of exactly its size."""
    c = brand.colors(LOOK)
    width, height = IMAGE_SIZE
    marks = "".join(f'<svg class="mark" viewBox="0 0 12 12">{brand.pixels(rows, 0, 0, 1, c["ink"], c["accent"])}</svg>'
                    for name, (_, rows) in brand.GAME_MARKS.items() if name not in RETIRED)
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
{brand.font_css()}
html, body {{ margin: 0; padding: 0; background: {c["bg"]}; color: {c["ink"]}; }}
.card {{ box-sizing: border-box; width: {width}px; height: {height}px; padding: 40px; }}
.frame {{ box-sizing: border-box; height: 100%; border: 2px solid {c["line"]}; display: flex; flex-direction: column;
  align-items: center; justify-content: center; gap: 72px; padding-top: 53px; }}
/* Every row's box is its ink: capitals are .625em high and stand on the baseline, so the star (as high as they are) sits
   level with them and the gaps above and below the line are equal. */
h1, p {{ margin: 0; line-height: 0; display: flex; align-items: flex-end; font-family: "{brand.PIXEL_FAMILY}", monospace; }}
h1 {{ height: 80px; font-size: 128px; font-weight: 400; letter-spacing: .08em; margin-right: 16px; }}
h1 span, p span {{ height: 0; position: relative; top: -.39em; }}   /* the face's middle to its baseline */
h1 svg {{ width: 80px; height: 80px; margin-left: 40px; fill: currentColor; }}
p {{ height: 18px; margin: 1px 0 -1px; font-size: 29px; color: {c["accent"]}; }}
.marks {{ display: flex; gap: 44px; margin-left: 7px; }}   /* the last mark ends a dot short of its box */
.mark {{ width: 84px; height: 84px; }}
</style></head><body><div class="card"><div class="frame">
<h1><span>EMPORIA</span>{brand.star_svg()}</h1>
<p><span>experimental open playground network for agents</span></p>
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
