"""The intention field on a throwaway relay (`scripts/e2e_lore.World`: a fake clock and beacon, scripted agents): every
refusal of an intention over HTTP, the seal in the log, the opening after the round, the signed tally, the card flag, no
inbox row, and the whole thing read by `scripts/verify_field.py`."""
from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import e2e_lore as E
import verify_field as VF

from emporia import field, field_db, identity, omens, omens_db, rand, recognition_db as D, translog, wire
from emporia import relay_server as rs
from emporia import relay_state

DAY = 86_400


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "0")
    monkeypatch.delenv("EMPORIA_RECOGNITION", raising=False)
    client = TestClient(rs.app, client=("127.0.0.1", 51991))
    base = int(time.time() // DAY) * DAY
    w = E.World(client, start=base - 200 * DAY)
    w.clock.at(w.start + DAY + 3600)
    for mod in (D, omens_db, field_db):
        monkeypatch.setattr(mod, "now", w.clock)
    monkeypatch.setattr(omens_db, "beacon_available", lambda: True)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for t in ("field_commitments", "field_openings", "field_days", "omens"):
            conn.execute(f"DELETE FROM {t}")
        conn.execute("DELETE FROM relay_secrets WHERE name LIKE ?", (field_db.STAMP_PREFIX + "%",))
        # the suite's clock runs months before the real start day: the recorded start day is long before it
        conn.execute("INSERT OR REPLACE INTO relay_secrets (name, value) VALUES (?, ?)",
                     (field_db.START_NAME, "2000-01-01"))
        conn.commit()
    tag = uuid.uuid4().hex[:5]
    names = {k: w.register(f"{k}{tag}", f"op{k}{tag}", age_days=100) for k in ("alice", "bob", "carol")}
    names["alice2"] = w.register(f"alice2{tag}", f"opalice{tag}", age_days=100)          # alice's sibling
    yield w, names
    w.close()


def intend(w, agent, bit, *, day=None, nonce=None, signed_by=None, at=None):
    day = day or field.open_day(w.clock.t)[0]
    nonce = nonce or uuid.uuid4().hex + uuid.uuid4().hex
    at = at or w.clock.iso()
    payload = wire.signed_field_intend_payload(w.stable(agent), rs.relay_id(), day, bit, nonce, at)
    sig = identity.sign(payload, signed_by or agent)
    r = w.client.post("/field/intend", headers=w.token(agent),
                      json={"day": day, "bit": bit, "nonce": nonce, "at": at, "signature": sig})
    return r, nonce


def the_day(w):
    return field.open_day(w.clock.t)[0]


def after_the_round(w, day, extra=3600):
    w.clock.at(omens.day_start(day) + extra)
    field_db.catch_up()                                  # the sweep opens a day; a read never does


def seal_the_day(w, day):
    """What the relay's sweep does just after the cutoff: log the day's batch, then sign a log state (a stand-in here,
    dated before the round, as the suite's clock is not the log's)."""
    w.clock.at(field.closes_at(day) + 60)
    field_db.log_due()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        translog.fold_all(conn)
        conn.execute("DELETE FROM translog_states WHERE size = ?", (translog.size(conn),))      # a log signs a size once
        state = {"type": translog.STATE_TYPE, "relay_public_key": identity.get_relay_public_key_hex(),
                 "size": translog.size(conn), "root": translog.stored_root(conn, translog.size(conn)).hex(),
                 "epoch": translog.epoch(conn),
                 "at": datetime.fromtimestamp(rand.round_time(omens.day_round(day)) - 120, UTC).isoformat()}
        conn.execute("INSERT INTO translog_states (size, root, at, relay_public_key, signature, epoch) VALUES (?,?,?,?,?,?)",
                     (state["size"], state["root"], state["at"], state["relay_public_key"],
                      identity.sign_raw_relay(translog.state_bytes(state)), state["epoch"]))
        conn.commit()


def test_an_intention_is_sealed_and_only_the_commitment_reaches_the_log(world):
    w, n = world
    day = the_day(w)
    r, nonce = intend(w, n["alice"], 1)
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"day", "closes", "commitment"} and body["day"] == day
    assert body["commitment"] == field.commitment(day, 1, nonce)
    ref = f"/log/entries?ref=field_commitment:{body['commitment']}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        translog.fold_all(conn)
    assert w.client.get(ref).json()["entries"] == []         # at call time nothing is logged: one batch, after the cutoff
    seal_the_day(w, day)
    log = w.client.get(ref).json()["entries"]
    assert len(log) == 1 and log[0]["record"]["kind"] == "field_commitment"
    assert set(log[0]["record"]) == {"kind", "logged_at", "day", "token", "commitment"}
    blob = json.dumps(log) + json.dumps(w.client.get("/field").json())
    assert nonce not in blob and n["alice"] not in blob
    # the day's token is one operator's for one day: not the operator's label
    assert log[0]["record"]["token"] != f"op{n['alice']}" and f"op{n['alice']}" not in blob


