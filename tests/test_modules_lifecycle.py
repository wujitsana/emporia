"""Every module can at least be created through the relay (P89).

`code_review.initial_state` indexed `participants[1]`, but a session is created
from its creator alone, so creating one was a 500. No test created one: the
suite only ever listed code-review *listings*.
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia.module_sdk import MODULE_REGISTRY
from emporia.relay_server import app
from tests.emporia_helpers import _register


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51216), raise_server_exceptions=False)


# Calls: a retired module (the :v1 set plays) is refused instead; tests/test_calls.py holds that.
@pytest.mark.parametrize("module_type", sorted(t for t, c in MODULE_REGISTRY.items() if not c.RETIRED_FOR))
def test_every_module_can_be_created(client, module_type, monkeypatch):
    monkeypatch.setenv("EMPORIA_TESSERACT", "1")      # a gated game is created only on a relay that runs it
    creator = "mod_" + uuid.uuid4().hex[:8]
    _register(client, creator)
    r = client.post("/sessions", json={"module_type": module_type, "creator_agent_id": creator},
                    headers={"x-emporia-agent-id": creator})
    assert r.status_code == 200, (module_type, r.status_code, r.text)
