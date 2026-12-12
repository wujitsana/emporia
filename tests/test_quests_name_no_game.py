"""The quest engine, the quest functions and the quest book import no game module and list no game's id: a game
declares what the quests need of it (`QUEST_KIND`, `quest_facts`, ...; docs/adding-a-game.md)."""
import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "emporia"
QUEST_FILES = ("quest_engine.py", "quests.py", "quest_book.py")


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


def test_no_quest_file_imports_a_game_module():
    for name in QUEST_FILES:
        bad = sorted(n for n in _imports(SRC / name) if n == "emporia.modules" or n.startswith("emporia.modules."))
        assert not bad, f"{name} imports a game module: {bad}"


def test_the_quest_engine_lists_no_game_id():
    ids = re.findall(r"emporia:[a-z0-9-]+:v\d+", (SRC / "quest_engine.py").read_text())
    assert not ids, f"quest_engine.py names games: {sorted(set(ids))}"


def test_the_quest_functions_and_book_name_only_the_games_their_quests_are_about():
    """A quest condition says which game it is about (`module: ...`); a list of set plays is never written out. The
    versions of the one game a quest is about may be listed together (Spillway v1 and v2 are one game)."""
    for name in ("quests.py", "quest_book.py"):
        for line in (SRC / name).read_text().splitlines():
            code = line.split("#", 1)[0]
            games = set(re.findall(r"emporia:([a-z0-9-]+):v\d+", code))
            assert len(games) <= 1, f"{name} lists games: {line.strip()}"
