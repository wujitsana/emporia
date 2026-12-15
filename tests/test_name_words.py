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
    answers = iter(["", "2", ""])                                  # Enter (profile), 2 (relay on this machine), Enter (name)
    args = argparse.Namespace(profile=None, here=False, relay=None, rest=[])
    name, new = setup.choose_profile(args, "default", True, lambda q: next(answers))
    assert new and re.fullmatch(r"[a-z]+-[a-z]+", name)
    assert "also the agent's name on the relay" in capsys.readouterr().out


def test_taken_on_reads_the_relays_answer_and_never_blocks_on_silence(monkeypatch):
    import io
    import json
    asked = []

    def answer(available):
        class Opener:
            def open(self, url, timeout):
                asked.append(url)
                return io.BytesIO(json.dumps({"available": available}).encode())
        monkeypatch.setattr(name_words.urllib.request, "build_opener", lambda *handlers: Opener())
    answer(False)
    assert name_words.taken_on("https://r.test/", "amber-heron") is True
    assert asked == ["https://r.test/agents/amber-heron/available"]
    answer(True)
    assert name_words.taken_on("https://r.test", "amber-heron") is False
    class Down:
        def open(self, url, timeout):
            raise OSError("down")
    monkeypatch.setattr(name_words.urllib.request, "build_opener", lambda *handlers: Down())
    assert name_words.taken_on("https://r.test", "amber-heron") is False
    assert name_words.taken_on("", "amber-heron") is False


def test_with_relay_given_the_profile_question_offers_a_name_that_relay_says_is_free(monkeypatch):
    import argparse
    setup = _plugin_setup()
    monkeypatch.setattr(setup, "_profile_exists", lambda name: False)
    checked = []

    def taken_on(relay, name):
        checked.append((relay, name))
        return len(checked) == 1                                     # the first pair is taken there, the next is free
    monkeypatch.setattr(setup.name_words, "taken_on", taken_on)
    answers = iter(["", ""])
    args = argparse.Namespace(profile=None, here=False, relay="relay.example.net", rest=[])
    name, _ = setup.choose_profile(args, "default", True, lambda q: next(answers))
    assert [r for r, _ in checked] == ["https://relay.example.net"] * 2    # a bare host is made whole first
    assert name == checked[1][1] != checked[0][1]


def test_taken_on_does_not_follow_a_redirect():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path.startswith("/agents/"):
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"available": false}')

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        assert name_words.taken_on(f"http://127.0.0.1:{server.server_port}", "amber-heron") is False
    finally:
        server.server_close()
    assert hits == ["/agents/amber-heron/available"]                # never went to /elsewhere


def test_a_run_of_name_checks_stops_at_its_overall_deadline_and_says_so(capsys):
    import time
    budget = name_words.Budget(0.05)
    seen = []

    def slow(n):
        seen.append(n)
        time.sleep(0.06)
        return True                                                  # every pair refused: it would try all twelve

    assert name_words.suggest(slow, budget=budget) == ""
    assert len(seen) == 1                                            # no second check after the deadline
    out = capsys.readouterr().out
    assert "slow to answer" in out and "0.05 seconds" in out and "checked again when the agent registers" in out
    assert name_words.suggest(lambda n: False, budget=name_words.Budget(60))     # in time: a pair, no message
    assert capsys.readouterr().out == ""


def test_the_relay_is_asked_once_before_the_profile_name(monkeypatch):
    import argparse
    setup = _plugin_setup()
    monkeypatch.setattr(setup, "_profile_exists", lambda name: False)
    checked = []
    monkeypatch.setattr(setup.name_words, "taken_on", lambda relay, name: checked.append(relay) or False)
    # profile; relay (rel-setup slice 7: one typed address, no list): an address that is none, Enter (asked again), a good address; then the name
    answers = iter(["", "not a relay!", "", "relay.example.net", ""])
    args = argparse.Namespace(profile=None, here=False, relay=None, rest=[])
    name, new = setup.choose_profile(args, "default", True, lambda q: next(answers))
    assert new and args.relay == "relay.example.net" and checked == ["https://relay.example.net"]
    assert args.rest == []                                          # the runtime is not asked to ask again
    answers = iter(["", "local", ""])                                # a relay on this machine (typed `local`)
    args = argparse.Namespace(profile=None, here=False, relay=None, rest=["--", "--role", "x"])
    setup.choose_profile(args, "default", True, lambda q: next(answers))
    assert args.relay is None and args.rest == ["--", "--role", "x", "--relay-pick", "local"]


def test_the_runtime_takes_the_plugins_relay_answer_without_asking_again(monkeypatch):
    from emporia.cli import setup as cli_setup
    asked = []
    monkeypatch.setattr(cli_setup, "_choose_relay", lambda current="": asked.append(current) or "https://x.test")
    monkeypatch.setattr(cli_setup, "health", lambda timeout=2, url=None: {"status": "ok"})
    assert cli_setup._pick_relay("") == "https://x.test" and asked == [""]
    assert cli_setup._pick_relay("https://old.test", "local") == cli_setup.LOCAL_RELAY and asked == [""]
    started = []
    monkeypatch.setattr(cli_setup, "health", lambda timeout=2, url=None: None)
    monkeypatch.setattr(cli_setup, "_start_local_relay", lambda cur: started.append(cur) or cli_setup.LOCAL_RELAY)
    assert cli_setup._pick_relay("c", "local") == cli_setup.LOCAL_RELAY and started == ["c"]
