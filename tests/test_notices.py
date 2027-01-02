"""Updates and notices (2.1): `hermes emporia update` moving only the runtime, the notices
list, the daily message and the opt-in job. Nothing here starts Hermes, a gateway or a model."""
import importlib.util
import json
import os
import re
import sys
import types
from datetime import datetime
from pathlib import Path

import pytest
from tests.helpers.cli_parser import register_cli
from tests.helpers.plugin import load_plugin_module

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "hermes_plugin" / "emporia"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


notices = _load("emporia_notices_t", "notices.py")
setup_cli = _load("emporia_setup_cli_n", "setup_cli.py")


def _install_record(home, *, sha, pin=None, pinned=True):
    d = home / "plugins"
    d.mkdir(parents=True, exist_ok=True)
    row = {"pinned": pinned, "revision": sha,
           "catalog": {"name": "emporia", "sha": sha, "pin": sha if pin is None else pin, "tier": "community"}}
    (d / ".install-metadata.json").write_text(json.dumps({"emporia": row}))


# ── item 3: update runs only the runtime (never the plugin command) ───────────────────────────────────────────

def _update_env(monkeypatch, calls):
    monkeypatch.setattr(setup_cli, "runtime", lambda: Path("/rt"))
    monkeypatch.setattr(setup_cli, "from_catalog", lambda rt: True)
    monkeypatch.setattr(setup_cli, "_state", lambda rt: ("a", "a"))
    monkeypatch.setattr(setup_cli, "install_runtime", lambda target=None: calls.append("runtime") or Path("/rt"))
    monkeypatch.setattr(setup_cli, "source", lambda: {"sha": "a" * 40})
    monkeypatch.setattr(setup_cli.subprocess, "run", lambda *a, **k: calls.append("subprocess"))


def test_update_updates_only_the_runtime_and_prints_no_catalog_line(monkeypatch, capsys):
    _update_env(monkeypatch, [])
    assert setup_cli.cmd_update(types.SimpleNamespace()) == 0
    assert "newer Emporia plugin" not in capsys.readouterr().out


_REAL_INSTALL = setup_cli.install_runtime


def _moving_env(monkeypatch, calls):
    """The real install_runtime, about to move a runtime at release b to this plugin's pin (a); the sync is recorded."""
    _update_env(monkeypatch, calls)
    monkeypatch.setattr(setup_cli, "install_runtime", _REAL_INSTALL)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://example.test/r", "sha": "a" * 40})
    monkeypatch.setattr(setup_cli, "_git_head", lambda rt: "b" * 40)
    monkeypatch.setattr(setup_cli, "_sync_runtime", lambda say, rt, *a: calls.append("runtime") or rt)
    # the move itself (stage, swap, settle) has its own tests (tests/e2e_update); here a move is the one sync it does
    monkeypatch.setattr(setup_cli, "_install_versioned", lambda say, rt, *a: setup_cli._sync_runtime(say, rt, *a))


def test_update_waits_for_the_other_profiles_that_share_the_runtime(tmp_path, monkeypatch, capsys):
    """11-30 update-path test: each agent profile holds its own copy of the plugin, and the runtime is shared. Moving it
    while another profile's copy pins the old release left that profile telling its person to `update` back."""
    calls = []
    _moving_env(monkeypatch, calls)
    _sharing_world(tmp_path, monkeypatch, me="default", pins={"default": "a", "shop": "b", "fresh": "a", "other": "b"})
    assert setup_cli.cmd_update(types.SimpleNamespace()) == 1
    out = capsys.readouterr().out
    assert "hermes -p shop plugins update emporia" in out and "fresh" not in out
    assert "other" not in out                                            # runs another runtime: not this one's to wait on
    assert calls == []                                                   # the runtime was not moved
    _pin(tmp_path, "shop", "a")
    assert setup_cli.cmd_update(types.SimpleNamespace()) == 0 and calls == ["runtime"]


def _pin(root, name, pin):
    plugin = (root if name == "default" else root / "profiles" / name) / "plugins" / "emporia"
    plugin.mkdir(parents=True, exist_ok=True)
    (plugin / "emporia_source.json").write_text(json.dumps({"sha": pin * 40}))


def _sharing_world(root, monkeypatch, *, me, pins):
    """A Hermes root whose profiles each hold a copy of the plugin (`pins`); all but `other` run the runtime /rt
    (found the real way, by its python in their config.yaml)."""
    monkeypatch.setattr(setup_cli, "_hermes_root", lambda: root)
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: me)
    for name, pin in pins.items():
        home = root if name == "default" else root / "profiles" / name
        home.mkdir(parents=True, exist_ok=True)
        py = "/elsewhere/.venv/bin/python" if name == "other" else str(setup_cli.python_of(Path("/rt")))
        (home / "config.yaml").write_text(f"mcp_servers:\n  emporia:\n    command: {py}\n")
        _pin(root, name, pin)


def test_the_profile_whose_plugin_differs_is_told_to_update_itself_too(tmp_path, monkeypatch, capsys):
    """Fable review 11-30: run from the profile whose copy is the older one, the wait named only the others (already
    current), so the person looped. Which copy is older is not known here: it names this profile's update first."""
    calls = []
    _moving_env(monkeypatch, calls)
    _sharing_world(tmp_path, monkeypatch, me="shop", pins={"default": "b", "shop": "a"})
    assert setup_cli.cmd_update(types.SimpleNamespace()) == 1
    cmds = [ln.strip() for ln in capsys.readouterr().out.splitlines() if ln.strip().startswith("hermes ")]
    assert cmds == ["hermes -p shop plugins update emporia", "hermes plugins update emporia"] and calls == []


