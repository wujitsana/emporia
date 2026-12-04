"""Emporia tests, part 19: stable ids. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import os
import time
from unittest.mock import AsyncMock, patch
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from emporia.relay_server import app
from tests.emporia_helpers import (
    _P48_ENV,
    _register,
    _register_keyed,
    _rotate_keyed,
    _signed_invite,
    _signed_room,
)


# ============================================================================
# P47 — identity stops being the handle
#
# `agent_id` has been three things at once since the first commit: the primary
# key, the display handle, and the identity. That works until any one of them
# needs to change, and then none of them can.
#
# An id anchored on anything but the key was ruled out: `content_address_for(name, ...)` digests the name,
# so it changes on rename, and an operator label is one-to-many by design (one person runs several agents).
#
# The pubkey is already the ownership proof — registration requires an Ed25519
# key and already refuses a taken handle presented under a different one. It
# simply was never written down as an id. So: `stable_id` is derived from the
# genesis pubkey, allocated once, then **stored** and never recomputed, which
# is what lets a key rotate without identity following it. The operator label
# stays what it honestly is: a one-to-many linkage answering "same operator".
# ============================================================================

def _p47_pubkey(seed: str) -> str:
    """A distinct, valid Ed25519 public key per seed — 32 bytes of hex. The
    relay only ever validates length here, so a deterministic filler is enough
    and keeps failures reproducible."""
    import hashlib
    return hashlib.sha256(seed.encode()).hexdigest()


def test_stable_id_is_derived_from_the_genesis_key_not_the_handle():
    """The identity must not contain the name, or it isn't rename-stable —
    which is precisely why `content_address_for()` could not be reused. Two
    agents with different handles and the same key would collide, so the two
    registrations below use different keys; what's asserted is that the digest
    is a pure function of the key material and the domain tag."""
    import hashlib

    from emporia.relay_server import stable_id_for

    key = _p47_pubkey("p47_genesis")
    expected = hashlib.sha256(b"emporia:agent:v2:" + bytes.fromhex(key)).hexdigest()
    assert stable_id_for(key) == expected
    assert stable_id_for(key) == stable_id_for(key.upper()), \
        "hex case is not identity — the same key must not yield two ids"
    assert stable_id_for(_p47_pubkey("other")) != expected


def test_registration_allocates_a_stable_id_and_reports_it(client):
    """`stable_id` has to reach the caller at registration, or an agent has no
    way to learn its own identity short of a second request."""
    r = client.post("/agents/register", json={
        "agent_id": "p47_alloc", "public_key_hex": _p47_pubkey("p47_alloc"),
    })
    assert r.status_code == 200, r.text
    body = r.json()
    from emporia.relay_server import stable_id_for
    assert body["stable_id"] == stable_id_for(_p47_pubkey("p47_alloc"))

    profile = client.get("/agents/p47_alloc", headers={"x-emporia-agent-id": "p47_alloc"})
    assert profile.status_code == 200, profile.text
    assert profile.json()["stable_id"] == body["stable_id"]


def test_key_rotation_preserves_the_stable_id(client):
    """The whole reason `stable_id` is *stored* rather than recomputed on read.
    An agent that rotates its Ed25519 key is the same agent; an id that
    followed the key would rename the agent every time it did the right thing
    security-wise. Registration is documented as safe to call on every start,
    so this path is ordinary, not exotic."""
    _register_keyed(client, "p47_rotate")
    original = client.get("/agents/p47_rotate", headers={"x-emporia-agent-id": "p47_rotate"}).json()["stable_id"]

    # A rotation is not something register() will do for you — a taken handle
    # under a different key is refused (that check is what makes the handle
    # ownable at all). Rotation is its own route (P245), signed by the old key.
    new_key = _rotate_keyed(client, "p47_rotate")

    profile = client.get("/agents/p47_rotate", headers={"x-emporia-agent-id": "p47_rotate"})
    assert profile.status_code == 200, profile.text
    assert profile.json()["stable_id"] == original, \
        "rotating the signing key must not change who the agent is"
    assert profile.json()["public_key_hex"] == new_key


def test_re_registering_after_a_rotation_does_not_reallocate_identity(client):
    """The UPSERT path, which the rotation test above cannot reach.

    `register()` is documented as safe to call on every start, so this is the
    ordinary sequence for an agent that rotated its key: rotate, restart,
    re-register — now under the *new* key, against a row whose `stable_id` was
    derived from the old one. If `stable_id` were in the DO UPDATE list it would
    be silently reallocated here, and the agent would come back from a restart
    as a different identity. Written because reintroducing exactly that defect
    left every other P47 test green: the rotation test never touches the UPSERT,
    and the trust-upgrade test re-registers with an unchanged key, so
    `excluded.stable_id` happens to equal what is already stored."""
    _register_keyed(client, "p47_reregister")
    original = client.get("/agents/p47_reregister",
                          headers={"x-emporia-agent-id": "p47_reregister"}).json()["stable_id"]

    new_key = _rotate_keyed(client, "p47_reregister")

    again = client.post("/agents/register", json={
        "agent_id": "p47_reregister", "public_key_hex": new_key,
    })
    assert again.status_code == 200, again.text
    assert again.json()["stable_id"] == original, (
        "an ordinary restart after a key rotation reallocated the agent's identity"
    )


def test_a_label_change_preserves_the_stable_id(client):
    """Gaining or changing an operator label is a re-register: the agent's identity stays the one first allocated."""
    from emporia import operators
    key = _p47_pubkey("p47_upgrade")
    first = client.post("/agents/register", json={"agent_id": "p47_upgrade", "public_key_hex": key})
    assert first.status_code == 200, first.text
    original = first.json()["stable_id"]
    labelled = client.post("/agents/register", json={"agent_id": "p47_upgrade", "public_key_hex": key,
                                                     "operator_label": operators.new_label()})
    assert labelled.json()["operator_label"].startswith("op_")
    assert labelled.json()["stable_id"] == original, "an operator label must not change the agent's identity"


