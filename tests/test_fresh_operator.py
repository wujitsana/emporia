"""The fresh-operator test: what a new operator meets, end to end, in throwaway homes. No model, no network beyond
this machine, nothing of the person's own touched. Run it alone, in a process of its own:

    pytest -m smoke tests/test_fresh_operator.py

Homes: a temporary folder is HOME and HERMES_HOME (<tmp>/home/.hermes); the environment of every child is built from
nothing (no HERMES_SESSION_*, no host mark, nothing of the caller's EMPORIA_*). `hermes` is a fake first on PATH
(tests/fresh_operator_kit.py) that records each call; `EMPORIA_E2E=1` is the place for a run with the real one
(scripts/e2e.py). The relay is started the way `emporia quickstart` starts one: a free port, its own database, key
and log folders, stopped by its recorded PID. The plugin's `setup_cli.py` is loaded by path and run on a
pseudo-terminal with `EMPORIA_PLAIN_MENUS=1`; an answer is sent only when its prompt has appeared.

The cases follow the design (research/design-setup-ease-fable.md, slice 13). Cases that need a slice this branch
has not built are marked xfail with the slice named; they turn into passes when it lands.
"""
from __future__ import annotations

import re
import os
import socket
import sys
from pathlib import Path

import pytest

from emporia import quickstart

import fresh_operator_kit as kit

pytestmark = pytest.mark.smoke

REPO = kit.REPO
REAL_HERMES_HOME = os.environ.get("HERMES_HOME", "")          # read at import: the real one, never written
REAL_CONFIG = Path(os.path.expanduser("~/.config/emporia"))
LOCAL_PORT = 8088                                               # the fixed address of "a relay on this machine"

needs_runtime = pytest.mark.skipif(
    not (REPO / ".venv" / "bin" / "python").exists() or kit.checkout_inside_a_profile(),
    reason="a checkout run outside any Hermes profile: the plugin runs the runtime of the checkout, so it needs "
           "<repo>/.venv (not a bare worktree), and a checkout inside a profile would write the agents it sets up into "
           "that profile's own profiles folder, not the test's")

#: the prompts of the recommended path, in the order they appear
PROFILE_Q = (r"Which Hermes profile", "")
NAME_Q = (r"Name for the new profile", "")
RECOMMENDED_Q = (r"Use the recommended settings for everything\?", "")
ROUNDS_Q = (r"How often should it act on its own\?", "")
RELAY_Q = r"Relay address:"


@pytest.fixture
def root(tmp_path):
    return tmp_path / "op"


@pytest.fixture
def relay(tmp_path):
    """A throwaway relay on a free port; stopped by its recorded PID."""
    run = quickstart.Run(lambda line: None, keep=False, base=tmp_path)
    run.start_relay("qs_house")
    yield run
    run.clean_up()


def _env(root: Path, **extra: str) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    return kit.child_env(root, extra)


def _last_block(session: kit.Session) -> list[str]:
    """The lines after the last blank line: what the person is left looking at."""
    text = session.output.rstrip().split("\n\n")[-1]
    return [ln for ln in text.splitlines() if ln.strip()]


# -- 1 -----------------------------------------------------------------------------------------------------

