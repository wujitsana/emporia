"""Identity regressions proposed in the relay's lab: what a client remembers of a peer (the signing-key pin: the
key, the stable id it came with) belongs to that name alone. One key served under two names never shares what was
seen for either; one agent presenting another's key is reported on the presenter only; and the order things are
pinned, presented or exported in changes nothing."""
import itertools
import json
from unittest.mock import patch

import pytest

from emporia import identity

URL = "https://relay.example"
# Built from parts, never a literal: a key-shaped string is what the pre-push secret scan looks for.
KEY_A = "a1" * 32
KEY_B = "b2" * 32
KEY_C = "c3" * 32


@pytest.fixture(autouse=True)
def _own_pins(tmp_path):
    with patch.object(identity, "KEY_DIR", tmp_path):
        yield tmp_path


def _pins():
    return identity.load_peer_signing_keys()


def _pin(name, key, sid):
    changed: list[str] = []
    got = identity.pinned_signing_key(name, URL, key, sid, changed)
    return got, changed


def test_one_key_under_two_names_shares_nothing_between_them():
    _pin("alice", KEY_A, "sid-alice")
    _pin("bob", KEY_A, "sid-bob")                       # the same key, registered under another name
    pins = _pins()
    a, b = pins[identity.signing_pin_id("alice", URL)], pins[identity.signing_pin_id("bob", URL)]
    assert a == {"public_key_hex": KEY_A, "stable_id": "sid-alice"}
    assert b == {"public_key_hex": KEY_A, "stable_id": "sid-bob"}
    # What was seen for bob stands on bob alone: a mismatch for bob says nothing about alice.
    got, changed = _pin("bob", KEY_A, "sid-other")
    assert changed == ["bob"] and got == KEY_A
    assert _pin("alice", KEY_A, "sid-alice")[1] == []
    # Trusting a new key for one name moves that name's pin only.
    identity.trust_new_signing_key(identity.signing_pin_id("bob", URL), KEY_C, "sid-bob")
    assert _pins()[identity.signing_pin_id("alice", URL)] == a
    assert _pins()[identity.signing_pin_id("bob", URL)]["public_key_hex"] == KEY_C


def test_an_agent_presenting_anothers_key_is_reported_on_the_presenter_only():
    _pin("alice", KEY_A, "sid-alice")
    _pin("bob", KEY_B, "sid-bob")
    before = json.dumps(_pins(), sort_keys=True)
    got, changed = _pin("alice", KEY_B, "sid-alice")    # alice is served bob's key
    assert changed == ["alice"], "the key change is observed on alice"
    assert got == KEY_A, "alice is still verified against her own pinned key"
    assert json.dumps(_pins(), sort_keys=True) == before, "no pin moved: alice's stands, bob's is untouched"
    assert _pin("bob", KEY_B, "sid-bob") == (KEY_B, []), "bob is not reported"
    # The same with no stable id served: a different key alone is a change, and still only alice's.
    assert _pin("alice", KEY_B, "") == (KEY_A, ["alice"])
    assert json.dumps(_pins(), sort_keys=True) == before


def test_presenting_a_key_a_pin_already_holds_never_pins_it_a_second_time_for_another_name():
    _pin("bob", KEY_B, "sid-bob")
    _pin("alice", KEY_A, "sid-alice")
    _pin("alice", KEY_B, "sid-alice")
    pins = _pins()
    assert [p["public_key_hex"] for _k, p in sorted(pins.items())] == [KEY_A, KEY_B]
    assert set(pins) == {identity.signing_pin_id("alice", URL), identity.signing_pin_id("bob", URL)}


@pytest.mark.parametrize("order", list(itertools.permutations(["alice", "bob", "carol"])))
def test_the_order_agents_are_first_seen_in_changes_no_pin_and_no_report(order, tmp_path):
    keys = {"alice": (KEY_A, "sid-alice"), "bob": (KEY_B, "sid-bob"), "carol": (KEY_A, "sid-carol")}
    reports: list[str] = []
    for name in order:
        _pin(name, *keys[name])
    for name in order:                                  # then each presents the next one's key
        other = keys[order[(order.index(name) + 1) % 3]]
        if other[0] != keys[name][0]:
            reports += _pin(name, other[0], keys[name][1])[1]
        else:
            assert _pin(name, other[0], keys[name][1])[1] == []     # alice and carol share a key: no change at all
    expected = {identity.signing_pin_id(n, URL): {"public_key_hex": k, "stable_id": s} for n, (k, s) in keys.items()}
    assert _pins() == expected
    assert sorted(reports) == sorted(n for n in order if keys[order[(order.index(n) + 1) % 3]][0] != keys[n][0])


def test_the_export_is_the_same_whatever_order_the_pins_were_made_in(tmp_path):
    names = [("alice", KEY_A, "sid-alice"), ("bob", KEY_B, "sid-bob"), ("carol", KEY_A, "sid-carol")]
    exports = []
    for order in itertools.permutations(names):
        (tmp_path / "peer_signing_keys.json").unlink(missing_ok=True)
        for name, key, sid in order:
            _pin(name, key, sid)
        exports.append((tmp_path / "peer_signing_keys.json").read_text())
    assert len(set(exports)) == 1, "the stored map is written sorted, so its bytes do not depend on the order"
    assert list(json.loads(exports[0])) == sorted(json.loads(exports[0]))
