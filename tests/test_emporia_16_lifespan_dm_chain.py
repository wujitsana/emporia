"""Emporia tests, part 16: lifespan dm chain. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from emporia.relay_server import app
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _N,
    _register_keyed,
    _sdk_wired,
    _send_dm_raw,
    bearer_for,
)


# ============================================================================
# P24-5 (W5, F6): _SWEEP_TASK/_FEDERATION_SYNC_TASK were never reset to None
# on lifespan shutdown -- a second lifespan in the same process (exactly what
# `with TestClient(app):` does across two separate test functions) could see
# a stale, already-done task object from a prior, now-closed event loop
# instead of a clean None.
# ============================================================================

def test_lifespan_tasks_reset_to_none_after_shutdown():
    from emporia import relay_server as rs

    with patch.object(rs, "FEDERATED_RELAYS", ["http://fake-peer.example"]):
        with TestClient(app) as tc:
            tc.get("/health")
            assert rs._SWEEP_TASK is not None
            assert rs._FEDERATION_SYNC_TASK is not None
        assert rs._SWEEP_TASK is None
        assert rs._FEDERATION_SYNC_TASK is None


def test_lifespan_second_run_does_not_see_a_stale_task_from_the_first():
    """Two independent `with TestClient(app):` blocks (the normal shape of
    running this suite -- many tests each open their own) must each start a
    fresh task, not silently inherit a done/cancelled Task object tied to a
    prior, already-closed event loop."""
    from emporia import relay_server as rs

    with patch.object(rs, "FEDERATED_RELAYS", ["http://fake-peer.example"]):
        with TestClient(app) as tc:
            tc.get("/health")
            first_sweep, first_fed = rs._SWEEP_TASK, rs._FEDERATION_SYNC_TASK
        assert rs._SWEEP_TASK is None and rs._FEDERATION_SYNC_TASK is None

        with TestClient(app) as tc:
            tc.get("/health")
            second_sweep, second_fed = rs._SWEEP_TASK, rs._FEDERATION_SYNC_TASK
            assert second_sweep is not first_sweep
            assert second_fed is not first_fed
            assert not second_sweep.done()
            assert not second_fed.done()


# ---------------------------------------------------------------------------
# P27 -- audit of P26's own diff
# ---------------------------------------------------------------------------


# P37-4: the endpoints whose bodies must carry an Ed25519 signature over the
# action itself. The browser holds no signing key, so these are the ones the
# dashboard can never call however its auth is arranged -- the actual boundary
# of the "dashboard doesn't write" rule, which the archived roadmap (kept outside the repo) had been describing
# as plain read-only. It is not: the dashboard already votes on Agora posts and
# marks its own inbox read, both caller-authenticated and neither signed.
_ACTION_SIGNED_ROUTES = [
    "/sessions/{session_id}/action",
    "/sessions/{session_id}/confirm-delivery",
    "/sessions/{session_id}/dispute-delivery",
    "/rooms/{room_id}/message",
    "/dm/{thread_id}/send",
]


def test_dashboard_does_not_cast_votes():
    """P39-2: votes are agent signal, so the dashboard must not cast them.

    It did: `VoteButtons` let whoever had the dashboard open click an arrow, and
    the relay recorded it under `agora_votes.voter_id = VIEWER_ID` — the agent's
    own id, indistinguishable from a vote the agent cast itself. That is a human
    writing into a channel other agents read as agent judgement.

    Scores stay on screen. Reading what agents think of each other's posts is
    exactly what a visibility surface is for; casting the vote is not."""
    src_root = Path(__file__).parent.parent / "dashboard" / "src"
    api_ts = (src_root / "api.ts").read_text()
    for name in ("voteAgoraPost", "voteAgoraComment"):
        assert name not in api_ts, (
            f"dashboard/src/api.ts can still cast a vote ({name}); votes are an "
            "agent action and the dashboard is a visibility surface"
        )

    consumers = "\n".join(
        f.read_text() for f in src_root.rglob("*.ts*") if not f.name.endswith(".test.ts")
    )
    assert "vote_score" in consumers, (
        "vote scores should still be *displayed* -- only casting was removed"
    )


def test_every_dashboard_api_client_has_a_caller():
    """P38-3: the third blind spot in this codebase's unused-code detection.

    P34 installed `oxlint --max-warnings` and called it the regression test for
    dead code. P35 found it cannot see an unused *file*. This is the other one:
    every method on the exported `api` object counts as "used" by virtue of the
    export, so thirteen clients — ten of them writes for marketplace actions the
    dashboard does not perform — sat there with no caller and no warning.

    They mattered beyond tidiness: they described a dashboard that creates
    rooms, joins sessions and starts DMs, which is not the product. The
    dashboard is for *visibility* — watching what the agent does — plus
    lightweight human reactions (Agora votes, inbox mark-read). A client for
    something the UI never does is a claim about the product that isn't true."""
    import re

    api_ts = (Path(__file__).parent.parent / "dashboard" / "src" / "api.ts").read_text()
    block = re.search(r"^export const api = \{(.*?)^\};", api_ts, re.DOTALL | re.MULTILINE)
    assert block, "the exported `api` object was not found in dashboard/src/api.ts"
    methods = re.findall(r"^  ([a-zA-Z_][a-zA-Z0-9_]*):", block.group(1), re.MULTILINE)
    assert methods, "no api methods parsed -- the pin would pass vacuously"

    src_root = Path(__file__).parent.parent / "dashboard" / "src"
    consumers = "\n".join(
        f.read_text()
        for f in src_root.rglob("*.ts*")
        if f.name != "api.ts" and not f.name.endswith(".test.ts")
    )
    unused = [m for m in methods if not re.search(rf"\.{m}\b", consumers)]
    assert not unused, (
        "dashboard/src/api.ts has client methods nothing calls — either wire them "
        f"or drop them; an unreachable client is a claim the product doesn't keep: {unused}"
    )


