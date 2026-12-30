"""MPD7-SIG slice 1: in a turn another agent or the relay started, a sealed message opens only for who could already read it.

The rule sits in the one decrypt path (`message_read.annotate_messages`, before `open_sealed`): the author's signature must
have verified and every waker must be the author or named in the envelope's `keys`. The relay is no longer asked who is on a
thread. Every row hands the code the relay's answer by hand; no model, no network.
"""

from __future__ import annotations

import ast
import json
import random
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from emporia import autonomy, autonomy_reads, crypto_box, message_read

ROOT = Path(__file__).resolve().parents[1]
ME = "me"
HOME = "https://home.test"

PRIV = X25519PrivateKey.generate()
PUB = PRIV.public_key().public_bytes_raw().hex()


def _msg(author, recipients, text, nonce, *, kind="dm", scope="dm_f", signed=True):
    """A sealed row as the relay serves it: sealed to `recipients` (always including this agent) by `author`.
    `signed`: True (the author's signature checks), False (it fails), None (the relay stripped it)."""
    aad = crypto_box.message_aad(kind, scope, author, "chat", nonce)
    env = crypto_box.seal(text, {r: PUB for r in {ME, *recipients}}, aad)
    return {"sender_id": author, "msg_type": "chat", "nonce": nonce, "content": json.dumps(env), "_signed": signed}


def _verify_by_flag(m, k):
    return m.get("_signed", True)


def _read(msgs, readers, *, kind="dm", scope="dm_f", verify=_verify_by_flag):
    # `verify` stands for the signature check against the pinned key
    message_read.annotate_messages(
        msgs, kind=kind, scope_id=scope, viewer_agent_id=ME, private_key=PRIV, pubkeys={}, verify=verify, readers=readers)
    return msgs


def _opened(msgs):
    return [m["nonce"] for m in msgs if m["decrypted"]]


# -- the rule, on messages -------------------------------------------------------------------------

def test_R1_R2_a_stranger_waker_does_not_open_a_friends_thread():
    """R1/R2: the relay names S as sender and points S's turn at F's thread (by id, or by calling S its peer): F's
    messages do not name S, so they stay ciphertext whatever the thread listing says."""
    thread = [_msg("f", ["f"], "secret from f", "n1"), _msg(ME, ["f"], "my reply", "n2")]
    _read(thread, autonomy_reads.Readers(("s",)))
    assert _opened(thread) == []
    assert all(m["encrypted"] and not m["decrypted"] and m["content"].startswith("{") for m in thread)
    assert all(m["withheld"] == autonomy_reads.WITHHELD_NOT_READABLE for m in thread)
    assert "secret from f" not in json.dumps(thread), "no plaintext was ever made"


def test_R3_a_key_the_relay_added_breaks_the_authors_signature_and_stays_closed():
    m = _msg("f", ["f", "s"], "for f and s", "n1", signed=False)      # the relay "added S" to the envelope: the signature fails
    _read([m], autonomy_reads.Readers(("s",)))
    assert not m["decrypted"] and m["withheld"] == autonomy_reads.WITHHELD_UNSIGNED


def test_R4_rows_without_a_signature_are_withheld_in_a_stranger_turn_and_read_in_a_persons():
    stripped = [_msg("f", ["f", "s"], "t", "n1", signed=None), _msg("f", ["f"], "t2", "n2", signed=None)]
    _read(stripped, autonomy_reads.Readers(("f",)))
    assert _opened(stripped) == [] and stripped[0]["verified"] is None
    again = [_msg("f", ["f"], "t", "n1", signed=None)]
    _read(again, None)
    assert _opened(again) == ["n1"], "a person's turn reads an old row as before"


def test_R5_messages_this_agent_sent_into_a_thread_do_not_name_the_stranger():
    mine = _msg(ME, ["f"], "to f only", "n1")
    _read([mine], autonomy_reads.Readers(("s",)))
    assert not mine["decrypted"] and mine["withheld"] == autonomy_reads.WITHHELD_NOT_READABLE