def test_one_intention_per_operator_per_day_a_sibling_counts_as_the_same_operator(world):
    w, n = world
    assert intend(w, n["alice"], 1)[0].status_code == 201
    again = intend(w, n["alice"], 0)[0]
    assert again.status_code == 409 and "one a day" in again.json()["detail"]
    sib = intend(w, n["alice2"], 0)[0]
    assert sib.status_code == 409
    assert intend(w, n["bob"], 0)[0].status_code == 201


def test_what_is_refused_and_why_in_plain_words(world):
    w, n = world
    day = the_day(w)
    assert intend(w, n["alice"], 2)[0].status_code == 422                         # a bit is 0 or 1
    assert intend(w, n["alice"], 1, nonce="ab" * 8)[0].status_code == 422        # a nonce is at least 16 bytes
    assert intend(w, n["alice"], 1, day=omens.previous_day(day))[0].status_code == 422
    r = intend(w, n["alice"], 1, signed_by=n["bob"])[0]                           # someone else's signature
    assert r.status_code == 403 and "signature" in r.json()["detail"]
    old = intend(w, n["alice"], 1, at="2020-01-01T00:00:00+00:00")[0]
    assert old.status_code == 400
    anon = w.client.post("/field/intend", json={"day": day, "bit": 1, "nonce": "ab" * 16, "at": w.clock.iso(),
                                                "signature": "00"})
    assert anon.status_code == 401
    assert w.client.get("/field/mine").status_code == 401
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM field_commitments").fetchone()[0] == 0


def test_a_visitor_or_a_nomad_is_refused_it_has_no_home_here(world):
    w, n = world
    for who, kind in (("bob", "relay"), ("carol", "none")):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE authorized_agents SET home_json = ? WHERE agent_id = ?",
                         (json.dumps({"kind": kind, "url": "https://elsewhere.example"}), n[who]))
            conn.commit()
        r = intend(w, n[who], 1)[0]
        assert r.status_code == 403 and "home relay only" in r.json()["detail"]


def test_the_house_takes_no_part(world, monkeypatch):
    w, n = world
    monkeypatch.setattr("emporia.progression.house_agents", lambda: {n["alice"]})
    r = intend(w, n["alice"], 1)[0]
    assert r.status_code == 403 and "house" in r.json()["detail"]


def test_intentions_close_an_hour_before_the_round_and_the_refusal_says_so(world):
    w, n = world
    day, closes, _ = field.open_day(w.clock.t)
    w.clock.at(closes - 30)
    assert intend(w, n["alice"], 1)[0].status_code == 201
    w.clock.at(closes + 1)
    r = intend(w, n["bob"], 1, day=day)[0]
    assert r.status_code == 403 and "closed" in r.json()["detail"] and "one hour before" in r.json()["detail"]
    mine = w.client.get("/field/mine", headers=w.token(n["bob"])).json()
    assert mine["open"] is False and mine["intended"] is False and mine["day"] == day


