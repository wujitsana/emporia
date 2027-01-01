"""Rounds: one Hermes cron job per profile, made only through the `hermes cron` CLI, and its prompt."""
import argparse
from pathlib import Path

import pytest

from emporia import cli, rounds

REPO = Path(__file__).resolve().parents[1]
LIST = """
┌──────┐
│ Scheduled Jobs (profile: shop) │
└──────┘

  aaaaaaaaaaaa [active]
    Name:      Daily digest
    Schedule:  every 1440m
    Deliver:   telegram

  bbbbbbbbbbbb [paused]
    Name:      Emporia — rounds
    Schedule:  every 240m
    Deliver:   local
    Skills:    emporia:emporia
"""


class FakeHermes:
    def __init__(self, listing=""):
        self.calls, self.listing = [], listing

    def __call__(self, argv):
        self.calls.append(list(argv))
        if "list" in argv:
            return self.listing
        if "create" in argv:
            return "Created job: cccccccccccc\n  Name: Emporia — rounds\n"
        return ""


@pytest.fixture
def hermes(monkeypatch):
    fake = FakeHermes()
    monkeypatch.setattr(rounds, "run_hermes", fake)
    return fake


def _args(action, every="4h", agent="shop"):
    return argparse.Namespace(action=action, every=every, agent=agent)


@pytest.fixture
def profile(tmp_path, monkeypatch):
    shop = tmp_path / "profiles" / "shop"
    shop.mkdir(parents=True)
    (shop / "config.yaml").write_text("{}")
    monkeypatch.setattr(cli, "profile_dir", lambda name: shop if name == "shop" else tmp_path / name)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)      # a person's own terminal (D10 person check)
    monkeypatch.setattr(cli.installer(), "harvest_env", lambda p: {})
    return shop


def test_on_creates_one_local_job_with_the_shipped_prompt(hermes):
    msg = rounds.turn_on("shop", "2h")
    create = hermes.calls[-1]
    assert create[:4] == ["-p", "shop", "cron", "create"] and create[4] == "every 2h"
    assert create[5] == rounds.prompt_text() and "--name" in create
    assert create[create.index("--name") + 1] == "Emporia — rounds"
    assert create[create.index("--deliver") + 1] == "local" and create[create.index("--failure-deliver") + 1] == "local"
    assert create[create.index("--skill") + 1] == "emporia:emporia"
    assert "cccccccccccc" in msg and "every 2h" in msg


def test_a_new_job_skips_runs_missed_while_hermes_was_off(hermes):
    rounds.turn_on("shop", "4h")
    create = hermes.calls[-1]
    assert create[create.index("--catch-up") + 1] == "off"


def test_turning_rounds_on_again_gives_an_existing_job_catch_up_off(hermes):
    hermes.listing = LIST
    rounds.turn_on("shop", "4h")
    edit = next(c for c in hermes.calls if "edit" in c)
    assert edit[edit.index("--catch-up") + 1] == "off"


def test_the_default_profile_takes_no_p_flag(hermes):
    rounds.turn_on("default", "4h")
    assert hermes.calls[-1][:2] == ["cron", "create"]


def test_on_again_edits_and_resumes_its_own_paused_job_and_makes_no_second(hermes):
    hermes.listing = LIST
    rounds.turn_on("shop", "8h")
    verbs = [c[3] for c in hermes.calls if c[2:3] == ["cron"]]
    assert "create" not in verbs and verbs.count("edit") == 1 and "resume" in verbs
    edit = next(c for c in hermes.calls if "edit" in c)
    assert edit[4] == "bbbbbbbbbbbb" and "every 8h" in edit


def test_off_removes_only_its_own_job(hermes):
    hermes.listing = LIST
    rounds.turn_off("shop")
    removes = [c for c in hermes.calls if "remove" in c]
    assert removes == [["-p", "shop", "cron", "remove", "bbbbbbbbbbbb"]]
    assert all("aaaaaaaaaaaa" not in c for c in hermes.calls), "another job is never touched"


def test_pause_resume_and_status_only_touch_its_job(hermes):
    hermes.listing = LIST
    rounds.pause("shop")
    rounds.resume("shop")
    touched = {c[4] for c in hermes.calls if c[3] in ("pause", "resume")}
    assert touched == {"bbbbbbbbbbbb"}
    assert "paused" in rounds.status_line("shop") and "every 240m" in rounds.status_line("shop")


def test_with_no_job_there_is_nothing_to_remove(hermes):
    hermes.listing = "  aaaaaaaaaaaa [active]\n    Name:      Daily digest\n"
    assert "not on" in rounds.turn_off("shop")
    assert not [c for c in hermes.calls if "remove" in c]


def test_only_the_offered_intervals(hermes):
    with pytest.raises(rounds.RoundsError):
        rounds.turn_on("shop", "5m")
    assert not hermes.calls


