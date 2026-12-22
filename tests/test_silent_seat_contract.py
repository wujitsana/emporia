"""One seat goes silent, is late or keeps its secret: every game that draws from the beacon still ends by its rules.

Played the way real seats play (`tests/silent_seat.py`): each seat reads its table every three seconds through its
own tools, the relay's deadline sweep runs every 300 seconds, and the clock is never moved to a deadline. Tests that
jump the clock and sweep right after hid two bugs of this kind (Tesseract, then Spillway v2).

The first part is the contract over every game of `tests/beacon_chain.py` `GAMES`. The second is Spillway v2, seen
on a real relay: the seat to move went silent after a drop, the other seat's own client refused its reveal until the
window closed ("nothing shows it is over") and the game ended `unrevealed`, a draw the silent seat could force
from a lost position. The relay keeps the round the last drop named in memory only, until the next act stores it, so
the state it serves never reads as timed out by itself; the client now decides from the signed drops, the limit it
signed, its own beacon clock and the round it read itself (B-DRAW-6).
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


@pytest.mark.parametrize("acts", [0, 1])
@pytest.mark.parametrize("module_type", sorted(SS.MOVES))
def test_a_seat_that_stops_costs_no_other_seat_the_game(relay, module_type, acts):  # noqa: F811
    """The last seat makes `acts` moves and then nothing more: no read, no move, no reveal. The table ends by its
    rules, the seat that stopped does not win, and no seat that played is counted as silent, late or refusing."""
    t = SS.table(relay, module_type)
    *honest, quiet = t.agents
    play = SS.Polling(relay, t)
    play.silent = lambda p, d: p == quiet and play.acts[quiet] >= acts
    SS.unharmed(play.run(), honest, quiet)


@pytest.mark.parametrize("module_type", sorted(g for g, row in SS.MOVES.items() if row.secret))
def test_a_seat_that_keeps_its_secret_costs_no_other_seat_the_game(relay, module_type):  # noqa: F811
    """The last seat plays every move and never reveals its secret. The others reveal theirs and the table ends by
    its rules once the reveal window has passed."""
    t = SS.table(relay, module_type)
    *honest, quiet = t.agents
    raw = SS.Polling(relay, t, keeps=(quiet,)).run()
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


@pytest.mark.parametrize("drops", [1, 2, 3, 7])
def test_a_spillway_seat_whose_opponent_stops_moving_reveals_and_wins(relay, drops):  # noqa: F811
    """The seat to move after `drops` drops never moves again (after the first drop of the game, after its own first
    drop, in the middle, on what can be the last drop). The other seat's reveal is sent within three reads of the signed
    deadline and the client's margin, whenever the relay next sweeps, and the relay takes it; when the window has
    passed the silent seat forfeits and the seat that played wins."""
    t = SS.table(relay, SPILLWAY_V2)
    play = SS.Polling(relay, t, _stops_after(drops))
    raw = play.run(until=lambda d: bool(d.get("ended")) or (len(_moves(d)) >= drops and bool(d.get("to_move"))))
    d = BC.data_of(raw)
    if d.get("ended") or BC.over(raw):          # the play ended before that drop: nobody went silent
        SS.unharmed(play.run(), t.agents, "")
        return
    quiet = d["to_move"]
    honest = next(p for p in t.agents if p != quiet)
    due = int(_moves(d)[-1]["round"]) + K
    by = rand.round_time(due + clock_rounds.CLIENT_MARGIN_ROUNDS) + 3 * SS.POLL_S
    raw = play.run(until=lambda d: honest in _reveals(d), max_s=by - play.started)
    assert honest in _reveals(BC.data_of(raw)), f"the seat that played could not reveal: {t.last}"
    assert rand.round_time(due) <= t.chain.true(), "not before the signed deadline"
    out = SS.unharmed(play.run(), [honest], quiet)
    assert out.get("winner") == honest and out.get("termination") == "forfeit" and out.get("refused_by") == [quiet], out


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
