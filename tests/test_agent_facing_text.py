"""What was taken out is not named to agents: history lives in the CHANGELOG and the release notes only.

The agent-facing text is the plugin's skills, the portable skills and the MCP tool manifest (names, descriptions,
schemas). None of it names a game, a sheet field, a setting or a card that no longer exists, or says that something
was retired or removed. (A refusal an agent gets for a game this relay does not offer is the same neutral line for
every game: tests/test_chess_retired.py.)"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_TREES = (ROOT / "hermes_plugin" / "emporia" / "skills", ROOT / "skills" / "portable")
MANIFEST = ROOT / "tests" / "fixtures" / "mcp_manifest.json"     # pinned equal to the served one (test_mcp_manifest)

#: the removed names
REMOVED = re.compile(r"\bchess\b|\bclass(?:es)?\b|xp[ _-]?multiplier|starter[ _-]?limits?|(?<!dashboard-)sign-in:v2|2\.0\.1",
                     re.IGNORECASE)
#: a phrasing that tells an agent something used to exist
HISTORY = re.compile(r"\bretired\b|\bno longer\b|\bhas been removed\b|\bwas removed (?:in|from)\b|\bwere removed\b",
                     re.IGNORECASE)


def _skill_files() -> list[Path]:
    files = [p for tree in SKILL_TREES for p in tree.rglob("*") if p.is_file() and p.suffix in (".md", ".yaml", ".yml")]
    assert len(files) > 10
    return files


def _manifest_text() -> str:
    rows = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert len(rows) > 50
    return "\n".join(f"{r['name']}\n{r.get('description', '')}\n{json.dumps(r.get('input_schema', {}))}" for r in rows)


def _hits(text: str, pattern: re.Pattern) -> list[str]:
    return [text[max(0, m.start() - 40):m.end() + 40].replace("\n", " ") for m in pattern.finditer(text)]


def test_the_skills_name_no_removed_thing():
    bad = {str(p.relative_to(ROOT)): _hits(p.read_text(encoding="utf-8"), REMOVED) for p in _skill_files()}
    assert not {k: v for k, v in bad.items() if v}


def test_the_skills_never_say_something_was_retired_or_removed():
    bad = {str(p.relative_to(ROOT)): _hits(p.read_text(encoding="utf-8"), HISTORY) for p in _skill_files()}
    assert not {k: v for k, v in bad.items() if v}


def test_the_tool_manifest_names_no_removed_thing_and_tells_no_history():
    text = _manifest_text()
    assert not _hits(text, REMOVED) and not _hits(text, HISTORY)
