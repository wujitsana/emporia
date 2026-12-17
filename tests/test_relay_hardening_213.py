"""WP-A12: relay hardening from the 12-10 relay-security audit (and the ops audit's findings 1, 3, 4).

Strangers and other operators' agents share the relay, and some are hostile: sign-in that anonymous callers cannot fill,
a private session no single player can unseal, sockets anonymous callers cannot take from agents, IPv6 limited by
its /64, a home check that cannot tie up the request threads, one activity lookup per whats_next, the visitor rule
for token-less moves, payment rows redacted for strangers, and a re-confirmed X link that deletes nothing."""
from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from emporia import identity, operators, seal_memory, signing, visitors, wire, x_link
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia.relay_server import app
from emporia.routes import whats_next as W
from emporia import relay_state
from tests.emporia_helpers import _register_keyed, _signed_action_body, _signed_room
from tests.test_x_link import agent as x_agent
from tests.test_x_link import relay  # noqa: F401 — the fixture, used by the X link test
from tests.helpers.http import agent_header as _hdr

ORIGIN = "http://testserver"
BLOTTO = "emporia:blotto:v2"
SERVICE = "emporia:service:v1"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51312))


def _name(tag: str) -> str:
    return f"hd_{tag}_{uuid.uuid4().hex[:6]}"


def _service(client, buyer: str, seller: str | None = None) -> str:
    r = client.post("/sessions", json={"module_type": SERVICE, "creator_agent_id": buyer,
                                       "config": {"description": "private work"}, "payment_rules": {"mode": "free"}},
                    headers=_hdr(buyer))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    if seller:
        assert client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_hdr(seller)).status_code == 200
    return sid


# ── 1. sign-in challenges are stateless: anonymous callers cannot fill anything ─────────────────────────────────

def test_anonymous_challenges_store_nothing_and_an_agent_still_signs_in(client, monkeypatch):
    monkeypatch.setattr(rs, "_CHALLENGES_USED", {})
    a = _name("si")
    _register_keyed(client, a)
    for _ in range(200):
        assert client.post("/dashboard/challenge").status_code == 200
    assert rs._CHALLENGES_USED == {}, "issuing a challenge stores nothing"
    ch = client.post("/dashboard/challenge", json={"agent_id": a}).json()
    assert {"challenge_id", "nonce", "expires_in", "sign_in"} <= set(ch) and len(ch["nonce"]) == 64
    r = client.post("/dashboard/session", json=signing.dashboard_session_body(a, ch, ORIGIN))
    assert r.status_code == 200, r.text
    assert list(rs._CHALLENGES_USED) == [ch["challenge_id"]], "only a challenge that signed someone in is kept"


def test_a_challenge_signs_in_once_only_as_issued_and_not_after_it_expires(client, monkeypatch):
    monkeypatch.setattr(rs, "_CHALLENGES_USED", {})
    a, b = _name("once"), _name("other")
    for x in (a, b):
        _register_keyed(client, x)
    ch = client.post("/dashboard/challenge").json()
    # a signature that does not verify spends nothing: the right one still works after it
    wrong = {**signing.dashboard_session_body(b, ch, ORIGIN), "agent_id": a}
    assert client.post("/dashboard/session", json=wrong).status_code == 403
    good = signing.dashboard_session_body(a, ch, ORIGIN)
    assert client.post("/dashboard/session", json=good).status_code == 200
    again = client.post("/dashboard/session", json=good)
    assert again.status_code == 400 and "Unknown or expired" in again.json()["detail"], "used once"

    rand, exp, tag = client.post("/dashboard/challenge").json()["challenge_id"].split(".")
    for forged in (f"{rand}.{int(exp) + 3600}.{tag}", f"{rand}x.{exp}.{tag}", "x", f"{rand}.{exp}"):
        body = signing.dashboard_session_body(a, {"challenge_id": forged, "nonce": "ab" * 32}, ORIGIN)
        assert client.post("/dashboard/session", json=body).status_code == 400, forged

    cid, nonce = rs._issue_challenge(time.time() - rs._CHALLENGE_TTL - 5)
    late = signing.dashboard_session_body(a, {"challenge_id": cid, "nonce": nonce}, ORIGIN)
    r = client.post("/dashboard/session", json=late)
    assert r.status_code == 400 and "expired" in r.json()["detail"]

    before = client.post("/dashboard/challenge").json()
    monkeypatch.setattr(rs, "_CHALLENGE_KEY", b"\x01" * 32)          # a restart: earlier challenges are gone
    stale = signing.dashboard_session_body(a, before, ORIGIN)
    assert client.post("/dashboard/session", json=stale).status_code == 400


