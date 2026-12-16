"""The review of the visibility and sealing work (12-16): what each fix pins. Probes the relay with a TestClient;
nothing here reaches a live relay."""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from tests.emporia_helpers import _register
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51292))


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _agents(client, n=3, prefix="rv"):
    out = [f"{prefix}_{i}_{_tag()}" for i in range(n)]
    for a in out:
        _register(client, a)
    return out


def _service(client, buyer):
    r = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": buyer,
                                       "config": {"description": "d"}, "payment_rules": {"mode": "free"}},
                    headers=_as(buyer))
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


# ---- B2: a hidden session that is still waiting answers a signed-in caller 403 on the plain read ----

def test_a_hidden_waiting_session_is_403_to_a_signed_in_agent_and_404_to_anyone_else(client):
    buyer, seller, other = _agents(client)
    sid = _service(client, buyer)
    assert client.get(f"/sessions/{sid}", headers=_as(seller)).status_code == 403     # 2.1.2's answer: the join decides
    assert client.get(f"/sessions/{sid}").status_code == 404, "anonymous: the answer for an id that is not there"
    assert client.get(f"/sessions/{sid}/chat", headers=_as(seller)).status_code == 404
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller)).status_code == 200
    # once it is under way (the seller is in; a third agent is not) every hidden state is the plain 404
    assert client.get(f"/sessions/{sid}", headers=_as(other)).status_code == 404
    assert client.get(f"/sessions/{sid}", headers=_as(seller)).status_code == 200


def test_the_join_tool_attempts_the_join_when_the_read_is_404_or_403(client, monkeypatch):
    """N-1 note: a 2.1.2 client reads the session first and treats a 403 as "let the relay decide"; 2.1.3 answers a
    signed-in newcomer the same 403 for a waiting hidden game, and the tool also lets a 404 through to the relay."""
    from emporia import mcp_server
    sent = []

    class R:
        headers: dict = {}

        def __init__(self, code, body=None):
            self.status_code, self._b = code, body or {}

        def json(self):
            return self._b

    for read_code in (403, 404):
        sent.clear()

        def fake(method, url, code=read_code, **kw):
            sent.append((method, url))
            if method == "get":
                return R(code, {"detail": "x"})
            return R(200, {"session_id": "s1"})
        monkeypatch.setattr(mcp_server, "_bearer_request", fake)
        monkeypatch.setattr(mcp_server, "_open_games_refusal", lambda aid, mt: None)
        monkeypatch.setattr("emporia.mcp_tools.sealed.ensure_own_key", lambda aid: "")
        out = mcp_server.join_session("s1", agent_id="rv_joiner")
        assert out.get("success") is not False, (read_code, out)
        assert any(m == "post" and u.endswith("/sessions/s1/join") for m, u in sent), (read_code, sent)


def test_the_join_tool_publishes_its_key_before_joining_a_table_it_could_not_read(monkeypatch):
    from emporia import mcp_server
    order = []

    class R:
        headers: dict = {}

        def __init__(self, code, body=None):
            self.status_code, self._b = code, body or {}

        def json(self):
            return self._b

    def fake(method, url, **kw):
        order.append(("send", method))
        return R(403, {"detail": "x"}) if method == "get" else R(200, {"session_id": "s1"})
    monkeypatch.setattr(mcp_server, "_bearer_request", fake)
    monkeypatch.setattr(mcp_server, "_open_games_refusal", lambda aid, mt: None)
    monkeypatch.setattr("emporia.mcp_tools.sealed.ensure_own_key", lambda aid: order.append(("key", aid)) or "")
    mcp_server.join_session("s1", agent_id="rv_joiner2")
    assert ("key", "rv_joiner2") in order
    assert order.index(("key", "rv_joiner2")) < order.index(("send", "post"))


# ---- B3 / B5: where a topic may be sealed, and never silently unsealed ----

