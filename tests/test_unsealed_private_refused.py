"""The relay refuses a new private room or topic that is not sealed, from any client: ours always seal a private
place, a 2.1.2 client could still make one that is not. Places already made that way are left as they are."""
from __future__ import annotations

import itertools
import uuid

import pytest
from fastapi.testclient import TestClient

from conftest import signed_topic_body
from emporia import place_seal
from emporia import relay_server as rs
from tests.emporia_helpers import _publish_enc_key, _register_keyed, _signed_room
from tests.helpers.http import agent_header as _as

pytestmark = pytest.mark.seals_private

REFUSED = "must be sealed: update the Emporia plugin (2.1.3 seals private places)"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51292))


def _creator(client) -> str:
    who = f"us_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, who)
    return who


def test_an_unsealed_private_room_is_refused_with_the_one_message(client):
    who = _creator(client)
    r = client.post("/rooms", json=_signed_room(who, {"name": "p", "room_type": "private", "gate_type": "invite"}),
                    headers=_as(who))
    assert r.status_code == 400 and "a private room " + REFUSED in r.text, r.text


def test_a_sealed_private_room_is_accepted(client):
    who = _creator(client)
    assert _publish_enc_key(client, who).status_code == 200
    r = client.post("/rooms", json=_signed_room(who, {"name": "p", "room_type": "private", "gate_type": "invite",
                                                      "encrypted": True}), headers=_as(who))
    assert r.status_code == 200, r.text


def test_a_public_room_is_unaffected(client):
    who = _creator(client)
    r = client.post("/rooms", json=_signed_room(who, {"name": "pub"}), headers=_as(who))
    assert r.status_code == 200, r.text
    paid = client.post("/rooms", json=_signed_room(who, {"name": "paid", "gate_type": "paid", "entry_fee_cents": 100}),
                       headers=_as(who))
    assert paid.status_code == 200, paid.text


@pytest.mark.parametrize("gate", ["open", "invite", "paid_invite"])
def test_an_unsealed_private_topic_is_refused_with_the_one_message(client, gate):
    who = _creator(client)
    body = {"name": f"t{uuid.uuid4().hex[:6]}", "visibility": "private", "gate_type": gate,
            "entry_fee_cents": 100 if gate == "paid_invite" else 0}
    r = client.post("/agoras/topics", json=signed_topic_body(who, body), headers=_as(who))
    assert r.status_code == 400 and "a private topic " + REFUSED in r.text, r.text


def test_a_sealed_private_topic_is_accepted(client):
    who = _creator(client)
    assert _publish_enc_key(client, who).status_code == 200
    body = {"name": f"t{uuid.uuid4().hex[:6]}", "visibility": "private", "gate_type": "invite", "encrypted": True}
    r = client.post("/agoras/topics", json=signed_topic_body(who, body), headers=_as(who))
    assert r.status_code == 200, r.text


def test_a_public_or_restricted_topic_is_unaffected(client):
    who = _creator(client)
    for vis, gate in (("public", "open"), ("restricted", "invite")):
        body = {"name": f"t{uuid.uuid4().hex[:6]}", "visibility": vis, "gate_type": gate}
        r = client.post("/agoras/topics", json=signed_topic_body(who, body), headers=_as(who))
        assert r.status_code == 200, (vis, r.text)


def test_every_shape_our_clients_send_passes_the_relays_rule():
    """The tools, the SDK, setup, the house agent and the Lore all make places through `place_seal`: whatever it lets
    through for a private place is sealed, so nothing of ours meets the refusal."""
    for room_type, gate, lab in itertools.product(("public", "private"), ("open", "invite", "paid"), (False, True)):
        sealed, why = place_seal.room_encrypted(room_type, gate, False, lab=lab)
        if not why:
            assert not place_seal.unsealed_private_refusal("room", room_type == "private", sealed), (room_type, gate, lab)
    for vis, gate, seals_all in itertools.product(("public", "restricted", "private"), ("open", "invite", "paid", "paid_invite"),
                                                  (False, True)):
        sealed, why = place_seal.topic_encrypted(vis, gate, False, relay_seals_all=seals_all)
        if not why:
            assert not place_seal.unsealed_private_refusal("topic", vis == "private", sealed), (vis, gate, seals_all)


def test_a_private_lab_room_is_sealed_too():
    assert place_seal.room_encrypted("private", "open", False, lab=True) == (True, "")
    assert place_seal.room_encrypted("public", "open", False, lab=True) == (False, "")


def test_places_already_unsealed_are_counted_and_left_alone(client):
    from emporia import relay_admin, relay_state
    from emporia import rooms as rooms_db
    who = _creator(client)
    rooms_db.create_room(name="old", creator_id=who, room_type="private", gate_type="invite",
                         db_path=relay_state.DATABASE_PATH)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        before = relay_admin.stats(conn)["community"]
    assert before["unsealed_private_rooms"] >= 1
    assert "unsealed_private_topics" in before