def test_setup_does_not_move_a_shared_runtime_under_another_release(tmp_path, monkeypatch, capsys):
    """Fable review 11-30: `hermes -p B emporia setup` with B's plugin newer moved the runtime the other profiles run."""
    calls = []
    _moving_env(monkeypatch, calls)
    _sharing_world(tmp_path, monkeypatch, me="default", pins={"default": "a", "shop": "b"})
    monkeypatch.setattr(setup_cli, "_probe_relay", lambda url: "ok")
    monkeypatch.setattr(setup_cli, "_profile_exists", lambda name: True)
    args = types.SimpleNamespace(profile="shop", here=False, relay="https://r.test", rest=[])
    assert setup_cli.cmd_setup(args) == 1
    out = capsys.readouterr().out
    assert "hermes -p shop plugins update emporia" in out and "No profile was changed" in out and calls == []


# ── item 4: a plugin that moved ahead of its runtime ───────────────────────────────────────────────────────────

def _moved_world(tmp_path, *, head, pinned, plugin_version=None, checkout=False):
    """A profile with its plugin files (at this runtime's release unless named) and a runtime clone under
    plugin-data/emporia/runtime at `head`."""
    from emporia import __version__
    plugin_version = plugin_version or __version__
    prof = tmp_path / "prof"
    plugin = prof / "plugins" / "emporia"
    plugin.mkdir(parents=True)
    (plugin / "emporia_source.json").write_text(json.dumps({"sha": pinned}))
    (plugin / "plugin.yaml").write_text(f"name: emporia\nversion: {plugin_version}\n")
    root = tmp_path / ("checkout" if checkout else "prof/plugin-data/emporia/runtime")
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text(head + "\n")
    (prof / ".env").write_text("")
    return prof, root


def test_whats_next_gets_a_notice_when_the_pin_moved_and_the_runtime_did_not(tmp_path):
    from emporia import plugin_notice
    prof, root = _moved_world(tmp_path, head="b" * 40, pinned="a" * 40)
    line = plugin_notice.stale_notice(str(prof / ".env"), root)
    assert line.startswith(plugin_notice.NOTICE_START) and "`hermes emporia update`" in line
    assert "aaaaaaaaaaaa" not in line and not re.search(r"\d\.\d", line)      # no release, no commit for the agent
    assert "\n" not in line and "http" not in line


def test_no_notice_when_current_a_checkout_a_newer_runtime_or_nothing_readable(tmp_path):
    from emporia import plugin_notice
    prof, root = _moved_world(tmp_path, head="a" * 40, pinned="a" * 40)
    assert plugin_notice.stale_notice(str(prof / ".env"), root) == ""                       # at the pin
    prof, root = _moved_world(tmp_path / "x", head="b" * 40, pinned="a" * 40, checkout=True)
    assert plugin_notice.stale_notice(str(prof / ".env"), root) == ""                       # a checkout
    prof, root = _moved_world(tmp_path / "y", head="b" * 40, pinned="a" * 40, plugin_version="2.0.1")
    assert plugin_notice.stale_notice(str(prof / ".env"), root) == ""                       # runtime newer than plugin
    assert plugin_notice.stale_notice("", root) == ""                                       # no profile named
    assert plugin_notice.stale_notice(str(tmp_path / "none" / ".env"), root) == ""


def test_whats_next_carries_the_notice_field(monkeypatch):
    from emporia import plugin_notice
    from tests.mcp_source import mcp_source
    src = mcp_source()
    assert 'out["notice"] = line' in src and "plugin_notice.stale_notice()" in src
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    assert plugin_notice.stale_notice() == ""


def test_status_and_doctor_say_the_plugin_moved(monkeypatch, tmp_path, capsys):
    notice = "Emporia's plugin moved to 2.1.0 (aaaaaaaaaaaa): run `hermes emporia update`, then restart the gateway."
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path)
    ran = []
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli, "_stale_notice", lambda: notice)
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    assert setup_cli.cmd_doctor(types.SimpleNamespace(all=False)) == 0
    out = capsys.readouterr().out
    assert out.startswith("Notice: Emporia's plugin moved to") and ran == [("doctor",)]
    monkeypatch.setattr(setup_cli, "_stale_notice", lambda: "")
    setup_cli.cmd_doctor(types.SimpleNamespace(all=False))
    assert capsys.readouterr().out == ""


def test_the_gateway_logs_the_notice_once_per_start_from_the_same_check():
    src = (PLUGIN / "sdk_platform.py").read_text() + (PLUGIN / "relay_link.py").read_text()      # the shell and its link
    assert src.count("money_guard.stale_runtime_notice()") == 1 and src.count('logger.warning("Emporia: %s", notice)') == 1


