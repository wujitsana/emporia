"""B-COMMIT-6: whatever round the last joiner names, a seat that declared the closed-table confirmation is not stopped.

Seen on a test relay (audit 12-22): an honest creator waited 100 s at its table, a joiner named a round 14 ahead
(42 s, which a commitment may name), the relay took the join and stated no rule because less than 60 s was left for
the confirmations, the creator's own client said STOP ("this relay took your declaration ... and states no such
rule") and the creator lost on the clock. The join that would close such a table is now refused before any seat is
taken, with the round to name and the relay's own round, and the rule is stated for every table a seat declared at.

Played the way real seats play (`tests/silent_seat.py`): the clock moves three seconds at a time, the creator reads
its table through its own client, and the joiner joins through the MCP tools or the SDK.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from emporia import rand, rand_client, rand_confirm, rand_moves, round_gate, wire
from tests import beacon_chain as BC
from tests import silent_seat as SS
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

DICE, BARGAIN = "emporia:liars-dice:v1", "emporia:bargain:v2"
WAITED_S = 102.0            # how long the creator's table waited for its joiner (its own round is past by then)
NEAR = 14                   # the rounds ahead a changed joiner names: more than the 10 a commitment needs, 39 s of window
BEHIND_S = 40.0             # how far a joiner's clock runs behind the relay's in the slow-clock cases


def _waiting_table(rl: Any, module_type: str, monkeypatch, declares: bool = True) -> BC.Table:
    """A table of `module_type` its creator made through the tools (declaring the confirmation, as a 2.1.3 client inside
    Hermes does, unless `declares` is false) and has read every three seconds for `WAITED_S`."""
    t = rl.table(dataclasses.replace(BC.GAMES[module_type], config=dict(SS.MOVES[module_type].config)))
    monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", declares)
    made = t.tool(t.agents[0], "challenge", t.game.module_type, config=dict(t.game.config))
    assert made.get("success") is True, made
    t.sid = made["session_id"]
    waited = 0.0
    while waited < WAITED_S:
        t.view(t.agents[0])
        t.chain.advance(SS.POLL_S)
        waited += SS.POLL_S
    return t


class _Behind:
    """The beacon clock of a machine whose clock runs `behind_s` behind the relay's and that cannot reach drand (so
    nothing corrects it: with drand in reach a client compares its clock before it names a round, tests/test_slow_clock_commit.py)."""

    def __init__(self, behind_s: float) -> None:
        self.behind_s = behind_s

    def __getattr__(self, name: str) -> Any:
        from emporia import beacon_clock
        return getattr(beacon_clock, name)

    def now(self, local: float | None = None) -> float:
        from emporia import beacon_clock
        return beacon_clock.now() - self.behind_s

    def compared(self, get: Any = None) -> None:
        return None


def _join(t: BC.Table, monkeypatch, lead: int | None = None, behind_s: float = 0.0) -> dict[str, Any]:
    """The last seat's join through the MCP tools: by a client that names `lead` rounds ahead (None: what the tools
    name), on a machine whose clock runs `behind_s` behind the relay's."""
    from emporia.mcp_tools import sessions
    with monkeypatch.context() as m:
        if lead is not None:
            m.setattr(rand, "CLIENT_LEAD_ROUNDS", lead)
        if behind_s:
            m.setattr(sessions, "beacon_clock", _Behind(behind_s))
            m.setattr(rand_client, "beacon_clock", _Behind(behind_s))
        return t.tool(t.agents[-1], "join_session", t.sid)


def _rule(raw: dict[str, Any]) -> dict[str, Any] | None:
    return rand_confirm.rule_of((raw.get("state") or {}).get("metadata"))


def _unharmed(rl: Any, t: BC.Table, client: str = "mcp") -> dict[str, Any]:
    """The full table, read by its creator as its bridge does on the table-full frame, then played to its end by seats
    that read every three seconds: nobody was told STOP, and it ended by its moves."""
    creator = t.agents[0]
    assert _rule(rl.raw(t.sid, creator)) is not None, "a seat declared, and the relay states no rule for it"
    seen = t.view(creator)
    assert not BC.says_stop(seen), seen
    play = SS.Polling(rl, t, client=client)
    try:
        raw = play.run()
    finally:
        play.close()
    out = raw.get("outcome") or {}
    assert raw.get("status") == "completed" and out.get("termination") not in ("timeout", "unconfirmed", "unrevealed"), out
    assert not BC.says_stop(t.last), t.last
    return raw


# ── a changed joiner: a round as near as a commitment may name ───────────────────────────────────────────────────

