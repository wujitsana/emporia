"""One registry of settings (`emporia.settings_registry`): the relay's table and the agent's table are rows of one
class, and the hand-kept name lists and the plugin's copies are pinned to it."""
import importlib.util
import re
from pathlib import Path

from emporia import agent_env, agent_settings, hermes_settings, relay_config, settings_registry as reg

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("kgn", ROOT / "hermes_plugin" / "emporia" / "key_guard_names.py")
names = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(names)


def test_both_tables_are_one_class_and_one_list():
    assert relay_config.Setting is agent_settings.Setting is reg.Setting
    assert reg.all_settings() == (*relay_config.SETTINGS, *agent_settings.SETTINGS)
    assert {s.scope for s in relay_config.SETTINGS} == {"relay"} and {s.scope for s in agent_settings.SETTINGS} == {"agent"}
    listed = [s.name for s in reg.all_settings()]
    assert len(listed) == len(set(listed)), "a name is one setting on one side"


def test_an_agents_stored_settings_are_known_to_every_hand_kept_list():
    """Each agent setting stored in a profile .env is handed to the runtime, held for the person by the key guard,
    and never one of the relay-only names."""
    held = [re.compile(p + "$") for p in (*names.PERSON_SETTINGS, *names.LIMIT_SETTINGS)]
    handed = set(agent_env.LITERAL_NAMES) | set(agent_env.GATEWAY_ONLY)
    for s in agent_settings.SETTINGS:
        if not s.env:
            continue
        assert s.env in handed, f"{s.env}: add it to agent_env.LITERAL_NAMES"
        assert any(p.match(s.env) for p in held), f"{s.env}: the key guard does not hold it for the person"
        assert s.env not in agent_env.RELAY_ONLY_NAMES
        assert s.env_name == s.env


def test_the_relay_only_names_that_are_settings_are_relay_settings():
    by_name = {s.name: s for s in reg.all_settings()}
    for n in agent_env.RELAY_ONLY_NAMES:
        if n in by_name:
            assert by_name[n].scope == "relay", n
    stored = {s.env for s in agent_settings.SETTINGS if s.env and s.env != "EMPORIA_MAX_OPEN_GAMES"}
    assert stored <= hermes_settings.PLAIN_SETTINGS
