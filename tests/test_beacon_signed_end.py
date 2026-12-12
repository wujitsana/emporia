"""Beacon review 76062b91, findings 4, 5 and 11: the client plays on the seats the players signed, and no secret
leaves before a signed end.

Every test plays under the real round rules on the test beacon (`tests/beacon_chain.py`): the pure ones through a
game module as a relay holds it (`tests.test_beacon_served_values.Game`), the others through the agent's own tools
against this tree's relay, one of whose reads a test makes lie (`tests.test_beacon_contract.Relay`). What is asserted
of a secret is asserted of every request the client sent, not of its answer.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest

from emporia import mcp_server as ms
from emporia import beacon_game, rand_client, signed_end, turn_witness
from emporia.game_kit import leavers
from emporia.modules import bargain as BG
from emporia.modules import cv_auction as AU
from emporia.modules import liars_dice as LD
from emporia.modules import spillway as SP
from tests import beacon_chain as BC
from tests import test_beacon_served_values as SV
from tests.test_beacon_contract import AUCTION, BARGAIN, DICE, TESSERACT, Relay

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


@pytest.fixture(autouse=True)
def _rounds(beacon_chain):
    SV.set_rounds(beacon_chain)


@pytest.fixture
def relay(beacon_chain):
    return Relay(beacon_chain)


# ── 4 and 11: the seats a draw is taken over are the signed ones ─────────────────────────────────────────────


def _first_mover_changes(players: list[str], first: Any) -> list[str]:
    """A permutation of `players` whose first mover differs from the honest one (the attack must matter)."""
    honest = first(SV.SID, SV._sig(SV.D), players)
    for perm in itertools.permutations(players):
        if list(perm) != players and first(SV.SID, SV._sig(SV.D), list(perm)) != honest:
            return list(perm)
    raise AssertionError("no permutation changes the first mover under this beacon")


def _liars_first(scope: str, sig: str, seats: list[str]) -> str:
    return LD.turn_order(scope, bytes.fromhex(sig), seats)[0]


def _spillway_first(scope: str, sig: str, seats: list[str]) -> str:
    return SP.first(scope, bytes.fromhex(sig), seats)


def test_liars_dice_stops_on_a_served_seat_list_the_players_did_not_sign():
    """B-CLIENT-3 (review finding 4): the turn order is drawn over the seats, and the relay serves that list. A list
    permuted so the relay's chosen seat bids first, with an order and a mover consistent with it, is a STOP: the
    client builds the list from the commitments it pinned (their signed seats) and compares."""
    g = SV.Game(LD.LiarsDiceModule(), SV.PLAYERS3, {"players": 3})
    honest, _, _ = g.view(g.served(), "a")
    assert not SV.FLAGS & set(honest), honest
    perm = _first_mover_changes(SV.PLAYERS3, _liars_first)
    g.state.data["seats"] = perm                    # the relay's state and its served order agree with each other
    served = g.served()
    assert served["state"]["data"]["turn_order"][0] != honest["turn_order"][0], "the forgery moves the first bidder"
    view, _, _ = g.view(served, "a")
    assert "seats" in view["unsafe_draw"] and view["error"].startswith("STOP"), view
    assert rand_client.may_move(LD.LiarsDiceModule, "bid", lambda: view).startswith("STOP"), "no bid is signed on it"


def test_spillway_stops_on_a_served_seat_list_the_players_did_not_sign():
    """B-CLIENT-3 (review finding 11): Spillway deals its opening and first mover over the seats; the same pinned,
    signed seats are the only list a client plays on."""
    g = SV.Game(SP.SpillwayModule(), SV.PLAYERS2)
    honest, _, _ = g.view(g.served(), "a")
    assert not SV.FLAGS & set(honest), honest
    g.state.data["seats"] = _first_mover_changes(SV.PLAYERS2, _spillway_first)
    view, _, _ = g.view(g.served(), "a")
    assert "seats" in view["unsafe_draw"] and view["error"].startswith("STOP"), view
    assert rand_client.may_move(SP.SpillwayModule, "drop", lambda: view).startswith("STOP")


def test_a_seat_that_moves_between_two_looks_at_the_full_table_is_a_stop():
    """B-CLIENT-3: the seats are pinned with the commitments the first time the whole set is seen, and a later look that
    shows one moved is a STOP."""
    g = SV.Game(LD.LiarsDiceModule(), SV.PLAYERS3, {"players": 3})
    rec = g.rec("a")
    assert not SV.FLAGS & set(g.view(g.served(), "a", rec=rec)[0])
    later = g.served()
    for commits in (later["config"]["rand"]["commits"], later["state"]["data"]["rand"]["commits"]):
        commits["b"]["seat"], commits["c"]["seat"] = 2, 1
    view = g.view(later, "a", rec=rec)[0]
    assert "seat of" in view["unsafe_draw"], view


def _entry(who: str, action: str, **payload: Any) -> dict[str, Any]:
    return {"action": action, "sender": who, "payload": payload}


def _dice_table(**config: Any) -> tuple[Any, dict[str, Any], list[str]]:
    g = SV.Game(LD.LiarsDiceModule(), SV.PLAYERS3, {"players": 3, **config})
    data = g.state.data
    return g.mod, data, LD.turn_order(SV.SID, bytes.fromhex(data["rand"]["beacon_sig"]), data["seats"])


def test_the_record_check_fails_a_bid_or_call_out_of_turn_not_higher_or_past_the_cap():
    """B-REPLAY-3 (review finding 4): no verifier read the order of play, so a relay working with one player could
    log bids from the wrong seat. Each logged bid and the call must be the seat the beacon's order gives, beat the last
    bid, and respect `max_bids`; nothing follows a call."""
    mod, data, order = _dice_table(max_bids=2)
    honest = [_entry(order[0], "bid", quantity=1, face=2), _entry(order[1], "bid", quantity=1, face=3),
              _entry(order[2], "liar")]
    assert mod.turns_problem(data, honest) == ""
    out_of_turn = [_entry(order[1], "bid", quantity=1, face=2)]
    assert "out of turn" in mod.turns_problem(data, out_of_turn)
    assert "out of turn" in mod.stored_moves_problem(data, out_of_turn)[0], "the record check reads it"
    flat = [_entry(order[0], "bid", quantity=2, face=3), _entry(order[1], "bid", quantity=2, face=3)]
    assert "not a legal bid" in mod.turns_problem(data, flat)
    over = [*honest[:2], _entry(order[2], "bid", quantity=3, face=4)]
    assert "turn cap" in mod.turns_problem(data, over)
    assert "after the call" in mod.turns_problem(data, [*honest, _entry(order[0], "bid", quantity=3, face=4)])
    assert "no bid" in mod.turns_problem(data, [_entry(order[0], "liar")])


def test_a_seat_that_left_is_skipped_in_the_turn_order_of_the_log_from_its_signed_leave_on():
    """B-REPLAY-3: the order a verifier reads skips a seat only after its signed leave, as `_next_bidder` does."""
    mod, data, order = _dice_table()
    leave = {"action": leavers.LEAVE, "sender": leavers.LEAVE_SENDER, "payload": {"agent_id": order[1]}}
    played = [_entry(order[0], "bid", quantity=1, face=2), leave, _entry(order[2], "bid", quantity=1, face=3)]
    assert mod.turns_problem(data, played) == ""
    assert "out of turn" in mod.turns_problem(data, [_entry(order[0], "bid", quantity=1, face=2),
                                                     _entry(order[2], "bid", quantity=1, face=3)])


# ── 5: no secret leaves before a signed end ──────────────────────────────────────────────────────────────────


def test_each_game_names_its_end_by_signed_moves_and_not_by_the_state():
    """B-DRAW-6 (review finding 5), the rules of each game's end over moves whose signatures were checked."""
    mod, data, order = _dice_table()
    bids = [_entry(order[0], "bid", quantity=1, face=2)]
    assert "no call of liar" in mod.signed_end_problem(data, bids, SV.PLAYERS3)
    assert mod.signed_end_problem(data, [*bids, _entry(order[1], "liar")], SV.PLAYERS3) == ""

    bargain = BG.BargainModule()
    offer = _entry("a", "offer", keep={"silk": 2, "spice": 1, "amber": 0})
    pool = {"max_offers": 3}
    assert "no accept" in bargain.signed_end_problem(pool, [offer], ["a", "b"])
    assert "no accept" in bargain.signed_end_problem(pool, [_entry("b", "accept")], ["a", "b"]), "nothing to accept"
    assert bargain.signed_end_problem(pool, [offer, _entry("b", "accept")], ["a", "b"]) == ""
    assert "no accept" in bargain.signed_end_problem(pool, [offer, _entry("b", "decline")], ["a", "b"]), "offers are left"
    last = [offer, offer, offer, _entry("b", "decline")]
    assert bargain.signed_end_problem(pool, last, ["a", "b"]) == ""

    auction = AU.CommonValueAuctionModule()
    seats = ["a", "b", "c"]
    moves = [m for p in seats[:2] for m in (_entry(p, "commit", commitment="x"), _entry(p, "reveal", move=10, nonce="n"))]
    assert "bid of c" in auction.signed_end_problem({}, moves, seats), "a phase that closed on the clock for seat c"
    left = {"action": leavers.LEAVE, "sender": leavers.LEAVE_SENDER, "payload": {"agent_id": "c"}}
    assert auction.signed_end_problem({}, [*moves, left], seats) == ""
    secret_only = [_entry("c", "commit", commitment="x"), _entry("c", "reveal", s="s", nonce="n")]
    assert "bid of c" in auction.signed_end_problem({}, [*moves, *secret_only], seats), "a secret is no bid"


