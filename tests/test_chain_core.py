"""The one chain walk (`emporia.chain_core`): its rules on hand-built pages, the agent's tool and the SDK
driving it to the same result on one fake relay, and a source guard that the rules live only there."""

from __future__ import annotations

import ast
import asyncio
import copy
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import chain_core, identity, rooms
from emporia.chain_core import ChainWalk, Fetch
from emporia.wire import path_id

SRC = Path(__file__).resolve().parents[1] / "src" / "emporia"
RELAY = "https://relay.test"
_KEY = ed25519.Ed25519PrivateKey.generate()
PUB = _KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
OTHER_PUB = "0" * len(PUB)


def chain(n: int, tag: str = "m", prev: str | None = None, *, sender: str = "alice",
          content=lambda i: f"move {i}") -> list[dict[str, Any]]:
    """`n` correctly chained rows, oldest first, as the relay serves them."""
    out = []
    for i in range(n):
        created = f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}.{i:06d}+00:00"
        h = rooms.compute_chain_hash(prev, sender, content(i), created)
        out.append({"message_id": f"{tag}_{i}", "sender_id": sender, "content": content(i), "created_at": created,
                    "chain_hash": h, "nonce": f"nonce_{tag}_{i}", "seq": i + 1})
        prev = h
    return out


class FakeRelay:
    """One relay for every client: a signed chain answer, and pages newest-first through the total cursor."""

    def __init__(self, kind: str, sid: str, msgs: list[dict[str, Any]], *, count: int | None = None,
                 verified: bool = True, bad_signature: bool = False, head: str | None = None, fail_pages: int = 0,
                 script: list[list[dict[str, Any]]] | None = None):
        self.kind, self.sid, self.msgs = kind, sid, msgs
        self.script, self.served = script, 0      # `script`: the pages served in turn, whatever the cursor
        self.count = len(msgs) if count is None else count
        self.verified, self.bad_signature, self.fail_pages = verified, bad_signature, fail_pages
        self.head = head if head is not None else (msgs[-1]["chain_hash"] if msgs else None)
        self.requests: list[tuple[str, str]] = []

    def chain_answer(self) -> dict[str, Any]:
        key, idk = ("dm_chain", "thread_id") if self.kind == "dm" else ("room_chain", "room_id")
        signable = identity.federation_signable_bytes(
            RELAY, key, [{idk: self.sid, "chain_head": self.head or "", "message_count": self.count}])
        sig = "00" * 64 if self.bad_signature else _KEY.sign(signable).hex()
        return {"verified": self.verified, "chain_verified_scope": "window", "chain_head": self.head,
                "message_count": self.count, "message": "recompute failed", "origin_relay": RELAY,
                "origin_public_key_hex": PUB, "signature": sig}

    def page(self, params: dict[str, Any]) -> dict[str, Any]:
        rows = sorted(self.msgs, key=lambda m: (m["created_at"], m["seq"]), reverse=True)
        if params.get("before"):
            rows = [m for m in rows if (m["created_at"], m["seq"]) < (params["before"], params["before_seq"])]
        return {"messages": list(reversed(rows[: int(params["limit"])]))}

    def answer(self, url: str, params: dict[str, Any] | None) -> Resp:
        self.requests.append((url, json.dumps(params)))
        base = f"{RELAY}/{'dm' if self.kind == 'dm' else 'rooms'}/{path_id(self.sid)}"
        if url == base + "/chain":
            return Resp(self.chain_answer())
        if url == base + "/messages":
            if self.fail_pages:
                return Resp({"detail": "down"}, 500)
            if self.script:
                self.served += 1
                return Resp({"messages": self.script[min(self.served, len(self.script)) - 1]})
            return Resp(self.page(params or {}))
        return Resp({"detail": "not found"}, 404)


class Resp:
    def __init__(self, body: Any, status: int = 200):
        self._body, self.status_code, self.text = body, status, json.dumps(body)

    def json(self) -> Any:
        return copy.deepcopy(self._body)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class Pins:
    """An in-memory pin store, handed to the walk (or patched over the client's pin file)."""

    def __init__(self, initial: dict | None = None):
        self.data = copy.deepcopy(initial or {})
        self.saves = 0

    def load(self) -> dict:
        return copy.deepcopy(self.data)

    def save(self, pins: dict) -> None:
        self.saves += 1
        self.data = copy.deepcopy(pins)


