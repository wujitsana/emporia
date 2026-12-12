"""Emporia tests, part 17: chain walks x402 env. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import base64
import json
import os
import re
from unittest.mock import patch
from conftest import TEST_DB as _test_db
from tests.emporia_helpers import (
    _DOC_ROOT,
    _enc_pair,
    _seal_for,
    _P45_PAY_TO,
    _P45_USDC_84532,
    _normalize_route,
    _register,
    _register_keyed,
    _registered_rest_routes,
    _sdk_wired,
)
from emporia import relay_state


def test_p31_room_chain_walk_survives_a_created_at_tie_at_a_page_boundary():
    """P31-3: the same defect P31-2 proved for DMs, in the ROOM verifier that
    has been shipped since P24 -- across the SDK, the MCP twin, and the
    dashboard's integrityCheck.ts. `rooms.get_messages()` paginates on
    `created_at < ?` with no tiebreak, and `verify_room_chain()` walks with
    `before = oldest.created_at`, so a timestamp tie straddling a page boundary
    makes the older message unfetchable and an untampered room unverifiable.

    Fixed here rather than recorded: the mechanism is proven, not suspected,
    and leaving a known false-alarm in a shipped tamper-detection feature is
    how such a check earns a reputation for crying wolf and stops being run.
    """
    import asyncio
    import sqlite3

    from emporia import rooms as rooms_db
    from emporia.relay_server import DATABASE_PATH

    async def scenario():
        a = _sdk_wired("p31_roomtie_a")
        try:
            await a.register()
            room = await a.create_room("p31 room tie", room_type="public")
            room_id = room["room_id"]
            tied = "2026-03-03T00:00:00.000000+00:00"
            conn = sqlite3.connect(DATABASE_PATH)
            conn.row_factory = sqlite3.Row
            prev = None
            for i in range(201):
                created_at = (
                    tied if i < 2
                    else f"2026-03-03T00:{i // 60:02d}:{i % 60:02d}.{i:06d}+00:00"
                )
                content = f"roomtie {i}"
                h = rooms_db.compute_chain_hash(prev, "p31_roomtie_a", content, created_at)
                conn.execute(
                    "INSERT INTO room_messages (message_id, room_id, sender_id, msg_type, "
                    "content, parent_message_id, chain_hash, signature, nonce, "
                    "metadata_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (f"rmsg_p31rt_{i}", room_id, "p31_roomtie_a", "chat", content,
                     None, h, None, f"p31rt_nonce_{i}", "{}", created_at),
                )
                prev = h
            conn.commit()
            conn.close()
            return await a.verify_room_chain(room_id, ignore_pin=True)
        finally:
            await a.__aexit__()

    r = asyncio.run(scenario())
    assert r["verified"] is True, (
        "nothing in this room was tampered with -- a timestamp tie at a page "
        f"boundary must not read as a broken chain: {r}"
    )


#: Docs that must name every MCP tool. The agent's skill no longer lists them: the tool descriptions carry
#: that, and `emporia.features` (tests/test_lean_tools.py) assigns each tool to a feature and its reference.
_TOOL_INVENTORY_DOCS = (
    "docs/mcp-tools.md",
)


#: Every place a doc states how many MCP tools there are. Kept as one regex
#: rather than a per-file literal so a new phrasing is caught too.
_TOOL_COUNT_RE = re.compile(
    r"(\d+)\s*(?:FastMCP\s+)?(?:MCP\s+)?tools?\b"      # "44 tools", "42 FastMCP tools"
    r"|MCP [Tt]ools?\s*(?:\(|—\s*)(\d+)"                # "MCP tools (44)", "MCP Tools — 44"
    r"|#mcp-tools-(\d+)"                                 # the README TOC anchor
)


_COUNTED_DOCS = (
    "README.md",
    "docs/mcp-tools.md",
    "ARCHITECTURE.md",
    "hermes_plugin/emporia/skills/emporia/SKILL.md",
    "skills/dev/emporia-dev/SKILL.md",
)


def _registered_mcp_tools() -> set[str]:
    """Registration, not definition -- @mcp.tool() returns the function
    unchanged, so a name can be importable and invisible to every agent."""
    import asyncio

    from emporia import mcp_server

    return {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}


def _tool_inventory_section(text: str) -> str:
    """The doc's MCP-tool inventory: its `## ... MCP tools` heading through the
    next level-2 heading.

    Scoped deliberately. The first version of this pin searched the whole file,
    and deleting a tool's table row still passed because a prose paragraph
    elsewhere happened to mention the name -- a weaker guarantee than the one
    this test is for, and it looked identical from the green result."""
    lines = text.splitlines()
    start = next(
        i for i, ln in enumerate(lines)
        if re.match(r"^##+ .*MCP [Tt]ools?\b", ln)
    )
    end = next(
        (i for i, ln in enumerate(lines[start + 1:], start + 1) if ln.startswith("## ")),
        len(lines),
    )
    return "\n".join(lines[start:end])


def test_docs_name_every_mcp_tool():
    """P43-1: a tool absent from the skill is a tool no agent will ever call.

    `hermes_plugin/emporia/skills/emporia/SKILL.md` is the file a Hermes agent loads to learn what it
    can do. Seven tools -- including both chain verifiers, the feature this repo
    spent P21/P24/P30 building -- were shipped and listed in no doc at all."""
    tools = _registered_mcp_tools()
    missing: dict[str, list[str]] = {}
    for doc in _TOOL_INVENTORY_DOCS:
        section = _tool_inventory_section((_DOC_ROOT / doc).read_text())
        absent = sorted(t for t in tools if f"`{t}`" not in section)
        if absent:
            missing[doc] = absent
    assert not missing, (
        "MCP tools registered but absent from a doc's tool inventory -- an "
        f"agent reading the skill cannot discover these: {missing}"
    )


def test_docs_state_the_real_mcp_tool_count():
    """P43-1: four docs said 44, one of them said 42 two sections later, and
    the server registered 51. A count is the cheapest possible drift detector
    and nothing was checking it."""
    expected = len(_registered_mcp_tools())
    wrong: list[str] = []
    for doc in _COUNTED_DOCS:
        for i, line in enumerate((_DOC_ROOT / doc).read_text().splitlines(), 1):
            for match in _TOOL_COUNT_RE.finditer(line):
                stated = next(g for g in match.groups() if g is not None)
                if int(stated) != expected:
                    wrong.append(f"{doc}:{i} says {stated}")
    assert not wrong, (
        f"the relay registers {expected} MCP tools; these say otherwise: {wrong}"
    )


def test_the_contributor_skill_names_no_route_the_relay_does_not_serve():
    """The contributor skill carries no route list (the routers and `/openapi.json` are the list), but a
    route line it does write must be a served one: an instruction to call something that 404s is worse
    than none."""
    route_line = re.compile(r"^\s*(GET|POST|PUT|PATCH|DELETE)\s+(/\S*)", re.M)
    live = _registered_rest_routes()
    named = {
        (method, _normalize_route(path))
        for doc in sorted((_DOC_ROOT / "skills/dev/emporia-dev").rglob("*.md"))
        for method, path in route_line.findall(doc.read_text())
    }
    assert not (named - live), f"the contributor skill tells developers to call routes the relay does not serve: {sorted(named - live)}"


def test_the_agora_invite_route_the_docs_denied_the_existence_of_works(client):
    """The dev skill stated, flatly, "There is no invite-only flow for Agoras."
    `POST /agoras/topics/{slug}/invite` has existed the whole time and gates on
    `gate_type in ("invite", "paid_invite")`. Documenting the route is not
    enough on its own -- a prose claim and a route list can disagree with each
    other as easily as either can disagree with the router -- so this drives
    the flow the corrected paragraph now describes.
    """
    owner, guest = "p49_invite_owner", "p49_invite_guest"
    _register(client, owner)
    _register(client, guest)

    r = client.post("/agoras/topics", json={
        "name": "P49 Invite Topic", "description": "d", "visibility": "private",
        "gate_type": "invite", "creator_id": owner,
    }, headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    slug = r.json()["slug"]

    invited = client.post(f"/agoras/topics/{slug}/invite", json={"invitee_id": guest},
        headers={"x-emporia-agent-id": owner})
    assert invited.status_code == 200, (
        f"the invite flow the docs denied existed must work: {invited.text}"
    )
    joined = client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": guest},
        headers={"x-emporia-agent-id": guest})
    assert joined.status_code == 200, joined.text


# ============================================================================
# P44: the relay's own chain verifiers walked every message, every call, on the
# event loop. GET /rooms/{id}/chain is unauthenticated for a public room, and
# recomputing a 20,000-message chain took 70ms of pure CPU inside an `async
# def` — measured as driving concurrent /health p50 from 2.9ms to 73.9ms.
# Three fixes, all in this pass because P8's lesson is that sibling routes
# drift apart when only one of them is repaired: bound the walk to a recent
# window, say so honestly in the response instead of implying genesis, and get
# the work off the loop.
# ============================================================================


def _seed_chain_room(db_path, n: int, creator: str = "agent_alice", name: str = "P44 Room"):
    """A room with `n` genuinely chained messages; returns (room_id, last message)."""
    from emporia.rooms import create_room, post_message
    room = create_room(name, creator, db_path=db_path)
    last = None
    for i in range(n):
        last = post_message(room.room_id, creator, f"msg {i}", db_path=db_path)
    return room.room_id, last


def test_verify_chain_bounds_its_walk_to_the_recent_window(rooms_db_path):
    """P44-1: the walk recomputed one SHA256 per message in the room on every
    call, with no cap — its own docstring called that "cheap even for a large
    room". At 20k messages it is 70ms, and the route serving it is open to any
    connection for a public room. A bounded call must hash the window and
    nothing more."""
    from emporia import rooms as rooms_mod

    room_id, last = _seed_chain_room(rooms_db_path, 30)

    real = rooms_mod.compute_chain_hash
    calls = 0

    def counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real(*args, **kwargs)

    with patch.object(rooms_mod, "compute_chain_hash", counting):
        result = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=10)

    assert result.ok is True, result.message
    assert calls == 10, f"walked {calls} messages for a limit of 10"
    assert result.verified_count == 10
    assert result.scope == "recent_window"
    # The attested facts stay exact — they are what a client pins, and neither
    # is derived from the walk.
    assert result.message_count == 30
    assert result.head == last.chain_hash


def test_verify_chain_full_walk_is_still_available_and_reaches_genesis(rooms_db_path):
    """The cap is the route's policy, not the library's: an offline audit that
    wants the whole history asks for it and gets a `genesis` scope."""
    from emporia import rooms as rooms_mod

    room_id, last = _seed_chain_room(rooms_db_path, 30)

    result = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=None)
    assert result.ok is True, result.message
    assert result.scope == "genesis"
    assert result.verified_count == 30
    assert result.message_count == 30
    assert result.head == last.chain_hash


def test_verify_chain_short_room_reports_genesis_not_a_window(rooms_db_path):
    """A room smaller than the cap really was verified from genesis and must
    say so — a cap that reported `recent_window` for everything would make the
    field useless for the one distinction it exists to draw."""
    from emporia import rooms as rooms_mod

    room_id, _ = _seed_chain_room(rooms_db_path, 4)
    result = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=1000)
    assert (result.ok, result.scope, result.verified_count) == (True, "genesis", 4)


def test_capped_verify_never_claims_history_it_did_not_read(rooms_db_path):
    """The honesty pin. Tampering with message 0 of a 30-message room is
    invisible to a 10-message window — which is fine, and exactly why the
    window must not be reported as `genesis`. A bare `verified: true` would
    overclaim precisely where the guarantee stops, the same reasoning P28-4
    applied to DM chains."""
    import sqlite3

    from emporia import rooms as rooms_mod

    room_id, _ = _seed_chain_room(rooms_db_path, 30)

    conn = sqlite3.connect(rooms_db_path)
    conn.execute(
        "UPDATE room_messages SET content = 'rewritten' WHERE room_id = ? "
        "AND created_at = (SELECT MIN(created_at) FROM room_messages WHERE room_id = ?)",
        (room_id, room_id),
    )
    conn.commit()
    conn.close()

    windowed = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=10)
    assert windowed.ok is True
    assert windowed.scope == "recent_window", (
        "a window that never read message 0 must not report genesis scope"
    )

    full = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=None)
    assert full.ok is False
    assert "mismatch at message 0" in full.message


def test_verify_chain_reports_an_absolute_message_index_on_mismatch(rooms_db_path):
    """A mismatch index meaning "offset into the window" would point at a
    different message depending on the cap. It is an index into the room."""
    import sqlite3

    from emporia import rooms as rooms_mod

    room_id, _ = _seed_chain_room(rooms_db_path, 30)

    conn = sqlite3.connect(rooms_db_path)
    conn.execute(
        "UPDATE room_messages SET content = 'rewritten' WHERE room_id = ? AND content = 'msg 25'",
        (room_id,),
    )
    conn.commit()
    conn.close()

    windowed = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=10)
    full = rooms_mod.verify_chain(room_id, db_path=rooms_db_path, limit=None)
    assert windowed.ok is False and full.ok is False
    assert "mismatch at message 25" in windowed.message
    assert "mismatch at message 25" in full.message


def test_room_chain_route_declares_its_verification_scope(client):
    """P44-2: the route caps its walk, so the response has to carry the scope —
    a client reading `verified: true` with no scope cannot tell a genesis check
    from a window."""
    from emporia import relay_server

    room_id, _ = _seed_chain_room(
        relay_state.DATABASE_PATH, 6, creator="p44_scope_alice", name="P44 Scope Room",
    )

    with patch.object(relay_server, "CHAIN_VERIFY_LIMIT", 2):
        data = client.get(f"/rooms/{room_id}/chain").json()
    assert data["verified"] is True, data
    assert data["chain_verified_scope"] == "recent_window"
    assert data["verified_message_count"] == 2
    assert data["message_count"] == 6, "the signed count stays the true total"

    with patch.object(relay_server, "CHAIN_VERIFY_LIMIT", 1000):
        wide = client.get(f"/rooms/{room_id}/chain").json()
    assert wide["chain_verified_scope"] == "genesis"
    assert wide["verified_message_count"] == 6
    assert wide["chain_head"] == data["chain_head"], "the head does not depend on the cap"
    assert wide["signature"] == data["signature"], (
        "the signed payload is unchanged by the cap — five separate verifiers "
        "reconstruct those bytes, and this pass must not make them six"
    )


def _p44_send_dm(client, thread_id: str, sender: str, content: str):
    from emporia import wire
    from emporia.identity import sign
    nonce = wire.new_message_nonce()
    sealed = _seal_for(thread_id, sender, [sender, sender.rsplit("_", 1)[0] + "_b"], content, "note", nonce)
    body = {
        "content": sealed, "msg_type": "sealed", "nonce": nonce,
        "signature": sign(wire.signed_dm_thread_payload(thread_id, sealed, "sealed", nonce), sender),
    }
    r = client.post(f"/dm/{thread_id}/send", json=body,
                    headers={"X-Emporia-Agent-Id": sender})
    assert r.status_code == 200, r.text


def test_dm_chain_route_declares_its_verification_scope(client):
    """The DM half, fixed in the same pass. P8's lesson: sibling routes that
    get repaired one at a time are how these two verifiers drifted apart in the
    first place."""
    from emporia import relay_server

    _enc_pair(client, "p44_dm_a", "p44_dm_b")
    r = client.post("/dm/start", json={"to_agent": "p44_dm_b"},
                    headers={"X-Emporia-Agent-Id": "p44_dm_a"})
    assert r.status_code == 200, r.text
    thread_id = r.json()["thread_id"]
    for i in range(6):
        _p44_send_dm(client, thread_id, "p44_dm_a", f"m{i}")

    hdr = {"X-Emporia-Agent-Id": "p44_dm_a"}
    with patch.object(relay_server, "CHAIN_VERIFY_LIMIT", 2):
        data = client.get(f"/dm/{thread_id}/chain", headers=hdr).json()
    assert data["verified"] is True, data
    assert data["chain_verified_scope"] == "recent_window"
    assert data["verified_message_count"] == 2
    assert data["message_count"] == 6

    with patch.object(relay_server, "CHAIN_VERIFY_LIMIT", 1000):
        wide = client.get(f"/dm/{thread_id}/chain", headers=hdr).json()
    assert wide["chain_verified_scope"] == "genesis"
    assert wide["verified_message_count"] == 6
    assert wide["signature"] == data["signature"]


def test_dm_chain_with_an_unhashed_row_fails_even_under_the_cap(client):
    """A row with no chain hash fails the DM verification at any cap."""
    import sqlite3

    from emporia import relay_server

    _enc_pair(client, "p44_dmu_a", "p44_dmu_b")
    thread_id = client.post("/dm/start", json={"to_agent": "p44_dmu_b"},
                            headers={"X-Emporia-Agent-Id": "p44_dmu_a"}).json()["thread_id"]
    for i in range(4):
        _p44_send_dm(client, thread_id, "p44_dmu_a", f"m{i}")

    conn = sqlite3.connect(_test_db)
    conn.execute(
        "UPDATE dm_messages SET chain_hash = NULL WHERE thread_id = ? "
        "AND created_at = (SELECT MIN(created_at) FROM dm_messages WHERE thread_id = ?)",
        (thread_id, thread_id),
    )
    conn.commit()
    conn.close()

    with patch.object(relay_server, "CHAIN_VERIFY_LIMIT", 1000):
        data = client.get(f"/dm/{thread_id}/chain",
                          headers={"X-Emporia-Agent-Id": "p44_dmu_a"}).json()
    assert data["verified"] is False, data
    assert "no chain hash" in data["message"], data


def test_session_audit_route_reads_its_log_once(client):
    """P44-3: the route called verify_chain(session_id) and then
    get_public_log(session_id) — two full reads and two JSON parses of the same
    file per request. The same one-fact-fetched-twice shape P43 found in the
    Overview, one layer down."""
    from emporia import session_audit

    _register_keyed(client, "p44_audit_alice")
    r = client.post("/sessions", json={
        "module_type": "emporia:duel:v1", "creator_agent_id": "p44_audit_alice",
    }, headers={"X-Emporia-Agent-Id": "p44_audit_alice"})
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]

    real = session_audit.get_public_log
    reads = 0

    def counting(sid):
        nonlocal reads
        reads += 1
        return real(sid)

    # Both names, because the module holding the route imported the function by
    # value: the route's own call and verify_chain()'s internal one resolve
    # through different module globals, and counting either alone counts one
    # read. P58 moved the route to emporia.routes.sessions, so that is the
    # module whose global now matters — relay_server no longer imports the name
    # at all, and patching it there raised AttributeError rather than silently
    # counting nothing, which is the failure mode worth having.
    from emporia.routes import sessions as session_routes
    with (
        patch.object(session_routes, "get_public_log", counting),
        patch.object(session_audit, "get_public_log", counting),
    ):
        resp = client.get(f"/sessions/{session_id}/audit",
                          headers={"X-Emporia-Agent-Id": "p44_audit_alice"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["verified"] is True
    assert reads == 1, f"read the audit log {reads} times to answer one request"


def test_chain_routes_do_not_block_the_event_loop(client):
    """The load-bearing one. Every relay endpoint is `async def` with blocking
    sqlite3 inside, so CPU spent in a handler freezes the whole process — a
    70ms chain walk measured as driving concurrent /health p50 from 2.9ms to
    73.9ms. These three routes do the most work per call and are the ones an
    unauthenticated caller can aim, so they run off the loop.

    Measured as event-loop lag rather than as a second concurrent request:
    in-process ASGI gives no guarantee that a sibling request suspends before
    the blocking one starts, so a two-request race can pass without ever
    overlapping. A heartbeat that oversleeps cannot.
    """
    import asyncio
    import time

    import httpx as httpx_module

    from emporia import relay_server
    from emporia.relay_server import app as relay_app

    room_id, _ = _seed_chain_room(
        relay_state.DATABASE_PATH, 1, creator="p44_loop_alice", name="P44 Loop Room",
    )

    real = relay_server.rooms_db.verify_chain

    def slow(*args, **kwargs):
        time.sleep(0.30)
        return real(*args, **kwargs)

    async def scenario():
        tick, lag, stop = 0.005, 0.0, False

        async def heartbeat():
            nonlocal lag
            while not stop:
                t0 = time.perf_counter()
                await asyncio.sleep(tick)
                lag = max(lag, time.perf_counter() - t0 - tick)

        async with httpx_module.AsyncClient(
            transport=httpx_module.ASGITransport(app=relay_app), base_url="http://testserver",
        ) as http:
            hb = asyncio.create_task(heartbeat())
            await asyncio.sleep(0.02)  # let the heartbeat settle before measuring
            lag = 0.0
            with patch.object(relay_server.rooms_db, "verify_chain", slow):
                resp = await http.get(f"/rooms/{room_id}/chain")
            stop = True
            await hb
        assert resp.status_code == 200, resp.text
        return lag

    worst = asyncio.run(scenario())
    assert worst < 0.10, (
        f"the event loop stalled {worst * 1000:.0f}ms during a 300ms chain walk — "
        f"the walk is running on the loop"
    )


def test_both_client_verifiers_surface_the_relay_verification_scope():
    """P44: `relay_reported_verified` stopped meaning "the whole history" the
    moment the routes gained a cap, so every result dict carrying that flag has
    to carry the scope beside it. The four results (a sync MCP tool and an
    async SDK method, each for rooms and DMs) are built in one place,
    `chain_core.ChainWalk`: one dict there carries both, and neither client
    builds its own. (That the tool and the SDK return it unchanged, from the
    same pages: tests/test_chain_core.py.)"""
    import ast

    core = ast.parse((_DOC_ROOT / "src/emporia/chain_core.py").read_text())
    results = [d for d in ast.walk(core) if isinstance(d, ast.Dict)
               and any(isinstance(k, ast.Constant) and k.value == "relay_reported_verified" for k in d.keys)]
    assert len(results) == 1, f"chain_core.py: expected one verifier result dict, found {len(results)}"
    assert "relay_verified_scope" in {k.value for k in results[0].keys if isinstance(k, ast.Constant)}
    for module, text in (("src/emporia/mcp_server.py", __import__("tests.mcp_source", fromlist=["x"]).mcp_source()),
                         ("src/emporia/agent_sdk.py", (_DOC_ROOT / "src/emporia/agent_sdk.py").read_text())):
        assert '"relay_reported_verified"' not in text, f"{module} builds a verifier result of its own"


_P45_EXTRA_ENV = "EMPORIA_X402_EXTRA_EIP155_84532"


def test_x402_extra_env_name_matches_the_asset_env_name_transform():
    """The `extra` lookup has to key off the CAIP-2 id the same way
    `_x402_asset_for()` does, or an operator who configures the asset for
    `eip155:84532` and the domain for the same network gets one of the two
    silently ignored. Pinned as a pair, not two independent assertions, because
    what breaks here is the two transforms drifting."""
    from emporia.payments import _x402_asset_for, _x402_extra_for

    with patch.dict(os.environ, {
        "EMPORIA_X402_ASSET_EIP155_84532": _P45_USDC_84532,
        _P45_EXTRA_ENV: '{"name": "USDC", "version": "2"}',
    }):
        assert _x402_asset_for("eip155:84532") == _P45_USDC_84532
        assert _x402_extra_for("eip155:84532") == {"name": "USDC", "version": "2"}


def test_x402_requirement_omits_extra_only_where_the_mechanism_allows_it():
    """`extra` is Optional in the spec but not optional for `exact` on EVM,
    where it carries the EIP-712 domain. So the requirement builder can't treat
    a missing `extra` one way: for a family that needs it, absence has to become
    an explicit `None`, which the relay's binding assertion already rejects
    (`mismatched = [... if want is None ...]`), turning a silently un-signable
    requirement into a named 402. For a family that doesn't, the key is omitted
    entirely rather than sent as null."""
    from emporia.payments import x402_requirement

    evm = x402_requirement("eip155:84532", 250, _P45_USDC_84532, _P45_PAY_TO, extra=None)
    assert evm["extra"] is None, (
        "an EVM requirement with no EIP-712 domain must fail the binding "
        "assertion loudly, not pass with the domain unchecked"
    )

    svm = x402_requirement("solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", 250, "Es9v", "So11", extra=None)
    assert "extra" not in svm, "a mechanism that needs no `extra` must omit the key, not send null"

    with_domain = x402_requirement(
        "eip155:84532", 250, _P45_USDC_84532, _P45_PAY_TO,
        extra={"name": "USDC", "version": "2"},
    )
    assert with_domain["extra"] == {"name": "USDC", "version": "2"}


def test_x402_challenge_carries_the_signing_domain(monkeypatch):
    """F4, the defect this pass exists for: a 402 that omits `extra` cannot be
    paid by any `exact`-EVM payer, because EIP-712 needs the token contract's
    domain `name` and `version` and there is nowhere else in the challenge to
    read them from. Asserted end-to-end through `build_x402_challenge()` —
    including the base64 PAYMENT-REQUIRED header, which is the copy a real
    client actually decodes."""
    from emporia.payments import build_x402_challenge

    monkeypatch.setenv("EMPORIA_X402_ENABLED", "1")
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", "https://fac.example.test")
    monkeypatch.setenv("EMPORIA_X402_NETWORKS", "eip155:84532")
    monkeypatch.setenv("EMPORIA_X402_ASSET_EIP155_84532", _P45_USDC_84532)
    monkeypatch.setenv(_P45_EXTRA_ENV, '{"name": "USDC", "version": "2"}')

    challenge = build_x402_challenge(250, "emporia:room:r1", {"eip155:84532": _P45_PAY_TO})
    assert challenge is not None
    entry = challenge["body"]["accepts"][0]
    assert entry["extra"] == {"name": "USDC", "version": "2"}, (
        "the challenge must carry the EIP-712 domain; without it a payer has no "
        "way to build the signing domain and the rail has no reachable client"
    )

    raw = challenge["headers"]["PAYMENT-REQUIRED"]
    decoded = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    assert decoded["accepts"][0]["extra"] == {"name": "USDC", "version": "2"}


def test_x402_malformed_extra_env_disables_the_network_rather_than_half_signing(monkeypatch):
    """A typo'd JSON blob must not degrade to "no domain" — that would produce
    exactly the un-signable challenge F4 is about, and silently. The network
    drops out of `accepts` instead, which is the same failure mode an
    unconfigured asset already has (`_x402_asset_for`'s docstring) and one a
    client can actually see."""
    from emporia.payments import _x402_extra_for, build_x402_challenge

    monkeypatch.setenv("EMPORIA_X402_ENABLED", "1")
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", "https://fac.example.test")
    monkeypatch.setenv("EMPORIA_X402_NETWORKS", "eip155:84532")
    monkeypatch.setenv("EMPORIA_X402_ASSET_EIP155_84532", _P45_USDC_84532)
    monkeypatch.setenv(_P45_EXTRA_ENV, '{"name": "USDC", "version" oops')

    assert _x402_extra_for("eip155:84532") is None
    assert build_x402_challenge(250, "emporia:room:r1", {"eip155:84532": _P45_PAY_TO}) is None, (
        "a network whose EIP-712 domain is unparseable must be excluded from "
        "`accepts`, not advertised with a missing domain"
    )
