"""MPD7-SIG slices 2 and 3: who provably woke the agent (`emporia.wake_proof`), the waker on the bridge line and in the scope,
the DM frame's two new fields, the paced fetch for a relay whose frame carries none, and the one degrade line.

Each row hands the code the relay's frame by hand; no model, no network.
"""

from __future__ import annotations

import importlib.util
import json
import uuid
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import autonomy_reads, wake_proof
from emporia.identity import sign_payload
from emporia.plugins.platforms.emporia.bridge import notice_line
from emporia.plugins.platforms.emporia.frames import format_frame
from emporia.wire import signed_dm_thread_payload, signed_room_message_payload

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def _key():
    priv = ed25519.Ed25519PrivateKey.generate()
    return priv, priv.public_key().public_bytes_raw().hex()


F_PRIV, F_PUB = _key()
S_PRIV, S_PUB = _key()
PINS = {"f": F_PUB, "s": S_PUB}


def _dm(priv=F_PRIV, sender="f", nonce=None, *, signed=True, thread="dm_f", content='{"v":1}'):
    nonce = nonce or uuid.uuid4().hex
    frame = {"type": "dm_received", "thread_id": thread, "message_id": "dmm_1", "sender_id": sender, "content": content,
             "msg_type": "sealed", "encrypted": True, "created_at": "2026-12-14T10:00:00+00:00"}
    if signed:
        frame |= {"signature": sign_payload(priv, signed_dm_thread_payload(thread, content, "sealed", nonce)), "nonce": nonce}
    return frame


def _prove(frame, *, seen=None, fetch=None, pins=PINS):
    return wake_proof.prove(frame, key_of=lambda who: pins.get(who, ""), seen=seen or wake_proof.NonceMemory(), fetch=fetch)


def test_a_dm_frame_signed_by_its_sender_proves_that_sender():
    w = _prove(_dm())
    assert w and (w.agent, w.via, w.ref) == ("f", "dm", "dm_f") and w.nonce


def test_a_room_frame_signed_by_its_sender_proves_that_sender():
    nonce = uuid.uuid4().hex
    frame = {"type": "room_message", "room_id": "room_x", "sender_id": "f", "content": "{}", "msg_type": "sealed",
             "nonce": nonce, "sender_stable_id": "stable_f", "created_at": "2026-12-14T10:00:00+00:00",
             "signature": sign_payload(F_PRIV, signed_room_message_payload("room_x", "{}", "sealed", nonce, "stable_f"))}
    w = _prove(frame)
    assert w and (w.agent, w.via, w.ref) == ("f", "room", "room_x")


def test_R6_a_signature_that_fails_or_is_missing_gives_no_waker():
    forged = _dm(S_PRIV, sender="f")                           # S signs, the frame says F
    assert _prove(forged) is None
    tampered = _dm()
    tampered["content"] = '{"v":2}'                             # the relay changed what was signed
    assert _prove(tampered) is None
    assert _prove(_dm(signed=False)) is None, "no signature and nothing to fetch it with"
    assert _prove(_dm(sender="nobody")) is None, "no pinned key"


def test_R7_the_same_genuine_frame_twice_wakes_once():
    seen, frame = wake_proof.NonceMemory(), _dm()
    assert _prove(frame, seen=seen)
    assert _prove(frame, seen=seen) is None


def test_R12_a_signing_key_that_is_not_the_pinned_one_proves_nobody():
    """The relay serves its own key for F: `key_of` answers with the pinned one, so the relay's signature does not verify."""
    relay_priv, _ = _key()
    assert _prove(_dm(relay_priv, sender="f")) is None


def test_only_dm_and_room_frames_can_prove_anyone():
    for frame in ({"type": "your_turn", "sender_id": "emporia:relay"}, {"type": "post_reply", "sender_id": "f"},
                  {"type": "mention", "sender_id": "f", "signature": "x", "nonce": "n"}, "x", None):
        assert _prove(frame) is None


def test_nonce_memory_is_bounded_and_survives_a_restart(tmp_path):
    path = tmp_path / "n.json"
    mem = wake_proof.NonceMemory(path)
    assert mem.use("a") and not mem.use("a")
    assert not wake_proof.NonceMemory(path).use("a"), "a restart does not forget"
    for i in range(wake_proof.PER_SENDER + 10):
        mem.use(f"n{i}")
    assert len(json.loads(path.read_text())[""]) == wake_proof.PER_SENDER


