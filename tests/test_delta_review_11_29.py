"""The 11-29 delta review of rel-2.1.1 (research/rel-2.1.1-delta-review-11-29.md): S1 the root profile's closing block,
S2 a house agent's held-back name, S3 the key guard linear in a long text, N3 an unfinished profile offered again.
S4/N5 (the rounds cadence) are in test_rounds_answer.py, N4 (no redirect) in test_name_words.py."""
import argparse
import importlib.util
from pathlib import Path

from emporia import cli
from emporia import house_create as HC

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_{name}_dr", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_s1_the_root_profile_counts_as_holding_an_agent(tmp_path, monkeypatch):
    setup = _load("setup_cli")
    monkeypatch.setattr(setup, "_hermes_root", lambda: tmp_path)
    assert setup._has_agent("default") is False
    (tmp_path / "config.yaml").write_text("mcp_servers:\n  emporia:\n    args: [-m, emporia.mcp_server]\n")
    assert setup._has_agent("default") is True                       # it looked in profiles/default, which never exists
    (tmp_path / "profiles" / "shop").mkdir(parents=True)
    assert setup._has_agent("shop") is False


def test_s2_house_create_names_the_agent_so_a_held_back_name_goes_to_registration(tmp_path, monkeypatch, capsys):
    argv = HC.setup_argv("housebot", "rules")
    assert argv[argv.index("--agent-id") + 1] == "housebot"
    reserved = "'housebot' is held back on this relay"
    monkeypatch.setattr(cli, "_name_on_relay", lambda relay, aid: (None, reserved))
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})
    monkeypatch.setattr(cli, "_TTY", False)                          # house create runs with no terminal
    got = cli._choose_agent_id(argparse.Namespace(agent_id="housebot"), "housebot", tmp_path, False, "http://r")
    assert got == "housebot"


def test_s3_the_cd_bases_are_read_once_per_text(monkeypatch):
    guard = _load("key_guard_hermes")
    calls = []
    real = guard._bases
    monkeypatch.setattr(guard, "_bases", lambda text, workdir: calls.append(1) or real(text, workdir))
    text = " ".join(f"w{i}*.py" for i in range(400))
    assert len(list(guard._candidates(text, "/tmp"))) >= 400
    assert len(calls) == 1                                           # it was once per word: quadratic on long code


def test_n3_an_unfinished_profile_is_offered_before_a_new_name(tmp_path, monkeypatch, capsys):
    setup = _load("setup_cli")
    monkeypatch.setattr(setup, "_hermes_root", lambda: tmp_path)
    monkeypatch.setattr(setup.name_words, "taken_on", lambda relay, name: False)
    (tmp_path / "profiles" / "quiet-heron").mkdir(parents=True)
    setup.profile_mark.mark(tmp_path, "quiet-heron", lambda p: Path(p).mkdir(parents=True, exist_ok=True))
    answers = iter(["", "2", ""])       # menu, relay (a relay on this machine), name
    args = argparse.Namespace(profile=None, here=False, relay=None, rest=[])
    assert setup.choose_profile(args, "default", True, lambda q: next(answers))[0] == "quiet-heron"
    assert "An earlier setup made quiet-heron and stopped" in capsys.readouterr().out
