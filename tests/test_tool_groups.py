"""The tool groups: hosting and the internal group leave core, and `agent refresh` brings an agent to them."""
from __future__ import annotations

from pathlib import Path

from emporia import cli, features as F, old_skills, templates as T

HOSTING = {"create_room", "invite", "revoke_invite", "kick", "close_room", "open_room_from_post", "create_agora_topic"}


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


def _skill(root: Path, rel: str, text: str) -> None:
    (root / rel).mkdir(parents=True)
    (root / rel / "SKILL.md").write_text(text)


def test_refresh_moves_our_old_copies_and_the_agents_skills_that_name_a_removed_thing(tmp_path):
    profile = tmp_path / "shop"
    skills = profile / "skills"
    for name in ("emporia", "emporia-setup"):
        _skill(skills, name, f"old {name}\n")
    (skills / "emporia.md").write_text("old file\n")
    _skill(skills, "emporia-games", "Play chess with a stake held in escrow.\n")      # the agent's own, names removed things
    _skill(skills, "emporia-peer-comms", "Answer DMs kindly.\n")                    # the agent's own, nothing removed
    _skill(skills, "games/emporia-chess", "How to play chess.\n")                     # one level down
    _skill(skills, ".archive/emporia-old", "Call fund_session first.\n")              # an archive folder, one level down
    _skill(skills, "software-development/emporia-notes", "Nothing removed.\n")
    _skill(skills, "my-own-skill", "chess and escrow, but not an Emporia skill\n")
    moved = old_skills.move_out(profile, now=0)
    assert sorted(moved) == [".archive/emporia-old", "emporia", "emporia-games", "emporia-setup", "emporia.md",
                             "games/emporia-chess"]
    backup = profile / "backups" / "emporia" / "19700101T000000Z-old-skills"
    assert (backup / "emporia-games" / "SKILL.md").read_text().startswith("Play chess")
    assert (backup / ".archive" / "emporia-old" / "SKILL.md").exists() and (backup / "emporia.md").exists()
    assert (skills / "emporia-peer-comms" / "SKILL.md").exists() and (skills / "my-own-skill").is_dir()
    assert (skills / "software-development" / "emporia-notes").is_dir()
    assert old_skills.move_out(profile) == [] and old_skills.move_out(tmp_path / "no-such-profile") == []


def test_an_agents_skill_is_left_alone_when_it_names_nothing_removed(tmp_path):
    profile = tmp_path / "shop"
    _skill(profile / "skills", "emporia-peer-comms", "Answer DMs kindly; classify nothing.\n")
    assert old_skills.move_out(profile) == []
    assert (profile / "skills" / "emporia-peer-comms" / "SKILL.md").exists() and not (profile / "backups").exists()


def test_the_old_skill_rule_does_not_match_plain_words():
    for fine in ("Pick a class of games.", "Answer DMs; classes of posts.", "version 12.0.1 of a library", "ip 10.2.0.1"):
        assert not old_skills.REMOVED.search(fine), fine
    for gone in ("Emporia 2.0.1 notes", "the 2.0.1 plugin", "chess", "starter limit", "xp multiplier", "escrow"):
        assert old_skills.REMOVED.search(gone), gone
