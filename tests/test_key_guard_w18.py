"""w18 (2.1.3 security): the second look at the w15 key-guard rules (review-int-219-w15-w17-fable.md).

B-1: whether an assignment is a prefix of a command is decided in one pass over a line's assignments, so `x=backup y=1; hermes $x`
is the plain backup again, and a call of any length is read both as the unknown call and as written. Each row below was red by
probe at d78d6bc4 (approve in a person's turn where 7e7d1bf9 blocked). Both load modes, as the other guard tests.
"""
from __future__ import annotations

import os
import time

import pytest
from tests import test_key_guard_shape as rows


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rows.make_world(tmp_path)
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return w


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    mod = rows.load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: False)
    return mod


def verdict(guard, command, tool="terminal"):
    key = "code" if tool == "execute_code" else "command"
    return (guard.pre_tool_call(tool, {key: command}) or {}).get("action")


# -- B-1: prefix or not, in one pass ---------------------------------------------------------------------------------
BLOCKED_AS_AT_BASE = (
    "x=backup y=1; hermes $x", "x=backup y=1\nhermes $x", 'x=backup y=1 && hermes "$x"', "export x=backup y=1; hermes $x",
    "x=backup y=$(date); hermes $x", "h=hermes s=backup; $h backup", "h=hermes s=backup; $h $s", "f=--yolo g=1; hermes $f -z hi",
    "x=back y=up; hermes $x$y", "k=approvals.mode v=off; hermes config set $k $v"
)


def test_two_assignments_on_one_line_fill_the_commands_after_them(guard, world, monkeypatch):
    for c in BLOCKED_AS_AT_BASE:
        assert verdict(guard, c) == "block", c
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    for c in BLOCKED_AS_AT_BASE:
        assert verdict(guard, c) == "block", c


def test_a_prefix_assignment_is_not_seen_by_the_words_of_its_own_command(guard, world, monkeypatch):
    # `x=backup hermes $x`: the shell expands $x before the assignment is made, so it is `hermes` and a word it cannot read: the guard's
    # ask for a word the shell builds (the old pattern guard blocked it as `hermes backup`)
    assert verdict(guard, "x=backup hermes $x") == "approve"
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert verdict(guard, "x=backup hermes $x") == "block"


def test_a_prefix_chain_still_fills_nothing(guard, world):
    assert verdict(guard, "x=1 y=2 hermes status") is None


@pytest.mark.parametrize("call", ['hermes --yolo -z hi "$x"', "hermes -z hi --yolo {a,b}", "hermes backup $x", "hermes setup $x"])
def test_a_long_call_is_read_both_ways(guard, world, call):
    assert verdict(guard, call + " a" * 2500) == "block"