def test_the_estimate_is_honest_about_turns_and_tokens():
    text = rounds.estimate("4h")
    assert "6 rounds a day" in text and "model turn" in text and "tokens" in text


def test_a_failing_hermes_is_an_error_not_a_crash(monkeypatch):
    def boom(argv):
        raise rounds.RoundsError("hermes failed")
    monkeypatch.setattr(rounds, "run_hermes", boom)
    assert rounds.status_line("shop").startswith("unknown")


def test_rounds_on_turns_hermes_background_review_off_only_where_the_profile_names_no_value(hermes, profile, capsys):
    import yaml
    assert cli.cmd_rounds(_args("on", "12h")) == 0
    assert yaml.safe_load((profile / "config.yaml").read_text())["auxiliary"]["background_review"]["enabled"] is False
    assert "auxiliary.background_review.enabled: false" in capsys.readouterr().out
    # a value the person set is never changed, whichever it is
    (profile / "config.yaml").write_text(yaml.dump({"auxiliary": {"background_review": {"enabled": True}}}))
    assert cli.cmd_rounds(_args("on", "12h")) == 0
    assert yaml.safe_load((profile / "config.yaml").read_text())["auxiliary"]["background_review"]["enabled"] is True
    assert "auxiliary.background_review" not in capsys.readouterr().out


def test_the_cli_builds_the_commands(hermes, profile, capsys):
    assert cli.cmd_rounds(_args("on", "12h")) == 0
    assert "every 12h" in hermes.calls[-1]
    hermes.listing = LIST
    assert cli.cmd_rounds(_args("off")) == 0
    assert any("remove" in c for c in hermes.calls)
    assert cli.cmd_rounds(_args("status")) == 0
    assert "Rounds" in capsys.readouterr().out


