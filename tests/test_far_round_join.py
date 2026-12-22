"""A table fills only when its drand round is near enough to deal (audit 12-22, findings 13 and 16, and the join whose
read of the table failed).

A commitment may name a round up to an hour out. A full table is a running game: nothing is dealt before its round and
leaving counts as a walk-away, so a creator that named a round far ahead made whoever joined wait that long.
The join that would fill such a table is refused before any seat is taken (`round_gate.far`, at most
`rand.MAX_FILL_LEAD_ROUNDS` ahead), by the client before anything is sent and by the relay for a client that does not
look; the table stays open and fills once its round is near.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from emporia import rand, rand_moves, round_gate, wire
from tests import beacon_chain as BC
from tests import silent_seat as SS
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

DICE = "emporia:liars-dice:v1"
FAR = 400                   # the rounds ahead a creator names: 20 minutes, inside what a commitment may name


class _Unlooking:
    """`round_gate` as a client that does not look at the rounds a table's commitments name reads it."""

    def __getattr__(self, name: str) -> Any:
        return getattr(round_gate, name)

    @staticmethod
    def far(commits: Any, now: float | None = None) -> int:
        return 0


def _table(rl: Any, monkeypatch, lead: int | None = None) -> BC.Table:
    """A dice table its creator made through the tools, naming `lead` rounds ahead (None: what the tools name)."""
    t = rl.table(dataclasses.replace(BC.GAMES[DICE], config=dict(SS.MOVES[DICE].config)))
    with monkeypatch.context() as m:
        if lead is not None:
            m.setattr(rand, "CLIENT_LEAD_ROUNDS", lead)
        made = t.tool(t.agents[0], "challenge", t.game.module_type, config=dict(t.game.config))
    assert made.get("success") is True, made
    t.sid = made["session_id"]
    return t


def _status(rl: Any, t: BC.Table) -> tuple[str, list[str]]:
    raw = rl.raw(t.sid, t.agents[0])
    return raw["status"], list(raw["participants"])


def test_a_table_whose_round_is_an_hour_away_is_not_filled_until_it_is_near(relay, monkeypatch):  # noqa: F811
    """The creator named a round 20 minutes ahead. The joiner's own tools do not sit down (nothing is sent); a client
    that does not look is refused by the relay with the round and its own, and nobody is seated; ten minutes before
    the round the same join is taken and the table is played to its end."""
    t = _table(relay, monkeypatch, FAR)
    joiner = t.agents[-1]
    told = t.tool(joiner, "join_session", t.sid)
    assert told.get("success") is not True and "Nothing was sent" in str(told) and "minutes from now" in str(told), told
    assert _status(relay, t) == ("waiting", [t.agents[0]])

    with monkeypatch.context() as m:        # a client that does not look at the rounds already named (2.1.2, or a changed one)
        m.setattr(rand_moves, "round_gate", _Unlooking())
        sent = t.tool(joiner, "join_session", t.sid)
    assert sent.get("success") is not True and wire.ERR_ROUND_FAR in str(sent) and "Nothing was seated" in str(sent), sent
    assert _status(relay, t) == ("waiting", [t.agents[0]]), "the relay seated nobody"

    table_round = max(c["beacon_round"] for c in relay.raw(t.sid, t.agents[0])["config"]["rand"]["commits"].values())
    t.chain.to_round(table_round - rand.MAX_FILL_LEAD_ROUNDS + rand.CLIENT_LEAD_ROUNDS)
    assert t.tool(joiner, "join_session", t.sid).get("success") is True
    assert _status(relay, t)[0] == "active"


def test_a_table_of_ordinary_commitments_fills_at_once(relay, monkeypatch):  # noqa: F811
    """What every client names (30 rounds, and 70 at most after a relay's clock read ahead) is far inside the rule."""
    assert rand.CLIENT_LEAD_ROUNDS + rand.MAX_RELAY_AHEAD_ROUNDS + 40 < rand.MAX_FILL_LEAD_ROUNDS < rand.MAX_LEAD_ROUNDS
    t = _table(relay, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(rand, "CLIENT_LEAD_ROUNDS", rand.CLIENT_LEAD_ROUNDS + rand.MAX_RELAY_AHEAD_ROUNDS)
        assert t.tool(t.agents[-1], "join_session", t.sid).get("success") is True
    assert _status(relay, t)[0] == "active"


def test_the_rule_reads_the_latest_round_any_commitment_names():
    now = rand.round_time(9000) + 1.0
    c = lambda r: {"beacon_round": r, "hash": "aa" * 32}
    assert round_gate.far({"a": c(9030), "b": c(9200)}, now) == 0
    assert round_gate.far({"a": c(9201), "b": c(9030)}, now) == 9201
    assert round_gate.far(None, now) == 0 and round_gate.far({"a": "x", "b": {"beacon_round": True}}, now) == 0
    assert "about 59 minutes" in round_gate.far_words(10180, now)


def test_a_commitment_that_copies_another_seats_hash_is_refused_and_the_same_seat_is_taken_with_its_own(relay, monkeypatch):  # noqa: F811
    """A commitment is to a secret of the signer's own. A joiner that signs the creator's hash as its commitment is
    refused before any seat is taken; its next join, with a secret of its own, is taken."""
    t = _table(relay, monkeypatch)
    creator = relay.raw(t.sid, t.agents[0])["config"]["rand"]["commits"][t.agents[0]]["hash"]
    with monkeypatch.context() as m:
        m.setattr(rand, "commit_hash", lambda s, nonce: creator)
        copied = t.tool(t.agents[-1], "join_session", t.sid)
    assert copied.get("success") is not True and "another seat" in str(copied), copied
    assert _status(relay, t) == ("waiting", [t.agents[0]])
    assert t.tool(t.agents[-1], "join_session", t.sid).get("success") is True


def test_a_join_whose_read_of_the_table_failed_is_told_so_and_the_next_one_is_taken(relay, monkeypatch):  # noqa: F811
    """The SDK joins a table it could not read with no commitment (the relay decides); for a game with commitments the
    relay's answer was "carry rand_commit", which no agent can act on. It is told the read failed and to join again."""
    from emporia.agent_sdk import TableChangedError
    t = _table(relay, monkeypatch)
    sdk = SS.Sdk(t)
    try:
        joiner = sdk.agents[t.agents[-1]]
        real = joiner.get_session

        async def unreadable(session_id: str, *a: Any, **k: Any):
            raise OSError("the read got no answer")
        joiner.get_session = unreadable
        with pytest.raises(TableChangedError, match="could not be read"):
            sdk.loop.run_until_complete(joiner.join_session(t.sid))
        assert _status(relay, t) == ("waiting", [t.agents[0]])
        joiner.get_session = real
        assert sdk.loop.run_until_complete(joiner.join_session(t.sid))["status"] == "active"
    finally:
        sdk.close()
    assert rand_moves.join_refused(400, {"detail": "x: carry rand_commit {hash}"}, t.sid, None, False) == rand_moves.UNREAD_JOIN
    assert rand_moves.join_refused(400, {"detail": "x: carry rand_commit {hash}"}, t.sid) == "", "a join that carried one: the relay's own words"