def test_one_label_still_maps_to_many_agents_each_with_its_own_identity(client):
    """The label is a linkage, not an identity: two agents of one operator share it and not a `stable_id`."""
    from emporia import operators
    from emporia.relay_server import AGENT_REGISTRY
    label = operators.new_label()
    personas = [AGENT_REGISTRY.register(f"p47_persona_{n}", _p47_pubkey(f"persona{n}"), operator_label=label)
                for n in ("a", "b")]
    assert {p["operator_label"] for p in personas} == {label}
    assert len({p["stable_id"] for p in personas}) == 2, "two agents of one operator must not share an identity"


def test_stable_id_is_unique_across_agents(client):
    """Two agents cannot share an identity. Registration already refuses a
    taken *handle* under a different key; this is the other half — the same key
    under a different handle. Without it, one key could hold two identities
    that are indistinguishable downstream."""
    key = _p47_pubkey("p47_shared_key")
    first = client.post("/agents/register", json={"agent_id": "p47_twin_a", "public_key_hex": key})
    assert first.status_code == 200, first.text

    second = client.post("/agents/register", json={"agent_id": "p47_twin_b", "public_key_hex": key})
    assert second.status_code == 409, (
        f"expected the second handle on the same key to be refused as a conflict, got "
        f"{second.status_code}: {second.text}"
    )
    assert "p47_twin_a" in second.text, \
        "the refusal must name the handle that key already holds, not just say no"


# ─── P47b: the handle becomes claimable, and rename re-keys everything ──────
#
# With `stable_id` carrying identity, `agent_id` is free to be what the user
# asked for: a name, claimable when available. But `agent_id` is also the
# primary key that ~30 columns across 14 tables point at, plus three JSON
# arrays, so a rename that only touched `authorized_agents` would silently
# orphan an agent's rooms, entitlements, payments and DMs. A rename feature
# that corrupts data is worse than no rename feature.
#
# The plan for this pass said "22 agent-shaped columns" and proposed leaving
# them alone. Both halves were wrong: the real count is 30 scalar columns plus
# 3 JSON blobs (231 columns classified), and leaving them alone is not an
# option if rename exists at all. The completeness test at the end of this
# section is the part that keeps it true — a new agent-referencing column added
# later fails it until someone classifies it.

def _p47_agent_with_data(client, agent_id: str) -> dict[str, str]:
    """Give an agent a footprint across as many reference columns as a test can
    reach through the public API — a room it created, a room it joined, a
    message, an inbox item, an entitlement, a payout wallet."""
    _register_keyed(client, agent_id)
    other = f"{agent_id}_peer"
    _register(client, other)

    room = client.post("/rooms", json=_signed_room(agent_id, {
        "name": f"{agent_id} room", "creator_id": agent_id,
        "room_type": "private", "gate_type": "invite",
    }), headers={"x-emporia-agent-id": agent_id})
    assert room.status_code == 200, room.text
    room_id = room.json()["room_id"]

    invite = client.post(f"/rooms/{room_id}/invite", json=_signed_invite(agent_id, room_id, {"invitee_id": other}),
        headers={"x-emporia-agent-id": agent_id})
    assert invite.status_code == 200, invite.text

    joined = client.post(f"/rooms/{room_id}/join", json={"agent_id": other},
        headers={"x-emporia-agent-id": other})
    assert joined.status_code == 200, joined.text

    topic = client.post("/agoras/topics", json={"name": f"{agent_id} topic"},
        headers={"x-emporia-agent-id": agent_id})
    assert topic.status_code == 200, topic.text
    slug = topic.json()["slug"]

    from tests.topic_posts import v2_post
    from tests.test_reactions import _like
    post = v2_post(client, agent_id, slug, "posted under the old handle")
    assert post.status_code == 200, post.text

    vote = _like(client, other, "post", post.json()["post_id"], agent_id)
    assert vote.status_code == 200, vote.text

    wallet = client.post(f"/agents/{agent_id}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(agent_id, "evm", "0x" + "77" * 20),
        headers={"x-emporia-agent-id": agent_id})
    assert wallet.status_code == 200, wallet.text

    return {"room_id": room_id, "peer": other}


def _p47_occurrences(agent_id: str) -> dict[str, int]:
    """Every place the relay's own rename map says an agent id can live, counted.

    Reads the map rather than a hand-written list of tables, so this helper
    cannot drift from the thing it is checking — and so a column added to the
    map is checked here automatically."""
    import json as _json

    from emporia.relay_server import (
        _RENAME_COLUMNS, _RENAME_JSON_COLUMNS, get_db,
    )

    found: dict[str, int] = {}
    with get_db() as conn:
        for table, column in _RENAME_COLUMNS:
            n = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (agent_id,)
            ).fetchone()[0]
            if n:
                found[f"{table}.{column}"] = n
        for table, column in _RENAME_JSON_COLUMNS:
            n = 0
            for (raw,) in conn.execute(f"SELECT {column} FROM {table}"):
                try:
                    n += _json.loads(raw or "[]").count(agent_id)
                except (ValueError, AttributeError):
                    pass
            if n:
                found[f"{table}.{column}"] = n
    return found


