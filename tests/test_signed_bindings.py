"""Signed bindings (2.1.3): what an answer names, and what a leave signs, on the real round rules.

The relay is untrusted, alone or with one player. Before this, a Bargain `accept`, a `decline` and a Liar's dice `liar`
bound nothing but a step number, a leave signed at a waiting table replayed as a forfeit of a running one, and the mark
a relay wrote beside a real leave (Tesseract's round) decided a result nobody signed. Now an answer names the offer or
the bid it answers (the client fills it in), a leave of a running table signs that it ran and its step, and the verifier
recomputes every field of a mark from them. A 2.1.2 client's answers and leaves still work and read "unverified".

Spec rules: B-BIND-1 (answers), B-BIND-2 (a leave after its join), B-BIND-3 (the v2 leave), B-BIND-4 (the marks).
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest

from emporia import identity, wire
from emporia.game_kit import leavers
from emporia.module_sdk import SessionState
from emporia.modules import bargain as B
from emporia.modules import liars_dice as LD
from emporia.modules import tesseract as TS
from emporia.verify import verify_game
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.emporia_helpers import _leave_body, _leave_body_v2, _stable_of
from tests.test_games_griefing import BLOTTO, THIRDS, _agents, _create, _hdr, _join
from tests.test_leave_running_table import _checked, _quit, _rechain, _record, _table, _two_seat_forfeit, client  # noqa: F401

pytestmark = pytest.mark.real_beacon


def _resign(entry: dict, sid: str) -> None:
    """The player's own signature over a logged move as it now reads (what a relay with one player can have made)."""
    body = wire.signed_action_payload(entry.get("stable_id", ""), entry["action"], entry["payload"],
                                      entry.get("rationale", ""), sid, entry["step_number"], say=entry.get("say", ""),
                                      model_commit=entry.get("model_commit", ""), say_tags=entry.get("say_tags"))
    entry["signature"] = identity.sign(body, entry["sender"])


def _read(record: dict) -> dict:
    return verify_game(**copy.deepcopy(record))


def _failures(report: dict, text: str) -> list[dict]:
    return [f for f in report["findings"] if f["status"] == "fail" and text in f["detail"]]


# ── B-BIND-1: an answer names what it answers ───────────────────────────────────────────────────────────────

def test_the_client_fills_in_what_an_accept_a_decline_and_a_call_of_liar_answer():
    """B-BIND-1: the agent types nothing; the payload a client signs names the offer or bid on the table it saw."""
    offer = {"n": 2, "by": "a", "allocation": {"a": {"silk": 2, "spice": 0, "amber": 1}, "b": {"silk": 1, "spice": 2, "amber": 0}}}
    mod = B.BargainModule()
    for action in ("accept", "decline"):
        filled = mod.fill_move(action, {}, {"offers": [{**offer, "n": 1}, offer]}, 0.0)
        assert filled == {"offer": 2, "offer_sha256": B.stored_offer_digest(offer)}
    assert mod.fill_move("accept", {"offer": 1, "offer_sha256": "x"}, {"offers": [offer]}, 0.0) == {"offer": 1, "offer_sha256": "x"}
    assert mod.fill_move("accept", {}, {"offers": []}, 0.0) == {}, "nothing on the table: the relay says so"
    assert mod.fill_move("offer", {"keep": {}}, {"offers": [offer]}, 0.0) == {"keep": {}}
    bid = {"n": 3, "by": "b", "quantity": 4, "face": 5}
    assert LD.LiarsDiceModule().fill_move("liar", {}, {"bids": [bid]}, 0.0) == {"bid": 3, "quantity": 4, "face": 5}
    assert LD.LiarsDiceModule().fill_move("bid", {"quantity": 5, "face": 5}, {"bids": [bid]}, 0.0) == {"quantity": 5, "face": 5}


