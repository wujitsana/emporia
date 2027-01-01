"""The plugin's entry against what `register(ctx)`'s entry answered on the same calls, recorded before it was removed
(`tests/helpers/sdk_parity`).

The entry may never be looser. It may be stricter where no folder can be pinned: such a call's relative words are read
wherever they could reach something protected (`guard_reach`), so a refusal can carry another reason, and code naming a
bare word can be refused where the recorded entry allowed it."""

from __future__ import annotations

import json

import pytest

from tests.helpers import sdk_parity as parity

RECORDED = json.loads(parity.FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", sorted(parity.TURNS))
def test_no_call_is_answered_more_loosely(kind, tmp_path, monkeypatch):
    rows, was = RECORDED["rows"], RECORDED["turns"][kind]["calls"]
    now = parity.call_answers("sdk", kind, rows, tmp_path, monkeypatch)
    looser, other = parity.looser_and_other(rows, was, now)
    refused = sum(answer is not None for answer in was)
    print(f"\n{kind}: {len(rows)} calls, {refused} refused or asked as recorded, {len(looser)} looser, "
          f"{len(other)} otherwise different")
    for line in looser + other:
        print("  ", line)
    assert len(rows) >= 300 and refused > len(rows) // 10
    assert not looser
    # what was let through and now is not: only code, which takes no folder
    assert {tool for _id, before, _now, tool in other if before is None} <= {"execute_code"}


@pytest.mark.parametrize("kind", sorted(parity.TURNS))
def test_a_result_is_rewritten_as_recorded(kind, tmp_path, monkeypatch):
    assert parity.result_answers("sdk", kind, tmp_path, monkeypatch) == RECORDED["turns"][kind]["results"]
