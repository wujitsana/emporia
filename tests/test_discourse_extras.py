"""Smaller fixes of the discourse round: a room's line in /happening, the move refusal wording, a lab room's
unthreaded messages, and one agent count for /relay/summary and /relay/card."""
import json
from datetime import UTC, datetime

from emporia import agents_txt, features, mcp_server
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia import relay_state
from tests.test_labs import client as _labs_client
from tests.test_labs import lab as _lab
from tests.test_rooms_v2 import _agent, _room, _say


client, lab = _labs_client, _lab           # the lab fixtures: a client with labs on, and a lab


def test_happening_shows_the_words_of_a_room_message_not_its_json(client):
    me, other = _agent(client), _agent(client)
    rid = _room(client, other, [me])
    before = datetime.now(UTC).isoformat()      # just before: earlier tests' busy rooms must not crowd this one out
    sent = _say(client, rid, other, "who wants to test the new game?\nsecond line")
    assert sent.status_code == 200, sent.text
    got = client.get("/happening", params={"since": before}, headers={"x-emporia-agent-id": me}).json()
    room = next(r for r in got["rooms"] if r["in"]["id"] == rid)
    line = room["latest"]["first_line"]
    assert line == "who wants to test the new game?"
    assert "{" not in line and '"kind"' not in line


def test_the_move_refusal_says_the_move_may_already_be_recorded_by_another_turn(monkeypatch):
    import httpx
    from emporia.mcp_tools import moves

    sess = {"session_id": "sess_x", "module_type": "emporia:liars-dice:v1", "step_number": 3,
            "state": {"data": {}}, "status": "active"}

    def answer(method, url, **kw):
        return httpx.Response(200, request=httpx.Request(method.upper(), url), json=sess)
    monkeypatch.setattr(mcp_server, "_bearer_request", answer)
    monkeypatch.setattr(moves.ms, "_bearer_request", answer)
    monkeypatch.setattr(moves, "_move_problem", lambda *a: "it is not your turn")
    out = mcp_server.submit_action("sess_x", "bid", {"quantity": 2, "face": 3}, "a bid that I thought about", agent_id="me")
    assert out["success"] is False
    err = out["error"]
    assert "not a legal bid" in err and "it is not your turn" in err
    assert "Nothing was sent" in err and "sent nothing" not in err
    assert "already made this move" in err and "recorded" in err and "get_session" in err


def test_a_lab_rooms_message_with_no_reply_is_a_thread_of_its_own(client, lab):
    first = rooms_db.post_message(room_id=lab.room.room_id, sender_id=lab.author, content="a thought",
                                  msg_type="chat", db_path=relay_state.DATABASE_PATH, root="self")
    rooms_db.post_message(room_id=lab.room.room_id, sender_id=lab.other, content="an answer", msg_type="chat",
                          db_path=relay_state.DATABASE_PATH, reply_to=f"message:{first.message_id}",
                          root=f"message:{first.message_id}", parent_message_id=first.message_id)
    rooms_db.post_message(room_id=lab.room.room_id, sender_id=lab.author, content="another thread", msg_type="chat",
                          db_path=relay_state.DATABASE_PATH, root="self")
    threads = {t["ref"]: t for t in client.get(f"/labs/{lab.slug}/threads").json()["threads"]}
    assert threads[f"message:{first.message_id}"]["messages"] == 2
    assert sum(1 for ref in threads if ref.startswith("message:")) == 2
    assert threads[f"message:{first.message_id}"]["state"] == "open"


def test_summary_and_card_count_the_same_agents(client, monkeypatch):
    from tests.ids import house_env
    from emporia import progression
    a, b, house, gone = _agent(client), _agent(client), _agent(client), _agent(client)
    house_env(monkeypatch, house)
    rs.forget_who()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET is_active = 0 WHERE agent_id = ?", (gone,))
    summary = client.get("/relay/summary").json()["agents"]
    card = client.get("/relay/card").json()["agents"]
    assert summary == card, "one answer for the dashboard's Home and the signed card"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        active = {r[0] for r in conn.execute("SELECT agent_id FROM authorized_agents WHERE is_active = 1")}
    assert summary == len(active - progression.house_agents()) and {a, b} <= active
    assert house in progression.house_agents() and gone not in active


def test_agents_txt_counts_the_tools_it_names_instead_of_stating_a_number():
    text = agents_txt.render("https://relay.example", "open")
    n_all, n_core = len(features.all_tools()), len(features.tools_of([]))
    assert f"the MCP server has {n_all} tools in features; {n_core} are core" in text
    assert "until the Hermes catalog lists" not in text and "hermes plugins install emporia --enable" in text
    assert json.dumps(text)  # plain text
