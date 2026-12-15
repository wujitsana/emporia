"""The guards' patterns are read in linear time: a `pre_tool_call` hook must never stall the agent.

Catalog review of 2.1.2 (12-11): after `sudo`, each `-x` could be an option or the argument of the option before it
(the `hermes -p` branch had the same shape), so a command naming the Emporia CLI behind a run of them and then a word
that does not fit was tried in exponentially many ways: 40 tokens took minutes. Keeping `-` out of an argument is not
enough by itself: `sudo -u sudo -u sudo ...` is still read in two ways a step, a launcher being a fine argument, and
with `timeout`, `nice` and `watch` among the launchers no single reading can be picked ahead (`sudo -u timeout 5`:
the user `timeout`, or the launcher). The lead of a command is now read as a table of steps that keeps every reading
at once (`_shell.Lead`), and the other patterns of the guard files that read the same text more than once (a search
restarted at every `hermes` of a line, three `\\s*` in a row in a patch header, a name before `.priv`) read it once.

Each case holds a time bound and what the guard still answers.
"""
import itertools
import re
import shlex
import time
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def _load(name):
    return load_plugin_module(name, "emporia_linear_{name}")


guard = _load("key_guard")
desktop_guard = _load("desktop_guard")
shell = _load("_shell")
reader = _load("shell_read")

RUN = 40                                    # the review's size: about 40 repeated tokens
FAST = 0.05                                 # seconds; measured: under 0.2 ms for the pattern, under 15 ms for the hook
READS_A_SLASH_WORD = "emporia status --relay r.example/games/on"   # passes as a command word, asks when every word is read


def best(fn, times=5):
    """The best of a few runs, in seconds (`time.perf_counter`): the first run of a process also pays for imports."""
    took = []
    for _ in range(times):
        start = time.perf_counter()
        fn()
        took.append(time.perf_counter() - start)
    return min(took)


def action(command):
    return (guard.pre_tool_call("terminal", {"command": command}) or {}).get("action")


