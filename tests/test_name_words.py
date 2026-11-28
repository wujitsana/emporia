"""The suggested names (`amber-heron`): the plugin's copy is the runtime's, every word is plain and clear of what
relays reserve, every pair is a name both Hermes and a relay take, and the plugin's profile question offers one."""
import importlib.util
import random
import re
from pathlib import Path

from emporia import name_words
from emporia import relay_server as rs

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"


def _plugin_setup():
    spec = importlib.util.spec_from_file_location("emporia_setup_cli_nw", PLUGIN / "setup_cli.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_plugin_carries_the_runtimes_words_exactly():
    assert (PLUGIN / "name_words.py").read_bytes() == (REPO / "src" / "emporia" / "name_words.py").read_bytes(), \
        "copy src/emporia/name_words.py to hermes_plugin/emporia/name_words.py"


def test_every_word_is_plain_and_no_pair_wears_a_reserved_word():
    words = (*name_words.ADJECTIVES, *name_words.NOUNS)
    assert len(set(words)) == len(words), "a word is listed twice"
    assert all(re.fullmatch(r"[a-z]{3,8}", w) for w in words)
    assert not set(words) & (set(rs._AFFIX_WORDS) | set(rs.RESERVED_AGENT_IDS))
    setup = _plugin_setup()
    for adj in name_words.ADJECTIVES:
        for noun in name_words.NOUNS:
            name = f"{adj}-{noun}"
            assert rs._AGENT_ID_RE.match(name) and setup._valid_profile_name(name), name


def test_suggest_skips_what_is_unusable_and_gives_up_cleanly():
    rng = random.Random(7)
    first = name_words.suggest(rng=random.Random(7))
    assert name_words.suggest(lambda n: n == first, rng=rng) != first
    assert name_words.suggest(lambda n: True, tries=3) == ""


def test_the_profile_question_offers_a_pair_that_is_not_an_existing_profile(monkeypatch, capsys):
    import argparse
    setup = _plugin_setup()
    taken = set()
    monkeypatch.setattr(setup, "_profile_exists", lambda name: name in taken or taken.add(name) is not None)
    answers = iter(["", ""])                                       # Enter, Enter
    args = argparse.Namespace(profile=None, here=False, relay="https://r.test", rest=[])
    name, new = setup.choose_profile(args, "default", True, lambda q: next(answers))
    assert new and re.fullmatch(r"[a-z]+-[a-z]+", name)
    assert "also the agent's name on the relay" in capsys.readouterr().out
