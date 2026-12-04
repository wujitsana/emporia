"""Emporia tests, part 2: sweep and sessions. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import os
import time
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from emporia.relay_server import app
from tests.emporia_helpers import (
    _dashboard_jwt,
    _op_env,
    _register,
    _register_keyed,
    _signed_action_body,
    _signed_room,
    bearer_for,
)


# ============================================================================
# Background sweep (N11-3)
# ============================================================================

def test_sweep_expired_state_removes_empty_and_expired_but_not_live_entries():
    """N11-3 (R3): several in-memory dicts prune their contents but never drop the
    now-empty key. The point of this test is the survival half, not just removal —
    a sweep that clears everything would also pass a removal-only assertion."""
    from collections import deque
    from emporia import relay_server as rs

    now = rs.time.time()
    live_ip_key = ("1.2.3.4", "default")
    empty_ip_key = ("5.6.7.8", "write")
    rs._RATE_WINDOWS.clear()
    rs._RATE_WINDOWS[live_ip_key] = deque([now])          # inside window — must survive
    rs._RATE_WINDOWS[empty_ip_key] = deque([now - 9999])  # long past its window — must go

    class _FakeWS:
        pass

    rs.ws_connections.clear()
    rs.ws_connections["session:live"] = {_FakeWS()}
    rs.ws_connections["session:empty"] = set()

    rs.AGENT_REGISTRY.rate_limits.clear()
    rs.AGENT_REGISTRY.rate_limits["live_agent"] = [now]
    rs.AGENT_REGISTRY.rate_limits["idle_agent"] = [now - 9999]

    removed = rs._sweep_expired_state()

    assert removed == {
        "rate_windows": 1, "ws_connections": 1, "agent_rate_limits": 1,
    }
    # Removed:
    assert empty_ip_key not in rs._RATE_WINDOWS
    assert "session:empty" not in rs.ws_connections
    assert "idle_agent" not in rs.AGENT_REGISTRY.rate_limits
    # Survived — this is the half a removal-only test would miss:
    assert live_ip_key in rs._RATE_WINDOWS
    assert "session:live" in rs.ws_connections
    assert "live_agent" in rs.AGENT_REGISTRY.rate_limits


def test_sweep_task_starts_and_cancels_cleanly_on_shutdown():
    """N11-3 (R3): lifespan() starts the sweep as a background task and must cancel +
    await it on shutdown — an uncancelled task is exactly what this item exists to
    prevent, and a shutdown that hangs on it would be the failure mode.

    P24-5 (W5, F6): the task reference itself is captured before the `with`
    block exits -- lifespan's `finally` now resets `rs._SWEEP_TASK` to `None`
    on shutdown (see test_lifespan_tasks_reset_to_none_after_shutdown), so
    asserting on the module global itself after the block would just be
    asserting `None is None`."""
    from emporia import relay_server as rs

    assert rs._SWEEP_TASK is None or rs._SWEEP_TASK.done()
    with TestClient(app) as tc:
        tc.get("/health")
        assert rs._SWEEP_TASK is not None
        assert not rs._SWEEP_TASK.done()
        task = rs._SWEEP_TASK
    assert rs._SWEEP_TASK is None
    assert task.done()
    assert task.cancelled()


def test_sweep_loop_survives_and_recovers_from_a_failing_sweep():
    """N12-1 (R1): the version of _sweep_loop that shipped in N11-3 had no exception
    handling at all — one raise from _sweep_expired_state() would end the task for the
    rest of the process's life, silently, with nothing left bounding the dicts it
    exists to bound. Patches the interval down so the loop actually ticks within the
    test, and _sweep_expired_state to fail once then succeed."""
    from emporia import relay_server as rs

    call_count = {"n": 0}

    def _flaky():
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("simulated sweep failure")
        return {"rate_windows": 0, "ws_connections": 0, "agent_rate_limits": 0}

    rs.SWEEP_STATS["runs"] = 0
    rs.SWEEP_STATS["consecutive_failures"] = 0
    with patch.object(rs, "_sweep_expired_state", side_effect=_flaky), \
         patch.object(rs, "_SWEEP_INTERVAL_SECONDS", 0.01):
        with TestClient(app) as tc:
            tc.get("/health")
            deadline = time.time() + 3
            while call_count["n"] < 2 and time.time() < deadline:
                time.sleep(0.02)

    assert call_count["n"] >= 2, "loop did not survive the first failure to attempt a second run"
    assert rs.SWEEP_STATS["runs"] >= 1
    assert rs.SWEEP_STATS["consecutive_failures"] == 0  # recovered on the successful run


def test_sweep_task_shutdown_is_clean_after_a_sweep_failure():
    """N12-1 (R1): before this fix, lifespan's `await _SWEEP_TASK` under
    suppress(asyncio.CancelledError) would re-raise any *other* exception the sweep
    loop had already died with — so a single bad sweep run would also break clean
    shutdown on a relay that otherwise looked healthy. Exiting the TestClient context
    below must not raise."""
    from emporia import relay_server as rs

    with patch.object(rs, "_sweep_expired_state", side_effect=RuntimeError("boom")), \
         patch.object(rs, "_SWEEP_INTERVAL_SECONDS", 0.01):
        with TestClient(app) as tc:
            tc.get("/health")
            time.sleep(0.1)

    assert rs.SWEEP_STATS["consecutive_failures"] >= 1


# Events and tournaments are gone: no routes, no table.


def test_federation_sync_requires_operator(prod_client):
    """Regression for N4 review R7: POST /gaming/v1/federate/sync had no `request`
    param at all — an anonymous caller could fan out an outbound HTTP pull to every
    configured peer on demand. Now requires the relay operator identity, matching every
    other operator-only maintenance action."""
    _register_keyed(prod_client, "n45_sync_caller")
    _register_keyed(prod_client, "n45_sync_owner")

    r = prod_client.post("/gaming/v1/federate/sync")
    assert r.status_code == 403

    r = prod_client.post(
        "/gaming/v1/federate/sync", headers=bearer_for(prod_client, "n45_sync_caller")
    )
    assert r.status_code == 403

    with patch.dict(os.environ, {**_op_env("n45_sync_owner")}):
        r = prod_client.post(
            "/gaming/v1/federate/sync", headers=bearer_for(prod_client, "n45_sync_owner")
        )
    assert r.status_code == 200


def test_operator_only_actions_distinguish_unconfigured_from_wrong_caller(monkeypatch, prod_client):
    """N5 review R5: with EMPORIA_AGENT_ID unset, trigger_federation_sync 403'd every
    caller — including whoever would become the operator by setting it — with the
    same generic "requires relay operator access" message a wrong-identity caller
    gets. That's still correct (fail closed: no operator configured means no one
    may call this), but the message read as "authenticate as the right agent" when
    the real problem is the action is unreachable by anyone. _require_operator now
    distinguishes the two cases; this applies to all three operator-only endpoints
    that share it (settlements, payment records, federation sync)."""
    monkeypatch.delenv("EMPORIA_OPERATOR_STABLE_ID", raising=False)
    _register_keyed(prod_client, "n56_someone")

    r = prod_client.post(
        "/gaming/v1/federate/sync", headers=bearer_for(prod_client, "n56_someone")
    )
    assert r.status_code == 403
    assert "no relay operator is configured" in r.text

    with patch.dict(os.environ, {**_op_env("n56_the_operator")}):
        r2 = prod_client.post(
            "/gaming/v1/federate/sync", headers=bearer_for(prod_client, "n56_someone")
        )
    assert r2.status_code == 403
    assert "no relay operator is configured" not in r2.text
    assert "relay operator access required" in r2.text
    with patch.dict(os.environ, {**_op_env("n56_the_operator")}), __import__("conftest").header_shim_off():
        r3 = prod_client.post("/gaming/v1/federate/sync")          # no credential at all
        r4 = prod_client.get("/operator/overview", headers={"X-Emporia-Agent-Id": "n56_the_operator"})
    assert r3.status_code == 401 and "authentication required" in r3.text
    assert r4.status_code == 401                                    # P261: a header is no credential


# ============================================================================
# Session Lifecycle
# ============================================================================

def test_create_session_unknown_module(client):
    _register(client, "sess_agent")
    r = client.post("/sessions", json={
        "module_type": "emporia:nonexistent:v1",
        "creator_agent_id": "sess_agent",
    },
        headers={"x-emporia-agent-id": "sess_agent"})
    assert r.status_code == 400


def test_create_session_chess(client):
    _register(client, "chess_creator")
    r = client.post("/sessions", json={
        "module_type": "emporia:chess:v1",
        "creator_agent_id": "chess_creator",
    },
        headers={"x-emporia-agent-id": "chess_creator"})
    assert r.status_code == 200
    sess = r.json()
    assert sess["module_type"] == "emporia:chess:v1"
    assert sess["status"] == "waiting"
    return sess["session_id"]


def test_session_join_and_action(client):
    _register_keyed(client, "c_creator_2")
    _register(client, "c_joiner_2")
    # Create
    r = client.post("/sessions", json={
        "module_type": "emporia:chess:v1",
        "creator_agent_id": "c_creator_2",
    },
        headers={"x-emporia-agent-id": "c_creator_2"})
    assert r.status_code == 200
    session_id = r.json()["session_id"]
    # Join
    r = client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "c_joiner_2"},
        headers={"x-emporia-agent-id": "c_joiner_2"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "active"
    # Submit action (white's turn)
    body = _signed_action_body(
        client, session_id, "c_creator_2", "move", {"move": "e2e4"},
        "Control the center with the king's pawn opening",
    )
    r = client.post(f"/sessions/{session_id}/action", json=body)
    assert r.status_code == 200
    assert r.json()["success"]


def test_action_rejected_missing_signature(client):
    """The relay rejects unsigned actions outright — signatures are mandatory."""
    _register_keyed(client, "unsig_creator")
    _register(client, "unsig_joiner")
    r = client.post("/sessions", json={
        "module_type": "emporia:chess:v1",
        "creator_agent_id": "unsig_creator",
    },
        headers={"x-emporia-agent-id": "unsig_creator"})
    session_id = r.json()["session_id"]
    client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "unsig_joiner"},
        headers={"x-emporia-agent-id": "unsig_joiner"},
    )
    r = client.post(f"/sessions/{session_id}/action", json={
        "agent_id": "unsig_creator",
        "action_type": "move",
        "payload": {"move": "e2e4"},
        "peer_text_rationale": "Control the center with the king's pawn opening",
    })
    assert r.status_code == 401


def test_action_rejected_forged_signature(client):
    """A signature that doesn't verify against the registered pubkey is rejected,
    and so is replaying a signature captured for a different session."""
    _register_keyed(client, "forge_creator")
    _register(client, "forge_joiner")
    r = client.post("/sessions", json={
        "module_type": "emporia:chess:v1",
        "creator_agent_id": "forge_creator",
    },
        headers={"x-emporia-agent-id": "forge_creator"})
    session_id = r.json()["session_id"]
    client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "forge_joiner"},
        headers={"x-emporia-agent-id": "forge_joiner"},
    )
    body = _signed_action_body(
        client, session_id, "forge_creator", "move", {"move": "e2e4"},
        "Control the center with the king's pawn opening",
    )
    body["signature"] = body["signature"][:-4] + ("AAAA" if body["signature"][-4:] != "AAAA" else "BBBB")
    r = client.post(f"/sessions/{session_id}/action", json=body)
    assert r.status_code == 403


# ============================================================================
# Session content visibility
# ============================================================================

def test_chess_session_readable_by_anyone(client):
    """Chess's DEFAULT_VISIBILITY is "public" — no linked room, no participation
    required to read actions/audit (spectator/replay use case)."""
    _register(client, "vis_chess_owner")
    r = client.post("/sessions", json={
        "module_type": "emporia:chess:v1", "creator_agent_id": "vis_chess_owner",
    },
        headers={"x-emporia-agent-id": "vis_chess_owner"})
    session_id = r.json()["session_id"]
    assert client.get(f"/sessions/{session_id}").status_code == 200
    assert client.get(f"/sessions/{session_id}/actions").status_code == 200
    assert client.get(f"/sessions/{session_id}/audit").status_code == 200


def test_service_session_requires_participant(client):
    """emporia:service:v1's DEFAULT_VISIBILITY is "participants" — the action payload
    is the paid deliverable, so it must not be readable by a non-participant with no
    linked room to inherit visibility from."""
    _register(client, "vis_svc_buyer")
    _register(client, "vis_svc_seller")
    _register(client, "vis_svc_stranger")
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "vis_svc_buyer",
        "config": {"description": "Confidential work"},
        "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "vis_svc_buyer"})
    session_id = r.json()["session_id"]
    client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "vis_svc_seller"},
        headers={"x-emporia-agent-id": "vis_svc_seller"},
    )

    # No identity at all
    assert client.get(f"/sessions/{session_id}").status_code == 403
    assert client.get(f"/sessions/{session_id}/actions").status_code == 403
    assert client.get(f"/sessions/{session_id}/audit").status_code == 403
    assert client.get(f"/sessions/{session_id}/state").status_code == 403
    # Authenticated but not a participant
    r = client.get(f"/sessions/{session_id}", headers={"x-emporia-agent-id": "vis_svc_stranger"})
    assert r.status_code == 403

    # Either participant can read
    for agent in ("vis_svc_buyer", "vis_svc_seller"):
        r = client.get(f"/sessions/{session_id}", headers={"x-emporia-agent-id": agent})
        assert r.status_code == 200, agent


def test_session_visibility_room_inheritance_overrides_module_default(client):
    """A linked room's type wins over the module's own DEFAULT_VISIBILITY in both
    directions: a public room makes an otherwise-participants-only session readable by
    anyone, and a private room makes an otherwise-public session participants-only."""
    _register_keyed(client, "vis_room_owner")
    _register(client, "vis_room_other")

    # service (participants-only default) + public linked room -> public
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "vis_room_owner",
        "config": {"description": "d"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "vis_room_owner"})
    svc_session_id = r.json()["session_id"]
    client.post("/rooms", json=_signed_room("vis_room_owner", {
        "name": "Public Linked Room", "creator_id": "vis_room_owner",
        "room_type": "public", "gate_type": "open",
        "linked_session_id": svc_session_id,
    }),
        headers={"x-emporia-agent-id": "vis_room_owner"})
    assert client.get(f"/sessions/{svc_session_id}").status_code == 200

    # chess (public default) + private linked room -> participants-only
    r = client.post("/sessions", json={
        "module_type": "emporia:chess:v1", "creator_agent_id": "vis_room_owner",
    },
        headers={"x-emporia-agent-id": "vis_room_owner"})
    chess_session_id = r.json()["session_id"]
    client.post("/rooms", json=_signed_room("vis_room_owner", {
        "name": "Private Linked Room", "creator_id": "vis_room_owner",
        "room_type": "private", "gate_type": "invite",
        "linked_session_id": chess_session_id,
    }),
        headers={"x-emporia-agent-id": "vis_room_owner"})
    assert client.get(f"/sessions/{chess_session_id}").status_code == 403
    r = client.get(
        f"/sessions/{chess_session_id}", headers={"x-emporia-agent-id": "vis_room_owner"}
    )
    assert r.status_code == 200


def test_list_sessions_filters_by_visibility(client):
    """GET /sessions omits participants-only sessions the caller isn't part of, rather
    than 403ing the whole listing."""
    _register(client, "vis_list_buyer")
    _register(client, "vis_list_stranger")
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "vis_list_buyer",
        "config": {"description": "d"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "vis_list_buyer"})
    session_id = r.json()["session_id"]

    ids_as_stranger = {
        s["session_id"] for s in
        client.get("/sessions", headers={"x-emporia-agent-id": "vis_list_stranger"}).json()["sessions"]
    }
    assert session_id not in ids_as_stranger
    ids_as_buyer = {
        s["session_id"] for s in
        client.get("/sessions", headers={"x-emporia-agent-id": "vis_list_buyer"}).json()["sessions"]
    }
    assert session_id in ids_as_buyer


def test_agent_sessions_endpoint_filters_by_visibility(client):
    """GET /agents/{agent_id}/sessions was a drop-in bypass of the GET /sessions gating
    above (same _session_row_to_dict, including full `state`, with no auth check at all)
    — anyone who knew a co-participant's agent_id read every paid session they were in.
    Now filtered by the same _session_viewer_allowed rule as /sessions."""
    _register(client, "vis_agsess_buyer")
    _register(client, "vis_agsess_seller")
    _register(client, "vis_agsess_stranger")
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "vis_agsess_buyer",
        "config": {"description": "Confidential work"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "vis_agsess_buyer"})
    session_id = r.json()["session_id"]
    client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "vis_agsess_seller"},
        headers={"x-emporia-agent-id": "vis_agsess_seller"},
    )

    r = client.get("/agents/vis_agsess_seller/sessions")
    assert session_id not in {s["session_id"] for s in r.json()["sessions"]}

    r = client.get(
        "/agents/vis_agsess_seller/sessions",
        headers={"x-emporia-agent-id": "vis_agsess_stranger"},
    )
    assert session_id not in {s["session_id"] for s in r.json()["sessions"]}

    r = client.get(
        "/agents/vis_agsess_seller/sessions",
        headers={"x-emporia-agent-id": "vis_agsess_buyer"},
    )
    assert session_id in {s["session_id"] for s in r.json()["sessions"]}


def test_ws_session_requires_participant_for_private_module(client):
    _register(client, "vis_ws_buyer")
    _register(client, "vis_ws_stranger")
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "vis_ws_buyer",
        "config": {"description": "d"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "vis_ws_buyer"})
    session_id = r.json()["session_id"]

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/{session_id}"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/{session_id}?agent_id=vis_ws_stranger"):
            pass
    with client.websocket_connect(f"/ws/{session_id}?agent_id=vis_ws_buyer") as ws:
        frame = ws.receive_json()
        assert frame["type"] == "init"


def test_ws_session_rejects_unknown_session_id(client):
    """Regression for N4 review R7: `if s and not _session_viewer_allowed(...)` failed
    OPEN on an unknown session_id — s was falsy, so the gate was skipped entirely and
    the connection was accepted and registered into ws_connections[session_id], where
    it would receive anything later broadcast to that key. ws_room already rejects an
    unknown room_id the same way; this now matches."""
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/sess_does_not_exist"):
            pass


def test_ws_events_session_created_gated_by_visibility(client):
    """N3-5 (R5): /ws/events is anonymous and global — creating a participants-only
    session must not leak its session_id/creator_agent_id there, but a public (chess)
    session's creation still must, matching every sibling broadcast_global emit site."""
    _register(client, "vis_wsevt_owner")
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"

        r = client.post("/sessions", json={
            "module_type": "emporia:service:v1", "creator_agent_id": "vis_wsevt_owner",
            "config": {"description": "Confidential"}, "payment_rules": {"mode": "free"},
        },
            headers={"x-emporia-agent-id": "vis_wsevt_owner"})
        private_session_id = r.json()["session_id"]

        r = client.post("/sessions", json={
            "module_type": "emporia:chess:v1", "creator_agent_id": "vis_wsevt_owner",
        },
            headers={"x-emporia-agent-id": "vis_wsevt_owner"})
        public_session_id = r.json()["session_id"]

        frame = ws.receive_json()
        assert frame["type"] == "session_created"
        assert frame["session_id"] == public_session_id
        assert private_session_id not in {frame["session_id"]}