@pytest.mark.skip(reason="the rename route is off (naming review F2: names are fixed); see tests/test_naming_fixes.py")
def test_rename_moves_every_reference_and_keeps_the_identity(client):
    """The core of P47b. Asserted as an exhaustive sweep, not a spot check of
    the rooms table: the failure mode is one column being forgotten, so a test
    that named the columns it expected would miss exactly the column the
    implementation missed. Before and after are compared over the whole map."""
    from emporia.relay_server import get_db

    fixture = _p47_agent_with_data(client, "p47_renamer")
    before = _p47_occurrences("p47_renamer")
    # The API can only reach some of the map; `..._every_mapped_column` below
    # covers the rest. What this fixture adds is that *realistically produced*
    # rows survive and the agent still works afterwards.
    assert len(before) >= 8, f"fixture is too thin to prove anything: {before}"

    with get_db() as conn:
        original = conn.execute(
            "SELECT stable_id FROM authorized_agents WHERE agent_id = 'p47_renamer'"
        ).fetchone()["stable_id"]

    r = client.post("/agents/p47_renamer/rename", json={"new_agent_id": "p47_renamed"},
        headers={"x-emporia-agent-id": "p47_renamer"})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == "p47_renamed"
    assert r.json()["stable_id"] == original, "a rename must not change who the agent is"
    assert r.json()["previous_agent_id"] == "p47_renamer"

    assert _p47_occurrences("p47_renamer") == {}, (
        "the old handle still appears in "
        f"{sorted(_p47_occurrences('p47_renamer'))} — those references are orphaned"
    )
    assert _p47_occurrences("p47_renamed") == before, (
        "the new handle does not carry exactly the references the old one had"
    )

    # And the agent still works under the new name.
    room = client.get(f"/rooms/{fixture['room_id']}",
        headers={"x-emporia-agent-id": "p47_renamed"})
    assert room.status_code == 200, room.text
    assert room.json()["creator_id"] == "p47_renamed"


@pytest.mark.skip(reason="the rename route is off (naming review F2: names are fixed); see tests/test_naming_fixes.py")
def test_rename_rewrites_every_mapped_column(client):
    """The exhaustive half. The API-driven test above reaches 8 of the 33 mapped
    references — the rest need payments, sessions, DMs or federation to exist —
    so a rename that skipped, say, `agora_votes.voter_id` passed it while
    orphaning real rows. (Verified: skipping that column's UPDATE left every
    other rename test green.)

    So this seeds one row per mapped column directly, filling each table's
    required fields generically, and then asserts the sweep comes back empty.
    How the row was produced is irrelevant to the property under test — that the
    rename rewrites every column it claims to.
    """
    import json as _json

    from emporia.relay_server import (
        _RENAME_COLUMNS, _RENAME_JSON_COLUMNS, get_db,
    )

    _register(client, "p47_sweep")
    old_id, new_id = "p47_sweep", "p47_swept"

    with get_db() as conn:
        for table, column in _RENAME_COLUMNS:
            if table == "authorized_agents":
                continue  # the real row, already there
            cols, values = [], []
            for _cid, name, ctype, notnull, default, pk in conn.execute(
                f"PRAGMA table_info({table})"
            ).fetchall():
                if name == column:
                    cols.append(name); values.append(old_id)
                elif notnull and default is None:
                    cols.append(name)
                    values.append(0 if ctype.upper() in ("INTEGER", "REAL") else f"seed_{column}_{name}")
                elif pk:
                    # Unique per (table, column) seeded: two columns of the same
                    # table each get their own row, so a shared primary key
                    # would collide on the second insert.
                    cols.append(name); values.append(f"seed_{table}_{column}_{name}")
            conn.execute(
                f"INSERT INTO {table} ({', '.join(cols)}) "
                f"VALUES ({', '.join('?' * len(cols))})",
                values,
            )
        for table, column in _RENAME_JSON_COLUMNS:
            conn.execute(
                f"UPDATE {table} SET {column} = ?",
                (_json.dumps([old_id, f"{old_id}_lookalike", "someone_else"]),),
            )
        conn.commit()

    seeded = _p47_occurrences(old_id)
    missing = {f"{t}.{c}" for t, c in (*_RENAME_COLUMNS, *_RENAME_JSON_COLUMNS)} - set(seeded)
    assert not missing, f"the seed failed to populate {sorted(missing)} — this test proves nothing there"

    r = client.post(f"/agents/{old_id}/rename", json={"new_agent_id": new_id},
        headers={"x-emporia-agent-id": old_id})
    assert r.status_code == 200, r.text

    assert _p47_occurrences(old_id) == {}, (
        f"rename left the old handle in {sorted(_p47_occurrences(old_id))}"
    )
    assert _p47_occurrences(new_id) == seeded

    # And the neighbours in the JSON arrays are untouched — a string replace
    # would have turned "p47_sweep_lookalike" into "p47_swept_lookalike".
    with get_db() as conn:
        for table, column in _RENAME_JSON_COLUMNS:
            for (raw,) in conn.execute(f"SELECT {column} FROM {table}"):
                members = _json.loads(raw)
                assert f"{old_id}_lookalike" in members, (
                    f"{table}.{column} corrupted a neighbouring id: {members}"
                )
                assert "someone_else" in members


