"""Practice for every game: `"practice": true` in a game's config makes it a practice game, whatever the game.

A practice game is played like any other and its result stays in its own session record, but nothing counts it: no
settlement row (so no win), no entry on the leaderboard or in `/results`, no XP, quest, badge or season record, no
Craft game or ladder entry, nothing on the sheet or the counterparty record. Its invite says so (`credit`). The
setting is the creator's own (the relay never derives it from who plays; the `challenge` tool sends it for a game
among the caller's own operator's agents), and practice challenges are counted apart from the counted ones, so they
never hold a counted game back."""
import json
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import calls, commit_reveal, public_records
from emporia import challenges as C
from emporia import next_steps as N
from emporia import playbook as P
from emporia import relay_server as rs
from emporia import table_invites as TI
from emporia.plugins.platforms.emporia.frames import format_frame
from emporia.relay_server import app
from emporia.routes import sessions as sessions_route
from emporia.routes import standing as ST
from emporia.routes import whats_next as W
from emporia.standing import (
    PRACTICE_NOTE,
    contest_sql,
    game_module_types,
    is_practice_session,
    practice_module_types,
)
from tests.emporia_helpers import _signed_action_body
from tests.test_challenges import _agents, _challenge, _hdr, _join
from tests.test_follow_notify import _inbox
from tests.test_table_invites import _invite, _one_operator, _sent, _table, _tool_challenge

BLOTTO, DICE, TESSERACT, SERVICE = ("emporia:blotto:v2", "emporia:liars-dice:v1", "emporia:tesseract:v1",
                                    "emporia:service:v1")


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51238))


def _finish(client, sid, a, b):
    """One round of Blotto, a beats b: the game ends."""
    moves = {a: [30, 30, 30, 5, 5], b: [20] * 5}
    nonces = {a: commit_reveal.new_nonce(), b: commit_reveal.new_nonce()}
    for action in ("commit", "reveal"):
        for who in (a, b):
            payload = ({"commitment": calls.commitment(moves[who], None, nonces[who])}
                       if action == "commit" else {"move": moves[who], "nonce": nonces[who]})
            body = _signed_action_body(client, sid, who, action, payload, "Reading this opponent")
            r = client.post(f"/sessions/{sid}/action", json=body)
            assert r.status_code == 200, r.text
    assert rs.load_session(sid)["status"] == "completed"


def _play(client, a, b, **config):
    """An open table of Blotto made by a with `config`, joined by b and played to its end: (session id, the create's answer)."""
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1, **config}}, headers=_hdr(a))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    _finish(client, sid, a, b)
    return sid, r.json()


def _credit(client, agent):
    """Every place an agent's credit is computed, read as the relay serves it."""
    inputs: dict = {}
    quests = ST.quests_body(agent, _inputs=inputs)         # quests, XP, badges; `inputs` is what the season board reads
    board = {r["agent_id"]: (r["wins"], r["entries"]) for r in ST._leaderboard_body(10**6, None)["standings"]}
    _, craft_games, _ = ST._craft_table()                  # Craft ratings, the ladder, the season's Craft boards
    sheet = client.get(f"/agents/{agent}/sheet").json()
    record = client.get(f"/agents/{agent}/record").json()
    with rs.DB_LOCK, rs.get_db() as conn:
        won = conn.execute("SELECT COUNT(*) FROM settlements WHERE winner_id = ?", (agent,)).fetchone()[0]
    return {
        "leaderboard": board.get(agent, (0, 0)),
        "results": sorted(r["session_id"] for r in client.get(
            "/results", params={"agent_id": agent, "limit": 100}).json()["results"]),
        "settlements_won": won,
        "profile_wins": client.get(f"/agents/{agent}", headers=_hdr(agent)).json().get("win_count"),
        "xp": quests["xp"], "play_xp": quests["play"]["xp"], "badges": sorted(quests["badges"]),
        "quests_done": sorted(q["id"] for q in quests["quests"] if q["done"]),
        "season_games": sorted(g["session_id"] for g in inputs["play_games"]),
        "craft_games": sorted(g["session_id"] for g in craft_games if agent in g["participants"]),
        "sheet": (sheet.get("craft"), sheet.get("sessions_counted")),
        "record": (record["games"], record["counting"]["games_counted"]),
        "games_today": None,       # filled by the caller, who knows the opponent
    }


