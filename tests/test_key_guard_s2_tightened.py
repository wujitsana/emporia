"""Two spellings the 2.1.3 readers disagreed on; the stricter reading wins (design 2.1.4, slice S2, `changes-S2.jsonl`).

* `her""mes backup`: the shell joins the quotes to `hermes`; the Hermes reader looked only at the text as typed.
* `cat <(hermes backup)`: the group after a redirect holds a command; the reader skipped it.
"""
from __future__ import annotations

import pytest
from tests.helpers import guard_corpus as gc

QUOTED_NAME = 'her""mes backup'
PROCESS_SUBSTITUTION = "cat <(hermes backup)"
TIGHTENED = (QUOTED_NAME, PROCESS_SUBSTITUTION)


@pytest.fixture(scope="module")
def guard():
    return gc.load_guard_dir(gc.ROOT / "hermes_plugin" / "emporia")


@pytest.mark.parametrize("command", TIGHTENED)
def test_the_stricter_reading_of_a_disputed_spelling_is_a_block(guard, command):
    assert gc.verdict_of(guard, "terminal", {"command": command})[0] == "block"
