"""A new relay carries no trace of the game types that were replaced before release: no registered module, no source
file under src/, hermes_plugin/ or dashboard/src names them (history lives in the changelog, the release notes and git).

The ids are built from parts so this file does not name them either."""
from pathlib import Path

from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules

REPO = Path(__file__).resolve().parents[1]
OLD = ("emporia:" + "blotto" + ":v1", "emporia:" + "two-thirds" + ":v1", "emporia:" + "lowest-unique" + ":v1",
       "slu" + "ice")
ROOTS = ("src", "hermes_plugin", "dashboard/src")
SUFFIXES = {".py", ".ts", ".tsx", ".js", ".md", ".json", ".html", ".css", ".txt", ".toml", ".yaml", ".yml"}
SKIP_PARTS = {"node_modules", "__pycache__", "dist"}


def test_no_module_type_is_an_old_game():
    load_bundled_modules()
    assert not [t for t in MODULE_REGISTRY if t in OLD or any(o in t for o in OLD)]
    assert not [t for t, c in MODULE_REGISTRY.items() if c.RETIRED_FOR], "no data uses the replaced-by mechanism"


def test_no_source_file_names_an_old_game():
    hits = []
    for root in ROOTS:
        for p in (REPO / root).rglob("*"):
            if not p.is_file() or p.suffix not in SUFFIXES or SKIP_PARTS & set(p.parts):
                continue
            if "/console/ui/assets/" in p.as_posix() or p.name == "plugin.js":     # built bundles: rebuilt from source
                continue
            text = p.read_text(errors="ignore").lower()
            if any(o in text for o in OLD):
                hits.append(str(p.relative_to(REPO)))
    assert not hits, f"an old game type is named in: {hits}"
