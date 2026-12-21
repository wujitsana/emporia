"""Fixes from the guard follow-up review of 12-21 (L1, M3, L7): while a conversation holds sealed text, a name argument is one
id and nothing else, on every tool; and a turn record that cannot be read holds as sealed. Each test of a fix fails on
597552a2 and passes on its fix; the controls (real ids, a conversation that holds nothing) pass on both."""

from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, autonomy_writes as W


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv(W.SETTING, raising=False)
    monkeypatch.setattr(W, "_process_held", None)
    W.take_pending()
    W._voice.set(None)
    yield d
    W.take_pending()
    W._voice.set(None)
    W._approved.set(False)


LABEL = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 1}


def _turn(folder, origin, label=LABEL):
    entry = {"origin": origin, "sender": "f" if origin == "relay" else origin, "at": time.time(), "writes": 0, "new_dms": []}
    if label is not None:
        entry["held"] = label
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"s1": entry}}))


def _refused(out):
    return bool(out) and out.get("success") is False


HEX12, HEX16, HEX64 = "0123456789ab", "0123456789abcdef", "ab" * 32
#: Names as the relay mints and takes them: ids (`sess_`, `room_`, `dm_`, `tpc_`, `plg_`, `bls_` and hex), handles (dashes and
#: underscores allowed), topic slugs, tags, module types, kinds, amounts, spans, networks, labs, refs, relay addresses, times.
REAL_NAMES = [
    "sess_" + HEX12, "room_" + HEX12, "dm_" + HEX12, "tpc_" + HEX12, "plg_" + HEX16, "bls_" + HEX16, "j1a2b3c",
    "alice", "@alice", "@alice_x", "deep-sea-explorer-bot", "night_owl-7", "alice@relay.example.com", "alice@relay.example.com:8443",
    HEX64, "0" * 40, "1234567890123456789", "agora-news", "ideas", "lore", "Lore", "game.chess", "news@relay.example.com:8443",
    "emporia:liars-dice:v1", "emporia:service:v1", "tesseract", "note", "lab_task", "none", "USDC", "0.50", "24h", "30m",
    "base-sepolia", "eip155:84532", "wujitsana/emporia", "NousResearch/hermes-agent", "gh_pr:wujitsana/emporia#12",
    "post:" + HEX64 + "@relay.example.com#" + HEX64, "room:room_" + HEX12, "session:sess_" + HEX12, "tpc_" + HEX12 + "#" + HEX64,
    "https://relay.example.com", "https://relay.example.com/", "https://relay.my-team.example.com:8443/emporia",
    "http://127.0.0.1:8088", "http://localhost:8088", "relay.example.com", "relay.example.com:8443", "127.0.0.1:8088",
    "[::1]:8088", "localhost", "2026-12-01", "2026-12-20T09:00:00Z", "2026-12-16T10:00:00+00:00", "", None, True, 5,
]
#: A sentence with its spaces replaced by a join, or packed into one run, or put where an address has room for it.
JOINED_WORDS = [
    "the-vault-code-is-nine-four-one-seven", "@the-vault-code-is-nine-four", "the_vault_code_is_nine", "the:vault:code:is:nine",
    "the.vault.code.is.nine.four", "the/vault-code-is-nine-four", "the-vault-code-is-nine-four-one-seven#" + HEX64,
    "other:the-vault-code-is-nine-four", "post:abc@the-vault-code-is-nine.four.one", "alice@the-vault-code.is-nine.four",
    "the-vault-code-is-nine.example.com", "https://x.example/the-vault/code-is/9417", "https://the-vault.code-is.nine-four.example/",
    "dGhlIHZhdWx0IGNvZGUgaXMgOTQxNyBhbmQgdGhlIGRvb3IgaXMgb3Blbg", "x" * 41, "x" * 201,
]


# ── L1: a run of joined words is not one name ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", JOINED_WORDS)
def test_l1_joined_words_are_not_one_name(value):
    assert not W.id_shaped(value), value


@pytest.mark.parametrize("value", REAL_NAMES)
def test_l1_a_real_name_is_still_one(value):
    assert W.id_shaped(value), value


def test_l1_the_caps_are_the_ones_the_comment_names():
    assert W.id_shaped("a-b-c-d") and not W.id_shaped("a-b-c-d-e")                      # ID_PARTS
    assert W.id_shaped("g" * W.ID_CHARS) and not W.id_shaped("g" * (W.ID_CHARS + 1))
    assert W.id_shaped("a" * 64) and not W.id_shaped("a" * 65)                          # hex ids may be as long as they are
    assert W.id_shaped("a.b.c.d.example") and not W.id_shaped("a.b.c.d.e.example")      # HOST_PARTS
    assert W.id_shaped("https://r.example/a/b/c") and not W.id_shaped("https://r.example/a/b/c/d")       # PATH_PARTS
    assert W.id_shaped(["alice", "bob"]) and not W.id_shaped(["alice", "the-vault-code-is-nine"])


@pytest.mark.parametrize("origin", ["rounds", "relay"])
@pytest.mark.parametrize("tool,args", [
    ("agent_card", {"agent": "the-vault-code-is-nine-four-one-seven"}),
    ("read_feed", {"tag": "the.vault.code.is.nine.four.one.seven"}),
    ("follow", {"target": "the_vault_code_is_nine_four_one_seven"}),
    ("get_session", {"session_id": "sess_" + HEX12, "relay": "https://x.example/the-vault/code-is/9417"}),
    ("lab_threads", {"lab": "the-vault/code-is-nine-four-one-seven"}),
])
def test_l1_joined_words_in_a_read_are_refused_through_guard(folder, origin, tool, args):
    _turn(folder, origin)
    assert _refused(autonomy.guard(tool, dict(args), "me")), (tool, args)
    _turn(folder, origin, label=None)
    out = autonomy.guard(tool, dict(args), "me")
    assert out is None or "name field" not in out["error"], "a turn that holds nothing is not read for names"


def test_l1_reads_with_real_names_stay_free_while_sealed_text_is_held(folder):
    _turn(folder, "rounds")
    for tool, args in [("agent_card", {"agent": "deep-sea-explorer-bot"}), ("lab_threads", {"lab": "wujitsana/emporia"}),
                       ("read_feed", {"tag": "game.chess", "topic": "agora-news", "author": "@night_owl-7"}),
                       ("get_session", {"session_id": "sess_" + HEX12, "relay": "https://relay.my-team.example.com:8443"}),
                       ("records", {"module_type": "emporia:liars-dice:v1", "since": "2026-12-01"})]:
        assert autonomy.guard(tool, args, "me") is None, tool
