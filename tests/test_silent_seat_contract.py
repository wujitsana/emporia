"""One seat goes silent, is late or keeps its secret: every game that draws from the beacon still ends by its rules.

Played the way real seats play (`tests/silent_seat.py`): each seat reads its table every three seconds through its
own tools (every 30 once each reading seat's reveal is in and only the relay's window and sweep remain), the relay's
deadline sweep runs every 300 seconds, and the clock is never moved to a deadline. Tests that
jump the clock and sweep right after hid two bugs of this kind (Tesseract, then Spillway v2).

The first part is the contract over every game of `tests/beacon_chain.py` `GAMES`. The second is Spillway v2, seen
on a real relay: the seat to move went silent after a drop, the other seat's own client refused its reveal until the
window closed ("nothing shows it is over") and the game ended `unrevealed`, a draw the silent seat could force
from a lost position. The relay keeps the round the last drop named in memory only, until the next act stores it, so
the state it serves never reads as timed out by itself; the client now decides from the signed drops, the limit it
signed, its own beacon clock and the round it read itself (B-DRAW-6).

Which client a test drives: the seats read and move through the MCP tools (`emporia.mcp_server`) unless the test's
`client` is "sdk" (`EmporiaAgent`: `get_session`, `submit_action`, `commit_move`, `reveal_move`, `tesseract_push`,
`tesseract_open`); the bridge test calls the bridge's own step (`mcp_tools.sessions._reveal_secret`).
"""

from __future__ import annotations

from typing import Any

import pytest

from emporia import clock_rounds, rand
from tests import beacon_chain as BC
from tests import silent_seat as SS
from tests import test_beacon_signed_end as SE
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

SPILLWAY_V2 = "emporia:spillway:v2"
K = clock_rounds.k_rounds(SS.LIMIT_S)           # the rounds of one move limit


# ── the contract: every game, one seat that stops ───────────────────────────────────────────────────────────────


def test_every_game_that_draws_has_a_silent_seat_row():
    """A game cannot be added to the driver's games (`GAMES`: exactly the games that draw, `test_beacon_contract`)
    without saying how a seat of it plays on when another stops."""
    assert set(SS.MOVES) == set(BC.GAMES)


SECRET_GAMES = sorted(g for g, row in SS.MOVES.items() if row.secret)
#: (game, the client the seats read and move through, the moves the last seat makes before it stops): every game with a
#: seat that never moves and one that stops after its first move. A game that ends with a reveal runs the first through
#: the MCP tools and the second through the SDK (both clients make one plan, `rand_moves`; the same stop through both
#: bought a second run of the slowest tables and no other path); a game with no reveal has only the tools' path to show.
STOPS = [(g, "mcp", 0) for g in sorted(SS.MOVES)] + \
        [(g, "sdk" if g in SECRET_GAMES else "mcp", 1) for g in sorted(SS.MOVES)]


@pytest.mark.parametrize(("module_type", "client", "acts"), STOPS)
def test_a_seat_that_stops_costs_no_other_seat_the_game(relay, module_type, client, acts):  # noqa: F811
    """The last seat makes `acts` moves and then nothing more: no read, no move, no reveal. The table ends by its
    rules, the seat that stopped does not win, and no seat that played is counted as silent, late or refusing."""
    t = SS.table(relay, module_type)
    *honest, quiet = t.agents
    play = SS.Polling(relay, t, client=client)
    play.silent = lambda p, d: p == quiet and play.acts[quiet] >= acts
    try:
        SS.unharmed(play.run(), honest, quiet)
    finally:
        play.close()


@pytest.mark.parametrize("client", ["mcp", "sdk"])
@pytest.mark.parametrize("module_type", SECRET_GAMES)
def test_a_seat_that_keeps_its_secret_costs_no_other_seat_the_game(relay, module_type, client):  # noqa: F811
    """The last seat plays every move and never reveals its secret. The others reveal theirs and the table ends by
    its rules once the reveal window has passed."""
    t = SS.table(relay, module_type)
    *honest, quiet = t.agents
    play = SS.Polling(relay, t, keeps=(quiet,), client=client)
    try:
        raw = play.run()
    finally:
        play.close()
    SS.unharmed(raw, honest, quiet)
    reveals = (BC.data_of(raw).get("rand") or {}).get("reveals") or {}
    assert set(honest) <= set(reveals) and quiet not in reveals, sorted(reveals)


# ── Spillway v2: the seat to move goes silent ───────────────────────────────────────────────────────────────


