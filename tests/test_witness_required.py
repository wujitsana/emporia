"""B-WITNESS-9: once no supported client lacks a witness and a settings claim (`compat.OLDEST_SUPPORTED` 2.1.3 or later), a
relay takes no act without a witness and no create or join without a claim in ANY game that draws, practice tables
included. Today (2.1.2 is supported) nothing changes: the same acts are taken, and a record that holds one reads
"unverified" as before.

The switch is the constant: these tests move it (`monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.3")`) and show the
refusal, its plain words, and that the honest games of 2.1.3 clients still play and read ok.
"""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from emporia import compat, turn_witness
from emporia import relay_server  # noqa: F401  (the hub first: the session routes import it; the cycle goes with S5)
from emporia.routes.sessions.action import check_witness
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon

GAMES_THAT_DRAW = tuple(BC.GAMES)


def _floor(monkeypatch) -> None:
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.3")


def test_today_a_relay_still_takes_an_unwitnessed_act_and_a_claim_less_entry(monkeypatch):
    """B-WITNESS-9: with 2.1.2 supported the helpers refuse nothing and `/health` says so."""
    assert compat.OLDEST_SUPPORTED == "2.1.2" and not compat.witness_required()
    assert compat.witness_refusal(True, False) == "" and compat.claim_refusal(True, False) == ""
    for module_type in GAMES_THAT_DRAW:
        module = F.module_of(module_type)
        if getattr(module, "WITNESS_REQUIRED", False):      # Tesseract v2: no unwitnessed act, whatever the floor
            with pytest.raises(HTTPException, match="Update Emporia"):
                check_witness(module, {"session_id": "sess_x"}, None, present=False)
            continue
        check_witness(module, {"session_id": "sess_x"}, None, present=False)    # taken: no raise


def test_once_2_1_3_is_the_oldest_supported_a_game_that_draws_takes_no_unwitnessed_act_and_says_why(monkeypatch):
    """B-WITNESS-9: every game that declares a draw refuses an act with no witness (400, in plain words that name the update),
    each kind of act through the one function every route calls; a game that draws nothing is not asked for one."""
    _floor(monkeypatch)
    assert compat.witness_required()
    for module_type in GAMES_THAT_DRAW:
        with pytest.raises(HTTPException) as refused:
            check_witness(F.module_of(module_type), {"session_id": "sess_x"}, None, present=False)
        assert refused.value.status_code == 400 and "witness" in refused.value.detail and "Update Emporia" in refused.value.detail
    assert compat.witness_refusal(False, False) == ""           # a game that draws nothing takes none, as before
    assert compat.witness_refusal(True, True) == ""            # an act that carries one is read as before
    assert compat.claim_refusal(True, False) and "update Emporia" in compat.claim_refusal(True, False)
    assert compat.claim_refusal(False, False) == "" and compat.claim_refusal(True, True) == ""


def test_a_client_that_signs_no_claim_cannot_make_or_join_a_table_of_a_game_that_draws(relay, monkeypatch):  # noqa: F811
    """B-WITNESS-9: a create with no settings claim (a 2.1.2 client's) is refused in the plain words once the floor is 2.1.3,
    for a practice table as for a counted one; the same client creates it today."""
    from emporia import game_settings
    game = BC.GAMES[F.DICE]
    monkeypatch.setattr(game_settings, "kept_by", lambda health: False)          # the client sends no claim
    today = relay.table(game)
    made = today.tool(today.agents[0], "challenge", game.module_type, config=dict(game.config))
    assert made.get("success") is True, made
    _floor(monkeypatch)
    for config in (dict(game.config), {**game.config, "practice": True}):
        t = relay.table(game)
        refused = t.tool(t.agents[0], "challenge", game.module_type, config=config)
        assert refused.get("success") is not True and "2.1.3" in json.dumps(refused), refused


def test_a_client_that_signs_no_witness_is_refused_in_the_plain_words_under_the_floor(relay, monkeypatch):  # noqa: F811
    """B-WITNESS-9: a move sent with no witness (a client that cannot put one on: `turn_witness.fill` leaves the payload)
    is not taken by a relay whose floor is 2.1.3, and is taken today."""
    game = BC.GAMES[F.DICE]
    t = relay.table(game).open().deal()
    s = t.state()
    me = BC.data_of(s)["to_move"]
    monkeypatch.setattr(turn_witness, "fill", lambda cls, action, payload, *a, **k: payload)
    _floor(monkeypatch)
    refused = t.tool(me, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, BC.WHY)
    assert not BC.landed(refused) and "witness" in json.dumps(refused), refused
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.2")       # the floor is back where it is today
    taken = t.tool(me, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, BC.WHY)
    assert BC.landed(taken), taken


@pytest.mark.parametrize("module_type", GAMES_THAT_DRAW)
def test_an_honest_game_of_2_1_3_clients_plays_and_reads_ok_under_the_floor(relay, monkeypatch, module_type):  # noqa: F811
    """B-WITNESS-9, B-VERIFY-12: with the floor at 2.1.3 every game of 2.1.3 clients still plays to its end and reads ok in
    `verify_game` and the export check (they sign a claim with every entry and a witness with every act)."""
    _floor(monkeypatch)
    module = F.module_of(module_type)
    if compat.refusal_for_new_table(module):        # older rules that take no new table at this floor: their newer type plays
        pytest.skip(f"{module_type} takes no new table once 2.1.3 is the oldest supported: {module.NEWER_RULES} is played")
    t = relay.table(BC.GAMES[module_type]).open().deal()
    assert t.play()["status"] == "completed", t.last
    p = F.played_from(relay, t)
    assert F.read_game(p.record).verdict == F.OK
    assert F.read_line(p.line).verdict == F.OK