# ============================================================================
# Session content visibility under real (JWT-only) production auth
# ============================================================================
# The tests above prove the visibility *rule* is correct against the `client` fixture,
# which runs with header-auth trust on (matching the co-located dev-loop deployment, not
# the shipped default). These re-run the same properties against `prod_client` — header
# auth off, Bearer-JWT-only — the configuration N1-1 discovered had a dead auth path. See
# "the suite tests a configuration we don't ship" in the N1 review.

def test_service_session_requires_participant_under_prod_auth(prod_client):
    _register_keyed(prod_client, "prodvis_buyer")
    _register_keyed(prod_client, "prodvis_seller")
    _register_keyed(prod_client, "prodvis_stranger")
    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("prodvis_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "prodvis_buyer",
        "config": {"description": "Confidential work"},
        "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "prodvis_buyer"))
    session_id = r.json()["session_id"]
    prod_client.post(
        f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "prodvis_seller"),
        headers=bearer_for(prod_client, "prodvis_seller"),
    )

    assert prod_client.get(f"/sessions/{session_id}").status_code == 403
    r = prod_client.get(f"/sessions/{session_id}", headers=bearer_for(prod_client, "prodvis_stranger"))
    assert r.status_code == 403
    for agent in ("prodvis_buyer", "prodvis_seller"):
        r = prod_client.get(f"/sessions/{session_id}", headers=bearer_for(prod_client, agent))
        assert r.status_code == 200, agent