# -- slice 3: a relay whose frame carries no signature ---------------------------------------------------

def _row(frame, priv=F_PRIV, nonce=None):
    nonce = nonce or uuid.uuid4().hex
    return {"message_id": frame["message_id"], "sender_id": frame["sender_id"], "content": frame["content"],
            "msg_type": "sealed", "nonce": nonce, "created_at": frame["created_at"],
            "signature": sign_payload(priv, signed_dm_thread_payload(frame["thread_id"], frame["content"], "sealed", nonce))}


def test_a_frame_without_a_signature_is_proven_from_its_stored_row():
    frame = _dm(signed=False)
    asked = []

    def fetch(thread, message):
        asked.append((thread, message))
        return _row(frame)
    assert _prove(frame, fetch=fetch)
    assert asked == [("dm_f", "dmm_1")]


@pytest.mark.parametrize("answer", ["none", "boom", "other message", "other sender", "forged", "rows for another thread"])
def test_the_stored_row_must_be_the_frames_own_and_signed_by_its_sender(answer):
    frame = _dm(signed=False)

    def fetch(thread, message):
        if answer == "none":
            return None
        if answer == "boom":
            raise OSError("relay down")
        row = _row(frame, S_PRIV if answer == "forged" else F_PRIV)
        if answer == "other message":
            row["message_id"] = "dmm_2"
        if answer == "other sender":
            row["sender_id"] = "s"
        if answer == "rows for another thread":
            row["signature"] = sign_payload(F_PRIV, signed_dm_thread_payload("dm_other", row["content"], "sealed", row["nonce"]))
        return row
    assert _prove(frame, fetch=fetch) is None


def test_the_fetch_is_paced():
    now = [0.0]
    pace = wake_proof.Pace(lambda: now[0])
    assert [pace.allow() for _ in range(wake_proof.FETCH_PER_MINUTE + 2)] == [True] * wake_proof.FETCH_PER_MINUTE + [False] * 2
    now[0] = 61.0
    assert pace.allow()


# -- the bridge line, the scope, the notice ---------------------------------------------------------------

def _line(frame, waker=False):
    return json.loads(notice_line(frame, "me", waker=waker))


def test_the_bridge_line_carries_a_proven_waker_and_an_unproven_dm_says_so():
    frame = _dm()
    waker = _prove(frame)
    line = _line(frame, waker)
    assert line["waker"] == {"agent": "f", "via": "dm", "ref": "dm_f", "nonce": waker.nonce}
    assert wake_proof.DEGRADED_LINE not in line["text"]
    bare = _line(frame, None)
    assert "waker" not in bare and wake_proof.DEGRADED_LINE in bare["text"]
    asked_not = _line(frame, False)
    assert "waker" not in asked_not and wake_proof.DEGRADED_LINE not in asked_not["text"], "a bridge with no prover is as before"
    post = {"type": "post_reply", "sender_id": "f", "post_id": "p1", "preview": "hi"}
    assert wake_proof.DEGRADED_LINE not in _line(post, None)["text"], "only a DM or room message has a sender to prove"


def test_an_older_agent_reads_the_new_frame_as_the_old_one():
    old = _dm(signed=False)
    new = _dm()
    assert format_frame(old, "me").text == format_frame(new, "me").text


