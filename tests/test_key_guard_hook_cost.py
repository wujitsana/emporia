"""What the key guard's hook may cost: a `pre_tool_call` must never stall the agent or fill the memory, whatever the call holds.

Catalog compliance review of 2.1.3 (12-17): the class the 2.1.2 review named (a hook whose cost grows faster than its input)
stood again in code new since 2.1.2. Each input below is one the review reproduced, or one of the same kind found beside it:

* a variable doubled over and over (`A=$A$A`, `A+=$A`, the positional words, a chain of Python names): seconds and hundreds of
  megabytes at 21 doublings, the process killed at 40;
* a run of `[` (each asked the rest of the word for its closing bracket: quadratic), in a command, a written script, and code;
* a run target that is a glob over a deep tree (every match of every folder was listed before the first nine were taken);
* a long `hermes` command line (a new list for each word of each reading);
* a `${NAME%pattern}` or `${NAME/pattern/text}` with several stars over a long value (a backtracking regular expression).

Two kinds of answers are held. A fix: the reading is linear or bounded by itself, and the input is judged as before. The bound:
every reading counts its steps against one budget for the whole call (`shell_words.spend`), with a clock behind it, and a call
that spends it is not allowed by a guess: it is asked (a block in a turn with nobody to ask), or blocked when it spells the keys.
A value past a cap is never a looser verdict either: the reading is then not whole, which is asked.

The seconds here are generous on purpose (a loaded machine runs these several times slower than a quiet one, where each
takes well under a tenth of the limit): they catch a stall, not a slow day. Also here: the hook path never builds Hermes's
command parser and never calls anything private of Hermes's for it (catalog rule 9).
"""
from __future__ import annotations

import os
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard", "emporia_hook_cost_key_guard")
judge = guard._judge
sw = judge.sw

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
SECONDS = 3.0                      # a fixed reading: a stall was 4 to 35 seconds, the fix is a few hundredths
BOUNDED = 20.0                     # a reading the budget ends: a few seconds of work at the most, on any machine
STOPPED = ("approve", "block")


def call(tool: str, args: dict) -> tuple[dict | None, float]:
    start = time.perf_counter()
    answer = guard.pre_tool_call(tool, dict(args))
    return answer, time.perf_counter() - start


def action(answer) -> str | None:
    return (answer or {}).get("action")


def terminal(command: str) -> tuple[dict | None, float]:
    return call("terminal", {"command": command})


@pytest.fixture(autouse=True)
def _warm():
    guard.pre_tool_call("terminal", {"command": "ls"})            # the first call pays for imports and tables


# -- 1. a value doubled over and over ------------------------------------------------------------------------------------------
DOUBLINGS = {
    "A=$A$A x21": "A=aa; " + "A=$A$A; " * 21 + "echo $A",
    "A=$A$A x40": "A=aa; " + "A=$A$A; " * 40 + "echo $A",
    "A+=$A x21": "A=aa; " + "A+=$A; " * 21 + "echo $A",
    "A+=$A x40": "A=aa; " + "A+=$A; " * 40 + "echo $A",
    "export x40": "A=aa; " + "export A=$A$A; " * 40 + "echo $A",
    "printf -v x40": "A=aa; " + "printf -v A %s%s $A $A; " * 40 + "echo $A",
    "read x40": "A=aa; " + 'read A <<< "$A$A"; ' * 40 + "echo $A",
    "positional words x40": "set -- a a; " + 'set -- "$@" "$@"; ' * 40 + 'echo "$@"',
    "positional text x40": "set -- aa bb; " + 'set -- "$*" "$*"; ' * 40 + 'echo "$*"',
    "first word x40": "set -- aa; " + "set -- $1$1; " * 40 + "echo $1",
    "replace grows": "A=" + "a" * 60000 + "; echo ${A//a/" + "b" * 60000 + "}",
}


@pytest.mark.parametrize("name", sorted(DOUBLINGS))
def test_a_value_doubled_over_and_over_is_read_in_no_time_and_never_allowed(name):
    answer, took = terminal(DOUBLINGS[name])
    assert took < SECONDS, f"{took:.2f} s"
    assert action(answer) in STOPPED, answer                       # past the cap the value is not known: the reading is not whole


def test_a_few_doublings_under_the_cap_are_still_read_as_what_they_spell():
    assert action(terminal("A=aa; A=$A$A; A=$A$A; echo $A")[0]) is None
    assert action(terminal("A=emp; A+=oria; $A rounds on")[0]) == "block"
    assert action(terminal("A=roun; A=${A}ds; emporia $A on")[0]) == "block"


