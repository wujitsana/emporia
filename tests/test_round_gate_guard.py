"""A guard: a drand round is compared with a clock in `emporia.round_gate` (and `emporia.beacon_clock`) and nowhere
else. Every call site used to pick its own clock and margin for "is this round still in the future"; one that does
so again, in a new game or a new check, fails here.

What is caught: any comparison (`<`, `>=`, ...) one side of which calls `round_time(...)` or `round_at(...)`. What is
not: arithmetic that only places a time (`max(now, round_time(r))`, a wait of `round_time(r) - now` seconds), and a
comparison through a variable that holds a round's time; the review reads those.
"""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "emporia"
OWNERS = {"round_gate.py", "beacon_clock.py"}
ROUND_CLOCK = {"round_time", "round_at"}

#: The comparisons that stay where they are, as "path::function", each with why. All are the calendar rounds of the
#: Lore, the omens and the field (a round fixed by a date, not named by a player), which the beacon lanes of this
#: release did not touch.
EXCEPTIONS = {
    "omens.py::day_round": "arithmetic on a given time: the first round at or after a day's instant, no clock read",
    "omens_db.py::draw_day": "the day's calendar round against the relay clock (is the omen's round out)",
    "field_db.py::_log_due": "the day's calendar window against the relay clock (commitments logged before its round)",
    "lore_ledger.py::snapshot_source": "a stored time against the call's calendar round, no clock read",
    "routes/lore.py::_beacons": "the calendar rounds of a Lore's calls against a given time",
}


def _calls_round_clock(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            f = sub.func
            if (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")) in ROUND_CLOCK:
                return True
    return False


def comparisons(path: Path) -> list[tuple[str, int]]:
    """(enclosing function, line) of each comparison in `path` that calls `round_time` or `round_at`."""
    out: list[tuple[str, int]] = []

    def walk(node: ast.AST, inside: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else inside
            if isinstance(child, ast.Compare) and _calls_round_clock(child):
                out.append((inside, child.lineno))
            walk(child, name)

    walk(ast.parse(path.read_text()), "<module>")
    return out


def found() -> dict[str, list[int]]:
    hits: dict[str, list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        if path.name in OWNERS and path.parent == SRC:
            continue
        for func, line in comparisons(path):
            hits.setdefault(f"{path.relative_to(SRC).as_posix()}::{func}", []).append(line)
    return hits


def test_a_round_is_compared_with_a_clock_only_in_round_gate():
    extra = {k: v for k, v in found().items() if k not in EXCEPTIONS}
    assert not extra, ("a drand round is compared with a clock outside emporia.round_gate (use round_gate.check, "
                       f"sight, published, void_closed, lost, recorded_after or older_than): {extra}")


def test_every_listed_exception_still_exists():
    gone = sorted(set(EXCEPTIONS) - set(found()))
    assert not gone, f"listed as an exception but not a comparison there now (drop it from the list): {gone}"


def test_the_guard_sees_a_comparison_when_there_is_one(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("from emporia import rand\n\n\ndef f(r, clock):\n    return clock.now() < rand.round_time(r)\n\n\n"
                   "def g(r, now):\n    return max(now, rand.round_time(r))\n")
    assert comparisons(bad) == [("f", 5)]
