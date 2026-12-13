"""Dealt Blotto: the battlefields' weights come from a drand round the creator named at creation
(`emporia:rand:v1`), public before anyone commits."""
import json
import time
import uuid
from pathlib import Path

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import calls, rand
from emporia.modules import blotto as BL
from emporia.relay_server import app
from tests.emporia_helpers import _register_keyed, _signed_action_body
from tests.helpers.http import agent_header as _hdr

BLOTTO = "emporia:blotto:v2"
WHY = "Putting everything on the heaviest field"


def _round(offset=-5):
    return rand.round_at(time.time()) + offset


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51233))


def _game(client, config=None):
    """An ordinary Blotto table (the relay takes no new dealt one; the dealt records are the stored fixture's)."""
    a, b = f"da_{uuid.uuid4().hex[:8]}", f"db_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": config or {}}, headers=_hdr(a))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b)).status_code == 200
    return sid, a, b


def _act(client, sid, who, action, payload):
    return client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, who, action, payload, WHY))


def _stored() -> dict:
    return json.loads((Path(__file__).parent / "fixtures" / "dealt_blotto" / "finished_game.json").read_text())


def test_the_weights_are_dealt_from_the_named_round_and_shown_before_any_commit():
    """The module's read of an old dealt table: nothing before the round's signature is stored, the weights after."""
    sig = fake_beacon_sig(77)
    state = BL.BlottoModule().initial_state(["a", "b"], {"dealt": True, "weights_round": 77, "rand": {"scope": "sess_x"}})
    assert state.data["weights"] is None and BL.BlottoModule().derived(state.data) == {}
    state.data["rand"]["beacon_sig"] = sig
    expected = BL.weights_from("sess_x", 5, bytes.fromhex(sig))
    assert BL.BlottoModule().derived(state.data) == {"weights": expected}
    assert len(expected) == 5 and all(1 <= w <= 5 for w in expected)
    other = BL.weights_from("sess_x", 5, bytes.fromhex(fake_beacon_sig(78)))
    assert expected != other or BL.weights_from("sess_z", 5, bytes(48)) != expected


def test_a_stored_dealt_game_scored_every_battlefield_by_its_weight():
    got = _stored()
    session = got["record"]["session"]
    data = session["state"]["data"]
    w = BL.weights_from(session["session_id"], len(data["weights"]), bytes.fromhex(data["rand"]["beacon_sig"]))
    assert w == got["weights"] == data["weights"]
    [h] = data["history"]
    assert h["weights"] == w
    a, b = list(h["allocations"])
    won = {p: sum(w[i] for i in range(len(w)) if h["allocations"][p][i] > h["allocations"][q][i])
           for p, q in ((a, b), (b, a))}
    assert h["battlefields_won"] == won
    assert h["winner"] == got["record"]["relay_verdict"]["winner"]


def test_a_new_dealt_table_or_a_stray_weights_round_is_refused(client):
    a = f"dc_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, a)
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"dealt": True, "weights_round": _round()}},
                    headers=_hdr(a))
    assert r.status_code == 400 and "not offered here" in r.text
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"weights_round": _round()}}, headers=_hdr(a))
    assert r.status_code == 400 and "dealt game" in r.text
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rand": {"scope": "x"}}}, headers=_hdr(a))
    assert r.status_code == 400 and "config.rand" in r.text


def test_an_ordinary_blotto_game_is_unchanged(client):
    a, b = f"dd_{uuid.uuid4().hex[:6]}", f"de_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    sid = client.post("/sessions", json={"module_type": BLOTTO}, headers=_hdr(a)).json()["session_id"]
    client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b))
    d = client.get(f"/sessions/{sid}", headers=_hdr(a)).json()["state"]["data"]
    assert "weights" not in d and "dealt" not in d
    assert BL._score([1, 0], [0, 1]) == (1, 1) and BL._score([5, 0], [0, 5], [3, 1]) == (3, 1)


def test_a_v2_moves_message_reaches_the_opponent_and_the_games_record(client):
    """Table talk is unchanged in the v2 games: an optional plain-text `say` rides with each move (an offer, a
    commit), is signed with it, is seen by the opponent at once (a commit's too: bluffing is the player's choice)
    and stays in the game's chat and the public record. The tools mark it untrusted."""
    # Bargain v2: an offer with a message
    a, b = f"ta_{uuid.uuid4().hex[:6]}", f"tb_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    sid = client.post("/sessions", json={"module_type": "emporia:bargain:v2"}, headers=_hdr(a)).json()["session_id"]
    client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b))
    talk = "I care about silk, honest."
    body = _signed_action_body(client, sid, a, "offer", {"keep": {"silk": 2}}, WHY, say=talk)
    assert body["say"] == talk
    r = client.post(f"/sessions/{sid}/action", json=body)
    assert r.status_code == 200, r.text
    chat = client.get(f"/sessions/{sid}/chat", headers=_hdr(b)).json()["messages"]
    assert [(m["agent_id"], m["content"]) for m in chat] == [(a, talk)], "the opponent reads it"
    record = client.get(f"/sessions/{sid}/audit", headers=_hdr(b)).json()["chain"]
    assert any(e.get("say") == talk for e in record), "signed with the move and in the public record"
    r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, b, "accept", {}, WHY, say=talk))
    assert r.status_code == 200

    # Blotto: a commit with a message, visible before the reveal
    sid2, c, d = _game(client, {"chat": True})
    bluff = "I will go heavy on the big field."
    body = _signed_action_body(client, sid2, c, "commit",
                               {"commitment": calls.commitment([20] * 5, None, "ef" * 32)}, WHY, say=bluff)
    assert client.post(f"/sessions/{sid2}/action", json=body).status_code == 200
    chat = client.get(f"/sessions/{sid2}/chat", headers=_hdr(d)).json()["messages"]
    assert [m["content"] for m in chat] == [bluff], "a message with a commit is not held back with the move"
