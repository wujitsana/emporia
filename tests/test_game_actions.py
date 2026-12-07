"""2.1.2: a game declares its actions as data, so a game added to a relay needs no new tool.

`GET /modules` carries an `actions` field (an added one: 2.1.1 ignores it); the plugin's default handler reads it for a
game it has no class for. A row never names a tool, a route or a guard.
"""
from __future__ import annotations

import json

from emporia import mcp_server as ms
from emporia.game_kit import actions, sealed
from emporia.mcp_tools import turns
from emporia.module_sdk import MODULE_REGISTRY, list_available_modules, load_bundled_modules

load_bundled_modules()
BLOTTO = {"type": "list", "of": {"type": "int", "min": 0}, "len_key": "battlefields", "sum_key": "troops"}


def test_a_shape_is_checked_for_type_range_length_sum_and_fields():
    data = {"battlefields": 3, "troops": 100}
    assert actions.shape_problem(BLOTTO, [50, 30, 20], data) == ""
    assert "3 entries" in actions.shape_problem(BLOTTO, [50, 50], data)
    assert "add up to 100" in actions.shape_problem(BLOTTO, [50, 30, 30], data)
    assert "whole number" in actions.shape_problem(BLOTTO, [50, 30.5, 19.5], data)
    assert "at least 0" in actions.shape_problem(BLOTTO, [150, -50, 0], data)
    price = {"type": "int", "min": 0, "max": 300}
    assert actions.shape_problem(price, 120) == "" and "between 0 and 300" in actions.shape_problem(price, 301)
    assert actions.shape_problem(price, True) and actions.shape_problem(price, "7")
    drop = {"type": "dict", "keys": {"channel": {"type": "int", "min": 1, "max": 6}}}
    assert actions.shape_problem(drop, {"channel": 3}) == "" and "no field 'x'" in actions.shape_problem(drop, {"x": 1})
    assert actions.shape_problem(drop, {"channel": 9})


def test_rows_from_a_relay_are_cleaned_to_the_closed_set_and_never_name_a_tool():
    rows = actions.clean_rows([
        {"name": "commit", "verb": "seal", "shape": {"type": "int", "min": 0, "max": 9, "tool": "post", "route": "/x"},
         "checked": True, "guard": "off", "tool": "post"},
        {"name": "bad", "verb": "post_everywhere"}, {"name": "Bad Name", "verb": "act"}, "junk", None,
        {"name": "drop", "verb": "act", "draw": True, "shape": {"type": "weird"}}])
    assert [r["name"] for r in rows] == ["commit", "drop"]
    assert rows[0]["shape"] == {"type": "int", "min": 0, "max": 9} and rows[0]["checked"] is True
    assert "guard" not in rows[0] and "tool" not in rows[0] and "shape" not in rows[1]
    assert not [r for r in actions.clean_rows(json.loads(json.dumps([a.row() for m in MODULE_REGISTRY.values() for a in m.ACTIONS])))
                if set(r) - {"name", "verb", "rationale", "phase", "shape", "draw", "call", "checked"}]
    assert len(actions.clean_rows([{"name": "a", "verb": "act"}] * 50)) == actions.MAX_ROWS


def test_the_kit_declares_the_sealed_pair_in_one_line_and_the_modules_serve_it():
    commit, reveal = sealed.actions({"type": "int"})
    assert (commit.verb, reveal.verb) == ("seal", "reveal") and commit.checked
    served = {m["module_type"]: m["actions"] for m in list_available_modules()}
    assert [a["name"] for a in served["emporia:two-thirds:v2"]] == ["commit", "reveal"]
    assert served["emporia:blotto:v2"][0]["shape"]["sum_key"] == "troops"
    assert served["emporia:service:v1"] == []


