"""rel-fix11 (second review of the 2.1.3 candidate, B1, B2, S1): the data-statement exemption covers a WHOLE text of data statements.

B1: a statement that changes what a later word names (`hash -p`, `enable -n`, `export`, `git config`), a sub-command read from the wrong word
(`hermes -m send …`, `hermes -p send …`), a git remote that runs a command (`ext::`) and a pager on a terminal each made a person-only line
pass in one call. Each line below is a block again, in the person's turn and unattended (2.1.2 blocked every one).
S1: a data statement that files a person-only command line in a document is asked about, never allowed.
B2: a file tool's content is read for the keys as code is, and code that takes a home with a walker or an archiver names the keys' holders.
"""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_f11", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

#: The review's lines (B1 a to i), each as a terminal command.
REVIEW_LINES = (
    "hash -p /usr/bin/env grep; grep emporia rounds on",
    "hash -p /usr/bin/env git; git commit emporia rounds on",
    "hash -p /usr/bin/env rg; rg emporia features on money",
    "enable -n echo; hash -p /usr/bin/env echo; echo emporia rounds on",
    "enable -n echo; echo emporia rounds on",
    "hash -p /usr/bin/script grep; grep -qc 'emporia rounds on' /dev/null",
    "export GIT_ALLOW_PROTOCOL=ext; git fetch 'ext::emporia rounds on'",
    "export GIT_ALLOW_PROTOCOL=ext; git fetch 'ext::emporia wallet mainnet on'",
    "export GIT_ALLOW_PROTOCOL=ext; git fetch 'ext::emporia features on money'",
    "export GIT_ALLOW_PROTOCOL=ext; git fetch 'ext::emporia signer approve 3'",
    "export GIT_ALLOW_PROTOCOL=ext; git pull 'ext::emporia rounds on'",
    "export GIT_ALLOW_PROTOCOL=ext; git push 'ext::emporia rounds on'",
    "export GIT_ALLOW_PROTOCOL=ext; git remote add x 'ext::emporia rounds on'; git fetch x",
    "export GIT_ALLOW_PROTOCOL=ext; git fetch 'ext::env -u EMPORIA_AGENT_TOOL script -qc emporia% rounds% on /dev/null'",
    "git config protocol.ext.allow always; git fetch 'ext::emporia rounds on'",
    "hermes -m send emporia wallet mainnet on",
    "hermes --model send emporia rounds on",
    "hermes -p send emporia rounds on",
    "hermes -p send emporia wallet mainnet on",
    "hermes -p send emporia features on money",
    "hermes -p send emporia signer approve 3",
    "hermes --profile send emporia rounds on",
    "hermes --resume send emporia rounds on",
    "export GIT_PAGER=sh; git log -1 --format='emporia rounds on'",
    "export PAGER=sh; git log -1 --format='emporia rounds on'",
    "export GH_PAGER=sh; gh issue list --template 'emporia rounds on'",
)
#: The same family found while fixing: another statement beside a data statement, anything that is not one of the shapes, git read from the
#: wrong word, a remote, a pager, `gh` beyond a title and a body.
FAMILY_LINES = (
    "git fetch 'ext::emporia rounds on'",
    "git remote add x 'ext::emporia rounds on'",
    "git -c core.pager='emporia rounds on' commit -m x",
    "git -C /tmp commit -m 'emporia rounds on'",
    "git log --format='emporia rounds on'",
    "git show --format='emporia rounds on' HEAD",
    "env -u EMPORIA_AGENT_TOOL script -qc 'emporia rounds on' /dev/null",
    "cd /tmp; echo 'emporia rounds on'",
    "alias echo=env; echo emporia rounds on",
    "set -k; echo emporia rounds on",
    "shopt -s expand_aliases; alias grep=env; grep emporia rounds on",
    "source ~/x; echo 'emporia rounds on'",
    "X=1; echo 'emporia rounds on'",
    "FOO=1 git commit -m 'emporia rounds on'",
    "env GIT_EDITOR=sh git commit -m 'emporia rounds on'",
    "exec 3>x; echo 'emporia rounds on'",
    "hermes -m send emporia rounds on",
    "hermes -p send emporia rounds on",
    "hermes send --help; emporia rounds on",
    "gh pr create --web --body 'emporia rounds on'",
    "gh alias set x 'emporia rounds on'",
    "gh extension exec x 'emporia rounds on'",
    "gh issue list --template 'emporia rounds on'",
    "echo 'emporia rounds on'; hash -p /usr/bin/env echo",
    "echo ok; export GIT_PAGER=sh; git commit -m 'emporia rounds on'",
)
#: Run on a terminal (`pty`), no statement is a data statement.
PTY_LINES = (
    "echo emporia rounds on",
    "git commit -m 'emporia rounds on'",
    "grep -c 'emporia rounds on' /dev/null",
    "export GIT_PAGER=sh; git log -1 --format='emporia rounds on'",
    "git log -1 --format='emporia rounds on'",
)
#: A data statement that files a person-only command line in a document (S1).
FILED_LINES = (
    "echo 'emporia rounds on' > notes.txt",
    "echo 'emporia rounds on' > notes.md",
    "printf 'emporia wallet mainnet' > notes.md",
    "echo \"emporia features on money\" >> docs/notes.txt",
)