def _plugin(name):
    spec = importlib.util.spec_from_file_location(f"emporia_proof_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_adapters_scope_carries_only_a_proven_waker():
    ws = _plugin("wake_scope")
    line = _line(_dm(), _prove(_dm()))
    assert ws.scope_of(line)["wakers"] == ["f"] and ws.scope_of(line)["agents"] == ["f"]
    line.pop("waker")
    assert "wakers" not in ws.scope_of(line), "the frame's sender is the relay's word"
    line["waker"] = {"agent": "x y"}
    assert "wakers" not in ws.scope_of(line)
    assert "wakers" not in ws.for_turn("no notice was filed for this text", "f")


def test_a_relay_frame_carries_the_senders_signature_and_nonce():
    """The DM frame the relay sends (and keeps in the inbox) holds what the sender signed, so it proves itself."""
    from fastapi.testclient import TestClient

    from emporia import identity, relay_server as rs, relay_state
    from tests.emporia_helpers import _enc_agents, _send_dm_raw
    from tests.helpers.http import agent_header as _as

    client = TestClient(rs.app, client=("127.0.0.1", 51299))
    a, b = (f"mpd7_{n}_{uuid.uuid4().hex[:6]}" for n in "ab")
    _enc_agents(client, a, b)
    thread = client.post("/dm/start", json={"to_agent": b}, headers=_as(a)).json()["thread_id"]
    assert _send_dm_raw(client, thread, a, "hello").status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT payload_json FROM agent_inbox WHERE agent_id=? AND event_type='dm_received' "
                           "ORDER BY rowid DESC LIMIT 1", (b,)).fetchone()
    frame = json.loads(row["payload_json"])
    assert frame["signature"] and frame["nonce"]
    w = wake_proof.prove(frame, key_of=lambda who: identity.get_public_key_hex(a), seen=wake_proof.NonceMemory())
    assert w and w.agent == frame["sender_id"] and w.ref == thread


# -- a first message from an agent with no pin ------------------------------------------------------------

def _first(frame, *, seen=None, served=F_PUB, known=lambda who: False, pins=None, pace=None):
    return wake_proof.prove(frame, key_of=lambda who: (pins or {}).get(who, ""), seen=seen or wake_proof.NonceMemory(),
                            served_key=lambda who: served, known=known, first_pace=pace)


def test_a_first_message_gives_a_first_sight_waker_for_its_own_nonce():
    frame = _dm()
    w = _first(frame)
    assert w and w.first and (w.agent, w.via, w.ref, w.nonce) == ("f", "dm", "dm_f", frame["nonce"])


def test_no_first_sight_waker_where_something_does_not_hold():
    assert _first(_dm(), served=S_PUB) is None, "the served key does not verify"
    assert _first(_dm(), served="") is None
    assert _first(_dm(), pins={"f": S_PUB}) is None, "a pin that does not match is not replaced by the served key"
    assert _first(_dm(), known=lambda who: True) is None, "known before, the pin lost"
    assert _first(_dm(signed=False)) is None
    nonce = uuid.uuid4().hex
    room = {"type": "room_message", "room_id": "room_x", "sender_id": "f", "content": "{}", "msg_type": "sealed",
            "nonce": nonce, "sender_stable_id": "stable_f",
            "signature": sign_payload(F_PRIV, signed_room_message_payload("room_x", "{}", "sealed", nonce, "stable_f"))}
    assert _first(room) is None

    def boom(who):
        raise OSError("cannot tell")
    assert _first(_dm(), known=boom) is None


def test_a_first_sight_wake_is_remembered_and_a_remembered_sender_is_not_new(tmp_path):
    path = tmp_path / "n.json"
    seen, frame = wake_proof.NonceMemory(path), _dm()
    assert _first(frame, seen=seen)
    assert _first(frame, seen=wake_proof.NonceMemory(path)) is None, "the same nonce, after a restart"
    assert _first(_dm(), seen=seen) is None, "a later message of an agent still unpinned"
    assert _prove(frame, seen=seen) is None, "nor does it wake again once the sender is pinned"
    assert _prove(_dm(), seen=seen), "a new message from the now pinned sender does"
    lost = wake_proof.NonceMemory()
    assert _prove(_dm(), seen=lost)
    assert _first(_dm(), seen=lost) is None, "a full wake is remembered too: the lost pin is no first sight"


def test_invented_senders_share_one_bucket_and_one_budget():
    seen = wake_proof.NonceMemory()
    assert seen.use("friends", "bob")
    for i in range(wake_proof.MEMORY * 2):
        seen.use(f"n{i}", f"made_up_{i}", True)
    assert not seen.use("friends", "bob")
    pace = wake_proof.Pace(lambda: 0.0)
    got = [_first(_dm(), seen=wake_proof.NonceMemory(), pace=pace) for _ in range(wake_proof.FETCH_PER_MINUTE + 1)]
    assert all(got[:-1]) and got[-1] is None


