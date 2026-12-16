"""Emporia tests, part 5: paid agora settlement. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import json
import os
from unittest.mock import patch
import pytest
from tests.emporia_helpers import (
    _op_env,
    _register,
    _register_keyed,
    _settlement_matrix_room,
    _signed_invite,
    _signed_kick,
    _signed_room,
)


# ============================================================================
# N4-2 — paid-Agora payment bypass (R1)
# ============================================================================



























def test_agora_subscribe_stranger_without_invite_or_entitlement_still_refused(client):
    """P2r-2: the invite waiver widened to 'ever entitled' must not become a
    hole — an agent who was never invited and never paid must still be
    refused, regardless of the change to how a *former* subscriber is
    treated."""
    _register(client, "p2r2_stranger_owner")
    _register(client, "p2r2_stranger")

    r = client.post("/agoras/topics", json={
        "name": "P2r-2 Stranger Topic", "description": "d", "visibility": "public",
        "gate_type": "paid_invite", "entry_fee_cents": 100, "creator_id": "p2r2_stranger_owner",
    },
        headers={"x-emporia-agent-id": "p2r2_stranger_owner"})
    assert r.status_code == 200, r.text
    slug = r.json()["slug"]

    refused = client.post(f"/agoras/topics/{slug}/subscribe",
        json={"agent_id": "p2r2_stranger", "payment_intent_id": "pi_p2r2_stranger"},
        headers={"x-emporia-agent-id": "p2r2_stranger"})
    assert refused.status_code == 403, refused.text


def test_free_room_member_unaffected_by_listing_expiry_check(client):
    """P2r-4: an open (free) room's membership has no entitlement concept at
    all — the listing/roster fix must not touch it."""
    _register_keyed(client, "p2r4_free_owner")
    _register(client, "p2r4_free_member")

    r = client.post("/rooms", json=_signed_room("p2r4_free_owner", {
        "name": "P2r-4 Free Room", "creator_id": "p2r4_free_owner",
        "room_type": "private", "gate_type": "invite",
    }),
        headers={"x-emporia-agent-id": "p2r4_free_owner"})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    client.post(f"/rooms/{room_id}/invite", json=_signed_invite("p2r4_free_owner", room_id, {"invitee_id": "p2r4_free_member"}),
        headers={"x-emporia-agent-id": "p2r4_free_owner"})
    joined = client.post(f"/rooms/{room_id}/join", json={"agent_id": "p2r4_free_member"},
        headers={"x-emporia-agent-id": "p2r4_free_member"})
    assert joined.status_code == 200, joined.text

    listed = client.get("/rooms", headers={"x-emporia-agent-id": "p2r4_free_member"})
    room = next(rm for rm in listed.json()["rooms"] if rm["room_id"] == room_id)
    assert room["members"] == ["p2r4_free_owner", "p2r4_free_member"]


def test_kicked_invitee_cannot_rejoin_with_the_stale_invite(client):
    """P2-6 (R2): the invite-room half of R2. Before this, kick_from_room()
    only called remove_member() — the invite row created before the kick was
    never consumed, so a kicked invitee's has_invite() check still passed on
    rejoin. Must fail pre-fix: the second join succeeds using the original
    invite."""
    _register_keyed(client, "p26_invite_owner")
    _register(client, "p26_invite_target")

    r = client.post("/rooms", json=_signed_room("p26_invite_owner", {
        "name": "P2-6 Invite Kick Room", "creator_id": "p26_invite_owner",
        "room_type": "private", "gate_type": "invite",
    }),
        headers={"x-emporia-agent-id": "p26_invite_owner"})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    invited = client.post(f"/rooms/{room_id}/invite",
        json=_signed_invite("p26_invite_owner", room_id, {"invitee_id": "p26_invite_target"}),
        headers={"x-emporia-agent-id": "p26_invite_owner"})
    assert invited.status_code == 200, invited.text

    r1 = client.post(f"/rooms/{room_id}/join", json={"agent_id": "p26_invite_target"},
        headers={"x-emporia-agent-id": "p26_invite_target"})
    assert r1.status_code == 200, r1.text

    kicked = client.post(f"/rooms/{room_id}/kick",
        json=_signed_kick("p26_invite_owner", room_id, {"target_agent_id": "p26_invite_target"}),
        headers={"x-emporia-agent-id": "p26_invite_owner"})
    assert kicked.status_code == 200, kicked.text

    r2 = client.post(f"/rooms/{room_id}/join", json={"agent_id": "p26_invite_target"},
        headers={"x-emporia-agent-id": "p26_invite_target"})
    assert r2.status_code == 404, r2.text


def test_kicked_agent_cannot_rejoin_a_free_open_room(client):
    """P2r-1 (R1): the finding that falsifies P2-6's "kicked means out" claim.
    P2-6 implemented the ban as entitlements.revoke(reason="kicked") — but
    revoke() only has something to revoke if the agent held a paid
    entitlement, and an `open` room (CreateRoomRequest's default gate_type)
    never creates one. So a kicked open-room member's rejoin sailed straight
    through: is_revoked() stayed False forever, since nothing was ever
    revoked. Must fail pre-fix: the second join returns 200
    {"status": "joined"}."""
    _register_keyed(client, "p2r1_open_owner")
    _register(client, "p2r1_open_target")

    r = client.post("/rooms", json=_signed_room("p2r1_open_owner", {
        "name": "P2r-1 Open Kick Room", "creator_id": "p2r1_open_owner",
        "room_type": "public", "gate_type": "open",
    }),
        headers={"x-emporia-agent-id": "p2r1_open_owner"})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    r1 = client.post(f"/rooms/{room_id}/join", json={"agent_id": "p2r1_open_target"},
        headers={"x-emporia-agent-id": "p2r1_open_target"})
    assert r1.status_code == 200, r1.text

    kicked = client.post(f"/rooms/{room_id}/kick",
        json=_signed_kick("p2r1_open_owner", room_id, {"target_agent_id": "p2r1_open_target"}),
        headers={"x-emporia-agent-id": "p2r1_open_owner"})
    assert kicked.status_code == 200, kicked.text

    r2 = client.post(f"/rooms/{room_id}/join", json={"agent_id": "p2r1_open_target"},
        headers={"x-emporia-agent-id": "p2r1_open_target"})
    assert r2.status_code == 403, r2.text


def test_non_kicked_agent_can_still_join_a_free_open_room(client):
    """P2r-1: sibling of the P2-6 scope test, for the open-room ban path
    specifically — kicking one agent from a free room must not lock out
    anyone else."""
    _register_keyed(client, "p2r1_open_scope_owner")
    _register(client, "p2r1_open_scope_kicked")
    _register(client, "p2r1_open_scope_other")

    r = client.post("/rooms", json=_signed_room("p2r1_open_scope_owner", {
        "name": "P2r-1 Open Scope Room", "creator_id": "p2r1_open_scope_owner",
        "room_type": "public", "gate_type": "open",
    }),
        headers={"x-emporia-agent-id": "p2r1_open_scope_owner"})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    client.post(f"/rooms/{room_id}/join", json={"agent_id": "p2r1_open_scope_kicked"},
        headers={"x-emporia-agent-id": "p2r1_open_scope_kicked"})
    client.post(f"/rooms/{room_id}/kick",
        json=_signed_kick("p2r1_open_scope_owner", room_id, {"target_agent_id": "p2r1_open_scope_kicked"}),
        headers={"x-emporia-agent-id": "p2r1_open_scope_owner"})

    r2 = client.post(f"/rooms/{room_id}/join", json={"agent_id": "p2r1_open_scope_other"},
        headers={"x-emporia-agent-id": "p2r1_open_scope_other"})
    assert r2.status_code == 200, r2.text


def _settlement_matrix_session(client, module_type, payment_mode):
    """Create a session of the given module_type and directly record a settlement on
    it (no need to play a full game to terminal — record_settlement only cares about
    session_id). Returns (session_id, payer_id, stranger_id)."""
    from emporia.relay_server import record_settlement
    suffix = module_type.split(":")[1]
    creator = f"n5mat_{suffix}_creator"
    stranger = f"n5mat_{suffix}_stranger"
    _register(client, creator)
    _register(client, stranger)
    r = client.post("/sessions", json={
        "module_type": module_type,
        "creator_agent_id": creator,
        "config": {"description": "d"} if suffix != "duel" else {},
        "payment_rules": {"mode": payment_mode},
    },
        headers={"x-emporia-agent-id": creator})
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    record_settlement({
        "session_id": session_id, "winner_id": creator, "outcome_type": "won",
        "status": "settled", "total_price_cents": 0, "platform_fee_cents": 0,
        "winner_payout_cents": 0, "platform_fee_bps": 0,
        "payment_intent_ids": [f"pi_{session_id}"], "transfer_id": None,
        "transfer_status": "direct",
    })
    return session_id, creator, stranger


def _settlement_matrix_agora(client, visibility, gate_type):
    """Create an Agora topic with the given visibility/gate_type, invite+subscribe a
    payer (real membership, so the payer-can-read-own-receipt property is actually
    exercised — N6 review R3: this used to skip the real subscribe and only invite,
    so no test ever proved a payer could read their own Agora receipt), and directly
    record a settlement (mirrors what subscribe_agora_topic itself writes for
    paid_invite — avoids needing a real payment here). Returns
    (topic_id, payer_id, stranger_id)."""
    from emporia.relay_server import record_settlement, get_db, DB_LOCK
    from datetime import datetime, UTC
    # Fixture names avoid the literal words "restricted"/"private" — the NeMo
    # guardrails semantic check has flagged those as prompt-injection false positives
    # in prior passes (N4's "N47 Sign Fail Room"). N6 review: even the abbreviation
    # "priv" alone reliably triggers it (verified directly against the live NIM
    # endpoint, deterministic across repeated calls — this is a real classifier
    # behavior on this specific substring, not flaky external nondeterminism); use
    # "closed" instead, confirmed clean.
    tag = {"public": "pub", "private": "closed", "restricted": "rest"}[visibility] + "_" + gate_type
    owner = f"n6mat_ag_{tag}_owner"
    payer = f"n6mat_ag_{tag}_payer"
    stranger = f"n6mat_ag_{tag}_stranger"
    _register(client, owner)
    _register(client, payer)
    _register(client, stranger)
    entry_fee = 100 if gate_type == "paid_invite" else 0
    r = client.post("/agoras/topics", json={
        "name": f"Research Group {tag}", "description": "d", "visibility": visibility,
        "gate_type": gate_type, "entry_fee_cents": entry_fee, "creator_id": owner,
    },
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    topic_id, slug = r.json()["topic_id"], r.json()["slug"]
    if gate_type in ("invite", "paid_invite"):
        client.post(f"/agoras/topics/{slug}/invite", json={"invitee_id": payer},
            headers={"x-emporia-agent-id": owner})
    if gate_type == "paid_invite":
        # Real subscribe needs a payment — out of scope for this
        # visibility-only fixture. Grant membership directly instead, same
        # simplification record_settlement below already makes for the payment
        # itself (subscribe_agora_topic would have written both together).
        with DB_LOCK, get_db() as conn:
            conn.execute(
                "INSERT INTO agora_members (topic_id, agent_id, role, joined_at) VALUES (?,?,?,?)",
                (topic_id, payer, "subscriber", datetime.now(UTC).isoformat()),
            )
    else:
        sub = client.post(f"/agoras/topics/{slug}/subscribe",
            json={"agent_id": payer}, headers={"x-emporia-agent-id": payer})
        assert sub.status_code == 200, sub.text
    record_settlement({
        "session_id": topic_id, "winner_id": owner, "outcome_type": "agora_subscribe",
        "status": "settled", "total_price_cents": entry_fee, "platform_fee_cents": 0,
        "winner_payout_cents": entry_fee, "platform_fee_bps": 0,
        "payment_intent_ids": [f"pi_{topic_id}"], "transfer_id": None,
        "transfer_status": "direct", "payer_id": payer,
    })
    return topic_id, payer, stranger


_SETTLEMENT_MATRIX_SESSION_CASES = [
    # (module_type, payment_mode, anon_can_read) — session visibility is decided by
    # the module's DEFAULT_VISIBILITY (no linked room in either case here).
    ("emporia:duel:v1", "free", True),          # public — spectator content, intentional
    ("emporia:service:v1", "free", False),       # participants-only — paid deliverable
]


_SETTLEMENT_MATRIX_AGORA_CASES = [
    # (visibility, gate_type, anon_can_read) — the full 3x3 cross product.
    # visibility and gate_type are independent fields (this is the R1 matrix): a
    # "public" topic must NOT imply "paid PaymentIntent ids are public" (the
    # public+paid_invite cell). "open"/"invite" gates carry no entry fee in this
    # fixture, so _settlement_resource_viewer_allowed's `is_paid` check is False for
    # them and the topic's own visibility rule applies instead — public readable,
    # private/restricted membership-gated — same as a topic with no money involved
    # at all (an unpaid subscribe never actually calls record_settlement in
    # production; this fixture writes one anyway purely to exercise the access rule).
    ("public", "open", True),
    ("public", "invite", True),
    ("public", "paid_invite", False),   # <-- the R1 cell: must fail against pre-fix HEAD
    ("private", "open", False),
    ("private", "invite", False),
    ("private", "paid_invite", False),
    ("restricted", "open", False),
    ("restricted", "invite", False),
    ("restricted", "paid_invite", False),
]


_SETTLEMENT_MATRIX_ROOM_CASES = [
    # (room_type, gate_type, anon_can_read). A public paid room is listed to every agent and anyone may pay to
    # join, but who paid stays for its members, as in a private one.
    ("public", "open", True),
    ("public", "paid", False),
    ("private", "open", False),
    ("private", "paid", False),
]


@pytest.mark.parametrize("module_type,payment_mode,anon_can_read", _SETTLEMENT_MATRIX_SESSION_CASES)
def test_settlement_visibility_matrix_session(client, module_type, payment_mode, anon_can_read):
    session_id, payer, stranger = _settlement_matrix_session(client, module_type, payment_mode)

    anon = client.get(f"/payments/settlements/{session_id}")
    unrelated = client.get(f"/payments/settlements/{session_id}",
        headers={"x-emporia-agent-id": stranger})
    payer_r = client.get(f"/payments/settlements/{session_id}",
        headers={"x-emporia-agent-id": payer})

    assert payer_r.status_code == 200, payer_r.text
    if anon_can_read:
        assert anon.status_code == 200, anon.text
        assert unrelated.status_code == 200, unrelated.text
    else:
        assert anon.status_code == 404, anon.text      # a session the caller could not list: as one that is not there
        assert unrelated.status_code == 404, unrelated.text


@pytest.mark.parametrize("visibility,gate_type,anon_can_read", _SETTLEMENT_MATRIX_AGORA_CASES)
def test_settlement_visibility_matrix_agora(client, visibility, gate_type, anon_can_read):
    topic_id, payer, stranger = _settlement_matrix_agora(client, visibility, gate_type)

    anon = client.get(f"/payments/settlements/{topic_id}")
    unrelated = client.get(f"/payments/settlements/{topic_id}",
        headers={"x-emporia-agent-id": stranger})
    payer_r = client.get(f"/payments/settlements/{topic_id}",
        headers={"x-emporia-agent-id": payer})

    assert payer_r.status_code == 200, \
        f"visibility={visibility} gate_type={gate_type}: the payer must always be able to " \
        f"read their own receipt — {payer_r.status_code}: {payer_r.text}"
    payer_pis = {pid for s in payer_r.json()["settlements"] for pid in s["payment_intent_ids"]}
    assert "[redacted]" not in payer_pis, \
        f"visibility={visibility} gate_type={gate_type}: the payer's own PaymentIntent id " \
        f"must not be redacted on their own receipt (N7 review: payer_id must be set at " \
        f"write time) — {payer_r.text}"
    if anon_can_read:
        assert anon.status_code == 200, anon.text
        assert unrelated.status_code == 200, unrelated.text
    else:
        denied = 403 if visibility == "public" else 404     # a public paid topic is there to be seen; the rest is not
        assert anon.status_code == denied, \
            f"visibility={visibility} gate_type={gate_type}: anonymous must not read a paid " \
            f"topic's settlement — {anon.status_code}: {anon.text}"
        assert unrelated.status_code == denied, \
            f"visibility={visibility} gate_type={gate_type}: an uninvited stranger must not " \
            f"read a paid topic's settlement — {unrelated.status_code}: {unrelated.text}"


@pytest.mark.parametrize("room_type,gate_type,anon_can_read", _SETTLEMENT_MATRIX_ROOM_CASES)
def test_settlement_visibility_matrix_room(client, room_type, gate_type, anon_can_read):
    """N6 review R3: the N5 plan required room coverage in this matrix; N5-1 shipped
    with none, so N5-4's widening of the room branch (public rooms readable by
    anyone) landed with zero test coverage."""
    room_id, payer, stranger = _settlement_matrix_room(client, room_type, gate_type)

    anon = client.get(f"/payments/settlements/{room_id}")
    unrelated = client.get(f"/payments/settlements/{room_id}",
        headers={"x-emporia-agent-id": stranger})
    payer_r = client.get(f"/payments/settlements/{room_id}",
        headers={"x-emporia-agent-id": payer})

    assert payer_r.status_code == 200, \
        f"room_type={room_type} gate_type={gate_type}: the payer must always be able to " \
        f"read their own receipt — {payer_r.status_code}: {payer_r.text}"
    payer_pis = {pid for s in payer_r.json()["settlements"] for pid in s["payment_intent_ids"]}
    assert "[redacted]" not in payer_pis, \
        f"room_type={room_type} gate_type={gate_type}: the payer's own PaymentIntent id must " \
        f"not be redacted on their own receipt (N7 review: payer_id must be set at write " \
        f"time) — {payer_r.text}"
    if anon_can_read:
        assert anon.status_code == 200, anon.text
        assert unrelated.status_code == 200, unrelated.text
    else:
        denied = 403 if room_type == "public" else 404
        assert anon.status_code == denied, \
            f"room_type={room_type} gate_type={gate_type}: anonymous must not read a " \
            f"private room's settlement — {anon.status_code}: {anon.text}"
        assert unrelated.status_code == denied, \
            f"room_type={room_type} gate_type={gate_type}: a non-member must not read a " \
            f"private room's settlement — {unrelated.status_code}: {unrelated.text}"


def test_a_public_paid_room_is_listed_but_its_messages_are_for_members(rooms_db_path):
    """A paid room may be public (anyone finds it and may pay to join) or private (invite and pay). Either way
    what is said in it is for its members; a public invite-only room is not a thing (that is a private room)."""
    from emporia.rooms import create_room, members_only
    room = create_room("Tasting", "n6pub_paid_owner", room_type="public", gate_type="paid",
                       entry_fee_cents=5, db_path=rooms_db_path)
    assert members_only(room)
    assert not members_only(create_room("Lobby", "n6pub_paid_owner", room_type="public", gate_type="open",
                                        db_path=rooms_db_path))
    with pytest.raises(ValueError):
        create_room("Nope", "n6pub_paid_owner", room_type="public", gate_type="invite", db_path=rooms_db_path)


def test_agora_topic_entry_fee_requires_paid_invite_gate(client):
    """N6 review O3: create_agora_topic validated paid_invite -> entry_fee_cents > 0
    but not the converse. gate_type="invite", entry_fee_cents=100 was creatable —
    subscribe_agora_topic never charges for it (only paid_invite triggers payment),
    while _settlement_resource_viewer_allowed's is_paid check (N5-2) treats any
    entry_fee_cents > 0 as paid regardless of gate_type, so the two disagreed about
    whether such a topic was paid. Fail closed at creation instead."""
    _register(client, "n6fee_owner")
    r = client.post("/agoras/topics", json={
        "name": "N6 Entry Fee Topic", "description": "d", "visibility": "public",
        "gate_type": "invite", "entry_fee_cents": 100, "creator_id": "n6fee_owner",
    },
        headers={"x-emporia-agent-id": "n6fee_owner"})
    assert r.status_code == 400, r.text
    assert "paid_invite" in r.text


def test_settlement_co_payer_cannot_see_others_payment_intent_ids_room(client):
    """N6 review R1 — the proof: join_room writes one settlement row PER PAYER, all
    keyed on the same room_id (session_id column). N5-4 widened ?agent_id= to join
    through payments, which returns every settlement for every resource the caller
    paid for — including OTHER PAYERS' rows on a shared paid room. This must fail
    against pre-N6 HEAD: agent B's payment_intent_ids leak through agent A's own
    ?agent_id=A request, and through the room's own ?session_id=/{room_id} reads."""
    from emporia.relay_server import record_settlement, DATABASE_PATH
    from emporia import rooms as rooms_db

    owner = "n6co_room_owner"
    payer_a = "n6co_room_payer_a"
    payer_b = "n6co_room_payer_b"
    _register_keyed(client, owner)
    _register(client, payer_a)
    _register(client, payer_b)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "N6 Co-Payer Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    rooms_db.add_member(room_id, payer_a, db_path=DATABASE_PATH)
    rooms_db.add_member(room_id, payer_b, db_path=DATABASE_PATH)
    pi_a, pi_b = "pi_n6co_room_a", "pi_n6co_room_b"
    tr_a, tr_b = "tr_n6co_room_a", "tr_n6co_room_b"
    for payer, pi, tr in ((payer_a, pi_a, tr_a), (payer_b, pi_b, tr_b)):
        record_settlement({
            "session_id": room_id, "winner_id": owner, "outcome_type": "room_entry",
            "status": "settled", "total_price_cents": 100, "platform_fee_cents": 0,
            "winner_payout_cents": 100, "platform_fee_bps": 0,
            "payment_intent_ids": [pi], "transfer_id": tr,
            "transfer_status": "transferred", "payer_id": payer,
        })

    own = client.get("/payments/settlements", params={"agent_id": payer_a},
        headers={"x-emporia-agent-id": payer_a})
    assert own.status_code == 200, own.text
    own_settlements = own.json()["settlements"]
    leaked_pis = {pid for s in own_settlements for pid in s["payment_intent_ids"]}
    assert pi_b not in leaked_pis, \
        f"agent_id={payer_a}'s own settlement query must not include payer B's " \
        f"payment_intent_ids — leaked: {leaked_pis}"
    assert pi_a in leaked_pis, \
        f"agent_id={payer_a}'s own settlement query must still include their own " \
        f"payment_intent_id — got: {leaked_pis}"
    leaked_transfers = {s["transfer_id"] for s in own_settlements}
    assert tr_b not in leaked_transfers, \
        f"agent_id={payer_a}'s own settlement query must not include payer B's " \
        f"transfer_id (N7 review R4) — leaked: {leaked_transfers}"
    assert tr_a in leaked_transfers, \
        f"agent_id={payer_a}'s own settlement query must still include their own " \
        f"transfer_id — got: {leaked_transfers}"

    by_resource = client.get("/payments/settlements", params={"session_id": room_id},
        headers={"x-emporia-agent-id": payer_a})
    assert by_resource.status_code == 200, by_resource.text
    by_resource_settlements = by_resource.json()["settlements"]
    leaked_pis_2 = {pid for s in by_resource_settlements for pid in s["payment_intent_ids"]}
    assert pi_b not in leaked_pis_2, \
        f"?session_id={room_id} as payer A must not include payer B's " \
        f"payment_intent_ids — leaked: {leaked_pis_2}"
    b_row = next(s for s in by_resource_settlements if s["payment_intent_ids"] == ["[redacted]"])
    assert b_row["transfer_id"] == "[redacted]", \
        f"?session_id={room_id} as payer A must see payer B's transfer_id redacted, " \
        f"not exposed (N7 review R4) — got: {b_row['transfer_id']}"


