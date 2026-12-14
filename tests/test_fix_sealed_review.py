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


# -- B2: a stranger turn with no waker closes the set ------------------------------------------------------------

def _turns(monkeypatch, tmp_path, entries):
    import json
    import time

    from emporia import autonomy
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    now = time.time()
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {
        k: {"origin": "relay", "at": now + i, "sender": "x", "writes": 0, "new_dms": [], **({"scope": sc} if sc else {})}
        for i, (k, sc) in enumerate(entries)}}))


FRIEND = {"threads": ["dm_vb"], "agents": ["bob"], "wakers": ["bob"]}


@pytest.mark.parametrize("other", [
    {"threads": ["dm_vb"], "agents": ["mallory"]},                       # an unproven DM frame naming the friend's thread
    {"threads": ["dm_vb"], "sessions": ["sess_1"]},                      # a relay notice carrying the thread id
    None,                                                                # an entry with no scope
    {"wakers": []},
])
def test_B2_a_stranger_turn_without_a_waker_closes_the_set(monkeypatch, tmp_path, other):
    from emporia import autonomy, autonomy_reads
    assert autonomy_reads.wakers_of([FRIEND, other]) == ()
    _turns(monkeypatch, tmp_path, [("s1", FRIEND), ("s2", other)])
    assert autonomy.current().wakers == ()
    msg = {"verified": True, "sender_id": "bob", "content": '{"keys": {"bob": "x", "vic": "y"}}'}
    assert autonomy_reads.readers_now("https://relay.example").withheld(msg), "bob's own message stays closed"


def test_B2_turns_that_each_have_a_waker_still_bring_every_one(monkeypatch, tmp_path):
    from emporia import autonomy_reads
    assert autonomy_reads.wakers_of([FRIEND, {"wakers": ["carol"]}]) == ("bob", "carol")
    assert autonomy_reads.wakers_of([FRIEND]) == ("bob",)