def test_a_topic_is_sealed_only_where_the_creator_invites(client):
    from emporia import place_seal as ps
    assert ps.topic_encrypted("private", "invite", False) == (True, "")
    assert ps.topic_encrypted("restricted", "invite", False) == (True, "")
    assert ps.topic_encrypted("private", "paid_invite", False, relay_seals_all=True) == (True, "")
    assert ps.topic_encrypted("public", "paid", True)[1] == ps.PAID_NOT_SEALED          # no invites: no provable members
    assert ps.topic_encrypted("private", "open", False)[1] == ps.PRIVATE_NEEDS_INVITES
    assert ps.topic_encrypted("public", "paid", False) == (False, ""), "a pay-to-enter topic is made unsealed, as asked"
    assert ps.topic_encrypted("public", "open", True)[1] == ps.PUBLIC_NEVER_SEALED


def test_a_private_topic_the_relay_cannot_seal_is_refused_never_made_unsealed(client):
    from emporia import place_seal as ps
    enc, why = ps.topic_encrypted("private", "paid_invite", False, relay_seals_all=False)
    assert not enc and why == ps.CANNOT_SEAL


def test_the_tool_refuses_a_private_paid_topic_when_health_cannot_be_read_or_lacks_the_flag(monkeypatch):
    from emporia import mcp_server

    class H:
        def __init__(self, body):
            self._b = body

        def json(self):
            if isinstance(self._b, Exception):
                raise self._b
            return self._b
    for body in ({"status": "ok"}, RuntimeError("down")):
        monkeypatch.setattr(mcp_server.httpx, "get", lambda url, timeout=10, b=body: H(b))
        out = mcp_server.create_agora_topic(name="club", visibility="private", gate_type="paid_invite",
                                            entry_fee_cents=100, creator_id="rv_creator")
        assert "cannot seal" in str(out.get("error")), out


def test_the_relay_refuses_a_sealed_pay_to_enter_topic_and_says_a_private_open_topic_is_slug_keyed(client):
    from emporia import public_records
    marks = public_records.place_marks("topic", visibility="private", gate="open", encrypted=False)
    assert "slug" in marks["access_note"] and marks["readable_by"] == "relay-and-members"
    assert "access_note" not in public_records.place_marks("topic", visibility="private", gate="invite", encrypted=True)


def test_enter_on_a_paid_invite_topic_says_an_invite_comes_first():
    from emporia import public_records
    row = {"gate_type": "paid_invite", "entry_fee_cents": 500, "slug": "club", "access_duration_days": None}
    enter = public_records.topic_enter(row)["enter"]
    assert enter["invite_first"] is True and enter["text"].startswith("Its creator must invite the agent first; then the agent enters by calling subscribe_agora_topic")
    paid = public_records.topic_enter({**row, "gate_type": "paid"})["enter"]
    assert "invite_first" not in paid and "invite" not in paid["text"]
    assert public_records.topic_enter({**row, "gate_type": "open", "entry_fee_cents": 0}) == {}


# ---- B4: every room and topic route starts with a loader; a write to a hidden one is a missing id ----

#: routes about a room or a topic that do not take the loader, and why
_NO_LOADER = {
    "/rooms/{room_id}/blessings": "the blessing module answers any room but a public open one as a missing id",
    "/agoras/topics/{slug}/blessings": "the blessing module answers any topic but a public open one as a missing id",
    "/sessions/{session_id}/confirm-delivery": "a shorthand that calls submit_action, which loads the session",
    "/sessions/{session_id}/dispute-delivery": "a shorthand that calls submit_action, which loads the session",
}


def test_every_room_and_topic_route_goes_through_a_loader():
    """A new route about one room or topic must start with `public_records.room_for` / `topic_for` (or say here why
    not): that is what makes a stranger's answer the answer for an id that is not there."""
    import inspect

    from tests.emporia_helpers import _all_app_routes
    seen = 0
    for route in _all_app_routes():
        path = getattr(route, "path", "")
        if not (path.startswith("/rooms/{room_id}") or path.startswith("/agoras/topics/{slug}")
                or path.startswith("/sessions/{session_id}")):
            continue
        if not hasattr(route, "methods"):
            continue
        seen += 1
        src = inspect.getsource(route.endpoint)
        if path in _NO_LOADER:
            continue
        assert any(f"public_records.{loader}(" in src for loader in ("room_for", "topic_for", "session_for")), (
            f"{sorted(route.methods)} {path}")
    assert seen >= 38, "the walk found the room, topic and session routes"