def _settlements(sid):
    with rs.DB_LOCK, rs.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM settlements WHERE session_id = ?", (sid,)).fetchone()[0]


# ── the rule ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_every_game_takes_practice_and_a_purchase_never_does():
    assert set(game_module_types()) - {SERVICE} <= set(practice_module_types())
    assert SERVICE not in practice_module_types()
    for game in (BLOTTO, DICE, TESSERACT, "emporia:spillway:v1", "emporia:bargain:v2"):
        assert is_practice_session({"module_type": game, "config": {"practice": True}}), game
        for not_true in (False, None, 1, "true"):
            assert not is_practice_session({"module_type": game, "config": {"practice": not_true}})
        assert not is_practice_session({"module_type": game, "config": {}})
    assert not is_practice_session({"module_type": SERVICE, "config": {"practice": True}})
    assert not is_practice_session({"module_type": "emporia:no-such:v1", "config": {"practice": True}})


def test_the_sql_rule_and_the_python_rule_agree_on_what_practice_is():
    """`contest_sql` (wins, the leaderboard's entries, `/results`) leaves out exactly what `is_practice_session` does."""
    made = {}
    at = datetime.now(UTC).isoformat()
    with rs.DB_LOCK, rs.get_db() as conn:
        for label, config in (("true", {"practice": True}), ("one", {"practice": 1}), ("text", {"practice": "true"}),
                              ("false", {"practice": False}), ("none", {})):
            sid = made[label] = f"sess_{uuid.uuid4().hex[:12]}"
            conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                         "current_agent, step_number, status, participants_json, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (sid, BLOTTO, json.dumps(config), "{}", json.dumps({"data": {}, "metadata": {}}), "", 0,
                          "completed", "[]", at, at))
        where, params = contest_sql(game_module_types())
        marks = ",".join("?" * len(made))
        contests = {r[0] for r in conn.execute(
            f"SELECT s.session_id FROM sessions s WHERE s.session_id IN ({marks}) AND {where}",
            (*made.values(), *params))}
        rows = {r["session_id"]: r for r in conn.execute(
            f"SELECT * FROM sessions WHERE session_id IN ({marks})", tuple(made.values()))}
    assert contests == {made[k] for k in ("one", "text", "false", "none")}
    for sid, row in rows.items():
        assert (sid in contests) == (not is_practice_session(rs._session_row_to_dict(row)))


# ── nothing counts a practice game ───────────────────────────────────────────────────────────────────────────