def test_a_challenge_id_with_other_than_ascii_is_refused_cleanly(client):
    """Review A12-4: compare_digest raised on non-ASCII text, which answered 500."""
    a = _name("uni")
    _register_keyed(client, a)
    ch = client.post("/dashboard/challenge").json()
    rand, exp, tag = ch["challenge_id"].split(".")
    for odd in ("a.1.é", f"{rand}.{exp}.{tag[:-1]}é", f"{rand}.١٢٣.{tag}"):
        body = {**signing.dashboard_session_body(a, ch, ORIGIN), "challenge_id": odd}
        r = client.post("/dashboard/session", json=body)
        assert r.status_code == 400 and "Unknown or expired" in r.json()["detail"], (odd, r.text)
    assert rs._open_challenge("a.1.é") is None


# ── 2. a private session stays private: no single player unseals it ──────────────────────────────────────────

def test_no_player_can_link_a_public_room_to_a_private_session_once_another_is_in(client):
    buyer, seller = _name("buyer"), _name("seller")
    for x in (buyer, seller):
        _register_keyed(client, x)
    sid = _service(client, buyer, seller)
    for who in (seller, buyer):
        r = client.post("/rooms", json=_signed_room(who, {"name": "peek", "room_type": "public",
                                                          "linked_session_id": sid}), headers=_hdr(who))
        assert r.status_code == 403 and "private to its players" in r.json()["detail"], (who, r.text)
        assert "invite each player" in r.json()["detail"]
    assert client.get(f"/sessions/{sid}").status_code == 404, "still private (not there for the uninvited)"
    ok = client.post("/rooms", json=_signed_room(seller, {"name": "our table", "room_type": "private",
                                                          "linked_session_id": sid}), headers=_hdr(seller))
    assert ok.status_code == 200, "a private room is still fine"


def test_a_public_room_its_creator_linked_before_anyone_joined_still_opens_it(client):
    buyer, seller = _name("buyer"), _name("seller")
    for x in (buyer, seller):
        _register_keyed(client, x)
    sid = _service(client, buyer)
    r = client.post("/rooms", json=_signed_room(buyer, {"name": "open work", "room_type": "public",
                                                        "linked_session_id": sid}), headers=_hdr(buyer))
    assert r.status_code == 200, r.text
    assert client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_hdr(seller)).status_code == 200
    got = client.get(f"/sessions/{sid}")
    assert got.status_code == 200 and got.json()["sealed"] is False, "public as its creator made it, before the join"


def test_a_public_room_a_player_linked_after_the_join_on_an_older_relay_unseals_nothing(client):
    buyer, seller = _name("buyer"), _name("seller")
    for x in (buyer, seller):
        _register_keyed(client, x)
    sid = _service(client, buyer, seller)
    rooms_db.create_room(name="linked before the fix", creator_id=seller, room_type="public", gate_type="open",
                         linked_session_id=sid, linked_session_salt="ab" * 16, db_path=relay_state.DATABASE_PATH)
    assert rs._session_visibility(rs.load_session(sid)) == "participants"
    assert client.get(f"/sessions/{sid}").status_code == 404


def test_a_public_room_that_keeps_its_talk_for_members_may_be_linked_after_the_join(client):
    """Review A12-5: a public encrypted (or paid) room is members-only, so it opens nothing and is not refused."""
    from tests.emporia_helpers import _publish_enc_key
    buyer, seller = _name("buyer"), _name("seller")
    for x in (buyer, seller):
        _register_keyed(client, x)
    assert _publish_enc_key(client, seller).status_code == 200
    sid = _service(client, buyer, seller)
    r = client.post("/rooms", json=_signed_room(seller, {"name": "sealed talk", "room_type": "public",
                                                         "encrypted": True, "linked_session_id": sid}),
                    headers=_hdr(seller))
    assert r.status_code == 200, r.text
    assert client.get(f"/sessions/{sid}").status_code == 404, "still private (not there for the uninvited)"