def _moves(d: dict[str, Any]) -> list[dict[str, Any]]:
    return d.get("moves") or []


def _stops_after(drops: int):
    """The seat that is to move once `drops` drops are on the board is silent from then on."""
    return lambda p, d: not d.get("ended") and len(_moves(d)) >= drops and d.get("to_move") == p


def _reveals(d: dict[str, Any]) -> dict[str, Any]:
    return (d.get("rand") or {}).get("reveals") or {}


def _silent_mover(relay, drops: int, client: str = "mcp"):  # noqa: F811
    """A Spillway v2 table played until `drops` drops are on the board, the seat then to move silent from there on:
    `(play, the silent seat, the seat that played, the time its reveal is due by)`, or None when the play ended first.
    The reveal is due within three reads of the signed deadline and the client's margin."""
    t = SS.table(relay, SPILLWAY_V2)
    play = SS.Polling(relay, t, _stops_after(drops), client=client)
    raw = play.run(until=lambda d: bool(d.get("ended")) or (len(_moves(d)) >= drops and bool(d.get("to_move"))))
    d = BC.data_of(raw)
    if d.get("ended") or BC.over(raw):          # the play ended before that drop: nobody went silent
        return play, None
    quiet = d["to_move"]
    due = int(_moves(d)[-1]["round"]) + K
    by = rand.round_time(due + clock_rounds.CLIENT_MARGIN_ROUNDS) + 3 * SS.POLL_S
    return play, (quiet, next(p for p in t.agents if p != quiet), due, by)


def _reveals_and_wins(play: SS.Polling, quiet: str, honest: str, due: int, by: float) -> None:
    t = play.t
    raw = play.run(until=lambda d: honest in _reveals(d), max_s=by - play.started)
    assert honest in _reveals(BC.data_of(raw)), f"the seat that played could not reveal: {t.last}"
    assert rand.round_time(due) <= t.chain.true(), "not before the signed deadline"
    out = SS.unharmed(play.run(), [honest], quiet)
    assert out.get("winner") == honest and out.get("termination") == "forfeit" and out.get("refused_by") == [quiet], out


@pytest.mark.parametrize(("client", "drops"), [("mcp", 1), ("mcp", 2), ("mcp", 3), ("mcp", 7), ("sdk", 1), ("sdk", 2)])
def test_a_spillway_seat_whose_opponent_stops_moving_reveals_and_wins(relay, client, drops):  # noqa: F811
    """The seat to move after `drops` drops never moves again (after the first drop of the game, after its own first
    drop, in the middle, on what can be the last drop). The other seat reads the table and asks for its reveal every
    three seconds, through the MCP tools or through the SDK (`get_session`, then `submit_action(sid, "reveal", {})`,
    which is all an SDK seat does: its plan reads and checks the round the last drop named before the end is asked).
    The reveal is sent within three reads of the signed deadline and the client's margin, whenever the relay next
    sweeps, and the relay takes it; when the window has passed the silent seat forfeits and the seat that played wins."""
    play, found = _silent_mover(relay, drops, client)
    try:
        if found is None:
            SS.unharmed(play.run(), play.t.agents, "")
        else:
            _reveals_and_wins(play, *found)
    finally:
        play.close()


def test_an_sdk_seat_that_joins_the_wait_only_to_reveal_reads_the_round_itself(relay):  # noqa: F811
    """Seen live: the play is made with the tools, then the seat that dropped last is an SDK client that never looked
    at a private view: it calls `get_session` and `submit_action(sid, "reveal", {})` every three seconds. The round
    the last drop named is read and checked by the reveal's own plan (`rand_moves.move_plan`), so the reveal goes."""
    play, found = _silent_mover(relay, 1)
    assert found is not None
    play.use("sdk")
    try:
        _reveals_and_wins(play, *found)
    finally:
        play.close()


def test_a_relay_that_never_shows_the_gate_as_drawn_cannot_keep_the_reveal_back(relay):  # noqa: F811
    """The relay serves the seat that played `gate_ready: false` for good (the round the last drop named "not read
    yet"). The seat's client reads that round itself once its own clock says it is published, checks it, and reveals
    on time all the same."""
    play, found = _silent_mover(relay, 1)
    assert found is not None
    quiet, honest, due, by = found

    def hide(sess: dict[str, Any]) -> dict[str, Any]:
        d = (sess.get("state") or {}).get("data") or {}
        if "gate_ready" in d:
            d["gate_ready"], d["open"] = False, []
        return sess
    relay.wire.lie(honest, hide)
    try:
        _reveals_and_wins(play, quiet, honest, due, by)
    finally:
        relay.wire.lie(None)
        play.close()