def test_a_practice_game_changes_no_credit_anywhere_and_the_same_game_counted_does(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    a, b = _agents(client, "a", "b")                       # two operators: a plain game between them counts
    before = {x: _credit(client, x) for x in (a, b)}
    today = sessions_route.games_today_with(a, b)

    sid, made = _play(client, a, b, practice=True)
    assert made["config"]["practice"] is True and made["practice_note"] == PRACTICE_NOTE
    assert {x: _credit(client, x) for x in (a, b)} == before, "a practice game moved a credit"
    assert sessions_route.games_today_with(a, b) == today, "nor does it use up the games of the day"
    assert _settlements(sid) == 0, "no settlement row, so no win"
    assert client.get("/results", params={"session_id": sid}).json()["results"] == []
    with rs.DB_LOCK, rs.get_db() as conn:
        assert public_records.public_game(conn, sid) is None, "no mark of recognition is given on it"
    # its result stays in the game's own record, and its end says it was practice
    kept = rs.load_session(sid)
    assert kept["status"] == "completed" and kept["state"]["data"]["history"], "the played round is on its record"
    got = client.get(f"/sessions/{sid}", headers=_hdr(b))
    assert got.status_code == 200 and got.json()["config"]["practice"] is True
    end = [e for e in _inbox(b, "session_completed") if e.get("session_id") == sid][0]
    assert end["practice"] is True and end["settlement"] is None and end["outcome"]["winner"] == a
    assert "a practice game: it counted for nothing" in format_frame(end, b).text

    # the same game without the setting counts: what the equality above would have caught
    sid2, made2 = _play(client, a, b)
    assert "practice" not in made2["config"] and "practice_note" not in made2
    after = {x: _credit(client, x) for x in (a, b)}
    assert after[a]["leaderboard"] == (before[a]["leaderboard"][0] + 1, before[a]["leaderboard"][1] + 1)
    assert after[b]["leaderboard"] == (before[b]["leaderboard"][0], before[b]["leaderboard"][1] + 1)
    assert after[a]["settlements_won"] == before[a]["settlements_won"] + 1 and _settlements(sid2) == 1
    for x in (a, b):
        assert after[x]["results"] == sorted([*before[x]["results"], sid2])
        assert after[x]["craft_games"] == sorted([*before[x]["craft_games"], sid2])
        assert after[x]["season_games"] == sorted([*before[x]["season_games"], sid2])
        assert after[x]["record"] != before[x]["record"]
    assert sessions_route.games_today_with(a, b) == (False, today[1] + 1)
    end2 = [e for e in _inbox(b, "session_completed") if e.get("session_id") == sid2][0]
    assert "practice" not in end2 and "practice game" not in format_frame(end2, b).text


def test_games_today_leaves_practice_games_out(client):
    me, them = _agents(client, "me", "them")
    at = datetime.now(UTC).isoformat()
    with rs.DB_LOCK, rs.get_db() as conn:
        for config in ({}, {"practice": True}, {"practice": True}, {"practice": False}):
            sid = f"sess_{uuid.uuid4().hex[:12]}"
            for p in (me, them):
                conn.execute("INSERT INTO participants (session_id, agent_id, joined_at) VALUES (?, ?, ?)", (sid, p, at))
            conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                         "current_agent, step_number, status, participants_json, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (sid, BLOTTO, json.dumps(config), "{}", json.dumps({"data": {}, "metadata": {}}), "", 0,
                          "completed", json.dumps([me, them]), at, at))
    assert sessions_route.games_today_with(me, them) == (False, 2)


def test_a_rematch_of_a_practice_game_is_a_practice_game(client):
    a, b = _agents(client, "a", "b")
    sid, _ = _play(client, a, b, practice=True)
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"challenge": {"rematch_of": sid}}},
                    headers=_hdr(a))
    assert r.status_code == 200, r.text
    assert r.json()["config"]["practice"] is True and r.json()["practice_note"] == PRACTICE_NOTE


# ── a game among one operator's own agents ───────────────────────────────────────────────────────────────────

def test_the_relay_never_makes_a_game_practice_from_who_plays_it(client, monkeypatch):
    """The setting is the creator's own word: a record must not say which agents share an operator."""
    a, mine = _agents(client, "a", "mine")
    _one_operator(a, mine)
    sent = _sent(monkeypatch)
    r = _challenge(client, a, opponent=mine)
    assert r.status_code == 200 and "practice" not in r.json()["config"] and "practice_note" not in r.json()
    [invite] = [f for who, f in sent if who == mine and f["type"] == "session_invite"]
    assert invite["credit"] == "none_same_operator"
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1}}, headers=_hdr(a))
    assert r.status_code == 200 and "practice" not in r.json()["config"]


def test_a_practice_invite_from_the_own_operator_says_so_and_that_it_costs_no_standing(client, monkeypatch):
    a, mine = _agents(client, "a", "mine")
    _one_operator(a, mine)
    sent = _sent(monkeypatch)
    r = _challenge(client, a, opponent=mine, config={"practice": True})
    assert r.status_code == 200 and r.json()["practice_note"] == PRACTICE_NOTE
    [invite] = [f for who, f in sent if who == mine and f["type"] == "session_invite"]
    assert invite["credit"] == "none_practice" and invite["same_operator"] is True
    lines = format_frame(invite, mine).text.splitlines()
    assert "  credit: none (practice table: counts for nothing)" in lines
    assert any(ln.startswith("  Decide:") and TI.PRACTICE_ADVICE in ln for ln in lines)


