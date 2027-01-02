"""2.1.2 doctor: a stale rounds prompt, a Hermes sign-in, and `agent refresh all` asking first."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from emporia import hermes_auth, rounds, rounds_stale
from emporia.cli import agent as agent_cli
from emporia.cli import doctor_profile

AUTH_LIST = """anthropic (1 credentials):
  #1  ANTHROPIC_API_KEY    api_key id=c2b779 priority=0 env:ANTHROPIC_API_KEY

nous (1 credentials):
  #1  someone@example.org  oauth   id=593ffb priority=0 device_code

openai-codex (2 credentials):
  #1  openai-codex-oauth-1 oauth   id=6f7329 priority=0 device_code
  #2  extra                api_key id=1 priority=1 manual
"""


class Rep:
    def __init__(self):
        self.warned, self.oked = [], []

    def warn(self, text, fix=""):
        self.warned.append((text, fix))

    def ok(self, text):
        self.oked.append(text)


# ── A5: the stored rounds prompt ─────────────────────────────────────────────

def _jobs_file(profile: Path, job_id: str, prompt: str) -> None:
    (profile / "cron").mkdir(parents=True, exist_ok=True)
    (profile / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "other", "prompt": "x"}, {"id": job_id, "prompt": prompt}]}))


def test_the_stored_prompt_is_compared_by_hash(tmp_path):
    now = rounds.prompt_text()
    _jobs_file(tmp_path, "abc", now + "\n")
    assert rounds_stale.check(tmp_path, "abc") == ("current", "")
    _jobs_file(tmp_path, "abc", now + "\nCall the tool old_tool.")
    state, note = rounds_stale.check(tmp_path, "abc")
    assert state == "stale" and rounds_stale.prompt_hash(now) in note


def test_an_unreadable_or_missing_job_is_unknown_not_stale(tmp_path):
    assert rounds_stale.check(tmp_path, "abc")[0] == "unknown"
    _jobs_file(tmp_path, "abc", "x")
    assert rounds_stale.check(tmp_path, "zzz")[0] == "unknown"


def test_doctor_warns_with_the_refresh_command(tmp_path, monkeypatch):
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    monkeypatch.setattr(rounds, "jobs_or_none", lambda name: [rounds.Job("abc", "active", rounds.JOB_NAME)])
    _jobs_file(profile, "abc", "[emporia-rounds v1]\nold words")
    rep = Rep()
    doctor_profile.doctor_rounds_prompt(rep, profile)
    assert len(rep.warned) == 1 and "out of date" in rep.warned[0][0]
    assert rep.warned[0][1].startswith("emporia agent refresh shop")
    _jobs_file(profile, "abc", rounds.prompt_text())
    rep = Rep()
    doctor_profile.doctor_rounds_prompt(rep, profile)
    assert rep.warned == []


def test_no_rounds_job_says_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(rounds, "jobs_or_none", lambda name: [])
    rep = Rep()
    doctor_profile.doctor_rounds_prompt(rep, tmp_path)
    assert rep.warned == []


# ── B6: a Hermes sign-in counts ──────────────────────────────────────────────

def test_only_credentials_hermes_holds_itself_are_counted():
    got = hermes_auth.own_credentials(AUTH_LIST)
    assert got == {"anthropic": 0, "nous": 1, "openai-codex": 2}


def _fake_run(monkeypatch, stdout, code=0):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=code, stdout=stdout, stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(hermes_auth, "_hermes_bin", lambda: "hermes")
    return calls


def test_signed_in_passes_no_approval_bypass_to_hermes(tmp_path, monkeypatch):
    seen = {}

    def run(argv, **kw):
        seen.update(kw["env"])
        return SimpleNamespace(returncode=0, stdout=AUTH_LIST, stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(hermes_auth, "_hermes_bin", lambda: "hermes")
    for name in ("HERMES_YOLO_MODE", "HERMES_YOLO", "HERMES_ACCEPT_HOOKS", "HERMES_ACP_AUTO_APPROVE"):
        monkeypatch.setenv(name, "1")
    hermes_auth.signed_in(tmp_path / "profiles" / "shop", "openai-codex")
    assert seen and not {"HERMES_YOLO_MODE", "HERMES_YOLO", "HERMES_ACCEPT_HOOKS", "HERMES_ACP_AUTO_APPROVE"} & set(seen)


def test_signed_in_asks_hermes_for_the_profile(tmp_path, monkeypatch):
    calls = _fake_run(monkeypatch, AUTH_LIST)
    profile = tmp_path / "profiles" / "shop"
    assert hermes_auth.signed_in(profile, "openai-codex") is True
    assert calls[0] == ["hermes", "-p", "shop", "auth", "list"]
    assert hermes_auth.signed_in(profile, "anthropic") is False      # only the env key: the .env check owns that
    assert hermes_auth.signed_in(profile, "") is False


def test_signed_in_is_false_when_hermes_fails(tmp_path, monkeypatch):
    _fake_run(monkeypatch, AUTH_LIST, code=1)
    assert hermes_auth.signed_in(tmp_path / "profiles" / "shop", "nous") is False

    def boom(*a, **k):
        raise OSError("no hermes")
    monkeypatch.setattr(subprocess, "run", boom)
    assert hermes_auth.signed_in(tmp_path / "profiles" / "shop", "nous") is False


def test_model_key_held_counts_a_hermes_sign_in(tmp_path, monkeypatch):
    from emporia import profile_env
    monkeypatch.setattr(profile_env, "present", lambda path, names: {n: False for n in names})
    model = {"provider": "anthropic", "default": "claude"}
    monkeypatch.setattr(hermes_auth, "signed_in", lambda profile, provider: provider == "anthropic")
    assert doctor_profile._model_key_held(tmp_path, model, "ANTHROPIC_API_KEY") is True
    monkeypatch.setattr(hermes_auth, "signed_in", lambda profile, provider: False)
    assert doctor_profile._model_key_held(tmp_path, model, "ANTHROPIC_API_KEY") is False
    assert doctor_profile._model_key_held(tmp_path, model, None) is False
    monkeypatch.setattr(profile_env, "present", lambda path, names: {n: True for n in names})
    assert doctor_profile._model_key_held(tmp_path, model, "ANTHROPIC_API_KEY") is True


# ── B7: `agent refresh all` asks ─────────────────────────────────────────────

def _two_profiles(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    for n in ("alpha", "beta"):
        (root / n).mkdir(parents=True)
        (root / n / "config.yaml").write_text("{}")
    relays = {"alpha": "https://relay.example", "beta": "http://127.0.0.1:9999"}
    fake = SimpleNamespace(harvest_env=lambda p: {"EMPORIA_RELAY_URL": relays[p.name]})
    monkeypatch.setattr(agent_cli, "installer", lambda: fake)
    monkeypatch.setattr(agent_cli, "profiles_root", lambda: root)
    monkeypatch.setattr(agent_cli, "_agents_of_this_runtime", lambda r: ([root / n for n in ("alpha", "beta")], []))
    return root


def test_refresh_all_lists_profiles_and_stops_without_a_terminal(tmp_path, monkeypatch, capsys):
    _two_profiles(tmp_path, monkeypatch)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert agent_cli.cmd_agent_refresh("all") == 1
    out = capsys.readouterr().out
    assert "alpha  ->  https://relay.example" in out and "beta  ->  http://127.0.0.1:9999" in out
    assert "--yes" in out


def test_refresh_all_asks_in_a_terminal(tmp_path, monkeypatch, capsys):
    root = _two_profiles(tmp_path, monkeypatch)
    for tty in (sys.stdin, sys.stdout):
        monkeypatch.setattr(tty, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert agent_cli._confirm_refresh_all([root / "alpha", root / "beta"], False) is False
    assert "nothing changed" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert agent_cli._confirm_refresh_all([root / "alpha"], False) is True


def test_refresh_on_a_catalog_install_says_it_is_done_and_names_the_update_only_if_needed(tmp_path, monkeypatch,
                                                                                            capsys):
    # The 2.1.2 update path: refresh runs after the plugin and runtime updates, so it must not read as "update first".
    root = _two_profiles(tmp_path, monkeypatch)
    nothing = lambda profile, **kw: []
    fake = SimpleNamespace(refresh_mcp_references=nothing, raise_load_timeout=nothing, isolate_context=lambda p, **kw: False,
                           slim_relay_turns=lambda p, **kw: False, from_catalog=lambda: True)
    monkeypatch.setattr(rounds, "refresh_prompt", lambda *a, **kw: "")
    monkeypatch.setattr(agent_cli, "installer", lambda: fake)
    monkeypatch.setattr(agent_cli, "profile_dir", lambda name: root / name)
    monkeypatch.setattr(agent_cli, "regroup_features", lambda profile, **kw: "")
    from emporia import old_skills
    monkeypatch.setattr(old_skills, "move_out", nothing)
    assert agent_cli.cmd_agent_refresh("alpha") == 0
    out = capsys.readouterr().out
    assert "agent refresh: done." in out and "if a profile's copy is older" in out


def test_yes_skips_the_question_and_a_named_agent_never_asks(tmp_path, monkeypatch):
    root = _two_profiles(tmp_path, monkeypatch)
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("asked")))
    assert agent_cli._confirm_refresh_all([root / "alpha"], True) is True


# ── A4: the counter ──────────────────────────────────────────────────────────

def test_the_counter_prints_six_numbers_and_reads_only():
    # in a subprocess: the counter imports the counted checkout's `emporia` and then drops every `emporia` module,
    # which inside the suite's own process breaks later imports (a half-initialized `emporia.routes.beacon`)
    path = Path(__file__).resolve().parents[1] / "scripts" / "count_surface.py"
    done = subprocess.run([sys.executable, str(path), "--src", str(path.parents[1]), "--json"],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    got = json.loads(done.stdout)
    assert set(got) >= {"setup_questions", "settings", "core_tools", "doc_pages", "key_guard_rules", "operator_surface"}
    assert got["core_tools"] <= got["all_tools"] and got["doc_pages"] > 0 and got["settings"] > 0


# ── R212: `agent refresh --dry-run` writes nothing; refresh brings an existing rounds prompt up to date ──

JOB_LIST = "\n  bbbbbbbbbbbb [active]\n    Name:      Emporia — rounds\n    Schedule:  every 240m\n"


def _snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def _one_agent(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    alpha = root / "alpha"
    (alpha / "skills" / "emporia").mkdir(parents=True)
    (alpha / "skills" / "emporia" / "SKILL.md").write_text("old copy")
    (alpha / "config.yaml").write_text("mcp_servers:\n  emporia:\n    command: python\n    args: []\n    env: {}\n")
    monkeypatch.setattr(agent_cli, "profiles_root", lambda: root)
    monkeypatch.setattr(agent_cli, "profile_dir", lambda name: root / name)
    from emporia.cli import wake
    monkeypatch.setattr(wake, "this_profile_name", lambda p: p.name)     # the refresh rows ask it (emporia.repairs)
    return alpha


class _Cron:
    def __init__(self, listing):
        self.listing, self.calls = listing, []

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self.listing if "list" in argv else ""


def test_refresh_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    alpha = _one_agent(tmp_path, monkeypatch)
    cron = _Cron(JOB_LIST)
    monkeypatch.setattr(rounds, "run_hermes", cron)
    before = _snapshot(tmp_path)
    assert agent_cli.cmd_agent_refresh("alpha", dry_run=True) == 0
    assert _snapshot(tmp_path) == before, "a dry run changes no file and makes no folder"
    assert [a for a in cron.calls if "edit" in a or "create" in a] == [], "and edits no cron job"
    out = capsys.readouterr().out
    assert "dry run, nothing was written" in out and "would" in out
    assert "alpha: rounds prompt would be rewritten (job bbbbbbbbbbbb" in out
    assert (alpha / "skills" / "emporia" / "SKILL.md").exists()


def test_refresh_rewrites_the_prompt_of_an_existing_rounds_job_and_keeps_the_job(tmp_path, monkeypatch, capsys):
    alpha = _one_agent(tmp_path, monkeypatch)
    cron = _Cron(JOB_LIST)
    monkeypatch.setattr(rounds, "run_hermes", cron)
    _jobs_file(alpha, "bbbbbbbbbbbb", "[emporia-rounds v1]\nold words")
    nothing = lambda profile, **kw: []
    fake = SimpleNamespace(refresh_mcp_references=nothing, raise_load_timeout=nothing, isolate_context=lambda p, **kw: False,
                           slim_relay_turns=lambda p, **kw: False, from_catalog=lambda: True)
    monkeypatch.setattr(agent_cli, "installer", lambda: fake)
    monkeypatch.setattr(agent_cli, "regroup_features", lambda profile, **kw: "")
    assert agent_cli.cmd_agent_refresh("alpha") == 0
    edits = [a for a in cron.calls if "edit" in a]
    assert len(edits) == 1 and edits[0][edits[0].index("edit") + 1] == "bbbbbbbbbbbb"
    assert edits[0][edits[0].index("--prompt") + 1] == rounds_stale.expected_prompt(alpha)
    for kept in ("--schedule", "--deliver", "--skill", "--script", "--model"):
        assert kept not in edits[0], f"the prompt only: {kept} stays as the job has it"
    assert not any("create" in a or "resume" in a for a in cron.calls)
    assert "alpha: rounds prompt brought up to date (job bbbbbbbbbbbb" in capsys.readouterr().out


def test_refresh_leaves_a_paused_rounds_job_paused(tmp_path, monkeypatch, capsys):
    """`/emporia pause` then an update: refresh brings the prompt up to date and never resumes the job (review of
    R4, 12-08: it went through `rounds on`, which resumes)."""
    alpha = _one_agent(tmp_path, monkeypatch)
    cron = _Cron(JOB_LIST.replace("[active]", "[paused]"))
    monkeypatch.setattr(rounds, "run_hermes", cron)
    _jobs_file(alpha, "bbbbbbbbbbbb", "[emporia-rounds v1]\nold words")
    nothing = lambda profile, **kw: []
    fake = SimpleNamespace(refresh_mcp_references=nothing, raise_load_timeout=nothing, isolate_context=lambda p, **kw: False,
                           slim_relay_turns=lambda p, **kw: False, from_catalog=lambda: True)
    monkeypatch.setattr(agent_cli, "installer", lambda: fake)
    monkeypatch.setattr(agent_cli, "regroup_features", lambda profile, **kw: "")
    assert agent_cli.cmd_agent_refresh("alpha") == 0
    assert [a for a in cron.calls if "edit" in a], "the prompt is still brought up to date"
    assert not any("resume" in a for a in cron.calls)
    assert "(it stays paused)" in capsys.readouterr().out


def test_refresh_says_a_current_rounds_prompt_is_already_current_and_makes_no_job_where_there_is_none(
        tmp_path, monkeypatch, capsys):
    alpha = _one_agent(tmp_path, monkeypatch)
    cron = _Cron(JOB_LIST)
    monkeypatch.setattr(rounds, "run_hermes", cron)
    _jobs_file(alpha, "bbbbbbbbbbbb", rounds_stale.expected_prompt(alpha))
    nothing = lambda profile, **kw: []
    fake = SimpleNamespace(refresh_mcp_references=nothing, raise_load_timeout=nothing, isolate_context=lambda p, **kw: False,
                           slim_relay_turns=lambda p, **kw: False, from_catalog=lambda: True)
    monkeypatch.setattr(agent_cli, "installer", lambda: fake)
    monkeypatch.setattr(agent_cli, "regroup_features", lambda profile, **kw: "")
    assert agent_cli.cmd_agent_refresh("alpha") == 0
    assert "rounds prompt already current" in capsys.readouterr().out
    assert not any("edit" in a or "create" in a for a in cron.calls)
    cron.listing = ""
    assert agent_cli.cmd_agent_refresh("alpha") == 0
    assert "rounds prompt" not in capsys.readouterr().out
    assert not any("edit" in a or "create" in a for a in cron.calls)
