"""Release 2.1.2 beacon audit (findings 3, 4, 6, 7, 8): what a verifier recomputes without the relay's `clock_end`,
what a client pins, a miss for a fresh round, the void cutoff, and the Lore snapshot's `late` mark.

Played under the real round rules on the test beacon (`tests/beacon_chain.py`): a round a client reads is the chain's
true signature of it."""
from typing import Any

import pytest

from emporia import lore_ledger, rand, rand_client
from emporia import relay_server  # noqa: F401  (first: routes.beacon imports it, so importing the route alone is a cycle)
from emporia.modules import lore as C
from emporia.routes import beacon as beacon_route
from emporia.verify import FAIL, UNCHECKED, clock_end_finding, rules_outcome

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


@pytest.fixture
def fetch(beacon_chain):
    """What a client reads for a round: the test beacon's true signature of it."""
    return lambda rnd, base=None: beacon_chain.sig(rnd)


class _Rules:
    """A game whose rules decide B the winner once `all_in`, and end by the clock otherwise; `clock_end` is read first,
    as every drawing module does."""

    def is_terminal(self, state):
        if ce := state.metadata.get("clock_end") or state.data.get("clock_end"):
            return True, ce
        if state.data.get("all_in"):
            return True, {"winner": "B", "outcome_type": "won", "termination": "bid_held"}
        return True, {"winner": None, "outcome_type": "draw", "termination": "unrevealed"}


def _state(clock_end: dict[str, Any] | None, all_in: bool) -> dict[str, Any]:
    return {"data": {"all_in": all_in}, "metadata": {"clock_end": clock_end} if clock_end else {}, "step_number": 0}


def test_a_clock_end_that_changes_a_decided_game_fails():
    lie = {"winner": "A", "outcome_type": "won", "termination": "timeout"}
    assert rules_outcome(_Rules(), _state(lie, True))["winner"] == "B"
    status, why = clock_end_finding(_Rules(), _state(lie, True), lie)
    assert status == FAIL and "B" in why and "A" in why


def test_an_honest_end_passes_and_a_clock_end_of_an_undecided_game_is_the_relays_word():
    """2.1.3 (review finding 1): a clock end the rules cannot decide used to pass with no finding; it is now unchecked
    (unverified), so a relay's clock end can no longer name any winner under an "ok"."""
    honest = {"winner": "B", "outcome_type": "won", "termination": "bid_held"}
    assert clock_end_finding(_Rules(), _state(None, True), honest) is None
    timeout = {"winner": "A", "outcome_type": "won", "termination": "timeout"}
    assert rules_outcome(_Rules(), _state(timeout, False))["termination"] == "unrevealed", "the clock's end, as recomputed"
    status, why = clock_end_finding(_Rules(), _state(timeout, False), timeout)
    assert status == FAIL, "the rules give a draw and the relay declared a win: another winner fails"
    draw = {"winner": None, "outcome_type": "draw", "termination": "unrevealed"}
    status, why = clock_end_finding(_Rules(), _state(draw, False), draw)
    assert status == UNCHECKED and "clock" in why


def test_a_relay_void_of_a_decided_game_is_the_relays_word_not_a_fail():
    """2.1.1 voids a game whose round it could not read, and the one-time resettle keeps old voids: those games read
    as decided later, so a recompute cannot fail them. They are reported plainly instead."""
    for void in ({"winner": None, "outcome_type": "draw", "termination": "void", "beacon_lost": 77},
                 {"winner": None, "outcome_type": "draw", "termination": "void", "reason": "history"}):
        status, why = clock_end_finding(_Rules(), _state(void, True), void)
        assert status == UNCHECKED and "relay's word" in why
    by_player = {"winner": None, "outcome_type": "draw", "termination": "void", "voided_by": "A"}
    assert clock_end_finding(_Rules(), _state(by_player, True), by_player)[0] == FAIL, "a player's void is a rule"


def test_a_miss_for_a_round_seconds_old_is_remembered_only_briefly():
    t = rand.round_time(5_000_000)
    assert beacon_route.miss_ttl(5_000_000, t + 0.2) == beacon_route.FRESH_MISS_TTL_S <= 2.0
    assert beacon_route.miss_ttl(5_000_000, t + 30) == beacon_route.MISS_TTL_S
    assert beacon_route.miss_ttl(5_000_000, t + 4000) == 900.0


def test_a_void_is_closed_three_seconds_before_the_round():
    rnd, t = 5_000_000, rand.round_time(5_000_000)
    assert not rand.void_closed(rnd, t - 3.5)
    assert rand.void_closed(rnd, t - 3) and rand.void_closed(rnd, t + 1)
    assert rand_client.VOID_MARGIN_S > rand.VOID_CUTOFF_S, "a client that voids in time is never refused"


def test_lore_snapshot_is_late_from_the_call_rounds_publication():
    call_ts, epoch = 1_900_000_000.0 - 1_900_000_000 % 86_400, 86_400
    pub = rand.round_time(C.call_rounds(call_ts, epoch)["call"])
    assert pub - call_ts <= rand.PERIOD_S
    assert lore_ledger.snapshot_source(call_ts, epoch, call_ts + 0.2) == "call"
    assert lore_ledger.snapshot_source(call_ts, epoch, pub) == "late"
    assert lore_ledger.snapshot_source(call_ts, epoch, call_ts + 25) == "late", "the old 30 s grace no longer applies"