def test_the_relay_refuses_an_answer_that_names_another_offer_and_takes_one_that_names_nothing():
    """B-BIND-1, B-N1-1: a mismatch is refused; an answer without a name (a 2.1.2 client's) is taken as it always was."""
    offer = {"n": 2, "by": "a", "allocation": {"a": {"silk": 2, "spice": 0, "amber": 1}, "b": {"silk": 1, "spice": 2, "amber": 0}}}
    good = {"offer": 2, "offer_sha256": B.stored_offer_digest(offer)}
    assert B.answer_problem(offer, good) == "" and B.answer_problem(offer, {}) == "" and B.answer_problem(offer, None) == ""
    assert "offer 1" in B.answer_problem(offer, {**good, "offer": 1})
    assert B.answer_problem(offer, {"offer": 2}), "a number without its digest is no name"
    other = {**offer, "allocation": {"a": {"silk": 3, "spice": 0, "amber": 1}, "b": {"silk": 0, "spice": 2, "amber": 0}}}
    assert B.answer_problem(offer, {"offer": 2, "offer_sha256": B.stored_offer_digest(other)})
    bid = {"n": 3, "by": "b", "quantity": 4, "face": 5}
    assert LD.call_problem(bid, {"bid": 3, "quantity": 4, "face": 5}) == "" and LD.call_problem(bid, {}) == ""
    assert LD.call_problem(bid, {"bid": 3, "quantity": 5, "face": 5}) and LD.call_problem(bid, {"bid": 2, "quantity": 4, "face": 5})


def test_an_honest_answer_names_what_the_log_holds_before_it_and_an_old_one_reads_unbound():
    """B-BIND-1: the verifier's reading of a log: a name that matches is nothing to say, one that does not is a failure,
    none is "unbound" (unverified, never a failure)."""
    offer = {"type": "offer", "action": "offer", "sender": "a", "payload": {"keep": {"silk": 2, "spice": 0, "amber": 1}}}
    digest = B.offer_digest(1, offer["payload"]["keep"], None)
    mod = B.BargainModule()
    accept = {"action": "accept", "sender": "b", "payload": {"offer": 1, "offer_sha256": digest}}
    assert mod.binding_problem({}, [offer, accept]) == ("", "")
    assert mod.binding_problem({}, [offer, {**accept, "payload": {}}])[0] == ""
    assert "names no offer" in mod.binding_problem({}, [offer, {**accept, "payload": {}}])[1]
    swapped = {**offer, "payload": {"keep": {"silk": 3, "spice": 0, "amber": 1}}}
    assert "swapped" in mod.binding_problem({}, [swapped, accept])[0]
    assert "swapped" in mod.binding_problem({}, [accept])[0], "an answer to an offer that is not in the log"
    bids = [{"action": "bid", "sender": "a", "payload": {"quantity": 2, "face": 3}},
            {"action": "bid", "sender": "b", "payload": {"quantity": 3, "face": 3}}]
    call = {"action": "liar", "sender": "a", "payload": {"bid": 2, "quantity": 3, "face": 3}}
    dice = LD.LiarsDiceModule()
    assert dice.binding_problem({}, [*bids, call]) == ("", "")
    assert "swapped" in dice.binding_problem({}, [bids[0], {**bids[1], "payload": {"quantity": 4, "face": 3}}, call])[0]
    assert "names no bid" in dice.binding_problem({}, [*bids, {**call, "payload": {}}])[1]