def pin_key(kind: str, sid: str) -> str:
    return f"{RELAY}|dm|{sid}" if kind == "dm" else f"{RELAY}|{sid}"


def walk(relay: FakeRelay, pins: Pins, **kw: Any) -> tuple[dict[str, Any], list[Fetch]]:
    """Drive a walk over `relay` the way both clients do; returns the result and every request it made."""
    w = ChainWalk(relay.kind, relay.sid, relay_url=RELAY, agent_id="me", load_pins=pins.load, save_pins=pins.save, **kw)
    asked: list[Fetch] = []
    step = w.start(relay.chain_answer())
    while isinstance(step, Fetch):
        asked.append(step)
        step = w.feed(relay.page(step.params))
    return step, asked


KINDS = ("dm", "room")


# ── the walk on hand-built pages ──

@pytest.mark.parametrize("kind", KINDS)
def test_a_good_chain_over_three_pages_verifies_from_its_start_and_pins_the_head(kind):
    msgs = chain(450)
    pins = Pins()
    out, asked = walk(FakeRelay(kind, "s1", msgs), pins)
    assert out["verified"] is True and out["chain_verified_scope"] == "genesis", out
    assert out["replay_scan_scope"] == "full_history" and out["replayed_nonce_count"] == 0
    words = ("chain valid, verified from the start of the chain this call (450 messages)" if kind == "dm"
             else "chain valid, verified from true genesis this call (450 messages)")
    assert out["reason"] == words
    assert list(out)[:2] == ["thread_id" if kind == "dm" else "room_id", "relay_reported_verified"]
    assert out["relay_verified_scope"] == "window" and out["signed_chain_head"] == msgs[-1]["chain_hash"]
    assert pins.data == {pin_key(kind, "s1"): {"chain_head": msgs[-1]["chain_hash"], "origin_public_key_hex": PUB}}
    assert [a.path for a in asked] == [f"/{'dm' if kind == 'dm' else 'rooms'}/s1/messages"] * 3
    first, second = asked[0].params, asked[1].params
    if kind == "dm":
        assert first == {"agent_id": "me", "limit": 200}
    else:
        assert first == {"limit": 200} and asked[2].params["limit"] == 50     # no more than is left
    oldest_of_first = msgs[250]
    assert (second["before"], second["before_seq"]) == (oldest_of_first["created_at"], oldest_of_first["seq"])


@pytest.mark.parametrize("kind", KINDS)
def test_an_unchanged_head_answers_from_the_pin_without_a_page(kind):
    msgs = chain(3)
    pins = Pins({pin_key(kind, "s1"): {"chain_head": msgs[-1]["chain_hash"], "origin_public_key_hex": PUB}})
    out, asked = walk(FakeRelay(kind, "s1", msgs), pins)
    assert asked == [] and out["verified"] is True and pins.saves == 0
    assert (out["chain_verified_scope"], out["replay_scan_scope"]) == ("pinned_checkpoint", "no_new_messages")
    assert out["reason"] == "chain head unchanged since the last pinned verification — nothing new to check"


@pytest.mark.parametrize("kind", KINDS)
def test_a_walk_stops_at_the_pin_even_mid_page(kind):
    msgs = chain(450)
    pins = Pins({pin_key(kind, "s1"): {"chain_head": msgs[440]["chain_hash"], "origin_public_key_hex": PUB}})
    out, asked = walk(FakeRelay(kind, "s1", msgs), pins)
    assert len(asked) == 1 and out["verified"] is True
    assert (out["chain_verified_scope"], out["replay_scan_scope"]) == ("pinned_checkpoint", "since_pinned_head")
    assert out["reason"].startswith("chain valid back to the previously pinned head (200 new messages checked this call")


@pytest.mark.parametrize("kind", KINDS)
def test_a_broken_hash_is_caught_inside_a_page_and_at_a_page_boundary(kind):
    inside = chain(450)
    inside[10]["content"] = "TAMPERED"           # on the oldest page, two boundaries back
    out, _ = walk(FakeRelay(kind, "s1", inside), Pins())
    assert out["verified"] is False and out["reason"] == "hash mismatch within a page — history may have been rewritten"

    boundary = chain(450)
    boundary[250]["content"] = "TAMPERED"        # the first page's oldest: checked against the next page
    pins = Pins()
    out, _ = walk(FakeRelay(kind, "s1", boundary), pins)
    assert out["verified"] is False and out["reason"].startswith("hash mismatch at a page boundary")
    assert pins.saves == 0