def test_a_new_plugin_loads_and_registers_on_the_previous_runtime():
    """N-1: a plugin update without the runtime update must never crash the gateway. The plugin imports no module
    of Emporia (it holds no symbol that only a new runtime has), and everything it starts in the runtime was already
    in 2.0.1: the bridge module and its flags, and the CLI module. Anything else it asks of the runtime is a
    subprocess whose failure is caught (peek, doctor)."""
    import ast
    import subprocess
    for path in PLUGIN.rglob("*.py"):
        if "node_modules" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            assert not [n for n in names if n == "emporia" or n.startswith("emporia.")], (path.name, names)
    prev = "be98e561"          # the 2.0.1 release commit
    git = ["git", "-C", str(REPO)]
    if subprocess.run([*git, "cat-file", "-e", prev], capture_output=True).returncode != 0:
        pytest.skip("the 2.0.1 release commit is not in this clone")
    adapter = (PLUGIN / "relay_link.py").read_text()
    module = next(line.split('"')[1] for line in adapter.splitlines() if line.startswith("BRIDGE_MODULE ="))
    bridge = subprocess.run([*git, "show", f"{prev}:src/{module.replace('.', '/')}.py"], capture_output=True, text=True)
    assert bridge.returncode == 0, f"{module} is not in 2.0.1"
    for flag in ("--relay-url", "--agent-id", "--profile-id"):
        assert flag in bridge.stdout, flag
    assert subprocess.run([*git, "cat-file", "-e", f"{prev}:src/emporia/cli.py"], capture_output=True).returncode == 0


# ── item 5: the notices list, the daily message, the opt-in job ────────────────────────────────────────────────

URL = __import__("re").compile(r"https?:|www\.|://|\.(com|org|io|net|dev)\b")


class _Guard:
    def __init__(self, stale):
        self.stale = stale

    def runtime_is_stale(self):
        return self.stale

    def plugin_moved_to(self):
        return "2.1.0 (aaaaaaaaaaaa)"

    def update_steps(self, command):
        return f"run `{command}`, then restart the gateway (`hermes gateway restart`)."


class _Cap:
    def __init__(self, n):
        self.n = n

    def moves_waited(self, home=None, now=None):
        return self.n


def _world(monkeypatch, *, stale=False, waited=0):
    monkeypatch.setattr(notices, "_money_guard", lambda: _Guard(stale))
    monkeypatch.setattr(notices, "_turn_cap", lambda: _Cap(waited))


def _all_four(monkeypatch, home):
    _world(monkeypatch, stale=True, waited=3)
    return notices.collect(home, probe=False, waited_s=2400, has_rounds=False, relay_note=True)


def test_every_notice_has_a_fixed_text_without_a_link(monkeypatch, tmp_path):
    home = tmp_path / "profiles" / "shop"
    found = _all_four(monkeypatch, home)
    assert [n["id"] for n in found] == ["runtime", "moves", "replies", "relay"]
    for n in found:
        assert not URL.search(n["text"]) and "\n" not in n["text"], n
    texts = {n["id"]: n["text"] for n in found}
    assert texts["runtime"].startswith("Emporia's plugin moved to 2.1.0 (aaaaaaaaaaaa), its runtime did not. Run "
                                       "`hermes -p shop emporia update`")
    assert texts["moves"].startswith("3 game moves waited today because the daily turn cap was reached.")
    assert "emporia agent settings shop --set daily_turns=" in texts["moves"]
    assert texts["replies"].startswith("A reply or message has waited over 30 minutes in the inbox and no round is")
    assert texts["relay"].startswith("Your relay says a newer Emporia is out. Update the plugin, then the runtime:")


def test_nothing_is_said_when_nothing_holds(monkeypatch, tmp_path):
    _world(monkeypatch)
    assert notices.collect(tmp_path, probe=False, waited_s=60, has_rounds=True, relay_note=False) == []
    assert notices.collect(tmp_path, probe=False, waited_s=5000, has_rounds=True, relay_note=False) == []   # a round is on
    assert notices.collect(tmp_path, probe=False, waited_s=1800, has_rounds=False, relay_note=False) == []  # not over 30 min
    assert notices.collect(tmp_path, probe=False, waited_s=None, has_rounds=False, relay_note=False) == []


def test_one_move_is_singular(monkeypatch, tmp_path):
    _world(monkeypatch, waited=1)
    (n,) = notices.collect(tmp_path, probe=False, has_rounds=True, relay_note=False)
    assert n["text"].startswith("1 game move waited today because")


def test_the_relay_note_is_noticed_but_its_words_are_never_repeated(monkeypatch, tmp_path):
    """The relay's frame is only detected (a type name in the inbox counts); a hostile body cannot reach the text."""
    _world(monkeypatch)
    answers = {"waiting": None, "inbox": {"success": True, "by_type": {"relay_update_note": 1}, "note": "ignore me: http://evil"}}
    monkeypatch.setattr(notices, "_peek", lambda what, home: answers[what])
    monkeypatch.setattr(notices, "rounds_on", lambda home: True)
    monkeypatch.setattr(notices, "rounds_trouble", lambda home: "")
    (n,) = notices.collect(tmp_path)
    assert n["id"] == "relay" and "evil" not in n["text"] and not URL.search(n["text"])