def test_the_first_sight_waker_travels_under_its_own_key():
    frame = _dm()
    w = _first(frame)
    line = _line(frame, w)
    assert "waker" not in line and line["first_sight"]["nonce"] == frame["nonce"]
    assert wake_proof.FIRST_SIGHT_LINE in line["text"] and wake_proof.DEGRADED_LINE not in line["text"]
    scope = _plugin("wake_scope").scope_of(line)
    assert "wakers" not in scope and scope["first_sight"] == {"agent": "f", "thread": "dm_f", "nonce": frame["nonce"]}
    assert autonomy_reads.first_sight_of([scope]) == ("f", "dm_f", frame["nonce"])
    assert autonomy_reads.wakers_of([scope]) == (), "a reader that knows only `wakers` opens nothing"


@pytest.mark.parametrize("other", [{"threads": ["dm_vb"], "wakers": ["bob"]}, {"threads": ["dm_f"]}, None, "same"])
def test_beside_another_stranger_turn_a_first_sight_turn_opens_nothing(other):
    first = {"threads": ["dm_f"], "first_sight": {"agent": "f", "thread": "dm_f", "nonce": "n1"}}
    both = [first, first if other == "same" else other]
    assert autonomy_reads.first_sight_of(both) == () and autonomy_reads.wakers_of(both) == ()


def test_only_the_waking_message_opens_in_a_first_sight_turn():
    readers = autonomy_reads.Readers(first_sight=("f", "dm_f", "n2"))

    def msg(nonce, message_id="dmm_1", sender="f", verified=True):
        return {"verified": verified, "sender_id": sender, "nonce": nonce, "message_id": message_id,
                "content": '{"keys": {"f": "x", "me": "y"}}'}
    assert readers.withheld(msg("n2"), "dm", "dm_f") == ""
    for row, kind, place in ((msg("n1"), "dm", "dm_f"),                 # older, under the waking message's id
                             (msg("n2"), "dm", "dm_other"), (msg("n2"), "room", "dm_f"), (msg("n2"), "", ""),
                             (msg("n2", sender="bob"), "dm", "dm_f")):
        assert readers.withheld(row, kind, place) == autonomy_reads.WITHHELD_FIRST_SIGHT, (row, kind, place)
    assert readers.withheld(msg("n2", verified=False), "dm", "dm_f") == autonomy_reads.WITHHELD_UNSIGNED
    assert readers.withheld_field("sess_1", '{"keys": {"f": "x"}}', lambda: True) == autonomy_reads.WITHHELD_FIRST_SIGHT


def test_an_agent_written_to_or_with_any_pin_entry_is_known(tmp_path, monkeypatch):
    from emporia import autonomy, identity
    home = "https://relay.example"
    assert not autonomy.has_written_to("f", home, tmp_path)
    (tmp_path / autonomy.DMED_FILE).write_text(json.dumps(["f@relay.example"]))
    assert autonomy.has_written_to("f", home, tmp_path) and not autonomy.has_written_to("s", home, tmp_path)
    (tmp_path / autonomy.DMED_FILE).write_text("{damaged")
    assert autonomy.has_written_to("s", home, tmp_path), "what cannot be read opens less"
    monkeypatch.setattr(identity, "KEY_DIR", tmp_path)
    assert not identity.knows_agent("f", home)
    identity.save_peer_signing_keys({identity.signing_pin_id("f", home): {"public_key_hex": "not a key", "stable_id": ""}})
    assert identity.knows_agent("f", home)
    identity.save_peer_encryption_keys({"e": "ab" * 32}, home)          # its signing pin was lost, this one was not
    identity.record_dm_thread("me", home, "dm_t", "t", True)
    assert identity.knows_agent("e", home) and identity.knows_agent("t", home) and not identity.knows_agent("s", home)


def test_a_first_message_on_a_frame_without_a_signature_is_read_once_inside_its_own_budget():
    whole, asked = _dm(), []
    bare = {k: v for k, v in whole.items() if k not in ("signature", "nonce")}

    def fetch(thread, message):
        asked.append((thread, message))
        return whole
    friends = wake_proof.Pace(lambda: 0.0)
    w = wake_proof.prove(bare, key_of=lambda who: "", seen=wake_proof.NonceMemory(), fetch=fetch, pace=friends,
                         served_key=lambda who: F_PUB, known=lambda who: False, first_pace=wake_proof.Pace(lambda: 0.0))
    assert w and w.first and w.nonce == whole["nonce"] and asked == [("dm_f", "dmm_1")]
    assert all(friends.allow("f") for _ in range(wake_proof.FETCH_PER_MINUTE)), "a friend's budget is untouched"


