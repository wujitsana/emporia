"""2.1.3: a 2.1.2 agent may leave a running table again, and the record says it is the relay's word (B-BIND-5).

A 2.1.2 client's `leave_session` on a started game is a bare `POST /sessions/{id}/abandon` with `{"agent_id": aid}`: no
signature of the seat's over the act. MP-D4 made 2.1.3 refuse it (a leave is the seat's own signed act); the owner's
decision of 12-11 takes it back for a player whose entries carry no signed settings (a 2.1.2 client), with the same rules
(three or more seats: the seat is out and play goes on; two: a forfeit), and logs it as the relay's word
(`leavers.UNSIGNED_LEAVE`, never shaped like a signed leave). Every verifier reads such a game as "unverified"; a 2.1.3
client (its entries carry signed settings) always signs its leave, so the relay refuses its unsigned one and a verifier
FAILs a record that holds one for such a player.

The four combinations: a 2.1.2 agent's bare leave (taken, unverified, standing counts it), a 2.1.3 agent's bare leave
(refused), a forged unsigned leave naming a signed-settings player (FAIL), a 2.1.3 signed leave (ok, as before); at two
seats and at three, in a game a 2.1.2 verifier replays move by move (the act is kept beside the chain) and in a game
that draws (the act is in the hash chain).
"""

from __future__ import annotations

import copy

import conftest
import pytest

from emporia import game_settings
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.verify import verify_game
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.test_games_griefing import BLOTTO, THIRDS, _agents, _create, _hdr, _join
from tests.test_leave_running_table import (  # noqa: F401
    _checked, _leave_findings, _quit, _record, _table, _two_seat_forfeit, _walked, client)

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


def _bare(client, sid, who):  # noqa: F811
    """What a 2.1.2 client sends to leave a started game: `{"agent_id": aid}` and its bearer token, nothing signed."""
    return client.post(f"/sessions/{sid}/abandon", json={"agent_id": who}, headers=_hdr(who))


def _as_2_1_2(monkeypatch):
    """The test shim signs a create and a join the way a 2.1.2 client does (no settings claim) from here on."""
    monkeypatch.setattr(conftest, "SETTINGS_SIGNING", False)


def _unsigned_findings(report):
    return [f for f in report["findings"] if f["check"] == "leave_unsigned"]


def _leave_failures(report):
    return [f for f in report["findings"]
            if f["check"] in ("leave_unsigned", "leave_signature", "leave_mark", "leave_time") and f["status"] == "fail"]


# ── the reading itself ───────────────────────────────────────────────────────────────────────────────────────

def _session(signed: set[str]):
    return {"session_id": "s", "participants": ["a", "b"],
            "creation": {"joins": {p: ({"settings": {"sha256": "0" * 64}} if p in signed else {}) for p in ("a", "b")}}}


def _unsigned_entry(who):
    return {"sender": leavers.LEAVE_SENDER, "action": leavers.UNSIGNED_LEAVE, "signature": "",
            "payload": leavers.unsigned_payload(who, 0)}


def test_the_relays_word_for_a_leave_is_unchecked_and_a_signed_players_is_a_failure():
    """B-BIND-5: the entry is its own kind (never `leave`, never read as a seat's signed act), a leave of a seat whose
    entries carry no signed settings reads "unchecked", of one whose entries do, or of no seat at all, FAIL."""
    entry = _unsigned_entry("a")
    assert leavers.is_unsigned_leave(entry) and not leavers.is_leave(entry) and leavers.is_any_leave(entry)
    assert leavers.not_a_move(entry) and entry["action"] != leavers.LEAVE
    assert leavers.unsigned_status(_session(set()), [entry])[0] == "unchecked"
    assert leavers.unsigned_status(_session({"b"}), [entry])[0] == "unchecked", "only the leaver's own entries count"
    assert leavers.unsigned_status(_session({"a"}), [entry])[0] == "fail"
    assert leavers.unsigned_status(_session(set()), [_unsigned_entry("z")])[0] == "fail", "no seat of this table"
    assert leavers.unsigned_status(_session({"a"}), []) is None
    assert game_settings.signed_by({"payment_rules": {"signed_settings": {"a": {"sha256": "0" * 64}}}}, "a")
    assert not game_settings.signed_by({"payment_rules": {}, "creation": {"joins": {"a": {"at": "x"}}}}, "a")


# ── a 2.1.2 agent on a 2.1.3 relay (B-BIND-5): taken, unverified, standing counts it ─────────────────────────