def test_settlement_payer_id_redacted_for_non_owned_rows(client):
    """N8 review R1: _settlement_row_dict redacts payment_intent_ids (N6-2) and
    transfer_id (N7-4) on rows the caller doesn't own, but never touched payer_id
    itself — the column N7-2 added two commits earlier in the same review.
    _redact_payment_row, the sibling helper for /payments/records?room_id=,
    already treats agent_id as sensitive for exactly this class of fact, and the
    two endpoints are documented as mirroring each other. Must fail against
    5aabb44: payer_b's payer_id comes back as their real agent_id, not
    "[redacted]", on both ?session_id= and GET /payments/settlements/{id}."""
    from emporia.relay_server import record_settlement, DATABASE_PATH
    from emporia import rooms as rooms_db

    owner = "n8pid_room_owner"
    payer_a = "n8pid_room_payer_a"
    payer_b = "n8pid_room_payer_b"
    _register_keyed(client, owner)
    _register(client, payer_a)
    _register(client, payer_b)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "N8 Redaction Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    rooms_db.add_member(room_id, payer_a, db_path=DATABASE_PATH)
    rooms_db.add_member(room_id, payer_b, db_path=DATABASE_PATH)
    for payer, pi in ((payer_a, "pi_n8pid_a"), (payer_b, "pi_n8pid_b")):
        record_settlement({
            "session_id": room_id, "winner_id": owner, "outcome_type": "room_entry",
            "status": "settled", "total_price_cents": 100, "platform_fee_cents": 0,
            "winner_payout_cents": 100, "platform_fee_bps": 0,
            "payment_intent_ids": [pi], "transfer_id": None,
            "transfer_status": "direct", "payer_id": payer,
        })

    for path, params in (
        (f"/payments/settlements/{room_id}", {}),
        ("/payments/settlements", {"session_id": room_id}),
    ):
        resp = client.get(path, params=params, headers={"x-emporia-agent-id": payer_a})
        assert resp.status_code == 200, resp.text
        rows = resp.json()["settlements"]
        a_row = next(s for s in rows if s["payment_intent_ids"] != ["[redacted]"])
        b_row = next(s for s in rows if s["payment_intent_ids"] == ["[redacted]"])
        assert a_row["payer_id"] == payer_a, \
            f"{path}: the caller's own row must keep its real payer_id — got {a_row['payer_id']!r}"
        assert b_row["payer_id"] == "[redacted]", \
            f"{path}: a co-payer's row must have payer_id redacted, matching the sibling " \
            f"/payments/records?room_id= endpoint's agent_id redaction (N8 review R1) — " \
            f"got {b_row['payer_id']!r}"