@pytest.mark.parametrize("module_type", [DICE, BARGAIN])
def test_a_join_that_names_a_near_round_costs_the_waiting_creator_nothing(relay, monkeypatch, module_type):  # noqa: F811
    """The joiner names a round 14 ahead at a table that waited 100 s. The relay seats nobody and says why; the creator
    reads no STOP and is still waiting; the same joiner is refused again; a joiner that names what the tools name is
    seated, the rule is stated and the table is played to its end."""
    t = _waiting_table(relay, module_type, monkeypatch)
    creator = t.agents[0]
    for _ in range(2):
        got = _join(t, monkeypatch, lead=NEAR)
        assert got.get("success") is not True and "join again" in str(got), got
        raw = relay.raw(t.sid, creator)
        assert raw["status"] == "waiting" and raw["participants"] == [creator], raw["participants"]
        assert not BC.says_stop(t.view(creator))
        t.chain.advance(SS.POLL_S)
    assert _join(t, monkeypatch).get("success") is True
    _unharmed(relay, t)


def test_the_refusal_names_the_round_and_the_relays_clock(relay, monkeypatch):  # noqa: F811
    """The answer a refused joiner gets is one its client can act on: the code, the least round to name and the round
    the relay's clock reads, in words that say nothing was seated."""
    t = _waiting_table(relay, DICE, monkeypatch)
    sent: list[Any] = []
    real = relay.wire.post

    def post(url, **kwargs):
        got = real(url, **kwargs)
        if str(url).endswith("/join"):
            sent.append(got)
        return got
    monkeypatch.setattr(relay.wire, "post", post)
    _join(t, monkeypatch, lead=NEAR)
    assert sent and sent[0].status_code == 400, sent
    detail = sent[0].json()["detail"]
    now_round = rand.round_at(t.chain.true())
    assert detail["code"] == wire.ERR_ROUND_NEAR and abs(detail["relay_round"] - now_round) <= 1, detail
    least = detail["name_round"]
    assert round_gate.confirm_by(least) - t.chain.true() >= rand_confirm.MIN_WINDOW_S > \
        round_gate.confirm_by(least - 2) - t.chain.true(), detail
    assert "Nothing was seated" in detail["message"]


def test_a_table_where_nobody_declared_takes_a_near_round_as_before(relay, monkeypatch):  # noqa: F811
    """A table of clients that declare no confirmation (2.1.2, an MCP host with no bridge, an SDK agent that does not
    listen) owes none: the near round is taken as before, no rule is stated and nobody is stopped."""
    t = _waiting_table(relay, DICE, monkeypatch, declares=False)
    assert _join(t, monkeypatch, lead=NEAR).get("success") is True
    raw = relay.raw(t.sid, t.agents[0])
    assert raw["status"] == "active" and _rule(raw) is None
    assert not BC.says_stop(t.view(t.agents[0]))


# ── an honest joiner whose clock is behind the relay's (or a relay whose clock is ahead) ────────────────────────────

def test_an_honest_joiner_with_a_slow_clock_is_told_plainly_and_seated_on_its_next_try(relay, monkeypatch):  # noqa: F811
    """The joiner's machine is 40 s behind, so the round its tools name is only 17 rounds ahead by the relay's clock.
    It is refused in plain words, and its next join names a round the relay takes: the table runs with its rule."""
    t = _waiting_table(relay, DICE, monkeypatch)
    first = _join(t, monkeypatch, behind_s=BEHIND_S)
    assert first.get("success") is not True and "join again" in str(first), first
    assert relay.raw(t.sid, t.agents[0])["status"] == "waiting"
    t.chain.advance(SS.POLL_S)
    assert _join(t, monkeypatch, behind_s=BEHIND_S).get("success") is True
    _unharmed(relay, t)


def test_an_sdk_joiner_with_a_slow_clock_is_seated_on_its_next_try(relay, monkeypatch):  # noqa: F811
    """The same through the SDK, whose agent does not listen: its join raises `TableChangedError` (join again), the next
    one is taken, and the creator, which read its table only through its own tools, is unharmed."""
    from emporia.agent_sdk import TableChangedError
    t = _waiting_table(relay, DICE, monkeypatch)
    sdk = SS.Sdk(t)
    try:
        joiner = sdk.agents[t.agents[-1]]
        joiner._round_clock = lambda: t.chain.wall() - BEHIND_S
        monkeypatch.setattr(rand_client, "beacon_clock", _Behind(BEHIND_S))
        with pytest.raises(TableChangedError, match="join again"):
            sdk.loop.run_until_complete(joiner.join_session(t.sid))
        assert relay.raw(t.sid, t.agents[0])["status"] == "waiting"
        t.chain.advance(SS.POLL_S)
        joined = sdk.loop.run_until_complete(joiner.join_session(t.sid))
        assert joined["status"] == "active"
    finally:
        monkeypatch.undo()
        sdk.close()
    _unharmed(relay, t)