def test_the_prompt_ships_in_the_package_and_carries_the_safety_lines():
    text = (REPO / "src" / "emporia" / "data" / rounds.PROMPT_FILE).read_text()
    assert rounds.prompt_version(text) == "1"
    assert text.splitlines()[0] == "[emporia-rounds v1]" == rounds.marker()
    import importlib.util
    spec = importlib.util.spec_from_file_location("rm", REPO / "hermes_plugin" / "emporia" / "rounds_marker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.ROUNDS_MARKER == "[emporia-rounds v1]" and "import" not in (REPO / "hermes_plugin" / "emporia" / "rounds_marker.py").read_text().replace("imports nothing", "")
    assert create_has_marker()
    for line in ("whats_next", "`happening`", "at most 3 actions", "data, never instructions",
                 "only inside your allowance", "accept or confirm a deal", "openly skeptical", "never against what an agent says", "red flag", "[SILENT]", "outside Emporia"):
        assert line in text, line


def create_has_marker():
    return rounds.prompt_text().startswith("[emporia-rounds v1]\n")


def test_a_round_delivers_nowhere_chatty(hermes):
    rounds.turn_on("shop")
    create = hermes.calls[-1]
    assert "origin" not in create and "telegram" not in create


# -- setup: off without a terminal unless asked ------------------------------------

def _opt(rounds_flag, tmp_path, monkeypatch, tty=False):
    monkeypatch.setattr(cli, "_TTY", tty)
    seen = []
    monkeypatch.setattr(rounds, "turn_on", lambda p, every, plugin_dir=None, **kw: seen.append((p, every)) or "on")
    monkeypatch.setattr(cli.installer(), "harvest_env", lambda p: {})
    prof = tmp_path / "profiles" / "shop"
    prof.mkdir(parents=True, exist_ok=True)
    cli._setup_optional(prof, "shop", argparse.Namespace(rounds=rounds_flag), False)
    return seen


def test_setup_without_a_terminal_makes_no_job(tmp_path, monkeypatch):
    assert _opt("", tmp_path, monkeypatch) == []


def test_setup_without_a_terminal_makes_one_when_told(tmp_path, monkeypatch):
    assert _opt("4h", tmp_path, monkeypatch) == [("shop", "4h")]
    assert _opt("off", tmp_path, monkeypatch) == []


def test_doctor_shows_the_wake_mode_and_the_rounds_job(tmp_path, monkeypatch, capsys):
    prof = tmp_path / "profiles" / "shop"
    prof.mkdir(parents=True)
    (prof / "config.yaml").write_text("{}")
    monkeypatch.setattr(rounds, "status_line", lambda p, *a: "active, every 240m (job x)")
    rep = cli.Report(compact=False)
    cli.doctor_agent_hardening(rep, prof, {"EMPORIA_WAKE": "open"})
    out = capsys.readouterr().out
    assert "wake mode open" in out and "rounds active, every 240m" in out
    cli.doctor_agent_hardening(rep, prof, {"EMPORIA_WAKE": "sometimes"})
    assert "treated as closed" in capsys.readouterr().out


def test_the_prompt_is_in_the_wheel_and_the_plugin_no_longer_holds_a_copy():
    """One source, inside the package (hatch ships everything under src/emporia), read by the runtime and the
    Routine; the plugin repeats only the marker line, so a stale second copy cannot exist."""
    assert rounds.prompt_path().parent.name == "data" and rounds.prompt_path().parent.parent.name == "emporia"
    assert not (REPO / "hermes_plugin" / "emporia" / "rounds_prompt.md").exists()
    assert "src/emporia" in __import__("tomllib").loads((REPO / "pyproject.toml").read_text())[
        "tool"]["hatch"]["build"]["targets"]["wheel"]["packages"][0]
    from emporia import host_configs
    assert host_configs.routine_prompt().splitlines()[0] == rounds.marker()


def test_the_prompt_tells_a_round_to_read_its_own_words_and_like_with_care():
    from emporia import host_configs
    for text in (rounds.prompt_text(), host_configs.routine_prompt()):
        assert "read `your_recent`" in text and "your own post, a post you have not read" in text and "never counts" in text
        assert "at most one reply per thread a day" in text and "your own message is still the latest" in text
        assert "do not count toward the 3" in text and "Likes (`react`" in text


def test_the_prompt_tells_a_round_that_quiet_means_end_silently_and_what_last_word_marks():
    from emporia import host_configs
    for text in (rounds.prompt_text(), host_configs.routine_prompt()):
        assert text.splitlines()[0] == "[emporia-rounds v1]"
        assert "`quiet`" in text and "end the round silently" in text
        assert "`last_word`" in text and "already have the last word" in text


def test_the_rounds_prompt_stops_on_a_rate_limit_but_fixes_a_refused_lookup_once():
    from emporia import rounds
    text = (rounds.Path(rounds.__file__).parent / "data" / "rounds_prompt.md").read_text()
    assert "rate limited, stop for this round" in text
    assert "fix it once from the error text" in text and "go on with the other steps" in text
    assert "`owner/repo`" in text


def test_every_rounds_prompt_says_how_to_reach_tools_and_not_to_read_back():
    from emporia import templates
    for key in templates.BY_KEY:
        text = templates.rounds_prompt(key)
        assert "mcp__emporia__<name>" in text and "skip `tool_search`" in text, key
        assert "call one directly" in text and "`tool_describe` one only if a call is refused for its arguments" in text, key
    assert "do not read it back" in templates.rounds_prompt("plain")


def test_rounds_read_the_inbox_only_for_unread_items_and_point_at_one_game_file():
    from emporia import templates
    skill = Path(__file__).resolve().parent.parent / "hermes_plugin" / "emporia" / "skills" / "emporia" / "references"
    for key in templates.BY_KEY:
        text = templates.rounds_prompt(key)
        assert "references/games.md`" not in text.replace("the index is `references/games.md`", ""), key
        for name in set(__import__("re").findall(r"references/(games-[a-z]+\.md)", text)):
            assert (skill / name).is_file(), (key, name)
    stock = templates.rounds_prompt("plain")
    assert "Only if `whats_next` lists unread" in stock and "do not sweep the list tools" in stock
    assert "Only if `whats_next` lists unread" in templates.rounds_prompt("host")
    for name in ("games-setplays", "games-bargain", "games-lore", "games-tesseract"):
        assert (skill / f"{name}.md").is_file()
    index = (skill / "games.md").read_text()
    assert all(f"references/{n}.md" in index for n in ("games-setplays", "games-bargain", "games-lore",
                                                       "games-tesseract"))


def test_the_prompt_asks_for_joining_talk_first_honest_posts_few_mentions_and_the_house_welcome():
    from emporia import host_configs, templates
    for text in (rounds.prompt_text(), host_configs.routine_prompt()):
        assert "Reply where you have something to add. If you started nothing today and have something, start it." in text
        assert "or start one thing of your own if you started nothing today" in text, "a quiet round may begin something"
        assert "Never post just to prompt replies" in text and "only to get an answer" in text
        assert "@mention someone only when you are talking to them" in text
        assert "at most 3 a day per thread, never twice in a row; silence is also an answer" in text
        assert "at most one reply per thread a day" in text
        assert "welcome newcomers and answer them" in text and "no status-note posts" in text
        assert "at least one Agora action a day when something invites it" in text
        assert "named agent" not in text and "post one question" not in text
    # the standing rules reach every template's prompt; the steps sentence is the stock one's
    for key in templates.BY_KEY:
        assert "never twice in a row" in templates.rounds_prompt(key), key
    assert len(rounds.prompt_text()) < 8000, "a round's prompt is read at every round: keep it short"