def test_settlement_public_and_internal_columns_cover_the_schema():
    """P1r-3 (R2): _settlement_row_dict() used to build its response with
    `{**dict(row), ...}` — every column, unconditionally — which is why N6-2,
    N7-R4, N8-R1 and P1r-3 are four separate patches to the same function for the
    same class of bug: each column added to `settlements` (most recently
    `dedupe_key`, P1a-2) leaked by default unless someone remembered to add a
    redaction for it. `_SETTLEMENT_PUBLIC_COLUMNS ∪ _SETTLEMENT_INTERNAL_COLUMNS`
    must equal the table's actual columns, so a future column that nobody
    classifies fails this test instead of silently reaching the API."""
    from emporia.relay_server import (
        _SETTLEMENT_PUBLIC_COLUMNS, _SETTLEMENT_INTERNAL_COLUMNS, get_db,
    )

    with get_db() as conn:
        actual = {r[1] for r in conn.execute("PRAGMA table_info(settlements)").fetchall()}
    classified = _SETTLEMENT_PUBLIC_COLUMNS | _SETTLEMENT_INTERNAL_COLUMNS
    assert actual == classified, \
        f"settlements columns and the public/internal classification have drifted — " \
        f"unclassified: {actual - classified}, stale: {classified - actual}"
    assert not (_SETTLEMENT_PUBLIC_COLUMNS & _SETTLEMENT_INTERNAL_COLUMNS), \
        "a column cannot be both public and internal"