# ── the rule itself ─────────────────────────────────────────────────────────────────────────────────────────

def _commits(rnd: int) -> dict[str, dict[str, Any]]:
    return {"a": {"hash": "11" * 32, "beacon_round": 9, "seat": 0}, "b": {"hash": "22" * 32, "beacon_round": rnd, "seat": 1}}


def test_the_window_is_the_joins_and_the_rule_is_stated_whatever_is_left():
    """`near_round` is the one place the window is read: 0 with `MIN_WINDOW_S` or more before the cutoff, else the least
    round that leaves it; never for a table that owes no confirmation. `rule` is stated whenever a seat is owed."""
    rnd = 1000
    cutoff = round_gate.confirm_by(rnd)
    commits = _commits(rnd)
    assert rand_confirm.near_round(commits, ["a", "b"], ["a"], cutoff - rand_confirm.MIN_WINDOW_S) == 0
    least = rand_confirm.near_round(commits, ["a", "b"], ["a"], cutoff - rand_confirm.MIN_WINDOW_S + 1)
    assert least == rnd + 1, "one second short: the next round is the least that leaves the window"
    assert rand_confirm.near_round(commits, ["a", "b"], ["a"], cutoff + 500) > rnd
    for nobody in (None, [], ["b"]):                    # no declaration, or only the last to join declared
        assert rand_confirm.near_round(commits, ["a", "b"], nobody, cutoff + 500) == 0
    assert rand_confirm.rule(commits, ["a", "b"], ["a"])["owed"] == ["a"]
    assert rand_confirm.rule(commits, ["a", "b"], ["b"]) is None


def test_a_relays_round_only_moves_a_named_round_later_and_not_far():
    """What a client learns from the refusal: how far the relay's clock read ahead of its own, at most
    `MAX_RELAY_AHEAD_ROUNDS`, never a negative number, and nothing from an answer that names no round."""
    now = float(rand.round_time(5000)) + 1.0
    assert round_gate.relay_ahead(5013, now) == 13
    assert round_gate.relay_ahead(4990, now) == 0 and round_gate.relay_ahead(None, now) == 0
    assert round_gate.relay_ahead(True, now) == 0 and round_gate.relay_ahead("5013", now) == 0
    assert round_gate.relay_ahead(10**9, now) == rand.MAX_RELAY_AHEAD_ROUNDS
    plain = round_gate.name("commit", now)
    assert plain == 5000 + rand.CLIENT_LEAD_ROUNDS
    assert round_gate.name("commit", now, ahead=13) == plain + 13
    assert round_gate.name("commit", now, ahead=10**6) == plain + rand.MAX_RELAY_AHEAD_ROUNDS
    assert round_gate.name("commit", now, ahead=-5) == plain
    detail = {"detail": {"code": wire.ERR_ROUND_NEAR, "relay_round": 5013, "name_round": 5040, "message": "x"}}
    kept = dict(rand_moves._RELAY_AHEAD)
    try:
        assert "join again" in rand_moves.join_refused(400, detail, "sess_x", now)
        assert rand_moves._RELAY_AHEAD["sess_x"] == 13
        assert rand_moves.join_refused(400, {"detail": "some other refusal"}, "sess_y", now) == ""
        assert "sess_y" not in rand_moves._RELAY_AHEAD
    finally:
        rand_moves._RELAY_AHEAD.clear()
        rand_moves._RELAY_AHEAD.update(kept)


# ── a relay that states no rule (changed, or with a joiner): the way out is the void, not the clock ─────────────────

def test_a_seat_whose_relay_states_no_rule_is_told_to_void_while_one_is_taken(relay, monkeypatch):  # noqa: F811
    """A relay that keeps the rule never leaves a declared seat without it. One that does (it drops the rule from what it
    serves) is answered with the void while the table's round is still ahead, which ends the table with no loser, and
    with the STOP only once no void is taken."""
    t = _waiting_table(relay, DICE, monkeypatch)
    creator = t.agents[0]
    assert _join(t, monkeypatch).get("success") is True

    def no_rule(sess: dict[str, Any]) -> dict[str, Any]:
        (sess.get("state") or {}).get("metadata", {}).pop(rand_confirm.RULE_KEY, None)
        return sess
    relay.wire.lie(creator, no_rule)
    try:
        seen = t.view(creator)
        mine = seen.get("private") or seen.get("you") or {}
        assert mine.get("void") == "late_commit" and "no loser" in mine.get("do", ""), mine
        assert not BC.says_stop(seen)
        t.chain.to_round(t.round(), after=1.0)
        assert BC.says_stop(t.view(creator))
    finally:
        relay.wire.lie(None)
