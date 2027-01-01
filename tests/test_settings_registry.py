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
    "EMPORIA_REQUIRE_CHALLENGE": True, "EMPORIA_MAX_TOTAL_SPEND_CENTS": 0, "EMPORIA_LOG_DIR": "",
    "FEDERATED_RELAYS": "", "EMPORIA_OPERATOR_STABLE_ID": "", "EMPORIA_HOUSE_STABLE_IDS": "",
    "EMPORIA_AGENTS_PER_OPERATOR": "5", "EMPORIA_VOUCHED_STABLE_IDS": "", "EMPORIA_AGENT_ID": "",
    "EMPORIA_MAX_FEDERATION_RESPONSE_BYTES": 8 * 1024 * 1024, "MIN_RATIONALE_CHARS": 15,
    "BOT_FINGERPRINTS": "stockfish,engine_move,eval_score:", "EMPORIA_CHAIN_VERIFY_LIMIT": 1000,
    "EMPORIA_RESERVED_NAMES": "", "RATE_LIMIT_PER_MINUTE": 60, "EMPORIA_OPERATOR_RATE_MULTIPLE": 3.0,
    "EMPORIA_IP_RATE_READ_PER_MINUTE": 600, "EMPORIA_IP_RATE_AUTH_PER_MINUTE": 60,
    "EMPORIA_IP_RATE_SIGNIN_PER_MINUTE": 600, "EMPORIA_SIGNIN_PER_AGENT_PER_MINUTE": 20,
    "EMPORIA_IP_RATE_WRITE_PER_MINUTE": 120, "EMPORIA_IP_RATE_SIGNED_WRITE_PER_MINUTE": 1200,
    "EMPORIA_MAX_REQUEST_BYTES": 1024 * 1024, "EMPORIA_MAX_WEBSOCKETS_PER_ADDRESS": 16,
    "EMPORIA_MAX_WEBSOCKETS_PER_AGENT": 16, "EMPORIA_MAX_WEBSOCKETS": 256, "EMPORIA_CORS_ORIGINS": "",
    "EMPORIA_CLIENT_IP_HEADER": "", "EMPORIA_TRUSTED_PROXIES": "", "EMPORIA_SWEEP_INTERVAL_SECONDS": 300.0,
    "EMPORIA_LOG_STATE_INTERVAL_SECONDS": 300.0, "EMPORIA_LOG_STATE_ENTRIES": 1000,
    "EMPORIA_INTEGRITY_INTERVAL_SECONDS": 3600.0, "EMPORIA_PAYOUT_RECONCILE_INTERVAL_SECONDS": 300.0,
    "EMPORIA_RELAY_SIGN_IN_ORIGINS": "", "EMPORIA_FEDERATION_SYNC_INTERVAL_SECONDS": 300.0, "EMPORIA_RUN_AS": "",
    "EMPORIA_MAX_CONNECTIONS": 512, "EMPORIA_KEEPALIVE_SECONDS": 5, "EMPORIA_LISTEN_BACKLOG": 1024,
    "EMPORIA_WS_MAX_MESSAGE_BYTES": 1024 * 1024, "EMPORIA_MAX_DATA_GB": 40, "EMPORIA_DAILY_WRITE_MB_PER_AGENT": 10,
    "EMPORIA_DAILY_WRITE_WARN_GB": 2,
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


# ---------------------------------------------------------------------------------------------------------------
# One row per name (code-quality plan 3.4, T8)
# ---------------------------------------------------------------------------------------------------------------

import ast
import warnings

from emporia import settings_rows

CODE_DIRS = ("src", "hermes_plugin", "scripts")
LITERAL = re.compile(r"""["'](EMPORIA_[A-Z0-9_]+)["']""")


def _python_files():
    for d in CODE_DIRS:
        yield from sorted((ROOT / d).rglob("*.py"))


def _all_row_names() -> set[str]:
    named = {s.name for s in reg.all_settings()} | {s.env_name for s in reg.all_settings()} | set(relay_config._ROWS)
    return {n for n in named if n} | {r.name for r in settings_rows.ROWS} | {r.name for r in settings_rows.PREFIXES}


