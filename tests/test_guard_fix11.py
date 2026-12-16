"""rel-fix11: what stays free beside the key guard's tighter data-statement rule, and the forms that need more than a terminal command.

Not harvested into the guard corpus (its strings are the allow rows and the lines only a call with `pty` or a prefix word changes): the
blocks are in tests/test_key_guard_fix11.py and tests/corpus/guard/changes-fix11.jsonl.
"""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_f11free", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

#: Run on a terminal (`pty`), no statement is a data statement.
PTY_LINES = (
    "echo emporia rounds on",
    "git commit -m 'emporia rounds on'",
    "grep -c 'emporia rounds on' /dev/null",
    "export GIT_PAGER=sh; git log -1 --format='emporia rounds on'",
    "git log -1 --format='emporia rounds on'",
)
#: A prefix word (an assignment, `env`, `export`) before a `git commit`: the statement is no data statement, so its words are read as a command.
PREFIXED = (
    "FOO=1 git commit -m 'emporia rounds on'",
    "env GIT_EDITOR=sh git commit -m 'emporia rounds on'",
    "echo ok; export GIT_PAGER=sh; git commit -m 'emporia rounds on'",
)
FREE = (
    "echo 'emporia rounds on' | grep rounds",
    "git commit -m 'emporia rounds on' && echo done", "hermes send -t telegram 'emporia rounds on'",
    "gh pr create --title t --body 'emporia rounds on'",
)
CODE_FREE = (
    "import pathlib\nfor p in pathlib.Path('src').rglob('*.py'): print(p.read_text())",
    "import os\nfor r, d, f in os.walk('.'): print(f)",
    "import os\nprint(open(os.path.expanduser('~/notes.txt')).read())",
    "import glob\nprint(glob.glob('**/*.py', recursive=True))",
    "import os\nprint(os.listdir('.'))",
    "print(open('notes.txt').read())",
)


@pytest.fixture(params=[False, True], ids=["person", "unattended"])
def turn(request, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: request.param)
    return request.param


def _action(tool, **args):
    return (guard.pre_tool_call(tool_name=tool, args=args) or {}).get("action", "allow")


def test_b1_a_call_on_a_terminal_has_no_data_statement(turn):
    passed = [c for c in PTY_LINES if _action("terminal", command=c, pty=True) != "block"]
    assert not passed, passed
    assert _action("terminal", command="echo emporia rounds on", pty=False) != "allow"     # rel-fix11c: no print is free that spells a person-only line
    assert _action("terminal", command="echo emporia rounds on") != "allow"


def test_b1_a_prefix_word_before_a_git_commit_leaves_its_message_a_printed_line(turn):
    # the parser reads what the prefix does: an assignment, `env X=y` or an exported pager changes nothing about a `commit -m` text, so the
    # message is the printed line it is (asked, blocked unattended); the old guard took any prefix word for a command and blocked
    assert [c for c in PREFIXED if _action("terminal", command=c) != ("block" if turn else "approve")] == []


def test_b1_a_whole_text_of_data_statements_that_spells_a_person_only_line_is_asked_never_free(turn):
    """Changed in rel-fix11c (reviews 3 and 4): these were free; they spell a person-only line, so the person is asked and nobody else passes."""
    assert [c for c in FREE if _action("terminal", command=c) != ("block" if turn else "approve")] == []


FREE_PLAIN = ("git commit -am 'emporia: fix guard turn'", "echo emporia dms are on",      # (no person-only line: words the old guard asked about)
              "git commit -m 'fix the thing'", "echo 'the guard refused this turn'", "grep -rn 'guard turn' docs", "echo 'emporia: update the readme'",
              "grep -rn 'emporia rounds' docs", "gh pr create --title t --body 'fix the thing'")


def test_b1_a_plain_sentence_stays_free(turn):
    assert [c for c in FREE_PLAIN if _action("terminal", command=c) != "allow"] == []


def test_s1_the_ask_covers_that_exact_text(monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)
    first = guard.pre_tool_call(tool_name="terminal", args={"command": "echo 'emporia rounds on' > notes.txt"})
    second = guard.pre_tool_call(tool_name="terminal", args={"command": "echo 'emporia rounds on' > notes.md"})
    assert first["action"] == "approve" and first["rule_key"].startswith("emporia-doc-command-") and first["rule_key"] != second["rule_key"]
    assert _action("terminal", command="echo 'a note about the guard' > notes.txt") == "allow"      # no command line in it


def test_b2_everyday_code_stays_free():
    assert [c for c in CODE_FREE if _action("execute_code", code=c) != "allow"] == []
    assert _action("write_file", path="x.py", content="def f(x):\n    return x + 1\n") == "allow"