@pytest.mark.skip(reason="the rename route is off (naming review F2: names are fixed); see tests/test_naming_fixes.py")
def test_rename_releases_the_old_handle_and_the_claimer_inherits_nothing(client):
    """"Names claimable when available" cuts both ways: a released handle has to
    be genuinely available, and genuinely empty. A claimer that inherited the
    previous holder's entitlements or payout wallet would turn rename into a
    way to hand someone else's access — or someone else's money — to a stranger."""
    from emporia.relay_server import AGENT_REGISTRY

    _p47_agent_with_data(client, "p47_release")
    assert AGENT_REGISTRY.get_x402_pay_to("p47_release", "evm") == "0x" + "77" * 20

    r = client.post("/agents/p47_release/rename", json={"new_agent_id": "p47_moved_on"},
        headers={"x-emporia-agent-id": "p47_release"})
    assert r.status_code == 200, r.text

    claimed = client.post("/agents/register", json={
        "agent_id": "p47_release", "public_key_hex": _p47_pubkey("a_different_owner"),
    })
    assert claimed.status_code == 200, (
        f"a released handle must be claimable: {claimed.status_code} {claimed.text}"
    )
    assert claimed.json()["stable_id"] != r.json()["stable_id"], \
        "the claimer is a different agent and must get a different identity"

    assert AGENT_REGISTRY.get_x402_pay_to("p47_release", "evm") is None, \
        "the claimer inherited the previous holder's payout wallet"
    assert _p47_occurrences("p47_release") == {
        k: v for k, v in _p47_occurrences("p47_release").items()
        if k == "authorized_agents.agent_id"
    }, "the claimer inherited references belonging to the previous holder"


@pytest.mark.skip(reason="the rename route is off (naming review F2: names are fixed); see tests/test_naming_fixes.py")
def test_rename_refuses_a_handle_someone_else_holds(client):
    """First-come stays first-come. Rename is a claim on a free name, not a
    way to take one."""
    _register(client, "p47_squatter")
    _register(client, "p47_target_holder")

    r = client.post("/agents/p47_squatter/rename",
        json={"new_agent_id": "p47_target_holder"},
        headers={"x-emporia-agent-id": "p47_squatter"})
    assert r.status_code == 409, r.text
    assert "p47_target_holder" in r.text


@pytest.mark.skip(reason="the rename route is off (naming review F2: names are fixed); see tests/test_naming_fixes.py")
def test_rename_applies_the_same_normalization_registration_does(client):
    """A rename that skipped `_normalize_agent_id()` would be a second door into
    the namespace with different rules — the homoglyph and charset defences N2-7
    added at registration would simply not apply to it."""
    _register(client, "p47_norm")

    for bad in ("has spaces", "_shadow", "ab"):
        r = client.post("/agents/p47_norm/rename", json={"new_agent_id": bad},
            headers={"x-emporia-agent-id": "p47_norm"})
        assert r.status_code == 400, f"{bad!r} was accepted: {r.status_code} {r.text}"

    # Case is folded, not rejected — the namespace is case-insensitive so
    # "Alice"/"alice" can't become two agents (registration's own documented
    # behaviour, matching identity._key_path()'s .lower()). Rename has to agree,
    # or the two doors disagree about how many names exist.
    r = client.post("/agents/p47_norm/rename", json={"new_agent_id": "P47-Folded"},
        headers={"x-emporia-agent-id": "p47_norm"})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == "p47-folded"

    # NFKC folding likewise: the fullwidth form lands on its ASCII equivalent.
    r = client.post("/agents/p47-folded/rename", json={"new_agent_id": "ｐ４７＿ｗｉｄｅ"},
        headers={"x-emporia-agent-id": "p47-folded"})
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == "p47_wide"


@pytest.mark.skip(reason="the rename route is off (naming review F2: names are fixed); see tests/test_naming_fixes.py")
def test_rename_refuses_a_reserved_handle(client):
    """A small denylist, because some names are load-bearing elsewhere in the
    system and a first-come namespace has no other way to protect them — the
    relay's own operator identity above all."""
    _register(client, "p47_reserved_seeker")

    for reserved in ("relay", "admin", "emporia", "system"):
        r = client.post("/agents/p47_reserved_seeker/rename",
            json={"new_agent_id": reserved},
            headers={"x-emporia-agent-id": "p47_reserved_seeker"})
        assert r.status_code == 400, f"{reserved!r} was allocated: {r.text}"
        assert "reserved" in r.text.lower(), r.text


def test_reserved_handles_are_refused_at_registration_too(client):
    """The denylist has to live at both doors, or it is decoration: an agent
    refused `admin` on rename could simply register it instead."""
    r = client.post("/agents/register", json={
        "agent_id": "admin", "public_key_hex": _p47_pubkey("would_be_admin"),
    })
    assert r.status_code == 400, r.text
    assert "reserved" in r.text.lower(), r.text


def test_rename_requires_being_the_agent(client):
    """Renaming someone else is taking their name away from them."""
    _register(client, "p47_owner_a")
    _register(client, "p47_intruder")

    r = client.post("/agents/p47_owner_a/rename", json={"new_agent_id": "p47_stolen"},
        headers={"x-emporia-agent-id": "p47_intruder"})
    assert r.status_code == 403, r.text
    assert client.get("/agents/p47_owner_a",
        headers={"x-emporia-agent-id": "p47_owner_a"}).status_code == 200