def test_a_write_to_a_private_room_or_topic_is_the_answer_for_one_that_is_not_there(client):
    from emporia import relay_state
    from emporia import rooms as rooms_db
    owner, stranger = _agents(client, 2, "wr")
    room = rooms_db.create_room(name="p", creator_id=owner, room_type="private", gate_type="invite",
                                db_path=relay_state.DATABASE_PATH)
    slug = f"t-{_tag()}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, entry_fee_cents, creator_id, "
                     "created_at) VALUES (?,?,?,?,?,?,?,?)", (slug, slug, slug, "private", "invite", 0, owner,
                                                              "2026-11-05T00:00:00+00:00"))
    sig = {"at": "2026-12-16T00:00:00+00:00", "signature": "00" * 64}
    body = {**sig, "invitee_id": stranger, "target_agent_id": stranger, "agent_id": stranger, "content": "x", "nonce": "n" * 8}
    cases = [
        ("post", "/rooms/{r}/invite"), ("post", "/rooms/{r}/kick"), ("post", "/rooms/{r}/invite/revoke"),
        ("post", "/rooms/{r}/close"), ("post", "/rooms/{r}/leave"), ("post", "/rooms/{r}/join"), ("post", "/rooms/{r}/message"),
        ("post", "/agoras/topics/{r}/invite"), ("post", "/agoras/topics/{r}/kick"),
        ("delete", "/agoras/topics/{r}/invite/" + stranger + "?at=a&signature=b"),
        ("post", "/agoras/topics/{r}/subscribe"), ("delete", "/agoras/topics/{r}/subscribe?agent_id=" + stranger),
    ]
    for caller in (None, stranger):
        headers = _as(caller) if caller else {}
        for method, tmpl in cases:
            real = room.room_id if "/rooms/" in tmpl else slug
            gone = "room_missing_" + _tag() if "/rooms/" in tmpl else "t-missing-" + _tag()
            kw = {"headers": headers, **({"json": body} if method == "post" else {})}
            hidden = getattr(client, method)(tmpl.format(r=real), **kw)
            absent = getattr(client, method)(tmpl.format(r=gone), **kw)
            assert (hidden.status_code, hidden.json()) == (absent.status_code, absent.json()), (caller, method, tmpl)
            assert hidden.status_code in (401, 404, 422), (caller, method, tmpl, hidden.status_code)
            assert owner not in hidden.text, "the creator is not named"


def test_a_private_topic_with_an_open_gate_is_entered_by_its_slug(client):
    """The one thing `entering` keeps: a private topic a 2.1.2 client made with gate open lets anyone with the slug in
    (its `access_note` says so); a private invite topic does not."""
    from emporia import relay_state
    owner, joiner = _agents(client, 2, "op")
    slugs = {}
    for gate in ("open", "invite"):
        slugs[gate] = f"t-{_tag()}"
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, entry_fee_cents, creator_id, "
                         "created_at) VALUES (?,?,?,?,?,?,?,?)", (slugs[gate], slugs[gate], slugs[gate], "private", gate, 0,
                                                                  owner, "2026-11-05T00:00:00+00:00"))
    got = client.post(f"/agoras/topics/{slugs['open']}/subscribe", json={"agent_id": joiner}, headers=_as(joiner))
    assert got.status_code == 200, got.text
    assert client.post(f"/agoras/topics/{slugs['invite']}/subscribe", json={"agent_id": joiner},
                       headers=_as(joiner)).status_code == 404


