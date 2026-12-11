"""The guards' patterns are read in linear time: a `pre_tool_call` hook must never stall the agent.

Catalog review of 2.1.2 (12-11): after `sudo`, each `-x` could be an option or the argument of the option before it
(the `hermes -p` branch had the same shape), so a command naming the Emporia CLI behind a run of them and then a word
that does not fit was tried in exponentially many ways: 40 tokens took minutes. Keeping `-` out of an argument is not
enough by itself: `sudo -u sudo -u sudo ...` is still read in two ways a step, a launcher being a fine argument. The
lead of a command is now read in one way (`key_guard._LEAD_SRC`), and the other patterns of the guard files that read
the same text more than once (a search restarted at every `hermes` of a line, three `\\s*` in a row in a patch header,
a name before `.priv`) read it once.

Each case holds a time bound and what the guard still answers.
"""
import importlib.util
import itertools
import re
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_linear_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


guard = _load("key_guard")
desktop_guard = _load("desktop_guard")
shell = _load("_shell")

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
LEADS = [
    pytest.param("sudo" + " -x" * RUN, None, id="sudo -x -x ..."),
    pytest.param("hermes" + " -p" * RUN, "approve", id="hermes -p -p ... (an argument does not start with -)"),
    pytest.param("hermes" + " -p shop" * RUN, None, id="hermes -p NAME -p NAME ..."),
    pytest.param("hermes" + " --profile=shop -p shop" * (RUN // 2), None, id="hermes --profile=NAME -p NAME ..."),
    # a launcher as an option's argument: `sudo -u sudo` is still exponential in a pattern that only keeps `-` out
    # of arguments; the others are here so that each launcher is covered
    pytest.param("sudo" + " -u sudo" * RUN, None, id="sudo -u sudo ..."),
    pytest.param("sudo" + " -E python -m" * RUN, None, id="sudo -E python -m ..."),
    pytest.param("sudo" + " -E hermes -p hermes" * RUN, None, id="sudo -E hermes -p hermes ..."),
    pytest.param("sudo" + " -E env" * RUN + " -E uv run", None, id="sudo -E env ... uv run"),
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
    assert action(f"{stmt}emporia wallet backup") == "block"            # a person-only command stays refused either way


def test_a_hundred_times_the_run_takes_about_a_hundred_times_as_long():
    """Linear, not only fast at 40: 4,000 tokens stay far under a second (the old pattern never returned)."""
    for lead in ("sudo" + " -x" * 4000, "hermes" + " -p shop" * 4000, "sudo" + " -u sudo" * 4000,
                 "sudo" + " -E hermes -p hermes" * 2000):
        for word in ("", "zzz? "):
            stmt = f"{lead} {word}"
            took = best(lambda: guard._COMMAND_LEAD.fullmatch(stmt), times=3)   # noqa: B023 — called in this iteration
            assert took < 0.5, f"{took * 1000:.0f} ms on {len(stmt)} characters ({lead[:24]}…)"
            assert bool(guard._COMMAND_LEAD.fullmatch(stmt)) is (word == "")


def _plain_lead():
    """The lead as a plain backtracking pattern (the listed 2.1.2 text, with the review's fix: an option argument
    does not start with `-`). Slow on long runs, and the reference for what the one-way pattern must accept."""
    arg = r"[\w.][\w.-]*"
    return (r"""\s*(?:(?:[({!]|\$\(|\w+=\$\()\s*"""
            r"""|(?:if|then|else|elif|do|while|until|time|exec|nohup|command|env\b|uv\s+run|python[\d.]*(?:\s+-m)?"""
            r"""|sudo(?:\s+-\w+(?:\s+""" + arg + r""")?)*|hermes(?:\s+(?:-p|--profile)(?:=|\s+)""" + arg + r""")*|"""
            + guard._ASSIGNED + r""")\s+)*""")


def test_the_one_way_lead_accepts_exactly_what_the_plain_pattern_accepts():
    """Every statement of up to three of these words, with and without a space after it, for both patterns built on
    the lead: the command lead (a path to the binary may follow) and a `$VAR` command."""
    words = ["sudo", "hermes", "uv", "run", "-p", "-x", "--profile", "--profile=a", "-p=a", "a", "if", "python", "-m",
             "env", "A=1", "(", "-", "--x", "a-b", "run=1", "python3.1", "time", "hermesx", "-p=", "$X", "b/"]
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
                 "sudo -E uv run sudo -u uv A=1 ", "sudo -E python -m sudo -u python3.11 -m ", "sudo -E hermes -p=a -p b "):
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
    return [p.strip() for m in pattern.finditer(text) for p in re.split(r"\s*(?:->|=>)\s*", m.group(1)) if p.strip()]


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


def test_the_first_on_a_line_text_is_the_same_in_the_files_that_cannot_import_it():
    """key_guard_names.py and key_guard_hermes.py import nothing, so each holds `_shell.first_on_line`'s text."""
    for word in (r"\bsed\b", r"\bgit\b", r"/proc/"):
        assert guard._names._first(word) == guard._hermes._first(word) == shell.first_on_line(word)
    assert shell.first_on_line(r"\bps\b", r"|;&\n") == r"(?:^|(?<=[|;&\n]))(?:(?!\bps\b)[^|;&\n])*+\bps\b"
    pair = re.compile(shell.first_pair_on_line(r"\bagent", r"access\b") + r"[^\n]*\s--[muc]", re.I)
    assert pair.pattern == guard._names.ACCESS_ACTS.pattern


def test_the_whole_hook_stays_fast_on_long_one_line_texts():
    """The hook end to end, on texts a tool call can really carry: a long one-line list of paths under ~/.hermes, a
    long run of launcher options, a blob of name characters, a file of blank lines."""
    texts = [
        "ls " + " ".join(f"/home/u/.hermes/skills/s{i}/SKILL.md" for i in range(3000)),
        "sudo" + " -E hermes -p hermes" * 2000 + " emporia status",
        "echo " + "QUJD_-09" * 8000,
        "x\n" + " \n" * 20000 + "y",
    ]
    for text in texts:
        for tool, args in (("terminal", {"command": text}), ("write_file", {"path": "notes.txt", "content": text})):
            start = time.perf_counter()
            guard.pre_tool_call(tool, dict(args))
            took = time.perf_counter() - start
            assert took < 2.0, f"{tool}: {took:.2f} s on {len(text)} characters ({text[:30]!r}…)"