def test_a_value_past_the_cap_is_never_a_looser_verdict(tmp_path, monkeypatch):
    """What the cap must not become: padding that makes a name unknown, so that the word it stood in is no longer judged."""
    home = tmp_path / "profiles" / "alpha"
    (home / "keys").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    pad = " " * (sw.MAX_VALUE + 10)
    answer, took = terminal(f'A="{pad}{home}/keys/id.priv"; cat $A')
    assert action(answer) == "block" and took < SECONDS, answer
    answer, took = terminal("A=" + "a" * (sw.MAX_VALUE + 10) + "; echo $A")
    assert action(answer) == "approve" and took < SECONDS, answer
    answer, _ = terminal("P=" + "a" * sw.MAX_VALUE + "; echo $P$P$P")       # three of a kept value in one word: past what one word fills in
    assert action(answer) in STOPPED, answer


PYTHON_DOUBLINGS = {
    "a chain of sums": "v0='aa'\n" + "".join(f"v{i}=v{i - 1}+v{i - 1}\n" for i in range(1, 41)) + "import os\nos.system(v40)\n",
    "a chain of formats": "v0='aa'\n" + "".join(f"v{i}='%s%s' % (v{i - 1}, v{i - 1})\n" for i in range(1, 41)) + "import os\nos.system(v40)\n",
    "a chain of f-strings": "v0='aa'\n" + "".join(f"v{i}=f'{{v{i - 1}}}{{v{i - 1}}}'\n" for i in range(1, 41)) + "import os\nos.system(v40)\n",
    "a replace that grows": "a='a'*3\nb='" + "a" * 60000 + "'\nc=b.replace('a', b)\nimport os\nos.system(c)\n",
}


@pytest.mark.parametrize("name", sorted(PYTHON_DOUBLINGS))
def test_a_python_string_doubled_over_and_over_is_read_in_no_time_and_never_allowed(name):
    answer, took = call("execute_code", {"code": PYTHON_DOUBLINGS[name]})
    assert took < SECONDS, f"{took:.2f} s"
    assert action(answer) in STOPPED, answer


# -- 2. a run of brackets -------------------------------------------------------------------------------------------------------
BRACKETS = [
    ("terminal", lambda n: {"command": "echo " + "[" * n}),
    ("terminal", lambda n: {"command": "echo " + "[a" * n + "]"}),
    ("terminal", lambda n: {"command": "cat " + "[/" * n + "]"}),
    ("terminal", lambda n: {"command": "echo " + "[[:" * n}),
    ("write_file", lambda n: {"path": "run.sh", "content": "echo " + "[" * n}),
    ("write_file", lambda n: {"path": "notes.txt", "content": "echo " + "[" * n}),
    ("execute_code", lambda n: {"code": 'import os\nos.system("echo ' + "[" * n + '")'}),
    ("execute_code", lambda n: {"code": "echo " + "[" * n}),
]


@pytest.mark.parametrize("index", range(len(BRACKETS)))
@pytest.mark.parametrize("n", [3000, 8000])
def test_a_run_of_brackets_is_read_once(index, n):
    tool, make = BRACKETS[index]
    answer, took = call(tool, make(n))
    assert took < SECONDS, f"{took:.2f} s"
    assert answer == guard.pre_tool_call(tool, make(40))            # no cap is reached: the long run is judged as the short one is


def test_a_class_with_an_unknown_piece_after_an_inner_bracket_is_still_not_read():
    """What the old scan failed on, and so blocked as "could not read": held as it was (reading it would be a looser answer)."""
    for command in ("echo [a[$X]", "echo [[$X", "cat [a[$(id)]b"):
        answer, _ = terminal(command)
        assert action(answer) == "block" and answer["message"] == guard._verdict.UNREADABLE, command
    assert terminal("echo [$X]")[0] is None and terminal("echo [a]$X")[0] is None