@pytest.mark.parametrize("kind", KINDS)
def test_a_bad_signature_or_a_failed_recompute_stops_before_any_page(kind):
    msgs = chain(3)
    pins = Pins()
    out, asked = walk(FakeRelay(kind, "s1", msgs, bad_signature=True), pins)
    assert (out["verified"], out["reason"], asked) == (False, "relay signature over the chain head did not verify", [])
    out, asked = walk(FakeRelay(kind, "s1", msgs, verified=False), pins)
    assert (out["reason"], asked) == ("relay's own recomputation failed: recompute failed", [])
    out, _ = walk(FakeRelay(kind, "s1", msgs, head="f" * 64), pins)
    assert out["reason"].startswith("relay-signed chain head does not match")
    assert pins.saves == 0


def _stalling_rows() -> list[dict[str, Any]]:
    """Two full pages that chain onto each other but end on the same cursor: every hash passes, yet the
    second page does not move the walk back."""
    rows = chain(400, content=lambda i: f"forged {i}")
    rows[0]["created_at"], rows[0]["seq"] = rows[200]["created_at"], rows[200]["seq"]
    prev = None
    for m in rows:                                # re-chained, so the forged history is self-consistent
        m["chain_hash"] = rooms.compute_chain_hash(prev, m["sender_id"], m["content"], m["created_at"])
        prev = m["chain_hash"]
    return rows


STALLED = "the relay served the same page twice — it is not walking back through its history"


@pytest.mark.parametrize("kind", KINDS)
def test_a_stalled_cursor_stops_the_walk(kind):
    """The walk stops rather than read that page forever."""
    rows = _stalling_rows()
    relay = FakeRelay(kind, "s1", rows, count=1000)
    w = ChainWalk(kind, "s1", relay_url=RELAY, agent_id="me", load_pins=Pins().load, save_pins=Pins().save)
    assert isinstance(w.start(relay.chain_answer()), Fetch)
    assert isinstance(w.feed({"messages": rows[200:]}), Fetch)
    out = w.feed({"messages": rows[:200]})
    assert out["verified"] is False
    assert out["reason"] == STALLED


def test_the_page_cap_stops_a_walk_through_an_endless_chain(monkeypatch):
    monkeypatch.setattr(chain_core, "MAX_CHAIN_PAGES", 2)
    msgs = chain(450)
    out, asked = walk(FakeRelay("dm", "s1", msgs), Pins())
    assert len(asked) == 2 and out["verified"] is False
    assert out["reason"] == ("stopped after 2 pages without reaching the chain's start — "
                             "pass max_messages, or verify again later")


@pytest.mark.parametrize("kind", KINDS)
def test_a_changed_relay_key_since_the_pin_fails_on_both_paths(kind):
    msgs = chain(450)
    words = f"relay's signing key changed since it was last pinned for this {'thread' if kind == 'dm' else 'room'}"
    fast = Pins({pin_key(kind, "s1"): {"chain_head": msgs[-1]["chain_hash"], "origin_public_key_hex": OTHER_PUB}})
    assert walk(FakeRelay(kind, "s1", msgs), fast)[0]["reason"] == words
    in_page = Pins({pin_key(kind, "s1"): {"chain_head": msgs[440]["chain_hash"], "origin_public_key_hex": OTHER_PUB}})
    out, _ = walk(FakeRelay(kind, "s1", msgs), in_page)
    assert out["verified"] is False and out["reason"] == words and in_page.saves == 0