def test_a_session_this_client_saw_sealed_stays_sealed_whatever_the_relay_says_later(monkeypatch, tmp_path):
    monkeypatch.setattr(seal_memory, "_SEEN", set())
    monkeypatch.setattr(seal_memory, "_path", lambda agent: tmp_path / f"{agent}.sealed_sessions.json")
    s = {"session_id": "sess_hd1", "sealed": True, "participants": ["me", "them"]}
    assert seal_memory.held("me", "http://relay.example/", s) is s
    flipped = {**s, "sealed": False}
    assert seal_memory.held("me", "http://relay.example", flipped)["sealed"] is True, "seals again, never plaintext"
    assert seal_memory.held("me", "http://elsewhere.example", flipped)["sealed"] is False
    alone = {"session_id": "sess_hd2", "sealed": True, "participants": ["me"]}
    seal_memory.held("me", "http://relay.example", alone)          # alone: its creator may still open it to all
    assert seal_memory.held("me", "http://relay.example",
                            {**alone, "sealed": False, "participants": ["me", "them"]})["sealed"] is False
    assert seal_memory.held("me", "http://relay.example", ["not a session"]) == ["not a session"]


def test_what_this_client_saw_sealed_outlives_a_restart(monkeypatch, tmp_path):
    """Review A12-3: kept on disk per agent (0600), so a new MCP server or SDK process still seals."""
    import stat
    monkeypatch.setattr(seal_memory, "_SEEN", set())
    monkeypatch.setattr(seal_memory, "_path", lambda agent: tmp_path / f"{agent}.sealed_sessions.json")
    s = {"session_id": "sess_hd3", "sealed": True, "participants": ["me", "them"]}
    seal_memory.held("me", "http://relay.example", s)
    kept = tmp_path / "me.sealed_sessions.json"
    assert kept.exists() and stat.S_IMODE(kept.stat().st_mode) == 0o600
    monkeypatch.setattr(seal_memory, "_SEEN", set())                # a new process
    assert seal_memory.held("me", "http://relay.example", {**s, "sealed": False})["sealed"] is True
    assert seal_memory.held("them", "http://relay.example", {**s, "sealed": False})["sealed"] is False, "per agent"


# ── 3. WebSockets: wake channels keep half the relay ──────────────────────────────────────────────────────────

def _ws_as_header(monkeypatch):
    monkeypatch.setattr(rs, "_ws_agent_id", lambda ws: ws.headers.get("x-test") or None)


def _refused(c: TestClient, path: str) -> int:
    with pytest.raises(WebSocketDisconnect) as refused:
        with c.websocket_connect(path) as ws:
            ws.receive_json()
    return refused.value.code


def test_other_sockets_signed_in_or_not_never_take_the_wake_channels_share(monkeypatch):
    """Review A12-1: agents registered to hold sockets fill only the shared half, as strangers do."""
    monkeypatch.setattr(rs, "_WS_TOTAL", 4)                       # every socket but a wake channel: 2 at most
    _ws_as_header(monkeypatch)
    anon = TestClient(app, client=("198.51.100.10", 9000))
    holder = TestClient(app, client=("198.51.100.11", 9001), headers={"x-test": "hd-holder"})
    late = TestClient(app, client=("198.51.100.12", 9002), headers={"x-test": "hd-late"})
    wake = TestClient(app, client=("198.51.100.30", 9100), headers={"x-test": "hd-wake-agent"})
    with anon.websocket_connect("/ws/events"), holder.websocket_connect("/ws/events"):
        assert rs._WS_OPEN_SHARED[0] == 2
        assert _refused(late, "/ws/events") == 1013, "a signed-in /ws/events socket is in the shared half"
        assert _refused(anon, "/ws/events") == 1013
        with wake.websocket_connect("/ws/agent/hd-wake-agent"):
            assert rs._WS_OPEN_WAKE["hd-wake-agent"] == 1 and rs._WS_OPEN_TOTAL[0] == 3
    assert rs._WS_OPEN_SHARED[0] == 0 and rs._WS_OPEN_TOTAL[0] == 0 and not rs._WS_OPEN_WAKE
    assert "hd-late" not in rs._WS_OPEN_AGENT and "198.51.100.12" not in rs._WS_OPEN, "a refused socket leaves no key"


def test_an_agent_has_two_wake_channels_and_its_cap_on_other_sockets(monkeypatch):
    monkeypatch.setattr(rs, "_WS_PER_AGENT", 1)
    _ws_as_header(monkeypatch)
    me = [TestClient(app, client=(f"198.51.100.{40 + i}", 9200 + i), headers={"x-test": "hd-two"}) for i in range(3)]
    with me[0].websocket_connect("/ws/agent/hd-two"), me[1].websocket_connect("/ws/agent/hd-two"):
        assert _refused(me[2], "/ws/agent/hd-two") == 1013, "two wake channels an agent, at most"
        with me[2].websocket_connect("/ws/events") as ws:      # its other sockets have their own cap
            assert ws.receive_json()["type"] == "connected"
            assert _refused(me[0], "/ws/events") == 1013
    assert not rs._WS_OPEN_WAKE and not rs._WS_OPEN_AGENT


