"""GET /agents gives each agent a `relation` for the signed-in viewer: house or other. Never same_operator (an
operator label is shown only to its own agent; the field must not reveal who shares one)."""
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


def test_relation_names_the_house_and_never_the_viewers_operator(monkeypatch):
    house_key = secrets.token_hex(32)
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", rs.stable_id_for(house_key))
    label = O.new_label()
    me, _ = _add("rel", label)
    sibling, _ = _add("rel", label)
    stranger, _ = _add("rel", O.new_label())
    house, _ = _add("rel", O.new_label(), house_key)
    relate = agents_route._relation_of(me)
    assert relate(house) == "house"
    assert relate(sibling) == "other"                 # one label, yet nothing says so: labels are not handed out
    assert relate(stranger) == "other"
    assert relate(me) == "other"


def test_no_field_without_a_signed_in_reader():
    assert agents_route._relation_of(None) is None
    assert agents_route._relation_of("") is None
