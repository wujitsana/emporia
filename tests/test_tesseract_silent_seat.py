"""A Tesseract table with a seat that is silent, late or away still ends by its rules, and the secret still waits for
the signed end (B-DRAW-6).

Seen on a real relay: a v2 table of three where one seat never acted. After round 5 the two honest clients refused
their own reveal ("this client never saw that phase run out") until the window closed, and the table ended
`unrevealed`, a draw for everyone. The check asked that a client first see a phase no more than one move limit before
its deadline; a v2 client sees every phase long before that (round 1 before the table's own drand round, each later
round as soon as the one before is opened).

The tables here are played by the agents' own tools (`commit_move`, `reveal_move`: `tesseract_client.Table`) against
this tree's relay on the test beacon, under the real round rules. The clock moves only when no seat that plays can
act: to the drand round the board waits on, or past the deadline of a phase that waits only on a seat that is silent
by the test's script. The last part is the red team: a relay that lies about the round, the limit or the seats gets no
secret, and the silent seat cannot seal or open once the others have revealed.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from typing import Any

import pytest

from emporia import rand, rand_game
from emporia.module_sdk import SessionState
from emporia.modules import tesseract as T
from tests import beacon_chain as BC
from tests import test_beacon_signed_end as SE
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

V1, V2 = T.GAME_ID, T.GAME_ID_V2
KIND = {"seal": "seal", "open": "open", "secrets": "reveal"}
Skip = Callable[[str, str, int], bool]          # (seat, "seal" | "open" | "reveal", round of play) -> it does not act


def _table(rl, game: str = V2, **config: Any) -> BC.Table:
    """A table of three, full, every seat having read it (the confirmation), its own drand round not yet published."""
    return rl.table(dataclasses.replace(BC.GAMES[game], config={"players": 3, **config})).open()


def _board(t: BC.Table) -> tuple[dict[str, Any], dict[str, Any]]:
    s = t.state()
    return s, (BC.data_of(s).get("board") or {})


def _act(t: BC.Table, board: dict[str, Any], skip: Skip) -> bool:
    """One seal, open or reveal by a seat the table waits on and the script lets act; False when none could be made."""
    phase, e, waited = board.get("phase"), int(board.get("epoch") or 0), board.get("pending") or []
    for p in t.agents:
        if p not in waited or phase not in KIND or skip(p, KIND[phase], e):
            continue
        if phase == "seal":
            if not board.get("ready"):
                continue
            got = t.tool(p, "commit_move", t.sid, {"push": {}}, BC.WHY)
            if "sealed" in got:
                return True
        else:
            got = t.tool(p, "reveal_move", t.sid, BC.WHY)
            if "opened" in got or "revealed" in got:
                return True
        t.last = {"agent": p, "phase": phase, "round": e, "answer": got}
    return False


def _move_clock(t: BC.Table, board: dict[str, Any], skip: Skip) -> None:
    """Nothing could be done: to the round the board waits on; past the deadline of a phase that waits only on seats
    the script keeps silent; else one drand period (the relay has a published round to read)."""
    period = t.chain.rand.PERIOD_S
    need, phase, e = board.get("need_round"), board.get("phase"), int(board.get("epoch") or 0)
    waited = board.get("pending") or []
    if isinstance(need, int):
        if t.chain.published(need):
            t.chain.advance(period)
        else:
            t.chain.to_round(need, after=period + 1.0)
    elif phase in KIND and waited and all(skip(p, KIND[phase], e) for p in waited):
        t.chain.advance(max(0.0, T._ts(board["by"]) - t.chain.true()) + 1.0)
    else:
        t.chain.advance(period)
    t.sweep()


def _play(t: BC.Table, skip: Skip = lambda p, kind, e: False, *, until: Callable[[dict[str, Any]], bool] | None = None,
          away: Callable[[int], set[str]] = lambda e: set()) -> dict[str, Any]:
    """Play on to the end (or until `until(state data)`). `away(round)`: the seats that are offline in that round of
    play: they are told of no move and read nothing (the script also keeps them from acting)."""
    told = BC.Table.notice
    now = {"e": 0}

    def notice(mover: str) -> None:
        every = t.agents
        t.agents = [a for a in every if a not in away(now["e"])]
        try:
            told(t, mover)
        finally:
            t.agents = every
    t.notice = notice
    stuck = 0
    for _ in range(600):
        s, board = _board(t)
        if BC.over(s) or (until is not None and until(BC.data_of(s))):
            return s
        now["e"] = int(board.get("epoch") or 0)
        if _act(t, board, skip):
            stuck = 0
            continue
        stuck += 1
        assert stuck < 40, f"a seat that plays cannot act: {t.last}"
        _move_clock(t, board, skip)
    raise AssertionError(f"not over after 600 steps: {t.last}")


def _ended(rl, t: BC.Table, honest: list[str], module: Any = None) -> dict[str, Any]:
    """The finished table as the relay keeps it: completed, with every honest seat's secret revealed and counted."""
    raw = rl.raw(t.sid, t.agents[0])
    assert raw.get("status") == "completed", t.last
    reveals = BC.data_of(raw)["rand"]["reveals"]
    assert set(honest) <= set(reveals), f"the honest seats did not all reveal: {sorted(reveals)}; last answer: {t.last}"
    over, out = (module or T.TesseractModuleV2()).is_terminal(SessionState.from_dict(raw["state"]))
    assert over and out.get("termination") != "unrevealed", out
    assert not set(honest) & set(out.get("unrevealed") or []), out
    return raw


