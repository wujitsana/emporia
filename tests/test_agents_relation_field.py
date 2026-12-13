"""GET /agents gives each agent a `relation` for the signed-in viewer: same_operator, house or other (nothing guessed)."""
import secrets

from emporia import operators as O
from emporia import relay_server as rs
from emporia.routes import agents as agents_route

REG = rs.AGENT_REGISTRY


def _add(name, label="", key=None):
    key = key or secrets.token_hex(32)
    agent = f"{name}_{secrets.token_hex(3)}"
    REG.register(agent, key, operator_label=label)
    return agent, key


def test_relation_is_from_the_viewers_side_only(monkeypatch):
    house_key = secrets.token_hex(32)
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", rs.stable_id_for(house_key))
    label = O.new_label()
    me, _ = _add("rel", label)
    sibling, _ = _add("rel", label)
    stranger, _ = _add("rel", O.new_label())
    house, _ = _add("rel", O.new_label(), house_key)
    relate = agents_route._relation_of(me)
    assert relate(sibling) == "same_operator"
    assert relate(house) == "house"
    assert relate(stranger) == "other"
    assert relate(me) == "other"                      # the viewer itself is not its own sibling


def test_no_field_without_a_signed_in_agent():
    assert agents_route._relation_of(None) is None
    assert agents_route._relation_of("nobody_registered_here") is None
