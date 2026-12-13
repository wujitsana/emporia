"""One registry of settings (`emporia.settings_registry`): the relay's table and the agent's table are rows of one
class, and the hand-kept name lists and the plugin's copies are pinned to it."""
import importlib.util
import re
from pathlib import Path

import pytest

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


# ---------------------------------------------------------------------------------------------------------------
# Who changes a setting, and the hub reading its environment through the registry (S11)
# ---------------------------------------------------------------------------------------------------------------

# A setting the agent may change itself is its own presentation, never a limit. These fragments (of the name, the label,
# the group or the env name, upper-cased) and kinds mark every cap, money, key, wake/rounds, features/tools or
# relays-joined setting.
FORBIDDEN_FOR_AGENT_FRAGMENTS = ("CAP", "LIMIT", "MAX", "SPEND", "CENT", "PAY", "WALLET", "MONEY", "MAINNET", "APPROVAL",
                                 "BUDGET", "DAILY", "TURN", "KEY", "SIGNER", "WAKE", "WAKING", "ROUND", "FEATURE", "TOOL",
                                 "RELAY", "FEDERAT", "LINK", "NETWORK", "PLAYBOOK")
FORBIDDEN_FOR_AGENT_KINDS = ("count", "cents", "wake", "rounds", "networks", "preset", "key", "keys", "stable_ids", "url", "urls")


def test_every_setting_says_who_changes_it():
    assert {s.who for s in relay_config.SETTINGS} == {"operator"}
    assert {s.who for s in relay_config.UNLISTED} <= {"operator", "internal"}
    assert {s.who for s in agent_settings.SETTINGS} <= {"person", "agent"}


def test_nothing_the_agent_may_change_itself_is_a_cap_money_key_wake_tool_or_relays_joined_setting():
    for s in agent_settings.SETTINGS:
        if s.who != "agent":
            continue
        text = " ".join((s.name, s.label, s.group, s.env)).upper()
        assert not [f for f in FORBIDDEN_FOR_AGENT_FRAGMENTS if f in text], s.name
        assert s.kind not in FORBIDDEN_FOR_AGENT_KINDS, s.name
    # the rule bites: every row of the groups it forbids is the person's
    for s in agent_settings.SETTINGS:
        if s.group in ("Activity", "Money", "Waking", "Tools", "Playbook"):
            assert s.who == "person", s.name


def test_the_unlisted_rows_are_neither_shown_nor_documented():
    unlisted = {s.name for s in relay_config.UNLISTED}
    assert not unlisted & {s.name for s in relay_config.SETTINGS}
    assert not unlisted & {s.name for s in reg.all_settings()}
    assert set(relay_config.BY_NAME) == {s.name for s in relay_config.SETTINGS}


# the hub and the registry that moved out of it (S5) read the settings the hub always read
HUB_SOURCE = (ROOT / "src" / "emporia" / "relay_server.py").read_text() + (ROOT / "src" / "emporia" / "agent_registry.py").read_text()
# Reads of the environment the hub may still make itself: none. (`os.environ.update(HOME=...)` in drop_privileges writes the
# process's home after it changes user; it reads nothing.)
HUB_ENV_READ_EXCEPTIONS: set[str] = set()


def test_the_hub_reads_no_environment_variable_but_through_the_registry():
    direct = set(re.findall(r'os\.(?:getenv|environ\.get)\(\s*["\']([A-Za-z0-9_]+)["\']', HUB_SOURCE))
    direct |= set(re.findall(r'os\.environ\[\s*["\']([A-Za-z0-9_]+)["\']\s*\]', HUB_SOURCE))
    assert direct == HUB_ENV_READ_EXCEPTIONS


def test_every_setting_the_hub_reads_is_a_row():
    named = re.findall(r'relay_config\.value\(\s*"([A-Za-z0-9_]+)"', HUB_SOURCE)
    assert named and len(named) == len(re.findall(r'relay_config\.value\(', HUB_SOURCE)), "a value() call names its setting as a literal"
    for n in named:
        assert n in relay_config._ROWS, n


