"""Commands a person runs and an agent's terminal may not, pinned one by one against the guard's CLI rows (they moved here from
the tests of the features they belong to, which asked the old matcher; this asks `guard_rows`, i.e. the rule the key guard runs)."""
from __future__ import annotations

import pytest
from tests.helpers import guard_rows as rows

PERSON_ONLY = [
    'emporia agent about kestrel --draft "x" --use-soul',
    "emporia relay seed ops",
    "emporia features on hosting",
    "emporia features off hosting",
    "emporia wallet release kappa --route 'POST http://x/y'",
]
NOT_PERSON_ONLY = ["emporia relay status", "emporia features", "emporia wallet pending kappa"]


@pytest.mark.parametrize("text", PERSON_ONLY)
def test_a_persons_command_is_in_the_person_only_rows(text):
    assert rows.matches(text, "person_only"), text


@pytest.mark.parametrize("text", NOT_PERSON_ONLY)
def test_a_reading_command_is_not(text):
    assert not rows.matches(text, "person_only"), text
