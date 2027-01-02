"""int-219 review, Known limit 1: Hermes attaches a file named in a reply (`MEDIA:<path>`, or a bare path) with no tool call, and
its refused-folder list lacks `<profile>/home/.hermes/keys` unless strict delivery is on
(`gateway/platforms/base.py:1020-1070` `validate_media_delivery_path`, `:820-830` the denylist). No hook Emporia registers can
change a reply (`post_llm_call`'s return value is ignored: `agent/turn_finalizer.py:506-520`; `transform_llm_output`, which can,
is not one of the plugin's `provides_hooks`), so setup turns the strict mode on and doctor says when it is off.

rel-fix3 item 2 (Hermes 1.0.4 audit N1): the root's gateway serves a profile in a process shared with others and reads, for it,
only the profile's own config.yaml `gateway.strict` (`gateway/media_policy.py`, `media_delivery_strict`): never the environment,
never the profile's `.env`. Setup writes `gateway.strict: true` through `hermes config set`; doctor reads as Hermes does."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from emporia import hermes_settings
from emporia.cli import doctor_hardening, update, wake
from emporia.cli.common import Report

HERMES = Path("/opt/hermes")
ENV = "HERMES_MEDIA_DELIVERY_STRICT"


def test_the_switch_is_a_plain_setting_doctor_can_read_and_the_agent_may_not_write():
    assert ENV in hermes_settings.PLAIN_SETTINGS
    assert ENV in hermes_settings.READABLE_EXTRA
    from tests.helpers.plugin import load_plugin_module
    assert ENV in load_plugin_module("key_guard_names").HERMES_SWITCHES


def test_the_gateway_media_keys_are_the_persons_config_keys():
    from tests.helpers.plugin import load_plugin_module
    owner = {row["key"]: row["who"] for row in load_plugin_module("guard_facts").CONFIG_KEYS}
    for key in ("gateway.strict", "gateway.media_delivery_allow_dirs", "gateway.trust_recent_files", "gateway.trust_recent_files_seconds"):
        assert owner.get(key) == "person", key


def test_on_for_a_profile_the_shared_gateway_serves_means_the_configs_gateway_strict_only():
    on = wake.media_strict_on
    assert on({}, {"gateway": {"strict": True}}, multiplexed=True) and on({}, {"gateway": {"strict": "true"}}, multiplexed=True)
    assert not on({ENV: "1"}, {}, multiplexed=True), "the variable counts for nothing there: Hermes reads no environment"
    assert not on({ENV: "1"}, {"gateway": {"strict": False}}, multiplexed=True)
    assert not on({}, {}, multiplexed=True) and not on({}, None, multiplexed=True)
    assert on({}, {"gateway": {"strict": "enabled"}}, multiplexed=True), "a value Hermes cannot read is on (its fail-safe)"


def test_on_for_a_profile_with_its_own_gateway_is_the_variable_then_the_config_and_the_variable_wins():
    on = wake.media_strict_on
    assert on({ENV: "1"}) and on({ENV: "true"}) and on({}, {"gateway": {"strict": True}})
    assert not on({}) and not on({}, {}) and not on({ENV: "0"}, {"gateway": {"strict": True}})


# -- setup, through a fake `hermes` ---------------------------------------------------------------------------------------
class Inst:
    """The installer calls setup makes, over a profile folder: the yaml it holds, its `.env` variable, whether the root serves it."""
    def __init__(self, env=None, multiplexed=True):
        self.env, self.multi = env or {}, multiplexed

    def load_yaml(self, path):
        return yaml.safe_load(Path(path).read_text()) or {}

    def harvest_env(self, profile):
        return self.env

    def is_multiplexed(self, profile):
        return self.multi


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A `hermes` that records its arguments and, for `config set gateway.strict V`, writes `gateway: strict: V` into the
    config.yaml of the home it was given (what Hermes's own command does). Returns (profile folder, the log's lines)."""
    log = tmp_path / "argv.log"
    script = tmp_path / "hermes"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, yaml\n"
        f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "a = sys.argv[1:]\n"
        "if a[2:4] == ['config', 'set'] and a[-2] == 'gateway.strict':\n"
        "    p = os.path.join(os.environ['HERMES_HOME'], 'config.yaml')\n"
        "    c = yaml.safe_load(open(p).read()) if os.path.exists(p) else {}\n"
        "    c = c or {}\n"
        "    c.setdefault('gateway', {})['strict'] = a[-1] == 'true'\n"
        "    open(p, 'w').write(yaml.safe_dump(c))\n")
    script.chmod(0o755)
    monkeypatch.setenv("EMPORIA_HERMES_BIN", str(script))
    profile = tmp_path / "profiles" / "alpha"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text("display: {}\n")
    envs = []
    monkeypatch.setattr(wake, "merge_env_file", lambda path, updates: envs.append(dict(updates)) or list(updates))
    return profile, (lambda: log.read_text().splitlines() if log.exists() else []), envs


