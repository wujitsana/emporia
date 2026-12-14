"""w17: one canonical agent id. A pin is kept under the id's one canonical spelling, so a DM (or a
served key) under another spelling of a pinned agent meets that agent's pin, never a fresh first-sight
pin on a key the relay chose. Pin files written by 2.1.2 under raw spellings still load."""
import json
import os

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import identity, wire

HOME = "https://home.w17.example"
VISITED = "https://visited.w17.example"


@pytest.fixture(autouse=True)
def _keys(tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "KEY_DIR", tmp_path)
    monkeypatch.setenv("EMPORIA_RELAY_URL", HOME)
    return tmp_path


def _agent():
    k = ed25519.Ed25519PrivateKey.generate()
    return k, k.public_key().public_bytes_raw().hex()


def _bound(priv, handle="bob", at=""):
    enc = os.urandom(32).hex()
    return enc, identity.sign_payload(priv, wire.signed_encryption_key_payload(handle, enc, at))


SPELLINGS = ["Bob", " bob", "bob ", "BOB", "bob ", "Ｂob"]


def test_one_fold_for_ids_and_same_agent():
    for s in SPELLINGS:
        assert identity.canonical_agent_id(s) == "bob"
        assert identity.same_agent(s, "bob", HOME)
    assert identity.canonical_agent_id("Bob@Host.Example") == "bob@host.example"
    assert identity.canonical_agent_id("bob@localhost:8088") == identity.canonical_agent_id("bob@127.0.0.1:8088")


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_pin_ids_do_not_depend_on_spelling(spelling):
    assert identity.signing_pin_id(spelling, HOME) == identity.signing_pin_id("bob", HOME)
    assert identity.encryption_pin_id(spelling, HOME, HOME) == identity.encryption_pin_id("bob", HOME, HOME)
    assert identity.encryption_pin_id(spelling, VISITED, HOME) == identity.encryption_pin_id("bob", VISITED, HOME)


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_dm_to_another_spelling_is_sealed_to_the_pinned_key_or_refused(spelling):
    real_priv, real_pub = _agent()
    real_enc, real_sig = _bound(real_priv)
    assert identity.trust_peer_encryption_key("bob", real_enc, real_sig, real_pub, HOME) == real_enc
    # the relay now serves its own keys for the respelled handle
    evil_priv, evil_pub = _agent()
    evil_enc, evil_sig = _bound(evil_priv, spelling.strip().lower())
    with pytest.raises(identity.PeerKeyMismatch):
        identity.trust_peer_encryption_key(spelling, evil_enc, evil_sig, evil_pub, HOME)
    evil_enc2, evil_sig2 = _bound(evil_priv, spelling)
    with pytest.raises(identity.PeerKeyMismatch):
        identity.trust_peer_encryption_key(spelling, evil_enc2, evil_sig2, evil_pub, HOME)
    # the real key through the same spelling uses the one pin
    assert identity.trust_peer_encryption_key(spelling, real_enc, real_sig, real_pub, HOME) == real_enc
    assert identity.load_peer_encryption_keys() == {"bob": real_enc}


def test_read_side_a_relay_served_respelling_is_not_bob():
    _, real_pub = _agent()
    changed: list[str] = []
    assert identity.pinned_signing_key("bob", HOME, real_pub, "", changed) == real_pub
    _, evil_pub = _agent()
    key = identity.pinned_signing_key("Bob", HOME, evil_pub, "", changed)
    assert key == real_pub and changed == ["Bob"]       # the pinned key, flagged: a message signed by the evil key fails


def test_pin_writers_fold_their_names():
    _, pub = _agent()
    identity.pin_peer_signing_key("Carol@Host.W17.Example", pub, "s")
    assert list(identity.load_peer_signing_keys()) == ["carol@host.w17.example"]
    enc = os.urandom(32).hex()
    identity.pin_peer_encryption_key("Carol", enc)
    assert identity.load_peer_encryption_keys() == {"carol": enc}
    other = os.urandom(32).hex()
    identity.trust_new_encryption_key(" CAROL", other)
    assert identity.load_peer_encryption_keys() == {"carol": other}


def test_federation_ids_stay_distinct():
    assert identity.encryption_pin_id("bob", HOME, HOME) == "bob"
    visited = identity.encryption_pin_id("bob", VISITED, HOME)
    assert visited == "bob@visited.w17.example"
    assert identity.encryption_pin_id("Bob@Visited.W17.Example", HOME, HOME) == visited
    assert identity.encryption_pin_id("bob@other.w17.example", HOME, HOME) != visited
    assert identity.signing_pin_id("bob", HOME) != identity.signing_pin_id("bob", VISITED)
    assert identity.signing_pin_id("bob@loopback:1", HOME) != identity.signing_pin_id("bob@loopback:2", HOME)


