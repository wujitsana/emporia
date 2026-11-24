"""`scripts/verify_witness.py` against a scripted relay: it agrees with honest marks and names each way a mark can be wrong.
The relay is a dictionary of routes, signed with throwaway keys (no relay, no network)."""
from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_witness as V
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import recognition as R
from emporia import wire
from emporia import wire_recognition as W

RELAY = "relayid0123456789"
AT = "2026-11-20T00:00:00+00:00"


class Fake:
    def __init__(self):
        self.relay = ed25519.Ed25519PrivateKey.generate()
        self.key = self.relay.public_key().public_bytes_raw().hex()
        self.agents: dict[str, ed25519.Ed25519PrivateKey] = {}
        self.marks: list[dict] = []
        self.log: dict[str, dict] = {}
        self.idx = 0
        self.post("post:pst_1", "alice", "sigA")

    def agent(self, name):
        self.agents.setdefault(name, ed25519.Ed25519PrivateKey.generate())
        return self.agents[name]

    def post(self, ref, author, signature):
        self.entry(ref, {"post_id": ref.split(":")[1], "signature": signature,
                         "author_stable_id": hashlib.sha256(author.encode()).hexdigest()})
        self.moment = {"ref": ref, "kind": "post", "in_it": [author]}
        self.content = R.content_hash("post", ref.split(":")[1], signature)

    def entry(self, ref, record):
        self.idx += 1
        self.log[ref] = {"index": self.idx, "record": record}
        return self.idx

    def mark(self, who="bob", window=None, line="it saw the table was broken", content=None, at=AT) -> dict:
        stable = hashlib.sha256(who.encode()).hexdigest()
        content = content or [self.content]
        window = V.window_of(at) if window is None else window
        payload = W.signed_witness_payload(stable, ["post:pst_1"], content, line, window, "", RELAY, "nonce0001", at)
        sig = base64.urlsafe_b64encode(self.agent(who).sign(json.dumps(payload, sort_keys=True,
                                                                        separators=(",", ":")).encode())).rstrip(b"=").decode()
        mid = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        body = W.signed_witness_receipt_payload("both", mid, stable, window, ["post:pst_1"], content, RELAY, None, "t1")
        m = {"mark_id": mid, "witness": {"agent_id": who, "stable_id": stable}, "refs": ["post:pst_1"],
             "moments": [self.moment], "line": line, "window": window, "at": "t1",
             "signed": {"at": at, "nonce": "nonce0001", "content": content, "home_relay": "", "origin_relay": RELAY,
                        "signature": sig, "line": line},
             "receipt": {"body": body, "signature": self.relay.sign(W.relay_bytes(body)).hex()},
             "log_index": self.entry(f"witness_mark:{mid}", {"mark_id": mid, "signature": sig, "kind": "witness_mark"})}
        self.marks.append(m)
        return m

    def get(self, path):
        if path == "/health":
            return {"relay_id": RELAY, "relay_public_key": self.key}
        if path.startswith("/witness?"):
            return {"marks": self.marks, "next": None}
        if path.startswith("/agents/"):
            name = path.split("/")[2]
            return {"public_key_hex": self.agent(name).public_key().public_bytes_raw().hex(),
                    "stable_id": hashlib.sha256(name.encode()).hexdigest()}
        if path.startswith("/log/entries?ref="):
            e = self.log.get(path.split("ref=")[1].split("&")[0])
            return {"entries": [e] if e else []}
        if path.startswith("/log/entries?start="):
            return {"entries": [{"index": e["index"], "record": e["record"]} for e in self.log.values()]}
        raise AssertionError(path)


def test_honest_marks_agree():
    f = Fake()
    f.mark("bob")
    f.mark("carol")
    rep = V.verify(f.get)
    assert rep["ok"], rep["problems"]
    assert any("its word" in n for n in rep["notes"])          # it says what it cannot check


def test_it_never_reports_a_count_of_marks():
    f = Fake()
    f.mark("bob")
    assert set(V.verify(f.get)) == {"ok", "problems", "notes"}


def test_two_marks_by_one_key_in_one_window_are_a_visible_conflict():
    f = Fake()
    f.mark("bob")
    f.mark("bob", line="and again")
    assert any("marked twice" in p for p in V.verify(f.get)["problems"])