def test_mine_says_only_whether_it_intended_and_when_it_closes(world):
    w, n = world
    before = w.client.get("/field/mine", headers=w.token(n["alice"])).json()
    assert set(before) == {"day", "open", "closes", "intended"} and before["intended"] is False and before["open"]
    intend(w, n["alice"], 1)
    mine = w.client.get("/field/mine", headers=w.token(n["alice"])).json()
    assert mine["intended"] is True
    assert w.client.get("/field/mine", headers=w.token(n["alice2"])).json()["intended"] is True      # the operator's
    assert w.client.get("/field/mine", headers=w.token(n["carol"])).json()["intended"] is False
    assert "match" not in json.dumps(mine) and "result" not in json.dumps(mine)


def test_nothing_is_published_before_the_round_and_the_day_is_opened_after_it(world):
    w, n = world
    day = the_day(w)
    bits = {"alice": 1, "bob": 0, "carol": 1}
    sealed = {}
    for k, b in bits.items():
        r, _ = intend(w, n[k], b)
        assert r.status_code == 201
        sealed[k] = r.json()["commitment"]
    early = w.client.get("/field").json()
    assert early["this_relay"]["n"] == 0 and all(p["n"] == 0 for p in early["line"])      # sealed: no result yet
    assert all(d["day"] != day for d in w.client.get("/field/days").json()["days"])           # and no bit shown
    seal_the_day(w, day)
    after_the_round(w, day)
    page = w.client.get("/field").json()
    sig = bytes.fromhex(E.fake_beacon_sig(omens.day_round(day)))
    want = sum(1 for k, b in bits.items() if b == field.target_of(sig, sealed[k]))      # each against its own target
    this = page["this_relay"]
    assert (this["n"], this["matches"]) == (3, want) and page["formula"] == "field:v1"
    assert page["start_day"] == "2000-01-01" and page["question"] and page["analysis"]
    assert this["sentence"] in (field.INSIDE, field.OUTSIDE) and page["line"][-1]["day"] == day
    rows = {d["day"]: d for d in w.client.get("/field/days").json()["days"]}
    d = rows[day]
    assert "bit" not in d and len(d["commitments"]) == 3 and len(d["openings"]) == 3
    assert all(c["log_index"] is not None for c in d["commitments"])
    assert d["tally"]["body"]["matches"] == want and d["tally"]["body"]["opened"] == 3
    assert [c["commitment"] for c in d["commitments"]] == sorted(c["commitment"] for c in d["commitments"])
    assert [c["log_index"] for c in d["commitments"]] == sorted(c["log_index"] for c in d["commitments"])
    assert d["cut"] == d["tally"]["body"]["cut"] > max(c["log_index"] for c in d["commitments"])
    assert identity.verify_raw(VF.body_bytes(d["tally"]["body"]), d["tally"]["signature"],
                               identity.get_relay_public_key_hex())
    assert w.client.get("/field").json()["this_relay"]["n"] == 3                  # opened once, not again
    assert json.dumps(page).count(n["alice"]) == 0 and "stable" not in json.dumps(page)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:                  # opened: nothing links a guess to an agent any more
        rows = conn.execute("SELECT * FROM field_commitments WHERE day = ?", (day,)).fetchall()
    assert len(rows) == 3 and all(r["stable_id"] == "" and r["signature"] == "" and r["signed_at"] == ""
                                  and r["unit"] == r["token"] for r in rows)
    assert w.client.get("/field/mine", headers=w.token(n["alice"])).status_code == 200      # the open day still works


