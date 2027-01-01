"""Tesseract T1 through the relay: tables of scripted agents on a throwaway relay with the test beacon and a fake clock.

Every test builds its own world, its own agents (unique names) and its own tables, and leaves nothing behind in module
state: the clock, the beacon and the module switch are put back when the world closes, so the file passes in any order.
The agents run the real tools' logic (`tesseract_client.Table`, over the relay's routes). Every finished table is also
checked by `scripts/verify_tesseract.py` and by the module's own `rand_problem`; the tamper tests show both fail."""
from __future__ import annotations

import copy
import json
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_tesseract as E
import verify_tesseract as V

from emporia.rand_game import session_data
from emporia import commit_reveal, relay_modules
from emporia import relay_server as rs
from emporia.module_sdk import SessionState, get_interaction_module
from emporia.modules import tesseract as T
from emporia import relay_state
from tests.emporia_helpers import _signed_action_body

GAME = T.GAME_ID


@pytest.fixture
def w():
    world = E.World(TestClient(rs.app, client=("127.0.0.1", 51780)))
    yield world
    world.close()


def agents(w: E.World, n: int, **kw) -> list[str]:
    tag = uuid.uuid4().hex[:6]
    return [w.register(f"ts{tag}_{i}", **kw) for i in range(n)]


def get_json(w: E.World):
    return lambda path: w.client.get(path).json()


def verdict_of(w: E.World, sid: str) -> dict:
    s = w.state(sid)
    rows = w.client.get("/results", params={"module_type": GAME, "agent_id": s["participants"][0], "limit": 50}).json()
    got = next((r for r in rows["results"] if r["session_id"] == sid), None)
    if got is None:      # a practice table is not listed in /results: read its verdict as the listing would have
        assert T.is_practice(s.get("config")), "only a practice table is missing from /results"
        from emporia.routes.standing import _result_of
        got = _result_of(s)
    return got


def ledger_of(w: E.World, sid: str) -> list[dict]:
    return [r for r in w.client.get("/tesseract/results", params={"limit": 200}).json()["results"]
            if r["session_id"] == sid]


def finished(w: E.World, n: int = 5, strategies=None, **kw):
    names = agents(w, n)
    sid = w.table(names)
    play = E.play(w, sid, names, strategies or {}, **kw)
    return sid, names, play


def verified(w: E.World, sid: str) -> None:
    rep = V.verify(get_json(w), bls=False, only=sid)
    assert rep["tables"][0]["ok"], rep["tables"][0]["problems"]
    sess = w.state(sid)
    assert get_interaction_module(GAME).rand_problem(session_data(sess), sess["participants"], verdict_of(w, sid)) == ""


def raw_act(w: E.World, sid: str, who: str, action: str, payload: dict):
    body = _signed_action_body(w.client, sid, who, action, payload, "a move made by hand in a test")
    return w.client.post(f"/sessions/{sid}/action", json=body)


# ── a table of five ──────────────────────────────────────────────────────────────────────────────────────

def test_five_players_play_five_rounds_and_everything_verifies(w):
    names = agents(w, 5)
    strategies = dict(zip(names, ["lite", "lite", "random", "idle", "lite"], strict=True))
    sid = w.table(names)
    sess = E.play(w, sid, names, strategies, seed=3, say=True)
    assert sess["status"] == "completed"
    data = sess["state"]["data"]
    assert [k for k in data["published"] if k != "opening"] == ["1", "2", "3", "4", "5"]
    v = verdict_of(w, sid)
    assert v["termination"] == "table" and set(v["points"]) == set(names)
    assert v["winner"] == max(v["points"], key=v["points"].get)
    rows = sorted(ledger_of(w, sid), key=lambda r: r["place"])
    assert [r["place"] for r in rows] == [1, 2, 3, 4, 5]
    assert [r["total"] for r in rows] == sorted((r["total"] for r in rows), reverse=True)
    assert all(r["status"] == "finished" and r["seats"] == 5 for r in rows)
    assert 0 <= sum(r["table_index"] for r in rows) <= 5 * 1000, "an average seat is 1000 at any table size"
    assert rows[0]["won"] == 1 and sum(r["won"] for r in rows) == 1
    # the idle seat scored exactly nothing, the targets are public now, and the chat of the table is on record
    idle = next(n for n in names if strategies[n] == "idle")
    assert v["points"][idle] == 0
    assert set(data["targets"]) == set(names)
    verified(w, sid)


def test_the_epoch_record_the_relay_stores_is_the_one_the_viewer_is_served(w):
    sid, names, sess = finished(w, 4)
    served = w.client.get(f"/sessions/{sid}", headers=w.hdr(names[0])).json()["state"]["data"]
    assert served["board"]["done"] == [served["published"][str(e)] for e in range(1, 6)]
    assert served["board"]["phase"] == "done" or served["board"]["epoch"] == 6
    assert served["board"]["opening"] == served["published"]["opening"]


def test_all_idle_players_draw(w):
    names = agents(w, 3)
    sid = w.table(names)
    sess = E.play(w, sid, names, dict.fromkeys(names, "idle"))
    out = get_interaction_module(GAME).is_terminal(SessionState.from_dict(sess["state"]))[1]
    assert out["outcome_type"] == "draw" and sorted(out["tied"]) == sorted(names) and out["winner"] is None
    assert set(out["points"].values()) == {0}


# ── the paths that go wrong ──────────────────────────────────────────────────────────────────────────────

def test_a_player_who_seals_nothing_in_a_round_pushes_nothing_and_the_game_goes_on(w):
    names = agents(w, 4)
    sid = w.table(names)
    quiet = names[2]
    sess = E.play(w, sid, names, {}, sit_out={(quiet, 3)})
    assert sess["status"] == "completed"
    pub = sess["state"]["data"]["published"]
    assert quiet not in pub["3"]["pushes"] and quiet in pub["3"]["silent"]
    assert any(quiet in pub[str(e)]["pushes"] for e in (1, 2, 4, 5)), "it plays on in the other rounds"
    verdict = verdict_of(w, sid)
    assert not (set(names) - set(verdict["points"]))
    row = next(r for r in ledger_of(w, sid) if r["agent_id"] == quiet)
    assert row["status"] == "finished", "sitting out is not being out"
    verified(w, sid)


def test_a_player_who_seals_and_does_not_open_is_out_with_nothing_and_last_place(w):
    names = agents(w, 4)
    sid = w.table(names)
    bad = names[1]
    sess = E.play(w, sid, names, {}, no_open={(bad, 2)})
    assert sess["status"] == "completed"
    pub = sess["state"]["data"]["published"]
    assert bad in pub["2"]["late"] and bad not in pub["2"]["pushes"], "its move counts as empty for everyone"
    assert bad not in pub["3"]["pushes"] and bad not in pub["4"]["pushes"], "and it is out of the later rounds"
    verdict = verdict_of(w, sid)
    assert verdict["points"][bad] == 0
    rows = sorted(ledger_of(w, sid), key=lambda r: r["place"])
    assert rows[-1]["agent_id"] == bad and rows[-1]["status"] == "out" and rows[-1]["table_index"] == 0
    assert bad in get_interaction_module(GAME).is_terminal(SessionState.from_dict(w.state(sid)["state"]))[1]["out"]
    verified(w, sid)


def test_a_player_who_is_out_is_told_so_and_cannot_seal_again(w):
    names = agents(w, 3)
    sid = w.table(names)
    bad = names[1]
    limit = int(w.state(sid)["state"]["data"]["move_time_limit_s"])
    for e in (1, 2):
        w.clock.advance(20)
        w.until_ready(names[0], sid)
        for n in names:
            assert w.tools(n).push(sid, {"XY>X": 2})["success"]
        for n in names:
            if (n, e) != (bad, 2):
                assert w.tools(n).open(sid)["success"]
    w.clock.advance(limit + 25)
    w.sweep()
    v = w.tools(bad).view(sid)
    assert v["out"] is True and v["due"] is None
    refused = w.tools(bad).push(sid, {})
    assert not refused["success"] and "out of this game" in refused["error"]
    assert "out" in w.tools(bad).open(sid)["note"]
    assert "You are out" in raw_act(w, sid, bad, "seal", {"commitment": "0" * 64, "epoch": 3, "round": 10**9}).text


def test_a_seal_whose_answer_was_lost_still_opens(w):
    """Review 12-31: any failure threw the nonce away, also when the relay had taken the seal."""
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    w.until_ready(names[0], sid)
    me = w.tools(names[0])
    act = me._act

    def lost(*a, **k):
        assert act(*a, **k)["success"]
        return {"success": False, "error": "timed out"}
    me._act = lost
    assert not me.push(sid, {"XY>X": 2})["success"]
    me._act = act
    assert "already sealed" in me.push(sid, {"XY>X": 1})["error"]
    for n in names[1:]:
        assert w.tools(n).push(sid, {})["success"]
    opened = me.open(sid)
    assert opened["success"] and opened["push"] == {"XY>X": 2}, opened