def _gateway(profile):
    return (yaml.safe_load((profile / "config.yaml").read_text()) or {}).get("gateway", {})


def test_setup_sets_gateway_strict_through_hermes_for_a_served_profile_and_writes_no_env(fake, monkeypatch):
    profile, argv, envs = fake
    monkeypatch.setattr(wake, "installer", lambda: Inst())
    wake._setup_media_delivery(profile)
    assert argv() == ["-p alpha config set -- gateway.strict true"]
    assert _gateway(profile) == {"strict": True} and envs == []


def test_setup_repairs_a_profile_an_earlier_setup_left_with_only_the_variable(fake, monkeypatch):
    profile, argv, envs = fake
    monkeypatch.setattr(wake, "installer", lambda: Inst({ENV: "1"}))
    wake._setup_media_delivery(profile)
    assert _gateway(profile) == {"strict": True} and len(argv()) == 1


def test_a_profile_with_its_own_gateway_gets_the_config_value_and_the_variable(fake, monkeypatch):
    profile, argv, envs = fake
    monkeypatch.setattr(wake, "installer", lambda: Inst(multiplexed=False))
    wake._setup_media_delivery(profile)
    assert _gateway(profile) == {"strict": True} and envs == [{ENV: "1"}]


def test_setup_keeps_a_value_the_profile_names_and_never_asks_hermes_again(fake, monkeypatch):
    profile, argv, envs = fake
    monkeypatch.setattr(wake, "installer", lambda: Inst({ENV: "0"}))
    wake._setup_media_delivery(profile)                         # the person's variable says off
    (profile / "config.yaml").write_text("gateway:\n  strict: false\n")
    monkeypatch.setattr(wake, "installer", lambda: Inst())
    wake._setup_media_delivery(profile)                         # the person's gateway.strict says off
    (profile / "config.yaml").write_text("gateway:\n  strict: true\n")
    wake._setup_media_delivery(profile)
    assert argv() == [] and envs == []
    monkeypatch.setattr(wake, "installer", lambda: Inst({ENV: "1"}, multiplexed=False))
    (profile / "config.yaml").write_text("display: {}\n")
    wake._setup_media_delivery(profile)                         # a profile with its own gateway and the variable on: kept
    assert argv() == []


def test_setup_without_hermes_says_the_one_command_and_goes_on(fake, monkeypatch, capsys):
    profile, argv, envs = fake
    monkeypatch.setenv("EMPORIA_HERMES_BIN", "/nonexistent/hermes")
    monkeypatch.setattr(wake, "installer", lambda: Inst())
    wake._setup_media_delivery(profile)
    out = capsys.readouterr().out
    assert "hermes -p alpha config set gateway.strict true" in out and envs == [] and _gateway(profile) == {}


