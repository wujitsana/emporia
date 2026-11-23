"""The portable skill (`SKILL.md` and its `references/`) for a host that reads skills, found from the install.

The source is `skills/portable/emporia/` in a checkout. A wheel carries it as the package data folder
`emporia/portable_skill/` (the `pyproject.toml` `force-include` line), so `pip install git+...` users have it too.
"""
from __future__ import annotations

import shutil
from importlib import resources
from pathlib import Path

PACKAGED = "skill_files/portable"     # where the wheel puts skills/portable/emporia (pyproject force-include)
SKILL_FILE = "SKILL.md"
CHECKOUT = Path(__file__).resolve().parents[2] / "skills" / "portable" / "emporia"
NOT_FOUND = "the portable skill (skills/portable/emporia/SKILL.md in the Emporia repository)"


def skill_dir() -> Path | None:
    """The folder holding `SKILL.md`: the installed package's copy, else a checkout's, else None."""
    candidates = (Path(str(resources.files("emporia") / PACKAGED)), CHECKOUT)
    return next((d for d in candidates if (d / SKILL_FILE).is_file()), None)


def where() -> str:
    """Words for a hint: the real path of `SKILL.md` on this machine, or where it lives upstream."""
    folder = skill_dir()
    return str(folder / SKILL_FILE) if folder else NOT_FOUND


def copy_to(dest: Path) -> Path:
    """Copy the skill (with its references) into `dest`, which must not exist; returns `dest`. Raises
    FileNotFoundError when this install has no copy of it."""
    folder = skill_dir()
    if folder is None:
        raise FileNotFoundError(NOT_FOUND)
    dest = Path(dest).expanduser()
    if dest.exists():
        raise FileExistsError(f"{dest} exists: pick a new folder, nothing was overwritten")
    shutil.copytree(folder, dest)
    return dest
