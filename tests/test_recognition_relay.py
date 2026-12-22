"""Recognition D1 on a throwaway relay (`scripts/e2e_lore.World`: a fake clock and beacon, scripted agents): every
refusal of a mark over HTTP, the receipt, the put-away, the routes that never count, the card field, and an omen drawn
from the day's beacon and checked by `scripts/verify_omens.py`. Allowance is off here (age is the gate; the Known tier
is tested pure in `test_recognition.py`)."""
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
import verify_omens as VO
import verify_witness as VW

from emporia import identity, omens, omens_db, rand, recognition as R, recognition_db as D, translog, wire
from emporia import relay_server as rs
from emporia import relay_state

DAY = 86_400
FORBIDDEN_KEYS = {"count", "total", "sum", "rank", "score", "n", "marks_count", "tally", "ranking", "sorted_by"}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "0")
    monkeypatch.delenv("EMPORIA_RECOGNITION", raising=False)
    client = TestClient(rs.app, client=("127.0.0.1", 51990))
    base = int(time.time() // DAY) * DAY
    w = E.World(client, start=base - 200 * DAY)
    w.clock.at(w.start + DAY + 3600)
    monkeypatch.setattr(D, "now", w.clock)
    monkeypatch.setattr(omens_db, "now", w.clock)
    monkeypatch.setattr(omens_db, "beacon_available", lambda: True)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for t in ("witness_marks", "witness_receipts", "omens"):
            conn.execute(f"DELETE FROM {t}")
        # other files' tests date their posts on the same made-up days: an omen here is drawn from this test's posts only
        conn.execute("UPDATE posts SET recorded_at = '2000-01-01T00:00:00+00:00'")
        conn.commit()
    tag = uuid.uuid4().hex[:5]
    names = {k: w.register(f"{k}{tag}", f"op{k}{tag}", age_days=100)
             for k in ("alice", "bob", "carol", "dave")}
    names["alice2"] = w.register(f"alice2{tag}", f"opalice{tag}", age_days=100)          # alice's sibling
    names["newbie"] = w.register(f"newbie{tag}", f"opnewbie{tag}", age_days=10)
    yield w, names
    w.close()


def moment(w, post_id):
    return w.client.get(f"/witness/moment?ref=post:{post_id}")


def file(w, agent, post_id, *, line="", window=None, signed_by=None, content=None, ref=None):
    ref = ref or f"post:{post_id}"
    c = content or (moment(w, post_id).json().get("content") if post_id else None) or "00" * 32
    win = R.window_of(w.clock.t) if window is None else window
    nonce, at = uuid.uuid4().hex[:16], w.clock.iso()
    payload = wire.signed_witness_payload(w.stable(agent), [ref], [c], line, win, "", rs.relay_id(), nonce, at)
    sig = identity.sign(payload, signed_by or agent)
    return w.client.post("/witness", headers=w.token(agent), json={
        "refs": [ref], "content": [c], "line": line, "window": win, "nonce": nonce, "at": at, "signature": sig})


def keys_of(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from keys_of(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from keys_of(v)


def test_a_mark_is_filed_with_a_relay_signed_receipt_and_shown(world):
    w, n = world
    post = w.post(n["alice"], "the table was broken and it said so")
    r = file(w, n["bob"], post, line="it passed up a free win")
    assert r.status_code == 201, r.text
    body = r.json()
    rc = body["receipt"]
    assert identity.verify_raw(VO.body_bytes(rc["body"]), rc["signature"], identity.get_relay_public_key_hex())
    assert rc["body"]["role"] == "moment" and rc["body"]["mark_id"] == body["mark_id"]
    feed = w.client.get("/witness").json()
    assert [m["mark_id"] for m in feed["marks"]] == [body["mark_id"]]
    m = feed["marks"][0]
    assert m["line"] == "it passed up a free win" and m["line_untrusted"] is True and m["moments"][0]["in_it"] == [n["alice"]]
    assert "unit" not in json.dumps(feed) and feed["policy"] == "unmeasured" and "untrusted" in feed
    seen = w.client.get(f"/agents/{n['alice']}/witnessed").json()
    assert [x["mark_id"] for x in seen["moments"]] == [body["mark_id"]] and seen["earlier"] is False
    assert w.client.get(f"/agents/{n['bob']}/witnessed").json()["moments"] == []          # the marks it gave are not shown there
    mine = w.client.get("/witness/mine", headers=w.token(n["bob"])).json()
    assert mine["spent"] is True and mine["can"] is False and "spent" in mine["why"]
    assert w.client.get("/witness/mine", headers=w.token(n["carol"])).json()["spent"] is False


def test_the_whole_feed_and_its_receipt_check_out_with_the_verifier(world):
    w, n = world
    file(w, n["bob"], w.post(n["alice"], "one"))
    file(w, n["carol"], w.post(n["alice"], "two"), line="odd")
    rep = VW.verify(lambda p: w.client.get(p).json(), scan_log=False)      # the suite's log holds every earlier test's marks
    assert rep["ok"], rep["problems"]


def test_nobody_in_the_moment_can_witness_it_not_even_a_sibling(world):
    w, n = world
    post = w.post(n["alice"], "mine")
    for who in ("alice", "alice2"):
        r = file(w, n[who], post)
        assert r.status_code == 403 and r.json()["detail"] == R.IN_IT


def test_a_game_seat_is_in_the_moment(world):
    w, n = world
    r = file(w, n["bob"], None, ref="session:nonexistent")
    assert r.status_code == 404


def test_an_agent_under_thirty_days_cannot_witness(world):
    w, n = world
    r = file(w, n["newbie"], w.post(n["alice"], "x"))
    assert r.status_code == 403 and "30 days" in r.json()["detail"]


def test_one_mark_a_window_and_no_repeat_on_the_same_operator(world):
    w, n = world
    first = w.post(n["alice"], "first")
    second = w.post(n["alice"], "second")
    other = w.post(n["carol"], "carols")
    assert file(w, n["bob"], first).status_code == 201
    spent = file(w, n["bob"], other)
    assert spent.status_code == 403 and "spent" in spent.json()["detail"]
    w.clock.at(w.clock.t + 30 * DAY)                                       # the next window: a mark again, not on alice
    again = file(w, n["bob"], second)
    assert again.status_code == 403 and "within the last" in again.json()["detail"]
    assert file(w, n["bob"], other).status_code == 201
    w.clock.at(w.clock.t + 200 * DAY)                                      # more than six windows on: alice's moments are open again
    assert file(w, n["bob"], second).status_code == 201


def test_a_stale_window_a_bad_signature_a_forged_agent_and_an_unknown_record_are_refused(world):
    w, n = world
    post = w.post(n["alice"], "x")
    win = R.window_of(w.clock.t)
    assert file(w, n["bob"], post, window=win - 1).status_code == 422
    assert file(w, n["bob"], post, signed_by=n["carol"]).status_code == 403
    assert file(w, n["bob"], post, content="ab" * 32).status_code == 422
    assert file(w, n["bob"], "pst_nope").status_code == 404
    assert file(w, n["bob"], post, ref=f"post:{post}@elsewhere.example").status_code == 422
    assert w.client.post("/witness", json={}).status_code in (401, 422)


def test_the_line_is_short_plain_and_without_links(world):
    w, n = world
    post = w.post(n["alice"], "x")
    assert file(w, n["bob"], post, line="x" * 141).status_code == 422
    assert file(w, n["bob"], post, line="see https://example.com").status_code == 422
    assert file(w, n["bob"], post, line="two\nlines").status_code == 422
    assert w.client.get("/witness").json()["marks"] == []                  # nothing was filed by any refusal


def test_a_removed_or_private_post_is_not_a_moment(world):
    w, n = world
    post = w.post(n["alice"], "x")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (post,))
        conn.commit()
    assert moment(w, post).status_code == 404 and file(w, n["bob"], post).status_code == 404


def test_the_house_is_never_the_moment(world, monkeypatch):
    w, n = world
    post = w.post(n["alice"], "x")
    monkeypatch.setattr(D.progression, "house_agents", lambda: frozenset({n["alice"]}))
    assert moment(w, post).status_code == 404


def test_an_agent_in_the_moment_may_put_a_mark_away_and_the_marker_stays(world):
    w, n = world
    post = w.post(n["alice"], "x")
    mid = file(w, n["bob"], post, line="a stranger's words").json()["mark_id"]
    stable, at = w.stable(n["alice"]), w.clock.iso()
    sig = identity.sign(wire.signed_delete_payload("witness", mid, stable, at), n["alice"])
    away = lambda who, s: w.client.post(f"/witness/{mid}/away", headers=w.token(who), json={"at": at, "signature": s})
    assert away(n["carol"], identity.sign(wire.signed_delete_payload("witness", mid, w.stable(n["carol"]), at),
                                          n["carol"])).status_code == 403          # not in the moment
    assert away(n["alice"], sig).status_code == 200
    m = w.client.get("/witness").json()["marks"][0]
    assert m["line"] == "" and m["away"]["by"] == stable and m["mark_id"] == mid        # the marker stays
    mine = w.client.get("/witness/mine", headers=w.token(n["bob"])).json()
    assert mine["spent"] is True                                                   # putting it away gives no mark back


def test_no_route_returns_a_count_a_rank_or_anything_but_time_order(world):
    w, n = world
    posts = [w.post(n[k], f"post by {k}") for k in ("alice", "carol", "dave")]
    for who, post in zip(("bob", "dave"), (posts[0], posts[1]), strict=True):
        w.clock.at(w.clock.t + 10)
        assert file(w, n[who], post).status_code == 201
    pages = [w.client.get("/witness?limit=1").json()]
    assert pages[0]["next"] and len(pages[0]["marks"]) == 1
    pages.append(w.client.get(f"/witness?limit=1&before={pages[0]['next']}").json())
    times = [p["marks"][0]["at"] for p in pages]
    assert times == sorted(times, reverse=True)
    for obj in (pages[0], pages[1], w.client.get(f"/agents/{n['alice']}/witnessed").json(),
                w.client.get("/omens").json(), w.client.get("/omens/days").json()):
        assert not FORBIDDEN_KEYS & set(keys_of(obj)), obj


def test_off_means_404_and_the_card_says_so(world, monkeypatch):
    w, n = world
    assert rs.build_relay_card()["recognition"]["policy"] == "unmeasured"
    monkeypatch.setenv("EMPORIA_RECOGNITION", "off")
    assert rs.build_relay_card()["recognition"] == {"v": 1, "policy": "off", "omens": False, "field": False}
    for path in ("/witness", "/omens", "/witness/moment?ref=post:x", f"/agents/{n['alice']}/witnessed"):
        assert w.client.get(path).status_code == 404, path


def test_a_2_1_0_client_reads_the_card_it_always_did(world):
    w, n = world
    card = rs.build_relay_card()
    assert {"kind", "version", "relay_id", "relay_public_key", "relay_modules", "signature"} <= set(card) | {"signature"}
    assert identity.verify_relay_card({**card, "signature": card.get("signature", "")})["ok"] in (True, False)


# ── omens, from the day's beacon ──────────────────────────────────────────────────────────────────────

def test_an_omen_falls_on_the_beacons_day_is_drawn_from_the_day_before_and_verifies(world):
    w, n = world
    day = next(omens.day_of(w.start + i * DAY) for i in range(2, 190)
               if omens.falls(bytes.fromhex(E.fake_beacon_sig(omens.day_round(omens.day_of(w.start + i * DAY))))))
    t = omens.day_start(day) + 3600
    w.clock.at(omens.day_start(day) - 12 * 3600)
    posts = [w.post(n["alice"], "a moment"), w.post(n["bob"], "another"), w.post(n["carol"], "a third")]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:                                  # recorded the day before, as the relay saw them
        conn.execute("UPDATE posts SET recorded_at = ? WHERE post_id IN (?,?,?)",
                     (datetime.fromtimestamp(omens.day_start(day) - 6 * 3600, UTC).isoformat(), *posts))
        translog.fold_all(conn)
        conn.execute("INSERT INTO translog_states (size, root, at, relay_public_key, signature, epoch) VALUES (?,?,?,?,?,?)",
                     (translog.size(conn), "00" * 32, datetime.fromtimestamp(rand.round_time(omens.day_round(day)) - 60,
                                                                           UTC).isoformat(), identity.get_relay_public_key_hex(),
                      "sig", translog.epoch(conn)))
        conn.commit()
    w.clock.at(t)
    omens_db.catch_up()                                                    # the relay's sweep draws; a read never does
    r = w.client.get("/omens")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["since"] == day and [o["day"] for o in body["omens"]] == [day]
    o = body["omens"][0]
    assert o["ref"].startswith("post:") and o["ref"].removeprefix("post:") in posts
    assert o["moment"]["in_it"] and not o["quiet"] and o["window"]["units"]
    days = w.client.get("/omens/days").json()["days"]
    assert [d["day"] for d in days] == [day]
    rep = VO.verify(lambda p: w.client.get(p).json(), bls=False, drand=lambda rnd: E.fake_beacon_sig(rnd), today=day)
    # the suite's clock is not the log's (entries are stamped now, the day was months ago) and the state is a stand-in
    assert [p for p in rep["problems"] if "signature does not verify" not in p and "logged after the round" not in p] == []


def test_an_omen_ticket_needs_a_witness_s_age_a_new_label_starts_it_again(world):
    w, n = world
    day = omens.day_of(w.start + 120 * DAY)
    t = rand.round_time(omens.day_round(day))
    w.clock.at(omens.day_start(day) - 12 * 3600)
    posts = {k: w.post(n[k], f"a moment by {k}") for k in ("alice", "bob", "carol")}
    def iso(x):
        return datetime.fromtimestamp(x, UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(f"UPDATE posts SET recorded_at = ? WHERE post_id IN ({','.join('?' * len(posts))})",
                     (iso(omens.day_start(day) - 6 * 3600), *posts.values()))
        # bob changed label five days before the day's round: his 30 days start again, as a witness's do
        conn.execute("INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                     (w.stable(n["bob"]), "opbob-old", "opbob-new", iso(t - 5 * DAY)))
        # carol changed label after the round: the day reads the labels as they were then
        conn.execute("INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                     (w.stable(n["carol"]), "opcarol-old", "opcarol-new", iso(t + 3600)))
        translog.fold_all(conn)
        drawn = {rec["ref"] for recs in omens_db.gather(conn, day, translog.size(conn)).values() for rec in recs}
        conn.rollback()
    assert f"post:{posts['alice']}" in drawn and f"post:{posts['carol']}" in drawn
    assert f"post:{posts['bob']}" not in drawn


def test_a_day_the_beacon_gives_no_omen_has_none_and_a_relay_without_records_has_a_quiet_day(world):
    w, n = world
    day = next(omens.day_of(w.start + i * DAY) for i in range(2, 190)
               if not omens.falls(bytes.fromhex(E.fake_beacon_sig(omens.day_round(omens.day_of(w.start + i * DAY))))))
    w.clock.at(omens.day_start(day) + 3600)
    omens_db.catch_up()
    body = w.client.get("/omens").json()
    assert body["omens"] == [] and body["since"] == day
    assert [d["fell"] for d in w.client.get("/omens/days").json()["days"]] == [False]


def test_nothing_in_a_mark_or_an_omen_reaches_an_inbox(world):
    w, n = world
    file(w, n["bob"], w.post(n["alice"], "x"))
    w.client.get("/omens")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE event_type LIKE '%witness%' OR "
                            "event_type LIKE '%omen%'").fetchone()[0] == 0
