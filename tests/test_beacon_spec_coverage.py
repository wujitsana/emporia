"""Every rule of the beacon specification has a test that carries its id.

`docs/beacon-spec.md` numbers every rule the beacon must hold (`### B-GROUP-n`) and ends with a table: rule, then
the test that covers it (`tests/file.py::name`) or `MISSING`. A test carries a rule's id in its docstring, or in a
marker:

    @pytest.mark.spec("B-COMMIT-3")
    def test_the_commitments_are_exactly_the_seated_players(): ...

Read from the sources (nothing is imported or run), this file fails when:

* a rule has no status, no row in the table, or two of either; or a row names no rule;
* a test the table names does not exist;
* a rule has no test carrying its id, unless it is on one of the two lists below;
* a rule on a list has a test carrying its id (take it off the list), or a list is longer than when it was written.

The lists only get shorter:

* `MISSING`: rules no test covers as written. Exactly the rows the table marks `MISSING`.
* `UNMARKED`: rules whose test exists and does not carry the id yet. The markers go in with the beacon gate.
* `RULES_OFF`: rules whose test sits in a file that still plays with the round rules off
  (`tests/fixtures/beacon_rules_off.txt`, `tests/test_beacon_rules_baseline.py`), so the rule is not shown under
  the rules a relay and a player's machine apply.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SPEC = TESTS.parent / "docs" / "beacon-spec.md"
LEGACY = TESTS / "fixtures" / "beacon_rules_off.txt"

RULE_ID = re.compile(r"\bB-[A-Z0-9]+-\d+\b")
_HEADING = re.compile(r"^### (B-[A-Z0-9]+-\d+)\s*$", re.M)
_STATUS = re.compile(r"^- \*\*Status:\*\* (.+)$", re.M)
_ROW = re.compile(r"^\| (B-[A-Z0-9]+-\d+) \| ([^|]*) \|", re.M)
_NAMED = re.compile(r"`tests/([\w/]+\.py)::(\w+)`")
STATUSES = ("holds", "gap (", "planned 2.1.4 (")

#: Rules no test covers as written. Shrink-only: cover the rule, name the test in the table, take the id off.
MISSING = frozenset({
    "B-ZERO-1", "B-CHAIN-4", "B-ROUND-1", "B-ROUND-4", "B-COMMIT-3", "B-COMMIT-4", "B-COMMIT-6", "B-DRAW-2",
    "B-DRAW-3", "B-GAME-6", "B-GAME-9", "B-TURN-4", "B-TURN-5", "B-TURN-6", "B-HOLD-2", "B-HOLD-3", "B-HOLD-5",
    "B-HOLD-7", "B-LOST-2", "B-LOST-3", "B-LOST-4", "B-LOST-5", "B-WITHHOLD-2", "B-WITHHOLD-3", "B-WITHHOLD-4",
    "B-CLIENT-6", "B-VERIFY-1", "B-VERIFY-2", "B-VERIFY-3", "B-VERIFY-5", "B-VERIFY-8", "B-VERIFY-9",
    "B-VERIFY-11", "B-REPLAY-2", "B-REPLAY-3", "B-N1-4",
})
MISSING_AT_MOST = 36

#: Rules whose test (the table names it) does not carry the id yet. Shrink-only: mark the test, take the id off.
UNMARKED = frozenset({
    "B-CHAIN-1", "B-CHAIN-2", "B-CHAIN-3", "B-CLOCK-1", "B-CLOCK-2", "B-CLOCK-3", "B-CLOCK-4", "B-CLOCK-5",
    "B-CLOCK-6", "B-ROUND-2", "B-ROUND-3", "B-ROUND-5", "B-ROUND-6", "B-COMMIT-1", "B-COMMIT-2", "B-COMMIT-5",
    "B-COMMIT-7", "B-COMMIT-8", "B-COMMIT-9", "B-COMMIT-10", "B-VOID-1", "B-VOID-2", "B-VOID-3", "B-DRAW-1",
    "B-DRAW-4", "B-DRAW-5", "B-DRAW-6", "B-DRAW-7", "B-GAME-1", "B-GAME-2", "B-GAME-3", "B-GAME-4", "B-GAME-5",
    "B-GAME-7", "B-GAME-8", "B-TURN-1", "B-TURN-2", "B-TURN-3", "B-TURN-7", "B-HOLD-1", "B-HOLD-4", "B-HOLD-6",
    "B-LOST-1", "B-LOST-6", "B-WITHHOLD-1", "B-WITHHOLD-5", "B-CLIENT-1", "B-CLIENT-2", "B-CLIENT-3",
    "B-CLIENT-4", "B-CLIENT-5", "B-CLIENT-7", "B-VERIFY-4", "B-VERIFY-6", "B-VERIFY-7", "B-VERIFY-10",
    "B-REPLAY-1", "B-REPLAY-4", "B-REPLAY-5", "B-N1-1", "B-N1-2", "B-N1-3",
})
UNMARKED_AT_MOST = 62

#: Rules whose test is in a file that plays with the round rules off. Shrink-only: move the test to the real rules
#: (`beacon_chain`, `@pytest.mark.real_beacon`) or name one that is, and take the id off.
RULES_OFF = frozenset({
    "B-CLOCK-2", "B-CLOCK-3", "B-CLOCK-5", "B-CLOCK-6", "B-ROUND-3", "B-ROUND-5", "B-ROUND-6", "B-COMMIT-2",
    "B-COMMIT-5", "B-COMMIT-7", "B-COMMIT-8", "B-COMMIT-9", "B-COMMIT-10", "B-VOID-3", "B-DRAW-5", "B-DRAW-6",
    "B-DRAW-7", "B-GAME-1", "B-GAME-2", "B-GAME-3", "B-GAME-4", "B-GAME-5", "B-GAME-7", "B-GAME-8", "B-TURN-1",
    "B-TURN-2", "B-TURN-7", "B-HOLD-1", "B-HOLD-6", "B-LOST-1", "B-LOST-6", "B-WITHHOLD-1", "B-CLIENT-3",
    "B-CLIENT-4", "B-CLIENT-5", "B-VERIFY-6", "B-VERIFY-10", "B-REPLAY-5", "B-N1-2", "B-N1-3",
})
RULES_OFF_AT_MOST = 40


# ── reading the specification ────────────────────────────────────────────────────────────────────────────────

def rule_ids(text: str) -> list[str]:
    """The ids of the rules, in the order the page lists them."""
    return _HEADING.findall(text)


def rule_blocks(text: str) -> dict[str, str]:
    """Each rule's own text: from its heading to the next heading of any level."""
    found = list(_HEADING.finditer(text))
    out: dict[str, str] = {}
    for m in found:
        rest = text[m.end():]
        stop = re.search(r"^#{2,3} ", rest, re.M)
        out.setdefault(m.group(1), rest[:stop.start()] if stop else rest)
    return out


