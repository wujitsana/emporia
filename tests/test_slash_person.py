"""Agent-security audit 12-10, finding 5: `/emporia` in a chat obeys only the person.

Hermes passes the handler `platform` and `source` (the sender, `source.user_id`; hermes_cli/plugin_command_dispatch.py,
gateway/run_inbound_hooks.py). On a messaging platform any admitted sender may type a slash command; Emporia already
names the person there (`turn_kinds.is_person`: EMPORIA_PERSON_SENDERS, or the one allowed user). Everyone else may
see only the plain views (help, games, quests, lore); settings, pause and resume, approvals and the private views are
refused before anything runs. The CLI and the other local surfaces are the person, as before."""
import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "hermes_plugin" / "emporia"

if "emporia_plugin_pkg" not in sys.modules:
    spec = importlib.util.spec_from_file_location("emporia_plugin_pkg", PLUGIN / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN)])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["emporia_plugin_pkg"] = pkg
    spec.loader.exec_module(pkg)
sc = importlib.import_module("emporia_plugin_pkg.slash_command")
setup_cli = sc.setup_cli

PERSON, GUEST = SimpleNamespace(user_id="111"), SimpleNamespace(user_id="999")
GATED = ["", "status", "wake open", "wake", "features on games", "features", "rounds on --every 2h", "rounds",
         "pause", "resume", "deny abc123", "approve abc123", "pending", "inbox", "labs", "activity", "settings",
         "card", "next", "doctor", "nonsense words", "notices", "notices on", "notices off", "notices on push every 3h", "web"]


@pytest.fixture
def ran(tmp_path, monkeypatch):
    """No runtime is started: every CLI call is recorded instead."""
    calls = []
    settings = {"EMPORIA_AGENT_ID": "alice", "EMPORIA_PERSON_SENDERS": "telegram:111"}
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "runtime")
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: tmp_path / "profiles" / "alice")
    monkeypatch.setattr(setup_cli, "_setting", lambda name: settings.get(name, ""))
    monkeypatch.setattr(sc.subprocess, "run", lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(
        argv, 0, "ok\n", ""))
    return calls


@pytest.mark.parametrize("raw", GATED)
def test_a_guest_in_a_chat_is_refused_before_anything_runs(ran, raw):
    assert sc.handle(raw, platform="telegram", source=GUEST) == sc.NOT_THE_PERSON
    assert ran == [], "nothing was run for a guest"


@pytest.mark.parametrize("raw", ["wake closed", "pause", "deny abc123", "inbox"])
def test_a_messaging_sender_with_no_id_is_not_the_person(ran, raw):
    assert sc.handle(raw, platform="discord", source=SimpleNamespace(user_id=None)) == sc.NOT_THE_PERSON
    assert sc.handle(raw, platform="telegram", source=SimpleNamespace(user_id="")) == sc.NOT_THE_PERSON
    assert sc.handle(raw, platform="webhook", source=PERSON) == sc.NOT_THE_PERSON      # a payload, never a person
    assert ran == []


def test_the_person_named_on_the_platform_runs_everything(ran):
    out = sc.handle("wake closed", platform="telegram", source=PERSON)
    assert out != sc.NOT_THE_PERSON and ran and ran[-1][3:] == ["wake", "closed"]


def test_the_local_surfaces_are_the_person(ran):
    for platform in ("", "cli", "tui", "desktop", "webapp"):
        assert sc.handle("wake closed", platform=platform, source=None) != sc.NOT_THE_PERSON, platform
    assert sc.handle("wake closed") != sc.NOT_THE_PERSON          # an older Hermes passes no platform


def test_a_session_that_began_in_a_chat_and_is_opened_on_this_machine_is_the_persons(ran):
    """The TUI and the Desktop pass the session's first platform and no `source` (review F11): the messaging gateway
    always passes the message's source, so no source is a local caller."""
    assert sc.handle("pause", platform="telegram", source=None) != sc.NOT_THE_PERSON


def test_the_refusal_tells_the_person_how_to_name_themselves():
    assert "EMPORIA_PERSON_SENDERS=platform:" in sc.NOT_THE_PERSON


@pytest.mark.parametrize("raw", ["help", "games", "quests", "lore"])
def test_anyone_admitted_sees_the_plain_views(ran, raw):
    assert sc.handle(raw, platform="telegram", source=GUEST) != sc.NOT_THE_PERSON


def test_the_one_allowed_user_is_the_person_when_none_is_named(ran, monkeypatch):
    monkeypatch.setattr(setup_cli, "_setting", lambda name: {"EMPORIA_AGENT_ID": "alice",
                                                             "TELEGRAM_ALLOWED_USERS": "111"}.get(name, ""))
    assert sc.handle("pause", platform="telegram", source=PERSON) != sc.NOT_THE_PERSON
    assert sc.handle("pause", platform="telegram", source=GUEST) == sc.NOT_THE_PERSON


def test_a_relay_conversation_is_still_refused_first(ran):
    assert sc.handle("help", platform="emporia", source=PERSON) == "Not available from a relay conversation."


def test_the_refusal_names_no_release_and_no_history():
    text = sc.NOT_THE_PERSON.lower()
    assert not any(w in text for w in ("retired", "removed", "no longer", "2.1"))
