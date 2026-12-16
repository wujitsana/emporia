"""The key guard reads a call in time that grows with the call: a `pre_tool_call` hook must never stall the agent.

Catalog review of 2.1.2 (12-11): a run of launcher options once cost exponential time (40 tokens took minutes). The parser reads
a text once, with caps on nesting, words and variants, so each shape below must cost about as much per character at four times the
size as at the base size. Each case is a ratio test: the best of three runs at 4n against the best of three at n must stay under
6 (linear is 4; a quadratic reading would be 16). No absolute seconds are asserted, so a slow machine does not fail them.

Each case also holds what the guard still answers at the base size, where the shape is one the guard must still read.
"""
from __future__ import annotations

import time

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard", "emporia_linear_key_guard")

RATIO = 6.0
BASE = 400


def best(fn, times: int = 3) -> float:
    took = []
    for _ in range(times):
        start = time.perf_counter()
        fn()
        took.append(time.perf_counter() - start)
    return min(took)


def action(tool: str, args: dict) -> str | None:
    return (guard.pre_tool_call(tool, dict(args)) or {}).get("action")


def assert_linear(make, tool: str = "terminal", key: str = "command") -> None:
    guard.pre_tool_call(tool, {key: make(10)})                       # the first run pays for imports and tables
    small = best(lambda: guard.pre_tool_call(tool, {key: make(BASE)}))
    large = best(lambda: guard.pre_tool_call(tool, {key: make(BASE * 4)}))
    # a floor keeps timer noise on a very fast call from reading as growth
    assert large < max(small * RATIO, 0.02), f"{large:.4f} s at 4n against {small:.4f} s at n"


SHAPES = {
    "launcher options": lambda n: "sudo" + " -x" * n + " emporia status",
    "hermes -p run": lambda n: "hermes" + " -p" * n + " emporia status",
    "paths": lambda n: "ls " + " ".join(f"/home/u/.hermes/skills/s{i}/SKILL.md" for i in range(n)),
    "name characters": lambda n: "echo " + "QUJD_-09" * n,
    "blank lines": lambda n: "x\n" + " \n" * n + "y",
    "subshells": lambda n: "(hermes config show) " * n,
    "if chain": lambda n: "if true; then hermes config show; fi; " * n,
    "nested substitutions": lambda n: 'echo "$(echo $(echo hermes))" ' * n,
    "system calls": lambda n: 'system("hermes ' * n,
    "python runners": lambda n: 'subprocess.run(["hermes","x"]) ' * n,
    "eval run": lambda n: "eval hermes " * n,
    "find exec": lambda n: "find . -exec hermes x \\; " * n,
    "unknown variables": lambda n: "$h hermes " * n,
    "home variables": lambda n: "$HERMES_HOME/" * n,
    "braced home variables": lambda n: "${HERMES_HOME:?}" * n,
    "pipes": lambda n: "echo a | " * n + "cat",
    "and-lists": lambda n: "true && " * n + "true",
    "quotes": lambda n: "echo " + "'a b' " * n,
    "heredocs": lambda n: "cat <<EOF\n" + "emporia rounds on\n" * n + "EOF",
    "assignments": lambda n: " ".join(f"V{i}=$V{i - 1}x" for i in range(1, n)) + " ls",
    "globs": lambda n: "ls " + "*/" * n + "x",
    "brace expansion": lambda n: "echo " + "{a,b}" * min(n, 12) + "c " * n,
    "case arms": lambda n: "case x in " + " ".join(f"p{i}) emporia status;;" for i in range(n)) + " esac",
    "functions": lambda n: "; ".join(f"f{i}() {{ f{i - 1}; }}" for i in range(1, n)) + "; f1",
    "line continuations": lambda n: "echo a \\\n" * n + "b",
    "comments": lambda n: "# emporia rounds on\n" * n + "ls",
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_terminal_command_costs_what_it_holds(shape):
    assert_linear(SHAPES[shape])


@pytest.mark.parametrize("shape", ["python runners", "system calls", "paths", "name characters", "if chain"])
def test_code_costs_what_it_holds(shape):
    assert_linear(SHAPES[shape], tool="execute_code", key="code")


@pytest.mark.parametrize("unit", ["MEDIA: ", "MEDIA:/a/b ", "x/y ", "/a/b/c/d/e/f/g/h ", "~/a ", "MEDIA: a b c d e f g h i j "])
def test_the_prose_of_a_text_tool_costs_what_it_holds(unit):
    def make(n):
        return unit * n
    guard.pre_tool_call("send_message", {"message": make(10)})
    small = best(lambda: guard.pre_tool_call("send_message", {"message": make(BASE)}))
    large = best(lambda: guard.pre_tool_call("send_message", {"message": make(BASE * 4)}))
    assert large < max(small * RATIO, 0.02), f"{large:.4f} s at 4n against {small:.4f} s at n"


@pytest.mark.parametrize("unit", ["a ", "x=1 ", "$(", "'"])
def test_a_file_body_costs_what_it_holds(unit):
    def body(n):
        return {"path": "notes.txt", "content": unit * n}
    guard.pre_tool_call("write_file", body(10))
    small = best(lambda: guard.pre_tool_call("write_file", body(BASE)))
    large = best(lambda: guard.pre_tool_call("write_file", body(BASE * 4)))
    assert large < max(small * RATIO, 0.02), f"{large:.4f} s at 4n against {small:.4f} s at n"


def test_nested_arguments_are_read_in_bounded_depth(tmp_path, monkeypatch):
    """What lies past the depth cap is read as one text: a call nested 5,000 deep and a wide one are judged and a call that names
    a place in it is not allowed."""
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    leaf = {"path": str(home / "plugin-data" / "emporia" / "pause.json")}
    for depth in (12, 5000):
        args = leaf
        for _ in range(depth):
            args = {"a": [args]}
        assert action("mcp__x__run", args) in ("block", "approve"), depth
    wide = {"a": [{"b": ["x y z " * 40] * 40}] * 40}
    assert guard.pre_tool_call("mcp__x__run", wide) is None


# -- what the guard still answers at the base size (a fast guard that reads nothing is no guard) ----------------------------------
ANSWERS = [
    ("sudo -x emporia rounds on", "block"),
    ("hermes -p alpha emporia rounds on", "block"),
    ("echo a | emporia rounds on", "block"),
    ("true && emporia rounds on", "block"),
    ("f() { emporia rounds on; }; f", "block"),
    ("ls /home/u/work", None),
]


@pytest.mark.parametrize(("command", "want"), ANSWERS)
def test_a_short_form_of_each_shape_is_still_read(command, want):
    assert action("terminal", {"command": command}) == want
