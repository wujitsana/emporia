"""E9, E10 and the version line of the update design, for a host that is not Hermes: a managed install (runtime link under a
root), Claude Code's hook wiring, a plain MCP / SDK / unmanaged install. A local git repo plays the project; the release
list and GitHub's compare answer from stubs; no package is installed."""
import argparse
import json
import subprocess
from pathlib import Path

import pytest

from emporia import agent_sdk, managed, release_source, update_managed, version_line
from emporia import runtime_swap as rs
from emporia.guard import check, wiring
from helpers import update_fakes as fk


@pytest.fixture
def world(tmp_path, monkeypatch):
    url, rel = fk.make_source(tmp_path)
    monkeypatch.setattr(rs, "build_packages", lambda d, sha, run, uv, py: fk.fake_venv(Path(d)))
    monkeypatch.setattr(update_managed, "_key_dirs", lambda: [])
    monkeypatch.setattr("emporia.__version__", "2.1.2")      # this process stands for the install it updates, whatever release the tests are of
    listing = {"schema": 1, "latest": {**rel["2.1.3"], "version": "2.1.3", "oldest_supported": "2.1.1"},
               "releases": [{**rel[v], "version": v, "oldest_supported": "2.1.1"} for v in rel]}
    texts = {release_source.RELEASES_URL: json.dumps(listing)}

    def fetch(u):
        if u in texts:
            return texts[u]
        if "/compare/main..." in u:
            return json.dumps({"status": "behind"})
        raise release_source.NoRelease("offline")
    lines: list[str] = []
    return {"url": url, "rel": rel, "root": tmp_path / "share" / "emporia", "fetch": fetch, "say": lines.append, "lines": lines,
            "texts": texts}


def _args(**kw):
    return argparse.Namespace(**{"to": "", "check": False, "rollback": False, "adopt": False, "yes": False, "repo": "",
                                 "any_branch": False, **kw})


def _cmd(w, **kw):
    return update_managed.cmd(_args(repo=w["url"], **kw), fetch=w["fetch"], say=w["say"], tty=False, root=w["root"])


def _serves(root):
    return fk.imported_from(root / "runtime").read_text().split('"')[1]


def test_e9_a_managed_install_updates_with_one_command_and_goes_back_with_one(world):
    root, rel = world["root"], world["rel"]
    assert _cmd(world, to=rel["2.1.2"]["sha"], adopt=True) == 0 and _serves(root) == "2.1.2"
    assert _cmd(world, check=True) == 0 and "latest release is 2.1.3" in world["lines"][-1]
    assert _cmd(world) == 0 and _serves(root) == "2.1.3"
    assert "Emporia updated to 2.1.3" in "\n".join(world["lines"]) and "Restart the host" in world["lines"][-1]
    assert _cmd(world) == 0 and "already at" in world["lines"][-1]
    assert _cmd(world, rollback=True) == 0 and _serves(root) == "2.1.2"
    assert "already upgraded" in "\n".join(world["lines"]) and "relay db restore" in "\n".join(world["lines"][-3:])
    assert _cmd(world, rollback=True) == 1                                         # exactly one previous


def test_e9_a_commit_named_by_hand_wins_and_must_be_on_main(world):
    root, rel = world["root"], world["rel"]
    assert _cmd(world, to=rel["2.1.2"]["sha"]) == 0 and _serves(root) == "2.1.2"
    assert _cmd(world, to="v2.1.3") == 2 and _cmd(world, to=rel["2.1.3"]["sha"][:12]) == 2     # a tag or a short sha is no commit
    base = world["fetch"]
    world["fetch"] = lambda u: json.dumps({"status": "diverged"}) if "/compare/" in u else base(u)
    assert _cmd(world, to=rel["2.1.3"]["sha"]) == 1 and "not confirmed on the project's main" in world["lines"][-1]
    assert _serves(root) == "2.1.2"
    assert _cmd(world, to=rel["2.1.3"]["sha"], any_branch=True) == 0 and _serves(root) == "2.1.3"


def test_e9_a_failed_fetch_leaves_the_runtime_alone_and_says_what_to_try(world):
    root, rel = world["root"], world["rel"]
    _cmd(world, to=rel["2.1.2"]["sha"])
    assert update_managed.cmd(_args(repo="file:///nowhere.git"), fetch=world["fetch"], say=world["say"], tty=False, root=root) == 1
    assert _serves(root) == "2.1.2" and "unchanged" in "\n".join(world["lines"])
    world["texts"].clear()                                                          # the release list cannot be read
    assert _cmd(world) == 1 and "--to <full sha>" in world["lines"][-1] and _serves(root) == "2.1.2"