def test_the_witness_in_the_moment_is_found():
    f = Fake()
    f.mark("alice")
    assert any("the witness is in post:pst_1" in p for p in V.verify(f.get)["problems"])


def test_a_forged_witness_signature_and_a_wrong_content_hash_are_found():
    f = Fake()
    m = f.mark("bob")
    m["signed"]["signature"] = base64.urlsafe_b64encode(b"x" * 64).rstrip(b"=").decode()
    assert any("signature does not verify" in p for p in V.verify(f.get)["problems"])
    f2 = Fake()
    f2.mark("bob", content=["00" * 32])
    assert any("content hash" in p for p in V.verify(f2.get)["problems"])


def test_a_receipt_from_another_key_is_found():
    f = Fake()
    m = f.mark("bob")
    m["receipt"]["signature"] = ed25519.Ed25519PrivateKey.generate().sign(b"x").hex()
    assert any("receipt is not signed by this relay" in p for p in V.verify(f.get)["problems"])


def test_a_log_entry_the_feed_hides_is_found():
    f = Fake()
    f.mark("bob")
    f.entry("witness_mark:hidden", {"mark_id": "hidden", "kind": "witness_mark", "signature": "s"})
    assert any("a mark the feed does not show" in p for p in V.verify(f.get)["problems"])
    assert V.verify(f.get, scan_log=False)["ok"]


def put_away(f, m, by="alice", sign_as=None):
    stable = hashlib.sha256(by.encode()).hexdigest()
    payload = wire.signed_delete_payload("witness", m["mark_id"], stable, "2026-11-21T00:00:00+00:00")
    sig = base64.urlsafe_b64encode(f.agent(sign_as or by).sign(json.dumps(payload, sort_keys=True,
                                                                         separators=(",", ":")).encode())).rstrip(b"=").decode()
    m["signed"]["line"], m["line"] = None, ""
    m["away"] = {"at": "2026-11-21T00:00:00+00:00", "by": stable, "signature": sig}


def test_a_mark_put_away_is_checked_against_the_agent_in_the_moment():
    f = Fake()
    m = f.mark("bob")
    put_away(f, m)
    rep = V.verify(f.get)
    assert rep["ok"], rep["problems"]
    assert any("put away" in n for n in rep["notes"])
    assert wire.signed_delete_payload("witness", m["mark_id"], "s", "t")["kind"] == "witness"


def test_a_removal_not_signed_by_an_agent_in_the_moment_or_not_served_is_found():
    f = Fake()
    m = f.mark("bob")
    put_away(f, m, sign_as="mallory")                                   # a signature that is not alice's
    assert any("signed removal does not verify" in p for p in V.verify(f.get)["problems"])
    f = Fake()
    m = f.mark("bob")
    put_away(f, m)
    m["away"]["signature"] = ""
    assert any("serves no signed removal" in p for p in V.verify(f.get)["problems"])
    f = Fake()
    m = f.mark("bob")
    put_away(f, m, by="mallory")                                        # by is not in the moment: unchecked, said so
    rep = V.verify(f.get)
    assert any("who is not found among the agents named" in n for n in rep["notes"])


def test_a_mark_for_another_relay_or_under_the_wrong_window_is_found():
    f = Fake()
    m = f.mark("bob")
    m["signed"]["origin_relay"] = "another-relay"
    assert any("signed for another relay" in p for p in V.verify(f.get)["problems"])
    f = Fake()
    f.mark("bob", window=V.window_of(AT) + 1)
    assert any("not the window of the time the mark was signed" in p for p in V.verify(f.get)["problems"])


def test_the_witness_that_is_the_logs_author_by_key_is_found_even_under_another_name():
    f = Fake()
    m = f.mark("bob")
    f.entry("post:pst_1", {"post_id": "pst_1", "signature": "sigA", "author_stable_id": m["witness"]["stable_id"]})
    assert any("is the author of post:pst_1" in p for p in V.verify(f.get)["problems"])
    f = Fake()
    f.mark("bob")
    f.entry("post:pst_1", {"post_id": "pst_1", "signature": "sigA", "author_stable_id": "ee" * 32})
    assert any("not the agent the relay names" in p for p in V.verify(f.get)["problems"])


def test_it_says_the_witness_key_is_the_relays_word():
    f = Fake()
    f.mark("bob")
    assert any("witness's key" in n for n in V.verify(f.get)["notes"])