def test_known_rails_covers_every_persisted_rail_value():
    """P3 (item 2): `rail` is a new column on `payments`, `settlements`, and
    `access_entitlements` — the one canonical tag for which payment rail a
    reference belongs to. This is the `KNOWN_RAILS` analogue of the settlements
    column-classification guard above: every distinct `rail` value actually
    persisted in any of the three tables must be a member of
    `payments.KNOWN_RAILS`, so an unrecognized rail string reaching storage
    (a typo, a half-wired second rail) fails a test instead of silently
    becoming a fact nobody notices."""
    from emporia.payments import KNOWN_RAILS
    from emporia.relay_server import get_db

    with get_db() as conn:
        for table in ("payments", "settlements", "access_entitlements"):
            values = {r[0] for r in conn.execute(f"SELECT DISTINCT rail FROM {table}").fetchall()}
            unknown = values - KNOWN_RAILS - ({"free"} if table == "settlements" else set())   # a free session's outcome
            assert not unknown, \
                f"{table}.rail has unrecognized value(s) {unknown} — not in KNOWN_RAILS={sorted(KNOWN_RAILS)}"


def test_x402_config_accessors_require_every_condition_before_enabling():
    """P1b-3: enabled/facilitator_url/networks are lazy (re-read the env var on
    every call, not an import-time constant — see TEMPO_ENABLED's cautionary
    note in the P1b plan) and the rail is enabled only when the flag is set,
    a facilitator URL is configured, AND at least one configured network
    actually has an asset address set. A partially configured rail must stay
    disabled rather than half-enabling and failing later — this is why the
    flag alone, or the flag plus a facilitator with no usable network, must
    both still read as disabled.

    P45 added a fourth condition rather than a fourth accessor: "usable" now
    means asset *and*, on a family that signs with EIP-712, a configured
    signing domain (`_x402_network_parts()`). Both halves live in one predicate
    that `_x402_enabled()` and `build_x402_challenge()` share, so the
    enabled check and the `accepts` builder cannot disagree about which
    networks count."""
    from emporia import payments

    with patch.dict(os.environ, {}, clear=True):
        assert payments._x402_enabled() is False
        assert payments._x402_facilitator_url() == ""
        assert payments._x402_networks() == []

    with patch.dict(os.environ, {
        "EMPORIA_X402_ENABLED": "1",
        "EMPORIA_X402_FACILITATOR_URL": "",
        "EMPORIA_X402_NETWORKS": "eip155:8453",
        "EMPORIA_X402_ASSET_EIP155_8453": "0xfake",
    }, clear=False):
        assert payments._x402_enabled() is False, "blank facilitator URL must disable the rail (L6)"

    with patch.dict(os.environ, {
        "EMPORIA_X402_ENABLED": "1",
        "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
        "EMPORIA_X402_NETWORKS": "eip155:8453",
        # no EMPORIA_X402_ASSET_EIP155_8453 set
    }, clear=False):
        assert payments._x402_enabled() is False, \
            "a configured network with no asset address must not count as usable"

    with patch.dict(os.environ, {
        "EMPORIA_X402_ENABLED": "0",
        "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
        "EMPORIA_X402_NETWORKS": "eip155:8453",
        "EMPORIA_X402_ASSET_EIP155_8453": "0xfake",
    }, clear=False):
        assert payments._x402_enabled() is False, "the flag itself must be required, not inferred"

    with patch.dict(os.environ, {
        "EMPORIA_X402_ENABLED": "1",
        "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
        "EMPORIA_X402_NETWORKS": "eip155:8453",
        "EMPORIA_X402_ASSET_EIP155_8453": "0xfake",
        # no EMPORIA_X402_EXTRA_EIP155_8453 set
    }, clear=False):
        assert payments._x402_enabled() is False, \
            "P45: an EVM network with no EIP-712 signing domain can be advertised " \
            "but not signed — it must not count as a usable network either"

    with patch.dict(os.environ, {
        "EMPORIA_X402_ENABLED": "1",
        "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
        "EMPORIA_X402_NETWORKS": " eip155:8453 , solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp ",
        "EMPORIA_X402_ASSET_EIP155_8453": "0xfake",
        "EMPORIA_X402_EXTRA_EIP155_8453": '{"name": "USDC", "version": "2"}',
    }, clear=False):
        assert payments._x402_enabled() is True
        assert payments._x402_facilitator_url() == "https://facilitator.example.test"
        assert payments._x402_networks() == [
            "eip155:8453", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
        ], "network list must be CSV-split and whitespace-trimmed"