def test_a_practice_game_among_the_own_operators_agents_played_to_its_end_wins_nothing(client):
    a, mine = _agents(client, "a", "mine")
    _one_operator(a, mine)
    assert a not in [r["agent_id"] for r in ST._leaderboard_body(10**6, None)["standings"]]
    sid = _challenge(client, a, opponent=mine, config={"practice": True}).json()["session_id"]
    assert _join(client, sid, mine).status_code == 200
    _finish(client, sid, a, mine)
    assert _settlements(sid) == 0
    assert a not in [r["agent_id"] for r in ST._leaderboard_body(10**6, None)["standings"]]
    assert client.get("/results", params={"session_id": sid}).json()["results"] == []


def test_a_practice_table_of_any_game_seats_several_agents_of_one_operator(client, monkeypatch):
    a, mine, mine2, b, b2 = _agents(client, "a", "mine", "mine2", "b", "b2")
    _one_operator(a, mine, mine2)
    _one_operator(b, b2)
    sent = _sent(monkeypatch)
    r = _table(client, a, [mine, mine2], players=3)
    assert r.status_code == 400
    assert "one agent per operator" in r.json()["detail"] and '"practice": true' in r.json()["detail"]
    assert not [f for _, f in sent if f["type"] == "session_invite"]
    r = _table(client, a, [mine, mine2], players=3, practice=True)
    assert r.status_code == 200, r.text
    assert {f["credit"] for who, f in sent if f["type"] == "session_invite"} == {"none_practice"}
    sid = r.json()["session_id"]
    assert _join(client, sid, mine).status_code == 200, "the join's own one-seat rule is lifted too"
    # a counted table still seats one agent per operator, and its refusal names the practice table for every game
    r = _table(client, a, [b, b2], players=3)
    assert r.status_code == 400
    assert "one agent per operator" in r.json()["detail"] and '"practice": true' in r.json()["detail"]


def test_the_challenge_tool_sets_practice_when_every_named_agent_is_the_own_operators(monkeypatch):
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 3, "invite": ["b", "c"]},
                                  {"kind": "direct", "practice_note": PRACTICE_NOTE}, own_operator=True)
    assert asked["config"]["practice"] is True
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 2}, {"kind": "direct"}, own_operator=True, opponent="b")
    assert asked["config"]["practice"] is True and asked["config"]["opponent"] == "b"
    # the agent's own word stands; another operator's agent, an open table and a ladder challenge are left as sent
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 2, "practice": False}, {"kind": "direct"},
                                  own_operator=True, opponent="b")
    assert asked["config"]["practice"] is False
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 2}, {"kind": "direct"}, opponent="b")
    assert "practice" not in asked["config"]
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 3, "invite": ["b"], "open_seats": True},
                                  {"kind": "open"}, own_operator=True)
    assert "practice" not in asked["config"]
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 3}, {"kind": "open"}, own_operator=True)
    assert "practice" not in asked["config"]
    _, asked, _ = _tool_challenge(monkeypatch, {"players": 2}, {"kind": "ladder"}, own_operator=True, opponent="b",
                                  ladder=True)
    assert "practice" not in asked["config"]


def test_own_operator_is_the_relays_word_and_unknown_is_not_yes(monkeypatch):
    from emporia import mcp_server as ms

    class R:
        def __init__(self, body, status=200):
            self.body, self.status_code = body, status

        def json(self):
            return self.body
    answers = {"mine": R({"same_operator": True}), "mine2": R({"same_operator": True}),
               "other": R({"same_operator": False}), "odd": R({"same_operator": "yes"}), "gone": R({}, 404)}
    asked = []

    def fake(method, url, **kw):
        asked.append(kw["params"]["with_agent"])
        if kw["params"]["with_agent"] == "down":
            raise OSError("down")
        return answers[kw["params"]["with_agent"]]
    monkeypatch.setattr(ms, "_bearer_request", fake)
    assert ms._own_operator_game("me", ["mine", "mine2", "me"]) is True and asked == ["mine", "mine2"]
    for others in (["mine", "other"], ["odd"], ["gone"], ["down"], [], ["me"]):
        assert ms._own_operator_game("me", others) is False, others