def test_emporia_update_repairs_each_agent_profile_through_the_same_helper(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(update, "installer", lambda: type("I", (), {"from_catalog": lambda s: False, "print_restart_instructions": lambda s, x: None})())
    monkeypatch.setattr(update, "_run", lambda *a, **k: True)
    monkeypatch.setattr(update, "profiles_root", lambda: tmp_path)
    monkeypatch.setattr(update, "_agents_of_this_runtime", lambda root: ([tmp_path / "alpha", tmp_path / "beta"], []))
    monkeypatch.setattr(update, "cmd_agent_refresh", lambda *a, **k: None)
    monkeypatch.setattr(update, "_relay_files", lambda: (tmp_path / "no.pid", None))
    monkeypatch.setattr(update, "health", lambda: False)
    monkeypatch.setattr(wake, "_setup_media_delivery", lambda folder: seen.append(folder.name))
    assert update.cmd_update(type("A", (), {"no_pull": True})()) == 0
    assert seen == ["alpha", "beta"]


# -- doctor ------------------------------------------------------------------------------------------------------------------
class _Rep:
    def __init__(self):
        self.lines = []

    def ok(self, msg, fix=""): self.lines.append(("ok", msg, fix))
    def warn(self, msg, fix=""): self.lines.append(("warn", msg, fix))
    def fail(self, msg, fix=""): self.lines.append(("fail", msg, fix))
    def note(self, msg, fix=""): self.lines.append(("note", msg, fix))


def test_doctor_fails_when_it_is_off_with_the_one_command_and_is_ok_when_on():
    rep = _Rep()
    doctor_hardening.doctor_media_delivery(rep, {}, {}, "alpha", True)
    (level, msg, fix), = rep.lines
    assert level == "fail" and "gateway.strict is off" in msg and "hermes -p alpha config set gateway.strict true" in fix
    for cfg, dotenv, multi in (({"gateway": {"strict": True}}, {}, True), ({}, {ENV: "1"}, False), ({"gateway": {"strict": True}}, {}, False)):
        rep = _Rep()
        doctor_hardening.doctor_media_delivery(rep, cfg, dotenv, "alpha", multi)
        assert [x[0] for x in rep.lines] == ["ok"], (cfg, dotenv, multi)


def test_doctor_reads_a_served_profiles_variable_as_hermes_does_for_nothing():
    rep = _Rep()
    doctor_hardening.doctor_media_delivery(rep, {}, {ENV: "1"}, "alpha", True)
    (level, msg, _), = rep.lines
    assert level == "fail" and "not read for a profile the shared gateway serves" in msg
    out = Report()
    doctor_hardening.doctor_media_delivery(out, {}, {}, "alpha", True)
    assert out.failed


# -- as Hermes reads it ------------------------------------------------------------------------------------------------------
_PROBE = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "import hermes_constants\n"
    "hermes_constants.set_hermes_home_override(sys.argv[1])\n"
    "from gateway import media_policy\n"
    "print(json.dumps(media_policy.media_delivery_strict()))\n")


@pytest.mark.parametrize("config,variable", [("gateway:\n  strict: true\n", "0"), ("gateway:\n  strict: false\n", "1"), ("display: {}\n", "1"),
                                               ("gateway:\n  strict: enabled\n", ""), ("display: {}\n", "")])
def test_hermes_answers_what_media_strict_on_answers_for_a_served_profile(tmp_path, config, variable):
    python = HERMES / ".venv" / "bin" / "python"
    if not (HERMES / "gateway" / "media_policy.py").is_file() or not python.exists():
        pytest.skip("Hermes is not installed here")
    home = tmp_path / "profiles" / "p"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(config)
    env = {**os.environ, "HERMES_HOME": str(tmp_path), "PYTHONPATH": str(HERMES)}
    env.pop(ENV, None)
    if variable:
        env[ENV] = variable
    out = subprocess.run([str(python), "-c", _PROBE, str(home)], cwd=str(HERMES), capture_output=True, text=True, timeout=120, env=env)
    assert out.returncode == 0, out.stderr[-1500:]
    hermes = json.loads(out.stdout.strip().splitlines()[-1])
    ours = wake.media_strict_on({ENV: variable} if variable else {}, yaml.safe_load(config), multiplexed=True)
    assert ours is hermes