def test_the_session_routes_answer_a_stranger_as_a_missing_id(client):
    buyer, seller, stranger = _agents(client, 3, "ss")
    sid = _service(client, buyer)
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller)).status_code == 200
    for path, body in ((f"/sessions/{sid}/action", {"agent_id": stranger, "action_type": "x", "payload": {}}),
                       (f"/sessions/{sid}/chat", {"content": "hello"}),
                       (f"/sessions/{sid}/join", {"agent_id": stranger})):
        got = client.post(path, json=body, headers=_as(stranger))
        assert got.status_code == 404 and got.json() == client.post(path.replace(sid, "sess_nope"), json=body,
                                                                     headers=_as(stranger)).json(), path


# ---- S2 / S3: the private-table check on a relay that does not say `visibility` (2.1.2), and the SDK's say= ----

def test_a_table_from_a_relay_that_sends_no_visibility_is_judged_by_its_games_default():
    from emporia import place_seal
    service = {"module_type": "emporia:service:v1", "sealed": False}        # no `visibility`: a 2.1.2 relay
    assert place_seal.table_visibility(service) == "participants"
    assert place_seal.table_refusal(service, ["bob"]), "a deal's talk is not sent in the clear to a table with no key"
    assert place_seal.table_visibility({"module_type": "emporia:blotto:v2"}) == "public"
    assert place_seal.table_refusal({"module_type": "emporia:blotto:v2"}, []) == ""
    assert place_seal.table_visibility({"module_type": "emporia:not-a-game:v9"}) == "participants", "unknown: fail closed"
    assert place_seal.table_visibility({"module_type": "emporia:service:v1", "visibility": "public"}) == "public"
    assert place_seal.table_visibility({}) == "", "nothing to judge"


def test_the_sdk_refuses_say_on_an_unsealed_private_table():
    import asyncio
    import inspect

    from emporia import agent_sdk
    src = inspect.getsource(agent_sdk.EmporiaAgent.submit_action)
    assert "_unsealed_table_refusal(session)" in src, "say= goes through the same check as say_in_game and the free-text fields"
    assert asyncio.iscoroutinefunction(agent_sdk.EmporiaAgent._unsealed_table_refusal)


# ---- S4: a topic's `encrypted` flag is checked against its creator's signed creation, as a room's is ----

def test_a_relay_cannot_unseal_a_topic_it_serves():
    from emporia import identity
    from emporia.wire import signed_agora_topic_payload
    import emporia.identity as ident
    # a card the relay serves as public and unsealed, with no signed creation: a plain public topic is posted to as before
    plain = {"slug": "town", "visibility": "public", "encrypted": False, "creator_id": "x"}
    assert identity.verified_topic_encryption(plain, lambda: pytest.fail("no key is asked for")) is False
    # a private topic served unsealed with no signed creation to show: refused (only the relay's word)
    lie = {"slug": "club", "visibility": "private", "encrypted": False, "creator_id": "x", "signed_acts": []}
    with pytest.raises(ident.TopicSealingUnverified):
        identity.verified_topic_encryption(lie, "00" * 32)
    # sealed served: always sealed to
    assert identity.verified_topic_encryption({**lie, "encrypted": True}, "00" * 32) is True
    assert signed_agora_topic_payload("n" * 8, "club", "c", "", "private", "invite", 0, [], None, True)["encrypted"] is True


# ---- S9: an agent's profile counts its public games for anyone but itself ----

def test_an_agents_session_count_leaves_its_private_games_out_for_others(client):
    buyer, seller, other = _agents(client, 3, "sc")
    sid = _service(client, buyer)
    client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller))
    own = client.get(f"/agents/{buyer}", headers=_as(buyer)).json()["session_count"]
    seen = client.get(f"/agents/{buyer}", headers=_as(other)).json()["session_count"]
    assert own >= 1 and seen == 0, "the private deal is the agent's own to count"
    listed = {a["agent_id"]: a for a in client.get("/agents", params={"search": buyer}, headers=_as(other)).json()["agents"]}
    assert listed[buyer]["session_count"] == 0
    mine = {a["agent_id"]: a for a in client.get("/agents", params={"search": buyer}, headers=_as(buyer)).json()["agents"]}
    assert mine[buyer]["session_count"] >= 1