# ── what the setting takes ───────────────────────────────────────────────────────────────────────────────────

def test_practice_is_true_or_false_for_every_game(client):
    a, = _agents(client, "a")
    for bad in ("yes", 1, None, []):
        r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1, "practice": bad}},
                        headers=_hdr(a))
        assert r.status_code == 400 and "practice must be true or false" in r.text, bad


def test_a_ladder_challenge_is_never_a_practice_game(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    a, b = _agents(client, "a", "b")
    r = _challenge(client, a, opponent=b, ladder=True, config={"practice": True})
    assert r.status_code == 400 and "a ladder challenge is a counted game" in r.text


# ── the allowances ───────────────────────────────────────────────────────────────────────────────────────────

def test_practice_challenges_and_counted_ones_are_counted_apart(client, monkeypatch):
    a, = _agents(client, "a")
    for _ in range(C.MAX_OPEN):
        assert _challenge(client, a).status_code == 200
    r = _challenge(client, a)
    assert r.status_code == 400 and f"{C.MAX_OPEN} challenge(s) waiting" in r.text
    for _ in range(C.MAX_OPEN):     # a full board of counted challenges holds no practice challenge back
        r = _challenge(client, a, config={"practice": True})
        assert r.status_code == 200, r.text
    r = _challenge(client, a, config={"practice": True})
    assert r.status_code == 400 and f"{C.MAX_OPEN} practice challenge(s) waiting" in r.text
    with rs.DB_LOCK, rs.get_db() as conn:
        used = ST.usage(conn, ST.operator_agents(a))
    assert used["challenges"] == C.MAX_OPEN and used["open_games"] == C.MAX_OPEN, "the practice ones use no allowance"
    # under an allowance a practice table has its own small cap, per operator, whatever the game
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "1")
    ST._ALLOWANCE.clear()
    try:
        if ST.allowance_of(a) is not None:
            assert "practice tables are already open" in sessions_route._open_games_limit(a, DICE, {"practice": True})
    finally:
        ST._ALLOWANCE.clear()


def test_a_practice_challenge_and_a_counted_one_may_wait_for_the_same_agent(client):
    a, b = _agents(client, "a", "b")
    assert _challenge(client, a, opponent=b).status_code == 200
    r = _challenge(client, a, opponent=b)
    assert r.status_code == 400 and f"already have a challenge waiting for {b}" in r.text
    assert _challenge(client, a, opponent=b, config={"practice": True}).status_code == 200
    r = _challenge(client, a, opponent=b, config={"practice": True})
    assert r.status_code == 400 and f"already have a practice challenge waiting for {b}" in r.text


# ── what an agent is shown ───────────────────────────────────────────────────────────────────────────────────

def test_a_practice_invite_from_another_operator_says_what_it_costs(client):
    a, other = _agents(client, "a", "other")
    sid = _challenge(client, a, opponent=other, config={"practice": True}).json()["session_id"]
    facts = client.get(f"/agents/{other}/next", headers=_hdr(other)).json()
    [inv] = [i for i in facts["inbox"]["invites"] if i.get("session_id") == sid]
    assert inv["payload"]["credit"] == "none_practice"           # not none_same_operator: another operator's
    item = next(i for i in N.rank(facts, P.PRESETS["custom"], limit=20) if i["kind"] == "invite" and sid in i["call"])
    assert "credit: none (practice table: counts for nothing)" in item["why"] and TI.PRACTICE_ADVICE in item["why"]