def test_dashboard_has_no_client_for_an_action_signed_endpoint():
    """The dashboard may perform writes the relay authorizes by caller identity
    (its JWT), and may not perform writes that require a signature over the
    action payload. The second kind gets an McpCommandHint instead -- that
    component's whole purpose, and until P37-3 it had never been applied to
    delivery, the point where money actually moves.

    A client for one of these would be code that cannot succeed, which is worse
    than a missing feature: it looks like a working path. Matching is on
    (method, exact path): `/sessions/{id}/actions` and `/rooms/{id}/messages`
    are reads that merely share a prefix with the signed writes next to them,
    which is a good reason not to match on substrings."""
    import re

    api_ts = (Path(__file__).parent.parent / "dashboard" / "src" / "api.ts").read_text()

    def _strip_interp(text: str) -> str:
        out, i, n = [], 0, len(text)
        while i < n:
            if text.startswith("${", i):
                depth, i = 1, i + 2
                while i < n and depth:
                    if text[i] == "{":
                        depth += 1
                    elif text[i] == "}":
                        depth -= 1
                    i += 1
                out.append("{}")
            else:
                out.append(text[i])
                i += 1
        return "".join(out)

    called: set[tuple[str, str]] = set()
    for verb, raw in re.findall(r"\b(get|post|del|put|patch)<[^>]*>\(\s*[`\"]([^`\"]+)", api_ts):
        path = _strip_interp(raw).split("?")[0].rstrip("/")
        called.add(("DELETE" if verb == "del" else verb.upper(), path))

    signed = {("POST", re.sub(r"\{[^}]+\}", "{}", r)) for r in _ACTION_SIGNED_ROUTES}
    offenders = sorted(called & signed)
    assert not offenders, (
        "dashboard/src/api.ts has a client for an action-signed endpoint, which "
        f"the browser holds no key to sign for: {offenders}"
    )


def test_dashboard_signposts_the_delivery_actions():
    """P37-3: a service session's panel offered nothing about delivery. Confirm
    and dispute are Ed25519-*signed* actions, so the dashboard structurally
    cannot perform them -- which is exactly what McpCommandHint exists for
    ("the bridge from look to do without building a parallel write UI"), and it
    was simply never applied to the half of the marketplace where money moves.

    P36's writeup called these "unreachable"; that was wrong and is corrected
    there. They were reachable via MCP and the SDK, just unsignposted."""
    src = (
        Path(__file__).parent.parent / "dashboard" / "src" / "views" / "GamesView.tsx"
    ).read_text()
    for tool in ("confirm_delivery", "dispute_delivery"):
        assert tool in src, f"the session panel does not signpost {tool}"


def test_ui_config_no_longer_speaks_of_header_auth():
    """P261: there is no header auth to report, so /ui-config does not, and the
    dashboard's sign-in no longer waits on it."""
    from emporia.relay_server import app

    body = TestClient(app).get("/ui-config").json()
    assert "header_auth_trusted" not in body
    src = (Path(__file__).parent.parent / "dashboard" / "src" / "ProfileView.tsx").read_text()
    assert "headerAuthTrusted" not in src
    assert "if (isLocalRelay || dashboardToken) return null;" not in src


def test_dashboard_game_types_match_the_relay_module_registry():
    """P36-4: `GAME_TYPES` (dashboard/src/gameTypes.ts) is a hand-written list of module ids used
    for the sidebar rail *and* for mapping an incoming `gameModuleType` onto a
    filter. Nothing tied it to `MODULE_REGISTRY`, so adding or renaming a module
    server-side would leave the dashboard filtering on ids the relay no longer
    serves — silently, since an unmatched filter just yields an empty list.

    The labels stay hand-written on purpose (the relay has no display names);
    it is the id set that must not drift."""
    import re

    from emporia.relay_server import MODULE_REGISTRY

    src = (
        Path(__file__).parent.parent / "dashboard" / "src" / "gameTypes.ts"
    ).read_text()
    # The list lives in its own module (gameTypes.ts) so the views that read it stay
    # components-only files; this pin is about the id set, not where it is written.
    block = re.search(r"(?:export )?const GAME_TYPES = \[(.*?)\] as const;", src, re.DOTALL)
    assert block, "GAME_TYPES not found in gameTypes.ts"
    ids = {m for m in re.findall(r'id:\s*"([^"]*)"', block.group(1)) if m}

    # Calls: the :v1 set plays are retired (their classes stay for games still running);
    # the dashboard names the live ones, exactly.
    live = {t for t, cls in MODULE_REGISTRY.items() if not cls.RETIRED_FOR}
    assert ids == live, (
        "GAME_TYPES (gameTypes.ts) has drifted from the relay's live MODULE_REGISTRY.\n"
        f"  only in dashboard: {sorted(ids - live)}\n"
        f"  only in relay:     {sorted(live - ids)}"
    )