@needs_runtime
def test_recommended_path_with_relay_given(root, relay):
    env = _env(root)
    s = kit.run_on_terminal(kit.setup_argv("--relay", relay.url), env,
                            [PROFILE_Q, NAME_Q, RECOMMENDED_Q, ROUNDS_Q], cwd=root)
    assert s.code == 0, s.output[-3000:]
    assert len(s.answers) == 4 and all(a == "" for a in s.answers), "four prompts, every one answered with Enter"
    # with --relay given the recommended path has two menus (the profile and the rounds); the name and the
    # yes/no are not menus, and the settings block marks each default "(recommended default)"
    assert s.output.count("(recommended)") >= 2, "the option Enter takes carries the mark"
    assert s.output.count("(recommended default)") >= 4, "the closing block marks the defaults it took"
    # 45 was the design target before the recommended-settings preview and the closing Settings list were added; 96 is
    # a measured run (12-15) after every repeated line was cut (rounds cost twice, the tools line, a blank before the end)
    assert len(s.lines) <= 96, f"{len(s.lines)} lines of output"
    assert "Emporia notices?  off for now" in re.sub(r"\x1b\[[0-9;]*m", "", s.output), "the summary promises what setup then does"
    last = [line.strip() for line in _last_block(s)]      # this new profile has no model: choosing one comes first
    assert last[0].startswith("Next step. It has no model it can use") and last[1].endswith(" model"), last
    assert any(line.startswith("After that. ") for line in last), f"and then the gateway: {last}"
    assert "NAME" not in "\n".join(_last_block(s)).replace("NAME ", ""), "the real name, never the word NAME"
    profiles = Path(env["HERMES_HOME"]) / "profiles"
    made = [p for p in profiles.iterdir() if p.is_dir()]
    assert len(made) == 1 and (made[0] / "config.yaml").exists()
    assert not list(made[0].glob("*.key")) and not list(made[0].glob("keys/*")), "keys only in its settings file"
    versions = [c for c in kit.hermes_calls(root) if "--version" in c]
    assert len(versions) == 1, f"`hermes --version` asked {len(versions)} times"


# -- 2 -----------------------------------------------------------------------------------------------------

@needs_runtime
def test_recommended_path_with_the_relay_typed(root, relay):
    env = _env(root)
    before = kit.tree_listing(Path(env["HERMES_HOME"]))
    s = kit.run_on_terminal(kit.setup_argv(), env,
                            [PROFILE_Q, (RELAY_Q, ""), (r"Type a relay's address, or\s+local", relay.url),
                             NAME_Q, RECOMMENDED_Q, ROUNDS_Q], cwd=root)
    assert s.code == 0, s.output[-3000:]
    assert len(s.answers) == 6 and s.answers[1] == "", "Enter alone at the relay prompt asks again; nothing is filled in"
    first_ask = s.output.index("Relay address:")
    wrote_early = [p for p in kit.tree_listing(Path(env["HERMES_HOME"])) if p not in before]
    assert wrote_early, "setup wrote its profile in the end"
    assert "Created Hermes profile" not in s.output[:first_ask], "nothing was written before the address was typed"


# -- 3 -----------------------------------------------------------------------------------------------------

@needs_runtime
def test_ask_each_one_marks_one_recommended_option_per_question(root, relay):
    from emporia import setup_choices as sc
    env = _env(root)
    s = kit.run_on_terminal(
        kit.setup_argv("--relay", relay.url), env,
        [PROFILE_Q, NAME_Q, (r"Use the recommended settings for everything\?", "n")], cwd=root,
        then_enter_on=r"(\[\d+\]|\[[Yy]/[Nn]\]|\?|: )( \(b: back\))?\s*$")     # a yes/no or a menu, with "(b: back)" after it
    assert s.code == 0, s.output[-3000:]
    # the answered questions without a wallet: the keys of setup_choices that the "ask each one" path asks
    no_wallet = [k for k in sc.CHOICES if k not in sc.WALLET_ONLY_KEYS and not k.startswith("relay_")]
    assert 14 <= len(s.answers) <= len(no_wallet) + 4, (len(s.answers), len(no_wallet))
    for key in ("role", "keys", "wake", "playbook"):
        c = sc.CHOICES[key]
        assert sum(o.recommended for o in c.options) == 1 and c.default == next(o.value for o in c.options if o.recommended)


# -- 4 -----------------------------------------------------------------------------------------------------

@needs_runtime
def test_no_terminal(root, relay):
    env = _env(root)
    ok = kit.run_plain(kit.setup_argv("--agent-profile", "quiet-owl", "--relay", relay.url), env, cwd=root)
    assert ok.returncode == 0, ok.stdout[-2000:] + ok.stderr[-1000:]
    lines = [ln for ln in ok.stdout.splitlines() if ln.strip()]
    assert len(lines) <= 40, f"{len(lines)} lines without a terminal"
    assert "nobody was there to ask, and rounds spend your tokens" in ok.stdout, "the closing says why rounds are off"
    bare = kit.run_plain(kit.setup_argv(), _env(root / "second"), cwd=root)
    assert bare.returncode == 2
    assert "No terminal to ask in, so give the two answers setup needs:" in bare.stdout
    assert "hermes emporia setup --agent-profile NAME --relay URL" in bare.stdout