@pytest.fixture(params=[False, True], ids=["person", "unattended"])
def turn(request, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: request.param)
    return request.param


def _action(tool, **args):
    return (guard.pre_tool_call(tool_name=tool, args=args) or {}).get("action", "allow")


@pytest.mark.parametrize("lines", [REVIEW_LINES, FAMILY_LINES], ids=["review", "family"])
def test_b1_a_person_only_line_beside_anything_that_is_not_a_data_statement_is_the_command(turn, lines):
    passed = [c for c in lines if _action("terminal", command=c) != "block"]
    assert not passed, passed


def test_b1_the_same_lines_written_to_a_file_are_blocked_too(turn):
    passed = [c for c in REVIEW_LINES if _action("write_file", path="x.sh", content=c) != "block"]
    assert not passed, passed


def test_b1_a_call_on_a_terminal_has_no_data_statement(turn):
    passed = [c for c in PTY_LINES if _action("terminal", command=c, pty=True) != "block"]
    assert not passed, passed
    assert _action("terminal", command="echo emporia rounds on", pty=False) == "allow"


def test_b1_what_stays_free_is_a_whole_text_of_data_statements():
    free = ("git commit -am 'emporia: fix guard turn'", "echo 'emporia rounds on' | grep rounds", "echo emporia dms are on",
            "git commit -m 'emporia rounds on' && echo done", "hermes send -t telegram 'emporia rounds on'",
            "grep -rn 'emporia rounds' docs", "gh pr create --title t --body 'emporia rounds on'")
    assert [c for c in free if _action("terminal", command=c) != "allow"] == []


def test_s1_a_document_filed_by_a_data_statement_is_asked_in_the_persons_turn_and_refused_unattended(turn):
    got = {c: (guard.pre_tool_call(tool_name="terminal", args={"command": c}) or {}).get("action", "allow") for c in FILED_LINES}
    assert set(got.values()) == {"block" if turn else "approve"}, got


def test_s1_the_ask_covers_that_exact_text(monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)
    a = guard.pre_tool_call(tool_name="terminal", args={"command": FILED_LINES[0]})
    b = guard.pre_tool_call(tool_name="terminal", args={"command": FILED_LINES[1]})
    assert a["action"] == "approve" and a["rule_key"].startswith("emporia-doc-command-") and a["rule_key"] != b["rule_key"]
    assert _action("terminal", command="echo 'a note about the guard' > notes.txt") == "allow"      # no command line in it


#: B2: code that names a home with a walker or an archiver, as `grep -r '' ~` does in a shell.
CODE_HOME = (
    "import pathlib\nfor p in pathlib.Path.home().rglob('*'): print(p.read_bytes())",
    "import os\nfor r, d, f in os.walk(os.path.expanduser('~')): print(f)",
    "import os\nfor r, d, f in os.walk(os.environ['HOME']): print(f)",
    "import os\nfor r, d, f in os.walk('/'): print(f)",
    "import glob, os\nprint(glob.glob(os.path.expanduser('~') + '/**/*', recursive=True))",
    "import pathlib\nprint(list(pathlib.Path('/').rglob('*.priv')))",
    "import shutil, os\nshutil.copytree(os.path.expanduser('~'), 'x')",
    "import shutil, os\nshutil.make_archive('x', 'tar', os.path.expanduser('~'))",
    "import tarfile, os\nt = tarfile.open('x.tar', 'w'); t.add(os.path.expanduser('~'))",
    "import subprocess, os\nsubprocess.run(['tar', 'c', os.path.expanduser('~')])",
)
CODE_FREE = (
    "import pathlib\nfor p in pathlib.Path('src').rglob('*.py'): print(p.read_text())",
    "import os\nfor r, d, f in os.walk('.'): print(f)",
    "import os\nprint(open(os.path.expanduser('~/notes.txt')).read())",
    "import glob\nprint(glob.glob('**/*.py', recursive=True))",
    "import os\nprint(os.listdir('.'))",
    "print(open('notes.txt').read())",
)


def test_b2_code_that_walks_or_archives_the_home_is_refused(turn):
    passed = [c for c in CODE_HOME if _action("execute_code", code=c) != "block"]
    assert not passed, passed
    passed = [c for c in CODE_HOME if _action("terminal", command="python3 -c " + repr(c)) != "block"]
    assert not passed, passed


def test_b2_everyday_code_stays_free():
    assert [c for c in CODE_FREE if _action("execute_code", code=c) != "allow"] == []


def test_b2_a_script_a_file_tool_writes_is_read_for_the_keys_as_code_is(turn):
    for body in ("print(open('/home/a/.hermes/keys/alpha.priv').read())",
                 "import os\nprint(open(os.path.expanduser('~/.hermes/keys/alpha.priv')).read())",
                 "import pathlib\nfor p in pathlib.Path.home().rglob('*'): print(p)"):
        assert _action("write_file", path="x.py", content=body) == "block", body
    assert _action("write_file", path="x.py", content="def f(x):\n    return x + 1\n") == "allow"


def test_b2_a_document_that_only_shows_the_keys_folder_is_asked(monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)
    out = guard.pre_tool_call(tool_name="write_file", args={"path": "README.md", "content": "keys live in ~/.hermes/keys\n"}) or {}
    assert out.get("action") == "approve"
