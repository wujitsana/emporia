"""Write the one version into every file that must carry it as a literal.

    python scripts/stamp_version.py 2.1.4      # set the source and every literal copy
    python scripts/stamp_version.py            # print what each place says now

The source is `src/emporia/__init__.py` (`__version__`). The copies that cannot import it are `pyproject.toml`,
`hermes_plugin/emporia/plugin.yaml`, `hermes_plugin/emporia/dashboard/manifest.json` and `docs/catalog/emporia.yaml`.
tests/test_version_single.py asserts that all of them equal the source. The built bundles (the tab, the Desktop page)
bake in plugin.yaml's version at build time: after stamping, run `npm run build:plugin` in dashboard/ (in a clean
worktree, per the release protocol); tests/test_dashboard_plugin.py fails until the bundles match.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# (file, pattern with one group around the number, regex flags)
PLACES = [
    ("src/emporia/__init__.py", r'^__version__ = "([^"]+)"', re.M),
    ("pyproject.toml", r'^version = "([^"]+)"', re.M),
    ("hermes_plugin/emporia/plugin.yaml", r'^version:\s*"?([^\s"#]+)', re.M),
    ("hermes_plugin/emporia/dashboard/manifest.json", r'^\s*"version":\s*"([^"]+)"', re.M),
    ("docs/catalog/emporia.yaml", r'^version:\s*"?([^\s"#]+)', re.M),
]


def read(rel: str, pattern: str, flags: int) -> str:
    m = re.search(pattern, (ROOT / rel).read_text(), flags)
    if not m:
        raise SystemExit(f"{rel}: no version line found")
    return m.group(1)


def stamp(version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"not a version: {version!r}")
    for rel, pattern, flags in PLACES:
        read(rel, pattern, flags)    # every place must be found before any is written
    for rel, pattern, flags in PLACES:
        path = ROOT / rel
        text = path.read_text()
        m = re.search(pattern, text, flags)
        path.write_text(text[:m.start(1)] + version + text[m.end(1):])


if __name__ == "__main__":
    if len(sys.argv) > 2:
        raise SystemExit(__doc__)
    if len(sys.argv) == 2:
        stamp(sys.argv[1])
        print("now rebuild the bundles: npm run build:plugin in dashboard/ (they carry plugin.yaml's version)", file=sys.stderr)
    for rel, pattern, flags in PLACES:
        print(f"{rel}: {read(rel, pattern, flags)}")