def _spy(relay: Relay) -> list[str]:
    """Everything the tools send, as text (the bodies and headers of every request)."""
    sent: list[str] = []
    post, get = relay.wire.post, relay.wire.get

    def spy_post(url, **kwargs):
        sent.append(json.dumps([str(url), kwargs], default=str))
        return post(url, **kwargs)

    def spy_get(url, **kwargs):
        sent.append(json.dumps([str(url), kwargs], default=str))
        return get(url, **kwargs)
    relay.wire.post, relay.wire.get = spy_post, spy_get
    return sent


def _secret_of(agent: str, sid: str) -> str:
    with ms._commitments(ms._rand_file(agent, sid)) as saved:
        return str(saved["s"])


def test_a_relay_that_serves_an_end_nobody_signed_gets_no_secret_and_an_honest_end_does(relay):
    """B-DRAW-6 (review finding 5): the relay serves `ended` for a game still being played; the tool refuses with a
    message that says what to do, and the kept secret is in no request the client sent. Once the call of liar is
    signed in the log, the same client reveals."""
    table = relay.table(BC.GAMES[DICE]).open().deal()
    table.play(until=lambda t: bool(BC.data_of(t.state()).get("bids")))
    me, sid = table.agents[0], table.sid
    s = _secret_of(me, sid)
    sent = _spy(relay)

    def fake_end(sess: dict[str, Any]) -> dict[str, Any]:
        d = sess["state"]["data"]
        d["ended"] = {"how": "liar", "by": table.agents[1], "bid": 1, "bidder": d["bids"][0]["by"]}
        return sess
    relay.wire.lie(me, fake_end)
    refused = table.tool(me, "submit_action", sid, "reveal", {}, BC.WHY)
    assert refused.get("success") is not True and "not revealed" in json.dumps(refused), refused
    assert "ask the relay's operator" in json.dumps(refused), "the message says what the agent can do"
    assert s not in "".join(sent), "the secret was in no request"
    relay.wire.lie(None)

    table.play(until=lambda t: bool(BC.data_of(t.state()).get("ended")))
    assert table.tool(me, "submit_action", sid, "reveal", {}, BC.WHY).get("success") is True, "an honest end"
    assert s in "".join(sent), "the secret goes out once the end is signed"
    log = relay.client.get(f"/sessions/{sid}/audit", headers={"x-emporia-agent-id": me}).json()["chain"]
    mine = next(e for e in log if e.get("action") == "reveal" and e.get("sender") == me)
    heads = [e.get("block_hash") for e in log]
    assert mine["payload"]["witness"]["prev"] == heads[heads.index(mine["block_hash"]) - 1], \
        "the reveal's witness names the entry just before it: the head it read, at or after the signed end"
    assert "answers" not in mine["payload"], "B-WITNESS-1: the one witness replaced the separate `answers` key"