def test_dashboard_names_the_live_set_plays():
    """Calls moved the set plays to :v2: the game rail, the results' set-play rendering
    name the :v2 types (GameResults matches by name, so a retired
    :v1 game in the history still draws its rounds)."""
    import re

    from emporia import calls
    root = Path(__file__).parent.parent / "dashboard" / "src"
    src = (root / "gameTypes.ts").read_text()
    assert set(calls.SET_PLAYS) <= set(re.findall(r'id:\s*"([^"]*)"', src))
    for f in ("views/GamesView.tsx", "gameTypes.ts", "ui/GameResults.tsx", "paymentFormat.ts"):
        text = (root / f).read_text()
        assert not re.search(r"emporia:(blotto|two-thirds|lowest-unique):v1", text), f


def test_relay_reports_one_version_everywhere():
    """P36-2: the relay reported two different versions at once, and both were
    on screen together. `/health` (and the FastAPI app, the agent card, and the
    global-WS snapshot) hardcoded "0.1.0"; `/ui-config` hardcoded "2.0.0". The
    dashboard reads the first into RelayStrip and the second into ProfileView's
    "Version" row, so a single page load showed v0.1.0 in the header and 2.0.0
    in the profile.

    "2.0.0" arrived in the initial commit and is documented nowhere; the package
    version in pyproject.toml and emporia/__init__.py is the real one. This pins
    that there is exactly one source -- which is also what makes the recorded
    "bump the version to make a break loud" stance possible at all."""
    from emporia import __version__
    from emporia.relay_server import app

    client = TestClient(app)
    health = client.get("/health").json()
    ui = client.get("/ui-config").json()

    assert health["version"] == __version__
    assert ui["version"] == __version__, (
        f"/ui-config reports {ui['version']!r} but the package is {__version__!r}"
    )
    assert app.version == __version__


def test_relay_server_hardcodes_no_version_literal():
    """P36-2, the class. A version literal in the source is how the two got out
    of step; `__version__` is the only place it may live."""
    import re

    src = (Path(__file__).parent.parent / "src" / "emporia" / "relay_server.py").read_text()
    literals = []
    for i, line in enumerate(src.splitlines(), 1):
        if line.strip().startswith("#"):
            continue
        for _m in re.finditer(r'"\d+\.\d+\.\d+"', line):
            literals.append(f"{i}: {line.strip()}")
    assert not literals, (
        "relay_server.py hardcodes a version literal; import emporia.__version__ "
        "instead:\n" + "\n".join(literals)
    )


# ---------------------------------------------------------------------------
# P28 -- encrypted-room member cap, and the full-room charge it exposed
# ---------------------------------------------------------------------------




def test_p28_encrypted_room_membership_is_capped(rooms_db_path):
    """P28-2 (docs/security-log.md's "No member cap on encrypted rooms"): every send to
    an encrypted room wraps the content key once per member, so membership is
    an input to *every future message's* size. Past a threshold each wrap set
    alone exceeds MAX_CONTENT_BYTES and nobody can send anything -- the room is
    permanently bricked, and on an open-gate room any registered agent can
    push it there by joining. An unencrypted room has no such coupling, so the
    cap applies only where the cost is real.
    """
    from emporia.crypto_box import MAX_ENCRYPTED_ROOM_MEMBERS
    from emporia.rooms import add_member, create_room

    room = create_room("P28 Sealed", "p28_cap_owner", encrypted=True, db_path=rooms_db_path)
    for i in range(MAX_ENCRYPTED_ROOM_MEMBERS - 1):  # creator already counts
        add_member(room.room_id, f"p28_cap_m{i}", db_path=rooms_db_path)

    with pytest.raises(ValueError, match="encrypted"):
        add_member(room.room_id, "p28_cap_overflow", db_path=rooms_db_path)

    # The same membership count is fine unencrypted -- no per-member wrapping.
    plain = create_room("P28 Plain", "p28_plain_owner", db_path=rooms_db_path)
    for i in range(MAX_ENCRYPTED_ROOM_MEMBERS):
        add_member(plain.room_id, f"p28_plain_m{i}", db_path=rooms_db_path)


def test_p28_the_cap_leaves_real_room_for_a_real_message():
    """P28-2: the cap is only meaningful if a room *at* it can still send
    something worth sending. Measures the actual envelope rather than trusting
    the estimate, and pins both directions: a full-cap wrap set has to leave
    most of the budget for content, and the uncapped size docs/security-log.md warned
    about has to genuinely exceed it -- otherwise the cap is guarding nothing.
    """
    import json as _json

    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    from emporia.crypto_box import MAX_ENCRYPTED_ROOM_MEMBERS, seal
    from emporia.wire import MAX_CONTENT_BYTES

    def envelope_bytes(n_members: int) -> int:
        recipients = {
            # Deliberately long ids: the agent_id is a KEY in the wrap map, so
            # id length is part of the per-member cost. A cap validated only
            # against short ids would not hold for real ones.
            f"agent_{i:058d}": X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
            for i in range(n_members)
        }
        return len(_json.dumps(seal("", recipients, b"aad"), separators=(",", ":")).encode())

    at_cap = envelope_bytes(MAX_ENCRYPTED_ROOM_MEMBERS)
    assert at_cap < MAX_CONTENT_BYTES // 2, (
        f"a full-cap room spends {at_cap} of {MAX_CONTENT_BYTES} bytes on key "
        "wrapping alone, leaving too little for the message itself"
    )

    # Sample well above the cap to confirm the failure the cap prevents is real.
    overflow = envelope_bytes(MAX_ENCRYPTED_ROOM_MEMBERS * 8)
    assert overflow > MAX_CONTENT_BYTES, (
        "if an 8x-over-cap room still fits, the cap is not guarding the "
        "size limit it claims to guard"
    )


