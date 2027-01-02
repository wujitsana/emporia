"""plugin.yaml declares every person-facing setting, so Hermes's setup and dashboard show it with its meaning, and
every secret as `password: true`. Relay-operator settings (the relay's, not an agent profile's) stay out."""
import importlib
import re
from pathlib import Path

import yaml

from emporia import agent_env, playbook
from emporia.key_source import ENV_KEY_NAMES, SOURCE_VARS, STORAGE_VAR

REPO = Path(__file__).resolve().parent.parent
MANIFEST = yaml.safe_load((REPO / "hermes_plugin" / "emporia" / "plugin.yaml").read_text())
#: The settings a person is shown. The rows with no description are names the plugin may read (`tests/test_env_names.py`).
SHOWN = [e for e in MANIFEST["optional_env"] if e.get("description")]
DECLARED = {e["name"]: e for e in SHOWN}

# Not an agent profile's: the relay's own settings, per-process plumbing, or names no person sets.
NOT_DECLARED = {
    "EMPORIA_NO_DOTENV",          # setup/host plumbing: which .env the process may read
    "EMPORIA_HANDED_NAMES",       # the bridge lists the names it was handed
    "EMPORIA_RELAY_HOST",         # `emporia relay host`: a relay's, person-only in the key guard
    "EMPORIA_CLI",                # the key guard's own pattern for the runtime's command
    "EMPORIA_SIGNER_DIR",         # the signer's own folder, not the agent's
    "EMPORIA_ALLOW_ROOT",         # development switch: held for the person by the key guard, not offered in Hermes's settings screen
    "EMPORIA_DEV_DOTENV_WALK",    # development switch: same
    "EMPORIA_ROUNDS",             # rounds are a Hermes cron job (`emporia rounds`), not a setting
}


def _key_guard_source() -> str:
    return (REPO / "hermes_plugin" / "emporia" / "key_guard_names.py").read_text()


def test_every_name_the_key_guard_holds_for_the_person_is_declared():
    src = _key_guard_source()
    names = set(re.findall(r'"(EMPORIA_[A-Z0-9_]+)(?:\\\\w\*)?"', src))
    names |= set(re.findall(r"\b(EMPORIA_[A-Z0-9_]+)\b(?!_)", src.split("MAINNET_SETTING =")[1].split("ANY_SETTING")[0]))
    # `EMPORIA_PLAYBOOK_AUTONOMOUS` is a prefix: the declared name behind it is checked by the pattern test below.
    wanted = {n for n in names if not n.endswith("_") and n not in NOT_DECLARED and n != "EMPORIA_PLAYBOOK_AUTONOMOUS"}
    assert {"EMPORIA_WAKE", "EMPORIA_FEATURES", "EMPORIA_X_LINK", "EMPORIA_X402_MAINNET", "EMPORIA_PLAYBOOK",
            "EMPORIA_SIGN_LIMITS", "EMPORIA_UNTRACKED_TURNS", "EMPORIA_CLIENT"} <= wanted, wanted
    assert not (wanted - set(DECLARED)), sorted(wanted - set(DECLARED))


def test_the_person_setting_patterns_each_match_a_declared_name():
    """`EMPORIA_CLIENT\\w*` and the like: a pattern with no declared name behind it is a setting nobody can see."""
    src = _key_guard_source()
    block = src.split("PERSON_SETTINGS = (")[1].split(")")[0]
    for pattern in (p.replace("\\\\", "\\") for p in re.findall(r'"([^"]+)"', block)):
        if pattern.startswith("EMPORIA_ROUNDS") or pattern in NOT_DECLARED:    # NOT_DECLARED: held for the person, on purpose not a plugin setting
            continue
        assert any(re.fullmatch(pattern, n) for n in DECLARED), pattern


