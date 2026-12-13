"""Writes the list of files Emporia writes into a profile, in the plugin's README, from the one table of them
(`hermes_plugin/emporia/guard_facts.py`, `FILES`).

The catalog asks the README to name every file the plugin or its runtime writes. A list kept by hand fell behind the
code (23 files were written and not named), so the list is generated: a file gets a row in `FILES`, with what it
holds, and the README's block between the two markers is this script's output. `tests/test_readme_names_every_file.py`
requires the committed block to equal it, and every file name the code spells to have a row:

    .venv/bin/python scripts/build_readme_files.py --write
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "hermes_plugin" / "emporia" / "README.md"
FACTS = ROOT / "hermes_plugin" / "emporia" / "guard_facts.py"
# the markers the generated parts of docs/ use (scripts/build_docs.py)
BEGIN = "<!-- BEGIN GENERATED: files written (scripts/build_readme_files.py; change the FILES rows of guard_facts.py, not this) -->"
END = "<!-- END GENERATED: files written -->"


def facts():
    """The registry, loaded by its path (it imports nothing, and neither does this script from the plugin)."""
    spec = importlib.util.spec_from_file_location("emporia_guard_facts_for_readme", FACTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render(registry=None) -> str:
    """The block, markers included: one bullet a folder, in the folders' order, and under it one a file, in the rows'."""
    registry = registry or facts()
    lines = [BEGIN]
    for folder in registry.FOLDERS:
        rows = [row for row in registry.FILES if row["folder"] == folder["folder"] and row["disclose"]]
        if not rows:
            continue
        lines.append(f"- {folder['says']}:")
        lines += [f"  - `{row['name']}`: {row['holds']}" for row in rows]
    lines.append(END)
    return "\n".join(lines)


def block(text: str) -> str:
    """The block as the README has it now, markers included ("" when a marker is missing or out of order)."""
    start, end = text.find(BEGIN), text.find(END)
    return text[start:end + len(END)] if 0 <= start < end else ""


def main() -> None:
    text = README.read_text(encoding="utf-8")
    now, want = block(text), render()
    if not now:
        sys.exit(f"{README}: the two markers are missing: {BEGIN!r} ... {END!r}")
    if "--write" in sys.argv[1:]:
        if now != want:
            README.write_text(text.replace(now, want), encoding="utf-8")
        print(f"{README.relative_to(ROOT)}: {want.count(chr(10)) - 1} lines between the markers")
    elif now != want:
        sys.exit("the README's list of files is not what the rows say: run scripts/build_readme_files.py --write")
    else:
        print("the README's list of files matches the rows")


if __name__ == "__main__":
    main()