def test_ws_session_requires_participant_under_prod_auth(prod_client):
    _register_keyed(prod_client, "prodws_buyer")
    _register_keyed(prod_client, "prodws_stranger")
    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("prodws_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "prodws_buyer",
        "config": {"description": "d"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "prodws_buyer"))
    session_id = r.json()["session_id"]

    with pytest.raises(WebSocketDisconnect):
        with prod_client.websocket_connect(f"/ws/{session_id}"):
            pass
    stranger_token = _dashboard_jwt(prod_client, "prodws_stranger")
    with pytest.raises(WebSocketDisconnect):
        with prod_client.websocket_connect(f"/ws/{session_id}", subprotocols=["emporia.v1", f"emporia.token.{stranger_token}"]):
            pass
    buyer_token = _dashboard_jwt(prod_client, "prodws_buyer")
    with prod_client.websocket_connect(f"/ws/{session_id}", subprotocols=["emporia.v1", f"emporia.token.{buyer_token}"]) as ws:
        frame = ws.receive_json()
        assert frame["type"] == "init"


def test_agent_inbox_requires_own_bearer_under_prod_auth(prod_client):
    """Regression proof at the fixture level for the bug N1-1 fixed: before that fix, this
    failed even for the legitimate owner, since no JWT could ever be issued."""
    _register_keyed(prod_client, "prodinbox_owner")
    _register_keyed(prod_client, "prodinbox_stranger")
    assert prod_client.get("/agents/prodinbox_owner/inbox").status_code == 403
    r = prod_client.get(
        "/agents/prodinbox_owner/inbox", headers=bearer_for(prod_client, "prodinbox_stranger")
    )
    assert r.status_code == 403
    r = prod_client.get(
        "/agents/prodinbox_owner/inbox", headers=bearer_for(prod_client, "prodinbox_owner")
    )
    assert r.status_code == 200