def _resign_answer(played, kind: str):
    """Forge the way the review does: the player who made the offer or the bid signs another at the same step, the
    stored game and the log follow it, the hash chain is made again. Returns the record."""
    rec, sid = played.record, played.sid
    rec["receipts"] = []
    log = rec["log"]
    data = rec["session"]["state"]["data"]
    if kind == "bargain":
        answer = next(e for e in log if e.get("action") in ("accept", "decline"))
        n = answer["payload"]["offer"]
        entry = [e for e in log if e.get("action") == "offer"][n - 1]
        keep = dict(entry["payload"]["keep"])
        good = next(g for g in sorted(keep) if keep[g] > 0)
        keep[good] -= 1
        entry["payload"]["keep"] = keep
        offer = data["offers"][n - 1]
        other = next(a for a in offer["allocation"] if a != offer["by"])
        pool = B._as_vec(data["pool"])
        offer["allocation"] = {offer["by"]: B._as_dict(B._as_vec(keep)), other: B._as_dict(B.rest(pool, B._as_vec(keep)))}
    else:
        answer = next(e for e in log if e.get("action") == "liar")
        n = answer["payload"]["bid"]
        entry = [e for e in log if e.get("action") == "bid"][n - 1]
        entry["payload"]["quantity"] += 1
        data["bids"][n - 1]["quantity"] = entry["payload"]["quantity"]
    _resign(entry, sid)
    F.rechain(log)
    return rec


def test_an_accept_moved_to_another_offer_by_a_swapped_step_fails(relay):  # noqa: F811
    """B-BIND-1: the review's forgery. A accepted B's offer; B signs another offer for the same step, the relay puts it
    in the log and the state and chains again. Every signature holds and the steps are consecutive; A's signed accept
    names the offer it accepted, and the log no longer holds that one."""
    played = F.honest(relay, F.BARGAIN)
    answer = next(e for e in played.record["log"] if e.get("action") in ("accept", "decline"))
    assert {"offer", "offer_sha256"} <= set(answer["payload"]), "the client's tools sign what they answer"
    assert not _failures(_read(played.record), ""), "the honest record first"
    report = _read(_resign_answer(played, "bargain"))
    assert report["verdict"] == "fail" and _failures(report, "swapped after it was answered"), report["findings"]


def test_a_liar_moved_to_another_bid_fails(relay):  # noqa: F811
    """B-BIND-1: B signs another bid at the step A called; A's signed call names the bid it called."""
    played = F.honest(relay, F.DICE)
    call = next(e for e in played.record["log"] if e.get("action") == "liar")
    assert {"bid", "quantity", "face"} <= set(call["payload"])
    report = _read(_resign_answer(played, "dice"))
    assert report["verdict"] == "fail" and _failures(report, "swapped after it was called"), report["findings"]


@pytest.mark.parametrize(("module_type", "kind", "text"), [(F.BARGAIN, "bargain", "names no offer"),
                                                           (F.DICE, "dice", "names no bid")])
def test_a_2_1_2_clients_answer_without_a_name_still_plays_and_reads_unverified(relay, module_type, kind, text):  # noqa: F811
    """B-BIND-1, B-N1-4: an accept or a call of liar that names nothing is what a 2.1.2 client signs. The log holds it, the
    record reads "unverified" (the relay could have swapped what it answers), and never "fail" or "ok"."""
    played = F.honest(relay, module_type)
    rec = played.record
    rec["receipts"] = []
    answer = next(e for e in rec["log"] if e.get("action") in ("accept", "decline", "liar"))
    answer["payload"] = {}
    _resign(answer, played.sid)
    F.rechain(rec["log"])
    report = _read(rec)
    assert report["verdict"] == "unverified", report["findings"]
    assert any(f["status"] == "unchecked" and text in f["detail"] for f in report["findings"])


# ── B-BIND-2: a leave is later than its seat's join ─────────────────────────────────────────────────────────

def _the_leave(rec: dict) -> dict:
    return next(e for e in rec["log"] if e.get("action") == "leave")