def test_e9_stale_wiring_stops_the_swap_without_a_terminal_and_says_the_one_step(world, monkeypatch):
    root, rel = world["root"], world["rel"]
    _cmd(world, to=rel["2.1.2"]["sha"])
    monkeypatch.setattr(update_managed, "_key_dirs", lambda: [Path("/k")])
    monkeypatch.setattr(managed, "read_wiring_records", lambda dirs: [{"host": "claude-code", "wiring": 0, "key_dir": "/k"}])
    monkeypatch.setattr(update_managed, "_oldest_wiring", lambda folder, run: 1)
    assert _cmd(world) == 1 and "emporia update --yes" in world["lines"][-1] and _serves(root) == "2.1.2"
    assert _cmd(world, yes=True) == 0 and _serves(root) == "2.1.3"
    assert "guard-config" in "\n".join(world["lines"])


def test_e9_a_hook_with_a_stale_wiring_number_blocks_every_call_with_the_fix_line(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "OLDEST_WIRING", 2)
    call = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(tmp_path), "--wiring", "1"], call)
    body = json.loads(out)["hookSpecificOutput"]
    assert body["permissionDecision"] == "deny" and "wiring 1" in body["permissionDecisionReason"] and "guard-config" in body["permissionDecisionReason"]
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(tmp_path)], call)       # a line from before there were numbers
    assert "wiring 0" in out
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(tmp_path), "--wiring", "2"], call)
    assert "wiring" not in out


def test_e9_the_hook_line_carries_its_number_and_a_dangling_link_blocks(tmp_path):
    text, _ = wiring.build("claude-code", str(tmp_path / "keys"), "person")
    command = json.loads(text)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert f"--wiring {check.WIRING}" in command
    dangling = command.replace(wiring.hook_command(), f"'{tmp_path}/runtime/.venv/bin/python' -m emporia.guard")      # a link to nothing
    done = subprocess.run(["sh", "-c", dangling], input="{}", capture_output=True, text=True)
    assert done.returncode == 2 and "Blocked by Emporia" in done.stderr


def test_e9_a_versioned_runtime_is_named_through_its_link_for_every_host(tmp_path):
    root = tmp_path / "emporia"
    (root / "runtime-abc123abc123" / ".venv").mkdir(parents=True)
    (root / "runtime").symlink_to("runtime-abc123abc123")
    assert managed.managed_root(root / "runtime-abc123abc123" / ".venv") == root
    assert managed.managed_root(tmp_path) is None


def test_e10_an_install_that_is_not_ours_gets_the_exact_command_never_a_guess(world, monkeypatch):
    sha = world["rel"]["2.1.3"]["sha"]
    for kind, word in (("pip", "pip install --upgrade"), ("uv-tool", "uv tool install --force")):
        monkeypatch.setattr(managed, "kind", lambda k=kind: k)
        world["lines"].clear()
        assert update_managed.cmd(_args(), fetch=world["fetch"], say=world["say"], tty=False, root=None) == 0
        text = "\n".join(world["lines"])
        assert word in text and f"@{sha}" in text and "--adopt" in text and not (world["root"]).exists()


def test_e10_adopt_moves_a_plain_install_to_the_managed_layout_and_leaves_the_old_one(world, monkeypatch):
    monkeypatch.setattr(managed, "kind", lambda: "pip")
    assert _cmd(world, adopt=True) == 0 and _serves(world["root"]) == "2.1.3"
    assert "Managed install at" in "\n".join(world["lines"])


def test_e10_the_sdk_says_whether_it_is_behind_its_relay_and_the_one_line_is_silent_when_current():
    health = {"version": "9.9.9", "oldest_supported": "2.1.1"}
    state = version_line.update_state("https://r.test", fetch=lambda u: health)
    assert callable(agent_sdk.update_state)
    assert state["behind"] == "agent" and "Your person" in state["note"]
    old = version_line.line("2.1.0", "2.1.0", "2.1.3")
    assert "some games need the newer relay" in old and "emporia relay update" in old
    assert "serves Emporia 2.2.0 and later" in version_line.line("2.2.0", "2.2.0", "2.1.3", "emporia update")
    assert version_line.line("2.1.3", "2.1.1", "2.1.3") == "" and version_line.line("", "", "2.1.3") == ""