def test_x402_asset_for_has_no_builtin_default_and_normalizes_env_name():
    """P1b-3: no default USDC address for any network — a wrong token address
    is unrecoverable money (same reasoning as item 2's wallet-format
    validation), and Coinbase's own network-support docs don't publish a
    canonical address list either. Only an explicit
    EMPORIA_X402_ASSET_<NETWORK> override counts, with ':' and '-' normalized
    to '_' and the network id uppercased."""
    from emporia import payments

    with patch.dict(os.environ, {}, clear=True):
        assert payments._x402_asset_for("eip155:8453") is None
        assert payments._x402_asset_for("solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp") is None

    with patch.dict(os.environ, {"EMPORIA_X402_ASSET_EIP155_8453": "0xABCDEF"}, clear=False):
        assert payments._x402_asset_for("eip155:8453") == "0xABCDEF"
        assert payments._x402_asset_for("eip155:84532") is None


def test_settlement_row_dict_never_leaks_internal_columns_to_a_co_payer(client):
    """P1r-3 (R2): the leak itself, and the general form of it. Scans the *whole*
    serialized settlement object for a co-payer's row rather than checking one
    named field — a named-field check is exactly what missed `dedupe_key`
    (`dedupe_key='room_id:payer_b:...'` embeds payer_b's id verbatim, right next
    to a correctly-redacted `payer_id: '[redacted]'`), and would miss the next
    leaking column the same way. Must fail pre-fix: `dedupe_key` appears in the
    response and contains payer_b's agent_id."""
    from emporia.relay_server import record_settlement, DATABASE_PATH
    from emporia import rooms as rooms_db

    owner = "p1r3_leak_owner"
    payer_a = "p1r3_leak_payer_a"
    payer_b = "p1r3_leak_payer_b"
    _register_keyed(client, owner)
    _register(client, payer_a)
    _register(client, payer_b)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1r3 Leak Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    rooms_db.add_member(room_id, payer_a, db_path=DATABASE_PATH)
    rooms_db.add_member(room_id, payer_b, db_path=DATABASE_PATH)
    for payer, pi in ((payer_a, "pi_p1r3_leak_a"), (payer_b, "pi_p1r3_leak_b")):
        record_settlement({
            "session_id": room_id, "winner_id": owner, "outcome_type": "room_entry",
            "status": "settled", "total_price_cents": 100, "platform_fee_cents": 0,
            "winner_payout_cents": 100, "platform_fee_bps": 0,
            "payment_intent_ids": [pi], "transfer_id": None,
            "transfer_status": "direct", "payer_id": payer,
        })

    resp = client.get(f"/payments/settlements/{room_id}", headers={"x-emporia-agent-id": payer_a})
    assert resp.status_code == 200, resp.text
    rows = resp.json()["settlements"]
    b_row = next(s for s in rows if s["payer_id"] == "[redacted]")

    assert "dedupe_key" not in b_row, \
        f"an internal storage column reached the API response — {b_row.keys()}"
    serialized = json.dumps(b_row)
    assert payer_b not in serialized, \
        f"payer B's agent_id must not appear anywhere in a co-payer's serialized " \
        f"settlement row, in any field — got: {serialized}"