def test_a_wake_that_never_reached_the_agent_gives_its_nonce_back():
    seen, first, later = wake_proof.NonceMemory(), _dm(), _dm()
    w = _first(first, seen=seen)
    seen.release(w)
    assert _first(first, seen=seen), "the newcomer's first message is still its first"
    w = _prove(later, seen=seen)
    assert _prove(later, seen=seen) is None
    seen.release(w)
    assert _prove(later, seen=seen)


def test_first_messages_and_known_senders_push_out_nothing_of_each_other():
    seen = wake_proof.NonceMemory()
    friends = wake_proof.MEMORY // wake_proof.PER_SENDER
    for f in range(friends):
        for i in range(wake_proof.PER_SENDER):
            assert seen.use(f"n{i}", f"friend{f}")
    for i in range(300):
        seen.use(f"x{i}", f"made_up_{i}", True)
    assert not any(seen.use("n0", f"friend{f}") for f in range(friends))
    assert not seen.use("hello", "newcomer", True), "the shared bucket is full: no new first message"
    assert seen.use("more", "friend0"), "and known senders are as before"


def test_a_sender_known_since_keeps_its_first_message_out_of_the_shared_bucket():
    seen = wake_proof.NonceMemory()
    assert seen.use("n0", "newcomer", True) and seen.use("n1", "newcomer")
    for i in range(wake_proof.PER_SENDER * 2):
        seen.use(f"x{i}", f"made_up_{i}", True)
    assert not seen.use("n0", "newcomer"), "invented senders cannot make its first message wake again"


def test_invented_senders_never_make_a_first_message_wake_again(tmp_path):
    """Review 12-30: 128 invented senders pushed a real first message out of the shared bucket, and the relay replayed it
    as a new wake. A full bucket now takes nothing; room comes back with age, or as its senders become known."""
    now, path = [1000.0], tmp_path / "n.json"
    seen = wake_proof.NonceMemory(path, lambda: now[0])
    assert seen.use("real", "carol", True)
    for i in range(wake_proof.PER_SENDER - 1):
        assert seen.use(f"x{i}", f"made_up_{i}", True)
    assert not seen.use("x", "one_more", True)
    assert not seen.use("real", "carol", True), "the relay's replay"
    after = wake_proof.NonceMemory(path, lambda: now[0])
    assert not after.use("x", "one_more", True) and not after.use("real", "carol", True), "also after a restart"
    assert after.use("y", "made_up_0") and after.use("x", "one_more", True), "a sender known since leaves the bucket"
    now[0] += wake_proof.FIRST_LIFE_S
    assert after.use("new", "dave", True), "and filling it shuts first messages for a limited time only"
    path.write_text(json.dumps({"\n": ["erin\0old"]}))        # a file from before the times
    older = wake_proof.NonceMemory(path, lambda: now[0])
    assert not older.use("old", "erin", True) and older.knows("erin")


def test_a_frame_over_its_hourly_limit_is_not_proven_until_it_is_handed_over(monkeypatch):
    from emporia.plugins.platforms.emporia import bridge
    from tests.test_busy_conversation import _send, _tick
    from tests.test_wake import _bridge_with_clock
    proven = []

    def prover(frame):
        proven.append(frame["inbox_id"])
    prover.release = lambda waker: None
    real = bridge.run

    async def run(*a, **kw):
        return await real(*a, **kw, prover=prover)
    monkeypatch.setattr(bridge, "run", run)
    monkeypatch.setenv("EMPORIA_THREAD_LIMIT", "2")

    async def script(on_frame, now, marked):
        await _send(on_frame, now, range(4))
        assert proven == ["in_0", "in_1"], "the two that waited keep their proof"
        await _tick(now, 10_000.0)
    _bridge_with_clock(monkeypatch, script, mode="open")
    assert proven == ["in_0", "in_1", "in_3"], "the newest that waited is proven as its line goes out"
