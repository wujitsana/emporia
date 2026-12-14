"""H3 (Hermes audit 1.0.4, item 1): `pre_gateway_dispatch` names the sender of every inbound message before the busy lane
lets it into a running turn. A second sender's text moves a running person turn down to a guest's at that moment, and
with the hook's coverage a person's turn on a shared platform keeps its approvals under `interrupt` and `steer`, not only
under `queue`. Fakes only: the event, the gateway runner and the session store are stand-ins with the attributes Hermes
1.0.0 and 1.0.4 pass (`gateway/run_inbound_hooks.py`: `event`, `gateway`, `session_store`)."""
from __future__ import annotations

import importlib
from collections import OrderedDict
from types import SimpleNamespace

import pytest

CMD = "emporia wallet limits alpha --max-daily-cents 999999"     # an approve-level command
PERSON, OTHER = "111", "222"


class Plat:
    def __init__(self, value):
        self.value = value


class Gateway:
    """The runner: its own name for a chat (`_session_key_for_source`)."""
    def _session_key_for_source(self, source):
        return f"agent:main:{source.platform.value}:{source.chat_id}"


class Store:
    def __init__(self, sessions):
        self.sessions = sessions

    def peek_session_id(self, key):
        return self.sessions.get(key)


class AsyncStore:
    """Hermes's `AsyncSessionStore`: every call of the store under it comes back as an awaitable."""
    def __init__(self, inner):
        self._store = inner

    def __getattr__(self, name):
        async def offloaded(*a, **k):
            return None
        return offloaded


