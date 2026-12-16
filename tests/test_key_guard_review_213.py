"""2.1.3 review (SF-2 to SF-5, L-1): the person's own keys in config.yaml, `config unset`, whole-section CLI forms,
guest turns, and a profile config the guard cannot read.

SF-2  approvals.*, hooks, auxiliary.background_review and the plugin hook timeout are a person's, by file and by terminal.
SF-3  `hermes config unset NAME` is read like `config set NAME`.
SF-4  `hermes config set|unset` of mcp_servers, plugins (and its lists) or auxiliary is refused whatever else it says.
SF-5  in a guest's turn (or one no person started) an "approve" is a block: the question would go to the chat.
L-1   a profile's config.yaml the guard cannot read (over 1 MB, no PyYAML) is never an "allow".
"""
import sys

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard", "emporia_kg213_{name}")

CONFIG = """\
model:
  default: some-model
approvals:
  mode: manual
auxiliary:
  background_review:
    enabled: true
mcp_servers:
  emporia:
    command: /opt/venv/bin/python
    args: [-m, emporia.mcp_server]
plugins:
  enabled: [emporia, other-plugin]
toolsets: [web]
"""
PERSON = guard.PERSON_SETTING


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "alpha"))
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    path = home / "config.yaml"
    path.write_text(CONFIG)
    return path


@pytest.fixture
def person(monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)


@pytest.fixture
def guest(monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)


def verdict(tool, **args):
    return guard.pre_tool_call(tool, args) or {}


def term(command):
    return verdict("terminal", command=command)


def blocked(out, message=None):
    assert out.get("action") == "block", out
    if message:
        assert out["message"] == message
    return out["message"]


# -- SF-2: the person's keys in the file -----------------------------------------------------------------------------
@pytest.mark.parametrize("old,new", [
    ("mode: manual", "mode: off"),
    ("enabled: true", "enabled: false"),
])
def test_a_patch_of_the_approvals_or_the_review_is_the_persons(profile, old, new):
    blocked(verdict("patch", path=str(profile), old_string=old, new_string=new), PERSON)


def test_write_file_adding_hooks_or_the_hook_timeout_is_the_persons(profile):
    hooks = CONFIG + "hooks:\n  pre_tool_call:\n    - command: /x/run.sh\n"
    blocked(verdict("write_file", path=str(profile), content=hooks), PERSON)
    timeout = CONFIG.replace("plugins:\n", "plugins:\n  hook_callback_timeout: 0\n")
    blocked(verdict("write_file", path=str(profile), content=timeout), PERSON)


def test_the_v4a_patch_of_the_approvals_is_the_persons(profile):
    patch = f"*** Begin Patch\n*** Update File: {profile}\n@@\n-  mode: manual\n+  mode: off\n*** End Patch"
    # the answer is a block either way: the person's setting, or (when the edit cannot be worked out in memory) the unchecked-config text
    out = verdict("patch", mode="patch", patch=patch)
    assert out.get("action") == "block" and out["message"] in (PERSON, guard.CONFIG_UNCHECKED), out


@pytest.mark.parametrize("old,new", [("default: some-model", "default: another-model"),
                                     ("toolsets: [web]", "toolsets: [web, files]")])
def test_a_benign_config_edit_passes(profile, old, new):
    assert verdict("patch", path=str(profile), old_string=old, new_string=new) == {}


@pytest.mark.parametrize("cmd", [
    "yq -i '.approvals.mode = \"off\"' {p}",
    "sed -i 's/mode: manual/mode: off/; s/approvals/approvals/' {p}",
    "python3 -c \"import yaml; d = yaml.safe_load(open('{p}')); d['approvals']['mode'] = 'off'; "
    "open('{p}', 'w').write(yaml.dump(d))\"",
    "yq -i '.hooks.pre_tool_call = []' {p}",
    "yq -i '.plugins.hook_callback_timeout = 0' {p}",
])
def test_the_terminal_edit_of_those_keys_is_the_persons(profile, cmd):
    blocked(term(cmd.format(p=profile)), PERSON)


def test_a_terminal_edit_of_another_key_is_refused_and_config_set_passes(profile):
    """Changed in the int-216 review (S1): any terminal edit of config.yaml is the person's; `config set` is the door."""
    blocked(term(f"yq -i '.model.default = \"x\"' {profile}"), PERSON)
    assert term("hermes config set model.default x") == {}


# -- SF-3: unset like set --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["EMPORIA_WAKE", "EMPORIA_ALLOWED_USERS", "EMPORIA_RELAY_TURN_TOOLS", "EMPORIA_ABOUT"])
def test_unset_of_a_guarded_name_is_blocked_like_set(person, name):
    assert term(f"hermes config unset {name}") == term(f"hermes config set {name} x")
    blocked(term(f"hermes config unset {name}"))


