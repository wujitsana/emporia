"""`emporia update` never goes to an older release by accident; `--check` says newer, the same or older. Fakes only, no install."""
import argparse
import json

import pytest

import emporia
from emporia import managed, runtime_swap as rs, update_managed

SHA_A, SHA_B = "a" * 40, "b" * 40


def _releases(version: str, sha: str = SHA_B) -> str:
    entry = {"version": version, "sha": sha, "tree": "c" * 40, "oldest_supported": "2.1.0"}
    return json.dumps({"latest": entry, "releases": [entry]})


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Returns call(version_running, latest_text, **flags) -> (exit code, lines said)."""
    monkeypatch.setattr(managed, "kind", lambda: "pip")
    monkeypatch.setattr(managed, "managed_root", lambda: None)

    def call(running, text, root=None, head=SHA_A, **flags):
        monkeypatch.setattr(emporia, "__version__", running)
        monkeypatch.setattr(rs, "current_folder", lambda r: tmp_path)
        monkeypatch.setattr(rs, "head_of", lambda f: head)
        said: list[str] = []
        args = argparse.Namespace(**{"to": "", "check": False, "any_branch": True, **flags})
        code = update_managed.cmd(args, fetch=lambda url: text, say=said.append, tty=False, root=root)
        return code, "\n".join(said)
    return call


def test_relation_compares_numerically():
    assert update_managed.relation("2.1.9", "2.1.10") == "newer"
    assert update_managed.relation("2.1.3", "2.1.3") == "same"
    assert update_managed.relation("2.1.3", "2.1.2") == "older"
    assert update_managed.relation("2.1.3", "?") == "unknown"


def test_a_newer_target_proceeds(run):
    code, out = run("2.1.2", _releases("2.1.3"))
    assert code == 0 and "older" not in out and "emporia update --adopt" in out


def test_the_same_version_and_commit_is_a_no_op_as_before(run, tmp_path):
    code, out = run("2.1.3", _releases("2.1.3", SHA_A), root=tmp_path)
    assert code == 0 and "nothing to do" in out


def test_an_older_target_is_refused_without_to(run):
    code, out = run("2.1.3", _releases("2.1.2"))
    assert code == 1 and "older" in out and "--to <full sha>" in out and "nothing was changed" in out


def test_an_older_target_is_taken_when_to_names_the_commit(run):
    code, out = run("2.1.3", _releases("2.1.2"), to=SHA_B)
    assert code == 0 and "older" not in out and SHA_B[:12] in out


def test_check_says_newer_same_or_older(run):
    assert "newer than the one you run" in run("2.1.2", _releases("2.1.3"), check=True)[1]
    assert "Nothing newer" in run("2.1.3", _releases("2.1.3", SHA_A), check=True)[1]
    code, out = run("2.1.3", _releases("2.1.2"), check=True)
    assert code == 0 and "OLDER than the one you run" in out