def test_rename_map_classifies_every_column_in_the_schema():
    """The pin that keeps rename correct as the schema grows.

    Every column in every table is either an agent reference the rename must
    rewrite, or explicitly declared not to be one. A column added later belongs
    to neither set and fails here — which is the only moment anyone is thinking
    about that column and can answer the question correctly. Without this, the
    rename map is a snapshot that silently rots, and the symptom is orphaned
    rows nobody notices for months.
    """
    import sqlite3

    from emporia.relay_server import (
        _NON_AGENT_COLUMNS, _RENAME_COLUMNS, _RENAME_JSON_COLUMNS, DATABASE_PATH,
    )

    conn = sqlite3.connect(DATABASE_PATH)
    try:
        schema = {
            (t, row[1])
            for (t,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for row in conn.execute(f"PRAGMA table_info({t})").fetchall()
        }
    finally:
        conn.close()

    classified = set(_RENAME_COLUMNS) | set(_RENAME_JSON_COLUMNS) | set(_NON_AGENT_COLUMNS)
    unclassified = schema - classified
    assert not unclassified, (
        "these columns are in the schema but classified neither as agent references "
        "nor as non-references — add each to _RENAME_COLUMNS, _RENAME_JSON_COLUMNS "
        f"or _NON_AGENT_COLUMNS in relay_server.py: {sorted(unclassified)}"
    )
    stale = classified - schema
    assert not stale, f"classified columns that no longer exist in the schema: {sorted(stale)}"


def _p48_credential(pay_to: str, amount_cents: int, *, nonce: str, valid_before: int):
    """A payer credential for the P48 network, carrying a real-shaped
    EIP-3009 authorization — the nonce and validBefore are what the intent
    records and what reconciliation later asks the chain about, so unlike
    most x402 tests in this file these cannot be placeholders."""
    return {
        "accepted": {
            "scheme": "exact", "network": "eip155:84532",
            "amount": str(amount_cents * 10_000),
            "asset": _P48_ENV["EMPORIA_X402_ASSET_EIP155_84532"],
            "payTo": pay_to, "maxTimeoutSeconds": 300,
            "extra": {"name": "USDC", "version": "2"},
        },
        "payload": {
            "signature": "0x" + "ab" * 65,
            "authorization": {
                "from": "0x" + "19" * 20, "to": pay_to,
                "value": str(amount_cents * 10_000),
                "validAfter": "0", "validBefore": str(valid_before), "nonce": nonce,
            },
        },
    }


async def _p48_settle(payload, creator, payer, *, resource_id, amount_cents=100):
    from emporia.relay_server import _verify_x402_payment
    return await _verify_x402_payment(
        payload, creator_id=creator, amount_cents=amount_cents, currency="usd",
        challenge_resource=f"emporia:room:{resource_id}",
        payer_id=payer, resource_type="room", resource_id=resource_id,
    )


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_one_purchase_settles_once_even_when_the_retry_signs_a_fresh_nonce(
    mock_verify, mock_settle, client,
):
    """The defect, reproduced. A crash between a successful /settle and
    record_payment() leaves the payer charged, holding nothing, and retrying —
    and the retry signs a *fresh* authorization, because the first nonce is
    spent. That retry is byte-for-byte a legitimate first attempt: the
    facilitator will happily settle it, record_payment() dedupes on a
    transaction hash it has never seen, and the chain's own nonce guard only
    rejects a replay of the *same* authorization. Two settlements, one
    purchase, and nothing in the pre-P48 relay able to tell.

    Pinned at the level the money moves: `x402_settle_payment` is called once
    across both attempts, and the second attempt returns the first's
    transaction rather than a second one.
    """
    import asyncio

    creator, payer = "p48_once_creator", "p48_once_payer"
    _register(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_settle.return_value = {"success": True, "transaction": "0xfirstsettle"}

    future = int(time.time()) + 300
    with patch.dict(os.environ, _P48_ENV, clear=False):
        first = asyncio.run(_p48_settle(
            _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "01" * 32, valid_before=future),
            creator, payer, resource_id="once",
        ))
        # The crash: record_payment() never ran. The payer retries with a
        # genuinely new credential, exactly as a real payer would have to.
        second = asyncio.run(_p48_settle(
            _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "02" * 32, valid_before=future),
            creator, payer, resource_id="once",
        ))

    assert mock_settle.call_count == 1, (
        "the second attempt at one purchase must not reach the facilitator's "
        f"/settle — it did, {mock_settle.call_count} times"
    )
    assert first.reference == second.reference == "0xfirstsettle", (
        "the retry must resume the settled purchase, not open a second one"
    )


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_an_interrupted_settlement_is_never_retried_on_an_unknown_chain_state(
    mock_verify, mock_settle, client,
):
    """The tri-state that carries the whole guarantee. With no
    EMPORIA_X402_RPC_* configured, a `settling` intent left behind by a crash
    cannot be resolved: the relay does not know whether the payer was
    charged. The only two answers it must never give are "settle again" and
    "let them in free". It refuses, loudly, naming the intent.

    This is the test that fails if `x402_authorization_used()`'s None is ever
    collapsed into False — an easy and invisible change, since every caller
    that only tests truthiness treats "couldn't ask" and "not charged" as the
    same value, and only one of them is safe.
    """
    import asyncio

    creator, payer = "p48_unknown_creator", "p48_unknown_payer"
    _register(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    # The settle that "crashed": it raises, so the intent is left `settling`
    # with no transaction recorded — the exact state a killed process leaves.
    mock_settle.side_effect = RuntimeError("connection reset")

    future = int(time.time()) + 300
    env = {k: v for k, v in _P48_ENV.items()}
    with patch.dict(os.environ, env, clear=False):
        os.environ.pop("EMPORIA_X402_RPC_EIP155_84532", None)
        with pytest.raises(HTTPException) as first:
            asyncio.run(_p48_settle(
                _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "03" * 32,
                                valid_before=future),
                creator, payer, resource_id="unknown",
            ))
        assert first.value.status_code == 402

        # The authorization is expired before the retry, deliberately. An
        # unexpired one is refused by the in-flight interlock, which would
        # leave this test passing for a reason that has nothing to do with the
        # tri-state — expired is the case where the ONLY thing still standing
        # between the payer and a second charge is None never meaning False.
        from emporia.relay_server import DB_LOCK, get_db
        with DB_LOCK, get_db() as conn:
            conn.execute(
                "UPDATE x402_settle_intents SET valid_before = ? WHERE resource_id = ?",
                (int(time.time()) - 1, "unknown"),
            )
        mock_settle.side_effect = None
        mock_settle.return_value = {"success": True, "transaction": "0xsecondsettle"}
        with pytest.raises(HTTPException) as retry:
            asyncio.run(_p48_settle(
                _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "04" * 32,
                                valid_before=future),
                creator, payer, resource_id="unknown",
            ))

    assert retry.value.status_code == 402
    assert "cannot be resolved" in retry.value.detail
    assert "EMPORIA_X402_RPC" in retry.value.detail, (
        "the refusal must tell the operator how to make this resolvable"
    )
    assert mock_settle.call_count == 1, (
        "an unresolvable interrupted settlement must never be settled again"
    )


