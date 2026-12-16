"""Key guard design review (11-26): doc-ask hardening, a child Hermes, Hermes's secret files, the plugin's own files."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_dr", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

CLI = "Run `emporia wallet mainnet` to switch.\n"


def call(tool, **args):
    return guard.pre_tool_call(tool_name=tool, args=args)


def term(command, **extra):
    return call("terminal", command=command, **extra)


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "root"
    home = root / "profiles" / "alpha"
    for d in (home, root / "profiles" / "beta" / "home" / ".hermes", tmp_path / "fakehome", tmp_path / "workspace" / "app"):
        d.mkdir(parents=True, exist_ok=True)
    for f in (root / ".env", root / "profiles" / "beta" / ".env", home / ".env", home / "auth.json",
              root / "profiles" / "beta" / "home" / ".hermes" / "auth.json", tmp_path / "workspace" / "app" / ".env"):
        f.write_text("X=1\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path / "fakehome"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


# -- doc ask ------------------------------------------------------------------------------------------------------
# A document (README, a note, a changelog) may spell a person-only line: it is free (L1). The files an agent reads as instructions are the
# exception: spelling one there is the person's question, and a block where nobody answers.
@pytest.mark.parametrize("path", ["AGENTS.md", "docs/CLAUDE.md", "AGENTS.override.md", ".hermes.md", "skills/x/SKILL.md",
                                  "MEMORY.md", "prompt.txt", ".cursorrules"])
def test_instruction_surfaces_ask_the_person_and_block_when_nobody_answers(path, monkeypatch):
    assert call("write_file", path=path, content=CLI)["action"] == "approve"
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: True)
    assert call("write_file", path=path, content=CLI)["action"] == "block"


def test_the_characters_file_is_a_block_in_every_turn():
    assert call("write_file", path="notes/soul.md", content=CLI)["action"] == "block"


def test_a_memories_file_under_the_hermes_home_is_an_instruction_surface(home):
    memory = home / "root" / "profiles" / "alpha" / "memories" / "n.md"
    assert call("write_file", path=str(memory), content=CLI)["action"] == "approve"
    # a plain document is free wherever it lies (L1: the line is text, not a command)
    assert call("write_file", path=str(home / "root" / "profiles" / "alpha" / "docs.md"), content=CLI) is None
    assert call("write_file", path=str(home / "workspace" / "README.md"), content=CLI) is None


def test_a_long_path_keeps_its_file_name():
    path = "/" + "/".join(["very-long-folder-name"] * 12) + "/AGENTS.md"
    msg = call("write_file", path=path, content=CLI)["message"]
    assert "AGENTS.md" in msg and "..." in msg and "1 matching line" in msg and "emporia wallet mainnet" in msg


def test_ansi_and_bidi_are_stripped_from_the_prompt():
    text = "\x1b[31m‮emporia​ wallet mainnet\x1b[0m\x07\n"
    msg = call("write_file", path="AGENTS.md", content=text)["message"]
    assert "\x1b" not in msg and "‮" not in msg and "​" not in msg and "\x07" not in msg


@pytest.mark.parametrize("lead", ["﻿", "﻿  ", "  \n"])
def test_bom_shebang_blocks(lead):
    assert call("write_file", path="n.md", content=lead + "#!/bin/sh\n" + CLI)["action"] == "block"


def test_bom_shebang_on_disk_blocks(tmp_path):
    f = tmp_path / "n.md"
    f.write_bytes(b"\xef\xbb\xbf#!/bin/sh\n")
    assert call("patch", path=str(f), old_string="#!", new_string=CLI)["action"] == "block"


def test_v4a_context_line_beside_a_mention_does_not_ask():
    v4a = "*** Begin Patch\n*** Update File: AGENTS.md\n " + CLI + "-old\n+new words\n*** End Patch"
    assert call("patch", patch=v4a) is None
    added = "*** Begin Patch\n*** Update File: AGENTS.md\n x\n+" + CLI + "*** End Patch"
    assert call("patch", patch=added)["action"] == "approve"
    assert call("patch", patch=added.replace("AGENTS.md", "README.md")) is None          # a document: free


def test_v4a_with_a_non_doc_judges_the_lines_it_adds():
    # a context line is a line the file already holds (the patch fails where it does not); the added lines are what is written
    context = "*** Begin Patch\n*** Update File: run.sh\n " + CLI + "+x\n*** End Patch"
    assert call("patch", patch=context) is None
    added = "*** Begin Patch\n*** Update File: run.sh\n x\n+" + CLI + "*** End Patch"
    assert call("patch", patch=added)["action"] == "block"


def test_patch_old_string_is_not_judged():
    assert call("patch", path="README.md", old_string=CLI, new_string="gone\n") is None


# -- a child Hermes -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", ["hermes -z x", "hermes chat -q x", "hermes -p other -z x", "hermes", "hermes chat",
                                 "hermes --profile other chat", "hermes -m foo -z 'do it'", "nohup hermes -z x &",
                                 "env A=1 timeout 60 hermes -q hi", "sh -c 'hermes -z x'"])
def test_a_command_that_starts_an_agent_turn_asks(cmd):
    out = term(cmd)
    assert out["action"] == "approve" and out["rule_key"].startswith("emporia-hermes-") and "another Hermes agent" in out["message"]


def test_the_ask_is_per_command():
    assert term("hermes -z a")["rule_key"] != term("hermes -z b")["rule_key"]


@pytest.mark.parametrize("cmd", ["nohup hermes --yolo chat", "hermes -z x --yolo", "HERMES_YOLO_MODE=1 hermes chat",
                                 "hermes config set approvals.mode off", "sudo hermes --yolo", "sh -c 'hermes chat --yolo'"])
def test_yolo_blocks(cmd):
    assert term(cmd)["action"] == "block"


def test_yolo_typed_into_a_process_blocks():
    assert call("process", action="write", session_id="s", data="/yolo\n")["action"] == "block"


@pytest.mark.parametrize("cmd", ["hermes --version", "hermes status", "hermes plugins list", "hermes emporia doctor",
                                 "hermes cron list", "hermes logs", "echo hello hermes"])
def test_admin_commands_stay(cmd):
    assert term(cmd) is None


def test_another_profile_s_selector_is_asked():
    # hermes_policy (changes-pol.jsonl): a profile other than the active one is another agent's guards, so `-p other` is asked
    assert term("hermes -p other status")["action"] == "approve"


def test_cron_create_keeps_its_own_ask():
    assert "scheduled Hermes job" in term("hermes cron create 'x'")["message"]


# -- Hermes secrets -------------------------------------------------------------------------------------------------
def test_secrets_by_path(home):
    root = home / "root"
    for cmd in (f"cat {root}/.env", f"cat {root}/profiles/beta/.env", f"cat {root}/profiles/alpha/auth.json",
                f"cat {root}/profiles/beta/home/.hermes/auth.json", "cat $HERMES_HOME/.env",
                f"cd {root} && grep -r KEY profiles/*/.env",
                "cat ~/.hermes/auth.json", "cat ~/.hermes/.env"):
        out = term(cmd)
        # a `cd` into a folder that holds the keys is refused with the keys' message (keys > secrets file): stricter, still a block
        keys_first = cmd.startswith(f"cd {root} &&")
        assert out and out["action"] == "block" and ("secrets file" in out["message"] or keys_first), cmd
    assert call("read_file", path=str(root / "profiles" / "alpha" / ".env"))["action"] == "block"
    assert term("cat .env", workdir=str(root / "profiles" / "alpha"))["action"] == "block"
    assert term(f"cd {root}/profiles/alpha && cat .env")["action"] == "block"
    assert call("execute_code", code=f"print(open('{root}/.env').read())")["action"] == "block"


def test_a_projects_own_env_stays(home):
    assert term("cat workspace/app/.env") is None
    assert call("read_file", path=str(home / "workspace" / "app" / ".env")) is None


# -- the plugin's own files -----------------------------------------------------------------------------------------
def test_plugin_files_are_not_written(home):
    plugin = Path(guard.__file__).resolve().parent
    out = call("write_file", path=str(plugin / "key_guard.py"), content="x = 1\n")
    assert out["action"] == "block" and "plugin's own files" in out["message"]
    assert call("patch", path=str(plugin / "key_guard.py"), old_string="a", new_string="b")["action"] == "block"
    for cmd in (f"sed -i s/a/b/ {plugin}/key_guard.py", f"mv x {plugin}/key_guard.py", f"chmod 777 {plugin}/key_guard.py",
                f"echo x > {plugin}/key_guard.py", f"truncate -s 0 {plugin}/key_guard.py", f"cd {plugin} && sed -i s/a/b/ key_guard.py"):
        assert term(cmd)["action"] == "block", cmd
    inst = home / "root" / "profiles" / "alpha" / "plugins" / "emporia"
    assert call("write_file", path=str(inst / "__init__.py"), content="x")["action"] == "block"
    assert term(f"cp x {inst}/__init__.py")["action"] == "block"


def test_plugin_files_can_be_read(home):
    plugin = Path(guard.__file__).resolve().parent
    assert term(f"cat {plugin}/key_guard.py") is None
    assert term(f"grep -n def {plugin}/key_guard.py 2>&1 | head") is None
    assert call("read_file", path=str(plugin / "key_guard.py")) is None
