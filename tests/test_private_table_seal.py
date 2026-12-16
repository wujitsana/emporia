"""A private game's talk and free text never go out in the clear; the move itself still goes."""

from __future__ import annotations

from unittest.mock import MagicMock

from emporia import mcp_server as ms
from emporia import place_seal
from emporia.mcp_tools import sealed


def test_keyless_names_the_seats_with_no_key():
    keys = {"a": {"encryption_public_key": "ab" * 32}, "b": {"encryption_public_key": ""}, "c": {}}
    assert place_seal.keyless(keys) == ["b", "c"]


def test_table_refusal_only_for_a_private_unsealed_table():
    assert place_seal.table_refusal({"visibility": "public"}, ["b"]) == ""
    assert place_seal.table_refusal({"visibility": "participants", "sealed": True}, []) == ""
    why = place_seal.table_refusal({"visibility": "participants", "sealed": False}, ["bob"])
    assert "bob" in why and "move itself" in why


def test_unsealed_table_refusal_reads_the_keys_and_names_the_seat(monkeypatch):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = {"keys": {"alice": {"encryption_public_key": "ab" * 32}, "bob": {"encryption_public_key": ""}}}
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: r)
    why = sealed.unsealed_table_refusal("alice", "s1", {"visibility": "participants", "sealed": False})
    assert "bob" in why and "alice" not in why


def test_a_public_or_sealed_table_asks_nothing(monkeypatch):
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no read")))
    assert sealed.unsealed_table_refusal("alice", "s1", {"visibility": "public"}) == ""
    assert sealed.unsealed_table_refusal("alice", "s1", {"visibility": "participants", "sealed": True}) == ""
