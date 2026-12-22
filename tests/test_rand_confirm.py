"""B-COMMIT-6 (the closed-table confirmation, 2.1.3) under the real round rules on the test beacon.

Each seat that declared it, except the last to join, signs "I saw this closed set; the newest drand round I could read was
L, at least 4 rounds before the table's round" once the table is full (`wire.signed_rand_confirm_payload`). The relay
states the rule in `state.metadata["rand_confirm"]`, keeps the confirmations there and in the public log (the evidence);
`verify`, the export check and
`scripts/verify_beacon.py` read them through `beacon_game._committed`. Nothing here moves a round: a confirmation
witnesses the set.

The relay and the client's own tools are the real ones (an in-process relay reached through `tests.beacon_chain.Table`):
a test that wants a seat to declare turns `rand_moves.DECLARE_CONFIRMATION` on (the suite turns it off: a table of the
rest of the suite states no rule).
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from emporia import beacon_clock, beacon_game, rand, rand_client, rand_confirm, rand_moves, signing, turn_witness
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon

DICE = F.DICE


def _open(t: BC.Table, declares: tuple[bool, ...], monkeypatch) -> BC.Table:
    """Open `t` as `BC.Table.open` does, each seat declaring (or not) the confirmation as `declares` says."""
    monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", declares[0])
    made = t.tool(t.agents[0], "challenge", t.game.module_type, config=dict(t.game.config))
    assert made.get("success") is True, made
    t.sid = made["session_id"]
    for seat, a in enumerate(t.agents[1:], 1):
        monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", declares[seat])
        got = t.tool(a, "join_session", t.sid)
        assert got.get("success") is True, got
    monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", True)
    return t


def _confirm_all(t: BC.Table) -> None:
    """Every seat reads the table once, before its round: a tool that reads the game confirms what it owes."""
    for a in t.agents:
        t.view(a)


def _played(relay, monkeypatch, declares=(True, True)) -> tuple[BC.Table, F.Played]:  # noqa: F811
    t = _open(relay.table(BC.GAMES[DICE]), declares, monkeypatch)
    _confirm_all(t)
    t.deal()
    assert t.play()["status"] == "completed"
    return t, F.played_from(relay, t)


def _rule(session: dict[str, Any]) -> dict[str, Any]:
    return session["state"]["metadata"][rand_confirm.RULE_KEY]


def _entry(log: list[dict[str, Any]], agent: str) -> dict[str, Any]:
    return next(e for e in log if e.get("action") == "rand_confirm" and e["payload"].get("agent_id") == agent)


def _check(played: F.Played, log_change=None, rule_change=None) -> tuple[str, str]:
    """`beacon_game.check_record` on the played game's record after `log_change(log)` and `rule_change(rule)`: the
    confirmations are read from the signed log (the metadata is only the relay's own reading)."""
    from emporia.module_sdk import get_interaction_module
    rec = copy.deepcopy(played.record)
    if log_change:
        log_change(rec["log"])
    if rule_change:
        rule_change(_rule(rec["session"]))
    return beacon_game.check_record(get_interaction_module(played.module_type), rec["session"], rec["public_keys"],
                                    rec["relay_verdict"], rec["log"])


def _readings(p: F.Played, monkeypatch, capsys) -> dict[str, str]:
    got = F.read_all(p.record, p.line, p, monkeypatch, capsys)
    return {k: v.verdict for k, v in got.items()}


def _sign(agent: str, session_id: str, seat: int, closed: str, rnd: int, witness: dict[str, Any]) -> str:
    return signing.sign(agent, "rand-confirm", session_id, agent, seat, closed, rnd, witness)


def _body(relay, t: BC.Table, agent: str, **change: Any) -> dict[str, Any]:  # noqa: F811
    """A confirmation of the table as the relay holds it, signed by `agent`, with `change` applied before signing."""
    sess = relay.raw(t.sid, agent)
    commits = sess["config"]["rand"]["commits"]
    rows = list(commits.values())
    rnd = change.get("round", max(c["beacon_round"] for c in rows))
    closed = change.get("closed", rand.closed_hash(rows))
    seen = change.get("seen", rand.round_at(beacon_clock.now()))
    head = relay.client.get(f"/sessions/{t.sid}", headers={"x-emporia-agent-id": agent}).json()
    witness = {"prev": change.get("prev") or turn_witness.head_of_session(head), "seen": seen}
    return {"closed": closed, "round": rnd, "witness": witness,
            "signature": change.get("signature") or _sign(agent, t.sid, commits[agent]["seat"], closed, rnd, witness)}


def _post(relay, t: BC.Table, agent: str, body: dict[str, Any]):  # noqa: F811
    return relay.client.post(f"/sessions/{t.sid}/rand_confirm", json=body, headers={"x-emporia-agent-id": agent})


# ── an honest table ──────────────────────────────────────────────────────────────────────────────────────────

def test_an_honest_table_with_a_confirming_seat_reads_ok_in_all_three_readers(relay, monkeypatch, capsys):  # noqa: F811
    """B-COMMIT-6: the first seat confirmed on its own read, the last to join owes none, and the record, the exported
    line and the script all say ok."""
    t, played = _played(relay, monkeypatch)
    rule = _rule(played.record["session"])
    assert rule["owed"] == [t.agents[0]] and list(rule["confirms"]) == [t.agents[0]]
    entry = _entry(played.record["log"], t.agents[0])    # the same confirmation is in the signed public log, no move
    assert "step_number" not in entry and entry["payload"]["type"] == "emporia:rand-confirm:v1"
    assert entry["payload"]["closed"] == rule["closed"] and entry["signature"] == rule["confirms"][t.agents[0]]["signature"]
    assert rule["round"] == t.round() and rule["closed"] == rand.closed_hash(
        played.record["session"]["config"]["rand"]["commits"].values())
    assert _readings(played, monkeypatch, capsys) == {"game": F.OK, "line": F.OK, "script": F.OK}


def test_a_confirmation_changes_nothing_a_replay_or_an_older_verifier_reads(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: the rule and the confirmations are in `metadata`; `state.data` is the same bytes with and without."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    before = copy.deepcopy(relay.raw(t.sid, t.agents[0])["state"]["data"])
    _confirm_all(t)
    after = relay.raw(t.sid, t.agents[0])["state"]
    assert after["data"] == before and t.agents[0] in _rule({"state": after})["confirms"]


def test_a_2_1_2_client_plays_on_this_relay_and_its_table_reads_unverified(relay, monkeypatch, capsys):  # noqa: F811
    """B-COMMIT-6, N-1: a client that declares nothing (as 2.1.2's does) creates, joins, plays and verifies here; the
    table states no rule and the record holds no confirmation of a seat that owed one: unverified, never a failure
    and never ok. An old first seat with a new last seat is the same (the first seat owes one); a new first seat with
    an old last seat is covered (the last to join owes none)."""
    t, played = _played(relay, monkeypatch, declares=(False, False))
    assert rand_confirm.RULE_KEY not in played.record["session"]["state"]["metadata"]
    assert not any(e.get("action") == "rand_confirm" for e in played.record["log"])
    assert _readings(played, monkeypatch, capsys) == {"game": F.UNVERIFIED, "line": F.UNVERIFIED, "script": F.UNVERIFIED}
    assert "owed a confirmation" in F.read_game(played.record).why
    t, mixed = _played(relay, monkeypatch, declares=(True, False))
    assert _rule(mixed.record["session"])["owed"] == [t.agents[0]]
    assert _readings(mixed, monkeypatch, capsys) == {"game": F.OK, "line": F.OK, "script": F.OK}
    t, last = _played(relay, monkeypatch, declares=(False, True))
    assert rand_confirm.RULE_KEY not in last.record["session"]["state"]["metadata"]
    assert F.read_game(last.record).verdict == F.UNVERIFIED


def test_a_confirmation_in_the_log_is_not_a_move_to_any_reader(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: the entry has no step; the steps of the moves stay 0, 1, 2, ...; the stored moves, the unsigned-move
    check and the replay do not see it."""
    from emporia.game_kit import leavers
    t, played = _played(relay, monkeypatch)
    log = played.record["log"]
    assert beacon_game.step_problem(log) == ""
    assert leavers.is_confirm(_entry(log, t.agents[0])) and leavers.not_a_move(_entry(log, t.agents[0]))
    assert F.read_game(played.record).verdict == F.OK


# ── the record ───────────────────────────────────────────────────────────────────────────────────────────────

def test_a_relay_that_showed_a_seat_another_last_commitment_fails_every_reader(relay, monkeypatch, capsys):  # noqa: F811
    """B-COMMIT-6 (M5): seat 0 confirmed a closed set whose last commitment is not the one the record holds, as it would
    if the relay showed it one commitment and the record another. The confirmation is seat 0's own signature, so the
    readers say fail, not that a signature does not match."""
    t, played = _played(relay, monkeypatch)
    sess = played.record["session"]
    commits = copy.deepcopy(sess["config"]["rand"]["commits"])
    commits[t.agents[1]]["hash"] = "ab" * 32            # the last commitment, as seat 0 was shown it
    other = rand.closed_hash(commits.values())
    mine = _entry(played.record["log"], t.agents[0])["payload"]
    sig = _sign(t.agents[0], t.sid, 0, other, mine["round"], mine["witness"])

    def shown_another(log):
        e = _entry(log, t.agents[0])
        e["payload"] = {**e["payload"], "closed": other}
        e["signature"] = sig
    status, why = _check(played, shown_another)
    assert status == beacon_game.FAIL and "different set" in why, (status, why)


def test_a_confirmation_the_relay_took_out_of_the_log_fails_and_its_metadata_never_stands_in(relay, monkeypatch, capsys):  # noqa: F811
    """B-COMMIT-6, B-WITNESS-1: a confirmation taken out of the log after the next act was signed is caught by that act's
    witness (its strict `prev` names the confirmation): FAIL, not merely unverified (a log that never held one reads
    unverified: `test_a_2_1_2_client_plays_on_this_relay_and_its_table_reads_unverified`). The table's own metadata does not
    stand in for the log."""
    t, played = _played(relay, monkeypatch)
    status, why = _check(played, lambda log: log.__setitem__(slice(None), [e for e in log if e.get("action") != "rand_confirm"]))
    assert status == beacon_game.FAIL and "taken out" in why, (status, why)
    status, why = _check(played, rule_change=lambda r: r["confirms"].clear())
    assert status == beacon_game.OK, "the log, not the table's metadata, is the evidence"


def test_a_confirmation_that_is_not_its_seats_own_signature_or_too_late_or_about_another_round_fails(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: the signature, the reading (`seen` more than the margin before the round, as every witness) and the
    round are each checked; the time it was signed is the witness's, never an `at`."""
    t, played = _played(relay, monkeypatch)
    a0 = t.agents[0]
    mine = _entry(played.record["log"], a0)["payload"]
    cases = {
        "signature": {"signature": "00" * 64},
        "reading": {"witness": {**mine["witness"], "seen": mine["round"] - 1}},
        "round": {"round": mine["round"] + 1},
    }
    for name, change in cases.items():
        def edit(log, change=change):
            e = _entry(log, a0)
            e["payload"] = {**e["payload"], **{k: v for k, v in change.items() if k != "signature"}}
            e["signature"] = change.get("signature", e["signature"])
        status, why = _check(played, edit)
        assert status == beacon_game.FAIL, (name, why)


def test_a_rule_over_another_set_than_the_records_fails(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: the rule the relay states must be over the closed set and the round the record's commitments give."""
    t, played = _played(relay, monkeypatch)
    assert _check(played, rule_change=lambda r: r.update({"closed": "cd" * 32}))[0] == beacon_game.FAIL
    assert _check(played, rule_change=lambda r: r.update({"round": r["round"] + 1}))[0] == beacon_game.FAIL


# ── the relay's route ────────────────────────────────────────────────────────────────────────────────────────

def test_the_route_keeps_a_good_confirmation_once_and_refuses_each_wrong_one(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: the relay's checks (owed, the table's closed set and round, the reading, the signature, the window)."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    a0, a1 = t.agents
    sess = relay.raw(t.sid, a0)
    rnd = _rule(sess)["round"]
    assert _post(relay, t, a1, _body(relay, t, a1)).status_code == 409, "the last to join owes none"
    wrong = _post(relay, t, a0, _body(relay, t, a0, closed="ef" * 32))
    assert wrong.status_code == 409 and "table_changed" in wrong.text
    assert _post(relay, t, a0, _body(relay, t, a0, round=rnd + 1)).status_code == 409
    assert _post(relay, t, a0, _body(relay, t, a0, seen=rnd - 1)).status_code == 400, "too near by its own reading"
    stale = _post(relay, t, a0, _body(relay, t, a0, prev="ab" * 32, seen=rnd - 4))
    assert stale.status_code == 409 and "table_changed" in stale.text, "B-WITNESS-1: strict prev"
    assert _post(relay, t, a0, _body(relay, t, a0, signature="00" * 64)).status_code == 403
    assert _rule(relay.raw(t.sid, a0))["confirms"] == {}, "nothing stored for a refused one"
    good = _body(relay, t, a0)
    assert _post(relay, t, a0, good).status_code == 200
    assert _post(relay, t, a0, good).status_code == 200, "the same body again answers the same"
    other = _body(relay, t, a0, seen=rand.round_at(beacon_clock.now()) - 1)
    assert _post(relay, t, a0, other).status_code == 200, "another body for the same set: answered as taken, the first stands"
    assert _post(relay, t, a0, _body(relay, t, a0, closed="cd" * 32)).status_code == 409, "a different set is refused"
    in_log = [e for e in relay.client.get(f"/sessions/{t.sid}/audit", headers={"x-emporia-agent-id": a0}).json()["chain"]
              if e.get("action") == "rand_confirm"]
    assert len(in_log) == 1 and in_log[0]["sender"] == "table" and in_log[0]["payload"]["agent_id"] == a0 and in_log[0]["signature"] == good["signature"], \
        "the confirmation joins the public log once, as the signed payload"
    held = _rule(relay.raw(t.sid, a0))["confirms"][a0]
    assert held["closed"] == good["closed"] and held["witness"] == good["witness"] and "seen_at" in held


def test_the_route_takes_none_once_the_table_s_round_is_too_near(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: from `round_gate.confirm_by` (3 s before the round) the relay takes no confirmation."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    a0 = t.agents[0]
    body = _body(relay, t, a0)
    relay.chain.to_round(_rule(relay.raw(t.sid, a0))["round"], after=-2.0)
    late = _post(relay, t, a0, body)
    assert late.status_code == 409 and "confirm_closed" in late.text


def test_an_owed_seat_that_never_confirmed_ends_the_table_with_no_loser_at_the_cutoff(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: a missing owed confirmation 3 s before the round ends the table (the sweep is the lazy twin of the
    timer): abandoned, no `abandoned_by`, the seat named in `unconfirmed`, nothing dealt."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    a0 = t.agents[0]
    rnd = _rule(relay.raw(t.sid, a0))["round"]
    relay.sweep()
    assert relay.raw(t.sid, a0)["status"] == "active", "the cutoff is not here yet"
    relay.chain.to_round(rnd, after=-2.0)
    relay.sweep()
    ended = relay.raw(t.sid, a0)
    assert ended["status"] == "abandoned"
    meta = ended["state"]["metadata"]
    assert "abandoned_by" not in meta and _rule(ended)["unconfirmed"] == [a0]
    assert "rand" in ended["state"]["data"] and not ended["state"]["data"]["rand"].get("reveals")


def test_a_table_every_owed_seat_confirmed_is_not_ended_at_the_cutoff(relay, monkeypatch):  # noqa: F811
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    _confirm_all(t)
    relay.chain.to_round(_rule(relay.raw(t.sid, t.agents[0]))["round"], after=-2.0)
    relay.sweep()
    assert relay.raw(t.sid, t.agents[0])["status"] == "active"


# ── the client ───────────────────────────────────────────────────────────────────────────────────────────────

def test_a_seat_that_declared_and_has_no_confirmation_is_told_to_stop_once_the_round_is_near(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: the player's own record decides: declared, owed, nothing signed before the round could be known, and
    the relay did not end the table: STOP. The seat that confirmed reads its own proof."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    a0, a1 = t.agents
    rnd = _rule(relay.raw(t.sid, a0))["round"]
    relay.chain.to_round(rnd, after=-1.0)                    # inside the window nobody can confirm in
    assert "unsafe_draw" in t.view(a0).get("private", {}), "no confirmation, no draw"
    assert t.view(a1).get("private", {}).get("unsafe_draw") is None, "the last to join owes none"


def test_a_seat_that_confirmed_plays_on_whatever_the_relay_recorded(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: with its own confirmation kept, the seat reads no `unverified_draw` after the round."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    _confirm_all(t)
    t.deal()
    for a in t.agents:
        private = t.view(a).get("private", {})
        assert not private.get("unsafe_draw") and not private.get("unverified_draw"), private


def test_a_reading_too_near_the_round_signs_nothing():
    """B-COMMIT-6: `confirm_plan` signs only when the newest round read covers the table's round (the one margin); the
    same body is returned for the head it still reads, and signed again for another head (409 `table_changed`)."""
    rnd, now = 5000, rand.round_time(4990)
    commits = {"a": {"hash": "11" * 32, "beacon_round": rnd - 2, "seat": 0, "at": "x", "signature": "s"},
               "b": {"hash": "22" * 32, "beacon_round": rnd, "seat": 1, "at": "x", "signature": "s"}}
    rule = rand_confirm.rule(commits, ["a", "b"], ["a"])
    head = "ab" * 32
    sess = {"session_id": "s1", "module_type": DICE, "status": "active", "log_head": head,
            "config": {"players": 2, "rand": {"commits": commits}},
            "state": {"data": {"rand": {"commits": commits}}, "metadata": {rand_confirm.RULE_KEY: rule}}}
    rec = {"hash": "11" * 32, "seat": 0}
    signed: list[tuple] = []

    def sign(*args):
        signed.append(args)
        return "sig"
    assert rand_client.confirm_plan(sess, rec, "a", now, sign, lambda: rnd - 1) is None and not signed
    rec = {"hash": "11" * 32, "seat": 0}
    body = rand_client.confirm_plan(sess, rec, "a", now, sign, lambda: rnd - 4)
    assert body and body["round"] == rnd and body["closed"] == rule["closed"] and len(signed) == 1
    assert body["witness"] == {"prev": head, "seen": rnd - 4} or body["witness"]["prev"] == head
    assert rand_client.confirm_plan(sess, rec, "a", now, sign, lambda: rnd - 4) == body and len(signed) == 1
    again = rand_client.confirm_plan({**sess, "log_head": "cd" * 32}, rec, "a", now, sign, lambda: rnd - 4)
    assert again and again["witness"]["prev"] == "cd" * 32 and len(signed) == 2, "the log moved: signed again"
    rand_client.confirm_sent(rec)
    assert rand_client.confirm_plan(sess, rec, "a", now, sign, lambda: rnd - 4) is None
    assert rand_client.confirm_plan(sess, {"hash": "99" * 32}, "a", now, sign, lambda: rnd - 4) is None, "not its own"


def test_the_latest_round_is_read_from_drand_and_the_clock_never_the_relay():
    """B-COMMIT-6: `latest_round` is the later of the clock's round and drand's (a later round of drand's only with its
    true signature: tests/test_fast_clock.py); drand unreadable leaves the clock's."""
    now = rand.round_time(900)
    assert rand_client.latest_round(now, get=lambda url: {"round": 905}) == 900, "unsigned: it raises nothing"
    assert rand_client.latest_round(now, get=lambda url: {"round": 800}) == 900
    assert rand_client.latest_round(now, get=lambda url: (_ for _ in ()).throw(OSError("down"))) == 900
    assert rand_client.latest_round(now, get=lambda url: None) == 900


def test_a_confirmation_with_any_reading_never_changes_the_tables_round(relay, monkeypatch):  # noqa: F811
    """B-COMMIT-6: confirmations witness; the round stays the latest any commitment names."""
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    before = relay.raw(t.sid, t.agents[0])["state"]["data"]["rand"]["round"]
    assert _post(relay, t, t.agents[0], _body(relay, t, t.agents[0], seen=1)).status_code == 200
    assert relay.raw(t.sid, t.agents[0])["state"]["data"]["rand"]["round"] == before


def test_a_players_own_verify_catches_a_record_that_is_not_the_set_it_confirmed():
    """B-CLIENT-6, B-COMMIT-6: the record compared with what this machine kept: the closed set it confirmed, and the
    confirmation the table holds under its name."""
    commits = {"a": {"hash": "11" * 32, "beacon_round": 5, "seat": 0}, "b": {"hash": "22" * 32, "beacon_round": 6, "seat": 1}}
    closed = rand.closed_hash(commits.values())
    mine = {"closed": closed, "round": 6, "witness": {"prev": "ab" * 32, "seen": 1}, "signature": "s"}
    sess = {"config": {"rand": {"commits": commits}},
            "state": {"metadata": {rand_confirm.RULE_KEY: {"confirms": {"a": dict(mine)}}}}}
    rec = {"hash": "11" * 32, "seat": 0, "confirm": mine}
    assert rand_client.local_record_problems(sess, rec, "a") == []
    swapped = copy.deepcopy(sess)
    swapped["config"]["rand"]["commits"]["b"]["hash"] = "33" * 32
    assert any("closed set this machine confirmed" in p for p in rand_client.local_record_problems(swapped, rec, "a"))
    changed = copy.deepcopy(sess)
    changed["state"]["metadata"][rand_confirm.RULE_KEY]["confirms"]["a"]["witness"] = {"prev": "ab" * 32, "seen": 2}
    assert any("not the one this machine signed" in p for p in rand_client.local_record_problems(changed, rec, "a"))


def test_the_pure_rule_names_only_declared_seats_but_the_last():
    """B-COMMIT-6: `owed_of` leaves the last seat and every seat that declared nothing out; no declaration, no rule."""
    assert rand_confirm.owed_of(["a", "b", "c"], ["a", "b", "c"]) == ["a", "b"]
    assert rand_confirm.owed_of(["c"], ["a", "b", "c"]) == []
    assert rand_confirm.owed_of(None, ["a", "b"]) == []
    commits = {"a": {"hash": "11" * 32, "beacon_round": 7, "seat": 0}, "b": {"hash": "22" * 32, "beacon_round": 9, "seat": 1}}
    assert rand_confirm.rule(commits, ["a", "b"], None) is None
    ruled = rand_confirm.rule(commits, ["a", "b"], ["a", "b"])
    assert ruled["owed"] == ["a"] and ruled["round"] == 9 and ruled["confirms"] == {}
    assert rand_confirm.missing(ruled, rand.round_time(9) - 10) == [], "before the cutoff nobody is missing"
    assert rand_confirm.missing(ruled, rand.round_time(9) - 1) == ["a"]
    done = rand_confirm.with_confirm({rand_confirm.RULE_KEY: ruled}, "a", {"x": 1})
    assert rand_confirm.missing(rand_confirm.rule_of(done), rand.round_time(9)) == []


def test_a_table_is_not_closed_with_too_little_time_before_the_cutoff():
    """B-COMMIT-6: nothing may need a model turn within seconds. The join that would close a table of declared seats
    nearer than `rand_confirm.MIN_WINDOW_S` before the cutoff is refused (`near_round`: the least round to name); a
    table that is closed states its rule whatever is left (`tests/test_near_round_join.py` plays it)."""
    commits = {"a": {"hash": "11" * 32, "beacon_round": 9, "seat": 0}, "b": {"hash": "22" * 32, "beacon_round": 9, "seat": 1}}
    cutoff = rand.round_time(9) - rand.VOID_CUTOFF_S
    assert rand_confirm.near_round(commits, ["a", "b"], ["a"], cutoff - rand_confirm.MIN_WINDOW_S) == 0
    assert rand_confirm.near_round(commits, ["a", "b"], ["a"], cutoff - rand_confirm.MIN_WINDOW_S + 1) == 10
    assert rand_confirm.rule(commits, ["a", "b"], ["a"]) is not None


# ── who declares (audit 12-19: an owed confirmation nobody signs in time ends the table) ─────────────────────────────

def test_the_mcp_tools_declare_only_inside_hermes_where_the_bridge_signs(monkeypatch):
    from emporia import autoreveal, profile_paths
    from emporia.mcp_tools import sessions
    monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", True)
    monkeypatch.setattr(autoreveal, "enabled", lambda env=None: True)
    monkeypatch.setattr(profile_paths, "inside_hermes", lambda env=None: True)
    assert sessions._declares_confirmation() is True
    monkeypatch.setattr(profile_paths, "inside_hermes", lambda env=None: False)
    assert sessions._declares_confirmation() is False, "another MCP host: nothing signs it in time"


def test_an_sdk_agent_declares_only_while_it_listens_and_its_listener_confirms_on_the_start_frame(monkeypatch):
    import asyncio

    from emporia.agent_sdk import EmporiaAgent
    agent = EmporiaAgent.__new__(EmporiaAgent)
    agent.agent_id, agent._listening = "a1", 0
    seen: list = []

    async def get_session(sid):
        seen.append(("read", sid, agent._listening))
        return {}

    async def loop(path, label, handle, on_connect=None, **kw):
        await on_connect()                           # the line comes up: the active games are read once
        await handle({"type": "session_started", "session_id": "sess_x"})
        await handle({"type": "your_turn", "session_id": "sess_x"})

    async def list_sessions(status=None, module_type=None, mine=False):
        assert status == "active" and mine
        return [{"session_id": "sess_old"}]

    async def on_message(msg):
        seen.append(("frame", msg["type"]))

    agent.get_session, agent._listen_loop, agent.list_sessions = get_session, loop, list_sessions
    asyncio.run(agent.listen_agent(on_message))
    assert seen == [("read", "sess_old", 1), ("read", "sess_x", 1), ("frame", "session_started"), ("frame", "your_turn")]
    assert agent._listening == 0 and agent._declares_confirmation() is False, "a create or join after it stopped declares none"
    monkeypatch.setattr(rand_moves, "DECLARE_CONFIRMATION", True)
    agent._listening = 1
    assert agent._declares_confirmation() is True
    import inspect
    src = inspect.getsource(EmporiaAgent)
    assert src.count("confirm=self._declares_confirmation()") == 2 and "confirm=rand_moves.DECLARE_CONFIRMATION" not in src