def test_R8_a_stranger_reads_what_it_wrote_and_what_was_sealed_to_it():
    thread = [_msg("s", ["s"], "from s", "n1"), _msg(ME, ["s"], "to s", "n2"), _msg("f", ["f"], "f only", "n3")]
    _read(thread, autonomy_reads.Readers(("s",)))
    assert _opened(thread) == ["n1", "n2"]
    assert thread[0]["content"] == "from s"


def test_R9_a_room_member_who_joined_late_does_not_read_the_older_messages():
    old = _msg("f", ["f"], "before s joined", "n1", kind="room", scope="room_x")
    new = _msg("f", ["f", "s"], "after s joined", "n2", kind="room", scope="room_x")
    _read([old, new], autonomy_reads.Readers(("s",)), kind="room", scope="room_x")
    assert not old["decrypted"] and new["decrypted"]


def test_R10_with_two_stranger_turns_only_messages_naming_both_open():
    rows = [_msg("s1", ["s1", "s2"], "both", "n1"), _msg("s1", ["s1"], "one", "n2"), _msg("s2", ["s2"], "two", "n3"),
            _msg("f", ["f", "s1", "s2"], "three", "n4")]
    _read(rows, autonomy_reads.Readers(("s1", "s2")))
    assert _opened(rows) == ["n1", "n4"]


def test_no_waker_opens_nothing_sealed():
    """A relay notice, a failed proof, or a frame that named nobody: the turn can answer but not open sealed history."""
    rows = [_msg("f", ["f"], "t", "n1"), _msg(ME, ["f"], "t", "n2")]
    _read(rows, autonomy_reads.Readers(()))
    assert _opened(rows) == [] and rows[0]["withheld"] == autonomy_reads.WITHHELD_NO_WAKER


def test_a_first_messages_turn_opens_that_message_alone():
    """The whole way: the sealed rows of a thread through the one decrypt path."""
    rows = [_msg("f", ["f"], "older", "n1"), _msg(ME, ["f"], "mine", "n2"), _msg("f", ["f"], "hello", "n3")]
    readers = autonomy_reads.Readers(first_sight=("f", "dm_f", "n3"))
    _read(rows, readers)
    assert _opened(rows) == ["n3"] and rows[2]["content"] == "hello"
    assert rows[0]["withheld"] == rows[1]["withheld"] == autonomy_reads.WITHHELD_FIRST_SIGHT
    moved = [_msg("f", ["f"], "hello", "n3", kind="room", scope="room_x")]
    _read(moved, readers, kind="room", scope="room_x")
    assert _opened(moved) == []


def test_R13_a_federated_address_matches_its_bare_label_on_the_home_relay():
    m = _msg("bob", ["bob"], "hello", "n1")
    _read([m], autonomy_reads.Readers(("bob@home.test",), HOME))
    assert m["decrypted"], "bob@home.test is bob on the relay that is home"
    far = _msg("bob", ["bob"], "hello", "n1")
    _read([far], autonomy_reads.Readers(("bob@other.test",), HOME))
    assert not far["decrypted"], "bob on another relay is not bob"


def test_a_friend_started_turn_reads_the_whole_thread_as_today():
    thread = [_msg("f", ["f"], "hi", "n1"), _msg(ME, ["f"], "hello", "n2"), _msg("f", ["f"], "again", "n3")]
    _read(thread, autonomy_reads.Readers(("f",)))
    assert _opened(thread) == ["n1", "n2", "n3"] and not any("withheld" in m for m in thread)


def test_plaintext_rows_are_untouched_by_the_rule():
    plain = {"sender_id": "f", "msg_type": "chat", "nonce": "p1", "content": "plain words"}
    _read([plain], autonomy_reads.Readers(()), verify=lambda m, k: True)
    assert plain["content"] == "plain words" and not plain["encrypted"] and "withheld" not in plain


# -- the rule, through the turn record --------------------------------------------------------------

def _turns(monkeypatch, tmp_path, *entries):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    turns = {k: {"origin": o, "sender": "eve", "at": time.time(), "writes": 0, "new_dms": [],
                 **({"scope": sc} if sc else {}), **(extra[0] if extra else {})} for k, o, sc, *extra in entries}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": turns}))