def _misses(raw: dict[str, Any]) -> list[tuple[list[str], list[str]]]:
    """Per round of play: who sealed nothing, and who sealed and did not open."""
    return [(sorted(ep["silent"]), sorted(ep["late"])) for ep in T.flow(rand_game.session_data(raw), T.INF)["epochs"]]


# ── the table that ended `unrevealed` on the relay, and its kin ──────────────────────────────────────────────


@pytest.mark.parametrize("limit", [600, 30])
def test_a_seat_that_never_acts_costs_nobody_else_the_game(relay, limit):  # noqa: F811
    """B-DRAW-6, games.md ("Not sealing in time: an empty push, the game goes on"): one seat of three never seals, opens
    or reveals (30 s phases as on the relay, and the default). Every seat first read round 1's seal phase more than a
    move limit before its deadline, and each later phase as soon as the round before was opened. The two that play
    reveal after round 5, their bridges would have done it for them (`auto_check`), and the table ends by its rules."""
    t = _table(relay, move_time_limit_s=limit, reveal_window_s=60)
    d_seal = T.round_deadlines(t.round(), limit)[0]
    assert rand.round_time(d_seal) - t.chain.true() > limit, "round 1's seal phase is first seen long before it begins"
    t.deal()
    *honest, quiet = t.agents
    skip = lambda p, kind, e: p == quiet
    _play(t, skip, until=lambda d: (d.get("board") or {}).get("phase") == "secrets")
    for p in honest:
        check = t.tool(p, "_tesseract_call", "auto_check", t.sid)
        assert check.get("go") is True and check.get("kind") == "reveal", check
    _play(t, skip)
    raw = _ended(relay, t, honest)
    assert _misses(raw) == [([quiet], [])] * T.EPOCHS
    assert quiet not in BC.data_of(raw)["rand"]["reveals"]


@pytest.mark.parametrize("silent_in", [1, 3, 5])
def test_a_seat_silent_in_one_round_plays_on_and_everyone_reveals(relay, silent_in):  # noqa: F811
    """B-DRAW-6: a seat seals nothing in the first, a middle or the last round and plays the others. That round closes on
    its seal deadline, a drand round the signed data fixes; all three reveal."""
    t = _table(relay).deal()
    quiet = t.agents[-1]
    _play(t, lambda p, kind, e: p == quiet and e == silent_in)
    raw = _ended(relay, t, t.agents)
    assert _misses(raw) == [([quiet] if e == silent_in else [], []) for e in range(1, T.EPOCHS + 1)]


@pytest.mark.parametrize("round_no", [1, 5])
def test_a_seat_that_seals_and_never_opens_is_out_and_the_others_reveal(relay, round_no):  # noqa: F811
    """B-DRAW-6, games.md ("Sealing and not opening: you are out"): the open phase closes on its deadline round, the seat
    is out from then on and owes no secret, and the two that played reveal."""
    t = _table(relay).deal()
    *honest, late = t.agents
    _play(t, lambda p, kind, e: p == late and kind == "open" and e == round_no)
    raw = _ended(relay, t, honest)
    assert _misses(raw) == [([], [late] if e == round_no else []) for e in range(1, round_no + 1)] + \
        [([], [])] * (T.EPOCHS - round_no)


