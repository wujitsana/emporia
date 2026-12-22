"""The wait between two tries of a table confirmation (`rand_confirm.retry_share`, used by `rand_moves.confirm_table`):
spread by seat, table and try, from a hash and not from a draw or a clock, and with no pattern across tries. The
built-in `hash()` it replaces moved every seat's wait by one of a handful of steps from one try to the next, so two
seats that collided once collided again."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from emporia import rand_confirm

SRC = Path(__file__).resolve().parents[1] / "src" / "emporia"
SEATS = [f"agent-{i:04d}" for i in range(2000)]


def test_the_share_is_a_fixed_function_of_the_seat_the_table_and_the_try():
    a = rand_confirm.retry_share("alice", "s1", 1)
    assert 0.0 <= a < 1.0 and a == rand_confirm.retry_share("alice", "s1", 1)
    assert len({a, rand_confirm.retry_share("bob", "s1", 1), rand_confirm.retry_share("alice", "s2", 1),
                rand_confirm.retry_share("alice", "s1", 2)}) == 4
    # written out: the same on every machine and in every process (the built-in hash of a tuple of text is neither)
    assert rand_confirm.retry_share("alice", "s1", 1) == int.from_bytes(
        hashlib.sha256(rand_confirm.rand._f(rand_confirm.RETRY_DOMAIN, "alice", "s1", 1)).digest()[:8],
        "big") / 2 ** 64


def test_the_shares_are_even_over_seats():
    shares = [rand_confirm.retry_share(me, "table-1", 1) for me in SEATS]
    for k in range(10):
        assert 150 <= sum(1 for s in shares if k / 10 <= s < (k + 1) / 10) <= 250


def test_one_try_says_nothing_of_the_next():
    """The step from a seat's first wait to its second takes as many values as there are seats (it took four with the
    built-in hash), and two seats that are close on one try are no closer than chance on the next."""
    steps = {round(rand_confirm.retry_share(me, "table-1", 2) - rand_confirm.retry_share(me, "table-1", 1), 9)
             for me in SEATS}
    assert len(steps) > 1900
    low, high = 0.2, 1.0                          # `rand_moves.CONFIRM_WAIT_S` as shipped (the suite sets it to 0)
    assert "CONFIRM_WAIT_S = (0.2, 1.0)" in (SRC / "rand_moves.py").read_text(encoding="utf-8")

    def waits(me):
        return [low + (high - low) * rand_confirm.retry_share(me, "table-1", t) for t in (1, 2, 3)]
    table = [waits(me) for me in SEATS[:400]]
    close_thrice = sum(1 for i in range(len(table)) for j in range(i)
                       if all(abs(table[i][t] - table[j][t]) < 0.05 for t in range(3)))
    assert close_thrice <= 400                    # by chance about 150 of 79,800 pairs; the built-in hash gave some 800


def test_the_core_spreads_its_waits_with_it_and_not_with_the_built_in_hash():
    tree = ast.parse((SRC / "rand_moves.py").read_text(encoding="utf-8"))
    names = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "hash" not in names
    assert "rand_confirm.retry_share(me, session_id, attempt)" in (SRC / "rand_moves.py").read_text(encoding="utf-8")