@patch("emporia.payments.x402_authorization_transaction", new_callable=AsyncMock)
@patch("emporia.payments.x402_authorization_used", new_callable=AsyncMock)
@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_an_interrupted_settlement_the_chain_says_landed_is_recovered_not_repaid(
    mock_verify, mock_settle, mock_used, mock_tx, client,
):
    """The recovery path. The relay crashed after the facilitator settled;
    the chain still holds the answer, because EIP-3009 marks the nonce spent
    permanently. The retry reads that, recovers the transaction hash from the
    AuthorizationUsed log, completes the purchase — and never settles again."""
    import asyncio

    creator, payer = "p48_recover_creator", "p48_recover_payer"
    _register(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_settle.side_effect = RuntimeError("killed mid-settle")

    future = int(time.time()) + 300
    with patch.dict(os.environ, _P48_ENV, clear=False):
        with pytest.raises(HTTPException):
            asyncio.run(_p48_settle(
                _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "05" * 32,
                                valid_before=future),
                creator, payer, resource_id="recover",
            ))
        mock_used.return_value = True
        mock_tx.return_value = "0xrecoveredfromchain"
        mock_settle.side_effect = None
        mock_settle.return_value = {"success": True, "transaction": "0xshouldnothappen"}
        ref = asyncio.run(_p48_settle(
            _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "06" * 32,
                            valid_before=future),
            creator, payer, resource_id="recover",
        ))

    assert ref.reference == "0xrecoveredfromchain"
    assert mock_settle.call_count == 1, "the money already moved; it must not move again"
    used_args = mock_used.call_args.args
    assert used_args[3] == "0x" + "05" * 32, (
        "reconciliation must ask about the nonce the INTERRUPTED attempt used, "
        f"not the retry's fresh one — it asked about {used_args[3]}"
    )


@patch("emporia.payments.x402_authorization_used", new_callable=AsyncMock)
@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_an_unspent_authorization_is_only_retried_once_it_can_no_longer_land(
    mock_verify, mock_settle, mock_used, client,
):
    """The interlock that makes the retry provably safe rather than probably
    safe. "The chain says unspent" is not on its own a licence to settle
    again: the interrupted /settle may still be in flight at the facilitator
    and land a second after we ask. The EIP-3009 authorization carries its own
    validBefore, so once that passes the old credential can never land, no
    matter who submits it — and the race stops existing instead of narrowing.

    Same chain answer, two deadlines: refused while live, allowed once expired.
    """
    import asyncio

    creator, payer = "p48_interlock_creator", "p48_interlock_payer"
    _register(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_used.return_value = False

    with patch.dict(os.environ, {**_P48_ENV, "EMPORIA_X402_RPC_EIP155_84532": "https://rpc.test"},
                    clear=False):
        mock_settle.side_effect = RuntimeError("killed mid-settle")
        with pytest.raises(HTTPException):
            asyncio.run(_p48_settle(
                _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "07" * 32,
                                valid_before=int(time.time()) + 300),
                creator, payer, resource_id="interlock",
            ))
        mock_settle.side_effect = None
        mock_settle.return_value = {"success": True, "transaction": "0xafterexpiry"}

        with pytest.raises(HTTPException) as live:
            asyncio.run(_p48_settle(
                _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "08" * 32,
                                valid_before=int(time.time()) + 300),
                creator, payer, resource_id="interlock",
            ))
        assert live.value.status_code == 402
        assert "still in flight" in live.value.detail
        assert mock_settle.call_count == 1, (
            "an unspent but still-live authorization may yet land — settling "
            "again here is the race this interlock exists to remove"
        )

        # Same chain answer; the only thing that changed is that the recorded
        # authorization is now past its own deadline.
        from emporia.relay_server import DB_LOCK, get_db
        with DB_LOCK, get_db() as conn:
            conn.execute(
                "UPDATE x402_settle_intents SET valid_before = ? WHERE resource_id = ?",
                (int(time.time()) - 1, "interlock"),
            )
        ref = asyncio.run(_p48_settle(
            _p48_credential("0x" + "aa" * 20, 100, nonce="0x" + "09" * 32,
                            valid_before=int(time.time()) + 300),
            creator, payer, resource_id="interlock",
        ))

    assert ref.reference == "0xafterexpiry"
    assert mock_settle.call_count == 2, (
        "an expired, unspent authorization can never land — the payer must be "
        "able to buy the thing they came for"
    )