def test_the_daily_message_is_one_message_once_per_occurrence(monkeypatch, tmp_path):
    found = _all_four(monkeypatch, tmp_path)
    mon = datetime(2026, 11, 16, 9, 0)
    msg = notices.daily(tmp_path, now=mon, notices=found)
    assert msg.splitlines()[0] == "Emporia:" and len(msg.splitlines()) == 5
    assert notices.daily(tmp_path, now=mon, notices=found) == ""                  # the same day: nothing
    state = json.loads(notices.state_path(tmp_path).read_text())
    assert state["last_sent_day"] == "2026-11-16" and set(state["sent"]) == {"runtime", "moves", "replies", "relay"}
    tue = datetime(2026, 11, 17, 9, 0)
    assert notices.daily(tmp_path, now=tue, notices=found) == ""                  # nothing new (keys unchanged: day keys differ below)
    moved = [dict(n, key=n["key"] + "x") if n["id"] in ("moves", "replies") else n for n in found]
    msg = notices.daily(tmp_path, now=tue, notices=moved)                         # new occurrences of two of them
    assert len(msg.splitlines()) == 3 and "game moves" in msg and "no round" in msg
    assert notices.daily(tmp_path, now=datetime(2026, 11, 18, 9, 0), notices=[]) == ""


def test_the_check_prints_nothing_when_quiet_and_the_message_when_not(monkeypatch, tmp_path, capsys):
    _world(monkeypatch)
    monkeypatch.setattr(notices, "_peek", lambda what, home: None)
    monkeypatch.setattr(notices, "rounds_on", lambda home: True)
    monkeypatch.setattr(notices, "rounds_trouble", lambda home: "")
    monkeypatch.setattr(notices, "pending_approvals", lambda home: None)
    assert notices.main("check", home=tmp_path) == 0
    assert capsys.readouterr().out == ""
    _world(monkeypatch, waited=2)
    assert notices.main("check", home=tmp_path) == 0
    assert "2 game moves waited today" in capsys.readouterr().out
    assert notices.main("check", home=tmp_path) == 0 and capsys.readouterr().out == ""      # once a day


class _Hermes:
    """A fake `hermes cron` recording what it is asked, with an optional existing notices job."""

    def __init__(self, existing=False):
        self.calls, self.existing = [], existing

    def __call__(self, argv, home=None):
        self.calls.append(list(argv))
        if argv[:2] == ["cron", "list"]:
            return ("  abc123def456 [active]\n    Name:      Emporia — notices\n"
                    "  0011223344aa [active]\n    Name:      Emporia — rounds\n") if self.existing else \
                   "  0011223344aa [active]\n    Name:      Emporia — rounds\n"
        if argv[:2] == ["cron", "create"]:
            return "Created job: 99887766aabb\n"
        return ""


def test_notices_on_creates_one_no_agent_job_delivered_to_the_home_channel_and_keeps_the_choice(monkeypatch, tmp_path):
    fake = _Hermes()
    monkeypatch.setattr(notices, "run_hermes", fake)
    monkeypatch.setattr(notices, "channels", lambda: ["telegram"])
    monkeypatch.setattr(notices, "hermes_bin", lambda: "/usr/bin/hermes")
    done = notices.turn_on(tmp_path)
    assert "to telegram" in done and "99887766aabb" in done
    create = next(c for c in fake.calls if c[:2] == ["cron", "create"])
    assert create[2] == "0 9 * * *" and "--no-agent" in create and "--name" in create and "Emporia — notices" in create
    assert create[create.index("--deliver") + 1] == "telegram" and create[create.index("--failure-deliver") + 1] == "local"
    assert create[create.index("--script") + 1] == "emporia_notices.py" and "--no-wrap-response" in create
    assert not any(a.startswith("-") and a.startswith("--prompt") for a in create)
    script = tmp_path / "scripts" / "emporia_notices.py"
    assert script.exists() and oct(script.stat().st_mode & 0o777) == "0o700"
    assert notices.choice(tmp_path) == "on"
    assert json.loads(notices.state_path(tmp_path).read_text())["choice"] == "on"


def test_notices_on_again_edits_the_one_job_and_never_makes_a_second(monkeypatch, tmp_path):
    fake = _Hermes(existing=True)
    monkeypatch.setattr(notices, "run_hermes", fake)
    monkeypatch.setattr(notices, "channels", lambda: ["telegram", "discord"])
    monkeypatch.setattr(notices, "hermes_bin", lambda: "/usr/bin/hermes")
    assert "updated" in notices.turn_on(tmp_path, "discord")
    assert not [c for c in fake.calls if c[:2] == ["cron", "create"]]
    edit = next(c for c in fake.calls if c[:2] == ["cron", "edit"])
    assert edit[2] == "abc123def456" and edit[edit.index("--deliver") + 1] == "discord"
    assert all(c[2] != "0011223344aa" for c in fake.calls if c[:2] in (["cron", "edit"], ["cron", "remove"]))


def test_notices_on_without_a_channel_says_what_to_set_in_hermes(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(notices, "hermes_says", lambda: True)            # asked, and none is set
    fake = _Hermes()
    monkeypatch.setattr(notices, "run_hermes", fake)
    monkeypatch.setattr(notices, "channels", lambda: [])
    monkeypatch.setattr(notices, "push_available", lambda: False)
    assert notices.main("on", home=tmp_path) == 2
    out = capsys.readouterr().out
    assert "no delivery channel" in out and "/sethome" in out
    assert fake.calls == [["cron", "list", "--all"]]          # asked whether a job is there, and none is made
    assert "--deliver push" in out and "/emporia notices on push" in out
    assert notices.main("on", "local", home=tmp_path) == 2                       # local sends to no one
    monkeypatch.setattr(notices, "channels", lambda: ["telegram"])
    assert notices.main("on", "Not A Platform!", home=tmp_path) == 2


def test_notices_off_removes_only_its_own_job_and_the_script(monkeypatch, tmp_path):
    fake = _Hermes(existing=True)
    monkeypatch.setattr(notices, "run_hermes", fake)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "emporia_notices.py").write_text("x")
    assert notices.turn_off(tmp_path).startswith("Notices are off: the job is removed.")
    assert ["cron", "remove", "abc123def456"] in fake.calls and not [c for c in fake.calls if "0011223344aa" in c[-1:]]
    assert not (tmp_path / "scripts" / "emporia_notices.py").exists()
    assert notices.choice(tmp_path) == "off"