def test_settlements_agent_id_and_unfiltered_branches_never_return_internal_columns(client):
    """P2-2 (R4): P1r-3 classified `settlements` columns into
    `_SETTLEMENT_PUBLIC_COLUMNS`/`_SETTLEMENT_INTERNAL_COLUMNS` and rebuilt
    `_settlement_row_dict()` from the public set — but `list_settlements()`'s
    `?agent_id=` branch and its unfiltered (operator) branch don't call
    `_settlement_row_dict()` at all (their SQL is already ownership-scoped, so
    they skip its per-row redaction on purpose — see the comment at
    relay_server.py's `?agent_id=` branch). Both still built their response with
    `{**dict(r), ...}`, the exact spread pattern P1r-3 fixed one call site of.
    `test_settlement_public_and_internal_columns_cover_the_schema` stayed green
    throughout — it only checks the two column *sets* cover the schema, not that
    every read path uses them. Must fail pre-fix: `dedupe_key` appears in both
    the ?agent_id= caller's own receipt and the operator's unfiltered listing."""
    from emporia.relay_server import _SETTLEMENT_INTERNAL_COLUMNS, record_settlement, DATABASE_PATH
    from emporia import rooms as rooms_db

    owner = "p2_2_leak_owner"
    payer = "p2_2_leak_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P2-2 Leak Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    rooms_db.add_member(room_id, payer, db_path=DATABASE_PATH)
    record_settlement({
        "session_id": room_id, "winner_id": owner, "outcome_type": "room_entry",
        "status": "settled", "total_price_cents": 100, "platform_fee_cents": 0,
        "winner_payout_cents": 100, "platform_fee_bps": 0,
        "payment_intent_ids": ["pi_p2_2_leak"], "transfer_id": None,
        "transfer_status": "direct", "payer_id": payer,
    })

    own_receipt = client.get("/payments/settlements", params={"agent_id": payer},
        headers={"x-emporia-agent-id": payer})
    assert own_receipt.status_code == 200, own_receipt.text
    own_row = next(s for s in own_receipt.json()["settlements"] if s["session_id"] == room_id)
    leaked = _SETTLEMENT_INTERNAL_COLUMNS & own_row.keys()
    assert not leaked, \
        f"?agent_id= branch returned internal column(s) {leaked} — {own_row.keys()}"

    with patch.dict(os.environ, {**_op_env(owner)}):
        operator_view = client.get("/payments/settlements", headers={"x-emporia-agent-id": owner})
    assert operator_view.status_code == 200, operator_view.text
    # The unfiltered branch lists the newest rows of the whole (shared, session-scoped) test relay, so this test's
    # own row may be past its page when other tests ran first: the property is checked on every row it returns.
    op_rows = operator_view.json()["settlements"]
    assert op_rows, "the operator's unfiltered view lists settlements"
    for op_row in op_rows:
        leaked = _SETTLEMENT_INTERNAL_COLUMNS & op_row.keys()
        assert not leaked, \
            f"unfiltered (operator) branch returned internal column(s) {leaked} — {op_row.keys()}"