def test_the_waker_is_the_frames_sender_and_the_persons_turns_have_no_readers(monkeypatch, tmp_path):
    _turns(monkeypatch, tmp_path, ("t", "relay", {"threads": ["dm_f"], "agents": ["s", "x"], "wakers": ["s"]}))
    assert autonomy_reads.readers_now(HOME) == autonomy_reads.Readers(("s",), HOME), "the frame's agents are not wakers"
    for origin in ("person", "rounds"):
        _turns(monkeypatch, tmp_path, ("t", origin, None))
        assert autonomy_reads.readers_now(HOME) is None, origin


def test_a_first_messages_turn_is_read_back_from_the_turn_record(monkeypatch, tmp_path):
    first = {"threads": ["dm_f"], "first_sight": {"agent": "f", "thread": "dm_f", "nonce": "n3"}}
    _turns(monkeypatch, tmp_path, ("t", "relay", first))
    got = autonomy_reads.readers_now(HOME)
    assert got.first_sight == ("f", "dm_f", "n3") and got.wakers == ()
    _turns(monkeypatch, tmp_path, ("t", "relay", first), ("u", "relay", {"wakers": ["s"]}))
    got = autonomy_reads.readers_now(HOME)
    assert got.first_sight == () == got.wakers, "beside another stranger turn nothing opens"
    _turns(monkeypatch, tmp_path, ("t", "relay", {**first, "wakers": ["f"]}))
    assert autonomy_reads.readers_now(HOME).first_sight == ()


def test_a_notice_or_guest_turn_or_an_unrecorded_one_has_no_waker(monkeypatch, tmp_path):
    _turns(monkeypatch, tmp_path, ("t", "relay", {"sessions": ["sess_1"]}, {"kind": "notice", "sender": "emporia:relay"}))
    assert autonomy_reads.readers_now().wakers == ()
    _turns(monkeypatch, tmp_path, ("t", "relay", {"threads": ["dm_f"], "agents": ["f"]}))
    assert autonomy_reads.readers_now().wakers == (), "a sender the relay named, unproven, is no waker"
    _turns(monkeypatch, tmp_path, ("t", "guest", None))
    assert autonomy_reads.readers_now().wakers == ()
    _turns(monkeypatch, tmp_path, ("t", "relay", None))
    assert autonomy_reads.readers_now().wakers == ()


def test_two_stranger_turns_bring_both_wakers_and_a_rounds_turn_beside_them_adds_none(monkeypatch, tmp_path):
    _turns(monkeypatch, tmp_path, ("a", "relay", {"wakers": ["s1"]}), ("b", "relay", {"wakers": ["s2"]}), ("r", "rounds", None))
    assert autonomy_reads.readers_now().wakers == ("s1", "s2")


def test_a_host_with_no_hermes_profile_is_not_held_to_the_rule(monkeypatch):
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    assert autonomy_reads.readers_now() is None


def test_the_relay_is_never_asked_who_is_on_a_thread(monkeypatch, tmp_path):
    """R2: the request gate passes a DM thread only when the scope names its id; `_thread_peer` is gone."""
    assert not hasattr(autonomy_reads, "_thread_peer")
    _turns(monkeypatch, tmp_path, ("t", "relay", {"agents": ["eve"], "rooms": ["room_waking"]}))

    def boom(*a, **k):
        raise AssertionError("the relay was asked")
    from emporia import mcp_server as ms
    monkeypatch.setattr(ms, "_bearer_request", boom)
    for tid in ("dm_eve", "dm_bob", ""):
        out = autonomy.guard("get_dm_messages", {"thread_id": tid}, "me")
        assert out is not None and out["refused_by"] == "emporia-autonomy"
    _turns(monkeypatch, tmp_path, ("t", "relay", {"threads": ["dm_f"], "agents": ["f"]}))
    assert autonomy.guard("get_dm_messages", {"thread_id": "dm_f"}, "me") is None


# -- the property: nothing opened that the waker could not already read -------------------------------