def test_every_name_setup_writes_is_declared():
    written = set(ENV_KEY_NAMES.values()) | set(SOURCE_VARS.values()) | {STORAGE_VAR}
    written |= set(playbook.SETTINGS) | {"EMPORIA_PLAYBOOK", playbook.GAMES_BY}
    written |= {"EMPORIA_RELAY_URL", "EMPORIA_AGENT_ID", "EMPORIA_PYTHON", "EMPORIA_DOTENV", "EMPORIA_PROFILE_ID",
                "EMPORIA_ALLOWED_USERS", "EMPORIA_DISPLAY_NAME", "EMPORIA_KEYS_DIR", "EMPORIA_OPERATOR_LABEL",
                "EMPORIA_ABOUT", "EMPORIA_CLIENT", "EMPORIA_CLIENT_VERSION",
                "EMPORIA_ENCRYPTION_RETIRED_KEYS", "EMPORIA_SIGNER_TOKEN", "EMPORIA_BACKUP_RELAYS",
                "EMPORIA_VISIT_POLICY", "EMPORIA_VISIT_RELAYS", "EMPORIA_VISIT_DENY", "EMPORIA_PUBLISH_VISITS"}
    from emporia import setup_choices
    written |= set(setup_choices.FIXED)
    from emporia import features, wake
    written |= {features.SETTING, wake.SETTING}
    assert not (written - set(DECLARED)), sorted(written - set(DECLARED))


def test_secrets_are_password_fields_and_settings_are_not():
    entries = SHOWN
    secrets = {e["name"] for e in entries if e.get("password") is True}
    assert set(ENV_KEY_NAMES.values()) | {"EMPORIA_SIGNER_TOKEN", "EMPORIA_ENCRYPTION_RETIRED_KEYS"} <= secrets
    for name in set(SOURCE_VARS.values()) | {STORAGE_VAR, "EMPORIA_FEATURES", "EMPORIA_WAKE", "EMPORIA_X_LINK"}:
        assert DECLARED[name]["password"] is False, name       # a reference or a switch, never the key itself
    for e in entries:
        assert e.get("description") and e.get("prompt") and isinstance(e.get("password"), bool), e["name"]
        assert re.fullmatch(r"[A-Z][A-Z0-9_]+", e["name"])
    assert len(DECLARED) == len(entries), "a name declared twice"


def test_what_is_declared_is_something_the_runtime_hands_or_the_gateway_reads():
    """No name that nothing reads: declared names are the runtime's (agent_env) or the gateway adapter's."""
    known = agent_env.known_with_relay() | set(agent_env.GATEWAY_ONLY) | set(agent_env.LITERAL_IN_ENTRY) | set(agent_env.VAULT_NAMES)
    assert not (set(DECLARED) - known), sorted(set(DECLARED) - known)


def test_relay_operator_settings_stay_out():
    for name in ("EMPORIA_RELAY_HOST", "EMPORIA_RELAY_PORT", "EMPORIA_FEE_ADDRESS", "EMPORIA_ESCROW_CONTRACT",
                 "EMPORIA_RELAY_ACCESS", "EMPORIA_RELAY_MEMBERS", "EMPORIA_SEASON", "EMPORIA_GAMIFY", "EMPORIA_QUESTS"):
        assert name not in DECLARED, name


def test_the_vault_names_and_the_manifest_are_one_list():
    """The bridge is handed only what the manifest lists: a vault name in one and not the other reaches one process only."""
    listed = {e["name"] for e in MANIFEST["optional_env"] if e["name"].startswith(agent_env.VAULT_PREFIXES)}
    assert listed == set(agent_env.VAULT_NAMES)
    for name in ("BW_CLIENTID", "BW_CLIENTSECRET"):
        assert DECLARED[name]["password"] is True


def test_the_doctor_names_a_vault_variable_the_plugin_does_not_list(tmp_path, capsys):
    from emporia.cli.common import Report
    from emporia.cli.doctor_hardening import doctor_vault_sources
    held = {"EMPORIA_IDENTITY_KEY_SOURCE": "cmd:vault kv get x", "VAULT_SKIP_VERIFY": "1", "VAULT_ADDR": "a", "BW_SERVE": "x"}
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in held.items()))
    # what the doctor is handed on a Hermes profile: the listed names, so the extra ones come from the names query
    doctor_vault_sources(Report(), tmp_path, {k: v for k, v in held.items() if k in ("EMPORIA_IDENTITY_KEY_SOURCE", "VAULT_ADDR")})
    out = capsys.readouterr().out
    assert "VAULT_SKIP_VERIFY" in out and "VAULT_ADDR" not in out and "BW_SERVE" not in out