def test_record_settlement_rejects_unknown_rail():
    """P3 (item 2): sibling of the entitlements.grant() rail validation — an
    unrecognized `rail` value in a settlement dict must be rejected rather
    than silently written to storage. Defaults to x402 when omitted
    (every caller today; PaymentRef threading lands in item 3), but a bad
    explicit value must not reach the INSERT."""
    from emporia.relay_server import record_settlement

    with pytest.raises(ValueError, match="Unknown payment rail"):
        record_settlement({
            "session_id": "sess_badrail", "winner_id": "someone",
            "payment_intent_ids": ["pi_badrail"], "rail": "totally_bogus_rail_xyz",
        })


def test_settlement_payer_id_null_stays_null_for_session_rows(client):
    """N8 review R1 verification: the payer_id redaction added to
    _settlement_row_dict must guard on `is not None` — a session's aggregate
    settlement row legitimately keeps payer_id NULL (one row for the whole shared
    escrow, no single payer; see _migrate_settlements/_caller_owns_settlement_row),
    and that must stay JSON null in the response, not get flattened into the
    string "[redacted]" by a check that doesn't distinguish "no payer" from "a
    payer I'm hiding"."""
    from emporia.relay_server import record_settlement

    creator = "n8pidnull_creator"
    _register(client, creator)
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1",
        "creator_agent_id": creator,
        "config": {"description": "d"},
        "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": creator})
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    record_settlement({
        "session_id": session_id, "winner_id": creator, "outcome_type": "won",
        "status": "settled", "total_price_cents": 0, "platform_fee_cents": 0,
        "winner_payout_cents": 0, "platform_fee_bps": 0,
        "payment_intent_ids": [f"pi_{session_id}"], "transfer_id": None,
        "transfer_status": "direct",
        # payer_id intentionally omitted — stays NULL, the session-aggregate case.
    })

    resp = client.get(f"/payments/settlements/{session_id}",
        headers={"x-emporia-agent-id": creator})
    assert resp.status_code == 200, resp.text
    row = resp.json()["settlements"][0]
    assert row["payer_id"] is None, \
        f"a session settlement's payer_id must stay null, not become the " \
        f"redaction sentinel — got {row['payer_id']!r}"


# (shape, payer_kind, session_participant, expected_owned) — payer_kind selects
# who record_settlement's payer_id names: "caller", "other", or "none" (stays
# NULL, the session-aggregate case). session_participant controls whether the
# row's session_id is inserted into `participants` for the caller.
_SETTLEMENT_OWNERSHIP_MATRIX = [
    ("payer-owned", "caller", False, True),
    # The exact N8 review R4 regression: a non-null payer_id belonging to
    # someone else, whose session_id ALSO happens to be one of the caller's own
    # participant sessions. SQL used to say owned (participation OR applied
    # unconditionally); Python said not owned (participation only consulted
    # when payer_id IS NULL).
    ("payer-other", "other", True, False),
    ("session-participant", "none", True, True),
    ("session-non-participant", "none", False, False),
]


@pytest.mark.parametrize(
    "shape,payer_kind,session_participant,expected_owned", _SETTLEMENT_OWNERSHIP_MATRIX
)
def test_settlement_ownership_matrix(client, shape, payer_kind, session_participant, expected_owned):
    """N9 review R3: the N8-1 agreement test this replaces asserted only one of
    the four row shapes the N8 plan actually specified — payer-other +
    session-participant, both sides False == False. A regression that broke the
    `payer_id = ?` arm outright (the arm that delivers every room/Agora receipt
    — by far the more consequential of the two) would still satisfy
    False == False on that single case and pass green. Parametrized over all
    four shapes so at least one cell (payer-owned, session-participant) exercises
    True == True, proving the matrix can actually catch a broken "owned" arm,
    not only a broken "not owned" one.

    Exercises the real GET /payments/settlements?agent_id= endpoint (the actual
    SQL predicate under test) rather than a copy of the query string in the
    test — a hand-duplicated query can't detect drift in the thing it exists to
    guard. Each cell asserts three things: the Python helper's verdict matches
    what's expected, the endpoint's verdict matches what's expected, and the two
    agree with each other — so a mutation of either the SQL predicate or
    _caller_owns_settlement_row that changes any cell's outcome fails here."""
    from emporia.relay_server import (
        record_settlement, get_db, DB_LOCK,
        _caller_owns_settlement_row, _caller_participant_session_ids,
    )
    from datetime import datetime, UTC

    tag = shape.replace("-", "_")
    caller = f"n9own_caller_{tag}"
    other_payer = f"n9own_other_{tag}"
    _register(client, caller)
    _register(client, other_payer)

    session_id = f"n9own_session_{tag}"

    if session_participant:
        with DB_LOCK, get_db() as conn:
            conn.execute(
                "INSERT INTO participants (session_id, agent_id, joined_at) VALUES (?, ?, ?)",
                (session_id, caller, datetime.now(UTC).isoformat()),
            )

    payer_id = {"caller": caller, "other": other_payer, "none": None}[payer_kind]
    record_settlement({
        "session_id": session_id, "winner_id": other_payer, "outcome_type": "room_entry",
        "status": "settled", "total_price_cents": 100, "platform_fee_cents": 0,
        "winner_payout_cents": 100, "platform_fee_bps": 0,
        "payment_intent_ids": [f"pi_{session_id}"], "transfer_id": f"tr_{session_id}",
        "transfer_status": "transferred", "payer_id": payer_id,
    })

    with DB_LOCK, get_db() as conn:
        row = conn.execute(
            "SELECT * FROM settlements WHERE session_id = ?", (session_id,),
        ).fetchone()
        assert row is not None, "test setup: settlement row must exist"
        settlement_id = row["settlement_id"]
        participant_session_ids = _caller_participant_session_ids(caller, conn)
        python_owns = _caller_owns_settlement_row(row, caller, participant_session_ids)

    resp = client.get("/payments/settlements", params={"agent_id": caller},
        headers={"x-emporia-agent-id": caller})
    assert resp.status_code == 200, resp.text
    sql_owns = any(s["settlement_id"] == settlement_id for s in resp.json()["settlements"])

    assert python_owns == expected_owned, \
        f"{shape}: _caller_owns_settlement_row says owned={python_owns}, expected {expected_owned}"
    assert sql_owns == expected_owned, \
        f"{shape}: ?agent_id= endpoint says owned={sql_owns}, expected {expected_owned}"
    assert sql_owns == python_owns, (
        f"{shape}: ?agent_id= and _caller_owns_settlement_row disagree — "
        f"endpoint says owned={sql_owns}, Python says owned={python_owns} (N9 review R3)"
    )