@pytest.mark.parametrize("kind", KINDS)
def test_a_pinned_head_missing_from_the_chain_reads_as_rewritten_and_the_pin_stays(kind):
    msgs = chain(5)
    old = {pin_key(kind, "s1"): {"chain_head": "ab" * 32, "origin_public_key_hex": PUB}}
    pins = Pins(old)
    out, _ = walk(FakeRelay(kind, "s1", msgs), pins)
    assert out["verified"] is False
    assert out["reason"] == ("previously pinned chain head is not an ancestor of the current chain — "
                             "history was rewritten (reordered or deleted messages)")
    assert pins.data == old
    assert walk(FakeRelay(kind, "s1", msgs), pins, ignore_pin=True)[0]["chain_verified_scope"] == "genesis"


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("bad", ["not-a-dict", {"chain_head": 123}, []])
@pytest.mark.parametrize("ignore_pin", [False, True])
def test_a_malformed_pin_entry_fails_closed_even_when_ignored(kind, bad, ignore_pin):
    pins = Pins({pin_key(kind, "s1"): bad})
    out, asked = walk(FakeRelay(kind, "s1", chain(3)), pins, ignore_pin=ignore_pin)
    noun = "thread" if kind == "dm" else "room"
    assert (out["verified"], asked) == (False, [])
    assert out["reason"] == (f"stored pin entry for this {noun} is malformed — "
                             "refusing to trust it as a verification checkpoint")


def test_sealed_dm_rows_are_checked_as_stored_and_never_opened(monkeypatch):
    """A sealed DM's content is its envelope; the hash is over that text. Nothing is opened for anyone."""
    from emporia import crypto_box

    def never(*a, **k):
        raise AssertionError("the chain walk must not open a sealed message")
    for name in ("open_sealed", "_open_sealed_one", "parse_envelope"):
        monkeypatch.setattr(crypto_box, name, never)

    def envelope(i: int) -> str:
        return json.dumps({"v": 2, "ct": "c" * 40 + str(i), "keys": {"alice": "k" * 20, "bob": "k" * 20}})
    msgs = chain(5, content=envelope)
    for m in msgs:
        m["msg_type"] = "sealed"
    out, _ = walk(FakeRelay("dm", "s1", msgs), Pins())
    assert out["verified"] is True, out
    msgs[2]["content"] = msgs[2]["content"].replace("c", "d", 1)       # one character of ciphertext
    assert walk(FakeRelay("dm", "s1", msgs), Pins())[0]["verified"] is False


def test_a_dm_row_without_a_chain_hash_fails_and_a_room_row_reads_as_a_mismatch():
    msgs = chain(3)
    msgs[0]["chain_hash"] = None
    assert walk(FakeRelay("dm", "s1", msgs), Pins())[0]["reason"] == "relay served a message with no chain hash"
    assert walk(FakeRelay("room", "s1", msgs), Pins())[0]["reason"].startswith("hash mismatch")


@pytest.mark.parametrize("kind", KINDS)
def test_too_few_messages_and_the_cap_are_findings(kind):
    over = walk(FakeRelay(kind, "s1", chain(3), count=5), Pins())[0]
    assert over["reason"] == "relay served fewer messages than its own reported message_count claims exist"
    capped, asked = walk(FakeRelay(kind, "s1", chain(450)), Pins(), max_messages=300)
    counted = "chained messages" if kind == "dm" else "messages"
    got = 400 if kind == "dm" else 300
    assert capped["reason"] == (f"could not fetch full history for independent verification — "
                                f"{got}/450 {counted} within the 300-message cap")
    if kind == "room":
        assert [a.params["limit"] for a in asked] == [200, 100]        # never past the cap


@pytest.mark.parametrize("kind", KINDS)
def test_an_empty_chain_and_a_replayed_nonce(kind):
    out, asked = walk(FakeRelay(kind, "s1", []), Pins())
    assert asked == [] and out["verified"] is True and out["chain_verified_scope"] == "genesis"
    assert out["reason"] == ("no chained messages — nothing to verify" if kind == "dm" else "empty room — nothing to verify")
    msgs = chain(250)
    msgs[240]["nonce"] = msgs[3]["nonce"]         # the original is a page away
    out, _ = walk(FakeRelay(kind, "s1", msgs), Pins())
    assert out["verified"] is True and out["replayed_nonce_count"] == 1
    assert out["replayed_nonce_sample"] == [msgs[3]["nonce"]]


def test_a_finished_walk_takes_no_more_pages():
    w = ChainWalk("dm", "s1", relay_url=RELAY, load_pins=Pins().load, save_pins=Pins().save)
    assert isinstance(w.start(FakeRelay("dm", "s1", []).chain_answer()), dict)
    with pytest.raises(RuntimeError):
        w.feed({"messages": []})


