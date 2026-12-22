"""A drand signature this process found true is not checked again (audit 12-22, improvement 3).

One check is about a quarter of a second of pure Python, and the same round is checked on every read of a table. The
memo (`beacon._VERIFIED`) holds only true answers, under everything the answer depends on (the chain, the pinned key,
the round, the signature as written), and is bounded.
"""

from __future__ import annotations

import pytest

from emporia import beacon, beacon_clock, rand
from tests.test_rand import R1000


@pytest.fixture(autouse=True)
def _own_memo():
    kept = dict(beacon._VERIFIED)
    beacon._VERIFIED.clear()
    yield
    beacon._VERIFIED.clear()
    beacon._VERIFIED.update(kept)


def _no_pairing(monkeypatch) -> list[int]:
    """From here on a pairing is counted and refused: an answer that still comes is the memo's."""
    import py_ecc.optimized_bls12_381 as curve
    run: list[int] = []

    def pairing(*args, **kwargs):
        run.append(1)
        raise AssertionError("the pairing was run")
    monkeypatch.setattr(curve, "pairing", pairing)
    return run


def test_a_true_signature_is_checked_once_and_proves_the_time_every_time(monkeypatch):
    noted: list[int] = []
    monkeypatch.setattr(beacon_clock, "note", lambda round_no, mono=None: noted.append(round_no))
    sig = R1000["signature"]
    assert beacon.verify(1000, sig) and noted == [1000]
    assert list(beacon._VERIFIED) == [(rand.CHAIN_HASH, rand.PUBLIC_KEY, 1000, sig)]
    run = _no_pairing(monkeypatch)
    assert beacon.verify(1000, sig) is True and not run
    assert noted == [1000, 1000], "a hit proves the time as the first check did"


def test_only_a_true_answer_is_kept_and_only_under_what_it_depends_on(monkeypatch):
    sig = R1000["signature"]
    flipped = sig[:-2] + ("00" if sig[-2:] != "00" else "01")
    for round_no, text in ((1001, sig), (1000, flipped), (1000, sig.upper()), (1000, ""), (True, sig), (0, sig)):
        assert beacon.verify(round_no, text) is False
    assert not beacon._VERIFIED, "a false or malformed signature is never kept"
    assert beacon.verify(1000, sig)
    run = _no_pairing(monkeypatch)
    assert beacon.verify(1001, sig) is False and run, "another round is checked in full"
    del run[:]
    with monkeypatch.context() as m:
        m.setattr(rand, "CHAIN_HASH", "00" * 32)
        assert beacon.verify(1000, sig) is False and run, "another chain: the kept answer is not its answer"
    with monkeypatch.context() as m:
        m.setattr(rand, "PUBLIC_KEY", rand.PUBLIC_KEY[:-2] + ("00" if rand.PUBLIC_KEY[-2:] != "00" else "01"))
        assert beacon.verify(1000, sig) is False, "another key: the kept answer is not its answer"
    assert beacon.verify(1000, sig) is True and len(beacon._VERIFIED) == 1


def test_the_memo_is_bounded_and_the_oldest_goes_first(monkeypatch):
    monkeypatch.setattr(beacon, "VERIFIED_MAX", 3)
    for n in range(5):
        beacon._known(("chain", "key", n, "sig"), keep=True)
    assert [k[2] for k in beacon._VERIFIED] == [2, 3, 4]
    assert not beacon._known(("chain", "key", 0, "sig")) and beacon._known(("chain", "key", 4, "sig"))
    assert beacon.VERIFIED_MAX == 3 and len(beacon._VERIFIED) == 3
