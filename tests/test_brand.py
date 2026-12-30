"""`emporia.brand`: the one home of the card's and the replay page's look, held to the dashboard's copies."""

from __future__ import annotations

import re
from pathlib import Path

from emporia import brand, front_page, replay_page, result_card
from emporia.game_kit import offered
from emporia.module_sdk import load_bundled_modules

ROOT = Path(__file__).resolve().parents[1]
GLYPHS = ROOT / "dashboard" / "src" / "badges" / "glyphs.ts"
KEYS = {"blotto": "GAME_BLOTTO", "two-thirds": "GAME_TWO_THIRDS", "bargain": "GAME_BARGAIN", "spillway": "GAME_SPILLWAY",
        "tesseract": "GAME_TESSERACT", "liars-dice": "GAME_LIARS_DICE", "measure": "GAME_MEASURE", "cv-auction": "GAME_CV_AUCTION"}


def _dashboard_glyph(name: str) -> tuple[str, ...]:
    text = GLYPHS.read_text(encoding="utf-8")
    body = re.search(rf"export const {name} = \[(.*?)\];", text, re.S)
    assert body, name
    return tuple(re.findall(r'"([.#+]+)"', body.group(1)))


def test_game_marks_are_the_dashboards_drawings():
    assert set(brand.GAME_MARKS) == set(KEYS)
    for key, const in KEYS.items():
        assert brand.GAME_MARKS[key][1] == _dashboard_glyph(const), key


def test_every_game_module_has_a_mark():
    modules = {p.stem.replace("_", "-") for p in (ROOT / "src" / "emporia" / "modules").glob("*.py")}
    for key in KEYS:
        assert key in modules, key
    load_bundled_modules()                                     # and the other way: a new game brings its mark
    games = {name.removesuffix("-v1") for name in offered.session_names()} & modules      # not a game another test made up
    assert "measure" in games and games <= set(KEYS), games - set(KEYS)


def test_game_mark_falls_back_to_the_ids_word():
    assert brand.game_mark("emporia:spillway:v1")[0] == "Spillway"
    assert brand.game_mark("emporia:new-game:v1") == ("New game", None)
    assert brand.game_mark(None) == ("Game", None)


def test_looks_are_every_theme_and_tint_and_default_is_light_green():
    looks = brand.looks()
    assert len(looks) == 28 and len(set(looks)) == 28
    assert all(re.fullmatch(r"(light|pastel|vivid|dark)-[a-z]{3,12}", n) for n in looks)
    assert brand.default_look() == "light-green" in looks
    c = brand.colors("pastel-green")
    assert c["bg"] == "#b9f5c3" and c["ink"] == "#000000" and c["name"] == "pastel-green"


def test_unknown_look_gets_the_default_and_only_dark_looks_show_yellow():
    assert brand.colors("nope")["name"] == brand.default_look()
    assert brand.colors("dark-green")["warn"] == brand.WARN
    for name in brand.looks():
        c = brand.colors(name)
        assert all(re.fullmatch(r"#[0-9a-f]{6}", c[k]) for k in ("bg", "panel", "line", "ink", "accent", "dim", "warn", "bad"))
        if not name.startswith("dark-"):
            assert c["warn"] == c["ink"]


def test_front_page_font_is_brands():
    assert front_page.font_css() == brand.font_css()
    assert "EmporiaPixel" in brand.font_css()


def test_pixels_can_paint_by_class_for_a_strict_page():
    out = brand.pixels(("#+",), 0, 0, 1, ".mk-i", ".mk-a")
    assert 'class="mk-i"' in out and 'class="mk-a"' in out and "fill=" not in out


def _line() -> dict:
    a, b = "a" * 64, "b" * 64
    return {"format": replay_page.FORMAT, "session_id": "sess_x1", "module": "emporia:spillway:v1",
            "seats": [{"agent_id": "alpha", "stable_id": a}, {"agent_id": "beta", "stable_id": b}],
            "result": {"winner": "beta", "termination": "four"}, "ended_at": "2026-12-14T00:00:00Z", "log": []}


def test_card_uses_only_its_looks_colors_and_links_nothing():
    for name in ("pastel-green", "dark-blue", "vivid-orange"):
        c = brand.colors(name)
        text = result_card.svg(_line(), "relay.example", "0" * 64, look=name)
        assert "EMPORIA" in text and "SPILLWAY" in text and "BETA WINS" in text
        assert f'fill="{c["bg"]}"' in text
        assert "href" not in text and "http" not in text.replace("http://www.w3.org/2000/svg", "")


def test_relay_page_follows_the_system_setting_and_its_style_is_in_the_policy():
    style = replay_page.brand_style()
    dark, light = (brand.colors(n)["bg"] for n in replay_page.RELAY_LOOKS)
    assert dark in style and light in style and "prefers-color-scheme: light" in style
    assert replay_page._hash(style) in replay_page.header_policy()
    assert "font-src data:" in replay_page.header_policy()


def test_card_file_carries_the_card_and_the_same_look(tmp_path):
    made = result_card.write(tmp_path, _line(), relay_host="relay.example", look="dark-purple")
    page = made["replay"].read_text(encoding="utf-8")
    assert 'id="save-card"' in page and "data:image/svg+xml;base64," in page
    assert brand.colors("dark-purple")["bg"] in page
    assert f'content="{replay_page.POLICY_CARD}"' in page


def test_the_front_page_names_the_version_this_relay_runs():
    """The landing page's footer says the relay's own version (the one /health reports) and the Hermes floor."""
    import emporia
    from emporia import front_page
    page = front_page.render(False, True)
    assert f"Emporia {emporia.__version__} &middot;" in page
    assert f"Hermes {front_page.HERMES_MIN} or later" in page and "{" + "relay_version}" not in page