def test_a_seat_that_was_offline_for_two_rounds_reveals_and_so_do_the_others(relay):  # noqa: F811
    """B-DRAW-6: a seat reads nothing and sends nothing through rounds 2 and 3 (its machine was off), then plays rounds 4
    and 5. It never saw those phases at all, and the other two saw them close on its silence: all three reveal, because
    the deadlines it missed are drand rounds that have passed, whoever was looking."""
    t = _table(relay).deal()
    gone = t.agents[1]
    off = (2, 3)
    _play(t, lambda p, kind, e: p == gone and e in off, away=lambda e: {gone} if e in off else set())
    raw = _ended(relay, t, t.agents)
    assert _misses(raw) == [([gone] if e in off else [], []) for e in range(1, T.EPOCHS + 1)]


def test_a_v1_table_with_a_silent_seat_still_gets_the_secrets_of_the_seats_that_watched(relay):  # noqa: F811
    """B-DRAW-6, v1 (the relay's clock): a phase a client saw open and then saw run out on its own clock is taken,
    however long before its deadline the client first saw it."""
    t = _table(relay, V1).deal()
    *honest, quiet = t.agents
    _play(t, lambda p, kind, e: p == quiet)
    _ended(relay, t, honest, T.TesseractModule())


# ── the red team ─────────────────────────────────────────────────────────────────────────────────────────────


def _data(seats: list[str], r0: int, limit: int, done: int, who: tuple[str, ...]) -> dict[str, Any]:
    """A v2 table's stored data in which `who` sealed and opened rounds 1 to `done`."""
    at = "2026-01-01T00:00:00+00:00"
    acts = {str(e): dict.fromkeys(who, 0) for e in range(1, done + 1)}
    return {"game": V2, "seats": list(seats), "move_time_limit_s": limit, "reveal_window_s": 600,
            "rand": {"round": r0, "reveals": {}},
            "seals": {e: {p: {"commitment": "x", "at": at} for p in by} for e, by in acts.items()},
            "opens": {e: {p: {"move": {"push": {}}, "nonce": "n", "at": at} for p in by} for e, by in acts.items()}}


def test_the_rounds_are_read_from_the_signed_seats_round_and_limit_never_from_the_served_ones(monkeypatch):
    """B-DRAW-6: two seats of three have sealed and opened all five rounds, the third none, and the last seal deadline
    has not passed. A relay that serves the table without the silent seat, with an earlier round, or with a shorter
    limit shows a secrets phase; read over what the players signed (`signed_flow`) round 5 is still open for the
    silent seat, until its deadline round and not a second before. With no signed limit the served one is read, and the
    caller is told so."""
    monkeypatch.setattr(T, "_ref", lambda data, now: now)       # the clock handed in, with no beacon proof laid over it
    seats, r0, limit = ["a", "b", "c"], 1_000_000, 600
    commits = {p: {"beacon_round": r0 - i} for i, p in enumerate(seats)}
    signed = {"players": 3, "move_time_limit_s": limit}
    d_seal = last = r0
    for _ in range(T.EPOCHS):
        d_seal, _d_open, last = T.round_deadlines(last, limit)
    before, at = rand.round_time(d_seal) - 0.5, rand.round_time(d_seal)
    honest = _data(seats, r0, limit, T.EPOCHS, ("a", "b"))
    lies = {"the seats": {**honest, "seats": ["a", "b"]},
            "the round": {**honest, "rand": {"round": r0 - 100_000, "reveals": {}}},
            "the limit": {**honest, "move_time_limit_s": 30}}
    for what, served in lies.items():
        assert T.flow(served, before)["phase"] == "secrets", f"the lie about {what} shows the secrets phase"
        fl, limit_signed = T.signed_flow(served, seats, commits, signed, before)
        assert (fl["phase"], fl["epoch"], fl["pending"], fl["deadline_round"]) == ("seal", 5, ["c"], d_seal), what
        assert limit_signed
    fl, _ = T.signed_flow(honest, seats, commits, signed, at)
    assert fl["phase"] == "secrets" and [ep["silent"] for ep in fl["epochs"]] == [["c"]] * T.EPOCHS
    assert T.signed_flow(honest, seats, commits, {"players": 3}, at)[0]["phase"] == "secrets", "the default limit is signed too"
    for unsigned in (None, {"move_time_limit_s": 5}, {"move_time_limit_s": True}, {"move_time_limit_s": "600"}):
        fl, limit_signed = T.signed_flow(honest, seats, commits, unsigned, at)
        assert not limit_signed and fl["phase"] == "secrets", unsigned