def test_a_spillway_first_mover_that_never_drops_loses_on_time_and_no_secret_is_owed(relay):  # noqa: F811
    """Silent from the very first turn: no gate was stated, so nothing waits on a reveal. The relay ends the game on
    the clock at its sweep, the other seat wins, and no secret left either machine."""
    t = SS.table(relay, SPILLWAY_V2)
    secrets = {p: SE._secret_of(p, t.sid) for p in t.agents}
    sent = SE._spy(relay)
    raw = SS.Polling(relay, t, _stops_after(0)).run()
    out = raw.get("outcome") or {}
    quiet = next(p for p in t.agents if p != out.get("winner"))
    SS.unharmed(raw, [p for p in t.agents if p != quiet], quiet)
    assert out.get("termination") == "timeout" and not _moves(BC.data_of(raw)) and not _reveals(BC.data_of(raw)), out
    assert not any(s in text for s in secrets.values() for text in sent), "no secret is in any request"


def test_the_bridge_reveals_for_a_spillway_seat_that_reads_nothing_after_its_drop(relay):  # noqa: F811
    """The seat that dropped last reads nothing more (its model is not woken: nothing lands). The relay's sweep finds
    the move clock out and sends the "reveal now" notice; the bridge's step for it (`_reveal_secret`) sends the
    secret with no model turn, though the state the relay serves still lacks the round the last drop named."""
    t = SS.table(relay, SPILLWAY_V2)
    play = SS.Polling(relay, t, _stops_after(1))
    raw = play.run(until=lambda d: len(_moves(d)) >= 1)
    d = BC.data_of(raw)
    quiet = d["to_move"]
    honest = next(p for p in t.agents if p != quiet)
    play.silent = lambda p, d: True                 # nobody reads: only the clock and the relay's sweep move
    out_at = rand.round_time(int(_moves(d)[-1]["round"]) + K + clock_rounds.CLIENT_MARGIN_ROUNDS) + SS.POLL_S
    play.run(until=lambda d: play.swept >= out_at)  # the first sweep after the move clock ran out: it sends the notice
    assert play.swept >= out_at and not _reveals(BC.data_of(play.raw()))
    assert t.tool(honest, "_reveal_secret", honest, t.sid) == "sent", t.last
    assert list(_reveals(BC.data_of(play.raw()))) == [honest]
    play.silent = _stops_after(1)
    out = SS.unharmed(play.run(), [honest], quiet)
    assert out.get("winner") == honest and out.get("refused_by") == [quiet], out


def test_while_a_drand_round_is_late_no_secret_leaves_and_no_seat_is_shut_out(relay):  # noqa: F811
    """drand is late with the round the first drop named, for longer than the move limit: the seat to move cannot draw
    its gate. Both seats ask for their reveal at every read and their own tools refuse (this machine has not read that
    round), so the waiting seat's secret is in no request: a reveal the relay would refuse, after which the seat sends
    no drop. When the round comes the table goes on by its rules (the play, or the move clock) and both seats reveal."""
    t = SS.table(relay, SPILLWAY_V2)
    play = SS.Polling(relay, t)
    raw = play.run(until=lambda d: len(_moves(d)) >= 1)
    d = BC.data_of(raw)
    named = int(_moves(d)[-1]["round"])
    waiting = next(p for p in t.agents if p != d["to_move"])
    secret = SE._secret_of(waiting, t.sid)
    sent = SE._spy(relay)
    t.chain.withhold(named)
    late_until = rand.round_time(named + K + clock_rounds.CLIENT_MARGIN_ROUNDS) + 10 * SS.POLL_S
    raw = play.run(until=lambda d: t.chain.true() >= late_until, max_s=late_until - play.started + SS.POLL_S)
    assert len(_moves(BC.data_of(raw))) == 1 and not _reveals(BC.data_of(raw))
    assert not any(secret in text for text in sent), "the secret left this machine while drand was late"
    assert "has not read drand round" in str(t.last), t.last
    t.chain.release()
    raw = play.run()
    assert raw.get("status") == "completed", raw.get("status")
    out = raw.get("outcome") or {}
    assert out.get("termination") != "unrevealed" and not out.get("refused_by"), out
    assert set(_reveals(BC.data_of(raw))) == set(t.agents), "both seats could still act, and both revealed"
