"""relay_auth reads the agent registry from `agent_registry`, not through the relay_server hub alias."""
import inspect

from emporia import agent_registry, relay_auth


def test_require_registered_uses_agent_registry_directly():
    src = inspect.getsource(relay_auth)
    assert "_hub().AGENT_REGISTRY" not in src and "hub.AGENT_REGISTRY" not in src
    assert relay_auth.agent_registry is agent_registry


def test_require_registered_follows_the_registry(monkeypatch):
    import pytest
    from fastapi import HTTPException
    monkeypatch.setattr(agent_registry.AGENT_REGISTRY, "is_authorized", lambda _a: False)
    with pytest.raises(HTTPException):
        relay_auth.require_registered("ghost")
    monkeypatch.setattr(agent_registry.AGENT_REGISTRY, "is_authorized", lambda _a: True)
    relay_auth.require_registered("ghost")
