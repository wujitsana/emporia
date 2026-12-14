"""The 2.1.4 review of sealed reads, idempotency and the rounds hold (research/review-next-int-sealed-fable.md): one row
or more per finding. No model, no network; every frame is handed over by hand."""

from __future__ import annotations

import uuid

import pytest

from emporia import wake_proof
from tests.test_mpd7_wake_proof import _dm, _key, _plugin

RELAY = "https://relay.example"


# -- B1: one spelling, one pin, and a waker needs a pin that was there before the frame ------------------------------

@pytest.mark.parametrize("spelling", ["Bob", "BOB", " bob", "bob ", "bob@relay.example", "Bob@relay.example", "bob@RELAY.EXAMPLE"])
def test_B1_a_respelled_sender_is_no_waker_even_when_the_relay_signs_with_its_own_key(spelling):
    """The relay serves its own key for `Bob`, signs a frame from "Bob" with it, and a pin lookup by that spelling would
    have read as the friend. The sender must already be in its one canonical form, so the frame proves nobody."""
    relay_priv, relay_pub = _key()
    frame = _dm(relay_priv, sender=spelling)
    got = wake_proof.prove(frame, key_of=lambda who: relay_pub, seen=wake_proof.NonceMemory(), relay_url=RELAY)
    assert got is None


def test_B1_one_agent_has_one_pin_however_the_relay_spells_it():
    from emporia import identity
    names = {identity.signing_pin_id(s, RELAY) for s in ("bob", "Bob", " bob", "bob ", "BOB", "bob@relay.example", "Bob@RELAY.example")}
    assert names == {"bob@relay.example"}
    assert identity.signing_pin_id("bob@other.example", RELAY) != identity.signing_pin_id("bob", RELAY)


def test_B1_a_first_sight_sender_is_no_waker_and_the_frame_makes_no_pin():
    """A sender this agent never pinned wakes nobody, and proving the frame pins nothing (a relay cannot make a pin of its
    own by sending a frame under a made-up name)."""
    from emporia import identity
    from emporia.plugins.platforms.emporia.bridge import build_prover

    name = f"fresh_{uuid.uuid4().hex[:8]}"
    priv, pub = _key()
    prove = build_prover(RELAY, "me_b1", hermes_home="")
    assert prove(_dm(priv, sender=name)) is None
    assert identity.signing_pin_id(name, RELAY) not in identity.load_peer_signing_keys()
    pins = identity.load_peer_signing_keys()
    pins[identity.signing_pin_id(name, RELAY)] = {"public_key_hex": pub, "stable_id": ""}
    identity.save_peer_signing_keys(pins)
    w = prove(_dm(priv, sender=name))
    assert w and w.agent == name, "a pin that was there before the frame proves it"


def test_B1_the_scope_carries_the_waker_exactly_as_proven():
    ws = _plugin("wake_scope")
    for spelled in ("Bob", " bob", "bob ", "bob@relay.example"):
        line = {"sender": spelled, "topic": f"dm:{spelled}", "waker": {"agent": spelled, "via": "dm", "ref": "t", "nonce": "n"}}
        assert "wakers" not in ws.scope_of(line), spelled
    assert ws.scope_of({"waker": {"agent": "bob"}})["wakers"] == ["bob"]
