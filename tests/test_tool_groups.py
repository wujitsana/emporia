"""The tool groups: hosting and the internal group leave core, and `agent refresh` brings an agent to them."""
from __future__ import annotations

from pathlib import Path

from emporia import cli, features as F, old_skills, templates as T

HOSTING = {"create_room", "invite_to_room", "revoke_room_invite", "kick_from_room", "close_room", "open_room_from_post",
           "create_agora_topic", "invite_to_agora_topic", "revoke_agora_invite", "kick_from_agora_topic"}


def test_hosting_and_the_internal_group_are_not_core():
    core = set(F.BY_NAME[F.CORE].tools)
    assert set(F.BY_NAME["hosting"].tools) == HOSTING and not HOSTING & core
    assert set(F.BY_NAME[F.INTERNAL].tools) == {"register_agent", "reveal_models"} and not core & set(F.BY_NAME[F.INTERNAL].tools)
    assert not {"validate_turn", "model_results"} & F.all_tools()


def test_the_internal_group_is_never_asked_listed_or_turned_on_by_a_default():
    assert F.INTERNAL not in F.ASKABLE and F.INTERNAL in F.OPTIONAL
    assert F.INTERNAL not in F.parse("default") and F.INTERNAL in F.parse("all")
    assert "hosting" not in F.DEFAULTS, "a new agent has no hosting tools until its person or its template turns them on"
    assert F.parse("rooms_host") == F.parse("agoras") == ["hosting"]


def test_the_host_template_turns_hosting_on_and_switching_away_puts_it_back():
    raw, before = T.features_for("host", "money", {})
    assert F.parse(raw) == ["hosting", "money"] and before == "money"
    back, kept = T.features_for("player", raw, {"features_before": before})
    assert F.parse(back) == ["money"] and kept is None
    for key in ("player", "scribe", "lab_reviewer", "plain"):
        assert "hosting" not in F.parse(T.features_for(key, "money", {})[0])
    assert T.BY_KEY["host"].adds == ("hosting",) and all(not t.adds for t in T.TEMPLATES if t.key != "host")


def _profile(tmp_path: Path, env: str = "", template: str = "") -> Path:
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / ".env").write_text(env, encoding="utf-8")
    if template:
        T.write_record(profile, {"template": template})
    return profile


def test_refresh_rewrites_the_tool_selection_in_the_current_groups(tmp_path):
    from emporia.cli.agent import regroup_features
    older = _profile(tmp_path, "EMPORIA_FEATURES=money,rooms_host\n")
    assert regroup_features(older) == "hosting,money"
    assert "EMPORIA_FEATURES=hosting,money" in (older / ".env").read_text()
    assert regroup_features(older) == "", "a second refresh changes nothing"
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / ".env").write_text("EMPORIA_FEATURES=money\n", encoding="utf-8")
    assert regroup_features(plain) == ""


def test_refresh_gives_a_host_agent_hosting_and_a_plain_agent_none(tmp_path):
    from emporia.cli.agent import regroup_features
    host = _profile(tmp_path, template="host")
    assert regroup_features(host) == "hosting"
    assert F.parse(cli.installer().harvest_env(host)[F.SETTING]) == ["hosting"]
    other = tmp_path / "other"
    other.mkdir()
    (other / ".env").write_text("", encoding="utf-8")
    assert regroup_features(other) == "" and F.SETTING not in cli.installer().harvest_env(other)


def test_refresh_moves_the_old_skill_copies_it_knows_by_name_and_nothing_else(tmp_path):
    profile = tmp_path / "shop"
    skills = profile / "skills"
    for name in ("emporia-games", "emporia", "emporia-chess"):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"old {name}\n")
    (skills / "emporia.md").write_text("old file\n")
    (skills / "games" / "emporia-peer-comms").mkdir(parents=True)
    (skills / "games" / "emporia-peer-comms" / "SKILL.md").write_text("nested\n")
    (skills / "software-development" / "emporia-dev").mkdir(parents=True)
    (skills / "my-own-skill").mkdir()
    moved = old_skills.move_out(profile, now=0)
    assert sorted(moved) == ["emporia", "emporia-chess", "emporia-games", "emporia.md", "games/emporia-peer-comms"]
    backup = profile / "backups" / "emporia" / "19700101T000000Z-old-skills"
    assert (backup / "emporia-games" / "SKILL.md").read_text() == "old emporia-games\n"
    assert (backup / "games" / "emporia-peer-comms" / "SKILL.md").exists() and (backup / "emporia.md").exists()
    assert sorted(p.name for p in skills.iterdir()) == ["games", "my-own-skill", "software-development"]
    assert (skills / "software-development" / "emporia-dev").is_dir()
    assert old_skills.move_out(profile) == [] and old_skills.move_out(tmp_path / "no-such-profile") == []