def test_an_old_waiting_table_leave_replayed_as_a_forfeit_fails(client):  # noqa: F811
    """B-BIND-2: the review's forgery. The seat once left this table while it waited and joined again; the relay kept that
    signature, puts it in the log of the table that started and names a forfeit. The leave is signed before the join
    that seated the player: it is a leave of a table that was still waiting."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    assert _checked(copy.deepcopy(rec))["verdict"] == "ok", "the honest leave first"
    joined = wire.when_of(rec["session"]["creation"]["joins"][a]["at"])
    old = (joined - timedelta(hours=1)).isoformat()
    entry = _the_leave(rec)
    entry["payload"] = leavers.leave_payload(a, _stable_of(a), old, 0)         # a v1 leave: what a waiting table signs
    entry["signature"] = identity.sign(wire.signed_session_leave_payload(sid, _stable_of(a), old), a)
    _rechain(rec["log"])
    report = _checked(rec)
    assert report["verdict"] == "fail" and any(f["check"] == "leave_time" and f["status"] == "fail"
                                               for f in report["findings"]), report["findings"]


def test_a_leave_with_no_signed_join_to_place_it_after_reads_unverified(client):  # noqa: F811
    """B-BIND-2: a record that carries no signed join cannot show the leave was not signed at a waiting table."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    rec["session"]["creation"]["joins"].pop(a)
    report = _checked(rec)
    assert report["verdict"] != "ok" and any(f["check"] == "leave_time" and f["status"] == "unchecked"
                                             for f in report["findings"]), report["findings"]


# ── B-BIND-3: the v2 leave signs that the table ran, and its step ───────────────────────────────────────────

def test_a_v2_leave_of_a_running_table_is_taken_logged_with_its_step_and_verifies(client):  # noqa: F811
    """B-BIND-3: the relay takes the leave that signs the step; the log holds `running` and the step; the verdict is ok."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    assert _the_leave(rec)["payload"]["running"] is True and _the_leave(rec)["payload"]["step"] == 0
    report = _checked(rec)
    assert report["verdict"] == "ok", report["findings"]


def test_a_v2_leave_signed_at_another_step_than_its_place_fails(client):  # noqa: F811
    """B-BIND-3: a v2 leave is the seat's own signature, and signs the step it saw. Logged at a place the table stood at
    another step, it is an old leave put in the wrong place: it fails."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    at = _the_leave(rec)["payload"]["at"]
    entry = _the_leave(rec)
    entry["payload"] = leavers.leave_payload(a, _stable_of(a), at, 3, running=True)
    entry["signature"] = identity.sign(wire.signed_session_leave_v2_payload(sid, _stable_of(a), at, 3), a)
    _rechain(rec["log"])
    report = _checked(rec)
    assert report["verdict"] == "fail" and any(f["check"] == "leave_step" and f["status"] == "fail"
                                               for f in report["findings"]), report["findings"]


def test_a_v2_leave_with_its_step_or_running_taken_out_does_not_verify(client):  # noqa: F811
    """B-BIND-3: the step and `running` are signed: a relay that strips them to read the leave as a v1 one has a signature
    that is not the player's."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    entry = _the_leave(rec)
    entry["payload"] = {k: v for k, v in entry["payload"].items() if k != "running"}
    _rechain(rec["log"])
    report = _checked(rec)
    assert report["verdict"] == "fail" and any(f["check"] == "leave_signature" and f["status"] == "fail"
                                               for f in report["findings"])


def test_the_relay_takes_a_leave_only_at_the_step_it_signed_and_only_for_a_table_that_started(client):  # noqa: F811
    """B-BIND-3: a leave that signs another step than the table stands at is refused, the table untouched; a step signed
    for a table that is still waiting is refused; a step with the plain signature is not the player's."""
    sid, (a, b, c) = _table(client)
    step = client.get(f"/sessions/{sid}", headers=_hdr(c)).json()["step_number"]
    stale = client.post(f"/sessions/{sid}/abandon", json=_leave_body_v2(sid, c, step + 5), headers=_hdr(c))
    assert stale.status_code == 409, stale.text
    assert "left" not in (client.get(f"/sessions/{sid}", headers=_hdr(c)).json()["state"]["metadata"])
    plain = {**_leave_body(sid, c), "step": step}
    assert client.post(f"/sessions/{sid}/abandon", json=plain, headers=_hdr(c)).status_code == 403
    waiting_a, waiting_b, _ = _agents(client, "a", "b", "c")
    waiting = _create(client, waiting_a, THIRDS, players=3).json()["session_id"]
    assert _join(client, waiting, waiting_b).status_code == 200
    refused = client.post(f"/sessions/{waiting}/leave", json=_leave_body_v2(waiting, waiting_b, 0), headers=_hdr(waiting_b))
    assert refused.status_code == 400, refused.text