def test_a_bargain_is_not_revealed_into_before_its_accept_is_signed(relay):
    """B-DRAW-6: Bargain's end is a signed accept (or the last offer declined)."""
    table = relay.table(BC.GAMES[BARGAIN]).open().deal()
    table.play(until=lambda t: bool(BC.data_of(t.state()).get("offers")))
    me, sid = table.agents[0], table.sid
    s = _secret_of(me, sid)
    sent = _spy(relay)

    def fake_end(sess: dict[str, Any]) -> dict[str, Any]:
        sess["state"]["data"]["ended"] = {"how": "accepted", "by": table.agents[1], "offer": 1}
        return sess
    relay.wire.lie(me, fake_end)
    refused = table.tool(me, "submit_action", sid, "reveal", {}, BC.WHY)
    assert "not revealed" in json.dumps(refused) and s not in "".join(sent), refused


def test_a_tesseract_secrets_phase_the_relays_clock_closed_gets_no_secret(relay):
    """B-DRAW-6 (review finding 5): a `phase_started_at` far in the past closes all five rounds on the clock, so every
    bridge-run seat would reveal its secret (and so its hidden target) before round 1. The client refuses a phase that
    closed on the clock for seats it never saw act, and sends nothing."""
    table = relay.table(BC.GAMES[TESSERACT]).open().deal()
    me, sid = table.agents[0], table.sid
    s = _secret_of(me, sid)
    sent = _spy(relay)

    def long_ago(sess: dict[str, Any]) -> dict[str, Any]:
        sess["state"]["data"]["phase_started_at"] = "2001-01-01T00:00:00+00:00"
        return sess
    relay.wire.lie(me, long_ago)
    checked = table.tool(me, "reveal_move", sid, BC.WHY)
    # refused (a phase it never saw run out), or no secrets phase at all (round 1 read as missed: nothing is due)
    refused = checked.get("success") is not True and "never saw that phase run out" in json.dumps(checked)
    assert refused or (checked.get("nothing_due") and checked.get("phase") != "secrets"), checked
    assert s not in "".join(sent), "no request carried the secret"
    plain = table.tool(me, "submit_action", sid, "reveal", {}, BC.WHY)
    assert "reveal_move" in json.dumps(plain) and s not in "".join(sent), "the generic move does not carry it either"