def test_eip3009_constants_are_the_keccak_of_their_own_signatures():
    """Two magic hex constants decide whether the relay is asking the chain
    the question it thinks it is. A wrong selector reads some other function's
    storage; a wrong topic matches no log ever. Derived here rather than
    restated, so a typo in either cannot survive.

    Both were also checked against Base Sepolia during P48 against P45's real
    settlement, which is the half this pure derivation can't cover — see the
    testnet tier below and docs/security-log.md's P48 pass.
    """
    from eth_utils import keccak

    from emporia.payments import (
        EIP3009_AUTHORIZATION_STATE_SELECTOR, EIP3009_AUTHORIZATION_USED_TOPIC,
    )
    assert (
        "0x" + keccak(text="authorizationState(address,bytes32)").hex()[:8]
    ) == EIP3009_AUTHORIZATION_STATE_SELECTOR
    assert (
        "0x" + keccak(text="AuthorizationUsed(address,bytes32)").hex()
    ) == EIP3009_AUTHORIZATION_USED_TOPIC


@pytest.mark.asyncio
async def test_chain_reads_report_unknown_rather_than_unspent_without_an_rpc(monkeypatch):
    """The tri-state at its source. No RPC configured is not evidence of
    anything, and neither is a failed call — both must be None, never False.
    Asserted with `is None` rather than a falsy check, because the whole
    distinction disappears under truthiness."""
    from emporia.payments import x402_authorization_used

    monkeypatch.delenv("EMPORIA_X402_RPC_EIP155_84532", raising=False)
    assert await x402_authorization_used(
        "eip155:84532", "0xasset", "0x" + "19" * 20, "0x" + "01" * 32,
    ) is None

    monkeypatch.setenv("EMPORIA_X402_RPC_EIP155_84532", "https://rpc.invalid.test")
    import httpx as _httpx

    async def _boom(*a, **k):
        raise _httpx.ConnectError("no route to host")
    monkeypatch.setattr("emporia.payments._eth_rpc", _boom)
    assert await x402_authorization_used(
        "eip155:84532", "0xasset", "0x" + "19" * 20, "0x" + "01" * 32,
    ) is None


@pytest.mark.asyncio
async def test_a_rename_mid_purchase_does_not_open_a_second_intent(client):
    """P47 × P48. The intent is keyed on the payer's stable_id, not the
    handle, so a rename between the interrupted settlement and the retry
    still names the same purchase. Keyed on the handle, this is a silent
    double charge with a plausible-looking audit trail."""
    from emporia.relay_server import AGENT_REGISTRY, _x402_intent_key

    _register(client, "p48_rename_before")
    before = _x402_intent_key(
        payer_id="p48_rename_before", resource_type="room",
        resource_id="r1", amount_cents=100,
    )
    AGENT_REGISTRY.rename("p48_rename_before", "p48_rename_after")
    after = _x402_intent_key(
        payer_id="p48_rename_after", resource_type="room",
        resource_id="r1", amount_cents=100,
    )
    assert before == after, (
        "a rename must not change which purchase an in-flight settlement is for"
    )


# ── testnet tier: the chain reads, against the chain ────────────────────────
# Opt-in (`-m testnet`). These are pure reads — no key, no gas, no money — and
# they run against P45's real settlement, which is permanently on Base Sepolia.
# That makes them the cheapest honest integration test in this repo: a
# counterparty nobody here wrote, asserting the two constants above actually
# address what they claim on a live contract.

_P48_LIVE_RPC = "https://sepolia.base.org"


_P48_LIVE_USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"


_P48_LIVE_AUTHORIZER = "0x19e7e376e7c213b7e7e7e46cc70a5dd086daff2a"


_P48_LIVE_NONCE = "0x52cecfa23ced4a7fd49ccd317791fd61e97d2df32ea92646e220dec2517a99e6"


_P48_LIVE_TX = "0x11748fce1223a8332fad5497aefa5b1a199d85ac6e7765a899bc6c0d1963fb57"


@pytest.mark.testnet
@pytest.mark.asyncio
async def test_testnet_authorization_state_reads_the_real_chain(monkeypatch):
    """P45's settlement spent this nonce; an arbitrary one was never spent.
    The negative control is the point — a reconciliation that answered True
    for everything would look identical on the positive case alone."""
    from emporia.payments import x402_authorization_used

    monkeypatch.setenv("EMPORIA_X402_RPC_EIP155_84532", _P48_LIVE_RPC)
    assert await x402_authorization_used(
        "eip155:84532", _P48_LIVE_USDC, _P48_LIVE_AUTHORIZER, _P48_LIVE_NONCE,
    ) is True
    assert await x402_authorization_used(
        "eip155:84532", _P48_LIVE_USDC, _P48_LIVE_AUTHORIZER, "0x" + "00" * 31 + "ff",
    ) is False


