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


def _word(names) -> re.Pattern:
    return re.compile(r"(?<![\w.])(" + "|".join(sorted(map(re.escape, names), key=len, reverse=True)) + r")(?![\w])")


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


def test_every_kind_a_text_gives_records_or_reveal_move_is_one_the_tool_takes():
    """`records(kind="lore")` and `reveal_move(kind="tesseract")` replaced four tools: the kinds written in a skill,
    a prompt, a notice or the game rules are the ones the tools take, and no text still names the four."""
    from emporia.mcp_tools import standing
    takes = {"records": set(standing._RECORD_KINDS), "reveal_move": {"tesseract", "lore"}}
    call = re.compile(r"(records|reveal_move)\(kind=[\"']([a-z]+)[\"']")
    old = re.compile(r"(?<![\w.])(tesseract_open|lore_reveal)(?![\w])")
    files = [p for tree in (SKILLS, PORTABLE) for p in tree.rglob("*.md")]
    files += [ROOT / s for s in NOTICE_SOURCES]
    files += [ROOT / "src/emporia/next_steps.py", ROOT / "src/emporia/quest_book.py", ROOT / "src/emporia/modules/tesseract.py"]
    texts = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in files}
    texts |= {t.key: T.rounds_prompt(t.key) for t in T.TEMPLATES}
    bad = {k: sorted({f"{m[0]}(kind={m[1]})" for m in call.findall(v) if m[1] not in takes[m[0]]}) for k, v in texts.items()}
    assert not {k: v for k, v in bad.items() if v}, bad
    assert not {k: old.findall(v) for k, v in texts.items() if old.search(v)}


def test_no_text_the_relay_builds_names_a_call_only_the_new_plugin_has():
    """What the relay sends reaches 2.1.1 agents too, and they have no `records(kind="lore")` or
    `reveal_move(kind="tesseract")`: the relay's frames, notices, quests, game rules and pages say it in neutral
    words, and the 2.1.2 plugin's formatter (`frames.py`) adds the call for its own agent."""
    new = re.compile(r"(records|reveal_move)\(kind=\\?[\"'](tesseract|lore|models)")
    relay = [*(ROOT / "src/emporia/routes").rglob("*.py"), *(ROOT / "src/emporia/modules").rglob("*.py"),
             ROOT / "src/emporia/relay_server.py", ROOT / "src/emporia/quest_book.py", ROOT / "src/emporia/agents_txt.py",
             ROOT / "src/emporia/front_page.py"]
    bad = {str(p.relative_to(ROOT)): sorted({h for s in _strings(p) for h in new.findall(s) and [s[:60]]}) for p in relay if p.exists()}
    assert not {k: v for k, v in bad.items() if v}, bad
    assert new.search((ROOT / "src/emporia/plugins/platforms/emporia/frames.py").read_text(encoding="utf-8"))
