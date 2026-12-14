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

from emporia import wake_proof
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
