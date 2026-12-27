"""`supported_games`: short rows by default, one game's full entry with `game=`."""
import json
from types import SimpleNamespace

import pytest

from emporia import mcp_server as ms
from emporia.mcp_tools.sessions import supported_games
from emporia.module_sdk import list_available_modules, load_bundled_modules


@pytest.fixture
def relay(monkeypatch):
    load_bundled_modules()
    mods = [m for m in list_available_modules() if m["module_type"] in
            ("emporia:blotto:v2", "emporia:liars-dice:v1", "emporia:tesseract:v2")]
    wide = [{"name": "tide", "rules": "a tide game"}]

    def request(method, url, **kw):
        body = {"modules": mods} if url.endswith("/modules") else {"games": wide}
        return SimpleNamespace(status_code=200, json=lambda: json.loads(json.dumps(body)))

    monkeypatch.setattr(ms, "_bearer_request", request)
    return mods


def test_without_a_game_each_gets_one_short_row(relay):
    out = supported_games()
    rows = {r["module_type"]: r for r in out["modules"]}
    assert set(rows) == {m["module_type"] for m in relay}
    blotto = rows["emporia:blotto:v2"]
    assert blotto["name"] == "blotto" and blotto["players"] == "2" and blotto["offered"] is True
    assert "move_time_limit_s" in blotto["clock"] and "how_to_play" not in blotto and "rules" not in blotto
    assert rows["emporia:liars-dice:v1"]["players"] == "2-6"
    assert out["relay_wide"][0]["name"] == "tide" and len(json.dumps(out)) < 3000


@pytest.mark.parametrize("asked", ["blotto", "Blotto", "emporia:blotto:v2"])
def test_one_game_is_the_relays_whole_entry(relay, asked):
    out = supported_games(game=asked)
    assert out["modules"] == [next(m for m in relay if m["module_type"] == "emporia:blotto:v2")]


def test_a_relay_wide_game_and_an_unknown_one(relay):
    assert supported_games(game="tide")["relay_wide"][0]["name"] == "tide"
    out = supported_games(game="chess")
    assert out["success"] is False and "blotto" in out["error"] and "tide" in out["error"]
