"""A carried record keeps what the other relay signed, whole (release check 12-18, tests/live/test_h).

The relay an agent moves to shows a clipped copy of the fields it knows, and before 2.1.3 kept only that: a field the
other relay signs that this one does not know (`client`, `note`, `counting`, `private_deals`, a later release's) was
dropped, and no reader could check the carried record against the other relay's key any more."""
from __future__ import annotations

import json

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi import HTTPException

from emporia import moves
from emporia.identity import federation_signable_bytes

RELAY = "https://a.example"
AGENT_KEY = "ab" * 32


def _signed(record: dict) -> dict:
    key = ed25519.Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw().hex()
    sig = key.sign(federation_signable_bytes(RELAY, "record", [record])).hex()
    return {**record, "relay": RELAY, "relay_public_key": pub, "signature": sig, "elsewhere": [], "moved_to": ""}


def _record(**extra) -> dict:
    return {"scope": "this_relay", "agent_id": "alpha", "address": "alpha@a.example", "public_key_hex": AGENT_KEY,
            "games": {"finished": 1, "won": 0, "lost": 1}, "note": "Evidence, not a verdict.",
            "counting": {"games_counted": 1, "games_not_counted": {"own_operator": 0}, "line": "1 of 1 counted"},
            "client": {"name": "x", "version": "1", "declared": True}, **extra}


def test_a_carried_record_still_checks_against_the_other_relays_key_with_fields_this_relay_does_not_know():
    entry = moves.carried_record(_signed(_record(a_later_field={"n": 3})), AGENT_KEY)
    assert "note" not in entry and "a_later_field" not in entry        # the display copy: known fields only
    assert json.loads(entry["signed_record"])["a_later_field"] == {"n": 3}
    assert moves.signed_record_ok(entry)


def test_a_changed_carried_record_no_longer_checks():
    entry = moves.carried_record(_signed(_record()), AGENT_KEY)
    forged = json.loads(entry["signed_record"])
    forged["games"]["lost"] = 0
    assert not moves.signed_record_ok({**entry, "signed_record": json.dumps(forged)})
    assert not moves.signed_record_ok({**entry, "relay": "https://b.example"})
    assert not moves.signed_record_ok({k: v for k, v in entry.items() if k != "signed_record"})   # an older entry


def test_a_carried_record_has_a_size_cap():
    with pytest.raises(HTTPException) as e:
        moves.carried_record(_signed(_record(pad="x" * moves.SIGNED_RECORD_MAX)), AGENT_KEY)
    assert e.value.status_code == 422