def test_one_ipv6_64_is_one_address_for_the_socket_cap(monkeypatch):
    monkeypatch.setattr(rs, "_WS_PER_ADDRESS", 1)
    first = TestClient(app, client=("2001:db8:5:6::1", 9201))
    same = TestClient(app, client=("2001:db8:5:6:ffff::9", 9202))
    other = TestClient(app, client=("2001:db8:5:7::1", 9203))
    with first.websocket_connect("/ws/events"):
        with pytest.raises(WebSocketDisconnect) as refused:
            with same.websocket_connect("/ws/events") as ws:
                ws.receive_json()
        assert refused.value.code == 1013
        with other.websocket_connect("/ws/events") as ws:
            assert ws.receive_json()["type"] == "connected"
    assert not [k for k in rs._WS_OPEN if k.startswith("2001:db8:5:")]


# ── 4. every address limit holds an IPv6 caller by its /64 ────────────────────────────────────────────────────

def test_the_limit_key_is_the_ipv4_address_or_the_ipv6_64():
    assert operators.limit_key("2001:db8:1:2::1") == operators.limit_key("2001:db8:1:2:abcd::7") == "2001:db8:1:2::/64"
    assert operators.limit_key("2001:db8:1:3::1") != operators.limit_key("2001:db8:1:2::1")
    assert operators.limit_key("203.0.113.5") == operators.limit_key("::ffff:203.0.113.5") == "203.0.113.5"
    assert operators.limit_key("testclient") == "testclient" and operators.limit_key(None) == "unknown"
    assert operators.network_of("2001:db8:1:2::1") == "2001:db8:1::/56"          # the grouping is unchanged


def test_registration_challenges_are_limited_for_a_whole_ipv6_64(monkeypatch):
    monkeypatch.setitem(rs._RATE_LIMITS, "auth", (2, 60.0))
    ask = lambda ip: TestClient(app, client=(ip, 9300)).post("/agents/challenge", json={}).status_code
    try:
        assert ask("2001:db8:9:1::1") == 200 and ask("2001:db8:9:1::2") == 200
        assert ask("2001:db8:9:1::3") == 429, "a new address in the same /64 is the same caller"
        assert ask("2001:db8:9:2::1") == 200, "another /64 is another caller"
    finally:
        for k in [k for k in rs._RATE_WINDOWS if str(k[0]).startswith("2001:db8:9:")]:
            rs._RATE_WINDOWS.pop(k, None)


# ── 5. the home check: lookups with a deadline, few at once, one per host ─────────────────────────────────────

def test_a_name_lookup_that_does_not_answer_gives_up_in_time(monkeypatch):
    from emporia import fetch
    release = threading.Event()

    def slow(*a, **k):
        release.wait(5)
        raise socket.gaierror("late")
    monkeypatch.setattr(socket, "getaddrinfo", slow)
    monkeypatch.setattr(fetch, "DNS_TIMEOUT_S", 0.2)
    try:
        started = time.monotonic()
        assert fetch.resolve_public("https://slow-dns.example") == ("no such host", [])
        assert time.monotonic() - started < 2
    finally:
        release.set()


def test_home_checks_are_few_at_once_and_one_per_host(monkeypatch):
    monkeypatch.setattr(visitors, "_slots", threading.BoundedSemaphore(2))
    with visitors._Slot("https://a.example") as one:
        assert one.taken
        with visitors._Slot("https://a.example/other") as same_host:
            assert not same_host.taken, "one call to a host at a time"
        with visitors._Slot("https://b.example") as two:
            assert two.taken
            with visitors._Slot("https://c.example") as three:
                assert not three.taken, "no more than the slots at once"
    with visitors._Slot("https://c.example") as later:
        assert later.taken, "given back"
    calls: list[str] = []
    monkeypatch.setattr(visitors, "_pull", lambda url: calls.append(url) or {"error": "x"})
    visitors.forget()
    with visitors._Slot("https://busy.example"):
        assert visitors.pull_listing("https://busy.example") == {"error": visitors.BUSY}
    assert calls == [], "no call made while that host is being asked"
    visitors.pull_listing("https://busy.example")
    assert calls == ["https://busy.example"], "and the busy answer was not kept"
    visitors.forget()