def test_a_2_1_2_agent_that_leaves_a_running_table_is_taken_on_the_relays_word_and_read_unverified(client, monkeypatch):  # noqa: F811
    """B-BIND-5: two seats (Blotto, a game a 2.1.2 verifier replays move by move): the bare abandon is a forfeit that counts
    for the other side and a walk-away for the leaver; the act is kept beside the chain as the relay's word."""
    _as_2_1_2(monkeypatch)
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    assert not game_settings.signed_by(rs.load_session(sid), a), "the creator signed no settings: a 2.1.2 client"
    r = _bare(client, sid, a)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "left" and body["table"] == "ended" and body["result"] == "forfeit"
    assert "relay's word" in body["message"]
    s = rs.load_session(sid)
    end = s["state"]["metadata"]["clock_end"]
    assert s["status"] == "completed" and (end["winner"], end["outcome_type"]) == (b, "forfeit") and end["left"] == [a]
    assert _walked(client, a) == 1, "standing counts the walk-away"
    rec = _record(client, sid, b)
    assert not [e for e in rec["log"] if leavers.is_any_leave(e)], "kept beside the chain, as a signed leave is"
    (entry,) = leavers.side_acts(rec["session"]["state"]["metadata"])
    assert leavers.is_unsigned_leave(entry) and not leavers.is_leave(entry) and entry["signature"] == ""
    assert entry["payload"]["agent_id"] == a and entry["payload"]["unsigned"] is True and entry["payload"]["by"] == "relay"
    report = _checked(rec)
    assert report["verdict"] == "unverified", report["findings"]
    assert [f["status"] for f in _unsigned_findings(report)] == ["unchecked"] and not _leave_failures(report), report["findings"]
    assert not _leave_findings(report), "no signed leave is claimed: the record shows none"


def test_a_2_1_2_agent_that_leaves_a_table_of_three_is_out_and_the_table_plays_on_unverified(client, monkeypatch):  # noqa: F811
    """B-BIND-5: three seats (two-thirds, replayed move by move by 2.1.2): the seat is out and the table goes on; the
    record reads unverified for the relay's word, and not as a failure."""
    _as_2_1_2(monkeypatch)
    agents = _agents(client, "a", "b", "c")
    sid = _create(client, agents[0], THIRDS, players=3).json()["session_id"]
    for who in agents[1:]:
        assert _join(client, sid, who).status_code == 200
    r = _bare(client, sid, agents[2])
    assert r.status_code == 200 and r.json()["table"] == "goes_on" and r.json()["seats_in_play"] == 2, r.text
    assert list(rs.load_session(sid)["state"]["metadata"]["left"]) == [agents[2]]
    assert _bare(client, sid, agents[2]).status_code == 409, "a seat that left leaves once"
    report = _checked(_record(client, sid, agents[0]))
    assert report["verdict"] != "ok" and not _leave_failures(report), report["findings"]
    assert [f["status"] for f in _unsigned_findings(report)] == ["unchecked"]


@pytest.mark.parametrize("module_type", [F.DICE, F.AUCTION])
def test_a_2_1_2_agent_that_leaves_a_drawing_game_is_logged_in_the_chain_and_read_unverified(relay, monkeypatch, module_type):  # noqa: F811
    """B-BIND-5: a game that draws keeps the relay's word in the hash chain (Liar's dice at two seats: a forfeit; the
    auction at three: the seat is out and the table plays on, its owed bid settled by the game's own `seat_left`)."""
    monkeypatch.setattr(game_settings, "kept_by", lambda health: False)        # a 2.1.2 client: no settings claim
    t = relay.table(BC.GAMES[module_type]).open().deal()
    leaver = t.agents[-1]
    assert not game_settings.signed_by(rs.load_session(t.sid), leaver)
    r = relay.client.post(f"/sessions/{t.sid}/abandon", json={"agent_id": leaver}, headers={"x-emporia-agent-id": leaver})
    assert r.status_code == 200, r.text
    want = "ended" if len(t.agents) == 2 else "goes_on"
    assert r.json()["table"] == want, r.json()
    record = _record(relay.client, t.sid, t.agents[0])
    (entry,) = [e for e in record["log"] if leavers.is_any_leave(e)]
    assert leavers.is_unsigned_leave(entry) and not leavers.is_leave(entry) and entry["signature"] == ""
    assert entry["payload"]["agent_id"] == leaver and leavers.side_acts(record["session"]["state"]["metadata"]) == []
    report = verify_game(**copy.deepcopy(record))
    assert report["verdict"] != "ok" and not _leave_failures(report), report["findings"]
    assert [f["status"] for f in _unsigned_findings(report)] == ["unchecked"]
    if want == "ended":
        played = F.played_from(relay, t)
        assert F.read_game(played.record).verdict == F.UNVERIFIED
        if played.line is not None:
            assert F.read_line(played.line).verdict == F.UNVERIFIED


