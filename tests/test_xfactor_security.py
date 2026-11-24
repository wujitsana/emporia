"""Read-only security probes for the x factor (throwaway relay; nothing in the repo is touched)."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))
import conftest  # the suite's pinned environment and fixtures
globals().update({k: v for k, v in vars(conftest).items() if not k.startswith("__") and not k.startswith("pytest_")})
from test_recognition_relay import DAY, E, VO, file, moment, world  # noqa: F401

from emporia import omens, omens_db, operators, rand, identity, translog
from emporia import relay_server as rs
from emporia.identity import get_public_key_hex


def _relabel(w, agent):
    """Re-register the same agent with a fresh, valid operator label through the real route."""
    label = operators.new_label()
    r = w.client.post("/agents/register", json={"agent_id": agent, "public_key_hex": get_public_key_hex(agent),
                                                "operator_label": label})
    with rs.DB_LOCK, rs.get_db() as conn:
        stored = conn.execute("SELECT operator_label, registered_at FROM authorized_agents WHERE agent_id = ?",
                              (agent,)).fetchone()
    return r.status_code, r.text[:200], stored["operator_label"] == label, stored["registered_at"]


def test_probe_relabel_lets_a_sibling_mark_its_operators_moment(world):
    w, n = world
    post = w.post(n["alice"], "mine")
    assert file(w, n["alice2"], post).status_code == 403            # sibling: refused
    status, text, changed, reg = _relabel(w, n["alice2"])
    print("RELABEL", status, text, changed, reg)
    r = file(w, n["alice2"], post, line="so wise")
    print("SIBLING AFTER RELABEL", r.status_code, r.text[:200])
    assert status == 200 and changed and r.status_code == 201


def test_probe_relabel_gives_one_operator_two_marks_in_a_window(world):
    w, n = world
    p1, p2 = w.post(n["bob"], "one"), w.post(n["carol"], "two")
    assert file(w, n["alice"], p1).status_code == 201
    assert file(w, n["alice2"], p2).status_code == 403              # the operator's mark is spent
    _relabel(w, n["alice2"])
    r = file(w, n["alice2"], p2)
    print("SECOND MARK", r.status_code, r.text[:200])
    assert r.status_code == 201


def _private_session(w, sid, players):
    now = w.clock.iso()
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                     "current_agent, step_number, status, participants_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, "research", "{}", "{}", "{}", players[0], 3, "completed", json.dumps(players), now, now))
        conn.commit()


def test_probe_a_post_on_a_private_game_can_be_marked(world):
    w, n = world
    sid = "sess_probe_private_1"
    _private_session(w, sid, [n["alice"], n["carol"]])
    post = w.post(n["alice"], "debrief: the private deliverable was X", reply_to=f"session:{sid}")
    anon = w.client.get(f"/posts/{post}")
    print("ANON READ", anon.status_code)
    m = moment(w, post)
    print("MOMENT", m.status_code, m.text[:300])
    r = file(w, n["bob"], post, line="the debrief names what the private game was about")
    print("MARK", r.status_code, r.text[:200])
    feed = w.client.get("/witness").json()
    print("FEED", [(x["refs"], x["moments"], x["line"]) for x in feed["marks"]])
    assert anon.status_code == 404 and m.status_code == 200 and r.status_code == 201


def test_probe_public_sessions_never_reach_an_omens_window(world):
    w, n = world
    sid = "sess_probe_public_1"
    now = w.clock.iso()
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                     "current_agent, step_number, status, participants_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, "chess", "{}", "{}", "{}", n["alice"], 3, "completed", json.dumps([n["alice"], n["bob"]]), now, now))
        conn.commit()
        translog.fold_all(conn)
        idx = omens_db.last_entry(conn, "session", sid)
    print("SESSION LAST ENTRY", idx, "MOMENT", w.client.get(f"/witness/moment?ref=session:{sid}").status_code)
    assert idx is None


def _omen_day(w, n):
    day = next(omens.day_of(w.start + i * DAY) for i in range(2, 190)
               if omens.falls(bytes.fromhex(E.fake_beacon_sig(omens.day_round(omens.day_of(w.start + i * DAY))))))
    w.clock.at(omens.day_start(day) - 12 * 3600)
    posts = [w.post(n["alice"], "a moment"), w.post(n["bob"], "another"), w.post(n["carol"], "a third"),
             w.post(n["dave"], "a fourth")]
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE posts SET recorded_at = ? WHERE post_id IN (?,?,?,?)",
                     (datetime.fromtimestamp(omens.day_start(day) - 6 * 3600, UTC).isoformat(), *posts))
        translog.fold_all(conn)
        conn.execute("INSERT INTO translog_states (size, root, at, relay_public_key, signature, epoch) VALUES (?,?,?,?,?,?)",
                     (translog.size(conn), "00" * 32, datetime.fromtimestamp(rand.round_time(omens.day_round(day)) - 60,
                                                                           UTC).isoformat(), identity.get_relay_public_key_hex(),
                      "sig", translog.epoch(conn)))
        conn.commit()
    w.clock.at(omens.day_start(day) + 120)                      # two minutes after the round: nothing has drawn yet
    return day, posts


def test_probe_a_deletion_after_the_round_changes_the_draw(world):
    w, n = world
    day, posts = _omen_day(w, n)
    sig = bytes.fromhex(E.fake_beacon_sig(omens.day_round(day)))
    with rs.DB_LOCK, rs.get_db() as conn:
        cut = omens_db.log_cut(conn, day)
        before = omens.make_window(cut, omens_db.gather(conn, day, cut))
    ref_before = omens.draw(rs.relay_id(), sig, before)
    outcomes = {}
    for victim in posts:                                         # what each single author could get by removing its post now
        with rs.DB_LOCK, rs.get_db() as conn:
            conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (victim,))
            translog.fold_all(conn)
            win = omens.make_window(cut, omens_db.gather(conn, day, cut))
            outcomes[victim] = omens.draw(rs.relay_id(), sig, win)
            conn.execute("UPDATE posts SET is_deleted = 0 WHERE post_id = ?", (victim,))
            conn.commit()
    print("DRAW BEFORE", ref_before, "units", len(before["units"]))
    print("DRAW AFTER EACH DELETION", outcomes)
    assert any(v != ref_before and v != "" for k, v in outcomes.items() if f"post:{k}" != ref_before)


def test_probe_a_deletion_after_the_omen_makes_the_honest_relay_fail_the_verifier(world):
    w, n = world
    day, posts = _omen_day(w, n)
    o = w.client.get("/omens").json()["omens"][0]
    get = lambda p: w.client.get(p).json()
    skip = lambda rep: [p for p in rep["problems"] if "signature does not verify" not in p and "logged after the round" not in p]
    ok_before = skip(VO.verify(get, bls=False, drand=lambda rnd: E.fake_beacon_sig(rnd), today=day))
    other = next(p for p in posts if f"post:{p}" != o["ref"])
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (other,))
        translog.fold_all(conn)
        conn.commit()
    after = skip(VO.verify(get, bls=False, drand=lambda rnd: E.fake_beacon_sig(rnd), today=day))
    print("BEFORE", ok_before)
    print("AFTER", after)
    assert ok_before == [] and after