def coverage_rows(text: str) -> list[tuple[str, str]]:
    """`(rule id, cell)` for each row of the table under "## Coverage"."""
    _, _, table = text.partition("\n## Coverage\n")
    return [(rid, cell.strip()) for rid, cell in _ROW.findall(table)]


def named_test(cell: str) -> tuple[str, str] | None:
    """`(file under tests/, function)` a table cell names, or None for `MISSING`."""
    if cell == "MISSING":
        return None
    m = _NAMED.fullmatch(cell)
    if m is None:
        raise AssertionError(f"a coverage cell is `tests/file.py::name` or MISSING, not {cell!r}")
    return m.group(1), m.group(2)


# ── reading the tests ────────────────────────────────────────────────────────────────────────────────────────

def _spec_marks(decorators: list[ast.expr]) -> set[str]:
    """The ids in `@pytest.mark.spec("B-…", ...)` decorators."""
    out: set[str] = set()
    for d in decorators:
        if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "spec":
            out.update(a.value for a in d.args if isinstance(a, ast.Constant) and isinstance(a.value, str)
                       and RULE_ID.fullmatch(a.value))
    return out


def carried_in(source: str) -> dict[str, set[str]]:
    """`{test function: the rule ids it carries}` for one test file's source: the ids in the function's docstring
    and in its `spec` markers, and the markers of a class it sits in."""
    out: dict[str, set[str]] = {}

    def walk(body: list[ast.stmt], inherited: set[str]) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, inherited | _spec_marks(node.decorator_list))
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
                ids = inherited | _spec_marks(node.decorator_list)
                ids.update(RULE_ID.findall(ast.get_docstring(node) or ""))
                out.setdefault(node.name, set()).update(ids)

    walk(ast.parse(source).body, set())
    return out


def carried() -> dict[str, dict[str, set[str]]]:
    """`{file under tests/: {test function: ids}}` for every test file but this one."""
    out: dict[str, dict[str, set[str]]] = {}
    for path in sorted(TESTS.rglob("test_*.py")):
        if path != Path(__file__).resolve():
            out[path.relative_to(TESTS).as_posix()] = carried_in(path.read_text(encoding="utf-8"))
    return out