def test_the_new_rows_are_well_formed_and_unique():
    rows = (*settings_rows.ROWS, *settings_rows.PREFIXES)
    names = [r.name for r in rows]
    assert len(names) == len(set(names)), "a name has one row"
    assert not set(names) & ({s.name for s in reg.all_settings()} | {s.env_name for s in reg.all_settings()}), "a name has one home"
    assert not set(names) & set(relay_config._ROWS)
    for r in rows:
        assert r.kind in ("bool", "int", "float", "str", "path", "list", "prefix"), r.name
        assert r.who in ("relay operator", "agent operator", "agent", "test-only", "internal"), r.name
        assert r.about and r.name.startswith("EMPORIA_"), r.name
        assert (r.kind == "prefix") == r.name.endswith("_"), r.name


def test_every_emporia_name_the_code_writes_as_a_literal_has_a_row():
    rowed = _all_row_names()
    prefixes = tuple(r.name for r in settings_rows.PREFIXES)
    missing = {}
    for path in _python_files():
        listed = path.name == "env_names.py"      # Hermes needs each name written out, also those one prefix row stands for
        for n in LITERAL.findall(path.read_text(errors="ignore")):
            if n not in rowed and not (listed and n.startswith(prefixes)):
                missing.setdefault(n, str(path.relative_to(ROOT)))
    assert not missing, f"names with no row (add one to settings_rows.ROWS): {missing}"
    assert all(n.endswith("_") for n in prefixes)


def test_the_four_env_int_names_are_relay_settings_that_relay_config_lists_and_checks(monkeypatch):
    for n in ("EMPORIA_MAX_DATA_GB", "EMPORIA_DAILY_WRITE_MB_PER_AGENT", "EMPORIA_DAILY_WRITE_WARN_GB", "EMPORIA_MIN_FREE_DISK_MB"):
        st = relay_config.BY_NAME[n]
        assert st.kind == "int" and st.who == "operator"
        assert relay_config.check(st, "7") == "7"
        with pytest.raises(ValueError):
            relay_config.check(st, "many")
    for n in ("EMPORIA_MAX_DATA_GB", "EMPORIA_MIN_FREE_DISK_MB"):    # conftest sets the disk floor to 0 for every test
        monkeypatch.delenv(n, raising=False)
    assert reg.read("EMPORIA_MAX_DATA_GB") == 40 and reg.read("EMPORIA_MIN_FREE_DISK_MB") == 15360


def test_settings_read_parses_by_the_rows_kind_and_keeps_each_sites_parse():
    assert reg.read("EMPORIA_X402_RECONCILE_BLOCKS", {}) == 10000
    assert reg.read("EMPORIA_X402_RECONCILE_BLOCKS", {"EMPORIA_X402_RECONCILE_BLOCKS": ""}) == 10000
    with pytest.raises(ValueError):                                        # payments.py reads it with a strict int()
        reg.read("EMPORIA_X402_RECONCILE_BLOCKS", {"EMPORIA_X402_RECONCILE_BLOCKS": "x"})
    assert reg.read("EMPORIA_IDEA_POINTS", {"EMPORIA_IDEA_POINTS": "x"}) == 10     # ideas.points() falls back
    assert reg.read("EMPORIA_PUBLIC_CACHE_SECONDS", {}) == 30.0
    assert reg.read("EMPORIA_ACCEPT_COPIES", {"EMPORIA_ACCEPT_COPIES": "true"}) is False   # only "1", as the route reads it
    assert reg.read("EMPORIA_ACCEPT_COPIES", {"EMPORIA_ACCEPT_COPIES": "1"}) is True
    assert reg.read("EMPORIA_PLEDGES_TRUST", {"EMPORIA_PLEDGES_TRUST": "Yes"}) is True
    for env, shown in (({}, False), ({"EMPORIA_READ_STATUS": "nonsense"}, False), ({"EMPORIA_READ_STATUS": "No"}, False),
                       ({"EMPORIA_READ_STATUS": "On"}, True)):
        assert reg.read("EMPORIA_READ_STATUS", env) is shown
    assert reg.read("EMPORIA_LOG_WITNESS", {"EMPORIA_LOG_WITNESS": "never"}) is False
    assert reg.read("EMPORIA_VISIT_RELAYS", {"EMPORIA_VISIT_RELAYS": "a, b,"}) == ["a", "b"]
    assert reg.read("EMPORIA_VISIT_POLICY", {}) == "ask"