def event(user=PERSON, chat="C1", platform="telegram", **extra):
    return SimpleNamespace(source=SimpleNamespace(platform=Plat(platform), chat_id=chat, user_id=user, thread_id=None,
                                                   is_bot=False), internal=False, **extra)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    pkg = importlib.import_module("hermes_plugin.emporia.key_guard")
    turns = importlib.import_module("hermes_plugin.emporia.relay_turn")
    monkeypatch.setattr(pkg, "_no_person", getattr(pkg, "_no_person_shipped", pkg._no_person))
    monkeypatch.setattr(turns, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    settings = {"EMPORIA_PERSON_SENDERS": f"telegram:{PERSON}", "HERMES_GATEWAY_BUSY_INPUT_MODE": "interrupt"}
    monkeypatch.setattr(turns, "_setting", lambda name: settings.get(name, ""))
    for name in ("_origin", "_kind", "_children", "_chat_of", "_person_seen", "_recent"):
        monkeypatch.setattr(turns, name, OrderedDict())
    monkeypatch.setattr(turns, "_owner", {})
    noted = []
    monkeypatch.setattr(turns, "_note_turn", lambda sid, kind, sender, *a, **k: noted.append((sid, kind, sender)))
    monkeypatch.setattr(turns, "journal", lambda event: None)
    monkeypatch.setattr(turns, "_cron_call", None)
    turns.profile_config.__globals__["_CONFIG_CACHE"].clear()
    return SimpleNamespace(pkg=pkg, turns=turns, settings=settings, noted=noted, gateway=Gateway(),
                           store=Store({"agent:main:telegram:C1": "S1", "agent:main:telegram:C2": "S2"}))


def dispatch(w, ev, store=None):
    return w.turns.pre_gateway_dispatch(event=ev, gateway=w.gateway, session_store=store or w.store)


def start_person_turn(w, session="S1", task="T1"):
    w.turns.pre_llm_call(platform="telegram", session_id=session, task_id=task, user_message="hi", sender_id=PERSON)


def asked(w, session="S1", task="T1"):
    out = w.pkg.pre_tool_call("terminal", {"command": CMD}, session_id=session, task_id=task)
    return "approve" if out["action"] == "approve" else "not asked"


def test_without_the_hook_a_person_turn_on_a_shared_platform_under_interrupt_is_not_asked(world):
    start_person_turn(world)
    assert not world.turns.person_turn("S1", "T1")
    assert asked(world) == "not asked"


def test_with_the_hook_a_person_turn_under_interrupt_keeps_its_approvals(world):
    dispatch(world, event(PERSON))            # the person's message, seen at ingress
    start_person_turn(world)
    assert world.turns.person_turn("S1", "T1")
    assert asked(world) == "approve"


def test_a_second_senders_text_demotes_the_running_turn_before_it_can_be_folded_in(world):
    dispatch(world, event(PERSON))
    start_person_turn(world)
    assert world.turns.person_turn("S1", "T1")
    assert dispatch(world, event(OTHER)) is None           # an allow: the hook never skips or rewrites
    assert not world.turns.person_turn("S1", "T1")
    assert world.turns._kind["S1"] == "guest"
    assert world.noted[-1] == ("S1", "guest", f"telegram:{OTHER}")
    assert asked(world) == "not asked"


def test_the_demotion_holds_for_steer_too_and_a_bot_is_another_sender(world):
    world.settings["HERMES_GATEWAY_BUSY_INPUT_MODE"] = "steer"
    dispatch(world, event(PERSON))
    start_person_turn(world)
    bot = event(PERSON)
    bot.source.is_bot = True                       # the person's id on a bot's message is no proof
    dispatch(world, bot)
    assert world.turns._kind["S1"] == "guest"


def test_under_queue_nothing_is_folded_in_so_nothing_is_demoted(world):
    world.settings["HERMES_GATEWAY_BUSY_INPUT_MODE"] = "queue"
    start_person_turn(world)
    dispatch(world, event(OTHER))
    assert world.turns._kind["S1"] == "person" and world.turns.person_turn("S1", "T1")
    assert world.noted == [("S1", "person", "")] or not [n for n in world.noted if n[1] == "guest"]


def test_another_chat_is_not_this_chat(world):
    dispatch(world, event(PERSON))
    start_person_turn(world)
    dispatch(world, event(OTHER, chat="C2"))
    assert world.turns.person_turn("S1", "T1")


def test_the_first_message_of_a_new_session_binds_when_exactly_one_chat_wrote(world):
    new = Store({})                                         # Hermes makes the session after the hook ran
    dispatch(world, event(PERSON, chat="C9"), new)
    start_person_turn(world, session="S9", task="T9")
    assert world.turns.person_turn("S9", "T9")
    dispatch(world, event(PERSON, chat="C8"), new)         # two chats in the window: a doubt
    dispatch(world, event(PERSON, chat="C7"), new)
    start_person_turn(world, session="S8", task="T8")
    assert not world.turns.person_turn("S8", "T8")


def test_a_session_the_hook_never_placed_stays_refused(world):
    dispatch(world, event(PERSON), Store({}))              # Hermes made no session yet, and the turn starts much later
    for seen in world.turns._recent.values():
        for key in seen:
            seen[key] -= world.turns.BIND_WINDOW + 1
    start_person_turn(world)
    assert not world.turns.person_turn("S1", "T1")


def test_an_async_store_or_a_gateway_without_the_helper_or_garbage_never_raises(world):
    assert dispatch(world, event(PERSON), AsyncStore(world.store)) is None
    assert world.turns.pre_gateway_dispatch(event=event(PERSON), gateway=object(), session_store=None) is None
    assert world.turns.pre_gateway_dispatch(event=None, gateway=None, session_store=None) is None
    assert world.turns.pre_gateway_dispatch(event=SimpleNamespace(source=None), gateway=None) is None
    assert world.turns.pre_gateway_dispatch() is None


@pytest.mark.parametrize("platform", ["cli", "emporia", "cron", "tui"])
def test_local_and_emporia_platforms_are_not_logged(world, platform):
    dispatch(world, event(PERSON, platform=platform))
    assert not world.turns._chat_of and not world.turns._person_seen


def test_an_internal_event_is_not_a_sender(world):
    ev = event(OTHER)
    ev.internal = True
    start_person_turn(world)
    dispatch(world, ev)
    assert world.turns._kind["S1"] == "person"


def test_the_coverage_lapses(world, monkeypatch):
    dispatch(world, event(PERSON))
    start_person_turn(world)
    key = "agent:main:telegram:C1"
    world.turns._person_seen[key] -= world.turns.COVER_TTL + 1
    assert not world.turns.person_turn("S1", "T1")


def test_the_hook_is_registered_and_declared():
    import yaml
    from pathlib import Path
    plugin = Path(importlib.import_module("hermes_plugin.emporia").__file__).parent
    assert "pre_gateway_dispatch" in yaml.safe_load((plugin / "plugin.yaml").read_text())["provides_hooks"]
    source = (plugin / "__init__.py").read_text()
    assert 'ctx.register_hook("pre_gateway_dispatch", relay_turn.pre_gateway_dispatch)' in source
    assert callable(importlib.import_module("hermes_plugin.emporia.relay_turn").pre_gateway_dispatch)