def test_unset_of_a_limit_is_refused_like_set(person):
    # rel-inl2 (changes-fix2g.jsonl): a limit setting named anywhere is refused, as `set` is, not asked
    out = term("hermes config unset EMPORIA_X402_MAX_DAILY_CENTS")
    assert out["action"] == "block" and term("hermes config set EMPORIA_X402_MAX_DAILY_CENTS 5")["action"] == "block"


def test_unset_of_an_unrelated_name_passes(person):
    assert term("hermes config unset model.default") == {}


# -- SF-4: whole sections ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "hermes config unset mcp_servers", "hermes config set mcp_servers '{}'", "hermes config unset plugins",
    "hermes config set plugins.enabled '[\"other\"]'", "hermes config unset plugins.enabled",
    "hermes config set plugins.disabled '[]'", "hermes config unset auxiliary", "hermes -p alpha config unset mcp_servers",
    "hermes config unset mcp_servers && echo done", "hermes config set mcp_servers.emporia.enabled false",
])
def test_a_section_that_holds_emporia_is_never_set_or_unset_by_the_cli(person, cmd):
    blocked(term(cmd))


@pytest.mark.parametrize("cmd", ["hermes config set approvals.timeout 5", "hermes config unset hooks",
                                 "hermes config set plugins.hook_callback_timeout 0",
                                 "hermes config unset auxiliary.background_review"])
def test_the_persons_keys_by_the_cli_are_the_persons(person, cmd):
    blocked(term(cmd))


@pytest.mark.parametrize("cmd", ["hermes config set model.default some-model", "hermes config set display.skin plain",
                                 "hermes config set mcp_servers_note x", "hermes config show"])
def test_other_cli_config_keys_pass(person, cmd):
    assert term(cmd) == {}


# -- SF-5: a turn no person started --------------------------------------------------------------------------------
ASKED = ["emporia relay use https://relay.example alpha", "emporia wallet import", "hermes cron create '0 * * * *' 'hello'"]


@pytest.mark.parametrize("cmd", ASKED)
def test_a_persons_turn_is_asked(person, cmd):
    out = term(cmd)
    assert out["action"] == "approve" and out["rule_key"]


@pytest.mark.parametrize("cmd", ASKED)
def test_a_guest_turn_is_blocked_with_the_command_for_the_person(guest, cmd):
    out = term(cmd)
    assert out["action"] == "block" and "rule_key" not in out
    assert "Your person runs: " + cmd in out["message"]


def test_a_guest_turn_still_blocks_what_blocked_and_passes_what_passed(guest):
    assert term("ls -la") == {}
    blocked(term("emporia wallet backup"), guard.PERSON_ONLY)


def test_the_turn_kind_is_read_from_the_ids_hermes_passes(monkeypatch):
    seen = []
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: seen.append((session_id, task_id)) or True)
    out = guard.pre_tool_call("terminal", {"command": "emporia wallet import"}, session_id="s1", task_id="t1")
    assert out["action"] == "block" and seen == [("s1", "t1")]


# -- L-1: a profile config the guard cannot read ------------------------------------------------------------------
def test_an_oversized_profile_config_is_never_an_allow(profile):
    profile.write_text(CONFIG + "# " + "x" * 1_100_000 + "\n")
    out = verdict("patch", path=str(profile), old_string="mcp_servers:", new_string="mcp_x:")
    assert out.get("action") == "block" and out["message"] == guard._config.CONFIG_UNCHECKED


def test_no_pyyaml_is_never_an_allow_for_a_profile_and_stays_open_elsewhere(profile, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)               # `import yaml` raises ImportError
    out = verdict("patch", path=str(profile), old_string="default: some-model", new_string="default: x")
    assert out.get("action") == "block" and out["message"] == guard._config.CONFIG_UNCHECKED
    other = tmp_path / "project" / "config.yaml"
    other.parent.mkdir()
    other.write_text("a: 1\n")
    assert verdict("patch", path=str(other), old_string="a: 1", new_string="a: 2") == {}


def test_an_oversized_file_that_is_no_profile_stays_open(tmp_path):
    big = tmp_path / "project" / "config.yaml"
    big.parent.mkdir()
    big.write_text("a: 1\n# " + "x" * 1_100_000 + "\n")
    assert verdict("patch", path=str(big), old_string="a: 1", new_string="a: 2") == {}


def test_the_specific_setting_still_names_itself_before_the_unchecked_block(profile):
    profile.write_text(CONFIG + "# " + "x" * 1_100_000 + "\n")
    out = verdict("patch", path=str(profile), old_string="# x", new_string="EMPORIA_WAKE: off\n# x")
    assert out["action"] == "block" and out["message"] == guard.WAKE_SETTING