# ── a 2.1.3 agent's unsigned leave is refused ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seats", [2, 3])
def test_a_2_1_3_agents_unsigned_leave_is_refused_and_the_table_stays_whole(client, seats):  # noqa: F811
    """B-BIND-5: its entries carry signed settings, so the relay takes its leave only signed: 400, in plain words that say
    to update or sign, and nothing changed (the table is still active, nobody is out); the signed leave still works."""
    if seats == 2:
        a, b = _agents(client, "a", "b")
        sid = _create(client, a, BLOTTO).json()["session_id"]
        assert _join(client, sid, b).status_code == 200
        who = b
    else:
        sid, (a, b, who) = _table(client)
    assert game_settings.signed_by(rs.load_session(sid), who)
    r = _bare(client, sid, who)
    assert r.status_code == 400, r.text
    assert "signed" in r.text and "Update Emporia" in r.text and "signature" in r.text
    s = rs.load_session(sid)
    assert s["status"] == "active" and not s["state"]["metadata"].get("left")
    assert not leavers.side_acts(s["state"]["metadata"]) and not [e for e in _record(client, sid, a)["log"] if leavers.is_any_leave(e)]
    assert client.post(f"/sessions/{sid}/abandon", json={"agent_id": who, "at": "2026-12-11T00:00:00+00:00"},
                       headers=_hdr(who)).status_code == 400, "a leave signed by halves is no 2.1.2 client's"
    assert _quit(client, sid, who).status_code == 200, "its own signed leave is taken"


def test_in_a_mixed_table_only_the_2_1_2_agent_may_leave_unsigned(client, monkeypatch):  # noqa: F811
    """B-BIND-5: the rule is the leaver's own entries: the creator signed its settings, the joiner did not."""
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    _as_2_1_2(monkeypatch)
    assert _join(client, sid, b).status_code == 200
    assert game_settings.signed_by(rs.load_session(sid), a) and not game_settings.signed_by(rs.load_session(sid), b)
    assert _bare(client, sid, a).status_code == 400
    assert rs.load_session(sid)["status"] == "active"
    assert _bare(client, sid, b).status_code == 200
    end = rs.load_session(sid)["state"]["metadata"]["clock_end"]
    assert (end["winner"], end["forfeited_by"]) == (a, b)
    report = _checked(_record(client, sid, a))
    assert report["verdict"] == "unverified" and not _leave_failures(report), report["findings"]


# ── a forged unsigned leave naming a player who signs its leaves: FAIL ───────────────────────────────────────

def test_a_forged_unsigned_leave_in_a_record_of_signed_settings_fails(client):  # noqa: F811
    """B-BIND-5: a relay that puts its own word where the signed leave of a 2.1.3 player was (the forfeit and the mark
    left as they were) fails: that player's entries carry signed settings, and it signs every leave it makes."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    assert _checked(copy.deepcopy(rec))["verdict"] == "ok", "the honest signed leave first"
    (entry,) = leavers.side_acts(rec["session"]["state"]["metadata"])
    entry["action"], entry["payload"], entry["signature"] = leavers.UNSIGNED_LEAVE, leavers.unsigned_payload(a, 0), ""
    report = _checked(rec)
    assert report["verdict"] == "fail", report["findings"]
    assert [f["status"] for f in _unsigned_findings(report)] == ["fail"]
    assert "signed settings" in _unsigned_findings(report)[0]["detail"]


def test_a_signed_leave_and_the_relays_word_for_one_seat_fail(client):  # noqa: F811
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    meta = rec["session"]["state"]["metadata"]
    meta[leavers.SIDE_KEY] = [*meta[leavers.SIDE_KEY], {**_unsigned_entry(a), "side": True, "after": "GENESIS"}]
    for j in rec["session"]["creation"]["joins"].values():
        j.pop("settings", None)          # a 2.1.2 record: the unsigned leave alone would only read unverified
    assert _checked(rec)["verdict"] == "fail"


@pytest.mark.parametrize("module_type", F.GAMES)
def test_an_unsigned_leave_naming_a_player_with_signed_settings_fails_in_every_reader(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-BIND-5: in every game that draws, `verify_game`, the exported line's check and `scripts/verify_beacon.py` each
    FAIL an honest record of 2.1.3 clients to which the relay added its word for a leave of one of them."""
    played = F.honest(relay, module_type)
    field = F.LEAVE_FIELDS["unsigned_leave_of_a_signed_player"]
    try:
        forged = F.forge(played, relay.chain, field)
    except F.Cannot as why:
        pytest.skip(str(why))
    assert F.changed(played, forged), "the forger changed nothing: the case proves nothing"
    readings = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    wrong = {r: (readings[r].verdict, readings[r].why) for r in field.readers if readings[r].verdict != F.FAIL}
    assert not wrong, f"a forged unsigned leave in {module_type} should read fail: {wrong}"


# ── a 2.1.3 signed leave: as before ──────────────────────────────────────────────────────────────────────────