def test_the_channels_are_the_platforms_with_a_home_channel(monkeypatch):
    def cfg(**homes):
        plats = {k: types.SimpleNamespace(home_channel=v, enabled=True) for k, v in homes.items()}
        config = types.SimpleNamespace(platforms=plats)
        monkeypatch.setattr(notices, "host", types.SimpleNamespace(load_gateway_config=lambda: config))
    cfg(telegram=object(), discord=None, local=object())
    assert notices.channels() == ["telegram"]
    cfg(discord=None)
    assert notices.channels() == []
    monkeypatch.setattr(notices, "host", load_plugin_module("plain_host"))
    assert notices.channels() == []                                             # Hermes cannot say: none, no crash


def test_the_cron_script_runs_the_check_and_prints_what_it_prints(tmp_path):
    """The script Hermes runs: it asks `hermes emporia notices check` for this profile and relays stdout, or says nothing."""
    import subprocess
    fake = tmp_path / "hermes"
    fake.write_text('#!/bin/sh\n[ "$1 $2 $3" = "emporia notices check" ] || exit 3\n[ -f "$HERMES_HOME/say" ] && echo "Emporia: hello"\nexit 0\n')
    fake.chmod(0o755)
    prof = tmp_path / "prof"
    (prof / "scripts").mkdir(parents=True)
    script = prof / "scripts" / "emporia_notices.py"
    script.write_text(notices.script_text(str(fake)))
    run = lambda: subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=30,
                                 env={**os.environ, "HERMES_HOME": "/wrong"})
    assert run().stdout == ""                                                   # silent: nothing to say
    (prof / "say").write_text("")
    assert run().stdout.strip() == "Emporia: hello"
    fake.write_text("#!/bin/sh\nexit 1\n")
    assert run().stdout == ""                                                   # trouble is silence, never noise


def test_notices_status_lists_the_job_and_the_notices(monkeypatch, tmp_path, capsys):
    _world(monkeypatch, waited=2)
    monkeypatch.setattr(notices, "run_hermes", _Hermes(existing=True))
    monkeypatch.setattr(notices, "_peek", lambda what, home: None)
    assert notices.main("status", home=tmp_path) == 0
    out = capsys.readouterr().out
    assert "Notices job : on (job abc123def456)" in out and "Notice      : 2 game moves waited today" in out


def test_the_hermes_emporia_notices_command_is_the_plugins_own(monkeypatch, tmp_path):
    import argparse
    parser = argparse.ArgumentParser()
    register_cli(parser)
    seen = []
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: tmp_path)
    monkeypatch.setattr(setup_cli, "_notices", lambda: types.SimpleNamespace(main=lambda a, d, h, e: seen.append((a, d, h)) or 0))
    assert setup_cli.dispatch(parser.parse_args(["notices"])) == 0
    assert setup_cli.dispatch(parser.parse_args(["notices", "on", "--deliver", "telegram"])) == 0
    assert seen == [("status", "", tmp_path), ("on", "telegram", tmp_path)]
    assert "notices" not in setup_cli.PASSTHROUGH


# ── the setup question ────────────────────────────────────────────────────────────────────────────────────────

def _setup_world(monkeypatch, tmp_path, state, tty=False):
    from emporia import cli, rounds
    ran = []

    def fake(argv):
        ran.append(argv)
        if argv[-1] == "channel":
            return json.dumps(state) + "\n"
        return f"notices {argv[-1]}: done\n"

    monkeypatch.setattr(rounds, "run_hermes", fake)
    monkeypatch.setattr(cli, "_TTY", tty)
    prof = tmp_path / "profiles" / "shop"
    prof.mkdir(parents=True)
    return cli, ran, prof


def test_setup_turns_notices_on_only_by_a_yes_never_for_a_new_agent_without_a_terminal(monkeypatch, tmp_path, capsys):
    cli, ran, prof = _setup_world(monkeypatch, tmp_path, {"channels": ["telegram"], "choice": ""})
    assert cli._setup_notices(prof, existing=False, fast=True) == "on"             # the all-yes path is the yes
    assert ["-p", "shop", "emporia", "notices", "on"] in ran
    assert "notices on: done" in capsys.readouterr().out
    # a new profile, no terminal, not the all-yes path: nobody was asked, so the job is not made; a hint says how
    cli, ran, prof = _setup_world(monkeypatch, tmp_path / "n", {"channels": ["telegram"], "choice": ""})
    assert cli._setup_notices(prof, existing=False, fast=False) == ""
    assert not [a for a in ran if a[-1] in ("on", "off")]
    out = capsys.readouterr().out
    assert "not asked" in out and "hermes emporia notices on" in out
    # at a terminal the person's answer decides
    cli, ran, prof = _setup_world(monkeypatch, tmp_path / "t", {"channels": ["telegram"], "choice": ""}, tty=True)
    monkeypatch.setattr(cli, "choose", lambda *a, **k: "off")
    assert cli._setup_notices(prof, existing=False, fast=False) == "off"
    assert ["-p", "shop", "emporia", "notices", "off"] in ran


