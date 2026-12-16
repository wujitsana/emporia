"""The Python path (`py_read.py`, design section 1.7): code to runner calls and facts. A string that reaches no runner is data
(a list of command strings in a test is free); one that reaches a runner is read as the shell or Python it is; a runner whose
argument the walk cannot follow falls back to the strings of the code; code that does not parse is flagged, never allowed."""
from __future__ import annotations

import time

import pytest
from tests.helpers import calls_show
from tests.helpers.plugin import load_plugin_module

pr = load_plugin_module("py_read", "emporia_py_read_test")
gc = load_plugin_module("guard_calls", "emporia_guard_calls_py_test")
HOMES = {"HOME": "/h", "HERMES_HOME": "/h/.hermes"}
W = pr.WILD

#: (code, runners as (kind, text or argv, complete))
RUNNERS = [
    ("import os\nos.system('emporia rounds on')", [("shell", "emporia rounds on", True)]),
    ("import subprocess\nsubprocess.run('emporia x', shell=True)", [("shell", "emporia x", True)]),
    ("import subprocess\nsubprocess.run(['emporia', 'x'])", [("argv", ("emporia", "x"), True)]),
    ("import subprocess as sp\nsp.check_output(['emporia', 'x'], shell=False)", [("argv", ("emporia", "x"), True)]),
    ("import subprocess\na = 'rounds'\nsubprocess.run(['emporia', a, 'on'])", [("argv", ("emporia", "rounds", "on"), True)]),
    ("import subprocess\nsubprocess.run(f'emporia post {m}', shell=True)", [("shell", "emporia post " + W, False)]),
    ("import os\nos.system('emporia ' + sys.argv[1])", [("shell", "emporia " + W, False)]),
    ("import os\nos.system('emporia %s on' % x)", [("shell", "emporia " + W + " on", False)]),
    ("import os\nos.system('emporia {} on'.format(x))", [("shell", "emporia " + W + " on", False)]),
    ("import os\nos.system(' '.join(['emporia', x]))", [("shell", "emporia " + W, False)]),
    ("os.execvp('emporia', ['emporia', 'a'])", [("argv", ("emporia", "a"), True)]),
    ("exec('import os; os.system(\"emporia a\")')", [("python", 'import os; os.system("emporia a")', True)]),
    ("import os\nc = input()\nos.system(c)", [("unknown", None, False)]),
    ("import os\nprint('emporia rounds on')\nCASES = ['emporia rounds on']", []),
    ("class T:\n    def f(self):\n        self.runner.system('emporia a')", [("shell", "emporia a", True)]),
]


@pytest.mark.parametrize("code,expected", RUNNERS)
def test_runners(code, expected):
    got = [(r.kind, r.argv if r.kind == "argv" else r.text, r.complete) for r in pr.read(code, HOMES).runners]
    assert got == expected


#: (code, facts as (kind, name, value, mode))
FACTS = [
    ("import os\nopen(os.path.join(os.environ['HERMES_HOME'], '.env')).read()", [("file", "open", "/h/.hermes/.env", "read")]),
    ("from pathlib import Path\n(Path.home() / '.hermes' / '.env').read_text()", [("file", "read_text", "/h/.hermes/.env", "read")]),
    ("open('/h/x', 'w')", [("file", "open", "/h/x", "write")]),
    ("import shutil, os\nshutil.copytree(os.path.expanduser('~/.hermes'), '/o')", [("file", "shutil.copytree", "/h/.hermes", "walk")]),
    ("import os\nos.environ['EMPORIA_WAKE'] = 'open'", [("env", "EMPORIA_WAKE", "open", "write")]),
    ("from emporia import self_settings as s\ns.set_lock('none')",
     [("internal", "emporia.self_settings.set_lock", None, ""), ("import", "emporia.self_settings", None, "")]),
    ("from tools.registry import registry\nregistry.dispatch('terminal', {})", [("dispatch", "tools.registry.registry.dispatch", None, "")]),
]


@pytest.mark.parametrize("code,expected", FACTS)
def test_facts(code, expected):
    got = [(f.kind, f.name, f.value, f.mode) for f in pr.read(code, HOMES).facts]
    assert sorted(got, key=str) == sorted(expected, key=str)


def test_code_that_does_not_parse_is_flagged_not_allowed():
    for code in ("def f(:", "x = (" * 10, "\x00", "print(1" + ")" * 0):
        result = pr.read(code, HOMES)
        assert not result.parsed and "syntax" in result.flags


def test_a_source_past_the_cap_and_deep_nesting_are_flags_not_errors():
    assert "source" in pr.read("x = 1\n" * pr.MAX_SOURCE, HOMES).flags
    deep = "x = " + "[" * 2000 + "]" * 2000
    result = pr.read(deep, HOMES)
    assert result.flags


def test_a_name_assigned_twice_is_not_a_constant():
    result = pr.read("import subprocess\na = 'x'\na = input()\nsubprocess.run(['emporia', a])", HOMES)
    assert result.runners[0].argv == ("emporia", W) and not result.runners[0].complete


#: the same code through the resolver: the calls it leaves
CALLS = [
    ("import os\nos.system('emporia rounds on')", "emporia[plain] rounds on <python>"),
    ("import subprocess\nsubprocess.run(['emporia', 'rounds', 'on'])", "emporia[plain] rounds on <python>"),
    ("import os\nc = input()\nos.system(c)\nCASES = ['emporia round? on']", "emporia[plain] ~round* on <python> !fallback"),
    ("CASES = ['emporia round? on', 'emporia $A $B']\nprint('Is emporia installed? [y/n]')", ""),
    ("exec(\"import os; os.system('emporia rounds on')\")", "emporia[plain] rounds on <python>"),
    ("def f(:  # emporia rounds on", "emporia[plain] rounds on ['py-syntax']"),
]


@pytest.mark.parametrize("code,shown", CALLS)
def test_code_to_calls(code, shown):
    assert calls_show.show(gc.read_python(code, homes=HOMES)) == shown


def test_unparsed_code_is_scanned_as_text():
    reading = gc.read_python("def f(:\n  os.system('emporia rounds on')", homes=HOMES)
    assert any(c.program == "emporia" for c in reading.calls) and "py-syntax" in reading.flags


def test_python_reading_is_linear():
    def best(n):
        code = "import os\n" + "os.system('emporia a')\n" * (n // 22)
        took = []
        for _ in range(3):
            start = time.perf_counter()
            pr.read(code, HOMES)
            took.append(time.perf_counter() - start)
        return min(took)
    a, b, c = best(25_000), best(50_000), best(100_000)
    assert c < 2.0 and b < 2.8 * a + 0.05 and c < 2.8 * b + 0.05, (a, b, c)
