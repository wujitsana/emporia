"""Setup recommends typing a relay's URL, names the public relay only as an example, and never fills one in."""

from emporia import cli, setup_choices as sc
from emporia.cli import relay_host

HOST = "emporia.wujitsana.net"


def test_option_order_and_recommended():
    rc = sc.relay_choice()
    assert [o.value for o in rc.options] == ["remote", "local"]
    assert [o.value for o in rc.options if o.recommended] == ["remote"]
    assert all(HOST not in o.value + o.effect + o.title for o in rc.options)   # no address in the menu


def _pick_remote(monkeypatch, answers):
    monkeypatch.setattr(relay_host, "choose", lambda q, options, default=0: "remote")
    monkeypatch.setattr(relay_host, "health", lambda **k: None)
    monkeypatch.setattr(relay_host, "_relays_in_use", lambda: {})
    monkeypatch.setattr(relay_host, "_check_relay_url", lambda t: f"https://{t}" if "." in t else "")
    given = iter(answers)
    asked = []

    def fake_prompt(q, default=""):
        asked.append(default)
        return next(given, "")
    monkeypatch.setattr(relay_host, "prompt", fake_prompt)
    return asked


def test_menu_lists_the_typed_option_first(monkeypatch):
    seen = {}
    monkeypatch.setenv("EMPORIA_RELAY_URL", "")
    monkeypatch.setattr(relay_host, "choose", lambda q, options, default=0: seen.update(o=options, d=default) or "later")
    monkeypatch.setattr(relay_host, "health", lambda **k: None)
    monkeypatch.setattr(relay_host, "_relays_in_use", lambda: {})
    relay_host._choose_relay()
    assert [k for k, _ in seen["o"]][0] == "remote" and seen["d"] == 0
    assert not any(HOST in k for k, _ in seen["o"])


def test_empty_answer_never_returns_a_url(monkeypatch):
    asked = _pick_remote(monkeypatch, [])
    assert relay_host._choose_relay() == ""
    assert len(asked) == 5 and set(asked) == {""}          # Enter goes back to the list twice, then re-asks; never prefilled


def test_enter_goes_back_to_the_list(monkeypatch):
    menus = []
    _pick_remote(monkeypatch, [""])
    monkeypatch.setattr(relay_host, "choose", lambda q, options, default=0: menus.append(1) or ("remote" if len(menus) == 1 else "later"))
    relay_host._choose_relay("http://127.0.0.1:9")
    assert len(menus) == 2                                   # the empty answer showed the list again


def test_typed_address_is_returned(monkeypatch):
    _pick_remote(monkeypatch, ["", HOST])
    assert relay_host._choose_relay() == f"https://{HOST}"


def test_no_terminal_does_not_pick_one(monkeypatch):
    monkeypatch.delenv("EMPORIA_RELAY_URL", raising=False)
    assert cli.default_relay("") == ""


def test_no_public_relay_address_in_setup_code():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    files = [root / "src/emporia/setup_choices.py", root / "src/emporia/cli/relay_host.py",
             root / "hermes_plugin/emporia/setup_cli.py", *(root / "src/emporia/cli").glob("setup*.py")]
    bad = [str(f) for f in files if f.exists() and "wujitsana.net" in f.read_text(encoding="utf-8")]
    assert not bad, bad