@pytest.mark.parametrize("lie", ["round", "limit"])
def test_a_relay_that_closes_every_phase_early_gets_no_secret(relay, lie):  # noqa: F811
    """B-DRAW-6: in round 1 the relay serves one seat an earlier drand round for the table, or a 30 s limit where 600 s
    were signed, so that every phase reads as run out and the secrets phase as open. The client reads the rounds over
    the commitments it pinned and the settings it signed: round 1 is still open, and its secret is in no request."""
    t = _table(relay).deal()
    me, sid = t.agents[0], t.sid
    s = SE._secret_of(me, sid)
    if lie == "limit":          # 5 rounds of two 30 s phases and a draw lead have passed, the signed first phase has not
        t.chain.to_round(t.round() + T.EPOCHS * (2 * 10 + T.V2_DRAW_LEAD_ROUNDS) + 1)
    sent = SE._spy(relay)

    def closed_early(sess: dict[str, Any]) -> dict[str, Any]:
        d = sess["state"]["data"]
        if lie == "round":
            d["rand"]["round"] = int(d["rand"]["round"]) - 100_000
        else:
            d["move_time_limit_s"] = 30
        return sess
    relay.wire.lie(me, closed_early)
    lied = closed_early(relay.raw(sid, me))
    assert T.flow(rand_game.session_data(lied), t.chain.true())["phase"] == "secrets", "the lie shows the secrets phase"
    refused = t.tool(me, "reveal_move", sid, BC.WHY)
    said = json.dumps(refused)
    assert refused.get("success") is not True and "not revealed" in said and "still in its seal phase" in said, refused
    assert t.tool(me, "_tesseract_call", "auto_check", sid).get("go") is False, "the bridge does not send it either"
    plain = t.tool(me, "submit_action", sid, "reveal", {}, BC.WHY)
    assert plain.get("success") is not True
    assert s not in "".join(sent), "no request carried the secret"


def test_once_the_others_have_revealed_the_silent_seat_can_neither_seal_nor_open(relay):  # noqa: F811
    """B-DRAW-6, B-WITNESS-4: the silent seat, which now could know a revealed target, sends a seal for each round and an
    open: the relay takes none, the table's seals and opens are as they were, and the game ends as it stood. A relay
    that logged such a seal anyway is caught by the log's order: a seal after an open of its round is a FAIL."""
    t = _table(relay).deal()
    *honest, quiet = t.agents
    skip = lambda p, kind, e: p == quiet
    s = _play(t, skip, until=lambda d: bool((d.get("rand") or {}).get("reveals")))
    assert not BC.over(s), "the table still runs: a secret is out and the window is open"
    before = BC.data_of(relay.raw(t.sid, quiet))
    for e in range(1, T.EPOCHS + 1):
        assert relay.act(t.sid, quiet, "seal", {"commitment": "ab" * 32, "epoch": e}).status_code != 200
        late_open = {"move": {"push": {}}, "nonce": "cd" * 16, "epoch": e}
        assert relay.act(t.sid, quiet, "open", late_open).status_code != 200
    assert "sealed" not in t.tool(quiet, "commit_move", t.sid, {"push": {}}, BC.WHY)
    after = BC.data_of(relay.raw(t.sid, quiet))
    assert (after["seals"], after["opens"]) == (before["seals"], before["opens"])
    log = relay.client.get(f"/sessions/{t.sid}/audit", headers={"x-emporia-agent-id": quiet}).json()["chain"]
    mod = T.TesseractModuleV2()
    assert mod.witness_order_problem(log) == ""
    for e in range(1, T.EPOCHS + 1):
        forged = [*log, {"action": "seal", "sender": quiet, "payload": {"commitment": "ab" * 32, "epoch": e}}]
        assert "after an open of the same round" in mod.witness_order_problem(forged), e
    _play(t, skip)
    raw = _ended(relay, t, honest)
    assert _misses(raw) == [([quiet], [])] * T.EPOCHS