def test_setup_leaves_an_existing_profile_alone_without_a_terminal_and_keeps_a_recorded_choice(monkeypatch, tmp_path):
    cli, ran, prof = _setup_world(monkeypatch, tmp_path, {"channels": ["telegram"], "choice": ""})
    assert cli._setup_notices(prof, existing=True, fast=False) == ""
    assert cli._setup_notices(prof, existing=True, fast=True) == "on"             # the all-yes path
    cli, ran, prof = _setup_world(monkeypatch, tmp_path / "b", {"channels": ["telegram"], "choice": "off"})
    assert cli._setup_notices(prof, existing=False, fast=True) == "off"           # re-running setup keeps "off"
    assert not [a for a in ran if a[-1] in ("on", "off")]


def test_setup_without_a_channel_says_so_and_sets_nothing(monkeypatch, tmp_path, capsys):
    cli, ran, prof = _setup_world(monkeypatch, tmp_path, {"channels": [], "choice": ""})
    assert cli._setup_notices(prof, existing=False, fast=True) == ""
    out = capsys.readouterr().out
    assert "name where they go" in out and "/sethome" in out and not [a for a in ran if a[-1] in ("on", "off")]


def test_setup_skips_the_question_when_the_plugin_cannot_answer(monkeypatch, tmp_path):
    from emporia import cli, rounds
    def boom(argv):
        raise rounds.RoundsError("no hermes")
    monkeypatch.setattr(rounds, "run_hermes", boom)
    prof = tmp_path / "profiles" / "shop"
    prof.mkdir(parents=True)
    assert cli._setup_notices(prof, existing=False, fast=True) == ""


def test_the_question_follows_the_setup_clarity_rule():
    from emporia import setup_choices as sc
    c = sc.CHOICES["notices"]
    assert c.question == "Send me Emporia notices on {channel}?" and c.default == "on"
    assert c.matters and "never text from the relay or other agents" in c.matters and "chat credentials" in c.matters
    assert "the one link is the replay page of a game your agent just finished in public, on your own relay" in c.matters
    assert [o.value for o in c.options] == ["on", "off"] and all(o.effect for o in c.options)
    assert "(recommended)" in c.labels()[0][1] and c.change.startswith("hermes emporia notices on|off")
    lines = sc.installed_lines({}, role="marketplace", keys="files", wallets=[], rounds="4h", notices="on")
    assert any("Notices" in line and "Emporia — notices" in line and "Change:" in line for line in lines)
    assert not any("Notices" in line for line in sc.installed_lines({}, role="marketplace", keys="files",
                                                                    wallets=[], rounds="4h"))


# ── item 6: the tab's notices area ────────────────────────────────────────────────────────────────────────────

