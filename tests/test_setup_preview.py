"""Before "use the recommended settings for everything?", setup shows what those settings are: each question the fast
path answers, its recommended answer and what that answer does (rounds' token cost included)."""
from emporia import setup_choices as sc
from emporia.cli import template


def test_the_preview_names_every_answer_the_fast_path_takes():
    text = "\n".join(sc.recommended_preview())
    for key in sc.FAST_PATH_KEYS:
        if key in sc.WALLET_ONLY_KEYS:          # no wallet by default: these wait until one is added
            assert sc.CHOICES[key].question not in text, key
            continue
        c = sc.CHOICES[key]
        rec = next(o for o in c.options if o.recommended)
        assert c.question.replace("{channel}", "your chat") in text, key
        assert (rec.title or rec.value) in text or key == "about", key     # the bio is asked nowhere here: "none for now"
    assert "How often should it act on its own?" not in text    # rounds are asked either way (_ask_rounds)
    assert "{channel}" not in text
    assert "emporia wallet create NAME" in text and "…" not in text   # what waits, and no line cut short


def test_setup_shows_the_preview_before_it_asks(monkeypatch, capsys):
    asked = []

    def fake_ask(question, default):
        asked.append(capsys.readouterr().out + question)
        return True

    monkeypatch.setattr(template, "ask", fake_ask)
    import argparse
    args = argparse.Namespace()
    assert template._fast_path(args) is True and args.notices_shown is False, "no channel named: the yes covers no notices"
    shown = asked[0]
    assert shown.index("What tools does it get?") < shown.index("Use the recommended settings for everything?")
    assert "asked either way" in shown and "model turn on your account" in shown


def test_the_recommended_path_still_asks_how_often_it_acts_alone(monkeypatch):
    """Rounds spend the person's tokens, so the one yes does not choose them: the question is asked, with off."""
    import argparse
    seen = {}

    def fake_choose(question, options, default=0):
        seen["question"], seen["values"] = question, [v for v, _ in options]
        return "off"

    monkeypatch.setattr(template, "choose", fake_choose)
    args = argparse.Namespace(rounds="", register=False)
    template._recommend(args, existing=False)
    assert seen["question"] == "How often should it act on its own?"
    assert "off" in seen["values"] and "4h" in seen["values"]
    assert args.rounds == "off" and args.register is True


def test_a_rounds_flag_is_not_asked_again(monkeypatch):
    import argparse
    monkeypatch.setattr(template, "choose", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
    args = argparse.Namespace(rounds="8h", register=False)
    template._recommend(args, existing=False)
    assert args.rounds == "8h"