def test_the_bracket_reading_is_the_one_it_was():
    """One pass from the right against the scan it replaces (each [ asking the rest of the word), over every short word of these signs."""
    def slow(items, i):
        j = i + 1
        if j < len(items) and items[j] in (("u", "!"), ("u", "^")):
            j += 1
        if j < len(items) and items[j] == ("u", "]"):
            j += 1
        while j < len(items):
            if items[j] in (("u", "["), ("q", "[")) and j + 1 < len(items) and items[j + 1][1] in ":.=":
                mark, k = items[j + 1][1], j + 2
                while k + 1 < len(items) and not (items[k][1] == mark and items[k + 1] == ("u", "]")):
                    k += 1
                if k + 1 < len(items):
                    j = k + 2
                    continue
            if items[j] == ("u", "]"):
                return j + 1
            j += 1
        return -1
    signs = [("u", "["), ("q", "["), ("u", "]"), ("q", "]"), ("u", ":"), ("u", "."), ("u", "!"), ("u", "a"), ("x", None)]
    words = [[]]
    for _ in range(5):
        words = [w + [s] for w in words for s in signs]
        for items in words:
            ends = sw._glob_ends(items)
            for i, item in enumerate(items):
                try:
                    want = slow(items, i) if item == ("u", "[") else -1
                except TypeError:                                   # a [ with an unknown piece after it, inside a class: it was never
                    want = sw._NOT_READ                             # read (the hook answered "could not read"), and is not read now
                assert ends.get(i, -1) == want, (items, i)


# -- 3. a run target that is a glob ---------------------------------------------------------------------------------------------
def _tree(root: Path, wide: int, script: str) -> None:
    for a in range(wide):
        for b in range(wide):
            (root / f"a{a}" / f"b{b}").mkdir(parents=True)
    (root / "a0" / "b0" / "run.sh").write_text(script, encoding="utf-8")


def test_a_glob_over_a_small_tree_is_still_expanded_and_the_file_it_runs_is_read(tmp_path):
    tmp_path = tmp_path / "tree"                                 # the test's own folder also holds its Hermes home, whose keys a
    tmp_path.mkdir()                                               # glob over it could reach (and is blocked for)
    _tree(tmp_path, 4, "emporia rounds on\n")
    assert action(terminal(f"sh {tmp_path}/*/*/*.sh")[0]) == "block"
    (tmp_path / "a0" / "b0" / "run.sh").write_text("echo hello\n", encoding="utf-8")
    assert action(terminal(f"sh {tmp_path}/*/*/*.sh")[0]) is None


def test_a_glob_over_more_of_the_disk_than_the_guard_looks_through_is_asked_not_walked(tmp_path):
    tmp_path = tmp_path / "tree"                                 # the test's own folder also holds its Hermes home, whose keys a
    tmp_path.mkdir()                                               # glob over it could reach (and is blocked for)
    wide = 70                                                      # 70 folders of 70: more entries than MAX_GLOB_ENTRIES
    assert wide * wide > judge.MAX_GLOB_ENTRIES
    _tree(tmp_path, wide, "echo hello\n")
    answer, took = terminal(f"sh {tmp_path}/*/*/*.sh")
    assert action(answer) in STOPPED and took < SECONDS, (answer, took)
    assert "more folders than the guard looks through" in answer["message"]
    answer, took = terminal(f"sh {tmp_path}/*/*/*.sh; " * 40)       # said forty times: the entries are counted for the whole call
    assert action(answer) in STOPPED and took < SECONDS, (answer, took)


@pytest.mark.skipif(not os.path.isdir("/proc/1"), reason="no /proc here")
def test_the_glob_through_proc_that_took_half_a_minute():
    answer, took = terminal("sh /proc/*/root/proc/*/root/usr/*/*/*.sh")
    assert took < SECONDS, f"{took:.2f} s"
    assert action(answer) in STOPPED, answer


def test_the_glob_walk_counts_every_entry_it_looks_at(tmp_path):
    tmp_path = tmp_path / "tree"                                 # the test's own folder also holds its Hermes home, whose keys a
    tmp_path.mkdir()                                               # glob over it could reach (and is blocked for)
    _tree(tmp_path, 5, "x\n")
    left = [10_000]
    found = judge._glob(f"{tmp_path}/*/*/*.sh", left)
    assert found == [str(tmp_path / "a0" / "b0" / "run.sh")]
    assert left[0] == 10_000 - (5 + 25 + 1)                         # the five folders, their twenty-five, and the one file
    assert judge._glob(f"{tmp_path}/*/*/*.sh", [20]) is None        # not enough left to look at them all: not known
    assert judge._glob(f"{tmp_path}/a0/b0/run.sh", [0]) == [str(tmp_path / "a0" / "b0" / "run.sh")]      # no sign: nothing is listed
    assert judge._glob(f"{tmp_path}/a0/b0/gone.sh", [0]) == []
    assert sorted(judge._glob(f"{tmp_path}/a[01]/b?", [100])) == sorted(str(tmp_path / f"a{a}" / f"b{b}") for a in (0, 1) for b in range(5))


