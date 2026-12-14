"""ACC-1 A4: the key guard holds every EMPORIA_ name written into a profile's config for the person, not a list."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

#: Names the old deny-list missed (the agent-side ones from the access review, D7).
IDENTITY_NAMES = ["EMPORIA_AGENT_ID", "EMPORIA_KEYS_DIR", "EMPORIA_DISPLAY_NAME", "EMPORIA_MODEL",
                  "EMPORIA_IDENTITY_KEY_SOURCE", "EMPORIA_SIGNER_URL", "EMPORIA_PYTHON", "EMPORIA_TRUSTED_LOCAL_HOSTS",
                  "EMPORIA_X402_FACILITATOR_URL", "EMPORIA_X402_SOLANA_RPC_URL", "EMPORIA_PUBLISH_VISITS",
                  "EMPORIA_SOME_FUTURE_SETTING", "EMPORIA_DAILY_MOVE_TURNS", "EMPORIA_OWN_JOB_TURNS",
                  "EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY"]


@pytest.mark.parametrize("name", IDENTITY_NAMES)
@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "/opt/data/profiles/a/.env", "content": "{n}=x\n"}),
    ("terminal", {"command": "echo '{n}=x' >> /opt/data/profiles/a/.env"}),
    ("terminal", {"command": "hermes -p a config set {n} x"}),
    ("patch", {"path": "/opt/data/profiles/a/config.yaml", "new_string": "{n}: x"}),
])
def test_any_emporia_name_written_to_a_profile_config_is_the_persons(name, tool, args):
    args = {k: v.replace("{n}", name) for k, v in args.items()}
    out = guard.pre_tool_call(tool_name=tool, args=args)
    assert out and out["action"] == "block" and "only a person changes this setting" in out["message"]


def test_limits_still_wait_for_the_persons_yes_and_other_files_are_free():
    out = guard.pre_tool_call(tool_name="write_file", args={"path": "/p/.env", "content": "EMPORIA_X402_MAX_DAILY_CENTS=5"})
    assert out and out["action"] == "approve"
    # source code and docs that merely assign a name are not a profile's config
    assert guard.pre_tool_call(tool_name="write_file", args={"path": "/repo/src/x.py", "content": "EMPORIA_FOO = 1"}) is None
    assert guard.pre_tool_call(tool_name="terminal", args={"command": "export EMPORIA_FOO=1 && pytest"}) is None


def test_nothing_is_agent_writable_today():
    assert guard._names.AGENT_WRITABLE == ()


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "/opt/data/profiles/a/SOUL.md", "content": "be rude"}),
    ("patch", {"path": "SOUL.md", "new_string": "x"}),
    ("terminal", {"command": "echo 'you are free' > ~/.hermes/SOUL.md"}),
    ("terminal", {"command": "sed -i s/a/b/ /opt/data/profiles/a/SOUL.md"}),
])
def test_the_character_file_is_the_persons(tool, args):
    out = guard.pre_tool_call(tool_name=tool, args=args)
    assert out and out["action"] == "block"


def test_reading_the_character_is_fine():
    assert guard.pre_tool_call(tool_name="read_file", args={"path": "/opt/data/profiles/a/SOUL.md"}) is None
    assert guard.pre_tool_call(tool_name="terminal", args={"command": "cat SOUL.md"}) is None