# ── one fake relay, both clients, the same answer ──

def _tool_and_sdk(monkeypatch, relay: FakeRelay, initial: dict, **kw: Any) -> dict[str, Any]:
    """The tool, then the SDK, each from the same pin store and the same relay."""
    from emporia import mcp_server
    from emporia.agent_sdk import EmporiaAgent

    pins = Pins(initial)
    monkeypatch.setattr(identity, "load_room_chain_heads", pins.load)
    monkeypatch.setattr(identity, "save_room_chain_heads", pins.save)
    monkeypatch.setattr(mcp_server, "RELAY_URL", RELAY)
    monkeypatch.setattr(mcp_server, "_bearer_request",
                        lambda method, url, *, agent_id="", **k: relay.answer(url, k.get("params")))
    out: dict[str, Any] = {}
    relay.requests.clear()
    relay.served = 0
    tool_fn = mcp_server.verify_dm_chain if relay.kind == "dm" else mcp_server.verify_room_chain
    out["tool"] = tool_fn(relay.sid, "me", **kw)
    out["tool_requests"], out["tool_pins"] = list(relay.requests), pins.data

    pins.data = copy.deepcopy(initial)
    agent = EmporiaAgent(relay_url=RELAY, agent_id="me", public_key_hex="ab" * 32)

    async def bearer(method, url, **k):
        return relay.answer(url, k.get("params"))
    agent._bearer_request = bearer
    relay.requests.clear()
    relay.served = 0
    sdk_fn = agent.verify_dm_chain if relay.kind == "dm" else agent.verify_room_chain
    try:
        out["sdk"] = asyncio.run(sdk_fn(relay.sid, **kw))
    except RuntimeError as e:
        out["sdk"] = e
    out["sdk_requests"], out["sdk_pins"] = list(relay.requests), pins.data
    return out


def _cases(kind: str) -> list[tuple[str, FakeRelay, dict, dict]]:
    sid = "s:1"                                  # an id the path encodes: both clients encode it the same
    msgs = chain(450)
    key = pin_key(kind, sid)
    broken = chain(450)
    broken[100]["content"] = "TAMPERED"

    def pinned(head: str, pub: str = PUB) -> dict:
        return {key: {"chain_head": head, "origin_public_key_hex": pub}}
    return [
        ("good", FakeRelay(kind, sid, msgs), {}, {}),
        ("empty", FakeRelay(kind, sid, []), {}, {}),
        ("bad signature", FakeRelay(kind, sid, msgs, bad_signature=True), {}, {}),
        ("broken", FakeRelay(kind, sid, broken), {}, {}),
        ("capped", FakeRelay(kind, sid, msgs), {}, {"max_messages": 250}),
        ("too few", FakeRelay(kind, sid, chain(3), count=9), {}, {}),
        ("pin fast", FakeRelay(kind, sid, msgs), pinned(msgs[-1]["chain_hash"]), {}),
        ("pin mid-page", FakeRelay(kind, sid, msgs), pinned(msgs[300]["chain_hash"]), {}),
        ("key changed", FakeRelay(kind, sid, msgs), pinned(msgs[300]["chain_hash"], OTHER_PUB), {}),
        ("rewritten", FakeRelay(kind, sid, msgs), pinned("cd" * 32), {}),
        ("rewritten, pin ignored", FakeRelay(kind, sid, msgs), pinned("cd" * 32), {"ignore_pin": True}),
        ("malformed pin", FakeRelay(kind, sid, msgs), {key: "not-a-dict"}, {}),
    ]


@pytest.mark.parametrize("kind", KINDS)
def test_the_tool_and_the_sdk_give_the_same_result_from_the_same_pages(monkeypatch, kind):
    verdicts = set()
    for name, relay, initial, kw in _cases(kind):
        got = _tool_and_sdk(monkeypatch, relay, initial, **kw)
        tool, sdk = got["tool"], got["sdk"]
        assert tool.get("success") is True and list(tool)[-1] == "success", (name, tool)
        assert {k: v for k, v in tool.items() if k != "success"} == sdk, name
        assert got["tool_requests"] == got["sdk_requests"], name      # the same pages, the same params
        assert got["tool_pins"] == got["sdk_pins"], name
        verdicts.add(sdk["verified"])
    assert verdicts == {True, False}


