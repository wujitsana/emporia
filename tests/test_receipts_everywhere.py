"""B-REPLAY-4 in every reader: the relay's signed move receipts, which the tools already keep, can be handed to
`verify_game`, `beacon_game.check_record`, the export check (`game_export.verify_line`) and `scripts/verify_beacon.py`, and
each reads them the same way (`beacon_game.receipt_findings`): a move the relay accepted and its public log does not hold is
a FAIL. A reader that is given none reads as before.

Played through the harness of the beacon contract (`tests/beacon_chain.py`, the real round rules on the test beacon), so
the receipts are the ones the agent's own tool call kept (`mcp_tools/turns._keep_receipt`).
"""

from __future__ import annotations

import copy
import json

import pytest

from emporia import beacon_game, game_export, verify
from emporia.mcp_tools.turns import _agent_dir
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon


def _kept(p: F.Played) -> list[dict]:
    """Every receipt the players' tools kept for this game, as the files hold them."""
    out: list[dict] = []
    for aid in p.agents:
        path = _agent_dir(aid, "receipts", p.sid, ".jsonl")
        if path.exists():
            out += verify.receipts_from_text(path.read_text())
    return out


def _played(relay, module_type: str = F.DICE) -> F.Played:  # noqa: F811
    t = relay.table(BC.GAMES[module_type]).open().deal()
    assert t.play()["status"] == "completed"
    return F.played_from(relay, t)


def _hide(p: F.Played, receipt: dict) -> None:
    """The record and the exported line of `p` as a relay that took the move of `receipt` and hid it would serve them: the
    entry gone, the chain made again (so that the chain itself still verifies)."""
    gone = receipt["block_hash"]
    p.record["log"] = [e for e in p.record["log"] if e.get("block_hash") != gone]
    F.rechain(p.record["log"])
    if p.line is not None:
        p.line["moves"] = [e for e in p.line["moves"] if e.get("block_hash") != gone]
        F.rechain(p.line["moves"])


def _receipt_findings(report: dict) -> list[dict]:
    return [f for f in report["findings"] if f["check"] == "receipt"]


def test_the_receipts_the_tools_keep_are_one_per_move_and_read_ok_in_every_reader(relay, monkeypatch, capsys, tmp_path):  # noqa: F811
    """B-REPLAY-4: an honest game with its receipts reads ok (each receipt is read, none is a finding) in all four readers."""
    p = _played(relay)
    receipts = _kept(p)
    assert receipts, "the tools kept no receipt of an honest game"
    rec = copy.deepcopy(p.record)
    report = verify.verify_game(**{**rec, "receipts": receipts})
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] != "ok"]
    assert len(_receipt_findings(report)) == len(receipts)
    assert beacon_game.check_record(F.module_of(p.module_type), rec["session"], dict(rec["public_keys"]),
                                    rec["relay_verdict"], rec["log"], receipts, rec["relay_key"]) \
        == beacon_game.check_record(F.module_of(p.module_type), rec["session"], dict(rec["public_keys"]),
                                    rec["relay_verdict"], rec["log"])
    line = game_export.verify_line(p.line, rec["relay_key"], receipts)
    assert line["verdict"] == "ok", [f for f in line["findings"] if f["status"] != "ok"]
    assert len(_receipt_findings(line)) == len(receipts)
    path = tmp_path / "receipts.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in receipts))
    read = F.read_script(p.sid, rec["session"], rec["log"], p.docs, monkeypatch, capsys, tail=4000,
                         extra=("--receipts", str(path), "--relay-key", rec["relay_key"]))
    assert read.verdict == F.OK, read.why


def test_a_relay_that_hid_a_move_is_caught_by_the_movers_receipt_in_every_reader(relay, monkeypatch, capsys, tmp_path):  # noqa: F811
    """B-REPLAY-4: a relay that accepted a move and then left it out of the log it serves (the chain made again) reads FAIL in
    `verify_game`, `check_record`, the export check and the script, once the receipt is handed over; the readers that are
    given none cannot tell (which is why every reader can take them)."""
    p = _played(relay)
    receipts = _kept(p)
    last = receipts[-1]
    _hide(p, last)
    rec = p.record
    key = rec["relay_key"]
    assert not any(f["status"] == "fail" and f["check"] == "receipt"
                   for f in verify.verify_game(**{**copy.deepcopy(rec), "receipts": []})["findings"])
    report = verify.verify_game(**{**copy.deepcopy(rec), "receipts": receipts})
    assert report["verdict"] == "fail"
    assert any(f["status"] == "fail" and "does not contain it" in f["detail"] for f in _receipt_findings(report))
    got = beacon_game.check_record(F.module_of(p.module_type), rec["session"], dict(rec["public_keys"]),
                                   rec["relay_verdict"], rec["log"], receipts, key)
    assert got is not None and got[0] == beacon_game.FAIL and "does not contain it" in got[1]
    line = game_export.verify_line(p.line, key, receipts)
    assert line["verdict"] == "fail" and any("does not contain it" in f["detail"] for f in _receipt_findings(line))
    path = tmp_path / "receipts.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in receipts))
    read = F.read_script(p.sid, rec["session"], rec["log"], p.docs, monkeypatch, capsys, tail=4000,
                         extra=("--receipts", str(path), "--relay-key", key))
    assert read.verdict == F.FAIL and "does not contain it" in read.why


def test_a_receipt_signed_by_another_key_than_the_pinned_one_fails_and_one_of_another_game_is_skipped(relay):  # noqa: F811
    """B-REPLAY-4: under a pinned relay key a receipt that names another key is a FAIL (not read as the relay's); a receipt
    of another game is not this game's finding."""
    p = _played(relay)
    receipts = _kept(p)
    rec = p.record
    other = {**receipts[0], "session_id": "sess_not_this_one"}
    assert beacon_game.receipt_findings(p.sid, rec["log"], [other], rec["relay_key"]) == []
    wrong = beacon_game.receipt_findings(p.sid, rec["log"], receipts[:1], "00" * 32)
    assert wrong and wrong[0][1] == beacon_game.FAIL
    assert beacon_game.receipt_findings(p.sid, rec["log"], receipts, [rec["relay_key"]])[0][1] == beacon_game.OK


def test_the_receipts_file_is_one_receipt_per_line_or_a_list_and_nothing_else():
    """B-REPLAY-4: `verify.receipts_from_text` reads what the tools keep (JSON lines) or one JSON list; text that is neither
    is a ValueError, never a half read."""
    one, two = {"session_id": "s", "step_number": 1}, {"session_id": "s", "step_number": 2}
    assert verify.receipts_from_text("") == []
    assert verify.receipts_from_text(json.dumps(one) + "\n\n" + json.dumps(two) + "\n") == [one, two]
    assert verify.receipts_from_text(json.dumps([one, two])) == [one, two]
    with pytest.raises(ValueError):
        verify.receipts_from_text("not json")
    with pytest.raises(ValueError):
        verify.receipts_from_text(json.dumps([1, 2]))