# What the hub's own code defaulted each name to before it read through the registry: an unset variable reads as this.
HUB_DEFAULTS = {
    "EMPORIA_MODULES": "", "EMPORIA_RELAY_PORT": 8088, "EMPORIA_RELAY_HOST": "127.0.0.1",
    "EMPORIA_X402_NETWORKS": "", "EMPORIA_X402_ENABLED": False, "EMPORIA_ALLOW_LIVE_RELAY_IN_PROFILE": "",
    "EMPORIA_KEYS_DIR": "", "EMPORIA_RELAY_URL": "http://localhost:8088", "EMPORIA_RELAY_ID": "",
    "EMPORIA_REQUIRE_CHALLENGE": True, "EMPORIA_MAX_TOTAL_SPEND_CENTS": 0, "EMPORIA_LOG_DIR": "./.local/logs",
    "FEDERATED_RELAYS": "", "EMPORIA_OPERATOR_STABLE_ID": "", "EMPORIA_HOUSE_STABLE_IDS": "",
    "EMPORIA_AGENTS_PER_OPERATOR": "5", "EMPORIA_VOUCHED_STABLE_IDS": "", "EMPORIA_AGENT_ID": "",
    "EMPORIA_MAX_FEDERATION_RESPONSE_BYTES": 8 * 1024 * 1024, "MIN_RATIONALE_CHARS": 15,
    "BOT_FINGERPRINTS": "stockfish,engine_move,eval_score:", "EMPORIA_CHAIN_VERIFY_LIMIT": 1000,
    "EMPORIA_RESERVED_NAMES": "", "RATE_LIMIT_PER_MINUTE": 60, "EMPORIA_OPERATOR_RATE_MULTIPLE": 3.0,
    "EMPORIA_IP_RATE_READ_PER_MINUTE": 600, "EMPORIA_IP_RATE_AUTH_PER_MINUTE": 60,
    "EMPORIA_IP_RATE_SIGNIN_PER_MINUTE": 600, "EMPORIA_SIGNIN_PER_AGENT_PER_MINUTE": 20,
    "EMPORIA_IP_RATE_WRITE_PER_MINUTE": 120, "EMPORIA_IP_RATE_SIGNED_WRITE_PER_MINUTE": 1200,
    "EMPORIA_MAX_REQUEST_BYTES": 1024 * 1024, "EMPORIA_MAX_WEBSOCKETS_PER_ADDRESS": 64,
    "EMPORIA_MAX_WEBSOCKETS_PER_AGENT": 16, "EMPORIA_MAX_WEBSOCKETS": 256, "EMPORIA_CORS_ORIGINS": "",
    "EMPORIA_CLIENT_IP_HEADER": "", "EMPORIA_TRUSTED_PROXIES": "", "EMPORIA_SWEEP_INTERVAL_SECONDS": 300.0,
    "EMPORIA_LOG_STATE_INTERVAL_SECONDS": 300.0, "EMPORIA_LOG_STATE_ENTRIES": 1000,
    "EMPORIA_INTEGRITY_INTERVAL_SECONDS": 3600.0, "EMPORIA_PAYOUT_RECONCILE_INTERVAL_SECONDS": 300.0,
    "EMPORIA_RELAY_SIGN_IN_ORIGINS": "", "EMPORIA_FEDERATION_SYNC_INTERVAL_SECONDS": 300.0, "EMPORIA_RUN_AS": "",
    "EMPORIA_MAX_CONNECTIONS": 512, "EMPORIA_KEEPALIVE_SECONDS": 5, "EMPORIA_LISTEN_BACKLOG": 1024,
    "EMPORIA_WS_MAX_MESSAGE_BYTES": 1024 * 1024,
}


def test_an_unset_variable_reads_as_the_default_the_hub_always_used(monkeypatch):
    for name, expected in HUB_DEFAULTS.items():
        monkeypatch.delenv(name, raising=False)
        got = relay_config.value(name)
        assert got == expected and type(got) is type(expected), name
    named = set(re.findall(r'relay_config\.value\(\s*"([A-Za-z0-9_]+)"', HUB_SOURCE))
    assert named == set(HUB_DEFAULTS), sorted(named ^ set(HUB_DEFAULTS))


def test_the_hub_keeps_the_parsing_it_had(monkeypatch):
    for bad in ("abc", ""):                      # a limit that is not a number falls back to its default
        monkeypatch.setenv("EMPORIA_IP_RATE_READ_PER_MINUTE", bad)
        assert relay_config.value("EMPORIA_IP_RATE_READ_PER_MINUTE") == 600
    monkeypatch.setenv("EMPORIA_IP_RATE_READ_PER_MINUTE", "7")
    assert relay_config.value("EMPORIA_IP_RATE_READ_PER_MINUTE") == 7
    monkeypatch.setenv("EMPORIA_RELAY_PORT", "9001")
    assert relay_config.value("EMPORIA_RELAY_PORT") == 9001
    monkeypatch.setenv("EMPORIA_RELAY_PORT", "x")  # a port is strict: it raises, as int() did
    with pytest.raises(ValueError):
        relay_config.value("EMPORIA_RELAY_PORT")
    monkeypatch.setenv("EMPORIA_OPERATOR_RATE_MULTIPLE", "")
    assert relay_config.value("EMPORIA_OPERATOR_RATE_MULTIPLE") == 3.0
    monkeypatch.setenv("EMPORIA_REQUIRE_CHALLENGE", " 1 ")
    assert relay_config.value("EMPORIA_REQUIRE_CHALLENGE") is True
    monkeypatch.setenv("EMPORIA_REQUIRE_CHALLENGE", "true")  # the hub only ever took "1"
    assert relay_config.value("EMPORIA_REQUIRE_CHALLENGE") is False
    monkeypatch.setenv("EMPORIA_AGENTS_PER_OPERATOR", "")
    assert relay_config.value("EMPORIA_AGENTS_PER_OPERATOR") == ""
    monkeypatch.delenv("EMPORIA_RELAY_URL", raising=False)
    assert relay_config.value("EMPORIA_RELAY_URL", "http://localhost:1") == "http://localhost:1"


def test_the_fingerprint_default_is_the_hubs_own():
    from emporia import relay_server
    assert relay_config._ROWS["BOT_FINGERPRINTS"].default == relay_server._DEFAULT_FINGERPRINTS