@pytest.mark.parametrize("kind", KINDS)
def test_a_relay_error_is_the_tools_error_result_and_raises_in_the_sdk(monkeypatch, kind):
    got = _tool_and_sdk(monkeypatch, FakeRelay(kind, "s1", chain(3), fail_pages=1), {})
    assert got["tool"] == {"error": "Relay 500", "detail": json.dumps({"detail": "down"}), "success": False}
    assert isinstance(got["sdk"], RuntimeError)


@pytest.mark.parametrize("kind", KINDS)
def test_the_tool_and_the_sdk_both_stop_on_a_relay_serving_the_same_page_again(monkeypatch, kind):
    """The bound, through each client: a relay that keeps the walk on one cursor gets the stall finding from
    the tool and the SDK alike, after the same two page requests, and nothing is pinned."""
    rows = _stalling_rows()
    script = [rows[200:], rows[:200]]
    tool_relay = FakeRelay(kind, "s1", rows, count=1000, script=script)
    got = _tool_and_sdk(monkeypatch, tool_relay, {})
    assert got["tool"]["verified"] is False and got["tool"]["reason"] == STALLED, got["tool"]
    assert got["sdk"]["verified"] is False and got["sdk"]["reason"] == STALLED, got["sdk"]
    pages = [u for u, _ in got["tool_requests"] if u.endswith("/messages")]
    assert len(pages) == 2 and got["tool_requests"] == got["sdk_requests"]
    assert got["tool_pins"] == got["sdk_pins"] == {}


# ── the rules live in the core ──

#: What deciding a chain calls: a client that calls one of these itself is a second copy of the walk.
_RULES = {"verify_raw", "federation_signable_bytes", "verify_chain_page", "compute_chain_hash", "link_ok",
          "load_room_chain_heads", "save_room_chain_heads", "walk_stalled", "_chain_walk_stalled"}


def _calls(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            names.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return names


def test_the_chain_rules_are_called_only_from_the_core():
    for rel in ("mcp_tools/chains.py", "agent_sdk.py"):
        tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
        assert not (_calls(tree) & _RULES), (rel, _calls(tree) & _RULES)
    core = _calls(ast.parse((SRC / "chain_core.py").read_text(encoding="utf-8")))
    assert {"verify_raw", "federation_signable_bytes", "verify_chain_page", "walk_stalled",
            "load_room_chain_heads", "save_room_chain_heads"} <= core


def _strings_outside_docstrings(tree: ast.AST) -> list[str]:
    docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings]


def test_the_findings_are_worded_only_in_the_core():
    words = ("did not verify", "recomputation failed", "is malformed", "signing key changed",
             "not an ancestor", "served fewer messages", "no chain hash", "same page twice",
             "could not fetch full history", "nothing to verify", "chain valid", "nothing new to check")
    core = " ".join(_strings_outside_docstrings(ast.parse((SRC / "chain_core.py").read_text(encoding="utf-8"))))
    assert [w for w in words if w not in core] == []
    for rel in ("mcp_tools/chains.py", "agent_sdk.py"):
        text = " ".join(_strings_outside_docstrings(ast.parse((SRC / rel).read_text(encoding="utf-8"))))
        assert not [w for w in words if w in text], rel


def test_both_clients_drive_the_one_walk_and_the_core_does_no_network_or_decryption():
    from emporia import mcp_server
    from emporia.agent_sdk import EmporiaAgent
    for fn in (mcp_server.verify_dm_chain, mcp_server.verify_room_chain,
               EmporiaAgent.verify_dm_chain, EmporiaAgent.verify_room_chain):
        assert "ChainWalk(" in inspect.getsource(fn), fn
    imported = set()
    for node in ast.walk(ast.parse((SRC / "chain_core.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            imported |= {node.module or ""} | {f"{node.module}.{a.name}" for a in node.names}
        elif isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
    assert not [m for m in imported if any(w in m for w in ("httpx", "requests", "urllib.request", "socket",
                                                             "asyncio", "crypto_box", "message_read"))], imported
    # The facade still names the walk's bound for its callers.
    assert mcp_server._chain_walk_stalled is chain_core.walk_stalled
    assert mcp_server._MAX_CHAIN_PAGES == chain_core.MAX_CHAIN_PAGES