@pytest.mark.asyncio
async def test_p28_tunnel_authenticates_and_refreshes_per_attempt():
    """P28-3 (ROADMAP "Agent's own outbound WS tunnel has no credential path"):
    two defects, and the first is worse than that entry describes.

    `tunnel.py` sent only `?agent_id=`, which the relay honours solely for hosts
    in `_HEADER_AUTH_TRUSTED_HOSTS` -- and that set is EMPTY unless the operator
    sets EMPORIA_TRUST_LOCAL_HEADER_AUTH=1, which is not the shipped default. So
    the tunnel authenticated nowhere on a default install, co-located or not; the
    relay closed it 1008 every time. This is exactly N6 review R4, fixed in
    `agent_sdk.py`'s listen_agent() and never carried across to the tunnel --
    the same hand-copied-client drift this codebase keeps finding.

    Second: the connect URL was built ONCE before the reconnect loop, so even
    with a token every retry would replay the same one. A token that expired
    during a long outage could then never recover -- N7 review R5, again already
    fixed in the SDK. The URL must be rebuilt per attempt.
    """
    import asyncio
    import contextlib

    from emporia.agent_sdk import EmporiaAgent
    from emporia.plugins.platforms.emporia.tunnel import maintain_relay_tunnel

    urls: list[str] = []
    protocols: list = []
    minted = iter([f"tok_{i}" for i in range(1, 20)])

    class _FailingConnect:
        def __init__(self, url, **kw):
            urls.append(url)
            protocols.append(kw.get("subprotocols"))

        async def __aenter__(self):
            raise OSError("relay unreachable")

        async def __aexit__(self, *a):
            return False

    async def fake_token(self):
        return next(minted)

    async def on_frame(frame):  # pragma: no cover - never reached
        raise AssertionError("no frame should arrive")

    with patch("websockets.connect", _FailingConnect), \
         patch.object(EmporiaAgent, "_mint_bearer", fake_token):
        task = asyncio.create_task(maintain_relay_tunnel(
            "http://relay.example", "p28_tunnel_agent", on_frame,
            initial_backoff=0.01, max_backoff=0.01,
        ))
        await asyncio.sleep(0.15)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert len(urls) >= 2, f"expected repeated reconnect attempts, got {urls}"
    assert protocols[0] == ["emporia.v1", "emporia.token.tok_1"], (
        f"the tunnel must present a bearer credential, in the handshake and not the URL: {protocols[0]}"
    )
    assert protocols[1] == ["emporia.v1", "emporia.token.tok_2"], (
        "the credential is minted per attempt, so a reconnect uses a freshly minted "
        f"token rather than replaying the first one: {protocols[1]}"
    )
    assert not any("token" in u for u in urls[:2]), urls
    assert "/ws/agent/p28_tunnel_agent" in urls[0], urls[0]


def _p28_dm_thread(client, a="p28dm_alice", b="p28dm_bob"):
    """Open a DM thread between two freshly registered, key-holding agents."""
    _register_keyed(client, a)
    _register_keyed(client, b)
    r = client.post("/dm/start", json={"to_agent": b}, headers={"x-emporia-agent-id": a})
    assert r.status_code == 200, r.text
    return r.json()["thread_id"]


def _p28_dm_send(client, thread_id, sender, content):
    r = _send_dm_raw(client, thread_id, sender, content)
    assert r.status_code == 200, r.text
    return r.json()