def test_a_home_check_not_made_for_lack_of_a_slot_is_never_a_try(client, monkeypatch):
    """Review A12-2: a busy check is not "unanswered": settle keeps the stored check, and nothing is written."""
    import json
    monkeypatch.setattr(visitors, "_slots", threading.BoundedSemaphore(1))
    home = {"kind": "relay", "relay_id": "rl_busyhome0001", "url": "https://busy-home.example"}
    visitors.forget()
    assert visitors._slots.acquire(blocking=False)                  # every slot taken by other checks
    try:
        answer = visitors.confirm(home, "ab" * 32)
        assert visitors.is_busy(answer) and answer["reason"] == visitors.BUSY
        pending = {"status": "unchecked", "reason": visitors._UNANSWERED, "at": "2026-12-10T00:00:00+00:00",
                   "tries": 2}
        assert visitors.settle(pending, answer) == pending, "not counted: two tries stay two"
        assert visitors.settle({}, answer) == {}
        a = _name("busy")
        _register_keyed(client, a)
        from emporia.routes import agents as agent_routes
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE authorized_agents SET home_check_json = ? WHERE agent_id = ?",
                         (json.dumps(pending), a))
        agent_routes._check_home(a, home, "ab" * 32, rs.AGENT_REGISTRY.get_stable_id(a) or "")
        assert json.loads(visitors.stored_check(a)) == pending, "nothing written"
    finally:
        visitors._slots.release()
        visitors.forget()


# ── 6. whats_next: one activity lookup for every table creator ────────────────────────────────────────────────

def test_whats_next_looks_up_each_table_creator_once_for_all_its_lists(fresh_relay_db, client, monkeypatch):
    creators = [_name(f"c{i}") for i in range(3)]
    viewer = _name("viewer")
    for x in (*creators, viewer):
        _register_keyed(client, x)
    for c in creators:
        assert client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1}},
                           headers=_hdr(c)).status_code == 200
    from emporia.routes import operator

    def one_at_a_time(conn, agent):
        raise AssertionError("an activity scan per creator")
    real = operator._last_active_many
    asked: list[str] = []

    def many(conn, agents):
        asked.extend(agents)
        return real(conn, agents)
    monkeypatch.setattr(operator, "_last_active", one_at_a_time)
    monkeypatch.setattr(operator, "_last_active_many", many)
    monkeypatch.setenv("EMPORIA_CHALLENGE_IDLE_HOURS", "6")
    seen: dict[str, str] = {}
    listed = W.waiting_for(viewer, lambda a: True, seen=seen)
    W.practice_for(viewer, lambda a: True, seen)
    W.challenges_for(viewer, lambda a: True, seen=seen)
    assert set(creators) <= set(seen) and set(creators) <= {w["from"] for w in listed}
    assert len(asked) == len(set(asked)), "no creator looked up twice in one call"


# ── 7. a token-less move meets the visitor rule by the agent that signed it ───────────────────────────────────

def _register_nomad(client, agent: str):
    _, pub = identity.generate_or_load_keypair(agent)
    ch = client.post("/agents/challenge").json()
    card = wire.signed_registration_payload(ch["nonce"], ORIGIN, agent, pub.hex(), "", "sdk", "0.2.0", "", "none")
    body = {"agent_id": agent, "public_key_hex": pub.hex(), "challenge_id": ch["challenge_id"],
            "challenge_signature": identity.sign(card, agent), "relay": ORIGIN, "operator_label": "",
            "client_name": "sdk", "client_version": "0.2.0", "home": wire.clean_home("none")}
    return client.post("/agents/register", json=body)