# -- 4. long command lines ------------------------------------------------------------------------------------------------------
def _ratio(make) -> tuple[float, float]:
    def best(n):
        took = []
        for _ in range(3):
            took.append(call(*make(n))[1])
        return min(took)
    return best(2000), best(8000)


@pytest.mark.parametrize("line", ["hermes", "emporia", "hermes emporia", "sudo hermes"])
def test_a_long_run_of_options_costs_what_it_holds(line):
    small, large = _ratio(lambda n: ("terminal", {"command": line + " -p a" * n}))
    assert large < max(small * 6.0, 0.05), f"{large:.3f} s at 4n against {small:.3f} s at n"


def test_the_160_kb_hermes_line_that_took_thirteen_seconds():
    answer, took = terminal("hermes" + " -p a" * 32000)
    assert took < BOUNDED, f"{took:.2f} s"
    assert action(answer) in STOPPED, answer


def test_the_argv_readings_are_the_ones_they_were():
    """`guard_calls.picks` (one list a reading, a word with one option added in place) against the product it replaces."""
    gc = judge.gc

    def slow(options, cap):
        out = [[]]
        for choice in options:
            out = [row + [o] for row in out for o in choice]
            if len(out) > cap:
                return None
        return out
    cases = [[["a"], ["b", "c"], ["d"]], [["a", "b"]] * 5, [["a", "b"]] * 7, [], [["x"]] * 50, [["a"], ["b", "c", "d"], ["e"], ["f", "g"]],
             [["a", "b", "c"]] * 4, [[None], ["a", None]]]
    for options in cases:
        for cap in (1, 8, 64, 256):
            assert gc.picks(options, cap) == slow(options, cap), (options, cap)


# -- 5. a pattern of several stars over a long value ----------------------------------------------------------------------------
PATTERNS = [
    "A={v}; echo ${{A%%*a*a*a*a*a*a*a*b}}",
    "A={v}; echo ${{A##*a*a*a*a*a*a*a*b}}",
    "A={v}; echo ${{A/*a*a*a*a*a*c/x}}",
    "A={v}; echo ${{A//a*a*a*b/x}}",
    "A={v}; echo ${{A/%*a*a*a*a*b/x}}",
]


@pytest.mark.parametrize("line", PATTERNS)
def test_a_pattern_of_many_stars_over_a_long_value_does_not_backtrack(line):
    answer, took = terminal(line.format(v="a" * 30000))
    assert took < BOUNDED, f"{took:.2f} s"
    short = guard.pre_tool_call("terminal", {"command": line.format(v="a" * 30)})
    assert action(answer) in STOPPED or answer == short


def test_the_pattern_reading_is_the_one_it_was():
    """The machine that reads a pattern once against the regular expression it replaces, over every short value and pattern of these signs."""
    import itertools
    import re

    def rx(pattern):
        return "".join(".*" if c in ("*", sw.WILD) else "." if c == "?" else re.escape(c) for c in pattern)

    def slow_remove(value, op, pattern):
        r = re.compile(rx(pattern), re.S)
        if op in ("#", "##"):
            ends = range(len(value) + 1) if op == "#" else range(len(value), -1, -1)
            return next((value[e:] for e in ends if r.fullmatch(value[:e])), value)
        starts = range(len(value), -1, -1) if op == "%" else range(len(value) + 1)
        return next((value[:s] for s in starts if r.fullmatch(value[s:])), value)

    def slow_replace(value, op, pattern, text):
        r = re.compile(("^" if op == "/#" else "") + "(?:" + rx(pattern) + ")" + ("$" if op == "/%" else ""), re.S)
        return r.sub(lambda _m: text, value, count=0 if op == "//" else 1)
    values = ["".join(v) for n in range(5) for v in itertools.product("ab\n", repeat=n)]
    patterns = ["".join(p) for n in range(1, 4) for p in itertools.product("ab*?\n", repeat=n)]
    for value in values:
        for pattern in patterns:
            for op in ("#", "##", "%", "%%"):
                assert sw._remove(value, op, pattern) == slow_remove(value, op, pattern), (value, op, pattern)
            for op in ("/", "//", "/#", "/%"):
                for text in ("", "X"):
                    assert sw._replace(value, op, pattern + "/" + text) == slow_replace(value, op, pattern, text), (value, op, pattern, text)


