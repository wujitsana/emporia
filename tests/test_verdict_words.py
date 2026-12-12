"""The plain words for "unverified" (`emporia.verdict_words`): every check that can read "unchecked" has a reason, the
reasons never sound like an accusation, and the verify tool's `meaning` and the console's `reasons` carry them."""
from __future__ import annotations

import re
from pathlib import Path

from emporia import verdict_words as vw

SRC = Path(__file__).resolve().parent.parent / "src" / "emporia"
BANNED = re.compile(r"error|fail|cheat|fraud|forg|tamper|wrong|attack|invalid", re.I)


def _unchecked_check_ids() -> set[str]:
    """Every check id the sources give an unchecked finding: note("id", UNCHECKED, ...) and ("id", "unchecked", ...)."""
    found: set[str] = set()
    pattern = re.compile(r"""\(\s*["'](\w+)["']\s*,\s*(?:UNCHECKED|["']unchecked["'])""")
    for path in (SRC / "verify.py", SRC / "game_export.py", SRC / "game_kit" / "leavers.py"):
        found |= set(pattern.findall(path.read_text()))
    return found - {"ok", "fail", "unchecked"}          # a tuple of statuses (`for want in ("fail", "unchecked")`) is no check


def test_every_check_that_can_be_unverified_has_a_plain_reason():
    ids = _unchecked_check_ids()
    assert {"move_signature", "join_signature", "replay", "verdict", "result", "leave_mark", "round_proof"} <= ids
    assert not ids - set(vw.REASONS), f"no plain reason for: {sorted(ids - set(vw.REASONS))}"
    assert "rand" in vw.REASONS and "unsigned_leave" in vw.REASONS


def test_every_refinement_names_a_reason_and_the_reasons_are_plain():
    assert all(key in vw.REASONS for key, _ in vw.REFINEMENTS)
    for key, text in {**vw.REASONS, "generic": vw.GENERIC}.items():
        assert text and text == text.strip() and not text.endswith("."), key
        assert len(text) < 140, key
        assert not BANNED.search(text), f"{key}: {text}"


def test_a_finding_reads_by_its_cause_then_its_check():
    clock = {"check": "rand", "status": "unchecked", "detail": "the game ended on the clock (timeout): the rules"}
    assert vw.reason_of(clock) == vw.REASONS["clock_end"]
    bare = {"check": "rand", "status": "unchecked", "detail": "3 act(s) carry no witness (a client before 2.1.3)"}
    assert vw.reason_of(bare) == vw.REASONS["no_witness"]
    assert vw.reason_of({"check": "leave_time", "status": "unchecked", "detail": "x"}) == vw.REASONS["leave_time"]
    assert vw.reason_of({"check": "brand_new_check", "status": "unchecked", "detail": "x"}) == vw.GENERIC


def test_meaning_says_what_each_verdict_is():
    finding = {"check": "rand", "status": "unchecked", "detail": "the game ended on the clock (timeout)"}
    said = vw.meaning_of("unverified", [finding, dict(finding)])
    assert said == ("Nothing was found wrong. Not proven: the game ended on the clock; only the relay saw the time. "
                    "This is not evidence of cheating.")
    assert vw.reasons_of([finding, dict(finding), {"check": "verdict", "status": "ok", "detail": ""}]) == \
        [vw.REASONS["clock_end"]]
    assert "holds" in vw.meaning_of("ok", [])
    assert "2 checks" in vw.meaning_of("fail", [], 2)