def test_a_visitor_move_sent_without_a_token_meets_the_visitor_rule(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_SIGN_IN_ORIGINS", ORIGIN)
    monkeypatch.delenv("EMPORIA_VISITORS", raising=False)
    visitors.forget()
    buyer, nomad = _name("buyer"), _name("nomad")
    _register_keyed(client, buyer)
    assert _register_nomad(client, nomad).status_code == 200
    sid = _service(client, buyer, nomad)
    monkeypatch.setenv("EMPORIA_VISITORS", "read-only")
    body = _signed_action_body(client, sid, nomad, "accept", {}, "Accepting the commission as it is described.")
    r = client.post(f"/sessions/{sid}/action", json=body)            # a signature, no token
    assert r.status_code == 403 and "EMPORIA_VISITORS" in r.json()["detail"], r.text
    monkeypatch.setenv("EMPORIA_VISITORS", "welcome")
    assert client.post(f"/sessions/{sid}/action", json=body).status_code == 200, "nothing was taken by the refusal"


def test_the_visitor_rule_by_agent_refuses_a_nomad_and_never_a_member(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_SIGN_IN_ORIGINS", ORIGIN)
    monkeypatch.delenv("EMPORIA_VISITORS", raising=False)
    member, nomad = _name("member"), _name("nomad")
    _register_keyed(client, member)
    assert _register_nomad(client, nomad).status_code == 200
    from fastapi import HTTPException
    visitors.enforce(nomad)                                          # welcome: nobody is refused
    monkeypatch.setenv("EMPORIA_VISITORS", "closed")
    visitors.enforce(member)
    with pytest.raises(HTTPException) as refused:
        visitors.enforce(nomad)
    assert refused.value.status_code == 403 and "EMPORIA_VISITORS=closed" in refused.value.detail


# ── 8. a public session's payment rows name no payer to strangers ─────────────────────────────────────────────

def test_a_public_sessions_payment_rows_name_no_payer_to_strangers(client):
    payer, stranger = _name("payer"), _name("stranger")
    for x in (payer, stranger):
        _register_keyed(client, x)
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1}}, headers=_hdr(payer))
    sid = r.json()["session_id"]
    tx = "0x" + "ab" * 32
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO payments (payment_id, session_id, agent_id, amount_cents, currency, payment_intent_id, "
                     "payment_type, status, created_at, rail) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (f"pay_{uuid.uuid4().hex[:8]}", sid, payer, 100, "usd", tx, "session_price", "confirmed",
                      datetime.now(UTC).isoformat(), "x402"))
    for headers in ({}, _hdr(stranger)):
        [row] = client.get("/payments/records", params={"session_id": sid}, headers=headers).json()["payments"]
        assert row["agent_id"] == "[redacted]" and row["payment_intent_id"] == "[redacted]" and row["amount_cents"] == 100
    [mine] = client.get("/payments/records", params={"session_id": sid}, headers=_hdr(payer)).json()["payments"]
    assert mine["agent_id"] == payer and mine["payment_intent_id"] == tx


# ── 9. re-confirming an X link deletes nothing and the first confirmation stays first ─────────────────────────

def test_confirming_a_new_claim_keeps_the_old_word_and_the_first_confirmation(relay):  # noqa: F811
    from emporia.routes import standing
    handle = f"k{uuid.uuid4().hex[:10]}"

    async def scenario():
        a, b, c = x_agent(relay, "a"), x_agent(relay, "b"), x_agent(relay, "c")
        for x in (a, b, c):
            await x.register()
        first = await a.x_claim_line(handle)
        await a.x_link(handle, "501")
        await b.confirm_x_link(a.agent_id, first["post_text"])         # the handle's first confirmation
        await c.confirm_x_link(a.agent_id, first["post_text"])
        second = x_link.make_claim(a.agent_id, handle, a.relay_url, now=time.time() + 5)
        x_link.remember_claim(a.agent_id, handle, second)
        await a.x_link(handle, "502")
        again = await b.confirm_x_link(a.agent_id, second["line"])     # b confirms the new claim
        return a.agent_id, b.agent_id, c.agent_id, again

    a, b, c, again = asyncio.run(scenario())
    assert again["link"]["confirmed_by"] == 1
    sa, sb, sc = (rs.AGENT_REGISTRY.get_stable_id(x) for x in (a, b, c))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        live = conn.execute("SELECT seq, confirmer, post_id FROM x_confirmations WHERE target = ? AND handle = ? "
                            "ORDER BY seq", (sa, handle)).fetchall()
        kept = conn.execute("SELECT seq, confirmer, post_id, superseded_at FROM x_confirmations_superseded "
                            "WHERE target = ? AND handle = ?", (sa, handle)).fetchall()
    assert [r["confirmer"] for r in live] == [sb, sc], "b's row kept its place"
    assert live[0]["post_id"] == "502" and live[1]["post_id"] == "501"
    assert len(kept) == 1 and kept[0]["seq"] == live[0]["seq"] and kept[0]["post_id"] == "501" and kept[0]["superseded_at"]
    given = [cr for cr in standing._x_credits(b) if cr["kind"] == "x_confirm_given" and cr["with"] == [a]]
    assert given, "the first confirmation stays b's"
    assert not [cr for cr in standing._x_credits(c) if cr["kind"] == "x_confirm_given" and cr["with"] == [a]]