def test_every_list_that_can_name_the_person_is_read_through_hermes():
    from tests.helpers.plugin import load_plugin_module
    lists = set(load_plugin_module("turn_kinds").USER_LISTS)
    read = set(load_plugin_module("env_names").READ)
    assert {n for n in read if n.endswith("_ALLOWED_USERS")} == lists | {"GATEWAY_ALLOWED_USERS",
                                                                         "EMPORIA_ADMITTED_ALLOWED_USERS"}
    assert lists <= {e["name"] for e in MANIFEST["optional_env"]}
    left_out = {f"{n}_ALLOWED_USERS" for n in ("EMAIL", "A2A", "NTFY", "LINE", "BLUEBUBBLES", "PHOTON", "IRC", "SMS")}
    assert not (lists | read | {e["name"] for e in MANIFEST["optional_env"] if isinstance(e, dict)}) & left_out


def test_the_doctor_names_a_user_list_it_does_not_read(capsys):
    from emporia.cli.common import Report
    from emporia.cli.doctor_blessings import doctor_blessings
    held = {"FEISHU_ALLOWED_USERS": "u1", "SMS_ALLOWED_USERS": "+1", "TELEGRAM_GROUP_ALLOWED_USERS": "2"}
    doctor_blessings(Report(), held, "shop")
    out = capsys.readouterr().out
    assert "FEISHU_ALLOWED_USERS, SMS_ALLOWED_USERS: a list Emporia does not read" in out and "TELEGRAM_GROUP" not in out
    doctor_blessings(Report(), {**held, "EMPORIA_PERSON_SENDERS": "feishu:u1"}, "shop")
    assert "does not read" not in capsys.readouterr().out


def test_the_doctor_names_a_list_only_the_profile_knows_of(tmp_path, capsys):
    from emporia.cli.common import Report
    from emporia.cli.doctor_blessings import doctor_blessings
    (tmp_path / ".env").write_text("LINE_ALLOWED_USERS=C123\n")
    doctor_blessings(Report(), {}, "shop", tmp_path)          # a Hermes profile's `dotenv` does not hold an unread list
    assert "LINE_ALLOWED_USERS: a list Emporia does not read" in capsys.readouterr().out


def test_one_list_of_vault_secrets_for_the_manifest_the_runtime_and_the_key_guard(monkeypatch):
    from tests.helpers.plugin import bare_package
    bare_package("emporia_secrets", monkeypatch)
    part = lambda name: importlib.import_module(f"emporia_secrets.{name}")
    facts = part("guard_facts")
    secrets, cloud, plain = set(facts.VAULT_SECRETS), set(facts.CLOUD_SECRETS), set(part("env_names").VAULT)
    rows = {e["name"]: e for e in MANIFEST["optional_env"] if isinstance(e, dict)}
    assert {n for n, e in rows.items() if e.get("password") is True and n.startswith(agent_env.VAULT_PREFIXES)} == secrets | cloud
    assert set(agent_env.VAULT_NAMES) - plain == secrets | cloud
    paths, guard = part("guard_paths"), part("key_guard")
    chat = (REPO / "dashboard" / "src" / "chat" / "redact.ts").read_text()
    for name in secrets:
        assert paths.names_key_env(f"echo ${name}") and guard._ASSIGNMENT.search(f"{name}=abc123") and f"|{name}" in chat
    for name in plain | cloud:          # a deploy file that names a cloud secret is read as it stands
        assert not paths.names_key_env(f"echo ${name}") and not guard._ASSIGNMENT.search(f"{name}=abc123")
    for said in ("echo $OP_SESSION_my_team", 'printenv "OP_SESSION_abc"'):          # the name ends in the person's account
        assert paths.names_key_env(said) and guard._ASSIGNMENT.search("OP_SESSION_my_team=abc123")
    assert paths.expands_key_env("echo ${OP_SESSION_my_team}") and "|OP_SESSION_" in chat
    assert not paths.names_key_env("OP_SESSION_") and not paths.names_key_env("MY_OP_SESSION_x")
    assert not paths.names_key_env("op_session_id = 3")
