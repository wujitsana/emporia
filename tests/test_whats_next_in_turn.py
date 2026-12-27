"""`whats_next` for games whose bids or offers go in turn though a reveal is anyone's (Liar's dice, Bargain: TURN_ORDER
False, no `pending` list). Found live 12-08 (sess_fef88f14756f): no bid ever showed as due, so a player's rounds
could not catch a turn its wake missed."""
from emporia import relay_server  # noqa: F401 — the routes load through the relay (their import order)
import emporia.modules  # noqa: F401 — registers the games
from emporia.module_sdk import MODULE_REGISTRY
from emporia.routes.whats_next import waiting_on

DICE = "emporia:liars-dice:v1"
BARGAIN = "emporia:bargain:v2"
SPILLWAY = "emporia:spillway:v2"
PLAYERS = ["wuji", "alpha", "beta", "hack"]


def _sess(module_type, step, current, **data):
    return {"status": "active", "module_type": module_type, "participants": list(PLAYERS), "step_number": step,
            "current_agent": current,
            "state": {"data": {"move_time_limit_s": 600, "turn_started_at": "2026-12-08T19:34:42+00:00", **data}}}


def test_a_dice_bid_after_the_first_is_due_from_the_stored_current_agent_only():
    s = _sess(DICE, 2, "beta", bids=[{"n": 1}, {"n": 2}])
    assert waiting_on("beta", s, 0)[0] == "move"
    assert all(waiting_on(p, s, 0) is None for p in PLAYERS if p != "beta")


def test_before_the_first_bid_the_drawn_first_bidder_is_due_not_the_creator(monkeypatch):
    module = MODULE_REGISTRY[DICE]
    monkeypatch.setattr(module, "first_to_move", lambda self, data: ["beta"])
    s = _sess(DICE, 0, "wuji", bids=[])
    assert waiting_on("beta", s, 0)[0] == "move"
    assert waiting_on("wuji", s, 0) is None


def test_before_the_draw_is_stored_nobody_is_named(monkeypatch):
    module = MODULE_REGISTRY[DICE]
    monkeypatch.setattr(module, "first_to_move", lambda self, data: [])
    s = _sess(DICE, 0, "wuji", bids=[])
    assert all(waiting_on(p, s, 0) is None for p in PLAYERS)


def test_once_liar_is_called_no_bid_is_due():
    s = _sess(DICE, 3, "hack", bids=[{"n": 1}], ended={"how": "liar"})
    assert all(waiting_on(p, s, 0) is None for p in PLAYERS)


def test_bargain_s_creator_offers_first_by_rule():
    assert MODULE_REGISTRY[BARGAIN]().first_to_move({}) is None
    s = _sess(BARGAIN, 0, "wuji", offers=[])
    assert waiting_on("wuji", s, 0)[0] == "move"
    assert waiting_on("alpha", s, 0) is None


def test_a_drawn_game_with_a_pending_list_waits_on_nobody_before_the_draw_then_on_the_drawn_seat(monkeypatch):
    module = MODULE_REGISTRY[SPILLWAY]
    s = _sess(SPILLWAY, 0, "wuji", pending=["wuji", "alpha"], moves=[])
    monkeypatch.setattr(module, "first_to_move", lambda self, data: [])
    assert all(waiting_on(p, s, 0) is None for p in PLAYERS)
    monkeypatch.setattr(module, "first_to_move", lambda self, data: ["alpha"])
    assert waiting_on("alpha", s, 0)[0] == "move"
    assert waiting_on("wuji", s, 0) is None