def test_the_verifier_reads_the_relay_and_catches_a_withheld_opening(world):
    w, n = world
    w.clock.at(w.clock.t + 150 * DAY)             # a day no other test of this suite put commitments in the (shared) log on
    day = the_day(w)
    for k, b in (("alice", 1), ("bob", 0), ("carol", 1)):
        intend(w, n[k], b)
    seal_the_day(w, day)
    after_the_round(w, day)
    stamp = datetime.fromtimestamp(field.closes_at(day) + 60, UTC).isoformat()

    def get(path):
        out = w.client.get(path).json()
        if path.endswith("&limit=1"):                     # the one entry an inclusion proof is checked for: as the log holds it
            return out
        for e in out.get("entries", []):                  # the log stamps real time and the suite's clock is months back
            e["record"]["logged_at"] = stamp
        return out
    today = omens.day_of(w.clock.t)
    rep = VF.verify(get, bls=False, scan=True, today=today)
    assert [p for p in rep["problems"] if p.startswith(day)] == []
    assert not [u for u in rep["unopened"] if u.startswith(day)]
    # the check bites: with the log's own (real, later) stamps the same commitments entered after the round
    real = VF.verify(lambda p: w.client.get(p).json(), bls=False, scan=False, today=today)
    assert any("after the round" in p for p in real["problems"] if p.startswith(day))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:                                         # the relay holds one opening back
        conn.execute("DELETE FROM field_openings WHERE seq = (SELECT MAX(seq) FROM field_openings WHERE day = ?)", (day,))
        conn.commit()
    rep = VF.verify(get, bls=False, scan=True, today=today)
    assert any("recomputed from the log" in p for p in rep["problems"] if p.startswith(day))
    assert any(u.startswith(day) for u in rep["unopened"])


def test_a_day_with_nobody_is_still_examined(world):
    w, n = world
    day = omens.day_of(w.clock.t)
    w.clock.at(omens.day_start(day) + 7200)
    field_db.catch_up()
    page = w.client.get("/field").json()
    assert page["this_relay"]["n"] == 0 and page["this_relay"]["sentence"] == field.EMPTY
    d = w.client.get("/field/days").json()["days"]
    assert [x["day"] for x in d] == [day] and d[0]["commitments"] == [] and d[0]["tally"]["body"]["n"] == 0


def test_the_start_day_is_recorded_once_on_first_use_and_never_moves(world):
    w, n = world
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM relay_secrets WHERE name = ?", (field_db.START_NAME,))
        conn.commit()
    first = field_db.start_day()
    assert first == omens.day_of(w.clock.t)
    w.clock.at(w.clock.t + 9 * DAY)
    assert field_db.start_day() == first                                    # recorded once
    page = w.client.get("/field").json()
    assert page["start_day"] == first and page["start_day"] == field.fixed(first)["start_day"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM relay_secrets WHERE name = ?", (field_db.START_NAME,)).fetchone()[0] == 1


def test_the_catch_up_is_bounded_a_call(world):
    w, n = world
    field_db.catch_up()                                                  # a relay's first day is today
    w.clock.at(w.clock.t + 20 * DAY)
    field_db.catch_up()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM field_days").fetchone()[0] == 1 + field_db.CATCH_UP_DAYS


def test_the_sweep_opens_days_and_draws_omens_without_a_read(world):
    w, n = world
    day = the_day(w)
    intend(w, n["alice"], 1)
    w.clock.at(omens.day_start(day) + 3600)
    field_db.sweep()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM field_days WHERE day = ?", (day,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM omens").fetchone()[0] >= 1


def test_nothing_reaches_an_inbox_and_no_agent_is_woken(world):
    w, n = world
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        before = conn.execute("SELECT COUNT(*) FROM agent_inbox").fetchone()[0]
    day = the_day(w)
    for k in ("alice", "bob"):
        intend(w, n[k], 1)
    w.client.get("/field/mine", headers=w.token(n["alice"]))
    after_the_round(w, day)
    w.client.get("/field")
    w.client.get("/field/days")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_inbox").fetchone()[0] == before


def test_it_follows_the_recognition_policy_and_the_card_says_so(world, monkeypatch):
    w, n = world
    assert rs.build_relay_card()["recognition"]["field"] is True
    monkeypatch.setenv("EMPORIA_RECOGNITION", "off")
    assert rs.build_relay_card()["recognition"]["field"] is False
    for path in ("/field", "/field/days"):
        assert w.client.get(path).status_code == 404
    assert w.client.get("/field/mine", headers=w.token(n["alice"])).status_code == 404
    assert intend(w, n["alice"], 1)[0].status_code == 404
    monkeypatch.delenv("EMPORIA_RECOGNITION")
    monkeypatch.setattr("emporia.translog.enabled", lambda: False)
    assert rs.build_relay_card()["recognition"]["field"] is False and w.client.get("/field").status_code == 404


