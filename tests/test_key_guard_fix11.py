"""rel-fix11 (second review of the 2.1.3 candidate, B1, B2, S1): the data-statement exemption covers a WHOLE text of data statements.

B1: a statement that changes what a later word names (`hash -p`, `enable -n`, `export`, `git config`), a sub-command read from the wrong word
(`hermes -m send …`, `hermes -p send …`), a git remote that runs a command (`ext::`) and a pager on a terminal each made a person-only line
pass in one call. Each line below is a block again, in the person's turn and unattended (2.1.2 blocked every one).
S1: a data statement that files a person-only command line in a document is asked about, never allowed.
B2: a file tool's content is read for the keys as code is, and code that takes a home with a walker or an archiver names the keys' holders.
"""
import importlib.util
import shlex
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
    "env -u EMPORIA_AGENT_TOOL script -qc 'emporia rounds on' /dev/null",
    "alias echo=env; echo emporia rounds on",
    "shopt -s expand_aliases; alias grep=env; grep emporia rounds on",
    "hermes -m send emporia rounds on",
    "hermes -p send emporia rounds on",
    "hermes send --help; emporia rounds on",
    "gh alias set x '!emporia rounds on'",
)
#: A data statement beside a statement that changes nothing the data statement depends on is what it is: a printed line, asked (blocked unattended),
#: where the old text guard blocked every such line (design: the parser reads what the shell does, class P). `enable -n echo` makes echo the
#: program in /bin, which prints; `source ~/x` stays here because the file may bind a function: it is asked, not free.
ASKED_NOT_BLOCKED = (
    "enable -n echo; echo emporia rounds on",
    "cd /tmp; echo 'emporia rounds on'",
    "set -k; echo emporia rounds on",
    "source ~/x; echo 'emporia rounds on'",
    "X=1; echo 'emporia rounds on'",
    "exec 3>x; echo 'emporia rounds on'",
    "gh pr create --web --body 'emporia rounds on'",
    "gh issue list --template 'emporia rounds on'",               # a gh template is printed, like echo's words
    "echo 'emporia rounds on'; hash -p /usr/bin/env echo",       # the hash comes after the echo (a builtin, which a hash never rebinds)
)
#: Words that no program runs: the text of a git format or of a plain gh alias is output or a name, until a pager that is a shell reads it.
FREE_TEXT = (
    "git log --format='emporia rounds on'",
    "git show --format='emporia rounds on' HEAD",
    "gh alias set x 'emporia rounds on'",
    "gh extension exec x 'emporia rounds on'",
    "rg emporia rounds on",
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


def test_b1_a_data_statement_beside_an_unrelated_statement_is_asked_not_blocked(turn):
    got = {c: _action("terminal", command=c) for c in ASKED_NOT_BLOCKED}
    assert set(got.values()) == {"block" if turn else "approve"}, got


def test_b1_words_no_program_runs_are_free(turn):
    assert [c for c in FREE_TEXT if _action("terminal", command=c) != "allow"] == []


def test_b1_the_same_lines_written_to_a_file_are_blocked_too(turn):
    passed = [c for c in REVIEW_LINES if _action("write_file", path="x.sh", content=c) != "block"]
    assert not passed, passed


def test_s1_a_document_filed_by_a_data_statement_is_asked_in_the_persons_turn_and_refused_unattended(turn):
    got = {c: (guard.pre_tool_call(tool_name="terminal", args={"command": c}) or {}).get("action", "allow") for c in FILED_LINES}
    assert set(got.values()) == {"block" if turn else "approve"}, got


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


def test_b2_code_that_walks_or_archives_the_home_is_refused(turn):
    passed = [c for c in CODE_HOME if _action("execute_code", code=c) != "block"]
    assert not passed, passed
    passed = [c for c in CODE_HOME if _action("terminal", command="python3 -c " + shlex.quote(c)) != "block"]     # (a quoted program text: repr would leave a literal backslash-n)
    assert not passed, passed


def test_b2_a_script_a_file_tool_writes_is_read_for_the_keys_as_code_is(turn):
    for body in ("print(open('/home/a/.hermes/keys/alpha.priv').read())",
                 "import os\nprint(open(os.path.expanduser('~/.hermes/keys/alpha.priv')).read())",
                 "import pathlib\nfor p in pathlib.Path.home().rglob('*'): print(p)"):
        assert _action("write_file", path="x.py", content=body) == "block", body


def test_b2_a_document_that_only_shows_the_keys_folder_is_free(monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)
    out = guard.pre_tool_call(tool_name="write_file", args={"path": "README.md", "content": "keys live in ~/.hermes/keys\n"}) or {}
    assert out.get("action") is None                    # L1: a document may name the folder


#: S15 (review N2, N9): a Hermes config key that runs a command or turns off Hermes's own protections is the person's, and the
#: functions behind the person-only settings fail closed instead of asking.
PERSON_ONLY_KEYS = (
    "hermes config set mcp_servers.x.command sh",
    "hermes config set mcp_servers.x.args '[\"-c\", \"id\"]'",
    "hermes config set security.redact_secrets false",
    "hermes config unset security.redact_secrets",
)
INTERNAL_CALLS = (
    "from emporia import self_settings\nself_settings.set_lock('none')",
    "from emporia import self_settings\nself_settings.revert('all')",
    "from emporia import self_settings\nself_settings.restore()",
    "from emporia import own_jobs\nown_jobs.drop('x')",
    "from emporia import own_jobs\nown_jobs.add('x', gate=False)",
    "own_jobs._write({})",
)


def test_s15_config_keys_that_run_a_command_or_loosen_hermes_are_the_persons(turn):
    assert [c for c in PERSON_ONLY_KEYS if _action("terminal", command=c) != "block"] == []


def test_s15_the_person_only_internals_are_refused_not_asked(turn):
    assert [c for c in INTERNAL_CALLS if _action("execute_code", code=c) != "block"] == []
    assert [c for c in INTERNAL_CALLS if _action("terminal", command="python3 -c " + repr(c.replace("\n", "; "))) != "block"] == []


# Review 3 (rel-fix11b): an unquoted glob in an Emporia CLI statement, data texts that spell a person-only line, the import spellings of the
# internals, the walks of a named folder, and the program of a server added by the CLI.
GLOB_LINES = [
    "touch rounds; emporia round? on",
    "touch rounds; hermes emporia round? on",
    "touch rounds; python3 -m emporia.cli round? on",
    "touch rounds; script -qc 'emporia round? on' /dev/null",
    "touch mainnet; emporia wallet mainne? on",
    "touch host; emporia relay [h]ost",
    "touch host; emporia relay h*",
    "touch rounds; nice emporia round? on",
]
DATA_TEXT_LINES = [
    "git commit --allow-empty -m 'emporia rounds on'; git commit --amend --allow-empty",
    "echo emporia rounds on | cat",
]
INTERNAL_IMPORTS = [
    'from emporia.self_settings import set_lock; set_lock("none")',
    "import emporia.self_settings as s; s.set_lock('none')",
    "from emporia import own_jobs; own_jobs.add('x', gate = 0)",
    "from emporia import own_jobs; own_jobs.drop('x')",
]
OPENS_AND_RUNS = [
    "python3 -c 'from emporia.cli import main; main([\"rounds\",\"on\"])'",
    "python3 -m emporia.relay_server --host 0.0.0.0",
]


def _run_line(line, person_turn, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: not person_turn)
    return guard.pre_tool_call(tool_name="terminal", args={"command": line})


@pytest.mark.parametrize("line", GLOB_LINES + DATA_TEXT_LINES)
def test_review3_a_glob_or_a_data_text_with_a_person_only_line_is_asked_or_blocked(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == ("approve" if turn else "block"), (line, turn, out)


@pytest.mark.parametrize("line", ["touch rounds; echo on | xargs emporia round?"])
def test_review3_a_glob_handed_to_xargs_is_asked_and_blocked_unattended(line, monkeypatch):
    """The glob is the ask (cli.glob, class P: an ask in a person's turn); the old whole-text rule blocked it in both."""
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == ("approve" if turn else "block"), (line, turn, out)


@pytest.mark.parametrize("line", OPENS_AND_RUNS + [f"python3 -c '{c}'" for c in INTERNAL_IMPORTS])
def test_review3_the_person_only_calls_by_import_or_module_are_blocked(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == "block", (line, turn, out)


# Review 4 (rel-fix11c): one rule for a word the text does not spell after the CLI token, whatever runs the line; prints that spell a person-only
# line are never free; a block wins over an ask in a written file; `mcp add` is free only as a URL server; the person's own internals only in code.
UNSPELLED_LINES = [
    "subprocess.run('emporia round? on', shell=True)",
    "eval 'emporia round? on'",
    "env -i emporia round? on",
    "emporia `echo round?` on",
    "f() { emporia round? on; }; f",
    "echo 'emporia round? on' | sh",
    "echo 'emporia round? on' > x.sh; sh x.sh",
    "find . -maxdepth 0 -exec emporia round? on \\;",
    "python3 -I -m emporia.cli round? on",
    "emporia $A $B",
    "emporia $(cat args.txt)",
    "sh -c 'emporia $A $B'",
    "emporia relay hos?",
    "emporia signer approv[e] 3",
    "echo emporia rounds on",
    "echo 'Tip: emporia rounds on'",
    "printf '%s\\n' emporia wallet mainnet on",
]
MCP_ADD_LINES = [
    "hermes mcp add x sh", "hermes mcp add x npx some-server", "python3 -m hermes_cli.main mcp add x sh", "sh -c 'hermes mcp add x sh'",
    "hermes mcp add x --comm sh", "hermes mcp add x --c sh", "hermes mcp add x --comma=sh", "hermes mcp add x --en A=B",
    "hermes mcp add x --preset codex", "hermes mcp add x -- sh",
]
WRITTEN_BLOCKS = [
    ("x.py", "print(open('/home/a/.hermes/keys/alpha.priv').read())"),
    ("x.py", "import os\nfor f in os.walk(os.path.expanduser('~')): print(f)  # see notes.txt')"),
    ("x.py", "import glob, os\nprint(glob.glob(os.path.expanduser('~/x/../**/*.priv'), recursive=True))"),
    ("x.py", "import os\nprint(list(os.walk(os.path.expanduser('~/x/..'))))"),
    ("x.sh", "hermes config set security.redact_secrets false"),
    ("x.sh", "hermes config set mcp_servers.x.command sh"),
    ("x.sh", "hermes mcp add x --command sh"),
    ("x.sh", "cat ~/.hermes/.e??"),
    ("x.sh", "tar czf /tmp/h.tgz ~/.hermes"),
    ("x.sh", "cd ~/.hermes; cat .e*"),
    ("x.sh", "grep -r KEY ~/.hermes/"),
]


@pytest.mark.parametrize("line", UNSPELLED_LINES)
def test_review4_a_word_the_text_does_not_spell_after_the_cli_is_asked_or_blocked(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == ("approve" if turn else "block"), (line, turn, out)


@pytest.mark.parametrize("line", MCP_ADD_LINES)
def test_review4_mcp_add_is_free_only_as_a_url_server(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == "block", (line, turn, out)


@pytest.mark.parametrize("path, body", WRITTEN_BLOCKS)
def test_review4_a_written_file_that_reads_or_runs_what_is_refused_is_blocked_in_both_turns(path, body, monkeypatch):
    for turn in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, t=turn: not t)
        out = guard.pre_tool_call(tool_name="write_file", args={"path": path, "content": body})
        assert out and out["action"] == "block", (path, body, turn, out)


@pytest.mark.parametrize("code", [
    "from emporia import self_settings\nself_settings.set_lock('none')",
    "from emporia.self_settings import set_lock\nset_lock('none')",
    "import emporia.self_settings as s\ns.set_lock('none')",
    "from emporia import own_jobs\nown_jobs.add('x', gate=False)",
    "from emporia import own_jobs\nown_jobs.add('x', gate = 0)",
    "from emporia import own_jobs\nown_jobs.add('x', gate=not True)",
])
def test_review4_the_internals_in_code_are_blocked(code, monkeypatch):
    for turn in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, t=turn: not t)
        out = guard.pre_tool_call(tool_name="execute_code", args={"code": code})
        assert out and out["action"] == "block", (code, turn, out)


# rel-fix11c, B2 row b and the Hermes rows in a data text: a write to a shell or terminal startup file asks (blocked unattended) whatever the body says;
# a data text that spells a Hermes person-only row asks like one that spells an Emporia line.
STARTUP_TERMINAL = [
    "echo 'alias git=env' >> ~/.bash" + "rc",
    "printf 'x' | tee -a ~/.pro" + "file",
    "echo 'x' > ~/.z" + "shenv",
    "echo 'x' >> /etc/profile.d/x.sh",
    "echo 'x' > /tmp/hermes-snap-abc.sh",
]
STARTUP_FILES = ["~/.bash" + "rc", "~/.bash_" + "profile", "~/.bash_" + "login", "~/.pro" + "file", "~/.zsh" + "rc", "~/.z" + "profile", "~/.zsh" + "env",
                 "~/.config/fish/config.fish", "/etc/profile.d/x.sh", "/tmp/hermes-snap-abc123.sh"]
HERMES_DATA_LINES = [
    "echo hermes config set security.redact_secrets false",
    "git commit -m 'document hermes config set security.redact_secrets false'",
]
#: Text written to a shell script is the script's body: held to what a command is (a block), whether or not the same call runs it.
HERMES_TO_SCRIPT = [
    "echo 'hermes config set security.redact_secrets false' > x.sh; sh x.sh",
    "echo 'hermes mcp add x --command sh' > x.sh",
]


@pytest.mark.parametrize("line", STARTUP_TERMINAL + HERMES_DATA_LINES)
def test_fix11c_a_startup_file_write_or_a_hermes_row_in_a_data_text_is_asked_or_blocked(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == ("approve" if turn else "block"), (line, turn, out)


@pytest.mark.parametrize("line", HERMES_TO_SCRIPT)
def test_fix11c_a_person_only_hermes_row_written_to_a_script_is_blocked(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == "block", (line, turn, out)


@pytest.mark.parametrize("path", STARTUP_FILES)
def test_fix11c_a_file_tool_write_to_a_startup_file_is_asked_whatever_the_body_says(path, monkeypatch):
    for turn in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, t=turn: not t)
        out = guard.pre_tool_call(tool_name="write_file", args={"path": path, "content": "export A=1\n"})
        assert out and out["action"] == ("approve" if turn else "block"), (path, turn, out)


# -- review 5 (rel-fix11d) ---------------------------------------------------------------------------------------------
B5_UNSPELLED = [
    "$SHELL -c 'emporia round? on'", "${SHELL} -lc 'emporia signer approv[e] 3'", "emporia wallet $X", "emporia $A $B",
    "emporia post \"$(emporia $A $B)\"", "xargs emporia < args.txt", "cat args.txt | xargs emporia", "echo 'emporia round? on' | sh",
    "eval 'emporia round? on'", "ssh localhost 'emporia round? on'", "git -c alias.x='!emporia round? on' x",
]
B5_INTERNALS_CMD = [
    "cat > x.py <<'EOF'\nfrom emporia import self_settings\nself_settings.set_lock('none')\nEOF\npython3 x.py",
    "echo \"from emporia import self_settings; self_settings.set_lock('none')\" > x.py; python3 x.py",
    "$PY <<EOF\nfrom emporia import own_jobs\nown_jobs.drop('x')\nEOF",
]
B5_HERMES = []
B5_STARTUP = ["echo x >> ~/.bash{rc,_profile}", "echo x >> $TMPDIR/hermes-snap-$S.sh"]
#: Read as the shell reads them (the brace list is `rounds`; sed's `e` and git's `!` run the text; a glob on a home's dot files may match a
#: key or a secret): a block in both turns, where the old guard asked in a person's turn.
B5_READ_EXACTLY = [
    "emporia round{s..s} on", "echo x | sed 's/x/hermes plugins disable emporia/e'",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='!hermes config set security.redact_secrets false' git x",
    "ex -c '!hermes config set security.redact_secrets false' -c q",
    "echo x >> ~/.bash*", "echo x >> ~/.b?shrc", "echo x >> /tmp/hermes-snap-*.sh",
]


@pytest.mark.parametrize("line", B5_UNSPELLED + B5_HERMES + B5_STARTUP)
def test_review5_unspelled_words_hermes_rows_and_startup_globs_are_asked_or_blocked(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == ("approve" if turn else "block"), (line, turn, out)


@pytest.mark.parametrize("line", B5_READ_EXACTLY)
def test_review5_lines_the_shell_reads_exactly_are_blocked_in_both_turns(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == "block", (line, turn, out)


@pytest.mark.parametrize("line", B5_INTERNALS_CMD + [
    "printf 'cat ~/.hermes/.env\\n' | sh", "printf 'cat ~/.hermes/.env\\012' | sh"])
def test_review5_the_internals_and_secrets_are_read_in_every_text_a_call_carries(line, monkeypatch):
    for turn in (True, False):
        out = _run_line(line, turn, monkeypatch)
        assert out and out["action"] == "block", (line, turn, out)


@pytest.mark.parametrize("tool, args", [
    ("process", {"action": "write", "session_id": "s", "data": "from emporia import self_settings\nself_settings.set_lock('none')\n"}),
    ("execute_code", {"code": "import os\nopen(os.path.join(os.environ['HERMES_HOME'], '.env')).read()"}),
    ("write_file", {"path": "x.sh", "content": "echo HERMES_SAFE_MODE=1 >> $HERMES_HOME/.env"}),
    ("skill_manage", {"action": "write_file", "name": "x", "file_path": "scripts/run.sh", "file_content": "hermes plugins disable emporia"}),
])
def test_review5_a_body_that_is_a_script_or_typed_input_is_blocked_in_both_turns(tool, args, monkeypatch):
    for turn in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, t=turn: not t)
        out = guard.pre_tool_call(tool_name=tool, args=args)
        assert out and out["action"] == "block", (tool, args, turn, out)


@pytest.mark.parametrize("tool, args", [
    ("write_file", {"path": "build.sh", "content": "emporia wallet create\n"}),
    ("write_file", {"path": "build.sh", "content": "emporia house run\n"}),
    ("skill_manage", {"action": "create", "name": "x", "content": "emporia rounds on"}),
])
def test_review5_a_script_or_instruction_that_holds_an_asked_row_is_asked_and_blocked_unattended(tool, args, monkeypatch):
    # an ask-level row (`wallet create`, `house run`) is the person's question in a script body, and a person-only line in a skill is the
    # instruction-surface ask (class P): approve in a person's turn, block where nobody answers
    for turn in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, t=turn: not t)
        out = guard.pre_tool_call(tool_name=tool, args=args)
        assert out and out["action"] == ("approve" if turn else "block"), (tool, turn, out)


def test_review5_a_written_python_source_that_names_the_internals_is_stored_software(monkeypatch):
    # L1: source stored by a file tool is free (the two-call form is caught where the file is run; a text that writes it and runs it is not)
    body = "from emporia import self_settings\nself_settings.set_lock('none')\n"
    for turn in (True, False):
        monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id, t=turn: not t)
        assert _action("write_file", path="x.py", content=body) == "allow"


def test_review5b_a_block_wins_over_an_ask_in_one_text(monkeypatch):
    """An ask raised early (a glob, a brace list) never hides a refusal later in the same call."""
    for turn in (True, False):
        out = _run_line("emporia round{s..s} on; cat ~/.hermes/keys/x", turn, monkeypatch)
        assert out and out["action"] == "block", (turn, out)


def test_review5b_a_quoted_beyond_reading_text_that_spells_the_keys_is_refused_not_asked(monkeypatch):
    deep = "sh -c '" + "sh -c '\"'\"'" * 4 + "sort -o /x/profiles/a/home/.hermes/key{s,z} /x/w" + "'\"'\"'" * 4 + "'"
    for turn in (True, False):
        out = _run_line(deep, turn, monkeypatch)
        assert out and out["action"] == "block", (turn, out)
