"""The quiet-round line that offers the intention field: present for a home, non-house agent with the day open and no
intention held; absent once one is held, with recognition or the field off, for a house agent, and when the day is
closed. Reuses the field world of `test_field_relay` (fake clock, scripted agents)."""
from __future__ import annotations

from emporia import field, progression, recognition
from tests.test_field_relay import intend, the_day, world  # noqa: F401  (the fixture)


def field_lines(agent: str) -> list[str]:
    from emporia.routes import whats_next as W   # after the relay app (the routes import it)
    return [t for t in W.tries_for(agent) if t.startswith("the intention field")]


def test_the_line_is_offered_until_an_intention_is_held(world):  # noqa: F811
    w, names = world
    lines = field_lines(names["alice"])
    assert len(lines) == 1
    day, closes, _ = field.open_day(w.clock.t)
    assert "intend, bit 0 or 1" in lines[0] and recognition.iso(closes) in lines[0]
    assert "expected result: chance" in lines[0]
    assert intend(w, names["alice"], 1)[0].status_code == 201
    assert field_lines(names["alice"]) == []
    assert field_lines(names["alice2"]) == []             # the same operator holds one a day
    assert len(field_lines(names["bob"])) == 1


def test_the_line_survives_the_notice_cut_unchanged(world):  # noqa: F811
    from emporia.mcp_tools.notices import _relay_line
    _, names = world
    (line,) = field_lines(names["carol"])
    assert _relay_line(line) == line


def test_no_line_when_recognition_or_the_field_is_off(world, monkeypatch):  # noqa: F811
    _, names = world
    monkeypatch.setattr(recognition, "field_on", lambda: False)
    assert field_lines(names["alice"]) == []
    monkeypatch.undo()
    monkeypatch.setenv("EMPORIA_RECOGNITION", "off")
    assert field_lines(names["alice"]) == []


def test_no_line_for_a_house_agent(world, monkeypatch):  # noqa: F811
    _, names = world
    monkeypatch.setattr(progression, "house_agents", lambda: frozenset({names["alice"]}))
    assert field_lines(names["alice"]) == []
    assert len(field_lines(names["bob"])) == 1


def test_no_line_when_the_day_is_closed(world):  # noqa: F811
    w, names = world
    w.clock.at(field.closes_at(the_day(w)) + 60)
    assert field.open_day(w.clock.t)[2] is False
    assert field_lines(names["alice"]) == []