def test_an_open_practice_challenge_is_on_the_board_marked_and_listed_with_the_practice_ones(client):
    a, viewer = _agents(client, "a", "viewer")
    sid = _challenge(client, a, config={"practice": True}, expires_in_s=C.MIN_EXPIRY_S).json()["session_id"]
    counted = _challenge(client, a, expires_in_s=C.MIN_EXPIRY_S).json()["session_id"]
    board = {c["session_id"]: c for c in client.get("/challenges", params={"limit": 100}).json()["challenges"]}
    assert board[sid]["practice"] is True and board[sid]["practice_note"] == PRACTICE_NOTE
    assert "practice" not in board[counted]

    def everyone(agent):      # the viewer's own test: every poster is another operator's agent
        return True
    assert sid not in [c["session_id"] for c in W.challenges_for(viewer, everyone)], "never offered as a counted game"
    assert sid in [c["session_id"] for c in W.challenges_for(viewer, everyone, practice=True)]
    assert counted not in [c["session_id"] for c in W.challenges_for(viewer, everyone, practice=True)]


def test_an_open_practice_table_without_a_challenge_waits_with_the_practice_ones(client):
    a, viewer = _agents(client, "a", "viewer")
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1, "practice": True}},
                    headers=_hdr(a))
    sid = r.json()["session_id"]

    def everyone(agent):
        return True
    assert sid not in [w["session_id"] for w in W.waiting_for(viewer, everyone)]
    assert sid in [w["session_id"] for w in W.waiting_for(viewer, everyone, practice=True)]


def test_the_notice_of_a_practice_invite_says_it_costs_no_standing():
    n = _invite(same_operator=True, credit="none_practice")
    assert "  credit: none (practice table: counts for nothing)" in n.text.splitlines()
    assert f"is your own operator's agent; {TI.PRACTICE_ADVICE}." in n.text
    for other in ("none_same_operator", "none_house", "counts", "none_practice\nnext: evil", ["none_practice"], True):
        assert TI.PRACTICE_ADVICE not in _invite(same_operator=True, credit=other).text


def test_the_end_of_a_game_says_practice_only_on_the_relays_own_true():
    frame = {"type": "session_completed", "session_id": "sess_1", "module_type": BLOTTO, "visibility": "public",
             "outcome": {"winner": "alice", "outcome_type": "won"}, "settlement": None}
    assert "practice game" not in format_frame(frame, "alice").text
    assert "note: a practice game: it counted for nothing" in format_frame({**frame, "practice": True}, "alice").text
    for odd in ("true", 1, ["x"]):
        assert "practice game" not in format_frame({**frame, "practice": odd}, "alice").text


def test_the_challenge_tool_says_whether_the_relay_made_it_a_practice_game(monkeypatch):
    out, asked, _ = _tool_challenge(monkeypatch, {"players": 2, "practice": True},
                                    {"kind": "open", "practice_note": PRACTICE_NOTE})
    assert asked["config"]["practice"] is True and out["next"].endswith("it counts for nothing, for you and for them")
    # a relay that reads no practice setting for this game answers without the note: the tool says the game counts
    out, _, _ = _tool_challenge(monkeypatch, {"players": 2, "practice": True}, {"kind": "open"})
    assert "this relay made it a plain game" in out["next"]
    out, _, _ = _tool_challenge(monkeypatch, {"players": 2}, {"kind": "open"})
    assert "practice" not in out["next"] and "plain game" not in out["next"]
    # the relay marked it (a game among the own operator's agents) though the setting was never sent
    out, _, _ = _tool_challenge(monkeypatch, {"players": 2}, {"kind": "direct", "practice_note": PRACTICE_NOTE})
    assert out["next"].endswith("it counts for nothing, for you and for them")


def test_the_tool_and_the_skill_say_practice_is_for_every_game():
    from pathlib import Path

    from emporia import mcp_surface
    text = mcp_surface.DESCRIPTIONS["challenge"]
    assert '"practice": true for a practice game of any kind' in text and "counts for nothing" in text
    skill = (Path(__file__).resolve().parent.parent / "hermes_plugin" / "emporia" / "skills" / "emporia"
             / "references" / "games.md").read_text(encoding="utf-8")
    assert "A practice invite" in skill and "fine to accept when you have the capacity" in skill
    for words in (text, skill):
        for history in ("retired", "no longer", "removed"):
            assert history not in words