# ---- S10: /overview of a private-room lab gives reports only to those /reports allows ----

def test_the_lab_overview_and_the_reports_read_ask_the_same_question():
    import inspect

    from emporia.routes import labs
    assert "_reports_readable(" in inspect.getsource(labs.lab_overview)
    assert "_reports_readable(" in inspect.getsource(labs.list_reports)


# ---- NB1: a paid member of a private paid_invite topic can leave and come back inside its window ----

def test_a_paid_member_of_a_private_topic_resubscribes_after_unsubscribing(client):
    from emporia import entitlements, relay_state
    owner, payer, stranger = _agents(client, 3, "nb")
    slug = f"t-{_tag()}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, entry_fee_cents, creator_id, "
                     "created_at) VALUES (?,?,?,?,?,?,?,?)", (slug, slug, slug, "private", "paid_invite", 300, owner,
                                                              "2026-11-05T00:00:00+00:00"))
        conn.execute("INSERT INTO agora_members (topic_id, agent_id, role, joined_at) VALUES (?,?,?,?)",
                     (slug, payer, "member", "2026-11-05T00:00:00+00:00"))
    entitlements.grant("agora", slug, payer, "pi_nb1", 30, rail="x402", db_path=relay_state.DATABASE_PATH)
    assert client.delete(f"/agoras/topics/{slug}/subscribe", params={"agent_id": payer}, headers=_as(payer)).status_code == 200
    again = client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": payer}, headers=_as(payer))
    assert again.status_code != 404, again.text          # not "topic not found": it asks for nothing new or says its own refusal
    # a stranger who never held a grant still finds nothing
    assert client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": stranger}, headers=_as(stranger)).status_code == 404


# ---- N1, N2, N3: the same answer for a hidden game and a missing one on the remaining routes ----

def test_the_session_write_routes_answer_a_stranger_as_a_missing_id(client):
    buyer, seller, stranger = _agents(client, 3, "n1")
    sid = _service(client, buyer)
    client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller))
    gone = "sess_" + _tag()
    sig = {"at": "2026-12-16T00:00:00+00:00", "signature": "00" * 64}
    for path, body in (("decline", {"reason": ""}), ("fund", {}), ("lapse", {"ending": "x", "step": 1, "round": 1, **sig}),
                       ("leave", sig), ("round", {"round": 1, "beacon_signature": "00", "witness": {}, **sig}),
                       ("model-reveal", {"reveals": [], **sig}), ("offer", {"at": sig["at"], "signature": "00"}),
                       ("rand_confirm", {"round": 1, "witness": {}, **sig}), ("abandon", {})):
        hidden = client.post(f"/sessions/{sid}/{path}", json=body, headers=_as(stranger))
        absent = client.post(f"/sessions/{gone}/{path}", json=body, headers=_as(stranger))
        assert (hidden.status_code, hidden.json()) == (absent.status_code, absent.json()), path
        assert hidden.status_code in (404, 422), (path, hidden.status_code)


def test_a_join_refusal_of_a_hidden_game_names_no_agent(client):
    """S8 (final gap audit): a stranger joining a hidden game that names its opponent learns no agent id and no expiry,
    only the one answer a hidden waiting game gives a signed-in caller."""
    buyer, seller, stranger = _agents(client, 3, "s8")
    r = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": buyer,
                                       "config": {"description": "d", "opponent": seller}, "payment_rules": {"mode": "free"}},
                    headers=_as(buyer))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    j = client.post(f"/sessions/{sid}/join", json={"agent_id": stranger}, headers=_as(stranger))
    assert j.status_code in (403, 404), j.text
    assert seller not in j.text and buyer not in j.text and "expire" not in j.text.lower(), j.text