def test_an_honest_tesseract_table_still_reveals_after_five_signed_rounds(relay):
    """B-DRAW-6, N-1: an honest relay serves the same log and the same agent records as 2.1.2 does, so a table whose
    seats all acted still reveals."""
    table = relay.table(BC.GAMES[TESSERACT]).open().deal()
    done = table.play()
    assert done.get("status") == "completed", table.last
    assert len(BC.data_of(done)["rand"]["reveals"]) == len(table.agents)


def test_the_secret_is_asked_of_no_game_without_one():
    """B-DRAW-6: only a reveal that carries no move of its own is the secret's."""
    assert signed_end.wants_end(LD.LiarsDiceModule, "reveal", {}) is True
    assert signed_end.wants_end(LD.LiarsDiceModule, "reveal", {"move": 10}) is False
    assert signed_end.wants_end(LD.LiarsDiceModule, "bid", {}) is False
    assert signed_end.wants_end(None, "reveal", {}) is False


def _chain(*actions: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """A log as the relay serves it: a genesis block, then one entry per `(action, payload)` with its own block hash."""
    log: list[dict[str, Any]] = [{"genesis": True, "block_hash": "GENESIS"}]
    for i, (action, payload) in enumerate(actions):
        log.append({"action": action, "sender": f"p{i % 2}", "payload": payload, "block_hash": f"{i + 1:064x}"})
    return log


def test_a_reveal_whose_witness_names_a_block_before_the_end_fails():
    """B-DRAW-8, B-WITNESS-2 (6a, review finding 5): a secret reveal carries the witness of the head its client read when it found
    the end signed, and `prev` is strict: the entry just before the reveal. One that names a block from before the end
    (made before the end, logged after it), a block that is not in the log, or its own block fails; a reveal with no
    witness (a client from before 2.1.3) reads unverified; one that names the entry before it is ok."""
    block = lambda n: f"{n:064x}"      # the block hash `_chain` gives entry n
    secret = {"s": "aa" * 32, "nonce": "bb" * 32}
    ended = [("bid", {}), ("liar", {})]                       # blocks 1 and 2: the end is block 2

    start = turn_witness.start_hash("s", "x", "y")

    def read_start(reveal_payload):
        chain = _chain(*ended, ("reveal", reveal_payload))
        chain[1]["payload"] = {"witness": {"prev": start, "seen": 5}}
        chain[2]["payload"] = {"witness": {"prev": block(1), "seen": 5}}
        return turn_witness.read(chain, ["", "p0", "p1", "p0"], start, {})
    assert read_start({**secret, "witness": {"prev": block(2), "seen": 5}})[0] == beacon_game.OK
    early = read_start({**secret, "witness": {"prev": block(1), "seen": 5}})
    assert early[0] == beacon_game.FAIL and "just before" in early[1]
    assert read_start({**secret, "witness": {"prev": block(99), "seen": 5}})[0] == beacon_game.FAIL
    assert read_start({**secret, "witness": {"prev": block(3), "seen": 5}})[0] == beacon_game.FAIL, "its own block"
    absent = read_start(secret)
    assert absent[0] == beacon_game.UNCHECKED and "before 2.1.3" in absent[1]


def test_the_witness_is_put_on_a_reveal_only_for_a_relay_that_says_it_takes_one():
    """B-DRAW-8, B-WITNESS-1, N-1: a 2.1.2 relay refuses a reveal with a key beyond `s` and `nonce`, so the client names the head
    only when /health says `witness` (a 2.1.3 relay does): the one flag."""
    log = _chain(("bid", {}), ("liar", {}))
    assert signed_end.witness_head(lambda path: {"witness": True}, log) == f"{2:064x}"
    assert signed_end.witness_head(lambda path: {"attempt_keys": True}, log) == ""
    assert signed_end.witness_head(lambda path: {"reveal_answers": True}, log) == "", "the old flags mean nothing"
    assert signed_end.witness_head(lambda path: (_ for _ in ()).throw(ValueError(path)), log) == ""
    assert signed_end.witness_head(lambda path: {"witness": True}, None) == ""


def test_a_bid_is_not_opened_before_every_seat_has_a_signed_commit(relay):
    """B-DRAW-6: a relay that serves the auction's reveal phase before the last seat committed gets no bid in any
    request: the client opens a sealed bid only when every seat still in the game has a signed commit in the log."""
    table = relay.table(BC.GAMES[AUCTION]).open().deal()
    me, sid = table.agents[0], table.sid
    assert table.tool(me, "commit_move", sid, 10, BC.WHY).get("success") is True
    with ms._commitments(ms._commitments_file(me, sid)) as saved:
        nonce = next(v["nonce"] for v in saved.values() if isinstance(v, dict) and v.get("move") == 10)
    sent = _spy(relay)

    def fake_reveal_phase(sess: dict[str, Any]) -> dict[str, Any]:
        sess["state"]["data"].update(phase="reveal", pending=[me])
        return sess
    relay.wire.lie(me, fake_reveal_phase)
    refused = table.tool(me, "reveal_move", sid, BC.WHY)
    assert "bid not opened" in json.dumps(refused), refused
    assert nonce not in "".join(sent), "no request carried the bid or its nonce"
