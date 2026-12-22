"""The suite's parts on CI: every test file in exactly one, the slow files spread (tests/helpers/shards.py)."""
from __future__ import annotations

from pathlib import Path

from tests.helpers.shards import HEAVY, deal

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("test_*.py"))


def test_every_file_is_in_exactly_one_part():
    part = deal(FILES, 4)
    assert sorted(part) == FILES and set(part.values()) == {0, 1, 2, 3}


def test_the_slow_files_are_spread_and_each_still_exists():
    assert set(HEAVY) <= set(FILES), sorted(set(HEAVY) - set(FILES))
    part = deal(FILES, 4)
    load = [sum(s for f, s in HEAVY.items() if part[f] == k) for k in range(4)]
    assert max(load) - min(load) < 0.25 * max(load), load


def test_a_new_file_moves_no_slow_one():
    before, after = deal(FILES, 4), deal([*FILES, "tests/test_aaa_new.py"], 4)
    assert all(before[f] == after[f] for f in HEAVY)