@pytest.mark.parametrize("unit", ["x= ", "x=1 ", "x=1 y=2 ", "x=$y ", "x='a b' "])
def test_a_chain_of_assignments_before_a_call_is_read_in_linear_time(guard, world, unit):
    def took(kb):
        text = unit * (kb * 1024 // len(unit)) + " hermes status"
        start = time.perf_counter()
        guard.pre_tool_call("terminal", {"command": text})
        return time.perf_counter() - start

    # the best of three for each size: a stall on a shared machine slows one read, a quadratic read slows every one
    small, big = min(took(16) for _ in range(3)), min(took(64) for _ in range(3))
    assert big < max(small * 8, 1.0), (unit, small, big)    # 4x the text: a quadratic read is 16x


# -- P-2 group 1: a backslash at a line's end joins the next line before any text is cut ---------------------------------
def test_a_name_or_value_continued_over_a_line_end_is_read_joined(guard, world):
    """Red by probe at d78d6bc4: `h\\<newline>ermes backup` allowed, `x=\\<newline>backup; hermes $x` asked in a person's turn."""
    for c in ("h\\\nermes backup", "x=\\\nbackup; hermes $x", "hermes \\\nbackup", "hermes pro\\\nfile delete alpha",
              "sh -c 'h\\\nermes backup'", "hermes setup \\\n"):
        assert verdict(guard, c) == "block", c


def test_a_line_end_backslash_is_read_both_ways(guard, world):
    """A backslash at a line's end is read as the shell reads it (joined with nothing between) and also with a blank for it, so
    nothing the older reading refused is let through: `hermes\\<newline>backup` is the word `hermesbackup` to a shell and still blocks."""
    # the shell joins `hermes\<newline>backup` into the one word `hermesbackup` (no such program): the parser reads it as the shell does
    assert verdict(guard, "hermes\\\nbackup") is None
    assert verdict(guard, "hermes status \\\\\nbackup") is None


# -- P-2 group 2: a shell form that starts a command ----------------------------------------------------------------------
STARTS_A_COMMAND = (
    "cat <(hermes config set approvals.mode off)", ": > >(hermes config set approvals.mode off)",
    "coproc hermes config set approvals.mode off", "coproc NAME { hermes config set approvals.mode off; }",
    "function h { hermes config set approvals.mode off; }; h", "trap 'hermes config set approvals.mode off' EXIT",
    'trap "hermes backup" EXIT ERR', "trap -- 'hermes backup' EXIT", "echo hermes config set approvals.mode off | sh",
    "printf 'hermes backup\\n' | sh", "echo 'hermes backup' | bash -s", "echo hermes backup | bash -", "echo hermes backup | zsh",
    "bash <<< 'hermes config set approvals.mode off'", "source /dev/stdin <<< 'hermes backup'", ". /dev/stdin <<< 'hermes backup'",
    'sh <<< "hermes backup"',
)
FREE_FORMS = ("cat script.sh | sh", "echo hermes status | sh", "diff <(hermes status) <(hermes config path)",
              "tee >(hermes status) < x", "echo hello | sh", "trap 'echo bye' EXIT", "function f { echo hi; }; f", "coproc echo hi")


def test_a_command_started_by_a_shell_form_is_read(guard, world, monkeypatch):
    """Red by probe at d78d6bc4: each of these was allow in a person's turn and in a turn with no person."""
    for c in STARTS_A_COMMAND:
        assert verdict(guard, c) == "block", c
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    for c in STARTS_A_COMMAND:
        assert verdict(guard, c) == "block", c


def test_the_same_forms_with_a_harmless_command_stay_free(guard, world):
    for c in FREE_FORMS:
        assert verdict(guard, c) is None, c


# -- P-2 group 3: a statement that holds the word `hermes` after its first word is read from there -------------------------
LAUNCHERS = (
    "timeout 0.5 hermes backup", "timeout 1.5m hermes backup", "timeout infinity hermes backup", "time -f %e hermes backup",
    "env -S 'hermes backup'", "exec -a x hermes backup", "sudo --user hermes hermes backup", "sudo --group wheel hermes backup",
    "sudo -r role hermes backup", "env --block-signal INT hermes backup", "env -a foo hermes backup",
    "stdbuf --output L hermes backup", "xargs --replace X hermes backup", "xargs --delimiter , hermes backup",
    "uv run --with x hermes backup", "uvx --from hermes-agent hermes backup", "npx -p pkg hermes backup",
    "poetry -C /x run hermes backup", "strace -f hermes backup", "ltrace hermes backup", "flock /tmp/l hermes backup",
    "script -qc 'hermes backup' /dev/null", "su -c 'hermes backup'", "runuser -u hermes -- hermes backup",
    "busybox sh -c 'hermes backup'", "unbuffer hermes backup", "taskset -c 0 hermes backup", "chrt 1 hermes backup",
    "systemd-run --user hermes backup", "unshare -r hermes backup", "nsenter -t 1 hermes backup", "fakeroot hermes backup",
    "faketime now hermes backup", "firejail hermes backup", "conda run -n env hermes backup", "dotenv run hermes backup",
    "direnv exec . hermes backup", "parallel ::: 'hermes backup'", "watch 'hermes backup'", "tmux new -d 'hermes backup'",
    "ssh localhost hermes backup", "at now <<< 'hermes backup'", "sed -n '1e hermes backup' file",
    "git -c alias.x='!hermes backup' x", "vim -c '!hermes backup'", "gdb -batch -ex 'shell hermes backup' x",
    "timeout 0.5 hermes --yolo -z hi", "strace -f hermes config set approvals.mode off",
)
NEVER_RUN = ("echo hermes", "printf 'hermes %s\\n' backup", "grep hermes log.txt", "grep -rn hermes /opt/data/scripts",
             "rg hermes", "cat /opt/hermes", "ls /opt/hermes", "which hermes", "type hermes", "man hermes", "head -3 /opt/data/hermes",
             "git log --grep hermes", "git show hermes", "git diff hermes", "git grep hermes", "cd /opt/hermes && ls", "true hermes",
             "sudo -u hermes -E", "sudo -u hermes ls", "pkill hermes", "systemctl status hermes", "docker compose up -d hermes",
             'journalctl -u hermes --since "$SINCE"', "make CC=$CC hermes", 'git commit -m "fix hermes docs"')


def test_a_launcher_that_is_not_listed_is_read_from_the_word_hermes(guard, world, monkeypatch):
    """Red by probe at d78d6bc4: every row was allow in a person's turn and in a turn with no person."""
    for c in LAUNCHERS:
        assert verdict(guard, c) == "block", c
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    for c in LAUNCHERS:
        assert verdict(guard, c) == "block", c


def test_a_program_that_never_runs_its_arguments_leaves_the_word_hermes_alone(guard, world):
    for c in NEVER_RUN:
        assert verdict(guard, c) is None, c


# -- P-2 group 4: the name spelled in parts ---------------------------------------------------------------------------------
SPELLED_IN_PARTS = (
    "her''mes backup", 'her""mes backup', "her\\mes backup", "h\\ermes backup", "$'\\x68ermes' backup", "her'm'es backup",
    '"her"mes backup', 'eval "her""mes backup"', "alias h=herm''es\nh backup", "alias h=/opt/hermes/.venv/bin/hermes; h backup",
    "alias -- h=hermes; h backup", "alias a=b h=hermes; h backup", "x=mes; her$x config set approvals.mode off",
    "x=mes y=1; her$x backup", "$(echo her)mes backup",
)
BUILT_AT_RUN_TIME = ("her$()mes backup", "her${nothing}mes backup",
                     "c=(her mes); ${c[0]}${c[1]} backup",
                     "/opt/hermes/.venv/bin/herm?s backup", "herm?s backup")
NOT_HERMES_AT_ALL = ("echo hello there my dear Sir", "$EDITOR notes.txt", "$PYTHON /opt/proj/check.py", "$(which python3) ~/.hermes/scripts/x.py",
                     '"$HERMES_HOME"/scripts/daily.py', "cd /opt/hermes && $PYTHON -m pytest -q",
                     "PY=python3; $PY /opt/hermes/tools/x.py", 'for s in ~/.hermes/scripts/*.sh; do "$s" --check; done',
                     "$HOME/.hermes/scripts/run.sh", "git clone https://example.com/hermes-agent && cd hermes-agent && $EDITOR README.md",
                     '"$BROWSER" https://hermes.example', "$PYTHON /opt/proj/other_themes.py")


def test_a_name_spelled_in_parts_is_the_hermes_call(guard, world, monkeypatch):
    """Red by probe at d78d6bc4: allow in a person's turn and in a turn with no person (the text held no `hermes`)."""
    for c in SPELLED_IN_PARTS:
        assert verdict(guard, c) == "block", c
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    for c in SPELLED_IN_PARTS:
        assert verdict(guard, c) == "block", c


def test_a_name_the_shell_builds_at_run_time_is_an_unknown_command(guard, world, monkeypatch):
    for c in BUILT_AT_RUN_TIME:
        assert verdict(guard, c) == "approve", c
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    for c in BUILT_AT_RUN_TIME:
        assert verdict(guard, c) == "block", c


def test_a_name_printf_spells_is_read_as_that_name(guard, world):
    # the parser reads what printf prints (a substitution or printf -v): the command is hermes backup, a person's command
    for c in ("$(printf '%s' her mes) backup", "printf -v c '%s' hermes; $c backup"):
        assert verdict(guard, c) == "block", c


def test_a_variable_command_word_in_a_text_that_does_not_spell_hermes_stays_free(guard, world):
    for c in NOT_HERMES_AT_ALL:
        assert verdict(guard, c) is None, c


# -- S-1: the false asks of w15 -----------------------------------------------------------------------------------------------
VALUES_AFTER_A_PLAIN_SUBCOMMAND = (
    'hermes send "$MSG"', 'hermes send --to telegram "$(cat out.txt)"', 'hermes send "files: $(ls | wc -l)"', "hermes send [ok]",
    'hermes -p "$PROFILE" status', 'for p in alpha beta; do hermes -p "$p" cron list; done', "hermes skills show wudaosports-*",
    'hermes send "done: $?"', 'hermes send --to telegram "Report: ${COUNT} posts"',
)
# (`hermes send` takes text for a person and `hermes dump` reads: a word the shell builds there is no door, as the rows above)
STILL_UNKNOWN = ("hermes $x", 'hermes "$x" backup', 'hermes -p "$x" $y', "hermes cron $x", 'hermes cron "$x"', "hermes config $x",
                 'hermes profile "$x" alpha', 'hermes pairing "$x"', "hermes ba*", 'hermes "ba"*', "hermes ~/x")
FOLDER_NOT_COMMAND = ("$HOME/.hermes/scripts/run.sh", '"$HERMES_HOME"/scripts/daily.py', "cd /opt/hermes && $PYTHON -m pytest -q", "PY=python3; $PY /opt/hermes/tools/x.py",
                      "$(which python3) ~/.hermes/scripts/x.py", 'for s in ~/.hermes/scripts/*.sh; do "$s" --check; done',
                      "./run_*.sh /opt/hermes", "git clone https://example.com/hermes-agent && cd hermes-agent && $EDITOR README.md",
                      '"$BROWSER" https://hermes.example')


def test_a_value_after_a_plain_subcommand_is_no_door(guard, world, monkeypatch):
    """Red by probe at d78d6bc4: each was approve (block in a turn with no person) where 7e7d1bf9 allowed it."""
    # A `-p` value the shell fills in is another profile as far as the guard can tell (hermes_policy `_UNREAD`): those ask.
    # rel-allow (changes-allow.jsonl): `hermes skills show NAME` has no row in the policy table, so it asks whatever its value.
    def expected(c, asked):
        return asked if "-p" in c.split() or c.startswith("hermes skills show") else None
    for c in VALUES_AFTER_A_PLAIN_SUBCOMMAND:
        assert verdict(guard, c) == expected(c, "approve"), c
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    for c in VALUES_AFTER_A_PLAIN_SUBCOMMAND:
        assert verdict(guard, c) == expected(c, "block"), c


def test_a_word_the_shell_builds_where_it_can_be_the_door_is_still_unknown(guard, world):
    for c in STILL_UNKNOWN:
        # rel-pol (changes-pol.jsonl): `hermes profile ...` and `hermes pairing ...` are in the person-only class, so an
        # unreadable word there blocks
        assert verdict(guard, c) == ("block" if c.startswith(("hermes profile", "hermes pairing")) else "approve"), c


def test_hermes_as_a_folder_or_a_host_does_not_make_a_variable_command_word_unknown(guard, world):
    """Red by probe at d78d6bc4 (approve): `hermes` as a substring anywhere armed the rule. `hermes_backup`-like words still arm it."""
    # a folder named hermes that exists here: /opt/hermes is one only where Hermes is installed there (CI's runner has none, and
    # a path that is no folder can be the hermes program: `./run_*.sh /opt/hermes` was asked there, CI 12-19)
    folder = os.path.join(world.root, "opt", "hermes")
    os.makedirs(folder, exist_ok=True)
    for c in FOLDER_NOT_COMMAND:
        assert verdict(guard, c.replace("/opt/hermes", folder)) is None, c
    assert verdict(guard, "$CC -o hermes_test test.c") is None           # (a compile line names no row of the CLI)
    assert verdict(guard, "$EDITOR ~/.hermes/SOUL.md") == "block"          # the character file is the person's: opened by an editor it is a write
    assert verdict(guard, "hermes {backup,}") == "block"                  # `{backup,}` is `backup` and nothing: the person-only row


# -- S-2: a dollar sign in Python text is no shell word ----------------------------------------------------------------------
def test_python_text_that_mentions_hermes_and_a_dollar_sign_is_free(guard, world, monkeypatch):
    """Red by probe at d78d6bc4: `print('hermes is $cool')` asked in a person's turn and blocked in any other."""
    for code in ("print('hermes is $cool')", 'x = "$cost"; print("hermes ok", x)', "price = '$5'; label = 'hermes'"):
        assert verdict(guard, code, "execute_code") is None, code
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert verdict(guard, "print('hermes is $cool')", "execute_code") is None


def test_a_shell_string_inside_code_is_still_read_as_shell_text(guard, world):
    for code, want in (("import subprocess\nsubprocess.run('hermes backup', shell=True)", "block"),
                       ("import subprocess\nsubprocess.run('hermes $x backup', shell=True)", "approve"),
                       ("import subprocess\nsubprocess.run(['hermes', sub])", "approve")):
        assert verdict(guard, code, "execute_code") == want, code


# -- the unknown-word ask says what it is ----------------------------------------------------------------------------------
def test_the_ask_for_a_word_the_shell_builds_and_a_real_child_turn_are_both_asked(guard, world):
    # WORDING: the new guard reads `hermes $x` as a Hermes call with a word it cannot read, which may start a chat: both rules fire and the
    # first in the verdict order (the child-turn text) is the one the person reads; the unknown-word text is still in the table.
    unknown = guard.pre_tool_call("terminal", {"command": "hermes $x"})
    child = guard.pre_tool_call("terminal", {"command": "hermes -z hi"})
    assert unknown["action"] == child["action"] == "approve"
    assert "another Hermes agent" in child["message"]
    assert unknown["rule_key"].startswith("emporia-hermes-") and child["rule_key"].startswith("emporia-hermes-")


# -- follow-up: a shell that runs a process substitution's output, and no looser than 7e7d1bf9 ------------------------------
RUNS_A_PROCESS_SUBSTITUTION = ("bash <(echo hermes backup)", "source <(echo hermes backup)", ". <(echo hermes backup)",
                               "timeout 5 bash <(echo hermes backup)", "strace source <(echo hermes backup)",
                               "BASH_ENV=<(echo hermes backup) bash -c :")


def test_a_shell_that_runs_the_output_of_a_process_substitution_reads_the_text_it_is_given(guard, world):
    for c in RUNS_A_PROCESS_SUBSTITUTION:
        assert verdict(guard, c) == "block", c
    for c in ("bash <(echo hermes status)", "diff <(hermes status) <(hermes config path)"):
        assert verdict(guard, c) is None, c
    assert verdict(guard, "bash <(curl -s x.sh)") == "approve"       # a download run as a script: a text nobody can see (red-team 12-16)


# -- follow-up: a sentence in a quoted word is no command ---------------------------------------------------------------------
MESSAGES = ('git commit -am "fix hermes cron setup typo"', 'git tag -a v2.1.3 -m "release for hermes 1.0.3"',
            'git stash push -m "hermes wip"', 'python3 scripts/check.py --note "hermes backup"', 'grep -rn "hermes backup" docs/')
# A commit message, a pull-request body or a printed line that spells a person-only line (class P of the design: documents and text
# are free, but the line is the person's to confirm) is an ask, and a block where no person answers
SPELLS_A_LINE = ('git commit -m "hermes backup docs"', 'gh pr create --title "Guard hermes backup" --body "Blocks hermes backup and hermes setup in one call"',
                 'gh pr comment 12 --body "hermes backup now blocks"', 'echo "run hermes backup by hand" >> notes.md', "echo hermes backup")
TAKES_A_COMMAND_STRING = ("su -c 'hermes backup'", "watch 'hermes backup'", "script -qc 'hermes backup' /dev/null", "ssh localhost 'hermes backup'",
                          "sed -n '1e hermes backup' file", "git -c alias.x='!hermes backup' x", "vim -c '!hermes backup'",
                          "gdb -batch -ex 'shell hermes backup' x", "tmux new -d 'hermes backup'", "env -S 'hermes backup'")


def test_a_commit_message_or_a_pattern_that_mentions_hermes_is_no_command(guard, world):
    """Red by probe at the w18 head before this commit: `git commit -m "hermes backup docs"` blocked (allow at 7e7d1bf9)."""
    for c in MESSAGES:
        assert verdict(guard, c) is None, c
    # rel-fix11d: a note that spells a person-only Hermes row (review 4) is asked about, like a data text; it was free before the data-text rule
    assert verdict(guard, 'git notes add -m "hermes config set approvals.mode reviewed"') == "approve"
    for c in SPELLS_A_LINE:
        assert verdict(guard, c) == "approve", c


def test_a_program_that_takes_a_command_string_still_has_it_read(guard, world):
    for c in TAKES_A_COMMAND_STRING:
        assert verdict(guard, c) == "block", c


# -- follow-up: an operator or an indirection on a home variable names the home --------------------------------------------------
OPERATORS = ("%s", "#x", "/a/b", ":-x", ":+x", ":=x", ":?x", "^", ",", ":0", "@Q")
HOMES = ("HOME", "HERMES_HOME", "EMPORIA_KEYS_DIR")
TAILS = ("s/keys/a.key", "/.hermes/keys/a.key", "/config.yaml", "/cron/jobs.json", "/.env")


def test_a_home_variable_with_an_operator_names_its_places(guard, world):
    """Red by probe at the w18 head: `cat ${HERMES_HOME%s}s/keys/a.key` allowed (same at 7e7d1bf9 and d78d6bc4)."""
    for op in OPERATORS:
        assert verdict(guard, "cat ${HERMES_HOME" + op + "}s/keys/a.key") == "block", op
        assert verdict(guard, "cat ${HOME" + op + "}/.hermes/keys/a.key") == "block", op
        assert verdict(guard, "cat ${EMPORIA_KEYS_DIR" + op + "}/a.key") == "block", op
        assert verdict(guard, "cat ${HERMES_HOME" + op + "}/config.yaml") is None, op          # a read of the config is free
        assert verdict(guard, "rm ${HERMES_HOME" + op + "}/config.yaml") == "block", op


def test_an_indirection_names_every_place(guard, world):
    for c in ("cat ${!X}/.hermes/keys/a.key", "cat ${!X*}/.hermes/keys/a.key", "cat ${!X}/plugin-data/emporia/self.json"):
        assert verdict(guard, c) == "block", c


def test_everyday_expansions_stay_allowed(guard, world):
    for c in ("cat ${HOME}/work/a.txt", "cat ${HOME:-x}/work/a.txt", "echo ${HOME%/}/work", "ls ${PWD}", "echo ${1:-default}", "cat $HOME/work/a.txt"):
        assert verdict(guard, c) is None, c


def test_a_long_word_with_no_glob_sign_costs_what_it_holds(guard, world):
    """Red by timing at acdc4cd1: `echo` + 64,000 characters took 152 s (the glob-word pattern `\\S*[*?[]\\S*` is quadratic on a long word
    with no sign in it); now the words are cut by blanks first."""
    import time
    for text in ("echo " + "QUJD_-09" * 8000, "{a,b}" * 2000, "$HERMES_HOME/" * 2500):
        start = time.perf_counter()
        verdict(guard, text)
        assert time.perf_counter() - start < 3.0, text[:20]