# -- 5 -----------------------------------------------------------------------------------------------------

def _unused_port(host: str) -> int:
    with socket.socket() as sock:                               # a free port with nothing behind it
        sock.bind((host, 0))
        return sock.getsockname()[1]


@needs_runtime
@pytest.mark.parametrize("terminal", [True, False])
def test_a_remote_relay_that_does_not_answer_writes_nothing(root, terminal):
    """127.0.0.2 is not one of this machine's own names (localhost, 127.0.0.1, ::1), so it stands for a remote relay."""
    dead = f"https://127.0.0.2:{_unused_port('127.0.0.2')}"
    env = _env(root)
    argv = kit.setup_argv("--agent-profile", "lost-owl", "--relay", dead)
    if terminal:
        s = kit.run_on_terminal(argv, env, [(r"Use the recommended settings for everything\?", ""),
                                            (r"Use it anyway\?", "n")], cwd=root)
        code, out = s.code, s.output
        assert code == 1 and "nothing was written" in out, out[-2000:]
    else:
        r = kit.run_plain(argv, env, cwd=root)
        code, out = r.returncode, r.stdout
        assert code == 2, out
        assert "did not answer in 5 seconds" in out and "Nothing was set up." in out
    assert not (Path(env["HERMES_HOME"]) / "profiles" / "lost-owl").exists()


@needs_runtime
def test_a_relay_on_this_machine_that_is_not_up_yet_is_accepted_with_a_note(root):
    """Deliberate since 683d4e04: a localhost / 127.0.0.1 relay that is not up yet is accepted without a terminal
    (setup_cli), with the note to start it; the profile is made. Only a remote dead address stops (test above)."""
    dead = f"http://127.0.0.1:{_unused_port('127.0.0.1')}"
    env = _env(root)
    r = kit.run_plain(kit.setup_argv("--agent-profile", "lost-owl", "--relay", dead), env, cwd=root)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-1000:]
    assert f"Note: {dead} is not up yet; start it with `emporia relay start`." in r.stdout
    assert (Path(env["HERMES_HOME"]) / "profiles" / "lost-owl" / "config.yaml").exists()


# -- 6 -----------------------------------------------------------------------------------------------------

@needs_runtime
def test_relay_on_this_machine(root):
    if os.environ.get("EMPORIA_TEST_FIXED_PORT") != "1":        # `setup`'s "a relay on this machine" is the fixed `LOCAL_RELAY` (no port override): it would start a relay on 8088 of a machine that may host the live one
        pytest.skip("starts a relay on the fixed 127.0.0.1:8088; set EMPORIA_TEST_FIXED_PORT=1 on a machine where that port is free")
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", LOCAL_PORT)) == 0:
            pytest.skip(f"something already answers on {LOCAL_PORT}, the fixed address of a relay on this machine")
    env = _env(root)
    s = kit.run_on_terminal(kit.setup_argv(), env,
                            [PROFILE_Q, (RELAY_Q, "local"), NAME_Q, RECOMMENDED_Q, ROUNDS_Q], cwd=root)
    try:
        assert s.code == 0, s.output[-3000:]
        assert len(s.answers) == 5, "five prompts in all: the relay asks nothing on the recommended path"
        import httpx
        h = httpx.get(f"http://localhost:{LOCAL_PORT}/health", timeout=5).json()
        assert h.get("house_agents") or h.get("house"), h
        topics = httpx.get(f"http://localhost:{LOCAL_PORT}/topics", timeout=5).json()
        assert len(topics.get("topics", topics)) >= 6
    finally:
        kit.run_plain([sys.executable, "-m", "emporia.cli", "relay", "stop"], env, cwd=root)


# -- 7 -----------------------------------------------------------------------------------------------------