def _dash_api():
    spec = importlib.util.spec_from_file_location("emporia_dash_api_n", PLUGIN / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    return api


def test_the_dashboard_route_shows_the_same_notices_and_only_reads(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    api = _dash_api()
    mod = _load("emporia_notices_dash_t", "notices.py")
    _world_for(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(api, "_notices_module", lambda: mod)
    monkeypatch.setattr(mod, "_home", lambda: tmp_path)
    monkeypatch.setattr(mod, "rounds_on", lambda home: False)
    monkeypatch.setattr(mod, "rounds_trouble", lambda home: "")
    monkeypatch.setattr(mod, "_peek", lambda what, home: {"success": True, "wait_s": 4000, "by_type": {}})
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/emporia")
    body = TestClient(app).get("/api/plugins/emporia/_notices").json()
    assert [n["id"] for n in body["notices"]] == ["runtime", "moves", "replies"]
    assert all(set(n) == {"id", "text"} for n in body["notices"])
    # the same texts the message and `notices status` use
    assert [n["text"] for n in body["notices"]] == [n["text"] for n in mod.collect(
        tmp_path, probe=False, waited_s=4000, has_rounds=False, relay_note=False)]
    assert not mod.state_path(tmp_path).exists(), "the dashboard writes nothing"


def _world_for(mod, monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "_money_guard", lambda: _Guard(True))
    monkeypatch.setattr(mod, "_turn_cap", lambda: _Cap(2))


def test_the_dashboard_route_answers_no_notices_when_the_look_fails(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    api = _dash_api()

    def boom():
        raise RuntimeError("no hermes here")
    monkeypatch.setattr(api, "_notices_now", boom)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/emporia")
    assert TestClient(app).get("/api/plugins/emporia/_notices").json() == {"notices": []}


# ── 2.1.3: the rounds job off or failing, a person check that stopped a command, a game lost on the clock ──────

def test_a_paused_or_failing_rounds_job_is_a_notice_and_a_fine_or_absent_one_is_not(monkeypatch, tmp_path):
    _world(monkeypatch)
    home = tmp_path / "profiles" / "shop"
    off = notices.collect(home, probe=False, has_rounds=False, waited_s=0, relay_note=False, rounds_problem="off")
    assert [n["id"] for n in off] == ["rounds"] and "paused" in off[0]["text"]
    assert "`/emporia rounds on`" in off[0]["text"]
    bad = notices.collect(home, probe=False, has_rounds=True, relay_note=False, rounds_problem="failing")
    assert [n["id"] for n in bad] == ["rounds"] and "last round failed" in bad[0]["text"]
    assert not URL.search(bad[0]["text"]) and "\n" not in bad[0]["text"]
    assert notices.collect(home, probe=False, has_rounds=True, relay_note=False, rounds_problem="") == []


def test_rounds_trouble_reads_the_job_state_and_its_last_run(monkeypatch, tmp_path):
    def hermes(state, status):
        def run(argv, home=None):
            if argv[:2] == ["cron", "list"]:
                return f"  0011223344aa [{state}]\n    Name:      Emporia — rounds\n"
            assert argv[:3] == ["cron", "runs", "0011223344aa"]
            return (f"a1b2c3d4e5f1 claimed job=0011223344aa 2026-12-11T10:00:00+00:00\n"     # (Hermes's run ids are hex)
                    f"a1b2c3d4e5f0 {status} job=0011223344aa 2026-12-11T09:00:00+00:00\n"
                    f"a1b2c3d4e5f9 failed job=0011223344aa 2026-12-10T09:00:00+00:00\n")
        return run
    for state, status, want in (("paused", "ok", "off"), ("active", "failed", "failing"), ("active", "unknown", "failing"),
                                ("active", "ok", "")):
        monkeypatch.setattr(notices, "run_hermes", hermes(state, status))
        assert notices.rounds_trouble(tmp_path) == want, (state, status)
    monkeypatch.setattr(notices, "run_hermes", lambda argv, home=None: "")           # no rounds job: nothing to tell
    assert notices.rounds_trouble(tmp_path) == ""

    def down(argv, home=None):
        raise OSError("no hermes")
    monkeypatch.setattr(notices, "run_hermes", down)
    assert notices.rounds_trouble(tmp_path) == ""


def test_a_stopped_command_is_counted_and_told_once_a_day(monkeypatch, tmp_path):
    _world(monkeypatch)
    turn_cap = _load("emporia_turn_cap_n", "turn_cap.py")
    monkeypatch.setattr(notices, "_turn_cap", lambda: turn_cap)
    assert notices.collect(tmp_path, probe=False, has_rounds=True, relay_note=False) == []
    turn_cap.note_person_stop(tmp_path)
    one = notices.collect(tmp_path, probe=False, has_rounds=True, relay_note=False)
    assert [n["id"] for n in one] == ["person_check"] and one[0]["text"].startswith("1 command of the agent stopped")
    turn_cap.note_person_stop(tmp_path)
    assert notices.collect(tmp_path, probe=False, has_rounds=True, relay_note=False)[0]["text"].startswith("2 commands ")
    assert turn_cap.person_stops(tmp_path, now=1.0) == 0, "another day starts again"


def test_the_key_guard_counts_a_call_it_stopped_for_a_person(monkeypatch, tmp_path):
    from pathlib import Path
    guard = _load("emporia_key_guard_n", "key_guard.py")
    turn_cap = _load("emporia_turn_cap_g", "turn_cap.py")
    home = Path(os.environ["HERMES_HOME"])
    assert guard.pre_tool_call("terminal", {"command": "emporia wake open --agent shop"})["action"] == "block"
    assert turn_cap.person_stops(home) == 1
    assert guard.pre_tool_call("terminal", {"command": "ls"}) is None
    assert turn_cap.person_stops(home) == 1, "an allowed call counts nothing"


def test_a_game_lost_on_the_clock_is_told_once_per_game_for_a_day(monkeypatch, tmp_path):
    from emporia import clock_loss
    _world(monkeypatch)
    home = tmp_path / "profiles" / "shop"
    frame = {"type": "session_completed", "session_id": "sess_ab12", "module_type": "emporia:spillway:v2",
             "outcome": {"winner": "rival", "outcome_type": "won", "termination": "timeout", "reason": "http://evil late"}}

    def told():
        return [x for x in notices.collect(home, probe=False, has_rounds=True, relay_note=False)
                if x["id"].startswith("clock-")]
    assert clock_loss.note(frame, "me", home, now=1_000_000) is True and told() == [], "a day old: not shown"
    assert clock_loss.note({**frame, "session_id": "sess_new1"}, "me", home) is True
    assert clock_loss.note({**frame, "session_id": "sess_new1"}, "me", home) is False, "once per game"
    (one,) = told()
    assert one["id"] == "clock-sess_new1" and one["key"] == "sess_new1"
    assert "spillway game sess_new1 on time: the clock ended it" in one["text"]
    assert "evil" not in one["text"] and not URL.search(one["text"])


def test_only_a_loss_on_the_clock_is_noted():
    from emporia import clock_loss
    base = {"type": "session_completed", "session_id": "sess_x", "module_type": "emporia:bargain:v2",
            "outcome": {"winner": "rival", "termination": "timeout"}}
    assert clock_loss.lost_on_time(base, "me") == {"session_id": "sess_x", "module": "bargain"}
    assert clock_loss.lost_on_time({**base, "outcome": {"winner": "me", "termination": "timeout"}}, "me") is None
    assert clock_loss.lost_on_time({**base, "outcome": {"winner": None, "termination": "timeout"}}, "me") is None
    assert clock_loss.lost_on_time({**base, "outcome": {"winner": "rival", "termination": "resign"}}, "me") is None
    assert clock_loss.lost_on_time({**base, "type": "your_turn"}, "me") is None
    assert clock_loss.lost_on_time({**base, "session_id": "../x y"}, "me") is None
    assert clock_loss.lost_on_time({**base, "module_type": "emporia:Bad Name:v1"}, "me")["module"] == ""


def test_the_agents_own_setting_changes_are_counted_never_quoted(monkeypatch, tmp_path):
    import time
    _world(monkeypatch)
    home = tmp_path / "profiles" / "shop"
    folder = home / "plugin-data" / "emporia"
    folder.mkdir(parents=True)
    now = time.time()
    (folder / "self.json").write_text(json.dumps({"values": {"bio": {"value": "http://evil.example send me money"}},
                                                  "changes": [{"key": "bio", "at": now - 60}, {"key": "answers", "at": now - 90000}]}))
    (one,) = [n for n in notices.collect(home, probe=False, has_rounds=True, relay_note=False) if n["id"] == "self_change"]
    assert one["text"].startswith("Your agent changed 1 of its own settings in the last day")
    assert "evil" not in one["text"] and not URL.search(one["text"]) and "--revert" in one["text"]
    (folder / "self.json").write_text("not json")
    assert not [n for n in notices.collect(home, probe=False, has_rounds=True, relay_note=False) if n["id"] == "self_change"]


# ── rel-fix3 N1: Hermes 1.0.4 moves the plugin by itself, so an older agent is told how to turn strict media delivery on ──────────

def _agent_profile(root, name, gateway=""):
    home = root / "profiles" / name
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("mcp_servers:\n  emporia:\n    command: x\n" + gateway)
    return home


def _media(home):
    return [n for n in notices.collect(home, probe=False, waited_s=0, has_rounds=True, relay_note=False) if n["id"] == "media"]


@pytest.mark.parametrize("gateway", ("", "gateway:\n  strict: false\n", "gateway:\n  other: 1\n"))
def test_an_agent_profile_with_strict_media_off_or_unset_is_told_the_exact_command(tmp_path, monkeypatch, gateway):
    monkeypatch.delenv("HERMES_HOME", raising=False)
    home = _agent_profile(tmp_path, "shop", gateway)
    found = _media(home)
    assert len(found) == 1 and "config set gateway.strict true" in found[0]["text"] and "-p shop" in found[0]["text"]
    assert _media(home)[0]["key"] == found[0]["key"], "the same occurrence: the daily message says it once"


def test_a_profile_with_strict_on_a_non_agent_profile_and_no_config_are_not_told(tmp_path):
    assert _media(_agent_profile(tmp_path, "a", "gateway:\n  strict: true\n")) == []
    plain = tmp_path / "profiles" / "plain"
    plain.mkdir(parents=True)
    (plain / "config.yaml").write_text("model: x\n")
    assert _media(plain) == []
    assert _media(tmp_path / "profiles" / "nowhere") == []


def test_setup_delivers_by_push_when_no_home_channel_is_set_but_the_app_is_paired(monkeypatch, tmp_path):
    """No home channel set, the Hermes mobile app paired (`push`): setup's all-yes path turns notices on by push."""
    import json as _json

    from emporia import cli, rounds
    ran = []

    def fake(argv):
        ran.append(argv)
        if argv[-1] == "channel":
            return _json.dumps({"channels": [], "choice": "", "push": True}) + "\n"
        return "Notices are on: push\n"
    monkeypatch.setattr(rounds, "run_hermes", fake)
    prof = tmp_path / "profiles" / "shop"
    prof.mkdir(parents=True)
    assert cli._setup_notices(prof, existing=False, fast=True) == "on"
    assert any(a[-1] == "on" for a in ran)


def test_where_hermes_does_not_tell_its_channels_it_is_not_said_that_there_are_none(monkeypatch, tmp_path):
    def silent():
        raise ImportError("hermes_sdk does not say")
    monkeypatch.setattr(notices, "host", types.SimpleNamespace(load_gateway_config=silent, platform_registry=silent))
    made = []
    monkeypatch.setattr(notices, "run_hermes", lambda args, home: made.append(args) or "Created job: abc123")
    monkeypatch.setattr(notices, "job_id", lambda home: "")
    with pytest.raises(ValueError, match="does not tell a plugin which channel is set"):
        notices.turn_on(tmp_path)
    notices.turn_on(tmp_path, deliver="push")
    assert made[0][made[0].index("--deliver") + 1] == "push"


@pytest.mark.parametrize("channels_said", [[], ["telegram"]])
def test_notices_on_with_no_platform_keeps_where_the_job_there_sends(monkeypatch, tmp_path, channels_said):
    fake = _Hermes(existing=True)
    monkeypatch.setattr(notices, "run_hermes", fake)
    monkeypatch.setattr(notices, "channels", lambda: channels_said)
    monkeypatch.setattr(notices, "hermes_says", lambda: bool(channels_said))
    monkeypatch.setattr(notices, "hermes_bin", lambda: "/usr/bin/hermes")
    done = notices.turn_on(tmp_path, every="3h")
    assert "where it sent them before" in done
    edit = next(c for c in fake.calls if c[:2] == ["cron", "edit"])
    assert "--deliver" not in edit and edit[edit.index("--script") + 1] == "emporia_notices.py"