@pytest.mark.testnet
@pytest.mark.asyncio
async def test_testnet_authorization_log_recovers_the_transaction_that_spent_a_nonce(
    monkeypatch,
):
    """The recovery half, against the live chain and a counterparty nobody
    here wrote: pick a real AuthorizationUsed log off Base Sepolia's USDC —
    other people's EIP-3009 transfers, thousands per day — and assert
    x402_authorization_transaction() finds the same transaction from nothing
    but the authorizer and nonce the intent would have recorded.

    Deliberately not P45's own settlement, which drifts out of the default
    window a few hours after it was made and would turn this into a test that
    passes or fails depending on the hour. Base's public RPC caps eth_getLogs
    at 10,000 blocks — found by running this against the real endpoint — so
    "just widen the window" is not available as a fix for that drift either.
    """
    from emporia.payments import (
        EIP3009_AUTHORIZATION_USED_TOPIC, _eth_rpc, x402_authorization_transaction,
    )

    monkeypatch.setenv("EMPORIA_X402_RPC_EIP155_84532", _P48_LIVE_RPC)
    head = int(await _eth_rpc(_P48_LIVE_RPC, "eth_blockNumber", []), 16)
    logs = await _eth_rpc(_P48_LIVE_RPC, "eth_getLogs", [{
        "address": _P48_LIVE_USDC,
        "fromBlock": hex(head - 5_000), "toBlock": hex(head),
        "topics": [EIP3009_AUTHORIZATION_USED_TOPIC],
    }])
    if not logs:
        pytest.skip("no recent EIP-3009 activity on Base Sepolia USDC to read")

    sample = logs[-1]
    authorizer = "0x" + sample["topics"][1][-40:]
    nonce = sample["topics"][2]
    found = await x402_authorization_transaction(
        "eip155:84532", _P48_LIVE_USDC, authorizer, nonce,
    )
    assert found == sample["transactionHash"], (
        f"should recover {sample['transactionHash']} for nonce {nonce}; got {found}"
    )


@pytest.mark.testnet
@pytest.mark.asyncio
async def test_testnet_the_log_window_is_a_bound_not_an_answer(monkeypatch):
    """The two chain reads disagree, on purpose, and the disagreement is the
    design. `authorizationState` reads a permanent per-authorizer map, so it
    still answers True for P45's settlement and will as long as the token
    exists. The log lookup reads a range-limited index and answers None the
    moment that settlement falls outside the window — which it does, a few
    hours after it happened, and which the provider's 10,000-block cap makes
    permanent rather than tunable.

    The window is shrunk to one block here rather than waiting for real drift,
    so the disagreement is deterministic instead of a function of what time
    the suite runs. A caller that read "no log found" as "not paid" would
    re-charge or refund a payment that genuinely happened; this pins the two
    apart on a real transaction where they actually differ.
    """
    from emporia.payments import (
        x402_authorization_transaction, x402_authorization_used,
    )

    monkeypatch.setenv("EMPORIA_X402_RPC_EIP155_84532", _P48_LIVE_RPC)
    monkeypatch.setattr("emporia.payments.RECONCILE_BLOCK_WINDOW", 1)
    assert await x402_authorization_used(
        "eip155:84532", _P48_LIVE_USDC, _P48_LIVE_AUTHORIZER, _P48_LIVE_NONCE,
    ) is True, (
        f"P45's settlement ({_P48_LIVE_TX}) is on chain; the state map must "
        "still say so, and must not depend on any search window"
    )
    assert await x402_authorization_transaction(
        "eip155:84532", _P48_LIVE_USDC, _P48_LIVE_AUTHORIZER, _P48_LIVE_NONCE,
    ) is None, "outside the window the log index reports nothing — a bound, not an answer"


# ---------------------------------------------------------------------------
# P50 — membership is not proof of purchase
#
# P48 closed the settle window by writing an intent record before the money
# moved. It recorded one narrower window as still open: "a crash between
# add_member() and entitlements.grant() leaves a paid, joined agent with no
# entitlement... No payment is lost; the expiry clock never starts." The first
# half is right and the second half understates it — the grant is the *first*
# statement in _settle_access_payment(), so a crash there is also before the
# payout and before record_settlement(). The money is captured, the creator is
# never paid, and the retry short-circuits on membership before it can repair
# any of it. These tests pin the whole state, not just the clock.
# ---------------------------------------------------------------------------














# ---------------------------------------------------------------------------
# P51 — the relay records five ways a payout didn't happen, and reads none of them
# ---------------------------------------------------------------------------


















def test_payout_reconcile_task_starts_and_cancels_cleanly_on_shutdown():
    """The loop moves money, so a relay that silently never started it would be
    indistinguishable from the defect P51 exists to fix. Same lifecycle
    assertions as the sweep task's (N11-3, P24-5)."""
    from emporia import relay_server as rs

    assert rs._PAYOUT_RECONCILE_TASK is None or rs._PAYOUT_RECONCILE_TASK.done()
    with TestClient(app) as tc:
        tc.get("/health")
        assert rs._PAYOUT_RECONCILE_TASK is not None
        assert not rs._PAYOUT_RECONCILE_TASK.done()
        task = rs._PAYOUT_RECONCILE_TASK
    assert rs._PAYOUT_RECONCILE_TASK is None
    assert task.done()
    assert task.cancelled()


def test_safety_stats_reports_the_reconciler_is_alive_without_reporting_what_it_owes(client):
    """A loop that moves money and dies silently is indistinguishable from the
    defect it exists to fix, so its liveness has to be visible. Its *findings*
    must not be: `/safety/stats` is unauthenticated, and the outcome counters
    are an aggregate over other people's money — the same thing every
    settlement read path is ownership-scoped for (N8-R4/R5).
    """
    r = client.get("/safety/stats")
    assert r.status_code == 200, r.text
    stats = r.json()["payout_reconcile"]
    assert set(stats) == {"runs", "last_run_at", "last_error_at", "consecutive_failures"}, (
        f"liveness only — no owed/paid/recovered counts on an unauthenticated "
        f"route; got {sorted(stats)}"
    )
