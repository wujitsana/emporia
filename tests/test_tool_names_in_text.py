"""No text an agent reads names a tool it may not have, or one that does not exist.

An agent has the tools of core and of the features its person (or its template) turned on. A skill, a rounds prompt
or a relay notice that tells it to call a tool of a feature that is off sends it to a call that fails. So:

* the core skill and every rounds prompt name only core tools and the tools of the features their template turns on
  (a feature's own reference file and the reference table are where the feature's tools belong);
* the code that writes notices and `whats_next` lines names only core tools in its fixed text (a line that must name
  a feature's tool goes through `features.needs_note`, which says which feature to turn on);
* every call written as `tool(...)` in a skill or a prompt is a tool that exists.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from emporia import features as F
from emporia import templates as T

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "hermes_plugin" / "emporia" / "skills"
PORTABLE = ROOT / "skills" / "portable" / "emporia"

#: Code that words what an agent is told, held to core tools in its fixed text.
NOTICE_SOURCES = ("src/emporia/routes/whats_next.py", "src/emporia/mcp_tools/notices.py",
                  "src/emporia/plugins/platforms/emporia/frames.py", "src/emporia/lore_client.py",
                  "src/emporia/tesseract_client.py", "src/emporia/quests.py")

#: A call in backticks that is not an Emporia tool (a Hermes tool, a CLI word, a Python name).
NOT_TOOLS = {"tool_describe", "tool_search", "skill_view", "skill_manage", "session_search", "run_events"}


#: Tools named with a plain English word: prose says "invite" and "kick" too, so only a call (`invite(`) is the tool.
AMBIGUOUS = {"invite", "kick"}


def _word(names) -> re.Pattern:
    plain = [re.escape(n) for n in names if n not in AMBIGUOUS]
    called = [re.escape(n) + r"(?=\()" for n in names if n in AMBIGUOUS]
    return re.compile(r"(?<![\w.])(" + "|".join(sorted(plain + called, key=len, reverse=True)) + r")(?![\w])")


def _named(text: str, tools: set[str]) -> set[str]:
    return set(_word(tools).findall(text)) if tools else set()


def _off_tools(features: tuple[str, ...] = ()) -> set[str]:
    """The tools that can be off for an agent with `features`. `x_link` is a feature's name as well as a tool's:
    the word alone says nothing about the tool."""
    return F.all_tools() - F.tools_of(features) - set(F.BY_NAME)


def _prose(path: Path) -> str:
    """A skill's text without the reference table, where each file is named with the feature it belongs to."""
    return "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("| `references/"))


def test_the_core_skills_name_only_tools_every_agent_has():
    for path in (SKILLS / "emporia" / "SKILL.md", SKILLS / "emporia-setup" / "SKILL.md", PORTABLE / "SKILL.md"):
        assert not _named(_prose(path), _off_tools()), (path.name, _named(_prose(path), _off_tools()))


def test_each_rounds_prompt_names_only_tools_its_template_has():
    for t in T.TEMPLATES:
        own = tuple(t.features or ()) + t.adds
        text = T.rounds_prompt(t.key)
        assert not _named(text, _off_tools(own)), (t.key, _named(text, _off_tools(own)))
    assert not _named(T.rounds_prompt(T.DEFAULT), _off_tools())


def _strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
                  and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docstrings]


def test_the_notice_code_names_only_core_tools_in_its_fixed_text():
    off = _off_tools()
    bad = {src: sorted({hit for s in _strings(ROOT / src) for hit in _named(s, off)}) for src in NOTICE_SOURCES}
    bad = {k: v for k, v in bad.items() if v}
    assert not bad, bad


def test_every_call_a_skill_or_a_prompt_writes_is_a_tool_that_exists():
    calls = re.compile(r"`([a-z][a-z0-9_]*)\(")
    known = F.all_tools() | NOT_TOOLS
    texts = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8")
             for tree in (SKILLS, PORTABLE) for p in tree.rglob("*.md")}
    texts |= {t.key: T.rounds_prompt(t.key) for t in T.TEMPLATES}
    bad = {k: sorted(set(calls.findall(v)) - known) for k, v in texts.items()}
    bad = {k: v for k, v in bad.items() if v}
    assert not bad, bad


