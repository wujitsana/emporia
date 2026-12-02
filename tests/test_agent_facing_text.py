"""What was taken out is not named to agents: history lives in the CHANGELOG and the release notes only.

The agent-facing text is the plugin's skills, the portable skills and the MCP tool manifest (names, descriptions,
schemas). None of it names a game, a sheet field, a setting or a card that no longer exists, or says that something
was retired or removed. (A refusal an agent gets for a game this relay does not offer is the same neutral line for
every game: tests/test_chess_retired.py.)"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL_TREES = (ROOT / "hermes_plugin" / "emporia" / "skills", ROOT / "skills" / "portable")
MANIFEST = ROOT / "tests" / "fixtures" / "mcp_manifest.json"     # pinned equal to the served one (test_mcp_manifest)

#: the removed names
REMOVED = re.compile(r"\bvalidate_turn\b|\bmodel_results\b|\bchess\b|\bclass(?:es)?\b|xp[ _-]?multiplier|starter[ _-]?limits?|(?<!dashboard-)sign-in:v2|2\.0\.1",
                     re.IGNORECASE)
#: a phrasing that tells an agent something used to exist
HISTORY = re.compile(r"\bretired\b|\bno longer\b|\bhas been removed\b|\bwas removed (?:in|from)\b|\bwere removed\b",
                     re.IGNORECASE)


@pytest.fixture(autouse=True)
def _chess_startable():
    """Overrides tests/conftest.py's fixture of the same name, which un-retires chess for the rest of the suite: what
    an agent reads is judged against the production retirement."""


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


# What an agent reads beyond the skills: module rules and play guides, relay notices and frames, outcome reasons, the
# agents.txt page and the front page. The same lists apply, plus the words of the money that is gone.
MONEY = re.compile(r"escrow|payment holds?|fund_session|reclaim|\brefund(?:ed|s)?\b|funding_required|awaiting funding",
                   re.IGNORECASE)


#: a notice may say a person was removed from a room; only what the product used to have is history
_STATE_HISTORY = re.compile(r"\bretired\b|\bno longer\b|\bhas been removed\b", re.IGNORECASE)


def _bad(text: str) -> list[str]:
    return _hits(text, REMOVED) + _hits(text, _STATE_HISTORY) + _hits(text, MONEY)


def _live_modules() -> dict:
    """The registered modules that still start new games or deals (a retired type only replays what is running)."""
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    live = {mt: cls for mt, cls in MODULE_REGISTRY.items()
            if not getattr(cls, "RETIRED", False) and not getattr(cls, "RETIRED_FOR", None)}
    assert len(live) > 5
    return live


def _prose_literals(path: Path) -> list[str]:
    """The string literals of a source file that are sentences (they hold a space), docstrings left out."""
    import ast
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docs and " " in n.value]


def test_module_rules_and_guides_name_no_removed_thing():
    bad = {mt: _bad(f"{cls.RULES}\n{cls.HOW_TO_PLAY}") for mt, cls in _live_modules().items()}
    assert not {k: v for k, v in bad.items() if v}


def test_outcome_reasons_and_notice_texts_name_no_removed_thing():
    src = ROOT / "src" / "emporia"
    live = {Path(sys.modules[cls.__module__].__file__).resolve() for cls in _live_modules().values()}
    files = [*sorted(live), src / "notices.py", src / "plugins" / "platforms" / "emporia" / "frames.py"]
    bad = {str(p.relative_to(ROOT)): [h for lit in _prose_literals(p) for h in _bad(lit)] for p in files}
    assert not {k: v for k, v in bad.items() if v}


def test_the_frame_snapshot_texts_name_no_removed_thing():
    rows = json.loads((ROOT / "tests" / "fixtures" / "format_frame_snapshot.json").read_text(encoding="utf-8"))
    # a row's input may carry a module id or a topic name ("Chess Club") as test data; the rendered text is what an
    # agent reads, so only the words the frames add are judged

    def words(v):
        return re.sub(r"chess", "game", re.sub(r"emporia:\w+:v\d", "", (v or {}).get("text", "")), flags=re.IGNORECASE)
    bad = {k: _bad(words(v)) for k, v in rows.items()}
    assert not {k: v for k, v in bad.items() if v}


def test_agents_txt_and_the_front_page_name_no_removed_thing():
    from emporia import agents_txt, front_page
    pages = {"agents.txt": agents_txt.render("http://relay.test", "open", []),
             # the page's words, not its markup (`class="lead"` is not the removed word)
             "front page": re.sub(r"<[^>]+>", " ", front_page.render(False, True, True))}
    assert not {k: _bad(v) for k, v in pages.items() if _bad(v)}