def test_a_2_1_2_clients_plain_leave_still_takes_the_seat_out_and_reads_as_much_as_it_signs(client):  # noqa: F811
    """B-BIND-3, B-N1-4: the v1 leave a 2.1.2 client sends is taken, at two seats (a forfeit nothing in the mark decides:
    ok) and at three (the mark that puts the seat out is not recomputable from a signed step: unverified, never fail)."""
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    assert client.post(f"/sessions/{sid}/abandon", json=_leave_body(sid, a), headers=_hdr(a)).status_code == 200
    assert _checked(_record(client, sid, b))["verdict"] == "ok"
    sid3, (x, y, z) = _table(client)
    assert client.post(f"/sessions/{sid3}/abandon", json=_leave_body(sid3, z), headers=_hdr(z)).status_code == 200
    report = _checked(_record(client, sid3, x))
    assert not [f for f in report["findings"] if f["status"] == "fail"], report["findings"]


# ── B-BIND-4: every field of a mark is recomputed ───────────────────────────────────────────────────────────

def _tesseract_table_left_late():
    """A three-seat Tesseract table where `c` left long after the round it was in closed on the clock, with the leave as
    a 2.1.3 client signs it; returns (session, log, the leave's payload, the mark the rules give)."""
    seats = ["a", "b", "c"]
    rnd = 10_000
    commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": rnd, "seat": i, "at": "x", "signature": "y"}
               for i, p in enumerate(seats)}
    mod = TS.TesseractModule()
    config = {"players": 3, "rand": {"scope": "s", "commits": commits}}
    state = mod.initial_state(seats, config)
    ts = TS._ts(state.data["phase_started_at"]) + 10_000_000
    at = datetime.fromtimestamp(ts, UTC).isoformat()
    honest = {"step": 0, **mod.seat_left(state, "c", ts)}
    assert honest["epoch"] == TS.EPOCHS + 1, "left after every round closed: the secrets phase"
    payload = leavers.leave_payload("c", "stable-c", at, 0, running=True)
    entry = {"sender": leavers.LEAVE_SENDER, "action": leavers.LEAVE, "payload": payload, "signature": "z"}
    session = {"session_id": "s", "module_type": TS.TesseractModule.MODULE_TYPE, "participants": seats, "config": config,
               "creation": {"joins": {}},
               "state": SessionState(data=state.data, current_agent="", step_number=0, metadata={"left": {"c": honest}}).to_dict()}
    return session, [entry], payload, honest


def test_a_tesseract_leave_mark_moved_to_epoch_1_fails():
    """B-BIND-4: the review's forgery. A seat really left in the secrets phase; the relay writes `epoch: 1` into its mark,
    so every push the seat made stops counting and the winner changes. The mark is recomputed from the signed step and
    time with the game's own `seat_left`: the stored one is not what it gives."""
    session, log, payload, honest = _tesseract_table_left_late()
    found = leavers._mark_findings(session, log, {"c": payload}, set())
    assert [(c, s) for c, s, _ in found] == [("leave_mark", "ok")], found
    session["state"]["metadata"]["left"]["c"] = {"step": 0, "epoch": 1}
    found = leavers._mark_findings(session, log, {"c": payload}, set())
    assert [(c, s) for c, s, _ in found] == [("leave_mark", "fail")], found
    session["state"]["metadata"]["left"]["c"] = {"step": 7, "epoch": honest["epoch"]}
    assert [s for _, s, _ in leavers._mark_findings(session, log, {"c": payload}, set())] == ["fail"], "the step too"
    session["state"]["metadata"]["left"]["c"] = {"step": 0}
    assert [s for _, s, _ in leavers._mark_findings(session, log, {"c": payload}, set())] == ["fail"], "a field left out"