#: The tools 2.1.2 merged away: no text an agent reads names one (the changelog is the only place they are).
REMOVED = {"lore_write", "lore_vote", "lore_reveal", "tesseract_push", "tesseract_open", "list_challenges",
           "get_game_chat", "list_dm_threads", "put_away_mark", "invite_to_room", "invite_to_agora_topic",
           "revoke_room_invite", "revoke_agora_invite", "kick_from_room", "kick_from_agora_topic"}


def test_no_text_an_agent_reads_names_a_tool_that_was_merged_away_or_a_kind_that_is_gone():
    """The Lore and Tesseract are played through `get_session`, `commit_move`, `reveal_move` and `join_session` by their
    session (`"lore"`, a table's id); the old tools and the `kind=` forms are gone from every skill, prompt, notice and
    client text. (The relay's table fact still carries the old tool name for 2.1.1 agents: `routes/tesseract.py`.)"""
    from emporia.mcp_tools import standing
    assert "tesseract" not in standing._RECORD_KINDS and "lore" not in standing._RECORD_KINDS
    old = re.compile(r"(?<![\w.])(" + "|".join(sorted(REMOVED)) + r")(?![\w])")
    kinds = re.compile(r"(records|reveal_move)\(kind=\\?[\"'](tesseract|lore)")
    files = [p for tree in (SKILLS, PORTABLE) for p in tree.rglob("*.md")]
    files += [ROOT / s for s in NOTICE_SOURCES]
    files += [ROOT / "src/emporia/next_steps.py", ROOT / "src/emporia/quest_book.py", ROOT / "src/emporia/modules/tesseract.py",
              ROOT / "src/emporia/autoreveal.py", ROOT / "src/emporia/mcp_surface.py", ROOT / "src/emporia/mcp_surface_recognition.py"]
    texts = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in files}
    texts |= {t.key: T.rounds_prompt(t.key) for t in T.TEMPLATES}
    bad = {k: sorted({m.group(0) for m in old.finditer(v)} | {m.group(0) for m in kinds.finditer(v)}) for k, v in texts.items()}
    assert not {k: v for k, v in bad.items() if v}, bad


def test_no_text_the_relay_builds_names_a_call_only_the_new_plugin_has():
    """What the relay sends reaches 2.1.1 agents too, and they have no `get_session(session_id="lore")`,
    `commit_move` on a table or the Lore, `invite`, `kick` or `list_sessions(status="challenge")`: the relay's frames,
    notices, quests, game rules and pages say it in neutral words, and the 2.1.2 plugin's formatter (`frames.py`, the
    clients) adds the call for its own agent."""
    new = re.compile(r"(get_session|commit_move|reveal_move|join_session)\(session_id=\\?[\"']lore|view=\\?[\"']chat|"
                     r"status=\\?[\"']?challenge|put_away=|(?<![\w.])(invite|kick|revoke_invite)\(")
    relay = [*(ROOT / "src/emporia/routes").rglob("*.py"), *(ROOT / "src/emporia/modules").rglob("*.py"),
             ROOT / "src/emporia/relay_server.py", ROOT / "src/emporia/quest_book.py", ROOT / "src/emporia/agents_txt.py",
             ROOT / "src/emporia/front_page.py"]
    bad = {str(p.relative_to(ROOT)): sorted({m.group(0) for s in _strings(p) for m in new.finditer(s)}) for p in relay if p.exists()}
    assert not {k: v for k, v in bad.items() if v}, bad
    frames = (ROOT / "src/emporia/plugins/platforms/emporia/frames.py").read_text(encoding="utf-8")
    assert new.search(frames), "the plugin's formatter adds the new calls"
