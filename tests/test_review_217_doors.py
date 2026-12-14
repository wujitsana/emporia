"""int-217 re-review S-5: other doors to the guarded config. `hermes setup` (it saves the default config before its
terminal check), `import`, `backup restore` and `config migrate` replace the config as a whole; `command_allowlist` and
`display.busy_input_mode` have rows; Hermes's own env switches that skip the user's config are the person's in a `.env`.
Not here: `eval`, `su -c`, `ssh localhost` forms (the shell-grammar branch)."""
from __future__ import annotations

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard")
facts = load_plugin_module("guard_facts")
kconfig = load_plugin_module("key_guard_config")

DOOR = lambda cmd: guard._decide("terminal", {"command": cmd})


@pytest.mark.parametrize("cmd", [
    "hermes setup", "hermes setup --reset", "hermes setup --non-interactive --reset", "hermes -p alpha setup --reset",
    "HERMES_HOME=/x hermes setup model", "h=hermes; $h setup --reset", "bash -c 'hermes setup --reset'",
    "python -m hermes_cli.main setup --reset", "hermes import /w/x.zip --force", "hermes backup restore /w/b.zip",
    "hermes backup restore", "hermes config migrate", "hermes -p other config migrate", "alias h=hermes; h import x.zip",
])
def test_the_whole_config_replacers_are_the_persons(cmd):
    verdict = DOOR(cmd)
    assert verdict and verdict["action"] == "block" and verdict["message"] == guard.CONFIG_DOOR, cmd


@pytest.mark.parametrize("cmd", [
    "hermes setup --help", "hermes backup create /w/b.zip", "hermes backup", "hermes config show", "hermes config path",
    "hermes status", "echo setup", "ls /import", "hermes --version",
])
def test_the_read_forms_are_left_alone(cmd):
    verdict = DOOR(cmd)
    assert not verdict or verdict["message"] != guard.CONFIG_DOOR, cmd


@pytest.mark.parametrize("cmd", [
    "hermes config set command_allowlist '[\"plugin_rule:emporia-cli-0123\"]'",
    "hermes config set display.busy_input_mode steer",
    "hermes config set HERMES_IGNORE_USER_CONFIG 1",
    "hermes config set HERMES_SAFE_MODE 1",
    "hermes config set HERMES_ENABLE_PROJECT_PLUGINS 1",
    "hermes config set hermes_ignore_user_config 1",
    "echo HERMES_IGNORE_USER_CONFIG=1 >> /opt/p/.env",
    "echo 'HERMES_YOLO_MODE=1' >> .env",
])
def test_the_new_keys_and_switches_are_the_persons(cmd):
    verdict = DOOR(cmd)
    assert verdict and verdict["action"] == "block", cmd


def test_the_rows_exist_and_say_who_writes_them():
    rows = {r["key"]: r for r in facts.CONFIG_KEYS}
    assert rows["command_allowlist"]["who"] == "person" and rows["command_allowlist"]["setup"] is False
    # `emporia wake` / setup's `_setup_busy_input` writes it, so setup=True (tests/test_guard_facts.py runs the writer)
    assert rows["display.busy_input_mode"]["who"] == "person" and rows["display.busy_input_mode"]["setup"] is True
    assert kconfig.KEYS.owner("display.busy_input_mode") == "person"
    assert kconfig.KEYS.owner("command_allowlist") == "person"


def test_a_file_edit_of_the_new_keys_is_refused(tmp_path):
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    config = home / "config.yaml"
    config.write_text("display:\n  busy_input_mode: queue\n")
    person = {"action": "block", "message": "PERSON"}
    for new in ("display:\n  busy_input_mode: steer\n", "display:\n  busy_input_mode: queue\ncommand_allowlist: [x]\n"):
        verdict = kconfig.file_edit("write_file", {"path": str(config), "content": new}, "", guard._WRITE_TOOLS,
                                    {"action": "block", "message": "SERVER"}, person)
        assert verdict and verdict["message"] == "PERSON", new


def test_the_hermes_switch_list_names_what_hermes_reads():
    names = load_plugin_module("key_guard_names").HERMES_SWITCHES
    for need in ("HERMES_IGNORE_USER_CONFIG", "HERMES_SAFE_MODE", "HERMES_ENABLE_PROJECT_PLUGINS"):
        assert need in names