def _sess(commits: dict[str, Any]) -> dict[str, Any]:
    return {"session_id": "s", "module_type": "emporia:bargain:v2",
            "config": {"rand": {"scope": "s", "commits": commits}}, "state": {"data": {}}}


def _commit(h: str, rnd: int, seat: int = 0) -> dict[str, Any]:
    return {"hash": h, "beacon_round": rnd, "seat": seat, "at": "x", "signature": "y"}


def test_the_client_pins_the_others_commitments_and_stops_on_a_change(fetch):
    rnd = rand.round_at(1_900_000_000)
    mine = {"s": "11" * 32, "nonce": "22" * 32, "seat": 1, "hash": "h-me"}
    commits = {"a": _commit("h-a", rnd), "me": _commit("h-me", rnd, 1)}
    t = rand.round_time(rnd) + 5
    rec = dict(mine, seen_all_at=t - 100)
    first = rand_client.private_view(_sess(commits), "me", rec, now=t, fetch=fetch)
    assert "unsafe_draw" not in first and rec["pinned"] == {"a": ["h-a", rnd]}
    swapped = {**commits, "a": _commit("h-other", rnd)}
    view = rand_client.private_view(_sess(swapped), "me", rec, now=t + 1, fetch=fetch)
    assert "STOP" in view["error"] and "a" in view["unsafe_draw"]


def test_a_commitment_seen_in_the_last_seconds_and_not_voided_is_marked_unverified_and_never_a_stop(fetch):
    rnd = rand.round_at(1_900_000_000)
    commits = {"a": _commit("h-a", rnd), "me": _commit("h-me", rnd, 1)}
    t = rand.round_time(rnd)
    mine = {"s": "11" * 32, "nonce": "22" * 32, "seat": 1, "hash": "h-me"}
    assert rand_client.private_view(_sess(commits), "me", dict(mine, seen_all_at=t - 8), now=t - 7)["void"] == "late_commit"
    # between the relay's cutoff and the round a void is refused: none is advised. When this machine looked is not
    # another's proof of anything, and a STOP here ended as a loss on the clock for a seat that reads now and then
    # (audit 12-22): the draw is waited for, and read as one first seen after the round, marked unverified
    for now in (t - rand.VOID_CUTOFF_S, t - 2, t - 0.5):
        closing = rand_client.private_view(_sess(commits), "me", dict(mine, seen_all_at=t - 5), now=now)
        assert "void" not in closing and "do" not in closing and "error" not in closing and closing["wait_s"] > 0, (now, closing)
    view = rand_client.private_view(_sess(commits), "me", dict(mine, seen_all_at=t - 2), now=t + 1, fetch=fetch)
    assert "unsafe_draw" not in view and "moments before" in view["unverified_draw"]
    ok = rand_client.private_view(_sess(commits), "me", dict(mine, seen_all_at=t - 40), now=t + 1, fetch=fetch)
    assert "unsafe_draw" not in ok


def test_a_set_first_seen_after_the_round_is_marked_unverified_recorded_and_not_claimed_prevented(caplog, fetch):
    rnd = rand.round_at(1_900_000_000)
    commits = {"a": _commit("h-a", rnd), "me": _commit("h-me", rnd, 1)}
    t = rand.round_time(rnd)
    rec = {"s": "11" * 32, "nonce": "22" * 32, "seat": 1, "hash": "h-me", "seen_all_at": t + 30}
    with caplog.at_level("WARNING"):
        view = rand_client.private_view(_sess(commits), "me", rec, now=t + 31, fetch=fetch)
    assert "unverified_draw" in view and "error" not in view and "STOP" not in str(view)
    assert rec["unverified_draw"] == view["unverified_draw"] and "unverified draw" in caplog.text
    inside = {k: v for k, v in rec.items() if k != "unverified_draw"} | {"seen_all_at": t - 40}
    assert "unverified_draw" not in rand_client.private_view(_sess(commits), "me", inside, now=t + 31, fetch=fetch)


def test_the_client_voids_well_before_the_relays_cutoff():
    assert rand_client.VOID_MARGIN_S >= 10 and rand_client.VOID_MARGIN_S >= rand.VOID_CUTOFF_S + 7


def test_a_lore_start_off_the_drand_grid_is_warned_and_an_aligned_one_is_not(monkeypatch):
    from emporia import relay_modules as rm
    on_grid = 1_796_126_400.0                          # 2026-12-01T12:00Z: a multiple of 3 s after genesis
    assert rm.lore_alignment_note(on_grid, 86_400) == ""
    for start, epoch in ((on_grid + 1, 86_400), (on_grid, 301)):
        assert "off the drand grid" in rm.lore_alignment_note(start, epoch)
    # what the warning is about: off the grid the call round is out sooner than a prompt roster can be taken
    call_ts = on_grid + 2.9
    gap = rand.round_time(C.call_rounds(call_ts, 86_400)["call"]) - call_ts
    assert 0 < gap < 0.2 and lore_ledger.snapshot_source(call_ts, 86_400, call_ts + 0.2) == "late"
    assert rand.round_time(C.call_rounds(on_grid, 86_400)["call"]) - on_grid == rand.PERIOD_S
    monkeypatch.setenv("EMPORIA_GAMES", "default,lore")
    monkeypatch.setenv("EMPORIA_LORE_START", "2026-12-01T12:00:01+00:00")
    monkeypatch.delenv("EMPORIA_LORE_EPOCH", raising=False)
    monkeypatch.delenv("EMPORIA_LORE_TEST_EPOCH", raising=False)
    assert "off the drand grid" in rm.lore_start_warning(on_grid - 30 * 86400)