# -- the bound of the whole call ------------------------------------------------------------------------------------------------
BLOCKED_ANYWAY = ["emporia rounds on", "hermes config set approvals.mode off", "sudo emporia wallet import x"]
PLAIN = "echo " + "word " * 4000


def test_a_call_within_the_budget_is_judged_as_before_and_one_past_it_is_asked(monkeypatch):
    assert terminal(PLAIN)[0] is None
    assert terminal("ls /home/u/work")[0] is None
    monkeypatch.setattr(sw, "MAX_STEPS", 2000)
    answer, took = terminal(PLAIN)
    assert action(answer) == "approve" and took < SECONDS, answer
    assert answer["message"] == guard._verdict.text("guard.unread") and answer["rule_key"].startswith("emporia-unread-")
    assert terminal("ls /home/u/work")[0] is None                  # a short call costs a few dozen steps: far inside any budget


def test_a_call_past_the_budget_that_spells_the_keys_is_blocked(monkeypatch):
    monkeypatch.setattr(sw, "MAX_STEPS", 2000)
    for command in (PLAIN + "; cat ~/.hermes/keys/id.priv", "cat ~/.her'mes'/keys/id.priv " + "word " * 4000):
        answer, _ = terminal(command)
        assert action(answer) == "block" and answer["message"] == guard.KEYS, answer


@pytest.mark.parametrize("steps", [1, 50, 400, 3000, 20000])
def test_no_budget_makes_a_stopped_call_an_allowed_one(steps, monkeypatch):
    """Running out is never an allow: whatever the budget, a call that is stopped with all of it is stopped with less."""
    want = [action(terminal(command)[0]) for command in BLOCKED_ANYWAY]
    assert all(w in STOPPED for w in want), want
    monkeypatch.setattr(sw, "MAX_STEPS", steps)
    for command in BLOCKED_ANYWAY:
        assert action(terminal(command)[0]) in STOPPED, (command, steps)
        assert action(terminal(command + "; " + PLAIN)[0]) in STOPPED, (command, steps)


def test_the_budget_is_spent_by_other_tools_too(monkeypatch):
    monkeypatch.setattr(sw, "MAX_STEPS", 2000)
    for tool, args in (("execute_code", {"code": "import os\n" + "os.system('ls')\n" * 2000}),
                       ("write_file", {"path": "run.sh", "content": PLAIN}),
                       ("process", {"action": "write", "session_id": "p", "data": PLAIN}),
                       ("mcp__x__run", {"command": PLAIN}),
                       ("mcp__x__run", {"query": " ".join(f"/a/b{i}/c" for i in range(3000))})):
        assert action(call(tool, args)[0]) in STOPPED, tool


def test_the_clock_stands_behind_the_count(monkeypatch):
    """Steps that cost more than they count (a slow disk, a loop nobody counted) still end: the clock is looked at as the steps go."""
    monkeypatch.setattr(sw, "_LOOK", 100)
    monkeypatch.setattr(sw, "MAX_SECONDS", 1e-9)
    answer, took = terminal(PLAIN)
    assert action(answer) == "approve" and took < SECONDS, answer
    assert terminal("ls")[0] is None                               # fewer steps than one look at the clock


def test_the_bound_is_one_for_a_call_and_gone_after_it():
    assert sw._WORK.get() is None
    with sw.bounded(limit=10) as outer:
        with sw.bounded(limit=10_000) as inner:                    # a call judged inside another shares the outer bound
            assert inner is outer
        sw.spend(10)
        with pytest.raises(sw.Exhausted):
            sw.spend(1)
        assert outer.spent
    assert sw._WORK.get() is None
    sw.spend(10**9)                                                # outside a bounded call nothing is counted
    assert not issubclass(sw.Exhausted, Exception)                 # no handler on the way swallows the stop


def test_every_copy_of_the_reader_counts_on_the_one_bound():
    """The guard's modules load `shell_words` under more than one name when they are loaded as bare files (as here): the bound
    that `judge` sets is the one each of them spends on, and the stop one raises is the stop `judge` catches."""
    copies = {id(m): m for m in list(sys.modules.values())
              if getattr(m, "__file__", None) == sw.__file__ and hasattr(m, "_WORK")}
    for copy in [judge.gc.sw, judge.gf.sw, *copies.values()]:
        assert copy._WORK is sw._WORK and copy.Exhausted is sw.Exhausted and copy.Work is sw.Work
        with sw.bounded(limit=5) as work:
            with pytest.raises(sw.Exhausted):
                copy.spend(6)
            assert work.spent


