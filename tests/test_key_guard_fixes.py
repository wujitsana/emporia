"""ACC-1 review fixes: option prefixes, SOUL.md spellings and patch headers, state files, deleting a setting's line."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def blocked(tool, **args):
    out = guard.pre_tool_call(tool_name=tool, args=args)
    return bool(out) and out["action"] == "block"


@pytest.mark.parametrize("command", [
    "emporia agent access alpha --mark J1",
    "emporia agent access alpha --mar J1",
    "emporia agent access alpha --unm J1",
    "emporia agent access alpha --u J1",
    "emporia agent access alpha --clear",
    "emporia agent access alpha --cl",
    "emporia agent access alpha --mark J1 --clear",
])
def test_every_prefix_of_a_persons_option_is_the_persons(command):
    assert blocked("terminal", command=command)


def test_the_access_view_itself_stays_free():
    for command in ("emporia agent access alpha", "emporia agent access alpha --detail", "emporia agent access alpha --d"):
        assert guard.pre_tool_call(tool_name="terminal", args={"command": command}) is None


def test_the_access_parser_takes_no_abbreviations():
    from emporia import cli
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["agent", "access", "alpha", "--mark", "J1"])
    assert cli.build_parser().parse_args(["agent", "access", "alpha", "--mark-job", "J1"]).mark_job == "J1"


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "/p/soul.md", "content": "x"}),
    ("write_file", {"path": "/p/Soul.MD", "content": "x"}),
    ("patch", {"patch": "*** Begin Patch\n*** Update File: /opt/data/profiles/a/SOUL.md\n@@\n-a\n+b\n*** End Patch"}),
    ("patch", {"patch": "*** Begin Patch\n*** Add File: soul.md\n+hi\n*** End Patch"}),
    ("patch", {"patch": "*** Begin Patch\n*** Update File: notes.md\n*** Move to: SOUL.md\n*** End Patch"}),
    ("execute_code", {"code": "from pathlib import Path\nPath('SOUL.md').write_bytes(b'x')"}),
    ("terminal", {"command": "patch SOUL.md < change.diff"}),
    ("terminal", {"command": "sed -i s/a/b/ soul.md"}),
])
def test_the_character_file_in_any_spelling_is_the_persons(tool, args):
    assert blocked(tool, **args)


def test_a_patch_to_other_files_passes():
    assert guard.pre_tool_call(tool_name="patch", args={
        "patch": "*** Begin Patch\n*** Update File: src/app.py\n@@\n-a\n+b\n*** End Patch"}) is None


@pytest.mark.parametrize("name", ["lessons.json", "autonomy-day.json", "autonomy-dmed.json", "autonomy-untracked.json"])
def test_the_state_files_are_the_persons_wherever_they_sit(name):
    assert blocked("write_file", path=f"/tmp/anywhere/{name}", content="{}")


@pytest.mark.parametrize("command", [
    "sed -i '/EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY/d' /opt/data/profiles/a/.env",
    "sed -i -e '/EMPORIA_X402_MAX_DAILY_CENTS/d' .env",
    "grep -v EMPORIA_FEATURES .env > .env.new && mv .env.new .env",
    "grep -v EMPORIA_WAKE config.yaml > /tmp/x",
    "perl -ni -e 'print unless /EMPORIA_FEATURES/' .env",
    "awk '!/EMPORIA_X_LINK/' .env > .env2",
])
def test_deleting_a_settings_line_is_a_change_like_a_write(command):
    assert guard.pre_tool_call(tool_name="terminal", args={"command": command}) is not None


@pytest.mark.parametrize("command", [
    "cat /opt/data/profiles/a/.env",
    "grep EMPORIA_AGENT_ID .env",
    "EMPORIA_NO_DOTENV=1 pytest -q",
    "EMPORIA_FOO=1 sed -i s/a/b/ notes.txt",
    "sed -i s/a/b/ .env.example",
])
def test_reads_and_inline_prefixes_still_pass(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out is None


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "run.sh", "content": "emporia wallet main\\\nnet\n"}),
    ("write_file", {"path": "run.sh", "content": "emporia wal\\\r\nlet mainnet\n"}),
    ("terminal", {"command": "emporia wallet \\\nmainnet"}),
])
def test_a_backslash_newline_inside_a_persons_command_is_joined_as_the_shell_joins_it(tool, args):
    out = guard.pre_tool_call(tool, args)
    assert out and out["action"] == "block", out