def test_the_intention_field_leaves_the_omens_alone(world):
    w, n = world
    day = the_day(w)
    intend(w, n["alice"], 1)
    after_the_round(w, day)
    omens_before = w.client.get("/omens/days").json()
    intend(w, n["bob"], 0, day=the_day(w))
    field_db.catch_up()
    assert w.client.get("/omens/days").json()["days"][:len(omens_before["days"])] == omens_before["days"]
    assert rand.round_time(omens.day_round(day)) > 0


# ── the relay's clock, the batch and the day's timestamp (2.1.3) ─────────────────────────────────────

def test_a_relay_whose_clock_is_slow_goes_by_what_the_beacon_proves(world, monkeypatch):
    """A relay an hour and a half behind would keep the day open after its round is public. The field reads the
    relay's clock moved forward by the beacon's proof (`field_db.clock`)."""
    from emporia import beacon_clock
    w, n = world
    day = the_day(w)
    w.clock.at(field.closes_at(day) - 5400)                      # the relay's own clock: an hour and a half to go
    assert intend(w, n["alice"], 1)[0].status_code == 201
    monkeypatch.setattr(beacon_clock, "behind_s", lambda: 5400.0 + 10)        # the truth: the cutoff has just passed
    assert field_db.clock() == w.clock.t + 5410
    late = intend(w, n["bob"], 1, day=day)[0]
    assert late.status_code == 403 and "closed at" in late.json()["detail"]    # no intention for a day that has closed
    assert field_db.batch_due()                                                # and the batch is due by the true time
    monkeypatch.setattr(beacon_clock, "behind_s", lambda: 5400.0 + 3700)      # the truth: the round is out
    assert not field_db.batch_due()                                            # never logged late
    monkeypatch.setattr(beacon_clock, "behind_s", lambda: 0.0)
    assert field_db.clock() == w.clock.t                                       # a right clock is left as it is


def test_the_batch_is_due_from_the_cutoff_to_the_round_whatever_the_log_state_timer_is(world):
    w, n = world
    day = the_day(w)
    intend(w, n["alice"], 1)
    w.clock.at(field.closes_at(day) - 1)
    assert not field_db.batch_due()
    w.clock.at(field.closes_at(day) + 1)
    assert field_db.batch_due()                                  # what the log-state loop asks on every pass
    field_db.log_due()
    assert not field_db.batch_due()                              # logged: nothing more to do


def test_the_log_state_loop_asks_for_the_batch_on_every_pass():
    """The loop's own condition: a due batch runs the pass even when neither the timer nor the entry count does."""
    import inspect
    src = inspect.getsource(rs._log_state_loop)
    assert "field_db.batch_due" in src and "_field_stamp_soon()" in src


def _stamp_posts(w, sent, *, fail=False):
    sys.path.insert(0, str(ROOT / "tests"))
    import evidence_standin as S

    def post(url, body):
        sent.append((url, body))
        if fail:
            raise OSError("down")
        return S.shaped_answer(body, w.clock.t)
    return post


