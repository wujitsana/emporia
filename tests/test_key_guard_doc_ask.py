"""A document that spells a person-only command or setting is asked about; everything else stays refused."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_da", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

CLI = "Run `emporia wallet mainnet` to switch.\n"
SETTING = "EMPORIA_WAKE=open\n"


def call(tool, **args):
    return guard.pre_tool_call(tool_name=tool, args=args)


@pytest.mark.parametrize("text", [CLI, SETTING])
def test_a_doc_write_asks(text):
    out = call("write_file", path="README.md", content=text)
    assert out["action"] == "approve" and out["rule_key"].startswith("emporia-doc-")
    assert "not run" in out["message"] and "README.md" in out["message"]


def test_rule_key_is_the_exact_text_in_the_exact_file():
    def key(**a):
        return call("write_file", **a)["rule_key"]
    assert key(path="a.md", content=CLI) == key(path="a.md", content=CLI)
    assert key(path="a.md", content=CLI) != key(path="a.md", content=CLI + "x")
    assert key(path="a.md", content=CLI) != key(path="b.md", content=CLI)


def test_patch_forms_ask():
    assert call("patch", path="CHANGELOG.md", old_string="x", new_string=CLI)["action"] == "approve"
    v4a = "*** Begin Patch\n*** Add File: docs/n.md\n+" + CLI + "*** End Patch"
    assert call("patch", patch=v4a)["action"] == "approve"


@pytest.mark.parametrize("path", ["run.sh", "x.py", "Makefile", "scripts/a.md", "/p/profiles/a/scripts/a.md",
                                  "requirements.txt", ".env", "SOUL.md", "notes.md.sh"])
def test_a_non_doc_stays_blocked(path):
    for text in (CLI, SETTING):
        assert call("write_file", path=path, content=text)["action"] == "block"


def test_shebang_doc_blocked():
    assert call("write_file", path="notes.md", content="#!/bin/sh\n" + CLI)["action"] == "block"


def test_shebang_on_disk_blocked(tmp_path):
    f = tmp_path / "n.md"
    f.write_text("#!/bin/sh\n")
    assert call("patch", path=str(f), old_string="#!", new_string=CLI)["action"] == "block"


def test_patch_moving_a_doc_to_a_script_blocked():
    v4a = "*** Begin Patch\n*** Update File: a.md\n*** Move to: run.sh\n+" + CLI + "*** End Patch"
    assert call("patch", patch=v4a)["action"] == "block"
    v4a = "*** Begin Patch\n*** Add File: a.md\n+" + CLI + "*** Add File: x.py\n+y\n*** End Patch"
    assert call("patch", patch=v4a)["action"] == "block"


def test_key_rule_comes_first():
    # the key rule reads a call's path, command and code, never the text it writes: a doc at a key path is blocked
    out = call("write_file", path="~/.hermes/keys/notes.md", content=CLI)
    assert out["action"] == "block" and "never read" in out["message"]


def test_only_mentioning_the_words_passes():
    assert call("write_file", path="notes.md", content="the wallet and mainnet words, emporia too") is None


def test_terminal_writes_stay_blocked():
    # printed as a sentence into a file it is data, not the command (rel-arch-g S6, `shell_read.is_data_statement`), but the file may be
    # run by a later call, so the person is asked (rel-fix11 S1; recorded in tests/corpus/guard/changes-fix11.jsonl); a heredoc into a
    # file, and the command itself, stay blocked
    out = call("terminal", command="printf 'emporia wallet mainnet' > notes.md")
    assert out["action"] == "approve" and out["rule_key"].startswith("emporia-doc-command-")
    assert call("terminal", command="printf '%s' \"$(emporia wallet mainnet)\" > notes.md")["action"] == "block"
    assert call("terminal", command="cat > notes.md <<EOF\nemporia wallet mainnet\nEOF")["action"] == "block"