def test_a_tesseract_mark_that_cannot_be_recomputed_from_a_signed_step_reads_unverified():
    """B-BIND-4: a v1 leave signs no step, so where in the game the seat left is the relay's word and so is the mark that
    decides Tesseract's result: unverified, until the record's leaves are all v2."""
    session, log, _, _ = _tesseract_table_left_late()
    found = leavers._mark_findings(session, log, {}, {"c"})
    assert [(c, s) for c, s, _ in found] == [("leave_mark", "unchecked")], found


def test_a_mark_that_depends_on_the_time_is_the_one_the_rules_give_at_the_signed_time_to_the_letter():
    """B-BIND-4: no window. The leave signs its time and the mark the leaving client read; the verifier takes the rules'
    mark at that time and nothing else, so a relay cannot pick the round a seat left in near a phase boundary."""
    session, log, payload, honest = _tesseract_table_left_late()
    signed = {**payload, "mark": {"epoch": honest["epoch"]}}
    log[0] = {**log[0], "payload": signed}
    assert [s for _, s, _ in leavers._mark_findings(session, log, {"c": signed}, set())] == ["ok"]
    near = {**signed, "mark": {"epoch": honest["epoch"] - 1}}          # one round off: a boundary the leaver was not at
    log[0] = {**log[0], "payload": near}
    assert [s for _, s, _ in leavers._mark_findings(session, log, {"c": near}, set())] == ["fail"], "the signed mark"
    log[0] = {**log[0], "payload": signed}
    session["state"]["metadata"]["left"]["c"] = {"step": 0, "epoch": honest["epoch"] - 1}
    assert [s for _, s, _ in leavers._mark_findings(session, log, {"c": signed}, set())] == ["fail"], "the stored mark"
    assert wire.signed_session_leave_v2_payload("s", "x", "t", 0, {"epoch": 6})["mark"] == {"epoch": 6}
    assert "mark" not in wire.signed_session_leave_v2_payload("s", "x", "t", 0, {}), "a game that keeps nothing signs none"


def test_the_relay_refuses_a_leave_whose_signed_mark_or_time_is_not_what_it_would_mark(client):  # noqa: F811
    """B-BIND-4: a v2 leave that signs a mark the rules do not give (here a field a game that keeps nothing never marks),
    or a time far from the relay's clock, is refused like a wrong step, the table untouched."""
    sid, (a, b, c) = _table(client)
    step = client.get(f"/sessions/{sid}", headers=_hdr(c)).json()["step_number"]
    at = datetime.now(UTC).isoformat()
    mark = {"epoch": 1}
    body = {"agent_id": c, "at": at, "step": step, "mark": mark,
            "signature": identity.sign(wire.signed_session_leave_v2_payload(sid, _stable_of(c), at, step, mark), c)}
    assert client.post(f"/sessions/{sid}/abandon", json=body, headers=_hdr(c)).status_code == 409
    late = (datetime.now(UTC) - timedelta(seconds=leavers.MARK_SKEW_S * 3)).isoformat()
    old = {"agent_id": c, "at": late, "step": step,
           "signature": identity.sign(wire.signed_session_leave_v2_payload(sid, _stable_of(c), late, step), c)}
    assert client.post(f"/sessions/{sid}/abandon", json=old, headers=_hdr(c)).status_code == 409
    assert "left" not in client.get(f"/sessions/{sid}", headers=_hdr(c)).json()["state"]["metadata"]