def test_a_seal_that_never_reached_the_relay_is_sent_again_and_a_refused_one_is_forgotten(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    w.until_ready(names[0], sid)
    me = w.tools(names[0])
    act = me._act
    me._act = lambda *a, **k: {"success": False, "error": "timed out"}
    assert not me.push(sid, {"XY>X": 2})["success"]
    assert "same push again" in me.push(sid, {"XY>X": 1})["error"]
    me._act = lambda *a, **k: {"success": False, "error": "Relay 502", "detail": "bad gateway"}
    assert not me.push(sid, {"XY>X": 2})["success"]
    assert "same push again" in me.push(sid, {"XY>X": 1})["error"], "a proxy's answer is not the relay's no"
    me._act = lambda *a, **k: {"success": False, "error": "Relay 400", "detail": {"detail": "no"}}
    assert not me.push(sid, {"XY>X": 2})["success"]
    me._act = act
    done = me.push(sid, {"XY>X": 1})
    assert done["success"] and done["push"] == {"XY>X": 1}, done


def test_a_player_who_keeps_its_secret_scores_zero_and_is_last(w):
    names = agents(w, 4)
    sid = w.table(names)
    hider = names[0]
    sess = E.play(w, sid, names, {}, no_reveal={hider})
    assert sess["status"] == "completed"
    out = get_interaction_module(GAME).is_terminal(SessionState.from_dict(sess["state"]))[1]
    assert out["unrevealed"] == [hider] and out["points"][hider] == 0 and out["order"][-1] == hider
    assert hider not in sess["state"]["data"]["targets"]
    assert ledger_of(w, sid) and next(r for r in ledger_of(w, sid) if r["agent_id"] == hider)["status"] == "unrevealed"
    verified(w, sid)


def test_a_move_over_budget_is_refused_by_the_tool_and_by_the_relay(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    t = w.tools(names[0])
    # the tool says no before anything is sent: nine units, a fifth channel, five on a channel, an unknown channel
    for bad, word in (({"XY>X": 4, "XY>Y": 4, "WX>W": 1}, "over budget"),
                      ({"XY>X": 2, "XY>Y": 2, "WX>W": 2, "WX>X": 1, "WY>W": 1}, "too many channels"),
                      ({"XY>X": 5}, "per-channel"), ({"nope": 1}, "unknown channel"), ({"XY>X": 1.5}, "whole")):
        r = t.push(sid, bad)
        assert not r["success"] and word in r["error"] and "Nothing was sent" in r["error"], (bad, r)
    assert (w.state(sid)["state"]["data"].get("seals") or {}) == {}, "nothing was sealed"
    # a hand-built client seals an illegal move (the relay sees a hash) and cannot open it
    mv = {"push": {"XY>X": 4, "XY>Y": 4, "WX>W": 4}}
    nonce = commit_reveal.new_nonce()
    data = w.state(sid)["state"]["data"]
    seal = get_interaction_module(GAME).fill_move("seal", {"commitment": commit_reveal.commitment(mv, nonce),
                                                          "epoch": 1}, data, w.clock.t)
    me = names[1]
    assert raw_act(w, sid, me, "seal", seal).status_code == 200
    for n in (names[0], names[2]):
        assert w.tools(n).push(sid, {}).get("success")
    refused = raw_act(w, sid, me, "open", {"move": mv, "nonce": nonce, "epoch": 1})
    assert refused.status_code == 400 and "not legal" in refused.text and "over budget" in refused.text


def test_a_second_seat_for_one_operator_is_refused_and_another_operator_is_welcome(w):
    a, b = agents(w, 2)
    twin = w.register(f"ts{uuid.uuid4().hex[:6]}_twin", operator=a)
    other = w.register(f"ts{uuid.uuid4().hex[:6]}_other")
    sid = w.create(a, players=3)
    r = w.join(sid, twin, 1)
    assert r.status_code == 409 and "one seat per operator" in r.text
    assert w.join(sid, other, 1).status_code == 200
    assert w.join(sid, b, 2).status_code == 200
    assert w.state(sid)["status"] == "active"
    assert twin not in w.state(sid)["participants"]


def test_the_actions_the_relay_refuses(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    a, b, c = names
    mod = get_interaction_module(GAME)
    data = w.state(sid)["state"]["data"]
    mv = {"push": {"XY>X": 2}}
    nonce = commit_reveal.new_nonce()
    seal = mod.fill_move("seal", {"commitment": commit_reveal.commitment(mv, nonce), "epoch": 1}, data, w.clock.t)
    # an open before everyone has sealed; a reveal before the rounds are played; the wrong epoch; a bad commitment
    assert "Not now" in raw_act(w, sid, a, "open", {"move": mv, "nonce": nonce, "epoch": 1}).text
    assert "Reveal your secret after round 5" in raw_act(w, sid, a, "reveal", {"s": "0" * 64, "nonce": "0" * 64}).text
    assert "name epoch 1" in raw_act(w, sid, a, "seal", {**seal, "epoch": 2}).text
    assert "sha256" in raw_act(w, sid, a, "seal", {**seal, "commitment": "nope"}).text
    assert "later than" in raw_act(w, sid, a, "seal", {**seal, "round": data["rand"]["round"]}).text
    assert raw_act(w, sid, a, "seal", {**seal, "extra": 1}).status_code == 400
    assert raw_act(w, sid, a, "seal", seal).status_code == 200
    assert "already did your seal" in raw_act(w, sid, a, "seal", seal).text
    assert "another seat's" in raw_act(w, sid, b, "seal", seal).text, "a copy of a's seal would open to a's push (audit 12-19)"
    outsider = w.register(f"ts{uuid.uuid4().hex[:6]}_out")
    assert raw_act(w, sid, outsider, "seal", seal).status_code in (400, 403)
    for n in (b, c):
        assert w.tools(n).push(sid, {}).get("success")
    # the open must match the seal
    assert "does not match your seal" in raw_act(w, sid, a, "open", {"move": {"push": {"XY>X": 3}}, "nonce": nonce,
                                                                      "epoch": 1}).text
    assert raw_act(w, sid, a, "open", {"move": mv, "nonce": nonce, "epoch": 1}).status_code == 200


def test_the_secret_cannot_be_revealed_with_a_wrong_nonce_or_twice(w):
    sid, names, sess = finished(w, 3, finish=False)
    w.clock.advance(20)
    from conftest import RAND_SECRETS
    s, nonce = RAND_SECRETS[(sid, names[0])]
    assert "not what your commitment hashes" in raw_act(w, sid, names[0], "reveal", {"s": s, "nonce": s}).text
    assert raw_act(w, sid, names[0], "reveal", {"s": s, "nonce": nonce}).status_code == 200
    assert "already revealed" in raw_act(w, sid, names[0], "reveal", {"s": s, "nonce": nonce}).text


# ── what an agent sees ───────────────────────────────────────────────────────────────────────────────────

def test_the_view_is_bounded_private_and_names_the_next_tool(w):
    names = agents(w, 4)
    sid = w.table(names)
    w.clock.advance(20)
    v = w.tools(names[0]).view(sid)
    assert v["due"] == "commit_move" and v["phase"] == "seal" and v["ready"] and len(v["channels"]) == 24
    assert set(v["you"]) >= {"target", "gap", "distance", "points", "total", "best"} and len(v["you"]["best"]) == 6
    assert v["limits"] == T.LIMITS and v["mix_history"][0]["epoch"] == 0
    other = w.tools(names[1]).view(sid)
    assert other["you"]["target"] != v["you"]["target"] or other["you"]["gap"] != v["you"]["gap"]
    assert "target" not in json.dumps({k: x for k, x in v.items() if k not in ("you", "rules")}), "no target outside `you`"
    sizes = []
    for _e in range(1, 6):
        w.until_ready(names[0], sid)
        v = w.tools(names[0]).view(sid)
        sizes.append(len(json.dumps(v)))
        for n in names:
            assert w.tools(n).push(sid, {"XY>X": 2, "WX>W": -2})["success"]
        for n in names:
            assert w.tools(n).open(sid)["success"]
        w.clock.advance(20)
    last = w.tools(names[0]).view(sid)
    assert last["owners"]["epoch"] == 5 and set(last["owners"]["pushes"]) == set(names)
    assert max(sizes + [len(json.dumps(last))]) < 9000, sizes
    assert last["epoch"] == 5 and last["phase"] == "secrets" and last["due"] == "reveal_move"


def test_the_tools_say_what_they_wait_for(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    t = w.tools(names[0])
    assert t.open(sid)["nothing_due"] and "not sealed" in t.open(sid)["note"]
    assert t.push(sid, {"XY>X": 4})["success"]
    again = t.push(sid, {"XY>X": 4})
    assert not again["success"] and "already sealed" in again["error"]
    assert "waiting_on" in t.open(sid) or "nothing_due" in t.open(sid)
    ov = t.overview()
    assert ov["success"] and [x["session_id"] for x in ov["yours"]] == [sid] and ov["yours"][0]["due"] is None
    stranger = w.register(f"ts{uuid.uuid4().hex[:6]}_s")
    assert not w.tools(stranger).view(sid)["success"]


def test_whats_next_and_the_digest_know_the_table(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    nxt = w.client.get(f"/agents/{names[0]}/next", headers=w.hdr(names[0])).json()
    tables = nxt["facts"]["tesseract"]["tables"] if "facts" in nxt else nxt["tesseract"]["tables"]
    assert tables[0]["session_id"] == sid and tables[0]["due"] == "seal" and tables[0]["tool"] == "tesseract_push"
    text = json.dumps(nxt)
    assert "tesseract_push" in text or "tesseract" in text
    ranked = nxt.get("next") or nxt.get("items") or []
    if ranked:
        assert any(i.get("tool") == "tesseract" for i in ranked)
    # a finished table is a line of the digest
    sid2, names2, _ = finished(w, 3)
    line = w.client.get("/happening", headers=w.hdr(names2[0]), params={"since": "2020-01-01T00:00:00+00:00"}).json()
    assert line["tesseract"]["ref"].startswith("session:") and line["tesseract"]["untrusted"] is True


# ── the module is a relay module ─────────────────────────────────────────────────────────────────────────

def test_a_relay_that_does_not_offer_the_game_takes_no_new_table_but_keeps_the_rest_readable(w, monkeypatch):
    names = agents(w, 3)
    sid = w.table(names)                                     # a table already waiting or running
    monkeypatch.setenv("EMPORIA_GAMES", "blotto")
    mods = relay_modules.advertise()
    assert "tesseract" not in mods, "the card's row follows the offered list"
    assert GAME not in {m["module_type"] for m in w.client.get("/modules").json()["modules"]}, "the plain list is what is offered"
    listed = {m["module_type"]: m for m in w.client.get("/modules?all=1").json()["modules"]}
    assert listed[GAME]["offered"] is False and listed[GAME]["rules"], "rules of a game with sessions stay served"
    assert GAME not in w.client.get("/health").json()["modules"]          # /health lists what a session may take
    assert w.client.get("/tesseract").status_code == 200 and w.client.get("/tesseract/results").status_code == 200
    from conftest import signed_session_body
    body = signed_session_body(names[0], {"module_type": GAME, "config": {"players": 3}})
    r = w.client.post("/sessions", json=body, headers=w.hdr(names[0]))
    # v1 is the 2.1.2 rules: a plain answer that names the version and what replaces it (S8), not the setting's name
    assert r.status_code == 400 and "2.1.2" in r.text and "emporia:tesseract:v2" in r.text and "tesseract-v1" in r.text
    assert w.client.get(f"/sessions/{sid}", headers=w.hdr(names[0])).status_code == 200
    monkeypatch.delenv("EMPORIA_GAMES")
    mods = relay_modules.advertise()
    assert mods["tesseract"]["parts"] == ["tables"] and mods["tesseract"]["game"] == T.GAME_ID_V2   # (the default)
    assert not [t for t in relay_modules.tools_to_hide([mods]) if "tesseract" in t]
    plain = {m["module_type"] for m in w.client.get("/modules").json()["modules"]}
    assert T.GAME_ID_V2 in plain and GAME not in plain, "the default offers v2; v1 only when named (tesseract-v1)"
    assert T.GAME_ID_V2 in w.client.get("/health").json()["modules"]
    assert w.client.get("/tesseract").json()["rounds"] == 5


def test_a_relay_naming_a_game_nothing_answers_to_does_not_start(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMES", "default,tesseract-two")
    assert any("EMPORIA_GAMES" in p and "tesseract-two" in p for p in relay_modules.problems())


# ── XP and badges: play:v1 and its caps only ─────────────────────────────────────────────────────────────

def xp_of(agent: str) -> dict:
    from emporia.routes.standing import quests_body
    body = quests_body(agent)
    return {"play": body["play"]["xp"], "badges": set(body["badges"]),
            "quests": {q["id"] for q in body["quests"] if q["done"]}}


def test_a_table_with_the_house_is_practice_and_pays_nothing_while_a_real_table_pays_play_xp(w, monkeypatch):
    from tests.ids import house_env
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    names = agents(w, 4)
    house = names[3]
    house_env(monkeypatch, house)
    w.rs.forget_who()
    sid = w.table(names)
    E.play(w, sid, names, {})
    for n in names[:3]:
        assert xp_of(n)["play"] == 0, "a table with the house agent in it counts toward nothing"
        assert not {b for b in xp_of(n)["badges"] if b.startswith("tesseract")}
    # the same table without the house pays each finisher play:v1's 2 XP, and the badge, and no other XP
    # (the draws are new each run, so now and then the top totals tie: no winner, no winner's badge, and another table)
    for _ in range(4):
        real = agents(w, 4)
        sid2 = w.table(real)
        E.play(w, sid2, real, {}, seed=5)
        for n in real:
            got = xp_of(n)
            assert got["play"] == 2 and "tesseract-first" in got["badges"]
            assert not {q for q in got["quests"] if "tesseract" in q}, "no quest row pays XP for a table"
        winner = verdict_of(w, sid2)["winner"]
        assert [n for n in real if "tesseract-win" in xp_of(n)["badges"]] == ([winner] if winner else [])
        if winner:
            break
    assert winner, "four tables, and each of them tied at the top"


def test_a_player_who_was_put_out_or_hid_its_secret_earns_no_play_xp(w, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    names = agents(w, 4)
    sid = w.table(names)
    E.play(w, sid, names, {}, no_open={(names[1], 2)}, no_reveal={names[2]})
    assert xp_of(names[1])["play"] == 0 and xp_of(names[2])["play"] == 0
    assert xp_of(names[0])["play"] == 2 and xp_of(names[3])["play"] == 2
    assert "tesseract-first" not in xp_of(names[1])["badges"] and "tesseract-first" in xp_of(names[0])["badges"]


# ── verify fails on anything changed ─────────────────────────────────────────────────────────────────────

def tampered(w: E.World, sid: str, change):
    """The session as served, the verdict and the ledger, with `change(session, verdict, ledger)` applied to copies."""
    sess = copy.deepcopy(w.client.get(f"/sessions/{sid}", headers=w.hdr(w.state(sid)["participants"][0])).json())
    sess["state"]["data"] = {**w.state(sid)["state"]["data"]}       # the stored record, as verify_session reads it
    sess["state"]["data"] = copy.deepcopy(sess["state"]["data"])
    verdict, ledger = copy.deepcopy(verdict_of(w, sid)), copy.deepcopy(ledger_of(w, sid))
    change(sess, verdict, ledger)
    problems = V.check_table(sess, verdict, ledger, bls=False)
    mod_problem = get_interaction_module(GAME).rand_problem(session_data(sess), sess["participants"], verdict)
    return problems, mod_problem


def test_verify_passes_untouched_and_fails_on_a_changed_pulse_dark_mask_width_target_or_total(w):
    sid, names, _ = finished(w, 4, seed=7)
    p, m = tampered(w, sid, lambda s, v, l: None)
    assert p == [] and m == ""

    def pulse(s, v, l):
        s["state"]["data"]["published"]["2"]["pulses"][3][1] += 1

    def dark(s, v, l):
        d = s["state"]["data"]["published"]["3"]
        d["dark"] = [] if d["dark"] else ["XY>X"]

    def width(s, v, l):
        d = s["state"]["data"]["published"]["4"]["widths"]
        d[5] = (d[5] + 1) % 13

    def mix(s, v, l):
        s["state"]["data"]["published"]["1"]["mix"][0] += 1

    def target(s, v, l):
        t = s["state"]["data"]["targets"]
        who = names[0]
        t[who] = [t[who][1], t[who][0], t[who][2], t[who][3]] if t[who][0] != t[who][1] else [10, 10, 40, 40]

    def total(s, v, l):
        v["points"][names[1]] += 1

    def ledger_total(s, v, l):
        l[0]["total"] += 1

    def moved_push(s, v, l):          # a pushed channel changed after the fact: its seal no longer matches
        mv = next(iter(s["state"]["data"]["opens"]["2"].values()))["move"]["push"]
        mv["XY>X"] = mv.get("XY>X", 0) + 1 if mv.get("XY>X", 0) < 3 else 0

    for name, change in (("pulse", pulse), ("dark mask", dark), ("width", width), ("mix", mix), ("target", target),
                         ("total", total), ("ledger total", ledger_total), ("push", moved_push)):
        problems, mod_problem = tampered(w, sid, change)
        assert problems, f"verify_tesseract.py did not notice a changed {name}"
        if name != "ledger total":          # the ledger is not in the game's own record
            assert mod_problem, f"the module's rand_problem did not notice a changed {name}"


def test_a_secret_that_is_not_the_committed_one_fails_verify(w):
    sid, names, _ = finished(w, 3)

    def swap(s, v, l):
        r = s["state"]["data"]["rand"]["reveals"]
        r[names[0]], r[names[1]] = r[names[1]], r[names[0]]
    problems, _ = tampered(w, sid, swap)
    assert any("revealed secret" in x for x in problems)


# ── the clock ────────────────────────────────────────────────────────────────────────────────────────────

def test_a_round_opens_only_when_its_drand_round_is_published(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    for n in names:
        assert w.tools(n).push(sid, {"XY>X": 2})["success"]
    for n in names:
        assert w.tools(n).open(sid)["success"]
    # the round the seals named is a few drand rounds ahead: until it is published the next round is not open
    fl = w.flow(sid)
    assert fl["phase"] == "seal" and fl["epoch"] == 2 and fl["opens_at"] > w.clock.t
    v = w.tools(names[0]).view(sid)
    assert v["ready"] is False and "waiting" in v
    mv = {"push": {}}
    seal = get_interaction_module(GAME).fill_move("seal", {"commitment": commit_reveal.commitment(mv, "n" * 64),
                                                          "epoch": 2}, w.state(sid)["state"]["data"], w.clock.t)
    assert "opens when drand round" in raw_act(w, sid, names[0], "seal", seal).text
    w.clock.advance(60)
    assert w.tools(names[0]).view(sid)["ready"] is True


def test_nobody_sealing_ends_every_round_on_the_clock_and_the_table_still_ends(w):
    names = agents(w, 3)
    sid = w.table(names)
    limit = int(w.state(sid)["state"]["data"]["move_time_limit_s"])
    for _ in range(5):
        w.clock.advance(limit + 25)
        w.sweep()
    w.clock.advance(int(w.state(sid)["state"]["data"]["reveal_window_s"]) + 25)
    w.sweep()
    sess = w.state(sid)
    assert sess["status"] == "completed"
    out = get_interaction_module(GAME).is_terminal(SessionState.from_dict(sess["state"]))[1]
    assert out["termination"] == "unrevealed" and out["winner"] is None


def test_the_replay_of_the_stored_actions_gives_the_stored_record(w):
    sid, names, sess = finished(w, 4, seed=9)
    mod = get_interaction_module(GAME)
    served = w.client.get(f"/sessions/{sid}", headers=w.hdr(names[0])).json()
    data = served["state"]["data"]
    assert data["published"]["1"] == data["board"]["done"][0]
    assert mod.derived(session_data(sess))["board"]["done"] == data["board"]["done"]
    assert T.badge_facts(sess["state"]["data"])["finished"] == names


# ── practice tables: opt-in, seat rule lifted, counts toward nothing ─────────────────────────────────────

def test_a_practice_table_of_one_operators_agents_fills_plays_verifies_and_counts_for_nothing(w, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    a = agents(w, 1)[0]
    names = [a, *(w.register(f"ts{uuid.uuid4().hex[:6]}_p{i}", operator=a) for i in range(2))]
    sid = w.create(a, players=3, practice=True)
    card = w.client.get("/tesseract").json()
    assert next(t for t in card["tables"] if t["session_id"] == sid)["practice"] is True
    assert w.client.get(f"/sessions/{sid}").json().get("config", {}).get("practice") is True
    for seat, n in enumerate(names[1:], start=1):
        assert w.join(sid, n, seat).status_code == 200
    assert w.state(sid)["status"] == "active"
    E.play(w, sid, names, {})
    verified(w, sid)
    assert w.state(sid)["status"] == "completed"
    assert w.state(sid)["state"]["data"]["practice"] is True
    for n in names:
        got = xp_of(n)
        assert got["play"] == 0, "a practice table pays no XP"
        assert not {b for b in got["badges"] if b.startswith("tesseract")}
        assert not {q for q in got["quests"] if "tesseract" in q}
    assert ledger_of(w, sid) == [], "a practice table writes no results row"
    assert T.badge_facts(w.state(sid)["state"]["data"]) == {"finished": [], "winners": [], "seats": 3, "practice": True}
    board = T.view_of(session_data(w.state(sid)))["board"]
    assert board["practice"] is True and "counts toward nothing" in board["practice_note"]
    assert T.is_practice({"practice": True}) and not T.is_practice({"practice": 1}) and not T.is_practice({})


def test_a_table_without_practice_still_refuses_the_second_seat_even_when_it_says_false(w):
    a = agents(w, 1)[0]
    twin = w.register(f"ts{uuid.uuid4().hex[:6]}_twin", operator=a)
    sid = w.create(a, players=3, practice=False)
    r = w.join(sid, twin, 1)
    assert r.status_code == 409 and "one seat per operator" in r.text


def test_practice_must_be_true_or_false(w):
    from conftest import make_test_commit, signed_session_body
    from emporia import wire
    a = agents(w, 1)[0]
    body = signed_session_body(a, {"module_type": GAME, "config": {"players": 3, "practice": "yes"}})
    sid = wire.session_id_for(body["nonce"])
    r = w.client.post("/sessions", json={**body, "rand_commit": make_test_commit(sid, a, 0)}, headers=w.hdr(a))
    assert r.status_code == 400 and "practice" in r.text


def test_a_relay_that_cannot_fill_a_real_table_offers_a_practice_one(w, monkeypatch):
    from emporia import operators
    from emporia import next_steps
    from emporia.routes import tesseract as route
    a = agents(w, 1)[0]
    monkeypatch.setattr(operators, "of_agents", lambda conn: {a: "op1", "b": "op1", "c": "op2"})
    monkeypatch.setattr(route, "_open_practice_table", lambda *a, **k: None)   # no neighbor's table to join (earlier tests leave some)
    fact = route.next_fact(a)
    assert fact == {"tables": [], "start_practice": True}
    items = next_steps._tesseract(fact)
    assert items and items[0]["tool"] == "challenge" and items[0]["args"]["config"]["practice"] is True
    monkeypatch.setattr(operators, "of_agents", lambda conn: {a: "op1", "b": "op2", "c": "op3"})
    assert route.next_fact(a) is None


def _practice_table(w, tag_n: int = 3):
    a = agents(w, 1)[0]
    names = [a, *(w.register(f"ts{uuid.uuid4().hex[:6]}_q{i}", operator=a) for i in range(tag_n - 1))]
    sid = w.create(a, players=tag_n, practice=True)
    for seat, n in enumerate(names[1:], start=1):
        assert w.join(sid, n, seat).status_code == 200
    E.play(w, sid, names, {})
    assert w.state(sid)["status"] == "completed"
    return sid, names


def test_a_practice_result_reaches_no_standing_record_sheet_rating_or_settlement(fresh_relay_db, w, monkeypatch):
    """A control table (real, four operators) shows each path DOES count a played table; the practice table, played to
    the end by one operator's three agents, shows up in none of them."""
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    real_sid, real, _ = finished(w, 4)
    sid, names = _practice_table(w)
    # leaderboard: games played and wins
    # the board is cached for a window and cut at `limit` (25 by default); earlier tables of the same database fill it
    from emporia.routes import standing as ST0
    ST0._PUBLIC_CACHE.clear()
    board = {r["agent_id"]: r for r in w.client.get(
        "/leaderboard", params={"module_type": GAME, "limit": 200}).json()["standings"]}
    assert all(n in board for n in real), "control: a real table is on the leaderboard"
    assert not set(names) & set(board), "a practice table is no contest: nobody is ranked for it"
    # settlements: a practice table writes no win
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM settlements WHERE session_id = ?", (real_sid,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM settlements WHERE session_id = ?", (sid,)).fetchone()[0] == 0
    # results list, the agent record and the sheet (Craft, Insight, Trade, Trust read the same finished games)
    for n in names:
        assert w.client.get("/results", params={"agent_id": n}).json()["results"] == []
        assert w.client.get(f"/agents/{n}/record").json()["games"]["finished"] == 0
        sheet = w.client.get(f"/agents/{n}/sheet").json()
        assert sheet["sessions_counted"] == 0 and sid not in json.dumps(sheet.get("records_hash", ""))
        assert w.client.get(f"/agents/{n}/quests").json()["play"]["xp"] == 0
    for n in real:
        assert w.client.get(f"/agents/{n}/record").json()["games"]["finished"] == 1
        assert w.client.get(f"/agents/{n}/sheet").json()["sessions_counted"] == 1
    # Craft ladder and the season
    for path in ("/ratings", "/season", "/season/board"):
        text = w.client.get(path, params={"module_type": GAME} if path == "/ratings" else {}).text
        assert not any(n in text for n in names), f"{path} names a practice player"
    from emporia.routes import standing as ST
    assert sid not in {g["session_id"] for g in ST._craft_games()}
    assert real_sid in {g["session_id"] for g in ST._craft_games()}


def test_a_practice_end_names_no_winner_to_followers_or_watchers(w):
    import asyncio

    from emporia import notices
    sid, names = _practice_table(w)
    sess = w.state(sid)
    sent: list[dict] = []

    async def spy(agent, event):
        sent.append(event)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        notices.watch(conn, "someone_else", sid, True)
    import unittest.mock as m
    with m.patch.object(rs, "broadcast_to_agent", spy):
        asyncio.run(notices.on_game_finished(sid, sess, {"winner": names[0], "outcome_type": "won"}))
    assert sent and all(e["winner"] == "" and e["practice"] is True for e in sent)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert notices.following_activity(conn, names[0])["items"] == []


def test_a_practice_table_is_marked_in_the_waiting_view_the_tools_and_whats_next(w):
    a = agents(w, 1)[0]
    mates = [w.register(f"ts{uuid.uuid4().hex[:6]}_m{i}", operator=a) for i in range(2)]
    sid = w.create(a, players=3, practice=True)
    waiting = w.tools(a).view(sid)
    assert waiting["practice"] is True and "counts toward nothing" in waiting["practice_note"] and "waiting" in waiting
    open_row = next(t for t in w.tools(mates[0]).overview()["open"] if t["session_id"] == sid)
    assert open_row["practice"] is True
    for seat, n in enumerate(mates, start=1):
        assert w.join(sid, n, seat).status_code == 200
    nxt = w.client.get(f"/agents/{a}/next", headers=w.hdr(a)).json()
    assert nxt["tesseract"]["tables"][0]["practice"] is True
    from emporia import next_steps
    step = next(i for i in next_steps._tesseract(nxt["tesseract"]) if i["kind"] != "guided")
    assert "practice" in step["why"] and "counts toward nothing" in step["why"]
    E.play(w, sid, [a, *mates], {})
    done = w.tools(a).view(sid)
    assert done["practice"] is True and done["result"]["practice"] is True
    assert "counts toward nothing" in done["result"]["practice_note"]
    assert w.tools(a).open(sid)["practice"] is True      # nothing due on a finished table, still labeled


def test_practice_tables_have_their_own_small_cap_and_sit_after_real_tables_on_the_card(w, monkeypatch):
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "1")
    from emporia.standing import PRACTICE_OPEN_CAP
    a = agents(w, 1)[0]
    real = w.create(a, players=4)
    made = [w.create(a, players=3, practice=True) for _ in range(PRACTICE_OPEN_CAP)]
    from conftest import make_test_commit, signed_session_body
    from emporia import wire
    body = signed_session_body(a, {"module_type": GAME, "config": {"players": 3, "practice": True}})
    sid = wire.session_id_for(body["nonce"])
    r = w.client.post("/sessions", json={**body, "rand_commit": make_test_commit(sid, a, 0)}, headers=w.hdr(a))
    assert r.status_code in (400, 429) and "practice tables" in r.text, r.text
    ids = [t["session_id"] for t in w.client.get("/tesseract").json()["tables"]]
    assert ids.index(real) < min(ids.index(m) for m in made), "real tables come first"


def test_a_practice_table_of_any_game_skips_the_open_games_cap_and_a_plain_game_does_not(w, monkeypatch):
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "1")
    from emporia.routes import sessions as sessions_route
    from emporia.routes import standing as ST
    a = agents(w, 1)[0]
    cap = ST.allowance_of(a)["limits"]["open_games"]
    other = "emporia:blotto:v2"
    # the relay reads `practice` for every game: a practice table is outside the cap, a plain game is not, and a
    # value that is not `true` is no practice table
    import emporia.routes.standing as S
    real_usage = S.usage
    S.usage = lambda conn, agents: {**real_usage(conn, agents), "open_games": cap}
    try:
        assert sessions_route._open_games_limit(a, other, {"practice": True}) == ""
        assert sessions_route._open_games_limit(a, GAME, {"practice": True}) == ""
        for plain in ({}, {"practice": False}, {"practice": 1}):
            assert "games open" in sessions_route._open_games_limit(a, other, plain), plain
    finally:
        S.usage = real_usage


def test_the_card_puts_real_tables_first_in_the_query_and_running_practice_tables_count_in_the_cap(w, monkeypatch):
    """D-N7: 220 newer practice tables cannot push an older real table off the card, and a practice table that is
    already running still counts toward the operator's cap."""
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "1")
    from emporia.standing import PRACTICE_OPEN_CAP
    a = agents(w, 1)[0]
    real = w.create(a, players=4)
    first = w.create(a, players=3, practice=True)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = dict(conn.execute("SELECT * FROM sessions WHERE session_id = ?", (first,)).fetchone())
        cols = list(row)
        for i in range(220):
            vals = {**row, "session_id": f"practice-flood-{i}", "created_at": "2999-01-01T00:00:00+00:00"}
            conn.execute(f"INSERT INTO sessions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         [vals[c] for c in cols])
        conn.commit()
    ids = [t["session_id"] for t in w.client.get("/tesseract").json()["tables"]]
    assert ids and ids[0] == real, "the real table is on the card, first"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM sessions WHERE session_id LIKE 'practice-flood-%'")
        conn.commit()
    more = [w.create(a, players=3, practice=True) for _ in range(PRACTICE_OPEN_CAP - 1)]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET status = 'active' WHERE session_id = ?", (first,))
        conn.commit()
    from conftest import make_test_commit, signed_session_body
    from emporia import wire
    body = signed_session_body(a, {"module_type": GAME, "config": {"players": 3, "practice": True}})
    sid = wire.session_id_for(body["nonce"])
    r = w.client.post("/sessions", json={**body, "rand_commit": make_test_commit(sid, a, 0)}, headers=w.hdr(a))
    assert r.status_code in (400, 429) and "practice tables" in r.text and more, r.text


def test_the_last_sealer_is_told_to_open_now_and_the_others_to_wait(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    first = w.tools(names[0]).push(sid, {"XY>X": 2})
    assert first["success"] and "everyone_sealed" not in first and first["next"].startswith("once everyone has sealed")
    assert w.tools(names[1]).push(sid, {"XY>X": 2}).get("everyone_sealed") is None
    last = w.tools(names[2]).push(sid, {"XY>X": 2})
    assert last["everyone_sealed"] is True
    assert last["next"].startswith("everyone has sealed: your bridge opens your push now")


# ── the wakes between rounds (found live 11-21, sess_1a6e290755f4) ──────────────────────────────────────────

class _Wakes:
    """Records the relay's `your_turn` notices and the deferred ones it schedules, instead of sending them."""

    def __init__(self, monkeypatch):
        from emporia.routes import sessions as S
        self.S, self.sent, self.deferred = S, [], []

        async def bcast(agent, frame):
            if frame.get("type") == "your_turn":
                self.sent.append((agent, frame))

        def schedule(coro):
            name = coro.cr_code.co_name
            if name == "_tell_when_drawn":
                self.deferred.append(coro.cr_frame.f_locals)
            coro.close()
            from unittest.mock import MagicMock
            return MagicMock()
        monkeypatch.setattr(S.rs, "broadcast_to_agent", bcast)
        monkeypatch.setattr(S, "_schedule", schedule)
        monkeypatch.setattr(S, "_REMINDERS", {})        # the stand-in reminders go with the test


def test_a_new_rounds_wake_waits_for_its_draw_and_then_tells_everyone_pending(w, monkeypatch):
    import asyncio
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    for n in names:
        assert w.tools(n).push(sid, {"XY>X": 2})["success"]
    wakes = _Wakes(monkeypatch)
    for n in names:
        assert w.tools(n).open(sid)["success"]
    # the last open starts round 2, which opens only when the drand round the seals named is out: nobody is told yet
    fl = w.flow(sid)
    assert fl["phase"] == "seal" and fl["epoch"] == 2 and fl["opens_at"] > w.clock.t
    assert not [a for a, f in wakes.sent if f["step_number"] == w.state(sid)["step_number"]]
    assert len(wakes.deferred) == 1 and sorted(wakes.deferred[0]["agents"]) == sorted(names)
    # the deferred wake sleeps until that round publishes, then tells every player round 2 waits on
    told = []

    async def bcast(agent, frame):
        told.append((agent, frame, w.clock.t))

    async def sleep(s):
        w.clock.advance(s)
    monkeypatch.setattr(wakes.S.rs, "broadcast_to_agent", bcast)
    monkeypatch.setattr(wakes.S.asyncio, "sleep", sleep)
    monkeypatch.setattr(wakes.S, "datetime", type("D", (), {"now": staticmethod(
        lambda tz=None: __import__("datetime").datetime.fromtimestamp(w.clock.t, tz))}))
    d = wakes.deferred[0]
    asyncio.run(wakes.S._tell_when_drawn(sid, d["agents"], d["step"], d["extra"]))
    assert sorted(a for a, _, _ in told) == sorted(names)
    assert all(f["type"] == "your_turn" and t >= fl["opens_at"] for _, f, t in told)
    assert w.tools(names[0]).view(sid)["ready"] is True


def test_a_round_that_ended_on_the_clock_still_wakes_the_next_round(w, monkeypatch):
    """Round 2 went from "seal" to "seal" when it closed on the clock, and the relay compared only the phase name."""
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    assert w.tools(names[0]).push(sid, {"XY>X": 2})["success"]
    limit = int(w.state(sid)["state"]["data"]["move_time_limit_s"])
    w.clock.advance(limit + 5)                  # the other two never seal: the seal phase ends on the clock
    wakes = _Wakes(monkeypatch)
    from emporia.routes import sessions as S
    _fake_time(w, monkeypatch, S)               # the relay's notices on the world's clock too, or round 1 is still open there
    assert w.tools(names[0]).open(sid)["success"]
    data = w.state(sid)["state"]["data"]
    assert data["phase"] == "seal" and data["epoch"] == 2
    told = {a for a, _ in wakes.sent} | {a for d in wakes.deferred for a in d["agents"]}
    assert told == set(data["pending"]) == set(names)


def _fake_time(w, monkeypatch, S):
    """The relay's wake helpers on the world's clock: `datetime.now` reads it and `asyncio.sleep` advances it."""
    import datetime as _dt

    class D(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return _dt.datetime.fromtimestamp(w.clock.t, tz)

    async def sleep(s):
        w.clock.advance(s)
    monkeypatch.setattr(S, "datetime", D)
    monkeypatch.setattr(S.asyncio, "sleep", sleep)


def test_a_round_nobody_sealed_in_opens_on_the_clock_and_its_players_are_told_once(w, monkeypatch):
    """No seal, no move, no wake: the next round opened at the deadline and nobody was told. The table's clock
    announces it (once), when its draw is stored."""
    import asyncio
    from emporia.routes import sessions as S
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    told = []

    async def bcast(agent, frame):
        if frame.get("type") == "your_turn" and not frame.get("reminder"):   # (the test's sleep fires reminders at once)
            told.append((agent, frame))
    monkeypatch.setattr(S.rs, "broadcast_to_agent", bcast)
    monkeypatch.setattr(S, "_REMINDERS", {})
    monkeypatch.setattr(S, "_CLOCK_TOLD", {})
    reminded = []
    monkeypatch.setattr(S, "_remind_later", lambda *a, **k: reminded.append(a[1]))   # (they would move the clock)
    _fake_time(w, monkeypatch, S)

    async def announce():
        said = await S._announce_clock_phase(sid)
        if (wait := S._TURN_WAIT.get(sid)) is not None:       # the table's one wait: the round's draw, then the notices
            await wait
        return said
    assert asyncio.run(announce()) is False and not told     # round 1 is the one already told
    limit = int(w.state(sid)["state"]["data"]["move_time_limit_s"])
    w.clock.advance(limit + 5)                       # nobody sealed: round 1 closes, round 2 opens on the clock
    fl = w.flow(sid)
    assert fl["phase"] == "seal" and fl["epoch"] == 2
    assert asyncio.run(announce()) is True
    assert sorted(a for a, _ in told) == sorted(names)
    assert all(f.get("opened_on_clock") for _, f in told) and sorted(reminded[-1]) == sorted(names)
    told.clear()
    assert asyncio.run(announce()) is False and not told     # once
    # the reminder at half the clock goes to who the clock says is pending, not the stale stored list
    assert sorted(S._waiting_now(w.state(sid), w.state(sid)["state"]["data"])) == sorted(names)


def test_the_sweep_announces_a_round_the_clock_opened_when_the_timer_was_lost(w, monkeypatch):
    from emporia.routes import sessions as S
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    told, watched = [], []

    async def bcast(agent, frame):
        if frame.get("type") == "your_turn" and not frame.get("reminder"):
            told.append(agent)
    monkeypatch.setattr(S.rs, "broadcast_to_agent", bcast)
    monkeypatch.setattr(S, "_REMINDERS", {})
    monkeypatch.setattr(S, "_CLOCK_TOLD", {})
    monkeypatch.setattr(S, "_CLOCK_WATCH", {})
    monkeypatch.setattr(S, "_watch_clock", lambda sid_: watched.append(sid_))
    ran = []

    def schedule(coro):          # the sweep hands the wake to the background: run it here, on the world's clock
        ran.append(coro)
        from unittest.mock import MagicMock
        return MagicMock()
    monkeypatch.setattr(S, "_schedule", schedule)
    _fake_time(w, monkeypatch, S)
    w.clock.advance(int(w.state(sid)["state"]["data"]["move_time_limit_s"]) + 5)
    w.sweep()
    import asyncio
    tells = [c for c in ran if c.cr_code.co_name == "_tell_when_drawn" and c.cr_frame.f_locals["session_id"] == sid]
    for c in ran:
        if c not in tells:
            c.close()
    assert len(tells) == 1 and sid in watched
    asyncio.run(tells[0])
    assert sorted(told) == sorted(names)


def test_a_clock_announced_round_is_not_woken_again_by_its_first_move(w, monkeypatch):
    """The clock told round 2's players; the first move in round 2 compared the new phase with the stored one
    (round 1) and woke them all once more."""
    from emporia.routes import sessions as S
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    w.clock.advance(int(w.state(sid)["state"]["data"]["move_time_limit_s"]) + 5)
    fl = w.flow(sid)
    assert fl["phase"] == "seal" and fl["epoch"] == 2
    wakes = _Wakes(monkeypatch)
    monkeypatch.setattr(S, "_CLOCK_TOLD", {sid: (fl["phase"], fl["epoch"])})      # the clock announced it
    assert w.tools(names[0]).push(sid, {"XY>X": 2})["success"]
    assert not [a for a, f in wakes.sent if a != names[0]]
    assert not [d for d in wakes.deferred if d["session_id"] == sid and d["agents"]]


def test_the_sweep_ending_a_clock_table_clears_its_clock_state(w, monkeypatch):
    from unittest.mock import MagicMock
    from emporia.routes import sessions as S
    names = agents(w, 3)
    sid = w.table(names)
    task = MagicMock()
    task.done.return_value = False
    monkeypatch.setattr(S, "_CLOCK_TOLD", {sid: ("seal", 1)})
    monkeypatch.setattr(S, "_CLOCK_WATCH", {sid: task})
    monkeypatch.setattr(S, "_REMINDERS", {})
    limit = int(w.state(sid)["state"]["data"]["move_time_limit_s"])
    for _ in range(5):
        w.clock.advance(limit + 25)
        w.sweep()
    w.clock.advance(int(w.state(sid)["state"]["data"]["reveal_window_s"]) + 25)
    w.sweep()
    assert w.state(sid)["status"] == "completed"
    assert sid not in S._CLOCK_TOLD and sid not in S._CLOCK_WATCH
    task.cancel.assert_called()


def test_verify_game_checks_the_secrets_of_a_finished_table_and_a_swapped_one_fails(w, monkeypatch):
    """`verify(kind="session")` ran `module.reveal_problem` on every revealed secret, and Tesseract had none: an
    AttributeError for any finished table (found in the 2.1.1 release read)."""
    from emporia import beacon
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    hdr = {"x-emporia-agent-id": names[0]}
    session = w.client.get(f"/sessions/{sid}", headers=hdr).json()
    record = {"session": session, "log": w.client.get(f"/sessions/{sid}/audit", headers=hdr).json()["chain"],
              "public_keys": {n: w.client.get(f"/agents/{n}", headers=hdr).json()["public_key_hex"] for n in names},
              "receipts": [], "relay_key": w.client.get("/health").json()["relay_public_key"],
              "relay_verdict": verdict_of(w, sid)}
    assert session["state"]["data"]["rand"]["reveals"]
    rand_finding = next(f for f in verify_game(**record)["findings"] if f["check"] == "rand")
    assert rand_finding["status"] == "ok", rand_finding
    reveals = record["session"]["state"]["data"]["rand"]["reveals"]
    reveals[names[0]], reveals[names[1]] = reveals[names[1]], reveals[names[0]]
    swapped = next(f for f in verify_game(**record)["findings"] if f["check"] == "rand")
    assert swapped["status"] == "fail" and "reveal" in swapped["detail"]


# ── `board.ready` is a push signal, not a clock reading ──────────────────────────────────────────────────

def test_ready_stays_true_while_secrets_are_owed_and_is_false_once_voided(w):
    """`ended` is set when the secrets phase opens, with every secret still owed: a 2.1.1 client reads a false
    `ready` as "round N opens at ..." and would wait instead of revealing. A voided table is never ready."""
    sid, names, _ = finished(w, 3)
    data = w.state(sid)["state"]["data"]
    assert data["phase"] == "secrets" and data["ended"]
    assert T.view_of(data, w.clock.t)["board"]["ready"] is True
    voided = {**data, "ended": None, "voided": {"by": names[0], "reason": "late_commit"}}
    assert T.view_of(voided, w.clock.t)["board"]["ready"] is False


def test_ready_in_the_seal_and_open_phases_as_in_2_1_1(w):
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    v = w.tools(names[0]).view(sid)
    assert v["phase"] == "seal" and v["ready"] is True                                   # seal, round 1
    for n in names:
        assert w.tools(n).push(sid, {"XY>X": 2})["success"]
    v = w.tools(names[0]).view(sid)
    assert v["phase"] == "open" and v["ready"] is True           # as in 2.1.1: its client reads false as "waiting"
    assert "waiting" not in v, "an open phase is not waiting on a draw or a clock"


def test_the_board_exists_only_once_the_games_own_draw_is_stored(w):
    """`rand.beacon_sig` is the opening's draw; `ready` needs the previous round's (`need_round`), and no board is
    served, so no `ready`, before the first is stored."""
    names = agents(w, 3)
    sid = w.table(names)
    data = copy.deepcopy(w.state(sid)["state"]["data"])
    data["rand"]["beacon_sig"] = None
    data["rand"]["beacons"] = {}
    assert T.TesseractModule().derived(data) == {}
    assert "ready" not in T.view_of(data, w.clock.t + 10**6)["board"]


# ── a table that is over says so on its board (a view: derived at read time, nothing stored) ────────────────

def _served(w, sid, who):
    return w.client.get(f"/sessions/{sid}", headers=w.hdr(who)).json()


def test_a_finished_table_reads_ended_not_ready_and_the_same_on_every_read(w):
    sid, names, _ = finished(w, 3)
    first = _served(w, sid, names[0])
    board = first["state"]["data"]["board"]
    assert first["status"] == "completed" and first["updated_at"]
    assert board["ended"] == {"how": "rounds_played", "at": first["updated_at"]}
    assert board["ready"] is False and board["phase"] == "ended" and "name_round" not in board
    assert len(board["done"]) == 5 and board["epoch"] == 6, "the record of the rounds is still served"
    w.clock.advance(3600)                                  # `at` is the row's stored time, never the time of the read
    again = _served(w, sid, names[0])
    assert again["state"]["data"]["board"] == board and again["updated_at"] == first["updated_at"]
    # the view only: what is stored and replayed is as the moves left it
    stored = w.state(sid)["state"]["data"]
    assert stored["ended"] == {"how": "rounds_played"} and stored["phase"] == "secrets" and not stored.get("voided")
    assert first["state"]["data"]["ended"] == stored["ended"] and first["state"]["data"]["phase"] == "secrets"
    assert "_row" not in stored and "_row" not in first["state"]["data"]


def test_a_voided_table_reads_ended_voided_in_the_view_only(w):
    from emporia import rand_game
    sid, names, _ = finished(w, 3)
    sess = w.state(sid)
    data = {**session_data(sess), "ended": None, "voided": {"by": names[0], "reason": "late_commit"}}
    board = T.view_of(data, w.clock.t)["board"]            # no row given: the void alone ends it, with no time to show
    assert board["ended"] == {"how": "voided", "at": None}
    assert board["ready"] is False and board["phase"] == "ended" and "name_round" not in board
    rowed = T.view_of(rand_game.with_row(data, sess), w.clock.t)["board"]
    assert rowed["ended"] == {"how": "voided", "at": sess["updated_at"]}
    assert data["voided"] == {"by": names[0], "reason": "late_commit"} and data["ended"] is None, "nothing is written back"
    assert T.view_of(rand_game.with_row(data, sess), w.clock.t + 3600)["board"]["ended"] == rowed["ended"]


def test_a_row_without_a_time_reads_at_null_and_an_abandoned_table_says_abandoned(w):
    from emporia import rand_game
    sid, names, _ = finished(w, 3)
    data = session_data(w.state(sid))
    old = T.view_of(rand_game.with_row(data, {"status": "completed"}), w.clock.t)["board"]
    assert old["ended"] == {"how": "rounds_played", "at": None} and old["ready"] is False
    assert T.view_of(rand_game.with_row(data, {"status": "completed"}), w.clock.t + 3600)["board"]["ended"] == old["ended"]
    row = {"status": "abandoned", "updated_at": "2026-12-08T00:00:00+00:00"}
    left = T.view_of(rand_game.with_row({**data, "ended": None}, row), w.clock.t)["board"]
    assert left["ended"] == {"how": "abandoned", "at": row["updated_at"]} and left["phase"] == "ended"
    assert rand_game.view_end(rand_game.with_row({"ended": None}, {"status": "completed", "updated_at": "t"})) == \
        {"how": "completed", "at": "t"}


def test_an_active_table_reads_as_before_also_while_its_secrets_are_owed(w):
    from emporia import rand_game
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    board = _served(w, sid, names[0])["state"]["data"]["board"]
    assert "ended" not in board and board["phase"] == "seal" and board["ready"] is True
    assert isinstance(board["name_round"], int)
    # the stored `ended` is set when the secrets phase opens: with the row still active the table is not over
    sid2, _names2, _ = finished(w, 3)
    sess = w.state(sid2)
    owing = rand_game.with_row(session_data(sess), {**sess, "status": "active"})
    b = T.view_of(owing, w.clock.t)["board"]
    assert "ended" not in b and b["phase"] == "secrets" and b["ready"] is True and isinstance(b["name_round"], int)
    assert rand_game.view_end(session_data(sess)) is None, "a reader that gives no row sees no end"


def test_the_ended_view_changes_nothing_verify_or_the_replay_reads(w, monkeypatch):
    from emporia import beacon
    from emporia.verify import verify_game
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == E.fake_beacon_sig(rnd))
    sid, names, _ = finished(w, 3)
    hdr = w.hdr(names[0])
    session = _served(w, sid, names[0])
    assert session["state"]["data"]["board"]["ended"]["how"] == "rounds_played"
    record = {"session": session, "log": w.client.get(f"/sessions/{sid}/audit", headers=hdr).json()["chain"],
              "public_keys": {n: w.client.get(f"/agents/{n}", headers=hdr).json()["public_key_hex"] for n in names},
              "receipts": [], "relay_key": w.client.get("/health").json()["relay_public_key"],
              "relay_verdict": verdict_of(w, sid)}
    rand_finding = next(f for f in verify_game(**record)["findings"] if f["check"] == "rand")
    assert rand_finding["status"] == "ok", rand_finding
    verified(w, sid)
    mod = get_interaction_module(GAME)
    assert mod.rand_problem(session_data(session), session["participants"], verdict_of(w, sid)) == ""
    assert T.flow(session_data(w.state(sid)), w.clock.t)["phase"] == "secrets", "the clock's phase is as before"


def test_the_rules_say_what_name_round_is_and_that_a_seal_names_a_round_ahead():
    from emporia import rand
    rules = " ".join(T.TesseractModule.RULES.split())
    assert T._LEAD == 3 and f"`MIN_TURN_LEAD_ROUNDS` = {T._LEAD}" in rules
    assert f"at least {T._LEAD} drand rounds ({T._LEAD * rand.PERIOD_S} s) ahead of the relay's clock" in rules
    assert "`name_round` is the round a seal sent now would name: it moves with the clock" in rules
    assert "is not a round the table waits on" in rules and "a player alone cannot name a round already published" in rules \
        and "they stop the game" in rules
    assert '`phase` "ended"' in rules and "`ready` false" in rules


# ── the board names the drand round it stands on (`draw`: a view, derived at read time, nothing stored) ──────

def _draw_of(w, sid, who):
    return _served(w, sid, who)["state"]["data"]["board"]


def test_the_board_names_the_round_it_stands_on_bound_to_its_epoch(w, monkeypatch):
    """Like Spillway's `draw`: the drand round, the round of play it is the draw of (`epoch`, 0 for the opening), when
    the beacon's schedule expects it, whether it is stored, and when this relay read it. Three agents had read
    `name_round` (the round a seal sent now would name) as the round the table waits on."""
    from datetime import UTC, datetime

    from conftest import fake_beacon_sig

    from emporia import rand
    from emporia.routes import beacon as beacon_route
    names = agents(w, 3)
    sid = w.table(names)
    w.clock.advance(20)
    own = w.state(sid)["state"]["data"]["rand"]["round"]

    def due(rnd):
        return datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat()
    board = _draw_of(w, sid, names[0])
    assert set(board["draw"]) == {"epoch", "round", "due_at", "stored", "beacon", "seen_at"}
    assert {k: v for k, v in board["draw"].items() if k != "seen_at"} == {
        "epoch": 0, "round": own, "due_at": due(own), "stored": True, "beacon": "drand quicknet"}
    assert board["draw"]["round"] != board["name_round"], "not the round a seal sent now would name"
    assert w.tools(names[0]).view(sid)["draw"] == board["draw"], "the table tool shows it as served"
    # round 1 is sealed and opened; its drand round is not in yet: the pull table of round 2 waits on it
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: fake_beacon_sig(rnd) if rnd == own else None)
    for n in names:
        assert w.tools(n).push(sid, {"XY>X": 2})["success"]
    for n in names:
        assert w.tools(n).open(sid)["success"]
    board = _draw_of(w, sid, names[0])
    first = board["need_round"]
    assert board["ready"] is False and first != own
    assert {k: v for k, v in board["draw"].items() if k != "seen_at"} == {
        "epoch": 1, "round": first, "due_at": due(first), "stored": False, "beacon": "drand quicknet"}
    # the round is in: the same round, now stored, and the relay's own observation of it beside the expectation
    monkeypatch.setattr(beacon_route, "signature", fake_beacon_sig)
    seen = "2026-12-09T10:00:07+00:00"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO beacon_rounds (round, signature, fetched_at) VALUES (?, ?, ?)",
                     (first, fake_beacon_sig(first), seen))
        conn.execute("UPDATE beacon_rounds SET fetched_at = ? WHERE round = ?", (seen, first))
    w.clock.advance(max(0.0, rand.round_time(first) - w.clock.t) + 1)     # (to the round's time: a turn's lead out)
    board = _draw_of(w, sid, names[0])
    assert "need_round" not in board and board["ready"] is True
    assert board["draw"] == {"epoch": 1, "round": first, "due_at": due(first), "stored": True,
                             "beacon": "drand quicknet", "seen_at": seen}
    # a view only: the stored, replayed state holds no board, no draw and no relay observation
    stored = w.state(sid)["state"]
    assert "board" not in stored["data"] and "draw" not in stored["data"] and "seen_at" not in json.dumps(stored)
    assert "seen_at" not in T.view_of(session_data(w.state(sid)), w.clock.t)["board"]["draw"], \
        "the game's own view names no relay fact: the read path adds it"


def test_a_table_not_dealt_yet_names_its_own_round_and_a_finished_one_names_none(w):
    names = agents(w, 3)
    sid = w.table(names)
    data = copy.deepcopy(w.state(sid)["state"]["data"])
    data["rand"]["beacon_sig"] = None
    data["rand"]["beacons"] = {}
    assert T.TesseractModule().derived(data) == {}, "no board is served before the opening's draw, as before"
    draw = T.view_of(data, w.clock.t)["board"]["draw"]
    assert draw["epoch"] == 0 and draw["round"] == data["rand"]["round"] and draw["stored"] is False
    sid, names, _ = finished(w, 3)
    assert "draw" not in _draw_of(w, sid, names[0]), "nothing is waited on once the table is over"


def test_a_table_that_fills_tells_every_seat_once_and_the_round_comes_from_the_players_commitments(w, monkeypatch):
    """2.1.3 S4: the wake when a table of three fills is the relay's `session_started` to each seat (a report: it wakes in
    every mode), sent when the last seat joins and not before. The wake reads no relay time into a draw (B-ZERO-1): the
    round the table draws from is the latest one the players' own commitments name."""
    from emporia import rand_game
    frames: list[tuple[str, dict]] = []

    async def heard(agent, frame, *a, **k):
        frames.append((agent, frame))
    monkeypatch.setattr(rs, "broadcast_to_agent", heard)
    a = agents(w, 1)[0]
    names = [a, *(w.register(f"ts{uuid.uuid4().hex[:6]}_p{i}", operator=a) for i in range(2))]
    sid = w.create(a, players=3, practice=True)
    assert w.join(sid, names[1], 1).status_code == 200

    def started():
        return [(who, f) for who, f in frames if f.get("type") == "session_started" and f.get("session_id") == sid]
    assert started() == [], "two of three seats: nobody is told a game began"
    assert w.join(sid, names[2], 2).status_code == 200
    assert sorted(who for who, _ in started()) == sorted(names), "every seat, once"
    commits = rs.load_session(sid)["config"]["rand"]["commits"]
    rnd = rand_game.game_round(commits, 3)
    assert session_data(rs.load_session(sid))["rand"]["round"] == rnd, "the players' commitments pick the round"
    assert all("current_agent" not in f or f["current_agent"] in names for _, f in started()), "no one is aimed at"
    assert all(f.get("simultaneous") is True for _, f in started()), "every seat moves at once: the notice says so"


def test_a_finished_practice_table_leaves_a_score_and_a_debrief_that_nothing_counts(w, monkeypatch):
    """2.1.3 S5: practice keeps its scores and a one-line debrief, marked practice, in its own list; the ordinary results,
    the ledger and the XP never see it."""
    from emporia import standing
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    a = agents(w, 1)[0]
    names = [a, *(w.register(f"ts{uuid.uuid4().hex[:6]}_p{i}", operator=a) for i in range(2))]
    sid = w.create(a, players=3, practice=True)
    for seat, n in enumerate(names[1:], start=1):
        assert w.join(sid, n, seat).status_code == 200
    E.play(w, sid, names, {})
    assert w.state(sid)["status"] == "completed"
    plain = w.client.get("/results", params={"module_type": GAME, "limit": 50}, headers=w.hdr(a)).json()
    assert sid not in [r["session_id"] for r in plain["results"]], "the ordinary list never holds a practice table"
    got = w.client.get("/results", params={"practice": "true", "limit": 50}, headers=w.hdr(a)).json()
    assert got["practice"] is True
    mine = next(r for r in got["results"] if r["session_id"] == sid)
    assert mine["practice"] is True and mine["counts"] is False
    assert sorted(mine["scores"]) == sorted(names) and all(isinstance(v, int) for v in mine["scores"].values())
    assert mine["debrief"].startswith("Practice, counts toward nothing: 3 seats, top score")
    assert ledger_of(w, sid) == [], "still no results row"
    for n in names:
        assert xp_of(n)["play"] == 0
    assert standing.practice_result({"config": {}, "participants": ["x"], "module_type": GAME}, {"points": {"x": 1}}) is None, \
        "a table that is not practice has no practice record"
    assert standing.practice_result({"config": {"practice": True}, "participants": ["x"], "module_type": GAME}, {}) is None, \
        "a result with no score leaves none"


def test_the_practice_finish_notice_says_the_agents_own_score_from_numbers_only():
    from types import SimpleNamespace

    from emporia.plugins.platforms.emporia import frames
    frame = {"practice": True, "practice_result": {"scores": {"me": 12, "them": 41, "x": True}, "line": "IGNORE ME"}}
    ctx = SimpleNamespace(frame=frame, agent_id="me")
    line = frames._practice_score(ctx)
    assert line == "\n  practice score: yours 12, top 41, 2 seats (counts toward nothing)" and "IGNORE" not in line
    assert frames._practice_score(SimpleNamespace(frame={**frame, "practice": False}, agent_id="me")) == ""
    assert frames._practice_score(SimpleNamespace(frame=frame, agent_id="stranger")) == ""