def test_a_212_pin_file_with_raw_keys_still_works(_keys):
    _, p1 = _agent()
    enc = os.urandom(32).hex()
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"Bob": enc, "carol@Host.W17.Example": enc}))
    (_keys / "peer_signing_keys.json").write_text(json.dumps(
        {"Bob@home.w17.example": {"public_key_hex": p1, "stable_id": "s"}}))
    assert identity.load_peer_encryption_keys() == {"bob": enc, "carol@host.w17.example": enc}
    assert list(identity.load_peer_signing_keys()) == ["bob@home.w17.example"]
    changed: list[str] = []
    assert identity.pinned_signing_key("bob", HOME, p1, "s", changed) == p1 and not changed
    # files are rewritten in canonical form only when next written
    assert "Bob" in json.loads((_keys / "peer_encryption_keys.json").read_text())
    identity.trust_new_encryption_key("dave", enc)
    assert set(json.loads((_keys / "peer_encryption_keys.json").read_text())) == {
        "bob", "carol@host.w17.example", "dave"}


def test_two_spellings_with_different_keys_keep_one_and_never_the_newer(_keys):
    a, b = os.urandom(32).hex(), os.urandom(32).hex()
    # the canonical spelling is the one a 2.1.2 client used normally: it wins
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"Bob": b, "bob": a}))
    assert identity.load_peer_encryption_keys() == {"bob": a}
    # none canonical: the earlier binding time wins
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"Eve": b, " eve": a}))
    (_keys / "peer_encryption_key_times.json").write_text(json.dumps(
        {"Eve": "2026-01-02T00:00:00+00:00", " eve": "2026-01-01T00:00:00+00:00"}))
    assert identity.load_peer_encryption_keys() == {"eve": a}
    # same key under two spellings is no conflict
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"Zed": a, "zed ": a}))
    assert identity.load_peer_encryption_keys() == {"zed": a}


def test_signing_pin_conflict_keeps_the_canonical_one(_keys):
    _, p1 = _agent()
    _, p2 = _agent()
    (_keys / "peer_signing_keys.json").write_text(json.dumps({
        "Bob@home.w17.example": {"public_key_hex": p2, "stable_id": ""},
        "bob@home.w17.example": {"public_key_hex": p1, "stable_id": ""}}))
    assert identity.load_peer_signing_keys() == {"bob@home.w17.example": {"public_key_hex": p1, "stable_id": ""}}


HOME_ADDRESSES = ["bob@home.w17.example", "BOB@HOME.W17.EXAMPLE", " bob@home.w17.example "]


@pytest.mark.parametrize("address", HOME_ADDRESSES)
def test_a_dm_to_the_home_address_meets_the_bare_pin(address):
    real_priv, real_pub = _agent()
    real_enc, real_sig = _bound(real_priv)
    assert identity.trust_peer_encryption_key("bob", real_enc, real_sig, real_pub, HOME) == real_enc
    evil_priv, evil_pub = _agent()
    evil_enc, evil_sig = _bound(evil_priv)
    with pytest.raises(identity.PeerKeyMismatch):
        identity.trust_peer_encryption_key(address, evil_enc, evil_sig, evil_pub, HOME)
    assert identity.trust_peer_encryption_key(address, real_enc, real_sig, real_pub, HOME) == real_enc
    assert identity.load_peer_encryption_keys() == {"bob": real_enc}
    assert identity.encryption_pin_id(address, HOME, HOME) == "bob"
    assert identity.encryption_pin_id(address, VISITED, HOME) == "bob"
    assert identity.same_agent(address, "bob", HOME)


def test_a_visited_host_stays_distinct_from_home():
    assert identity.encryption_pin_id("bob@visited.w17.example", HOME, HOME) == "bob@visited.w17.example"
    assert identity.encryption_pin_id("bob@visited.w17.example", VISITED, HOME) == "bob@visited.w17.example"


def test_a_212_file_holding_a_home_address_folds_into_the_bare_pin(_keys):
    a, b = os.urandom(32).hex(), os.urandom(32).hex()
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"bob@home.w17.example": a, "bob": a, "x@visited.w17.example": b}))
    assert identity.load_peer_encryption_keys() == {"bob": a, "x@visited.w17.example": b}
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"bob@home.w17.example": b, "bob": a}))
    assert identity.load_peer_encryption_keys() == {"bob": a}
    (_keys / "peer_encryption_keys.json").write_text(json.dumps({"Bob@Home.W17.Example": b}))
    assert identity.load_peer_encryption_keys() == {"bob": b}