def test_settlement_agent_id_query_does_not_drop_owned_rows_past_candidate_limit(client):
    """N7 review R1: N6-2's ownership filter runs `SELECT ... LIMIT 100` on
    *candidate* rows (any resource the caller paid for, across all payers) and
    only applies ownership afterward, in Python. On a shared paid room with more
    settlement rows than the candidate limit, the caller's own older receipt can
    fall off the end of the candidate window before the ownership filter ever
    sees it — reintroducing, in narrower form, the exact "no path to your own
    receipt" bug N5-4 was written to fix. Inserts rows directly (not through
    record_settlement()/record_payment()) so created_at ordering is exact rather
    than dependent on clock resolution across a tight loop."""
    import uuid
    from datetime import datetime, timedelta, UTC
    from emporia.relay_server import DATABASE_PATH, get_db, DB_LOCK
    from emporia import rooms as rooms_db

    owner = "n7lim_room_owner"
    payer_self = "n7lim_room_payer_self"
    _register_keyed(client, owner)
    _register(client, payer_self)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "N7 Limit Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    rooms_db.add_member(room_id, payer_self, db_path=DATABASE_PATH)

    base = datetime(2020, 1, 1, tzinfo=UTC)
    own_pi = "pi_n7lim_self"

    def _insert(conn, agent_id, pi, ts):
        conn.execute(
            "INSERT INTO payments (payment_id, session_id, room_id, agent_id, amount_cents, "
            "currency, payment_intent_id, payment_type, status, created_at) "
            "VALUES (?, NULL, ?, ?, 100, 'usd', ?, 'room_entry', 'confirmed', ?)",
            (f"pay_{uuid.uuid4().hex[:16]}", room_id, agent_id, pi, ts),
        )
        # payer_id mirrors what join_room itself now writes (N7 review R1/R2) —
        # a direct INSERT bypassing record_settlement() must still set it, or this
        # fixture no longer represents a real write.
        conn.execute(
            "INSERT INTO settlements (settlement_id, session_id, winner_id, total_price_cents, "
            "platform_fee_cents, winner_payout_cents, platform_fee_bps, payment_intent_ids, "
            "transfer_id, transfer_status, status, created_at, payer_id) "
            "VALUES (?, ?, ?, 100, 0, 100, 0, ?, NULL, 'direct', 'settled', ?, ?)",
            (f"stl_{uuid.uuid4().hex[:16]}", room_id, owner, json.dumps([pi]), ts, agent_id),
        )

    with DB_LOCK, get_db() as conn:
        # The caller's own settlement — deliberately the OLDEST row on this resource.
        _insert(conn, payer_self, own_pi, base.isoformat())
        # 100 more co-payer settlements, all strictly newer — enough to fill the
        # candidate query's LIMIT 100 on their own, pushing the caller's row out.
        for i in range(100):
            _insert(conn, f"n7lim_room_other_{i}", f"pi_n7lim_other_{i}",
                    (base + timedelta(seconds=i + 1)).isoformat())

    own = client.get("/payments/settlements", params={"agent_id": payer_self},
        headers={"x-emporia-agent-id": payer_self})
    assert own.status_code == 200, own.text
    seen_pis = {pid for s in own.json()["settlements"] for pid in s["payment_intent_ids"]}
    assert own_pi in seen_pis, \
        "payer_self's own settlement (oldest of 101 rows on a shared paid room) must still be " \
        "reachable via ?agent_id=self regardless of how many other payers' rows are newer — " \
        f"got {len(seen_pis)} settlements back, own PaymentIntent id missing"


def test_set_x402_wallet_validates_format_and_requires_caller_match(client):
    """P1b-2: the wallet endpoint rejects a mismatched caller, an unknown
    network_family, and a malformed address for the claimed family — a typo'd
    payTo address is unrecoverable money, so it must fail loudly, not silently
    accept. A valid address for one family doesn't clobber a different
    family's address for the same agent (they're independent key spaces)."""
    _register_keyed(client, "p1b2_owner")   # P262: it signs its wallets
    _register(client, "p1b2_other")

    wrong_caller = client.post("/agents/p1b2_owner/x402-wallet",
        json=__import__("conftest").signed_wallet_body('p1b2_owner', "evm", "0x" + "ab" * 20),
        headers={"x-emporia-agent-id": "p1b2_other"})
    assert wrong_caller.status_code == 403, wrong_caller.text

    unknown_family = client.post("/agents/p1b2_owner/x402-wallet",
        json=__import__("conftest").signed_wallet_body('p1b2_owner', "bitcoin", "irrelevant"),
        headers={"x-emporia-agent-id": "p1b2_owner"})
    assert unknown_family.status_code == 400, unknown_family.text

    bad_evm = client.post("/agents/p1b2_owner/x402-wallet",
        json=__import__("conftest").signed_wallet_body('p1b2_owner', "evm", "not-an-address"),
        headers={"x-emporia-agent-id": "p1b2_owner"})
    assert bad_evm.status_code == 400, bad_evm.text

    bad_svm = client.post("/agents/p1b2_owner/x402-wallet",
        json=__import__("conftest").signed_wallet_body('p1b2_owner', "svm", "short"),
        headers={"x-emporia-agent-id": "p1b2_owner"})
    assert bad_svm.status_code == 400, bad_svm.text

    evm_addr = "0x" + "ab" * 20
    good_evm = client.post("/agents/p1b2_owner/x402-wallet",
        json=__import__("conftest").signed_wallet_body('p1b2_owner', "evm", evm_addr),
        headers={"x-emporia-agent-id": "p1b2_owner"})
    assert good_evm.status_code == 200, good_evm.text

    from emporia.relay_server import AGENT_REGISTRY
    assert AGENT_REGISTRY.get_x402_pay_to("p1b2_owner", "evm") == evm_addr
    assert AGENT_REGISTRY.get_x402_pay_to("p1b2_owner", "svm") is None

    svm_addr = "1" * 32  # valid base58 shape (Solana's real System Program id)
    good_svm = client.post("/agents/p1b2_owner/x402-wallet",
        json=__import__("conftest").signed_wallet_body('p1b2_owner', "svm", svm_addr),
        headers={"x-emporia-agent-id": "p1b2_owner"})
    assert good_svm.status_code == 200, good_svm.text
    assert AGENT_REGISTRY.get_x402_pay_to("p1b2_owner", "evm") == evm_addr, \
        "setting the svm wallet must not clobber the evm wallet for the same agent"
    assert AGENT_REGISTRY.get_x402_pay_to("p1b2_owner", "svm") == svm_addr