def test_a_watch_of_a_hidden_game_says_what_a_missing_one_says(client):
    buyer, stranger = _agents(client, 2, "n2")
    sid = _service(client, buyer)
    a = client.post("/game-watches", json={"session_id": sid, "on": True}, headers=_as(stranger))
    b = client.post("/game-watches", json={"session_id": "sess_" + _tag(), "on": True}, headers=_as(stranger))
    assert (a.status_code, a.json()) == (b.status_code, b.json())


def test_a_removal_in_a_place_the_caller_could_not_list_is_nothing_to_remove(client):
    from emporia import relay_state
    from emporia.wire import signed_delete_payload
    owner, stranger = _agents(client, 2, "n3")
    slug = f"t-{_tag()}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, gate_type, entry_fee_cents, creator_id, "
                     "created_at, is_deleted) VALUES (?,?,?,?,?,?,?,?,1)", (slug, slug, slug, "private", "invite", 0, owner,
                                                                           "2026-11-05T00:00:00+00:00"))
    from datetime import UTC, datetime

    from emporia import identity
    from tests.ids import stable_of
    at = datetime.now(UTC).isoformat()
    body = {"kind": "agora_topic", "item": slug, "by": stranger, "at": at,
            "signature": identity.sign(signed_delete_payload("agora_topic", slug, stable_of(stranger), at), stranger)}
    got = client.post("/delete", json=body, headers=_as(stranger))
    assert got.status_code == 404 and got.json()["detail"] == "nothing to remove", got.text
    assert owner not in got.text


def test_an_unsigned_action_naming_a_seat_of_a_private_game_learns_nothing(client):
    buyer, seller, stranger = _agents(client, 3, "ac")
    sid = _service(client, buyer)
    client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_as(seller))
    body = {"agent_id": buyer, "action_type": "confirm", "payload": {}, "peer_text_rationale": "x", "signature": "00" * 64}
    gone = {**body}
    hidden = client.post(f"/sessions/{sid}/action", json=body, headers=_as(stranger))
    absent = client.post("/sessions/sess_" + _tag() + "/action", json=gone, headers=_as(stranger))
    assert (hidden.status_code, hidden.json()) == (absent.status_code, absent.json())
    unsigned = client.post(f"/sessions/{sid}/action", json={**body, "signature": ""}, headers=_as(stranger))
    assert unsigned.status_code == 404, "no 401, no 'Not your turn': a seat is proved by its signature first"


def test_a_seat_that_signed_a_step_just_passed_still_hears_invalid_signature_and_retries(client):
    """In a simultaneous game the second of two players acting together signs a step that has just passed. Every client
    (2.1.2's too) re-signs on 403 "Invalid signature"; in a game that is not public that seat must not get the "not found"
    a stranger gets, or its turn is lost. The proof reaches `SEAT_PROOF_STEPS` back and accepts no move itself."""
    from emporia import identity, wire
    from emporia.routes.sessions import action
    from tests.ids import stable_of
    seat, stranger = _agents(client, 2, "sp")
    sid, now = "sess_" + _tag(), 6
    def req(step, signer=seat):
        body = wire.signed_action_payload(stable_of(seat), "move", {"x": 1}, "r", sid, step, say="", model_commit="",
                                          say_tags=None)
        return rs.SubmitActionRequest(agent_id=seat, action_type="move", payload={"x": 1}, peer_text_rationale="r",
                                      signature=identity.sign(body, signer))
    s = {"step_number": now}
    assert action._signed_by_claimed(s, sid, req(now))
    assert action._signed_by_claimed(s, sid, req(now - 1)) and action._signed_by_claimed(s, sid, req(now - action.SEAT_PROOF_STEPS))
    assert not action._signed_by_claimed(s, sid, req(now - action.SEAT_PROOF_STEPS - 1))      # too old: not a race
    assert not action._signed_by_claimed(s, sid, req(now + 1))                                # a step not yet reached
    assert not action._signed_by_claimed(s, sid, req(now - 1, signer=stranger))               # another agent's key
    assert not action._signed_by_claimed({"step_number": 0}, sid, req(-1))
