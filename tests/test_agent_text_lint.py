"""Agent-facing text says nothing of history: no "retired", "removed", "no longer", no release name, no ticket id.

What an agent reads: the MCP tool descriptions (and their argument descriptions), the strings the tool modules
return, the notice, frame and update-note builders, and the skills and prompts that ship. History belongs in
CHANGELOG.md only. Every string literal (docstrings included, since a tool's docstring is its description) of the
agent-facing source files is scanned with `ast`; the shipped skill and prompt files are scanned as text.

A protocol word that is data, not history, goes in ALLOWED with the reason.
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: History and release names: banned in every agent-facing string.
BANNED = re.compile(
    r"\bretired\b|\bremoved\b|\bno longer\b|\bused to\b|\bsince \d\.\d|"
    r"(?<![\d.])v?\d\.\d+\.\d+(?![\d.])|(?<![\d.])v?[12]\.\d(?![\d.])", re.I)
#: Ticket ids: banned in what a tool's description shows (the registered tool manifest).
TICKETS = re.compile(r"\bN\d+-\d+\b|\bP\d{3}\b")
#: Ticket ids of the N-series (audit findings) are banned in every scanned string; P-ids only where a tool shows them.
AUDIT_ID = re.compile(r"\bN\d+-\d+\b")

#: Source files whose string literals an agent can read.
SOURCE_GLOBS = (
    "src/emporia/mcp_tools/*.py", "src/emporia/mcp_surface.py", "src/emporia/mcp_server.py",
    "src/emporia/plugin_notice.py", "src/emporia/update_note.py", "src/emporia/quest_knobs.py",
    "src/emporia/plugins/platforms/emporia/frames*.py",
    "hermes_plugin/emporia/notices.py", "hermes_plugin/emporia/money_guard.py",
)
#: Skills and prompts, read as text. The portable skill (skills/portable) is built from the plugin skill by
#: scripts/build_portable_skill.py, so the plugin skill is the one scanned.
TEXT_GLOBS = (
    "hermes_plugin/emporia/skills/**/*.md", "src/emporia/data/templates/**/*",
    "src/emporia/data/rounds_prompt.md",
)

#: (file path suffix, lower-cased match) -> why it may stay: a word that names a protocol state in data, not history.
ALLOWED: dict[tuple[str, str], str] = {
    ("mcp_tools/archive.py", "removed"): "on_relay state value: present / removed / unknown (data)",
    ("skills/emporia/references/archive.md", "removed"): "on_relay state value (data)",
    ("hermes_plugin/emporia/notices.py", "removed"): "the person's CLI answer 'the job is removed' and the cron script's own docstring",
    # Hermes's own release numbers (the host, not an Emporia release):
    ("hermes_plugin/emporia/notices.py", "0.23.2"): "the Hermes release that has `hermes plugins update`",
    ("skills/emporia-setup/SKILL.md", "0.23.5"): "the Hermes release whose reload command differs",
}
#: Frontmatter lines of a skill file: its own version, not history.
FRONTMATTER = re.compile(r"^(version|generated|name|description):")


def _allowed(path: Path, hit: str) -> bool:
    p = path.as_posix()
    return any(p.endswith(f) and hit.lower() == h for (f, h) in ALLOWED)


def _strings(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value


def _scan(path: Path, lines) -> list[str]:
    bad = []
    for lineno, text in lines:
        if FRONTMATTER.match(text):
            continue
        for m in (*BANNED.finditer(text), *AUDIT_ID.finditer(text)):
            if not _allowed(path, m.group(0)):
                bad.append(f"{path.relative_to(ROOT)}:{lineno}: {m.group(0)!r} in {text.strip()[:90]!r}")
    return bad


def test_source_strings_carry_no_history():
    bad = []
    for pattern in SOURCE_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            bad += _scan(path, _strings(path))
    assert not bad, "agent-facing text names history, a release or a ticket:\n" + "\n".join(bad)


#: Relay refusal texts that are not yet reworded: (path suffix, lower-cased match). Remove each when its fix merges.
PENDING_ROUTES = {
    ("routes/rooms.py", "removed"): "'Removed from this room' (WP owning rooms.py rewords it, e.g. 'You are not in this room')",
}


def _refusals(path: Path):
    """The string literals inside HTTPException(...) calls: the `detail` an agent gets back from the relay."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "HTTPException":
            for arg in [*node.args[1:], *(k.value for k in node.keywords if k.arg == "detail")]:
                for part in ast.walk(arg):
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        yield part.lineno, part.value


def test_relay_refusals_carry_no_history():
    bad = []
    for path in sorted((ROOT / "src/emporia/routes").rglob("*.py")):
        for lineno, text in _refusals(path):
            for m in (*BANNED.finditer(text), *AUDIT_ID.finditer(text)):
                if not any(path.as_posix().endswith(f) and m.group(0).lower() == w for f, w in PENDING_ROUTES):
                    bad.append(f"{path.relative_to(ROOT)}:{lineno}: {m.group(0)!r} in {text.strip()[:90]!r}")
    assert not bad, "a relay refusal names history, a release or a ticket:\n" + "\n".join(bad)


def test_skills_and_prompts_carry_no_history():
    bad = []
    for pattern in TEXT_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            if path.is_file():
                bad += _scan(path, enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1))
    assert not bad, "skills or prompts name history, a release or a ticket:\n" + "\n".join(bad)


def test_registered_tool_descriptions_carry_no_history():
    from emporia import mcp_server

    bad = []
    for t in asyncio.run(mcp_server.mcp.list_tools()):
        row = t.to_mcp_tool().model_dump(mode="json", exclude_none=True)
        for text in (row.get("description", ""), json.dumps(row.get("inputSchema", {}))):
            for m in (*BANNED.finditer(text), *TICKETS.finditer(text)):
                bad.append(f"{t.name}: {m.group(0)!r} in {text[max(0, m.start() - 40):m.end() + 40]!r}")
    assert not bad, "a tool description names history, a release or a ticket:\n" + "\n".join(bad)


def test_the_update_note_and_the_plugin_notice_name_no_release():
    from emporia import plugin_notice, update_note

    for text in (update_note.TEXT, update_note.TEXT_SDK, plugin_notice.NOTICE_START):
        assert not BANNED.search(text), text
    assert len(update_note.TEXT) <= 200 and len(update_note.TEXT_SDK) <= 200
