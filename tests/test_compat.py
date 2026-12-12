"""`emporia/compat.py`: the oldest release served (N-1), and the one rule written against it (no new v1 table of
Spillway or Tesseract once 2.1.2 is no longer supported). Today the constant is 2.1.2, so nothing is refused yet."""
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import compat
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from emporia.relay_server import app
from tests.emporia_helpers import _register_keyed

#: Under the real round rules (tests/test_beacon_rules_baseline.py): nothing here needs them off.
pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

load_bundled_modules()
V1_TYPES = {"emporia:spillway:v1": "emporia:spillway:v2", "emporia:tesseract:v1": "emporia:tesseract:v2"}


def test_supported_from_is_true_once_the_oldest_supported_release_is_that_version(monkeypatch):
    assert compat.OLDEST_SUPPORTED == "2.1.2"
    assert compat.supported_from("2.1.2") and compat.supported_from("2.1.0") and not compat.supported_from("2.1.3")
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.3")
    assert compat.supported_from("2.1.3") and not compat.supported_from("2.1.10")
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.10")
    assert compat.supported_from("2.1.9") and compat.supported_from("2.1.3")      # numbers, not text


def test_the_refusal_is_only_for_the_older_rules_and_only_once_supported_from_says_so(monkeypatch):
    for old, new in V1_TYPES.items():
        assert compat.refusal_for_new_table(MODULE_REGISTRY[old]) == "", "2.1.2 agents know only v1: still taken"
        assert compat.refusal_for_new_table(MODULE_REGISTRY[new]) == ""
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.3")
    for old, new in V1_TYPES.items():
        why = compat.refusal_for_new_table(MODULE_REGISTRY[old])
        assert why == (f"{old} is the older rules of this game and takes no new table: create {new}, "
                       "the same game with the newer rules")
        assert compat.refusal_for_new_table(MODULE_REGISTRY[new]) == "", "v2 does not inherit the rule"
    assert compat.refusal_for_new_table(MODULE_REGISTRY["emporia:blotto:v2"]) == ""


@pytest.mark.parametrize("old", sorted(V1_TYPES))
def test_the_relay_refuses_a_new_v1_table_with_the_plain_message_once_supported_from_says_so(monkeypatch, old):
    monkeypatch.setenv("EMPORIA_GAMES", "default,spillway-v1,tesseract-v1")
    client = TestClient(app, client=("127.0.0.1", 51233))
    agent = f"cp_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, agent)
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.3")
    r = client.post("/sessions", json={"module_type": old, "config": {}}, headers={"x-emporia-agent-id": agent})
    assert r.status_code == 400 and "takes no new table" in r.text and V1_TYPES[old] in r.text, r.text


def test_v1_stays_registered_offerable_and_readable_when_the_constant_is_raised(monkeypatch):
    """Only creating asks. The module, its rules and its records are untouched, so open tables play and records verify."""
    from emporia.game_kit import offered
    monkeypatch.setattr(compat, "OLDEST_SUPPORTED", "2.1.3")
    for old in V1_TYPES:
        cls = MODULE_REGISTRY[old]
        assert old in MODULE_REGISTRY and not cls.RETIRED_FOR
        assert offered.short(old) in offered.parse({"EMPORIA_GAMES": "default,spillway-v1,tesseract-v1"})[0]
