"""The dashboard's words for the Lore's quiet rule carry the numbers the relay uses (`modules/lore.py`)."""

from __future__ import annotations

import re
from pathlib import Path

from emporia.modules import lore

TS = Path(__file__).resolve().parent.parent / "dashboard" / "src" / "loreBook.ts"


def test_quiet_rule_text_matches_the_python_constants():
    text = TS.read_text()
    m = re.search(r'export const QUIET_RULE = "(?P<t>[^"]+)"', text)
    assert m, "QUIET_RULE not found in loreBook.ts"
    rule = m["t"]
    live = re.search(r"needs (\d+) events .*? at least (\d+) operators", rule)
    practice = re.search(r"A practice page needs (\d+),", rule)
    assert live and practice, rule
    assert (int(live[1]), int(live[2])) == (lore.QUIET_MIN_EVENTS, lore.QUIET_MIN_OPERATORS)
    assert int(practice[1]) == lore.QUIET_MIN_PRACTICE