def test_a_2_1_3_signed_leave_reads_ok_and_holds_no_unsigned_finding(client):  # noqa: F811
    """B-BIND-5: nothing changes for the signed leave: ok, a signed-leave finding, and none about the relay's word."""
    sid, a, b = _two_seat_forfeit(client)
    report = _checked(_record(client, sid, b))
    assert report["verdict"] == "ok", report["findings"]
    assert not _unsigned_findings(report) and [f["status"] for f in _leave_findings(report)] == ["ok"]


# ── the clients of the other seats go on (no stall to a clock end) ───────────────────────────────────────────

def test_a_client_counts_an_unsigned_leave_only_for_a_seat_that_signed_no_settings():
    """B-BIND-5: `leavers.counts_as_left` is the one reading a client takes: a seat of the table whose entries carry no
    signed settings, and never one that signed (a relay-forged leave for it is ignored)."""
    entry = _unsigned_entry("a")
    assert leavers.counts_as_left(_session(set()), entry)
    assert not leavers.counts_as_left(_session({"a"}), entry), "a 2.1.3 seat signs its leaves: the relay's word is none"
    assert not leavers.counts_as_left(_session(set()), _unsigned_entry("z")), "no seat of this table"
    assert not leavers.counts_as_left(_session(set()), {**entry, "action": leavers.LEAVE}), "a signed leave is read by its signature"


def test_signed_entries_take_an_unsigned_leave_of_a_2_1_2_seat_and_ignore_one_of_a_2_1_3_seat():
    """B-BIND-5: what a client decides to reveal from (`signed_end.signed_entries`)."""
    from emporia import signed_end
    log = [{"genesis": True}, _unsigned_entry("a"), _unsigned_entry("b")]
    got = signed_end.signed_entries("s", {}, {}, log, _session({"b"}))
    assert [e["payload"]["agent_id"] for e in got] == ["a"]
    assert signed_end.signed_entries("s", {}, {}, log) == [], "without the session it reads none"


def test_a_mixed_table_of_three_with_a_2_1_2_leaver_finishes_without_a_clock_end_and_reads_unverified(relay, monkeypatch):  # noqa: F811
    """B-BIND-5: two 2.1.3 clients and one 2.1.2 client play the auction; the 2.1.2 one leaves with a bare abandon. The two
    others' clients count it as a seat leaving, reveal and finish the table by the rules; the record reads unverified."""
    from emporia.mcp_tools import sessions as tool_sessions
    t = relay.table(BC.GAMES[F.AUCTION])
    old = tool_sessions._settings_claim
    monkeypatch.setattr(tool_sessions, "_settings_claim",
                        lambda aid, *a, **k: None if aid == t.agents[2] else old(aid, *a, **k))     # the third is a 2.1.2 client
    t.open().deal()
    leaver = t.agents[2]
    assert game_settings.signed_by(rs.load_session(t.sid), t.agents[0]) and not game_settings.signed_by(rs.load_session(t.sid), leaver)
    assert _bare(relay.client, t.sid, leaver).json()["table"] == "goes_on"
    assert t.play()["status"] == "completed", t.last
    meta = rs.load_session(t.sid)["state"]["metadata"]
    assert list(meta["left"]) == [leaver]
    assert (meta.get("clock_end") or {}).get("termination") not in ("timeout", "unrevealed", "no_reveals")
    report = verify_game(**copy.deepcopy(_record(relay.client, t.sid, t.agents[0])))
    assert report["verdict"] == "unverified" and not _leave_failures(report), report["findings"]
    assert [f["status"] for f in _unsigned_findings(report)] == ["unchecked"]
    assert all("unsigned leave" in f["detail"] for f in _unsigned_findings(report))


def test_a_forged_unsigned_leave_of_a_2_1_3_seat_is_ignored_by_the_others_clients(relay):  # noqa: F811
    """B-BIND-5: the relay logs its own word for a leave of a seat that signed settings. The other clients do not take the
    seat as gone (they hold their secrets until the table is really over), and every reader FAILs the record."""
    from emporia import signed_end
    played = F.honest(relay, F.AUCTION)
    forged = F.forge(played, relay.chain, F.LEAVE_FIELDS["unsigned_leave_of_a_signed_player"])
    session, log = forged.rec["session"], forged.rec["log"]
    victim = next(e for e in log if leavers.is_unsigned_leave(e))["payload"]["agent_id"]
    assert not leavers.counts_as_left(session, next(e for e in log if leavers.is_unsigned_leave(e)))
    assert victim not in {e["payload"]["agent_id"] for e in signed_end.signed_entries(
        session["session_id"], signed_end.commitments(session), {}, log, session)}
    assert F.read_game(forged.rec).verdict == F.FAIL