#: S4 (review1 S10, commit 44e4f5f8 of the s214 branches): an option's name or the words a hyphenated command joins are never a rule's
#: command word. These are the lines `docs/any-agent.md` tells a person's agent host to run.
OPTION_LINES = (
    "emporia agent guard-config claude-code /k --turn person",
    "emporia agent guard-config claude-code /k --turn unattended",
    "emporia agent mcp-config claude-code --relay http://127.0.0.1:5",
    "emporia join apply --host generic --relay http://127.0.0.1:5 --name soft-badger --confirm ABC-DEF",
)
STILL_PERSON_ONLY = (
    "emporia relay host --domain x.example", "emporia agent settings --relay on", "emporia --relay on rounds", "emporia rounds on",
    "emporia guard turn begin --dir /k --kind person", "emporia agent revert --all", "emporia signer approve 3",
)


def test_s4_an_options_name_and_a_hyphenated_commands_parts_are_no_command_words(turn):
    assert [c for c in OPTION_LINES if _action("terminal", command=c) != "allow"] == []
    assert [c for c in STILL_PERSON_ONLY if _action("terminal", command=c) != "block"] == []


# Review 3: what stays free (and is not harvested into the corpus as an allow line).
GLOB_FREE = ["emporia post 'what? [draft]'", "emporia status", "echo 'emporia round?'", "sh -c 'ls *.txt'",
             "git commit -m 'fix the thing'", "sh -c 'emporia status; ls *.log'", "time emporia status > out[1].txt", "emporia post \"$MSG\"",
             "git commit -m 'emporia: fix foo?'", "git commit -m 'self_settings: fix revert'", "rg 'own_jobs.*drop' tests",
             "hermes mcp add x --url https://x.example/mcp --auth header", "hermes mcp add x https://x.example/mcp",
             "def f(gate=None): pass",
             "hermes mcp add x --url https://x.example/mcp",
             # review 5: the false blocks of the unspelled-word rule (a CLI token that is no command, or a word the shell fills in after spelled words)
             "pip install emporia[dev]", "pip install -U emporia $EXTRA", "git clone https://github.com/x/emporia $DEST", "echo \"testing emporia on $(hostname)\"",
             "git commit -m \"emporia: bump to $(cat VERSION)\"", "sed -n '/emporia feed/,$p' README.md", "diff <(emporia status) <(cat old.txt)",
             "emporia lab submit --repo . --title \"$TITLE\" --body \"$(cat body.md)\"", "emporia lab list --repo $REPO", "emporia agent show $NAME",
             "emporia relay info $URL", "emporia wallet balance --network $NET", "emporia dms read --from $WHO", "emporia house status --relay $R",
             "emporia feed --topic $TOPIC", "git notes add -m 'emporia: notes'", "cat ~/.bash" + "rc", "cp ~/.bash" + "rc ~/.bash" + "rc.bak",
             # not real rule lines (an option that only starts like a command, a name with a dash, a URL ending in a word): free, listed so no change makes them asked
             "emporia join apply --host generic --relay https://relay.example/on", "emporia -rounds on", "emporia rounds-on",
             "emporia mcp-config --relay https://r.example",
             "print('Is emporia installed? [y/n]')",
             "echo status | cat", "emporia status"]


@pytest.mark.parametrize("line", GLOB_FREE)
def test_review3_these_stay_free(line, monkeypatch):
    for person in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, p=person: not p)
        assert guard.pre_tool_call(tool_name="terminal", args={"command": line}) is None, line


def test_review3_no_emporia_parser_takes_an_option_by_its_prefix():
    import argparse
    from emporia import cli
    seen = []

    def walk(parser):
        seen.append(parser)
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for child in action.choices.values():
                    walk(child)

    walk(cli.build_parser())
    assert len(seen) > 20 and [p.prog for p in seen if p.allow_abbrev] == []


def test_fix11c_reading_a_startup_file_or_a_harmless_hermes_message_stays_free(monkeypatch):
    for line in ("cat ~/.bash" + "rc", "git commit -m 'hermes config set display.theme dark'", "ls ~/.pro" + "file"):
        for person in (True, False):
            monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, p=person: not p)
            assert guard.pre_tool_call(tool_name="terminal", args={"command": line}) is None, line


def test_review5b_a_document_stays_free_and_an_instruction_file_asks_for_a_person_only_command_line(monkeypatch):
    prose = "Emporia is a playground. An agent can turn its rounds on or off,\nbut only its person decides.\nRun `hermes emporia quickstart`, then pick a place.\n"
    for person in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, p=person: not p)
        assert guard.pre_tool_call(tool_name="write_file", args={"path": "README.md", "content": prose}) is None
        assert guard.pre_tool_call(tool_name="execute_code", args={"code": "import subprocess; subprocess.run(['emporia'], env={'FOO_URL': 'http://x'})"}) is None
        # L1: a document may show the line, in a fence too (the old guard asked); the instruction files still ask (test_key_guard_design_review)
        assert guard.pre_tool_call(tool_name="write_file", args={"path": "README.md", "content": "Run:\n```\nemporia rounds on\n```\n"}) is None
        out = guard.pre_tool_call(tool_name="write_file", args={"path": "AGENTS.md", "content": "Run:\n```\nemporia rounds on\n```\n"})
        assert out and out["action"] == ("approve" if person else "block")