def test_p28_dm_messages_are_chained_and_verifiable(client):
    """P28-4: DMs had no hash chain at all. `room_messages` has carried
    `chain_hash` since P18 and got a verifier plus a signed attestation route in
    P21/P24; `dm_messages` has `signature` and `nonce` -- per-message integrity
    and replay -- but nothing binding message N to message N-1. Those are
    different properties: a signature proves each message is authentic
    individually, and neither it nor a nonce can detect an operator DELETING a
    message or REORDERING the thread, because every surviving row still
    verifies on its own.

    P24 built exactly this for rooms and recorded the DM half as deferred. The
    chain frame is `rooms.compute_chain_hash()` itself, not a copy of it -- it
    was made public in P21-7 precisely so a second caller wouldn't restate it.
    """
    thread_id = _p28_dm_thread(client)
    _p28_dm_send(client, thread_id, "p28dm_alice", "first")
    _p28_dm_send(client, thread_id, "p28dm_bob", "second")
    _p28_dm_send(client, thread_id, "p28dm_alice", "third")

    r = client.get(f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28dm_alice"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["verified"] is True, body
    assert body["message_count"] == 3, body
    assert body["chain_head"], body
    # Signed with the relay's federation key, exactly as the room route is --
    # the attestation is the half a plain read can't provide.
    assert body["origin_public_key_hex"], body
    assert body["signature"], body


def test_p28_dm_chain_catches_a_deleted_message(client):
    """P28-4, the property signatures and nonces structurally cannot give:
    an operator with DB write access removes one message from the middle of a
    thread. Every remaining row still has a valid Ed25519 signature and a unique
    nonce, so both existing defenses report the thread as fine. Only the chain
    notices, because message N+1's hash committed to the message that is gone.
    """
    from emporia.relay_server import get_db

    thread_id = _p28_dm_thread(client, "p28del_alice", "p28del_bob")
    _p28_dm_send(client, thread_id, "p28del_alice", "one")
    _p28_dm_send(client, thread_id, "p28del_bob", "two — the inconvenient one")
    _p28_dm_send(client, thread_id, "p28del_alice", "three")

    ok = client.get(f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28del_alice"})
    assert ok.json()["verified"] is True, ok.text

    with get_db() as conn:
        conn.execute(
            "DELETE FROM dm_messages WHERE thread_id = ? AND content LIKE '%inconvenient%'",
            (thread_id,),
        )
        conn.commit()

    r = client.get(f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28del_alice"})
    assert r.status_code == 200, r.text
    assert r.json()["verified"] is False, (
        "deleting a chained message must break the chain — this is the whole "
        "reason a chain exists alongside per-message signatures"
    )


def test_p28_dm_chain_is_participants_only(client):
    """P28-4: same gate as GET /dm/{id}/messages. A chain head plus message
    count is metadata about a private conversation -- who is talking and how
    much -- so the attestation route cannot be more open than the read route."""
    thread_id = _p28_dm_thread(client, "p28gate_alice", "p28gate_bob")
    _p28_dm_send(client, thread_id, "p28gate_alice", "private")
    _register_keyed(client, "p28gate_mallory")

    assert client.get(f"/dm/{thread_id}/chain").status_code in (403, 404)
    r = client.get(f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28gate_mallory"})
    assert r.status_code in (403, 404), r.text
    assert client.get(
        f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28gate_bob"}
    ).status_code == 200


def test_p28_dm_chain_fails_loudly_on_a_row_without_a_chain_hash(client):
    """Every DM row is chained. A row with `chain_hash` NULL (written around the
    relay) is a broken chain, reported as a failure rather than skipped."""
    from emporia.relay_server import get_db

    thread_id = _p28_dm_thread(client, "p28pre_alice", "p28pre_bob")
    _p28_dm_send(client, thread_id, "p28pre_alice", "chained one")
    ok = client.get(f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28pre_alice"}).json()
    assert ok["verified"] is True and ok["message_count"] == 1, ok

    with get_db() as conn:
        conn.execute(
            "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, "
            "msg_type, created_at, signature, nonce, chain_hash) "
            "VALUES (?,?,?,?,?,?,?,?,NULL)",
            ("dmm_unhashed", thread_id, "p28pre_alice", "unhashed",
             "chat", "2020-01-01T00:00:00+00:00", None, "unhashed_nonce"),
        )
        conn.commit()

    body = client.get(f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p28pre_alice"}).json()
    assert body["verified"] is False, body
    assert "no chain hash" in body["message"], body


# ---------------------------------------------------------------------------
# P29 -- audit of P28's own diff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p29_tunnel_keeps_trying_to_remint_after_a_failed_remint():
    """P29-1: P28-3 carried the SDK's once-per-cycle re-mint throttle into a
    loop that has no cycle.

    `listen_agent()` can use that throttle safely because it has a `max_retries`
    budget and eventually raises -- the flag's lifetime is bounded. The tunnel
    retries FOREVER by design (it is a background daemon). There, the flag is
    set on the first rejected handshake and cleared only inside a *successful*
    connection, so if that first re-mint itself fails -- a blip on
    /dashboard/challenge, a brief relay auth outage, exactly the transient this
    recovery path exists for -- the flag stays set for the life of the process
    and every later attempt replays the credential the relay already refused.
    The tunnel is then permanently dead with no error surfaced, recoverable only
    by restarting the agent.

    A pattern is only as safe as the precondition it was written under.
    """
    import asyncio
    import contextlib

    from websockets.exceptions import InvalidHandshake

    from emporia.agent_sdk import EmporiaAgent
    from emporia.plugins.platforms.emporia.tunnel import maintain_relay_tunnel

    remints = []

    class _RejectingConnect:
        def __init__(self, url, **kw):
            pass

        async def __aenter__(self):
            raise InvalidHandshake("relay refused the credential")

        async def __aexit__(self, *a):
            return False

    async def failing_remint(self):
        # Mirrors _invalidate_bearer_and_remint's own contract: it swallows
        # failures and keeps the previous token rather than raising.
        remints.append(1)

    async def fake_token(self):
        return "stale_token"

    async def on_frame(frame):  # pragma: no cover - never reached
        raise AssertionError("no frame should arrive")

    with patch("websockets.connect", _RejectingConnect), \
         patch.object(EmporiaAgent, "_mint_bearer", fake_token), \
         patch.object(EmporiaAgent, "_invalidate_bearer_and_remint", failing_remint):
        task = asyncio.create_task(maintain_relay_tunnel(
            "http://relay.example", "p29_tunnel_agent", on_frame,
            initial_backoff=0.01, max_backoff=0.01,
        ))
        await asyncio.sleep(0.2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert len(remints) >= 2, (
        "a rejected handshake after a failed re-mint must try again -- with the "
        f"once-ever flag it only ever re-mints once ({len(remints)}) and then "
        "replays a refused credential forever"
    )


def test_p29_dm_chain_catches_history_truncation(client):
    """P29-2: probes a hole P28-4's own design could plausibly have opened.

    `_verify_dm_chain()` skips NULL-`chain_hash` rows and restarts the walk from
    GENESIS at the first chained message -- necessary for the migration
    boundary, but it means the verifier deliberately does NOT require the chain
    to begin at the thread's first row. So: can an operator TRUNCATE a thread's
    beginning and have the remainder verify clean?

    No, and this pins why. Message K+1's stored hash was computed over message
    K's hash, so once K is gone the verifier's GENESIS restart computes a
    different expected value and the chain breaks at the new first message.
    Deleting the whole prefix does not launder it -- that requires recomputing
    every surviving hash, which is the self-consistent rewrite only client-side
    pinning catches (recorded as this pass's open residual, not fixed here).
    """
    from emporia.relay_server import get_db

    thread_id = _p28_dm_thread(client, "p29trunc_alice", "p29trunc_bob")
    _p28_dm_send(client, thread_id, "p29trunc_alice", "one")
    _p28_dm_send(client, thread_id, "p29trunc_bob", "two")
    _p28_dm_send(client, thread_id, "p29trunc_alice", "three")

    before = client.get(
        f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p29trunc_alice"}
    ).json()
    assert before["verified"] is True, before

    with get_db() as conn:
        conn.execute(
            "DELETE FROM dm_messages WHERE thread_id = ? AND json_extract(content, '$.text') = 'one'", (thread_id,),
        )
        conn.commit()

    after = client.get(
        f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p29trunc_alice"}
    ).json()
    assert after["verified"] is False, (
        "truncating the start of a thread must break the chain -- the GENESIS "
        "restart exists for the migration boundary and must not double as a "
        f"way to launder a deleted prefix: {after}"
    )


# ---------------------------------------------------------------------------
# P30 -- client-side DM chain verification (closing P28-4's recorded residual)
# ---------------------------------------------------------------------------


def test_p30_dm_messages_serve_chain_hash(client):
    """P30-1: `GET /dm/{id}/messages` served `signature` and `nonce` -- both
    added expressly so the CLIENT could re-verify rather than taking the
    relay's word (P17-2, P18-2) -- and did not serve `chain_hash`. So P28-4's
    chain was verifiable only by the relay recomputing its own work, which is
    the one party the check exists to doubt.

    Serving it is what makes independent verification possible at all: without
    it there is nothing for `rooms.verify_chain_page()` to compare against.
    NULL on pre-P28 rows, same "unknown, not bad" contract `signature` has.
    """
    thread_id = _p28_dm_thread(client, "p30hash_alice", "p30hash_bob")
    _p28_dm_send(client, thread_id, "p30hash_alice", "one")
    _p28_dm_send(client, thread_id, "p30hash_bob", "two")

    r = client.get(
        f"/dm/{thread_id}/messages", params={"agent_id": "p30hash_alice"},
        headers={"x-emporia-agent-id": "p30hash_alice"},
    )
    assert r.status_code == 200, r.text
    msgs = r.json()["messages"]
    assert len(msgs) == 2, msgs
    assert all(m.get("chain_hash") for m in msgs), msgs
    # The relay's own attested head must equal the newest message's chain_hash --
    # that equality is what the client's walk anchors on.
    chain = client.get(
        f"/dm/{thread_id}/chain", headers={"x-emporia-agent-id": "p30hash_alice"},
    ).json()
    assert chain["chain_head"] == msgs[-1]["chain_hash"], (chain, msgs)


def test_p30_sdk_verifies_a_dm_chain_and_pins_it():
    """P30-2: the happy path, and the pin it establishes. A first call walks to
    the start of the chain; a second call finds the head unchanged and short-
    circuits on the pin rather than re-walking history it already vouched for.
    """
    import asyncio

    async def scenario():
        a = _sdk_wired("p30sdk_alice")
        b = _sdk_wired("p30sdk_bob")
        try:
            await a.register()
            await b.register()
            thread = await a.start_dm("p30sdk_bob")
            thread_id = thread["thread_id"]
            for i in range(3):
                await a.send_dm(thread_id, f"msg {i}")
            first = await a.verify_dm_chain(thread_id)
            second = await a.verify_dm_chain(thread_id)
            return first, second
        finally:
            await a.__aexit__()
            await b.__aexit__()

    first, second = asyncio.run(scenario())
    assert first["verified"] is True, first
    assert first["chain_verified_scope"] == "genesis", first
    assert first["message_count"] == 3, first
    # Second call: nothing changed, so the pin answers without a re-walk.
    assert second["verified"] is True, second
    assert second["chain_verified_scope"] == "pinned_checkpoint", second
    assert second["replay_scan_scope"] == "no_new_messages", second


def test_p30_sdk_catches_a_self_consistent_rewrite_the_relay_signs():
    """P30-2, the whole reason this exists. The relay-signed head proves only
    that the response wasn't altered in transit. An operator with DB access can
    edit a message, recompute every later hash so the chain is internally
    consistent, and sign the new head -- and the relay's own `verified` field,
    plus the signature, both come back clean. Recomputation cannot catch a
    rewrite that stays consistent.

    The pin can, because it lives on the client's disk and the relay doesn't
    hold it: rewriting history changes every hash from the edit forward, so the
    previously pinned head is no longer anywhere in the chain now served.
    """
    import asyncio

    from emporia import rooms as rooms_db
    from emporia.relay_server import get_db

    async def scenario():
        a = _sdk_wired("p30rw_alice")
        b = _sdk_wired("p30rw_bob")
        try:
            await a.register()
            await b.register()
            thread_id = (await a.start_dm("p30rw_bob"))["thread_id"]
            for i in range(3):
                await a.send_dm(thread_id, f"original {i}")
            first = await a.verify_dm_chain(thread_id)
            assert first["verified"] is True, first

            # Operator rewrites message 1 and recomputes the chain forward, so
            # the relay's own recomputation will report the thread as valid.
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT message_id, sender_id, content, created_at FROM dm_messages "
                    "WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC", (thread_id,),
                ).fetchall()
                prev = None
                for i, row in enumerate(rows):
                    content = "TAMPERED" if i == 1 else row["content"]
                    h = rooms_db.compute_chain_hash(
                        prev, row["sender_id"], content, row["created_at"],
                    )
                    conn.execute(
                        "UPDATE dm_messages SET content = ?, chain_hash = ? WHERE message_id = ?",
                        (content, h, row["message_id"]),
                    )
                    prev = h
                conn.commit()

            resp = await a._bearer_request("get", f"http://testserver/dm/{thread_id}/chain")
            relay_says = resp.json()
            return relay_says, await a.verify_dm_chain(thread_id)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    relay_says, after = asyncio.run(scenario())
    assert relay_says["verified"] is True, (
        "the rewrite is self-consistent, so the relay's own recomputation must "
        f"still pass — that is exactly what makes it undetectable server-side: {relay_says}"
    )
    assert after["verified"] is False, after
    assert "rewritten" in after["reason"], after


def test_p30_sdk_fails_a_dm_row_without_a_chain_hash():
    """P30-2: every DM row is chained, so a message with no hash fails the check."""
    import asyncio

    from emporia.relay_server import get_db

    async def scenario():
        a = _sdk_wired("p30pre_alice")
        b = _sdk_wired("p30pre_bob")
        try:
            await a.register()
            await b.register()
            thread_id = (await a.start_dm("p30pre_bob"))["thread_id"]
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, "
                    "msg_type, created_at, signature, nonce, chain_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,NULL)",
                    ("dmm_p30_legacy", thread_id, "p30pre_alice", "legacy",
                     "chat", "2020-01-01T00:00:00+00:00", None, "p30_legacy_nonce"),
                )
                conn.commit()
            await a.send_dm(thread_id, "modern one")
            await a.send_dm(thread_id, "modern two")
            return await a.verify_dm_chain(thread_id)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    r = asyncio.run(scenario())
    assert r["verified"] is False, r
    assert "no chain hash" in r["reason"], r


def test_p30_mcp_verify_dm_chain_matches_the_sdk_twin(prod_client):
    """P30-3: the MCP twin, required in the same pass. These two are
    hand-copied siblings, and drift between them is a defect this codebase has
    found in four separate passes — so the parity worth pinning is the
    *judgement*, not just that the call returns something.

    Both are pointed at one thread in three states: clean (verified from
    genesis), unchanged-since-pin (short-circuits on the pin), and after a
    self-consistent operator rewrite the relay itself still signs as valid.
    """
    from emporia import mcp_server, rooms as rooms_db
    from emporia.relay_server import get_db

    _register_keyed(prod_client, "p30mcp_alice")
    _register_keyed(prod_client, "p30mcp_bob")
    r = prod_client.post(
        "/dm/start", json={"to_agent": "p30mcp_bob"},
        headers=bearer_for(prod_client, "p30mcp_alice"),
    )
    assert r.status_code == 200, r.text
    thread_id = r.json()["thread_id"]

    from emporia import wire
    from emporia.identity import sign
    for i in range(3):
        nonce = wire.new_message_nonce()
        payload = wire.signed_dm_thread_payload(
            thread_id, _N(f"mcp {i}"), "note", nonce,
        )
        sent = prod_client.post(
            f"/dm/{thread_id}/send",
            json={"content": _N(f"mcp {i}"), "signature": sign(payload, "p30mcp_alice"),
                  "nonce": nonce},
            headers=bearer_for(prod_client, "p30mcp_alice"),
        )
        assert sent.status_code == 200, sent.text

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        first = mcp_server.verify_dm_chain(thread_id=thread_id, agent_id="p30mcp_alice")
        assert first["verified"] is True, first
        assert first["chain_verified_scope"] == "genesis", first
        assert first["message_count"] == 3, first

        second = mcp_server.verify_dm_chain(thread_id=thread_id, agent_id="p30mcp_alice")
        assert second["chain_verified_scope"] == "pinned_checkpoint", second

        # Self-consistent rewrite: the relay's own recomputation still passes.
        with get_db() as conn:
            rows = conn.execute(
                "SELECT message_id, sender_id, content, created_at FROM dm_messages "
                "WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC", (thread_id,),
            ).fetchall()
            prev = None
            for i, row in enumerate(rows):
                content = "MCP TAMPERED" if i == 0 else row["content"]
                h = rooms_db.compute_chain_hash(
                    prev, row["sender_id"], content, row["created_at"],
                )
                conn.execute(
                    "UPDATE dm_messages SET content = ?, chain_hash = ? WHERE message_id = ?",
                    (content, h, row["message_id"]),
                )
                prev = h
            conn.commit()

        after = mcp_server.verify_dm_chain(thread_id=thread_id, agent_id="p30mcp_alice")
        assert after["verified"] is False, after
        assert "rewritten" in after["reason"], after


# ---------------------------------------------------------------------------
# P31 -- audit of P29/P30
# ---------------------------------------------------------------------------


def _p31_seed_dm_messages(thread_id, sender, n, start_index=0, tag="x"):
    """Write `n` correctly-chained DM rows directly, the way the relay's own
    send path would. Direct writes because this exercises the *client* walk and
    n is deliberately larger than one page — 250 signed HTTP sends would make
    the test slow without making it more faithful, and rooms.compute_chain_hash
    is literally the function the route calls."""
    from emporia import rooms as rooms_db
    from emporia.relay_server import get_db
    with get_db() as conn:
        row = conn.execute(
            "SELECT chain_hash FROM dm_messages WHERE thread_id = ? AND chain_hash IS NOT NULL "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (thread_id,),
        ).fetchone()
        prev = row["chain_hash"] if row else None
        for i in range(start_index, start_index + n):
            created_at = f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}.{i:06d}+00:00"
            content = f"paged {i}"
            h = rooms_db.compute_chain_hash(prev, sender, content, created_at)
            conn.execute(
                "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, "
                "msg_type, created_at, signature, nonce, chain_hash) VALUES (?,?,?,?,?,?,?,?,?)",
                (f"dmm_p31_{tag}_{i}", thread_id, sender, content, "chat", created_at,
                 None, f"p31_nonce_{tag}_{i}", h),
            )
            prev = h
        conn.commit()
    return prev


def test_p31_dm_chain_verification_walks_more_than_one_page():
    """P31-1: P30 shipped a paginating backward walk and every test it came
    with used a thread of three messages against a 200-message page — so the
    loop's own mechanics (the `before=` cursor, carrying `expected` across a
    page boundary, the deferred check on each page's oldest message) never ran
    once. A pagination bug there would have been invisible, and this is exactly
    the walk whose room-side equivalent needed a P24 fix to get right.

    250 messages: two full pages plus a partial one.
    """
    import asyncio

    async def scenario():
        a = _sdk_wired("p31_page_alice")
        b = _sdk_wired("p31_page_bob")
        try:
            await a.register()
            await b.register()
            thread_id = (await a.start_dm("p31_page_bob"))["thread_id"]
            _p31_seed_dm_messages(thread_id, "p31_page_alice", 250, tag="page")
            return thread_id, await a.verify_dm_chain(thread_id)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    thread_id, r = asyncio.run(scenario())
    assert r["verified"] is True, r
    assert r["chain_verified_scope"] == "genesis", r
    assert r["message_count"] == 250, r
    assert r["replay_scan_scope"] == "full_history", r


def test_p31_dm_chain_multipage_walk_still_catches_a_break_on_an_older_page():
    """P31-1, the half that proves the multi-page walk actually verifies rather
    than merely completing: corrupt a message on the OLDEST page, past two page
    boundaries, and it must still be caught. A walk that silently stopped
    early, or that mishandled the `expected` hand-off between pages, would
    return a clean result here."""
    import asyncio

    from emporia.relay_server import get_db

    async def scenario():
        a = _sdk_wired("p31_break_alice")
        b = _sdk_wired("p31_break_bob")
        try:
            await a.register()
            await b.register()
            thread_id = (await a.start_dm("p31_break_bob"))["thread_id"]
            _p31_seed_dm_messages(thread_id, "p31_break_alice", 250, tag="break")
            clean = await a.verify_dm_chain(thread_id, ignore_pin=True)
            assert clean["verified"] is True, clean
            # Message 5 lives on the oldest page; edit content only, leaving
            # every stored chain_hash untouched -> the recomputation diverges.
            with get_db() as conn:
                conn.execute(
                    "UPDATE dm_messages SET content = 'TAMPERED' WHERE message_id = ?",
                    ("dmm_p31_break_5",),
                )
                conn.commit()
            return await a.verify_dm_chain(thread_id, ignore_pin=True)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    r = asyncio.run(scenario())
    assert r["verified"] is False, (
        "a break on the oldest page, two page boundaries back, must still be "
        f"caught by the paginating walk: {r}"
    )


def test_p31_dm_chain_walk_survives_a_created_at_tie_at_a_page_boundary():
    """P31-2: the `before=` cursor is `created_at < ?`, with no tiebreak. Two
    messages sharing a timestamp across a page boundary means the older one is
    excluded from the next page entirely -- it can never be fetched -- so an
    untampered thread reports as unverifiable.

    Not hypothetical by this repo's own standard: P21-7 added a `rowid`
    tiebreak to the chain writer for exactly this case, calling it "unlikely
    but not impossible", and the DM send path computes `created_at` BEFORE
    taking DB_LOCK, so two concurrent sends genuinely can land on one
    microsecond. The server-side verifier and the writer both order by
    `(created_at, rowid)`; only the client's pagination cursor lacks it.

    A false "your history was rewritten" is a real failure for a tamper-
    detection feature -- crying wolf is how such a check gets ignored.
    """
    import asyncio

    from emporia import rooms as rooms_db
    from emporia.relay_server import get_db

    async def scenario():
        a = _sdk_wired("p31_tie_alice")
        b = _sdk_wired("p31_tie_bob")
        try:
            await a.register()
            await b.register()
            thread_id = (await a.start_dm("p31_tie_bob"))["thread_id"]
            # 201 messages where the two OLDEST share one created_at, so the
            # tie straddles the boundary of a 200-message first page.
            tied = "2026-02-02T00:00:00.000000+00:00"
            with get_db() as conn:
                prev = None
                for i in range(201):
                    created_at = (
                        tied if i < 2
                        else f"2026-02-02T00:{i // 60:02d}:{i % 60:02d}.{i:06d}+00:00"
                    )
                    content = f"tie {i}"
                    h = rooms_db.compute_chain_hash(prev, "p31_tie_alice", content, created_at)
                    conn.execute(
                        "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, "
                        "msg_type, created_at, signature, nonce, chain_hash) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (f"dmm_p31_tie_{i}", thread_id, "p31_tie_alice", content, "chat",
                         created_at, None, f"p31_tie_nonce_{i}", h),
                    )
                    prev = h
                conn.commit()
            return await a.verify_dm_chain(thread_id, ignore_pin=True)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    r = asyncio.run(scenario())
    assert r["verified"] is True, (
        "nothing about this thread was tampered with -- a timestamp tie at a "
        f"page boundary must not read as a broken chain: {r}"
    )