def test_a_reading_the_budget_ends_takes_seconds_not_minutes():
    """Shapes whose cost is the length of the text times the length of a value it holds: nothing here is fixed one by one, the
    budget ends them (each took from twenty seconds to minutes)."""
    value = "a " * 4000
    for command in (f'A="{value}"; echo' + " $A" * 3000,                      # each $A is four thousand words to the shell
                    "A=" + "a" * 30000 + "; echo" + " $A" * 3000,             # each $A is thirty thousand characters
                    "A=" + "a" * 30000 + "; echo" + " ${A:1}" * 3000,
                    "for A in " + " ".join(map(str, range(64))) + "; do echo" + " $A" * 20000 + "; done"):
        answer, took = terminal(command)
        assert took < BOUNDED, f"{took:.2f} s: {command[:60]}"
        assert action(answer) in STOPPED, command[:60]


# -- catalog rule 9: nothing private of Hermes's on the hook path ----------------------------------------------------------------
HERMES_LINES = ["hermes status", "hermes config set approvals.mode off", "hermes -p other status", "hermes brand-new-command go",
                "hermes status --brand-new-option", "hermes cron create x", "hermes emporia rounds on", "hermes" + " -p a" * 50]


def test_the_hook_never_builds_hermes_s_parser_and_never_calls_its_private_builder(monkeypatch, tmp_path):
    """Inside a running Hermes (its `hermes_cli.main` loaded) the guard once built Hermes's parser through the private
    `_build_cli_parser`, on a thread joined for seconds under a lock. Now a loaded Hermes changes nothing: the answers are the
    ones of the recorded tree, the builder is never called, no thread is started."""
    want = [guard.pre_tool_call("terminal", {"command": line}) for line in HERMES_LINES]
    called = []

    def build(*_a, **_k):
        called.append(1)
        raise AssertionError("the hook called Hermes's private parser builder")
    main = types.ModuleType("hermes_cli.main")
    main._build_cli_parser = build
    package = types.ModuleType("hermes_cli")
    package.__version__ = "999.0.0"                               # a Hermes newer than the recorded tree
    package.main = main
    monkeypatch.setitem(sys.modules, "hermes_cli", package)
    monkeypatch.setitem(sys.modules, "hermes_cli.main", main)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    before = threading.active_count()
    got = [guard.pre_tool_call("terminal", {"command": line}) for line in HERMES_LINES]
    assert not called and threading.active_count() == before
    assert [action(g) for g in got] == [action(w) for w in want]
    assert action(got[3]) in STOPPED and action(got[4]) in STOPPED      # what only a newer Hermes has asks: never an allow by a guess


def test_the_hook_never_imports_hermes_s_main(monkeypatch):
    """Where Hermes's `hermes_cli.main` is not loaded, the hook does not load it (importing it runs Hermes's start-up)."""
    class Refuse:
        asked: list = []

        def find_spec(self, name, path=None, target=None):
            if name == "hermes_cli.main":
                self.asked.append(name)
                raise AssertionError("the hook imported hermes_cli.main")
            return None
    monkeypatch.delitem(sys.modules, "hermes_cli.main", raising=False)
    finder = Refuse()
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
    for line in HERMES_LINES:
        answer = guard.pre_tool_call("terminal", {"command": line})
        assert answer is None or answer.get("message") != guard._verdict.UNREADABLE, (line, answer)
    assert not finder.asked


def test_no_plugin_file_names_the_private_builder():
    for path in sorted(PLUGIN.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert "_build_cli_parser" not in source, path.name
    tree = (PLUGIN / "hermes_tree.py").read_text(encoding="utf-8")
    assert "hermes_cli.main" not in tree and "import threading" not in tree


def test_a_glob_over_a_folder_that_holds_a_hermes_home_is_blocked(tmp_path):
    """The glob walk still sees what a glob could reach: under a folder that holds the test's Hermes home (and its keys), a
    run target `*/*/*.sh` could be a script in the keys folder, which is blocked (found by the suite, 12-18)."""
    home = Path(os.environ["HERMES_HOME"])
    if tmp_path not in home.parents:
        pytest.skip("this test run keeps its Hermes home elsewhere")
    assert action(terminal(f"sh {tmp_path}/*/*/*.sh")[0]) == "block"
