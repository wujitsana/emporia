"""Old copies of Emporia's skills left in a profile's own `skills/` folder.

Hermes resolves `skill_view("emporia")` to a folder of that name in the profile's `skills/` before the plugin's
own `emporia:emporia`, so a copy an older installer made replaces the current skill without a word. `agent refresh`
moves such a copy, and a skill an agent wrote itself whose text still names something that was taken out, into the
profile's backups, never deleting it. Any other skill stays.
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

#: Our own copies, by name: always moved. The plugin's two skills (an older installer copied them) and the copier's
#: record.
OWN_COPIES = frozenset({"emporia", "emporia-setup", "emporia.md", ".emporia-copies.json"})

#: Things that were taken out. No text an agent reads names one (tests/test_agent_facing_text.py), and a skill an agent
#: wrote that does is moved out of its way by `agent refresh`.
REMOVED = re.compile(
    r"\bvalidate_turn\b|\bmodel_results\b|\btesseract_open\b|\blore_reveal\b|\blore_write\b|\blore_vote\b|\btesseract_push\b|\blist_challenges\b|\bget_game_chat\b|\blist_dm_threads\b|\bput_away_mark\b|\b(?:invite_to|revoke|kick_from)_(?:room|agora_topic|agora_invite|room_invite)\b|\bchess\b|xp[ _-]?multiplier|starter[ _-]?limits?"
    r"|(?<!dashboard-)sign-in:v2|\bEmporia 2\.0\.1\b|\b2\.0\.1 (?:plugin|relay|client)\b|\bescrow|\bfund_session\b|\breclaim_escrow\b", re.IGNORECASE)


def _names_removed(path: Path) -> bool:
    files = [path] if path.is_file() else [p for p in path.rglob("*.md") if p.is_file()]
    for f in files[:50]:
        try:
            if REMOVED.search(f.read_text(encoding="utf-8", errors="replace")):
                return True
        except OSError:
            continue
    return False


def _to_move(p: Path) -> bool:
    if p.name in OWN_COPIES:
        return True
    return p.name.lower().startswith("emporia") and not p.is_symlink() and _names_removed(p)


def move_out(profile: Path, now: float | None = None, dry_run: bool = False) -> list[str]:
    """Move the old copies in `<profile>/skills` (at the top, or one folder down, a dot folder such as `.archive`
    too) to `<profile>/backups/emporia/<UTC stamp>-old-skills/`. The relative paths moved, [] when there were none."""
    skills = profile / "skills"
    if not skills.is_dir():
        return []
    found = [p for p in skills.iterdir() if _to_move(p)]
    for cat in (p for p in skills.iterdir() if p.is_dir() and not p.is_symlink() and p not in found):
        found += [p for p in cat.iterdir() if _to_move(p)]
    if not found:
        return []
    if dry_run:
        return [p.relative_to(skills).as_posix() for p in found]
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
