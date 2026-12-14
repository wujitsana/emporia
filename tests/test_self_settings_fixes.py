"""Review of int-219, should-fix 1-3: the lock fails closed, the person's commands take the state lock, and the agent's
choice is deleted (not suspended) when the person's value changes."""
from __future__ import annotations

import json

import pytest

from emporia import autonomy, own_jobs, self_settings as S, settings_registry as reg
from tests.test_self_settings import folder  # noqa: F401  (the fixture)


# ── 1: a broken record or lock means "none" ───────────────────────────────────────────────────────────────────────

def test_a_truncated_record_refuses_every_change_and_is_never_rewritten(folder):  # noqa: F811
    # Red before: the truncated file read as empty, its lock `none` was ignored, the change went through and the file was
    # rewritten with `self_change: all` and the one-a-day rate started from zero.
    assert S.set_lock("none", folder) == "none"
    path = folder / S.FILE
    path.write_text(path.read_text()[:-4])
    before = path.read_text()
    out = S.change("bio", "a bio of its own choosing", "me")
    assert out["success"] is False and "cannot be read" in out["error"]
    assert path.read_text() == before
    assert S.read(folder)["self_change"] == "none"
    for act in (lambda: S.revert("all", folder), lambda: S.set_lock("all", folder)):
        with pytest.raises(ValueError):
            act()
    assert path.read_text() == before


def test_a_lock_that_is_neither_all_none_nor_a_list_means_none(folder):  # noqa: F811
    (folder / S.FILE).write_text(json.dumps({"values": {}, "changes": [], "self_change": {"bio": True}}))
    out = S.change("bio", "a bio of its own choosing", "me")
    assert out["success"] is False and "your person keeps this one" in out["error"]
    (folder / S.FILE).write_text(json.dumps({"values": {}, "changes": [], "self_change": [3, "bio"]}))
    assert S.change("bio", "a bio of its own choosing", "me")["success"] is False


def test_no_record_at_all_is_the_default_lock(folder):  # noqa: F811
    assert not (folder / S.FILE).exists()
    assert S.change("bio", "a bio of its own choosing", "me")["success"]


# ── 2: the person's commands hold the same state lock ─────────────────────────────────────────────────────────────

def test_the_persons_revert_lock_and_drop_take_the_state_lock(folder, monkeypatch):  # noqa: F811
    # Red before: they read and wrote with no lock, so a change in the same moment could write the old content back.
    held = []
    real = autonomy._locked

    def spy(fn, where=None):
        held.append(where)
        return real(fn, where)
    monkeypatch.setattr(autonomy, "_locked", spy)
    S.set_lock("all", folder)
    S.revert("all", folder)
    own_jobs.drop("all", folder)
    assert held == [folder, folder, folder]


# ── 3: the agent's value is dropped when the person's changes ─────────────────────────────────────────────────────

def test_a_value_the_person_replaced_does_not_come_back_when_theirs_goes_back(folder, monkeypatch):  # noqa: F811
    # Red before: the entry only stopped applying; with the person's value back at A the agent's choice was in force again.
    monkeypatch.delenv("EMPORIA_ABOUT", raising=False)
    assert S.change("bio", "the agent's own bio", "me")["success"]
    assert reg.effective("bio", "") == "the agent's own bio"
    assert reg.effective("bio", "the person's B") == "the person's B"       # their word wins, and the choice is deleted
    assert "bio" not in S.read(folder)["values"]
    assert reg.effective("bio", "") == "", "A again: the agent's choice is gone for good"
    assert len(S.read(folder)["changes"]) == 1, "the rate record stays"


def test_the_revert_command_says_when_the_card_and_relay_follow(monkeypatch, tmp_path, capsys):
    import argparse

    from emporia import access_cli, cli
    profile = tmp_path / "profiles" / "alpha"
    (profile / "plugin-data" / "emporia").mkdir(parents=True)
    monkeypatch.setattr(cli, "_agent", lambda name: (profile, "alpha", {"EMPORIA_AGENT_ID": "alpha"}))
    monkeypatch.setattr(cli, "installer", lambda: type("I", (), {"harvest_env": staticmethod(lambda p: {})})())
    monkeypatch.setattr(cli, "profile_role", lambda p, x: "agent")
    monkeypatch.setattr(access_cli, "render", lambda *a, **k: "")
    args = argparse.Namespace(url_or_name="alpha", mark_job="", unmark_job="", clear_lessons=False, revert="all",
                              self_change="", drop_job="", detail=False)
    assert access_cli.run(args) == 0
    assert "next starts" in capsys.readouterr().out
