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
        assert (rec.title or rec.value) in text, key
    assert "tokens a day" in text                       # what rounds cost is said before the yes
    assert "{channel}" not in text
    assert "emporia wallet create NAME" in text and "…" not in text   # what waits, and no line cut short


def test_setup_shows_the_preview_before_it_asks(monkeypatch, capsys):
    asked = []

    def fake_ask(question, default):
        asked.append(capsys.readouterr().out)
        return True

    monkeypatch.setattr(template, "ask", fake_ask)
    assert template._fast_path(None) is True
    shown = asked[0]
    assert shown.index("What will this agent do?") < shown.index("Use the recommended settings for everything?")
    assert "How often should it act on its own?" in shown