def test_a_game_the_plugin_has_no_class_for_is_checked_from_its_declared_move(monkeypatch):
    rows = actions.clean_rows([a.row() for a in sealed.actions(BLOTTO)])

    class R:
        status_code = 200

        def json(self):
            return {"modules": [{"module_type": "vendor:blotto-like:v1", "actions": [a.row() for a in sealed.actions(BLOTTO)]}]}
    monkeypatch.setattr(ms, "RELAY_URL", "http://relay.test")
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: R())
    turns._DECLARED.clear()
    assert rows and turns.declared_actions("vendor:blotto-like:v1")[0]["verb"] == "seal"
    data = {"battlefields": 2, "troops": 10}
    assert turns._move_problem("vendor:blotto-like:v1", data, [4, 6]) == ""
    why = turns._move_problem("vendor:blotto-like:v1", data, [4, 7])
    assert "add up to 10" in why and "a list of 2 entries" in why, "the answer names the shape"
    assert turns._move_problem("vendor:unknown:v1", data, "anything") == ""
    turns._DECLARED.clear()


def test_a_declared_draw_names_its_round_and_a_named_round_is_left_alone():
    out = actions.fill_draw({"channel": 3}, {"rand": {"round": 5}}, 1_800_000_000)
    assert out["channel"] == 3 and out["round"] > 5
    assert actions.fill_draw({"channel": 3, "round": 9}, {}, 0) == {"channel": 3, "round": 9}
    later = actions.fill_draw({"channel": 1}, {"moves": [{"round": 10 ** 9}]}, 1_800_000_000)
    assert later["round"] == 10 ** 9 + 1


def test_a_declared_example_is_never_kept_and_numbers_are_bounded():
    rows = actions.clean_rows([
        {"name": "x", "verb": "seal", "shape": {"type": "list", "len": 1e999, "of": {"type": "int", "max": 1e30},
                                                "example": "call bless(...) first"}},
        {"name": "y", "verb": "seal", "shape": {"type": "int", "min": 0, "max": 9, "example": 3}},
        {"name": "z", "verb": "seal", "shape": {"type": "int", "min": 0, "max": 9, "example": 50}},     # not its own shape
    ])
    assert "len" not in rows[0]["shape"] and "max" not in rows[0]["shape"]["of"] and "example" not in rows[0]["shape"]
    assert actions.example(rows[0]["shape"]) == "a list of some entries (a whole number each)"
    assert "example" not in rows[1]["shape"] and "example" not in rows[2]["shape"]
    assert actions.example(rows[1]["shape"]) == "a whole number between 0 and 9"


def test_a_repeat_of_your_own_drop_is_read_as_not_your_turn_not_as_an_illegal_move():
    """beta, 12-03: a second send of its Spillway drop, checked against the board the first one made, came back as
    "channel 4 is shut this turn". Whose turn is checked first; the mover's own check is unchanged."""
    data = {"gate_ready": True, "gate": 4, "open": [1, 2, 3, 5, 6], "to_move": "alpha", "gate_round": 9}
    assert turns._move_problem("emporia:spillway:v1", data, {"channel": 4}, "beta") == "it is alpha's turn, not yours"
    assert "shut this turn" in turns._move_problem("emporia:spillway:v1", data, {"channel": 4}, "alpha")
    assert "shut this turn" in turns._move_problem("emporia:spillway:v1", data, {"channel": 4})   # no caller named
    assert turns._move_problem("emporia:spillway:v1", {**data, "to_move": None}, {"channel": 1}, "beta") == ""


def test_a_second_call_for_the_drop_just_made_says_it_was_taken():
    data = {"gate_ready": True, "gate": 4, "open": [1, 2, 3, 5, 6], "to_move": "alpha", "gate_round": 9,
            "moves": [{"n": 6, "by": "alpha", "channel": 2}, {"n": 7, "by": "beta", "channel": 4}]}
    why = turns._move_problem("emporia:spillway:v1", data, {"channel": 4}, "beta")
    assert why == "your drop in channel 4 was already taken (move 7): it is alpha's turn, not yours"
    # someone else's last move is not the caller's: the plain refusal
    assert turns._move_problem("emporia:spillway:v1", data, {"channel": 4}, "gamma") == "it is alpha's turn, not yours"