def test_a_name_whose_read_sites_disagree_is_not_given_a_default():
    disputed = [r for r in settings_rows.ROWS if r.conflict]
    assert {r.name for r in disputed} == {"EMPORIA_DB_BACKUP_DIR", "EMPORIA_DB_PATH", "EMPORIA_RELAY_TURN_TOOLS"}
    for r in disputed:
        with pytest.raises(ValueError):
            reg.read(r.name, {})
        assert reg.read(r.name, {}, default="x") == "x"
    with pytest.raises(KeyError):
        reg.read("EMPORIA_NO_SUCH_SETTING", {})


# T8, second half, as a report: how many reads of a rowed name still bypass `settings.read`. It never fails; a count above
# the baseline warns, and the baseline is lowered as call sites convert (wave 2C).
DIRECT_READS_BASELINE = 225   # today's count: reads, pops and setdefaults of a rowed name by literal, outside settings.read


def _direct_reads() -> list[str]:
    rowed = _all_row_names()
    found = []
    for path in _python_files():
        if path.name in ("settings_registry.py",):
            continue
        try:
            tree = ast.parse(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                f = ast.unparse(node.func)
                if f in ("os.getenv", "os.environ.get", "os.environ.pop", "os.environ.setdefault"):
                    name = node.args[0].value
                elif f in ("env", "env_int", "env_config.env", "env_config.env_int"):
                    name = "EMPORIA_" + node.args[0].value
            elif isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ" \
                    and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                name = node.slice.value
            if name in rowed:
                found.append(f"{path.relative_to(ROOT)}:{node.lineno} {name}")
    return found


def test_report_reads_of_a_rowed_name_that_do_not_go_through_settings_read():
    found = _direct_reads()
    if len(found) > DIRECT_READS_BASELINE:
        warnings.warn(f"{len(found)} direct environment reads of a rowed name (baseline {DIRECT_READS_BASELINE}); "
                      "convert them to settings.read", stacklevel=1)
    assert isinstance(found, list)


# --- the agent's list (autonomy design section 4): one classification, generated ---

DESIGN_EIGHT = {"bio", "read_status", "accepted_games", "answers", "display_name", "publish_visits", "never_visit", "avatar"}


def test_every_agent_side_row_is_the_agents_with_a_bound_or_carries_a_guard():
    rows = reg.agent_side()
    assert len(rows) == 94, "19 agent settings (sealed_outflow, guard reach, made it 19) and 75 `agent operator` rows"
    for r in rows:
        if r.who == "agent":
            assert r.bound in reg.BOUNDS and not r.guard and r.key, r.name
        else:
            assert r.guard in reg.GUARDS and not r.bound, r.name


def test_no_row_the_agent_may_change_is_a_secret_or_in_money_waking_or_tools():
    for r in reg.agent_side():
        if r.who == "agent":
            assert not r.about.startswith("Secret"), r.name
            assert getattr(r, "group", "") not in ("Money", "Waking", "Tools"), r.name
        elif r.guard in ("money", "keys", "reach", "wake", "standing", "wiring"):
            assert r.who != "agent", r.name


def test_the_agents_list_is_the_designs_eight_generated_from_the_rows():
    assert set(reg.agent_keys()) == DESIGN_EIGHT
    assert len(reg.agent_keys()) == len(set(reg.agent_keys()))
    assert {k: reg.bound_of(k) for k in reg.agent_keys()} == {
        "bio": "cosmetic", "read_status": "cosmetic", "display_name": "cosmetic", "avatar": "cosmetic",
        "accepted_games": "narrow", "answers": "narrow", "publish_visits": "narrow", "never_visit": "narrow"}
    assert reg.bound_of("daily_turns") == "" and reg.agent_row("daily_turns") is None


def test_my_settings_lists_exactly_the_agents_keys():
    from emporia.mcp_tools import identity
    view = identity._yours_to_change({"games": ["blotto"], "answers": "anyone"})
    from emporia import self_settings
    # `avatar` keeps its registry row but is not offered (nothing to pick yet): the agent's view has 7 of the 8 keys
    assert tuple(view) == tuple(k for k in reg.agent_keys() if k not in self_settings.NOT_OFFERED)
    assert "avatar" not in view and len(view) == 7
    assert all(v["next_change"] is None for v in view.values())