# -- the lead of a command (the review's case) ----------------------------------------------------------------------
#: (the launcher and its run of tokens, what the guard says with the CLI right after it: None = a command word)
#: rel-pol / rel-inl2 (changes-pol.jsonl): a `-p NAME` of another profile and a `python -m emporia...` launch (not the CLI) are asked in the
#: person's turn, so the leads that end in them read `approve`, not a plain command word, in front of the CLI.
LEADS = [
    pytest.param("sudo" + " -x" * RUN, None, id="sudo -x -x ..."),
    pytest.param("hermes" + " -p" * RUN, "approve", id="hermes -p -p ... (an argument does not start with -)"),
    pytest.param("hermes" + " -p shop" * RUN, "approve", id="hermes -p NAME -p NAME ..."),
    pytest.param("hermes" + " --profile=shop -p shop" * (RUN // 2), "approve", id="hermes --profile=NAME -p NAME ..."),
    # a launcher as an option's argument: `sudo -u sudo` is still exponential in a pattern that only keeps `-` out
    # of arguments; the others are here so that each launcher is covered
    pytest.param("sudo" + " -u sudo" * RUN, None, id="sudo -u sudo ..."),
    pytest.param("sudo" + " -E python -m" * RUN, "approve", id="sudo -E python -m ..."),
    pytest.param("sudo" + " -E hermes -p hermes" * RUN, "approve", id="sudo -E hermes -p hermes ..."),
    pytest.param("sudo" + " -E env" * RUN + " -E uv run", None, id="sudo -E env ... uv run"),
    # timeout, nice, watch: their options, and each as the word after a sudo option (an argument, or the launcher)
    pytest.param("timeout" + " -k 5" * RUN + " 10", None, id="timeout -k 5 -k 5 ... 10"),
    pytest.param("timeout" + " -k" * RUN + " 5s", None, id="timeout -k -k ... 5s"),
    pytest.param("timeout" + " --foreground -s KILL" * RUN + " 2.5m", None, id="timeout --foreground -s KILL ... 2.5m"),
    pytest.param("watch" + " -n 5 -d --no-title" * RUN, None, id="watch -n 5 -d --no-title ..."),
    pytest.param("watch" + " -n" * RUN, None, id="watch -n -n ..."),
    pytest.param("nice -n 5" + " nice -5 nice --adjustment=-5 nice" * RUN, None, id="nice -n 5 nice -5 ..."),
    pytest.param("sudo" + " -u timeout -k 5" * RUN + " 10", None, id="sudo -u timeout -k 5 ... 10"),
    pytest.param("sudo" + " -u timeout 5 sudo" * RUN, None, id="sudo -u timeout 5 sudo ..."),
    pytest.param("sudo" + " -u timeout 5" * RUN, "approve", id="sudo -u timeout 5 -u ... (an option after the duration)"),
    pytest.param("sudo" + " -u timeout -v 5" * RUN, None, id="sudo -u timeout -v 5 ..."),
    pytest.param("sudo" + " -u watch -n 5 -x nice -n 5" * RUN, None, id="sudo -u watch -n 5 -x nice -n 5 ..."),
    pytest.param("timeout" + " -s timeout" * RUN + " 5 sudo" + " -k timeout" * RUN + " 5", None, id="timeout -s timeout ... 5 sudo -k timeout ... 5"),
    pytest.param("timeout" + " -k 5" * RUN, None, id="timeout -k 5 ... -k 5 (the last 5 its duration)"),
    pytest.param("timeout" + " -s KILL" * RUN, "approve", id="timeout -s KILL ... with no duration"),
]


@pytest.mark.parametrize("lead, with_cli", LEADS)
@pytest.mark.parametrize("word", ["", "zzz? "], ids=["then the CLI", "then a word that does not fit"])
def test_a_run_of_launcher_options_is_read_in_linear_time(lead, with_cli, word):
    stmt = f"{lead} {word}"
    took = best(lambda: guard._COMMAND_LEAD.fullmatch(stmt))
    assert took < FAST, f"the lead pattern took {took * 1000:.1f} ms on {len(stmt)} characters"
    command = stmt + READS_A_SLASH_WORD
    took = best(lambda: action(command))
    assert took < FAST, f"the hook took {took * 1000:.1f} ms on {len(command)} characters"
    # a word that does not fit means the statement only names the CLI: every word of it is read
    assert action(command) == ("approve" if word else with_cli)
    # a person-only command stays refused either way; `python -m emporia` is a module launch (rel-inl2: asked, never allowed)
    # (with a word that does not fit after `python -m`, the person-only command named behind it is read as named: block, rel-inl2)
    assert action(f"{stmt}emporia wallet backup") == ("approve" if lead.endswith("python -m") and not word else "block")


def test_a_hundred_times_the_run_takes_about_a_hundred_times_as_long():
    """Linear, not only fast at 40: 4,000 tokens stay far under a second (the old pattern never returned)."""
    for lead in ("sudo" + " -x" * 4000, "hermes" + " -p shop" * 4000, "sudo" + " -u sudo" * 4000,
                 "sudo" + " -E hermes -p hermes" * 2000, "sudo" + " -u timeout -k 5" * 1300 + " 10",
                 "watch" + " -n 5 -d" * 1300 + " sudo" + " -u timeout 5 sudo -u nice -n 5" * 600):
        for word in ("", "zzz? "):
            stmt = f"{lead} {word}"
            took = best(lambda: guard._COMMAND_LEAD.fullmatch(stmt), times=3)   # noqa: B023 — called in this iteration
            assert took < 0.5, f"{took * 1000:.0f} ms on {len(stmt)} characters ({lead[:24]}…)"
            assert guard._COMMAND_LEAD.fullmatch(stmt) is (word == "")


def _plain_lead():
    """The lead as one plain backtracking pattern (the text it was written as, with the review's fix: an option
    argument does not start with `-`). Slow on long runs, and the reference for what the step table must accept."""
    arg = r"[\w.][\w.-]*"
    timed = (r"""timeout(?:\s+(?:-[ks]\s+[\w.+]+|--?[\w-]+(?:=[\w.+]+)?))*\s+[\d.]+[smhd]?"""
             r"""|nice(?:\s+(?:-n\s*-?\d+|--adjustment=-?\d+|-\d+))?"""
             r"""|watch(?:\s+(?:-n\s*[\d.]+|--interval=[\d.]+|-[a-z]+|--[a-z-]+))*""")
    return (r"""\s*(?:(?:[({!]|\$\(|\w+=\$\()\s*"""
            r"""|(?:if|then|else|elif|do|while|until|time|exec|nohup|command|env\b|uv\s+run|python[\d.]*(?:\s+-m)?"""
            r"""|sudo(?:\s+-\w+(?:\s+""" + arg + r""")?)*|hermes(?:\s+(?:-p|--profile)(?:=|\s+)""" + arg + r""")*|"""
            + timed + "|" + reader.ASSIGNED + r""")\s+)*""")


def test_the_lead_accepts_exactly_what_the_plain_pattern_accepts():
    """Every statement of up to three of these words, with and without a space after it, for both leads: the command
    lead (a path to the binary may follow) and a `$VAR` command."""
    words = ["sudo", "hermes", "uv", "run", "-p", "-x", "--profile", "--profile=a", "-p=a", "a", "if", "python", "-m",
             "env", "A=1", "(", "-", "--x", "python3.1", "time", "$X", "b/",
             "timeout", "nice", "watch", "5", "5s", "-k", "-s", "KILL", "-n", "-n5", "-n2.5", "--interval=2",
             "--adjustment=-5", "-5", "5=3", "-n-5", "-k=5"]
    plain = [re.compile(_plain_lead() + r"""(?:[\w.~/-]*/)?"""), re.compile(_plain_lead() + r"""["']?\$\{?\w+\}?["']?""")]
    ours = [guard._COMMAND_LEAD, guard._VARIABLE_COMMAND]
    wrong = []
    for n in range(4):
        for combo in itertools.product(words, repeat=n):
            for stmt in (" ".join(combo), " ".join(combo) + " "):
                for want, got in zip(plain, ours, strict=True):
                    if bool(want.fullmatch(stmt)) != bool(got.fullmatch(stmt)):
                        wrong.append(stmt)
    assert wrong == []
    # longer ones the plain pattern still finishes: a launcher inside a launcher's options
    for stmt in ("sudo -E hermes -p a --profile b ", "sudo -u hermes -E ", "sudo -E hermes -p hermes --profile=b -p c ",
                 "sudo -E hermes -p uv run ", "sudo -x sudo -y hermes -p a -p b if ", "sudo -E hermes -p a -i --profile b ",
                 "sudo -E uv run sudo -u uv A=1 ", "sudo -E python -m sudo -u python3.11 -m ", "sudo -E hermes -p=a -p b ",
                 # which reading of `timeout` after a sudo option is right depends on all that follows
                 "sudo -u timeout 5 ", "sudo -u timeout ", "sudo -u timeout -k 5 ", "sudo -u timeout -k 5 10 ",
                 "sudo -u timeout -v 10 -E ", "sudo -u timeout --foreground 10 -E ", "sudo -u timeout -s env 5 ",
                 "sudo -u timeout -s hermes --profile 5 -p a ", "sudo -u timeout -s hermes --profile 5 -p a 7 ",
                 "sudo -u timeout -s timeout -k 5 ", "sudo -u watch -n 5=3 ", "sudo -u watch -n2.5 -x env A=1 ",
                 "sudo -u nice --adjustment=-5 nice -n-5 nice -n 5 ", "timeout -k 5 5 time ", "watch -n 5 timeout -k=5 1h (",
                 "timeout 5 nice -n -5 watch --interval=.5 -d sudo -u watch "):
        assert bool(plain[0].fullmatch(stmt)) == bool(guard._COMMAND_LEAD.fullmatch(stmt)), stmt


@pytest.mark.parametrize("lead", ["sudo -u -x", "sudo -u --x", "hermes -p -x", "hermes --profile=-x", "hermes -p -p"])
def test_an_option_argument_that_starts_with_a_dash_is_not_a_command_lead(lead):
    """The one thing the lead no longer accepts (the review's fix). Such a statement only names the CLI, so every word
    is read: stricter, never looser."""
    command = f"{lead} {READS_A_SLASH_WORD}"
    assert action(command) in ("approve", None)
    if not lead.startswith("sudo -u -x"):                   # `-u`, then `-x` as an option of its own: still a lead
        assert action(command) == "approve"
    assert action(f"{lead} emporia wallet backup") == "block"


# -- the other patterns -----------------------------------------------------------------------------------------------
def _patch_paths(pattern, text):
    return [p for m in pattern.finditer(text) for p in guard._hermes.arrow_parts(m.group(1))]


N = 6000
#: (name, the pattern, a text that grows the old cost, a text it must still match, a text it must still not match).
#: Each text took the listed 2.1.2 pattern from a second to more than 20 (quadratic or cubic); now 0.1 to 50 ms.
PATTERNS = [
    ("a patch header then spaces (config)", guard._PATCH_CONFIG, "*** Update" + " " * N,
     "*** Update :\n  ~/.hermes/config.yaml", "*** Update File: notes.txt"),
    ("a patch header then spaces (paths, plugin files)", guard._hermes._PATCH_PATHS, "*** Update" + "\n" * N,
     "*** Move to: a.txt", "*** Remove File: a.txt"),
    ("a patch header then spaces (paths, documents)", guard._doc_ask._PATCH_PATHS, "*** Add" + "\n" * N,
     "*** Add File: a.md", "*** Delete File: a.md"),
    ("a long name with no .priv", guard._KEY_PATHS, "a_" * N + "\n!", "cat alpha@relay.example.priv", "cat alpha.private"),
    ("many /proc/ on a line", guard._ENV_READS, "/proc/ " * N, "cat /proc/$(pgrep hermes)/environ", "ls /proc/1/status"),
    ("many ps on a line", guard._ENV_READS, "ps " * N, "ps aux e", "ps -e"),
    ("ps and a long word of e", guard._ENV_READS, "ps " + "e" * (2 * N) + "!", "ps eww", "ps -ef"),
    ("many docker on a line", guard._OPENS_RELAY, "docker systemctl " * N, "docker compose up emporia-relay", "docker ps"),
    ("many emporia-relay on a line", guard._OPENS_RELAY, "emporia-relay " * N, "emporia_relay.service: systemctl enable", "emporia-relay"),
    ("many relay_server on a line", guard._OPENS_RELAY, "relay_server " * 3 * N, "relay_server --host 0.0.0.0", "relay_server --host 127.0.0.1"),
    ("many hermes on a line (config)", guard._CONFIG_FILE, "hermes " * N, "x; hermes -p a config set A 1", "hermes status"),
    ("many hermes on a line (jobs)", guard._JOB_CHANGE, "hermes " * N, "Hermes -p a cron create x", "hermes cron list"),
    ("many hermes cron on a line", guard._JOB_CHANGE, "hermes cron " * N, "hermes x hermes cron y cron pause", "cron create hermes"),
    ("many hermes on a line (job reads)", guard._jobs._JOB_READ, "hermes " * N, "Hermes -p a cron list", "hermes cron create x"),
    ("many hermes cron on a line (job reads)", guard._jobs._JOB_READ, "hermes cron " * N, "hermes x hermes cron y cron list", "cron list hermes"),
    ("many risky flags on a line", guard._jobs._TERMINAL_RISKY, "--script-x " * N + "--no-agent-y", "x --workdir /a", "--scripts"),
    ("many disabled on a line", guard._PLUGIN_OFF, '"disabled": false, ' * N, "disabled: [emporia]", "disabled: [emporia-notes]"),
    ("many relay on a line", guard._RELAY_MODULES, "relay " * N, "relay x modules add labs", "relay modules list"),
    ("blank lines before a cd", guard._CD, " \n" * 4 * N, "x;\n \n  cd /srv && ls", "abcd /srv && ls"),
    ("blank lines before a cd (plugin files)", guard._hermes._CD, " \n" * 4 * N, "x;\n \n  pushd /srv;", "abcd /srv;"),
    ("blank lines before /yolo", guard._hermes._TYPED_YOLO, " \n" * 4 * N, "hi\n \n  /yolo", "say /yolo"),
    ("a long word of = with no /../", guard._DOTDOT, "x=" * 4 * N + "\n!", "--dir=a/../.hermes/keys", "a/./b"),
    ("many sed on a line (character)", guard._names.CHARACTER_WRITE, "sed " * N, "sed -e x \n-i SOUL.md", "sedate"),
    ("many grep on a line", guard._names.DELETE_VERB, "grep sed perl " * N, "x grep y -rv EMPORIA_ .env", "grep -r x"),
    ("many git on a line", guard._hermes._WRITES, "git sed perl " * N, "git -C x checkout .", "gitk status"),
    ("many patch headers on a line (config)", guard._PATCH_CONFIG, "*** Update File: " * N,
     "*** Move\nto :\n\n a/config.yml", "*** Rename File: config.yaml"),
    ("many patch headers on a line (character)", guard._names.CHARACTER_PATCH, "*** Update File: *** Move to: " * N,
     "x *** Update File: a *** add\n File: b/SOUL.md", "*** Move File to: soul.md"),
    ("many agent access on a line", guard._names.ACCESS_ACTS, "agent access " * N, "agent access a agent\naccess b --mar", "agent accessory --m"),
    ("many config set on a line", guard._WAKE_WRITE, "config set " * N, "config set x config\n set EMPORIA_WAKE", "reconfig set EMPORIA_WAKES"),
    ("a long dotted name of background_review", guard._REVIEW_WRITE, "background_review." * N + "\n!",
     "a..x.background_review.model = 1", "background_reviews.x = 1"),
    ("many hermes in one command", desktop_guard.FRESH_AGENT, "hermes " * N, "x | Hermes -p a chat", "hermes status; chat"),
]


@pytest.mark.parametrize("name, pattern, grows, hit, miss", PATTERNS, ids=[p[0] for p in PATTERNS])
def test_a_text_that_grew_the_old_cost_is_searched_in_linear_time(name, pattern, grows, hit, miss):
    took = best(lambda: pattern.search(grows), times=3)
    assert took < 0.25, f"{name}: {took * 1000:.0f} ms on {len(grows)} characters"
    assert pattern.search(hit), hit
    assert not pattern.search(miss), miss


def test_the_rewritten_patterns_keep_what_their_callers_read():
    """Three of them are read for more than yes or no: the paths of a patch, the folder of a `cd`, a path made normal."""
    assert _patch_paths(guard._hermes._PATCH_PATHS, "*** Update File:   a.txt  \n*** Move to :\n\n b.txt -> c.txt\n*** Add File:  \n") \
        == ["a.txt", "b.txt", "c.txt"]
    assert _patch_paths(guard._doc_ask._PATCH_PATHS, "***Add:File: notes/a.md\n*** Update File: \t \n") == ["notes/a.md"]
    assert [(m.group(2), m.end()) for m in guard._CD.finditer("ls;\n\n   cd '/a b' ; (pushd /c\ncd d && x")] \
        == [(m.group(2), m.end()) for m in re.finditer(
            r"(?:^|[;&|(\n]\s*)(?:cd|pushd)\s+(['\"]?)([^\s;&|'\")]+)\1\s*(?:&&|;|\n)", "ls;\n\n   cd '/a b' ; (pushd /c\ncd d && x")]
    assert [m.group(2) for m in guard._CD.finditer("x;\n \n cd /srv && ls; (pushd /c\n")] == ["/srv", "/c"]
    assert guard._normal("cat a/../.hermes//keys --dir=b/c/../../x 'd/../e' ./f/../g") == "cat .hermes/keys x 'e' ./g"


def test_the_code_a_command_hands_to_python_is_found_in_linear_time():
    """`_python_parts` (the key loaders rule): a here-doc, a here-string, `-c`, text piped in. Its four searches tried
    every python of a line, and the word after every `|`, and its word loop read the rest of a statement for every
    python in it: a 100 KB one-line `ls` of paths took the hook 108 s."""
    for unit in ("python ", "| python ", "x | ", "a|", "python <<X ", "python <<< ", "python -c ", "python -c 'x' ", "ipython;",
                 "python <<X\n", 'sh -c "python x" '):
        text = unit * 8000
        took = best(lambda: guard._python_parts(text), times=2)        # noqa: B023 — called in this iteration
        assert took < 1.0, f"{took * 1000:.0f} ms on {len(text)} characters of {unit!r}"
    took = best(lambda: guard._python_parts("python <<X\n" + "\n" * 40000), times=2)
    assert took < 0.5
    text = ("printf 'x' | python3\ncat a |b/c/python - | python3 x|d|e/pypy3\npython3 - <<EOF\nimport a\n\n  EOF\npython <<< 'print(1)'\n"
            "python3 -c \"import b\nprint(2)\" ; sh -c \"python3 -c 'import c'\" ; ipython -m emporia.identity python -cX")
    assert guard._python_parts(text) == [
        "import a\n", 'python3 -c "import b', "import b\nprint(2)", "import c", "'print(1)'", "printf 'x' ", "cat a ", " - ", " x",
        "import", "import", "-m emporia.identity", "X"]
    for code in ("python3 -c 'from emporia.identity import generate_or_load_keypair'", "echo 'import emporia.agent_wallet' |tee|/usr/bin/python3",
                 "python3 - <<EOF\nfrom emporia import key_source\n\nEOF\n", "python3 <<< 'evm_signer()'"):
        assert action(code) == "block", code
    assert action("grep -rn 'evm_signer(' src/ | head") is None


def test_the_first_on_a_line_text_has_one_home_that_every_file_imports():
    """key_guard_names.py, key_guard_hermes.py and key_guard_config.py import `_shell.first_on_line`: no file holds a copy of its text."""
    for word in (r"\bsed\b", r"\bgit\b", r"/proc/"):
        assert guard._names._first(word) == guard._hermes._first(word) == guard._config._first(word) == shell.first_on_line(word)
    assert shell.first_on_line(r"\bps\b", r"|;&\n") == r"(?:^|(?<=[|;&\n]))(?:(?!\bps\b)[^|;&\n])*+\bps\b"
    pair = re.compile(shell.first_pair_on_line(r"\bagent", r"access\b") + r"[^\n]*\s--[muc]", re.I)
    assert pair.pattern == guard._names.ACCESS_ACTS.pattern


def test_the_whole_hook_stays_fast_on_long_one_line_texts():
    """The hook end to end, on texts a tool call can really carry: a long one-line list of paths under ~/.hermes, a
    long run of launcher options, a blob of name characters, a file of blank lines."""
    texts = [
        "ls " + " ".join(f"/home/u/.hermes/skills/s{i}/SKILL.md" for i in range(1500)),
        "sudo" + " -E hermes -p hermes" * 2000 + " emporia status",
        "echo " + "QUJD_-09" * 8000,
        "x\n" + " \n" * 20000 + "y",
        # second look at int-219 (P-1): Hermes read inside compounds, substitutions and code
        "(hermes config show) " * 1500, "if true; then hermes config show; fi; " * 800, 'echo "$(echo $(echo hermes))" ' * 1000,
        'system("hermes ' * 2000, 'subprocess.run(["hermes","x"]) ' * 1000, "eval hermes " * 2500, "find . -exec hermes x \\; " * 1200,
        "$h hermes " * 3000,
    ]
    for text in texts:
        for tool, args in (("terminal", {"command": text}), ("write_file", {"path": "notes.txt", "content": text})):
            start = time.perf_counter()
            guard.pre_tool_call(tool, dict(args))
            took = time.perf_counter() - start
            assert took < 2.0, f"{tool}: {took:.2f} s on {len(text)} characters ({text[:30]!r}…)"


@pytest.mark.parametrize("unit", ["$HERMES_HOME/", "${HERMES_HOME}", "${HERMES_HOME:?}", "$HOME/"])
def test_a_glued_chain_of_home_variables_costs_what_it_holds(unit, tmp_path, monkeypatch):
    """Second look at int-219 (S-2). Red before the fix: one word of `$HERMES_HOME/` repeated took 0.6 s at 8 KB and 9 s at 32 KB
    (shlex joins a word one character at a time, and the filled word is 50 times as long). A word past 4,096 characters is
    no longer given to shlex."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "alpha"))
    took = {}
    for size in (8000, 32000):
        text = unit * (size // len(unit))
        took[size] = best(lambda: guard.pre_tool_call("terminal", {"command": text}), times=2)      # noqa: B023
        assert took[size] < 4.0, f"{took[size]:.2f} s on {size} characters of {unit!r}"
    assert took[32000] < max(8 * took[8000], 1.0), took


# -- the rule for a protected place (key_guard_shape): bounded work per call ------------------------------------------
shape = _load("key_guard_shape")
facts = _load("guard_facts")

#: Units a command can repeat: working-folder changes, globs, braces, variables, quotes, substitutions, nested shells,
#: unfinished quotes and brackets, here-docs, and the names of the places themselves.
SHAPE_UNITS = ["cd /srv/a; ", "cd x && ", "pushd /a/b; ", "cd ..; ", "ls /*/*/*/*.zz; ", "cat /a/{b,c}/{d,e}; ", "echo $A/$B/$C; ",
               "rm \"a b\" 'c d'; ", "x=$(echo y); ", "\x60echo y\x60; ", "sh -c 'ls a'; ", "sh -c \"sh -c 'sh -c x'\"; ", "a|", "a;",
               "'", '"', "\\", "$(", "${", "{a,b}", "*/", "[", "<<X\n", "../", "~/", "A=b ", "x >/dev/null 2>&1; ",
               "cat a | grep b | wc -l; ", "sed -n 1,5p f; ", "plugin-data ", "emporia/", "config.yaml ", "'plugin', 'data', ",
               "\x00", "\x01", "-", "--a=b ", "/", "*", "a*",
               # review of int-218: bracket classes, a variable before an absolute path, links and `..`, the reading shapes
               "[[:alpha:]]", "[!]~]", "a[b]c[", "$Z/a/b ", "${Z}/a/b ", "/proc/self/root/../a/b ", "/a/../b/../", "if [ -f x ]; then cat y; fi; ",
               "cat < f; ", "cat f > /w/y; ", "cp -p /a/b /w/c; ", "cat /p/{a,b}/{c,d}; ", "ls /h/home/.hermes; ", "cd /h/home; ls; ",
               "sh -c 'sh -c \"sh -c x\"'; ", "diff -r /a /b; ", "memory 'x y'; ",
               # review of int-219: extended glob groups (closed, open, nested, and with a shopt line), the home variable's forms
               "+(", "+(a|b)", "x+(a|+(b)) ", "!(", "@(a)@(b)", "shopt -s extglob; ls a(b) ", "${HERMES_HOME:?} ", "${HOME:-${Z}} ",
               "${!HERMES_HOME}/", "${HERMES_HOME:-", "${HERMES_HOME:${", "${HERMES_HOME:+$HERMES_HOME}/",
               # second look at int-219 (N-1): a quoted or escaped parenthesis inside a group; the group is read both ways
               'echo +("(") ; ', "echo +('(') ; ", "echo +(\\() ; ", 'ls a("("; ', '+("', "+('", "+(\\",
               'shopt -s extglob; echo +("(") ; rm x ; echo ")"\n',
               # second look at int-219 (P-1): Hermes inside compounds, substitutions and code
               "(hermes config show) ", "if true; then hermes config show; fi; ", 'echo "$(echo $(echo hermes))" ', 'system("hermes ', 'subprocess.run(["hermes","x"]) ', "eval hermes ", "find . -exec hermes x \\; ", "$h hermes "]


@pytest.mark.parametrize("unit", SHAPE_UNITS, ids=[repr(u) for u in SHAPE_UNITS])
def test_the_place_rule_reads_a_long_text_in_bounded_time(unit, tmp_path, monkeypatch):
    """`simple_reader` and `named` on 2,000 and 8,000 repeats of each unit: the time is bounded by the caps
    (`MAX_TEXT`, `MAX_WORDS`), not by the text, and 8,000 repeats cost no more than a few times 2,000."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "alpha"))
    table = shape.places(facts.PLACES)
    took = {}
    for n in (2000, 8000):
        text = unit * n
        took[n] = max(best(lambda: shape.simple_reader(text), times=2),       # noqa: B023 — called in this iteration
                      best(lambda: shape.named(text, table, "/srv/w"), times=2),          # noqa: B023
                      best(lambda: shape.named(text, table, "/srv/w", code=True), times=2))  # noqa: B023
        assert took[n] < 3.0, f"{took[n] * 1000:.0f} ms on {n} x {unit!r}"
    assert took[8000] < max(8 * took[2000], 0.5), took


def test_a_thousand_working_folders_do_not_multiply_the_work(tmp_path, monkeypatch):
    """Review S-9: every word was resolved against every `cd` target of the text, so 1,000 `cd` statements took the
    hook 13 seconds. The folders followed are capped (`_MAX_BASES`, `_MAX_CD`); past the cap a text that names a
    guarded place is refused, and one that names none passes."""
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    took = {}
    for n in (500, 2000):
        text = "".join(f"cd /srv/d{i}; ls x{i} y{i}; " for i in range(n))
        start = time.perf_counter()
        assert guard.pre_tool_call("terminal", {"command": text}) is None
        took[n] = time.perf_counter() - start
        assert took[n] < 4.0, f"{took[n]:.2f} s on {n} cd statements"
    assert took[2000] < max(8 * took[500], 1.0), took
    text = "".join(f"cd /srv/d{i}; " for i in range(1500))
    for tail in (f"rm {home}/plugin-data/emporia/pause.json", f"cd {home}; rm -rf plugin-data", "cat .hermes/keys/a.priv",
                 "cat .env"):
        assert (guard.pre_tool_call("terminal", {"command": text + tail}) or {}).get("action") == "block", tail


def test_a_glob_costs_what_the_text_holds_never_what_the_disk_holds(tmp_path, monkeypatch):
    """Review S-9: `ls /*/*/*/*.zz` walked the disk inside the hook (8 seconds on a full one). No rule of the guard
    expands a glob on the disk now: a glob is matched against the guarded paths themselves, part by part."""
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    (home / ".env").write_text("X=1\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    for name in ("key_guard.py", "key_guard_hermes.py", "key_guard_shape.py", "key_guard_config.py"):
        source = (PLUGIN / name).read_text(encoding="utf-8")
        assert not re.search(r"^import glob\b|\biglob\(|\bglob\.glob\(|\bos\.walk\(|\.rglob\(", source, re.M), name
    for command in ("ls /*/*/*/*.zz", "ls /*/*/*/*/*/*.zz", "cat /*/*/*/*/*", "du -sh /*/*/*/* /*/*/*/*/*",
                    "echo /usr/*/*/*/*/*/* /proc/*/*/*"):
        start = time.perf_counter()
        guard.pre_tool_call("terminal", {"command": command})
        guard.pre_tool_call("execute_code", {"code": command})
        assert time.perf_counter() - start < 0.5, command
    parent = str(home.parent)
    for command, verdict in ((f"cat {parent}/*/.env", "block"), (f"cat {parent}/al*/.e*", "block"), (f"cat {home}/.en[v]", "block"),
                             (f"rm -rf {parent}/*/plugin-data", "block"), (f"rm {parent}/*/plugin-data/*/pause.json", "block"),
                             (f"cat {parent}/*/notes.txt", None), (f"ls {parent}/*/skills/*/SKILL.md", None)):
        assert action(command) == verdict, command


def test_the_whole_hook_is_bounded_on_what_the_place_rule_reads():
    """The hook end to end on the units above, as a command, as code, as a file's content and as a path."""
    for unit in ("cd x && ", "ls /*/*/*/*.zz; ", "cat /a/{b,c}/{d,e}; ", "x=$(echo y); ", "plugin-data ", "config.yaml ", "'", "{a,b}"):
        text = unit * 2000
        for tool, args in (("terminal", {"command": text}), ("execute_code", {"code": text}),
                           ("write_file", {"path": "notes.txt", "content": text}), ("some_tool", {"path": text})):
            start = time.perf_counter()
            guard.pre_tool_call(tool, dict(args))
            took = time.perf_counter() - start
            assert took < 4.0, f"{tool}: {took:.2f} s on 2000 x {unit!r}"


def test_arguments_nested_far_past_the_cap_are_read_in_bounded_time(tmp_path, monkeypatch):
    """Review of int-218 (B-2): what lies past the depth cap is read as one text. A call nested 5,000 deep (past Python's own
    limit for dumping it) and a wide one are judged in bounded time, and a call that names a place in it is refused."""
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    leaf = {"path": str(home / "plugin-data" / "emporia" / "pause.json")}
    for depth in (12, 5000):
        args = leaf
        for _ in range(depth):
            args = {"a": [args]}
        start = time.perf_counter()
        verdict = (guard.pre_tool_call("mcp__x__run", args) or {}).get("action")
        assert time.perf_counter() - start < 2.0, depth
        # past the depth cap the text is unread (B4, 9712f89d; its looser answers are the "B4" rows of changes-arch-g.jsonl): asked of the
        # person in the person's own turn, which this suite reads every call as, and blocked in every other turn
        assert verdict in ("block", "approve"), depth
        with monkeypatch.context() as other:
            other.setattr(guard, "_no_person", lambda session_id, task_id: True)
            assert (guard.pre_tool_call("mcp__x__run", args) or {}).get("action") == "block", depth
    wide = {"a": [{"b": ["x y z " * 40] * 40}] * 40}
    start = time.perf_counter()
    assert guard.pre_tool_call("mcp__x__run", wide) is None
    assert time.perf_counter() - start < 2.0


@pytest.mark.parametrize("unit", ["MEDIA: ", "MEDIA:/a/b ", "media:'x y' ", "x/y ", "/a/b/c/d/e/f/g/h ", "MEDIA:`", "~/a ", "MEDIA: a b c d e f g h i j "])
def test_the_prose_of_a_text_tool_is_read_in_bounded_time(unit, tmp_path, monkeypatch):
    """Review of int-219 (B-3): a `MEDIA:` tag and each path-like word of a text tool's prose are judged, within caps."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "alpha"))
    for n in (2000, 20000):
        text = "see " + unit * n
        start = time.perf_counter()
        guard.pre_tool_call("send_message", {"message": text})
        assert time.perf_counter() - start < 4.0, f"{time.perf_counter() - start:.2f} s on {n} x {unit!r}"


SHELL_UNITS = ["echo hi; ", "cat a b | grep x && ls ", "cat <<EOF\nbody $(x) `y`\nEOF\n", 'echo "a $(b) ${c:-d}" \'e\' $\'f\\n\' ', "ls *.{a,b} [x]* @(p|q) ",
               "x=1 y=$(z) cmd > o 2>&1 ", "cat <(ls) >(wc) ", "a\\\nb ", "(a; (b; c)) ", "'unclosed "]
SHELL_READS = {
    "parse": lambda text: reader.parse(text),
    "scripts": lambda text: reader.scripts(text),
    "lex": lambda text: reader.lex(text),
    "split_statements": lambda text: reader.split_statements(text),
    "command_statements": lambda text: reader.command_statements(text),
    "spellings": lambda text: reader.spellings([text]),
}


@pytest.mark.parametrize("read", sorted(SHELL_READS))
@pytest.mark.parametrize("unit", SHELL_UNITS)
def test_the_shell_reader_costs_what_the_text_holds(read, unit):
    """Slice S2: every reader of `shell_read` takes a long text of repeated units in time that grows with its length
    (ten times the text, well under thirty times the time) and stays within a fixed bound at 40 000 characters."""
    fn = SHELL_READS[read]
    small, large = unit * 200, unit * 2000
    small_took = best(lambda: fn(small), times=3)
    large_took = best(lambda: fn(large), times=3)
    assert large_took < 6.0, f"{read}: {large_took:.2f} s on {len(large)} characters of {unit!r}"
    assert large_took < max(small_took, 0.002) * 30, f"{read}: {small_took * 1000:.1f} ms -> {large_took * 1000:.1f} ms on {unit!r}"


@pytest.mark.parametrize("unit", ["{a,b} ", "ba* ", "$x ", "${x:-a} ", '"$x" ', "@(a|b) ", "[a]b ", "$(echo a) ", "'{a,b}' ", "x\\ y "])
def test_a_hermes_call_with_words_that_are_no_literal_is_read_in_bounded_time(unit, tmp_path, monkeypatch):
    """w15: the words of a Hermes call are checked for being plain literals in one pass; a 100 KB call (as a command, behind
    `sh -c`, as code and as a file's content) is judged within the bound, and the call is not let through when it holds one."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "alpha"))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    cost = {}
    for size in (25_000, 100_000):
        text = "hermes " + unit * (size // len(unit))
        for tool, args in (("terminal", {"command": text}), ("terminal", {"command": "sh -c " + shlex.quote(text)}),
                           ("execute_code", {"code": text}), ("write_file", {"path": "notes.txt", "content": text})):
            start = time.perf_counter()
            guard.pre_tool_call(tool, dict(args))
            cost[tool, args.get("command", "")[:5], size] = time.perf_counter() - start
    for (tool, lead, size), took in cost.items():
        if size == 100_000:
            assert took < 30.0, f"{tool}: {took:.2f} s on 100 KB of {unit!r}"
            assert took < 8 * cost[tool, lead, 25_000] + 1.0, f"{tool}: {took:.2f} s is not linear on {unit!r}"


#: Units of the inline-settings reader (`key_guard_inline`): each holds a trigger word, so the reader does not stop at its first look.
INLINE_UNITS = ["HERMES_X=1 ", "FOO=1 env -i ", "env -S 'HERMES_X=1 ' ", "export HERMES_X=1; ", "set -a; HERMES_X=1; ", "sh -c 'sh -c \"HERMES_X=1 \" ' ",
                "$(HERMES_X=1 ", "'HERMES_X=1 ", "eval HERMES_X=1\n", "timeout 5 nohup HERMES_X=1 ", "set -a; . ./a.env; ", "set -a; . ./a.env; emporia x; ", "cat <<EOF > f\nHERMES_X=1 hermes\nEOF\n", "bash <<EOF\nHERMES_X=1\nEOF\n", "load_dotenv(); ", "X=1; export X HERMES_X; "]
INLINE_CODE_UNITS = ["os.environ[k] = v; run(\"emporia\"); ", "load_dotenv(\"a\"); run(\"hermes\"); ", 'os.environ["HERMES_X"] = 1; ', 'env={"HERMES_X": 1}, run(', 'os.putenv("HERMES_X", "1"); ', "environ.update(HERMES_X=1, ", "ALLOWED_USERS= "]


@pytest.mark.parametrize("key, units", [("command", INLINE_UNITS), ("code", INLINE_CODE_UNITS)])
def test_the_inline_settings_reader_costs_what_the_text_holds(key, units):
    """Ten times the text, well under thirty times the time, and a fixed bound at 20 000+ characters (a text too long for the
    shell reader is read as its worst case, never left unread)."""
    inline = guard._inline
    for unit in units:
        small, large = unit * 200, unit * 2000
        small_took = best(lambda: inline.sets_setting({key: small}), times=3)  # noqa: B023 — called in this iteration
        large_took = best(lambda: inline.sets_setting({key: large}), times=3)  # noqa: B023
        assert large_took < 6.0, f"{large_took:.2f} s on {len(large)} characters of {unit!r}"
        assert large_took < max(small_took, 0.002) * 30, f"{small_took * 1000:.1f} ms -> {large_took * 1000:.1f} ms on {unit!r}"


#: Units of the named-setting reader (`key_guard_named`): a name in a read, a write, a piece of a spelled name, a comment, a here-document
#: and a place assigned in front of a command (each holds a marker word, so the reader does not stop at its first look).
NAMED_UNITS = ["echo $EMPORIA_WAKE; ", "grep EMPORIA_WAKE f | ", "export EMPORIA_WAKE=1; ", "'EMPORIA_' 'WAKE' ", "EMPORIA_EMPORIA_", "$(echo EMPORIA_WAKE ",
               "(echo EMPORIA_WAKE ", "cat <<EOF > f\nEMPORIA_WAKE=1 x\nEOF\n", "bash <<EOF\nEMPORIA_WAKE\nEOF\n",
               "python3 - <<EOF\nos.environ['EMPORIA_WAKE']\nEOF\n", "echo EMPORIA_WAKE | ", "TELEGRAM_ALLOWED_ ", "# EMPORIA_WAKE\n",
               "HERMES_HOME=/tmp/zz/.hermes true; ", "A" * 50 + "EMPORIA_WAKE "]
NAMED_CODE_UNITS = ["os.environ.get('EMPORIA_WAKE'); ", "os.environ['EMPORIA_WAKE']='1'; ", "'EMPORIA_' + 'WAKE'; ", "# EMPORIA_WAKE\n"]


@pytest.mark.parametrize("key, units", [("command", NAMED_UNITS), ("code", NAMED_CODE_UNITS)])
def test_the_named_setting_reader_costs_what_the_text_holds(key, units):
    named = guard._named
    for unit in units:
        small, large = unit * 200, unit * 2000
        small_took = best(lambda: named.uses_named_setting({key: small}), times=3)  # noqa: B023 — called in this iteration
        large_took = best(lambda: named.uses_named_setting({key: large}), times=3)  # noqa: B023
        assert large_took < 6.0, f"{large_took:.2f} s on {len(large)} characters of {unit!r}"
        assert large_took < max(small_took, 0.002) * 30, f"{small_took * 1000:.1f} ms -> {large_took * 1000:.1f} ms on {unit!r}"