def legacy_files() -> set[str]:
    return {ln.strip() for ln in LEGACY.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")}


# ── the checks ───────────────────────────────────────────────────────────────────────────────────────────────

def test_every_rule_has_one_id_one_status_and_one_row():
    text = SPEC.read_text(encoding="utf-8")
    ids = rule_ids(text)
    assert ids, "docs/beacon-spec.md lists no rule"
    assert len(ids) == len(set(ids)), f"rule ids used twice: {sorted({i for i in ids if ids.count(i) > 1})}"
    for rid, block in rule_blocks(text).items():
        for part in ("- **Rule:**", "- **Enforced by:**", "- **Code:**"):
            assert block.count(part) == 1, f"{rid} has no single line {part}"
        status = _STATUS.findall(block)
        assert len(status) == 1 and status[0].startswith(STATUSES), \
            f"{rid}: one status line, starting with one of {STATUSES}"
    rows = [rid for rid, _ in coverage_rows(text)]
    assert rows == ids, ("the coverage table lists each rule once, in the page's order: "
                         f"{sorted(set(rows) ^ set(ids)) or 'the order differs'}")


def test_a_rule_planned_for_later_says_what_its_records_read_until_then():
    text = SPEC.read_text(encoding="utf-8")
    silent = [rid for rid, block in rule_blocks(text).items()
              if _STATUS.findall(block)[0].startswith("planned") and '"unverified"' not in block]
    assert not silent, f'a planned rule says its records read "unverified" until it lands: {silent}'


def test_every_test_the_table_names_exists():
    tests = carried()
    gone = []
    for rid, cell in coverage_rows(SPEC.read_text(encoding="utf-8")):
        named = named_test(cell)
        if named is not None and named[1] not in tests.get(named[0], {}):
            gone.append(f"{rid}: tests/{named[0]}::{named[1]}")
    assert not gone, f"the coverage table names tests that do not exist: {gone}"


def test_every_rule_is_carried_by_a_test_or_is_on_a_list():
    text = SPEC.read_text(encoding="utf-8")
    tests = carried()
    carriers: dict[str, set[tuple[str, str]]] = {}
    for file, functions in tests.items():
        for name, ids in functions.items():
            for rid in ids:
                carriers.setdefault(rid, set()).add((file, name))
    rows = dict(coverage_rows(text))
    assert not set(carriers) - set(rows), f"tests carry ids the page does not list: {sorted(set(carriers) - set(rows))}"
    assert not MISSING & UNMARKED, f"on both lists: {sorted(MISSING & UNMARKED)}"

    marked_missing = {rid for rid, cell in rows.items() if named_test(cell) is None}
    assert marked_missing == MISSING, (
        "MISSING is exactly the rows the table marks MISSING: "
        f"only in the table {sorted(marked_missing - MISSING)}, only on the list {sorted(MISSING - marked_missing)}")

    problems = []
    for rid, cell in rows.items():
        named = named_test(cell)
        if rid in carriers and rid in MISSING | UNMARKED:
            problems.append(f"{rid} is carried by {sorted(carriers[rid])}: take it off the list (and name the test "
                            "in the table)")
        elif rid not in carriers and rid not in MISSING | UNMARKED:
            problems.append(f"{rid} has no test carrying its id")
        elif rid in carriers and named not in carriers[rid]:
            problems.append(f"{rid}: the table names {cell}, and the id is carried by {sorted(carriers[rid])}")
    assert not problems, "\n".join(problems)


def test_the_lists_only_get_shorter():
    ids = set(rule_ids(SPEC.read_text(encoding="utf-8")))
    for name, listed, most in (("MISSING", MISSING, MISSING_AT_MOST), ("UNMARKED", UNMARKED, UNMARKED_AT_MOST),
                               ("RULES_OFF", RULES_OFF, RULES_OFF_AT_MOST)):
        assert not listed - ids, f"{name} names ids the page does not list: {sorted(listed - ids)}"
        assert len(listed) <= most, f"{name} grew to {len(listed)} (at most {most}): the list only gets shorter"


def test_a_rule_whose_test_plays_with_the_rules_off_is_listed():
    legacy = legacy_files()
    off = set()
    for rid, cell in coverage_rows(SPEC.read_text(encoding="utf-8")):
        named = named_test(cell)
        if named is not None and named[0] in legacy:
            off.add(rid)
    assert off == RULES_OFF, (
        "RULES_OFF is exactly the rules whose test is in a file of tests/fixtures/beacon_rules_off.txt: "
        f"not listed {sorted(off - RULES_OFF)}, listed and no longer so {sorted(RULES_OFF - off)}")


def test_the_reader_sees_an_id_in_a_docstring_and_in_a_marker():
    first, second, third = "B-" + "SAMPLE-1", "B-" + "SAMPLE-2", "B-" + "SAMPLE-3"
    source = (
        "import pytest\n"
        f"@pytest.mark.spec({first!r}, {second!r})\n"
        "def test_marked(): pass\n"
        "def test_documented():\n"
        f"    '''Covers {third}.'''\n"
        "def helper():\n"
        f"    '''{first} in a helper is not a test's.'''\n"
        f"@pytest.mark.spec({third!r})\n"
        "class TestGroup:\n"
        "    async def test_inside(self): pass\n"
        "def test_plain(): pass\n")
    assert carried_in(source) == {"test_marked": {first, second}, "test_documented": {third},
                                  "test_inside": {third}, "test_plain": set()}