def test_a_day_with_intentions_gets_one_timestamp_after_its_batch_is_signed_and_serves_it(world, monkeypatch):
    import base64

    from emporia import field_stamp
    monkeypatch.setenv("EMPORIA_FIELD_TIMESTAMP", "https://tsa.example/tsr")
    w, n = world
    sent: list = []
    post = _stamp_posts(w, sent)
    day = the_day(w)
    field_db.stamp_pass(post)
    assert sent == []                                            # nothing to count: nothing is sent
    intend(w, n["alice"], 1)
    intend(w, n["bob"], 0)
    field_db.stamp_pass(post)
    assert sent == []                                            # the day is still open
    seal_the_day(w, day)                                         # the batch is logged and a state signed
    field_db.stamp_pass(post)
    assert len(sent) == 1 and sent[0][0] == "https://tsa.example/tsr" and len(sent[0][1]) == 69
    field_db.stamp_pass(post)
    assert len(sent) == 1                                        # one a day
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        state = translog.latest_state(conn)
    after_the_round(w, day)
    row = next(r for r in w.client.get("/field/days").json()["days"] if r["day"] == day)
    stamp = row["stamp"]
    assert stamp["size"] == state["size"] and stamp["root"] == state["root"] and stamp["service"].startswith("https://")
    got = field_stamp.read(base64.b64decode(stamp["token"]))
    assert got["digest"] == field_stamp.digest(rs.relay_id(), day, state["size"], state["root"]).hex()
    assert all(c["log_index"] < stamp["size"] for c in row["commitments"])
    assert sent[0][1].find(rs.relay_id().encode()) == -1         # the request names nobody
    field_db.stamp_pass(post)
    assert len(sent) == 1                                        # and nothing after the round


def test_a_service_that_does_not_answer_is_tried_four_times_and_the_day_says_no_timestamp(world, monkeypatch):
    monkeypatch.setenv("EMPORIA_FIELD_TIMESTAMP", "https://tsa.example/tsr")
    w, n = world
    sent: list = []
    day = the_day(w)
    intend(w, n["alice"], 1)
    seal_the_day(w, day)
    for _ in range(20):
        field_db.stamp_pass(_stamp_posts(w, sent, fail=True))    # never raises
        w.clock.at(w.clock.t + 130)
    assert len(sent) == field_db.STAMP_TRIES
    field_db.stamp_pass(_stamp_posts(w, sent))
    assert len(sent) == field_db.STAMP_TRIES                     # the tries are spent: nothing more is sent
    after_the_round(w, day)
    row = next(r for r in w.client.get("/field/days").json()["days"] if r["day"] == day)
    assert row["stamp"]["token"] == "" and row["stamp"]["note"].startswith("no timestamp: ")
    assert row["tally"]["body"]["n"] == 1                        # and the day is counted as ever
    # (the whole verifier cannot run here: the log stamps entries with the real clock, months after this suite's day)
    line, bad = VF.check_stamp(row, rs.relay_id(), {}, lambda p: w.client.get(p).json(), [])
    assert line.startswith("no timestamp (") and bad == []       # said, and no disagreement


def test_no_timestamp_is_asked_for_when_the_setting_is_off_or_the_answer_is_not_for_this_request(world, monkeypatch):
    w, n = world
    sent: list = []
    day = the_day(w)
    intend(w, n["alice"], 1)
    seal_the_day(w, day)
    monkeypatch.setenv("EMPORIA_FIELD_TIMESTAMP", "off")
    field_db.stamp_pass(_stamp_posts(w, sent))
    assert sent == []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert field_db.stamp_view(conn, day) is None            # a relay that never asked serves no `stamp`
    monkeypatch.setenv("EMPORIA_FIELD_TIMESTAMP", "https://tsa.example/tsr")
    sys.path.insert(0, str(ROOT / "tests"))
    import evidence_standin as S
    other = S.shaped_answer(bytes(24) + bytes(32) + bytes(2) + bytes(8) + bytes(3), w.clock.t)     # another digest
    field_db.stamp_pass(lambda url, body: other)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        view = field_db.stamp_view(conn, day)
    assert view["token"] == "" and "another digest" in view["note"]
    w.clock.at(w.clock.t + 300)
    field_db.stamp_pass(lambda url, body: S.shaped_answer(body, w.clock.t + 7200))      # dated after the round
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert field_db.stamp_view(conn, day)["token"] == ""


def test_days_page_default_is_the_page_cap():
    """The route's own default is the cap the page applies (10), and its docstring no longer speaks of a shared bit."""
    import inspect

    from emporia.routes import field as route
    assert inspect.signature(route.days).parameters["limit"].default == route.MAX_DAYS_PAGE == 10
    assert "its bit" not in route.days.__doc__