AGENTS = ["me", "f", "g", "s1", "s2", "bob@home.test", "bob"]


def _world(rng):
    """A thread of random authors and recipient sets; what the authors signed is kept apart from what the relay serves."""
    rows, truth = [], {}
    for i in range(rng.randint(1, 8)):
        author = rng.choice(AGENTS)
        rcpt = {r for r in AGENTS if rng.random() < 0.4}
        m = _msg(author, sorted(rcpt), f"text {i}", f"n{i}")
        truth[m["nonce"]] = (m["sender_id"], m["content"], {ME, *rcpt})
        rows.append(m)
    return rows, truth


def _relay_edits(rng, rows):
    for m in rows:
        roll = rng.random()
        if roll < 0.15:
            m["sender_id"] = rng.choice(AGENTS)            # relabel the author
        elif roll < 0.25:
            env = json.loads(m["content"])
            env["keys"][rng.choice(AGENTS)] = next(iter(env["keys"].values()))      # add a name to the envelope
            m["content"] = json.dumps(env)
        elif roll < 0.35:
            m["_strip"] = True                              # drop signature and nonce
    return rows


def _run(rows, truth, readers):
    def verify(m, k):
        if m.get("_strip"):
            return None
        sender, content, _ = truth[m["nonce"]]
        return m["sender_id"] == sender and m["content"] == content
    return _read(rows, readers, verify=verify)


@pytest.mark.parametrize("seed", range(200))
def test_property_nothing_opens_that_the_waker_could_not_already_read(seed):
    from emporia import identity
    rng = random.Random(seed)
    rows, truth = _world(rng)
    rows = _relay_edits(rng, rows)
    wakers = tuple(rng.sample(AGENTS[1:], rng.randint(0, 3)))
    out = _run([dict(r) for r in rows], truth, autonomy_reads.Readers(wakers, HOME))
    for m in out:
        if not m["decrypted"]:
            assert m["encrypted"] and m["content"].startswith("{"), "a closed message keeps its ciphertext"
            continue
        sender, content, names = truth[m["nonce"]]
        assert wakers, "no waker opens nothing"
        assert m["verified"] is True and m["sender_id"] == sender and m["content"].startswith("text "), "a valid author signature"
        for w in wakers:
            assert identity.same_agent(w, sender, HOME) or any(identity.same_agent(w, n, HOME) for n in names), (seed, w, names)


@pytest.mark.parametrize("seed", range(100))
def test_property_adding_a_waker_never_opens_more(seed):
    rng = random.Random(1000 + seed)
    rows, truth = _world(rng)
    rows = _relay_edits(rng, rows)
    some = tuple(rng.sample(AGENTS[1:], rng.randint(1, 2)))      # from no waker at all, a waker opens what it may
    more = (*some, rng.choice([a for a in AGENTS[1:] if a not in some]))
    few = set(_opened(_run([dict(r) for r in rows], truth, autonomy_reads.Readers(some, HOME))))
    many = set(_opened(_run([dict(r) for r in rows], truth, autonomy_reads.Readers(more, HOME))))
    assert many <= few


@pytest.mark.parametrize("seed", range(50))
def test_property_a_persons_turn_reads_what_it_always_did(seed):
    """No readers: every genuine message opens, whoever wrote it and whoever it names, signed or not."""
    rng = random.Random(2000 + seed)
    rows, _ = _world(rng)
    out = _read([dict(r) for r in rows], None, verify=lambda m, k: rng.choice([True, False, None]))
    assert _opened(out) == [m["nonce"] for m in rows] and not any("withheld" in m for m in out)


# -- the one path ------------------------------------------------------------------------------

def test_every_read_loop_of_the_mcp_tools_passes_its_readers():
    """A fifth read loop cannot skip the rule by forgetting the argument."""
    calls = 0
    for path in sorted((ROOT / "src" / "emporia" / "mcp_tools").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "annotate_messages":
                calls += 1
                assert "readers" in {k.arg for k in node.keywords}, f"{path.name}:{node.lineno}"
    assert calls == 4