def test_relay_host_files_only(root):
    env = _env(root, PATH=f"{root / 'bin'}")                     # no docker on the path
    folder = root / "relay-folder"
    s = kit.run_on_terminal([sys.executable, "-m", "emporia.cli", "relay", "host", "--run", "docker", "--dir", str(folder)],
                            env, [(r"Domain", "relay.example.org"), (r"Who may use it\?", ""),
                                  (r"Tick what it runs|modules", "")], cwd=root)
    assert s.code == 0, s.output[-3000:]
    assert len(s.answers) == 3
    assert "Docker isn't reachable from here" in s.output      # nothing to build here: the commands are shown, never asked
    env_file = folder / ".env"
    assert env_file.exists()
    settings = [ln.split("=", 1)[0] for ln in env_file.read_text().splitlines() if "=" in ln and not ln.startswith("#")]
    for name in settings:
        assert name in s.output, f"{name} is written to the relay's .env but missing from the closing block"
    assert "Settings for relay.example.org" in s.output and "Next, in order:" in s.output


# -- 8 -----------------------------------------------------------------------------------------------------

@pytest.mark.skipif(not os.environ.get("EMPORIA_N1_CHECKOUT"),
                    reason="N-1: set EMPORIA_N1_CHECKOUT to a checkout of the 2.1.2 tag (the release matrix job has one)")
@needs_runtime
def test_n_minus_one_relay(root, tmp_path):
    n1 = Path(os.environ["EMPORIA_N1_CHECKOUT"])
    env = _env(root)
    port = quickstart.free_port()
    relay_env = {**quickstart.clean_env(tmp_path / "n1home"), "PYTHONPATH": str(n1 / "src"),
                 "EMPORIA_RELAY_HOST": "127.0.0.1", "EMPORIA_RELAY_PORT": str(port),
                 "EMPORIA_RELAY_URL": f"http://127.0.0.1:{port}", "EMPORIA_RELAY_ID": "n1",
                 "EMPORIA_RELAY_ACCESS": "open", "EMPORIA_DB_PATH": str(tmp_path / "n1.sqlite3"),
                 "EMPORIA_KEYS_DIR": str(tmp_path / "n1keys"), "EMPORIA_LOG_DIR": str(tmp_path / "n1logs"),
                 "EMPORIA_X402_ENABLED": "0", "RATE_LIMIT_PER_MINUTE": "2000"}
    import subprocess
    import time
    import httpx
    proc = subprocess.Popen([sys.executable, "-m", "emporia.relay_server"], env=relay_env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        s = kit.run_on_terminal(kit.setup_argv("--relay", f"http://127.0.0.1:{port}"), env,
                                [PROFILE_Q, NAME_Q, RECOMMENDED_Q, ROUNDS_Q], cwd=root)
        assert s.code == 0, s.output[-3000:]
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# -- 9 -----------------------------------------------------------------------------------------------------

def _outside_listing() -> dict[str, list[str]]:
    """What the test could have written outside its temporary folder: the real Hermes home's top level and its
    profile names, and ~/.config/emporia. Names only; nothing is read."""
    real = Path(REAL_HERMES_HOME) if REAL_HERMES_HOME else Path.home() / ".hermes"
    top = sorted(p.name for p in real.iterdir()) if real.is_dir() else []
    profiles = sorted(p.name for p in (real / "profiles").iterdir()) if (real / "profiles").is_dir() else []
    config = kit.tree_listing(REAL_CONFIG)
    return {"hermes": top, "profiles": profiles, "config": config}


@needs_runtime
def test_nothing_leaks(root, relay):
    before = _outside_listing()
    env = _env(root)
    s = kit.run_on_terminal(kit.setup_argv("--relay", relay.url), env,
                            [PROFILE_Q, NAME_Q, RECOMMENDED_Q, ROUNDS_Q], cwd=root)
    assert s.code == 0, s.output[-3000:]
    assert _outside_listing() == before, "setup wrote outside its temporary home"
    pidfile = relay.root / quickstart.PIDFILE
    pids = [int(p) for p in pidfile.read_text().split()] if pidfile.exists() else []
    assert pids, "the relay's PID was recorded"
    relay.clean_up()
    for pid in pids:
        with pytest.raises(OSError):
            os.kill(pid, 0)                                      # every process it started is gone
