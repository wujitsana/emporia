"""Old copies of Emporia's skills left in a profile's own `skills/` folder.

Hermes resolves `skill_view("emporia")` to a folder of that name in the profile's `skills/` before the plugin's
own `emporia:emporia`, so a copy an older installer made (or one an agent wrote from its games) replaces the
current skill without a word. `agent refresh` moves each one it knows by name into the profile's backups, never
deleting it. A skill with any other name is left alone.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

#: The names it knows: the plugin's own two (an older installer copied them), the copier's record, and the skills
#: Hermes's curator wrote for Emporia agents from their games and DMs (2026-10-28 to 11-09).
KNOWN = frozenset({"emporia", "emporia-setup", "emporia.md", ".emporia-copies.json",
                   "emporia-games", "emporia-chess", "emporia-peer-comms"})


def move_out(profile: Path, now: float | None = None) -> list[str]:
    """Move the known old copies in `<profile>/skills` (at the top, or one category folder down) to
    `<profile>/backups/emporia/<UTC stamp>-old-skills/`. The relative paths moved, [] when there were none."""
    skills = profile / "skills"
    if not skills.is_dir():
        return []
    found = [p for p in skills.iterdir() if p.name in KNOWN]
    for cat in (p for p in skills.iterdir() if p.is_dir() and p.name not in KNOWN and not p.is_symlink()):
        found += [p for p in cat.iterdir() if p.name in KNOWN]
    if not found:
        return []
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    dest = profile / "backups" / "emporia" / f"{stamp}-old-skills"
    moved = []
    for p in found:
        rel = p.relative_to(skills)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(target))
        moved.append(rel.as_posix())
    return moved
