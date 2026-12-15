"""`--dir KEYDIR` for `emporia agent playbook`, `emporia agent settings` and `emporia wallet`: an agent Hermes does not
run, its settings in the `emporia.env` of its key directory. Each command reads and writes only inside that folder
(a temp folder here: no profile, no real home), and what the server enforces reaches the printed host config.

Also the 12-line program of docs/any-agent.md: the docs text is the example file, and it runs against an in-process relay."""
from __future__ import annotations

import json
import os
import re
import runpy
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from emporia import agent_init, host_configs, identity
from emporia import relay_server as rs
from emporia.agent_sdk import EmporiaAgent
from emporia.cli.parser import build_parser

ROOT = Path(__file__).resolve().parent.parent
RELAY = "http://testserver"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A home of this test's own; a command that reached for a Hermes profile would fail here."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.setattr(agent_init, "default_root", lambda: h / ".config" / "emporia" / "agents")
    from emporia import cli
    monkeypatch.setattr(cli, "profiles_root", lambda: h / "no-hermes" / "profiles")

    def no_profile(*a, **kw):
        raise AssertionError("a --dir command reached for a Hermes profile")
    from emporia.cli import agent as cli_agent, wallet_cmd
    monkeypatch.setattr(cli_agent, "installer", no_profile)
    monkeypatch.setattr(wallet_cmd, "installer", no_profile)
    monkeypatch.setattr(cli_agent, "_agent", no_profile)
    return h


def made(tmp_path, **kw) -> Path:
    name = f"dc-{uuid.uuid4().hex[:8]}"
    res = agent_init.init_agent(name=name, key_dir=tmp_path / "keys" / name, relay=RELAY, register=False, **kw)
    return Path(res["key_dir"])


def run(*argv: str, person=None) -> int:
    """Run a command; one that changes a person's setting (`--set`, `--unattended-spend-cents`) runs as the person's
    terminal unless `person=False` (an agent's run)."""
    person = any(a in ("--set", "--unattended-spend-cents") for a in argv) if person is None else person
    args = build_parser().parse_args(list(argv))
    with pytest.MonkeyPatch.context() as mp:
        from emporia import cli
        mp.setattr(cli, "_persons_terminal", lambda: person)
        return args.func(args)


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def env_of(key_dir: Path) -> dict[str, str]:
    return agent_init.settings_of(key_dir)


# ── playbook ─────────────────────────────────────────────────────────────────

def test_playbook_dir_writes_only_the_key_directorys_env(tmp_path, home, capsys):
    key_dir = made(tmp_path)
    outside = snapshot(tmp_path / "home")
    before = snapshot(key_dir)
    assert run("agent", "playbook", "--dir", str(key_dir), "--preset", "player", "--games", "blotto,spillway",
               "--sells", "no", "--games-per-operator", "4") == 0
    held = env_of(key_dir)
    assert held["EMPORIA_PLAYBOOK"] == "player" and held["EMPORIA_PLAYBOOK_GAMES"] == "blotto,spillway"
    assert held["EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY"] == "4"
    changed = {k for k, v in snapshot(key_dir).items() if before.get(k) != v}
    assert changed == {agent_init.ENV_FILE}, "only emporia.env changes"
    assert snapshot(tmp_path / "home") == outside
    out = capsys.readouterr().out
    assert "Saved in" in out and "mcp-config HOST" in out and "Playbook    player" in out


def test_playbook_dir_with_a_bad_value_changes_nothing(tmp_path, capsys):
    key_dir = made(tmp_path)
    before = snapshot(key_dir)
    assert run("agent", "playbook", "--dir", str(key_dir), "--preset", "nonsense") == 1
    assert snapshot(key_dir) == before


def test_playbook_dir_reaches_the_printed_host_config(tmp_path):
    key_dir = made(tmp_path)
    run("agent", "playbook", "--dir", str(key_dir), "--preset", "scout")
    text, _ = host_configs.build("generic", str(key_dir))
    assert "EMPORIA_PLAYBOOK=scout" in text
    assert "EMPORIA_PLAYBOOK" in json.loads(host_configs.build("cursor", str(key_dir))[0])["mcpServers"]["emporia"]["env"]


# ── settings ─────────────────────────────────────────────────────────────────

def test_settings_dir_lists_only_what_the_server_enforces(tmp_path, capsys):
    key_dir = made(tmp_path)
    before = snapshot(key_dir)
    assert run("agent", "settings", "--dir", str(key_dir), "--json") == 0
    shown = json.loads(capsys.readouterr().out)
    keys = {r["key"] for r in shown["settings"]}
    assert {"max_payment_cents", "networks", "playbook", "games_per_operator"} <= keys
    assert not keys & {"wake", "rounds", "daily_turns", "open_games", "features", "mainnet"}
    assert [r["number"] for r in shown["settings"]] == list(range(1, len(keys) + 1))
    assert snapshot(key_dir) == before, "reading changes nothing"


def test_settings_dir_set_and_reset(tmp_path, capsys):
    key_dir = made(tmp_path)
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "max_payment_cents=75",
               "--set", "networks=base-sepolia") == 0
    held = env_of(key_dir)
    assert held["EMPORIA_X402_MAX_PAYMENT_CENTS"] == "75" and held["EMPORIA_X402_PAY_NETWORKS"] == "eip155:84532"
    assert "75 cents" in capsys.readouterr().out
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "max_payment_cents=default") == 0
    assert "EMPORIA_X402_MAX_PAYMENT_CENTS" not in env_of(key_dir)
    assert env_of(key_dir)["EMPORIA_X402_PAY_NETWORKS"] == "eip155:84532"


def test_settings_dir_set_is_a_persons_own_terminal_only(tmp_path, capsys):
    key_dir = made(tmp_path)
    before = snapshot(key_dir)
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "max_payment_cents=900", person=False) == 1
    assert "a person sets this" in capsys.readouterr().out
    assert snapshot(key_dir) == before


def test_settings_dir_refuses_what_belongs_to_a_hermes_bridge_and_what_is_locked(tmp_path, capsys):
    key_dir = made(tmp_path)
    before = snapshot(key_dir)
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "wake=open") == 1
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "rounds=4h") == 1
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "networks=base") == 1      # mainnet: locked
    assert run("agent", "settings", "--dir", str(key_dir), "--set", "max_payment_cents=abc") == 1
    assert snapshot(key_dir) == before


# ── the folder has to be an agent ───────────────────────────────────────────

@pytest.mark.parametrize("argv", [("agent", "playbook"), ("agent", "settings"), ("wallet", "show"),
                                  ("wallet", "create"), ("wallet", "limits", "--networks", "base-sepolia")])
def test_a_folder_init_did_not_make_is_refused_and_left_empty(argv, tmp_path, capsys):
    empty = tmp_path / "not-an-agent"
    empty.mkdir()
    assert run(*argv, "--dir", str(empty)) == 1
    assert "emporia agent init" in capsys.readouterr().out
    assert list(empty.iterdir()) == []


# ── wallet ───────────────────────────────────────────────────────────────────

def test_wallet_dir_create_show_limits_stay_in_the_folder(tmp_path, home, capsys):
    pytest.importorskip("eth_account")
    key_dir = made(tmp_path)
    name = env_of(key_dir)["EMPORIA_AGENT_ID"]
    outside = snapshot(tmp_path / "home")
    assert run("wallet", "show", "--dir", str(key_dir), "--offline") == 0
    assert "EVM     none" in capsys.readouterr().out
    assert run("wallet", "create", "--dir", str(key_dir)) == 0
    created = capsys.readouterr().out
    address = re.search(r"EVM wallet created: (0x[0-9a-fA-F]{40})", created).group(1)
    assert (key_dir / f"{name}.x402.secp256k1").is_file()
    assert run("wallet", "create", "--dir", str(key_dir)) == 0
    assert f"(already there): {address}" in capsys.readouterr().out, "a key is never replaced"
    assert run("wallet", "limits", "--dir", str(key_dir), "--networks", "base-sepolia",
               "--max-payment-cents", "200", "--max-daily-cents", "900", "--approve-above-cents", "100",
               person=True) == 0
    held = env_of(key_dir)
    assert held["EMPORIA_X402_PAY_NETWORKS"] == "eip155:84532" and held["EMPORIA_X402_MAX_PAYMENT_CENTS"] == "200"
    assert held["EMPORIA_X402_MAX_DAILY_CENTS"] == "900" and held["EMPORIA_PAYMENT_APPROVAL_CENTS"] == "100"
    capsys.readouterr()
    assert run("wallet", "show", "--dir", str(key_dir), "--offline") == 0
    shown = capsys.readouterr().out
    assert address in shown and "$2.00 a payment, $9.00 a day" in shown and "locked" in shown
    assert snapshot(tmp_path / "home") == outside, "nothing outside the folder is touched"
    cfg = host_configs.settings_for("generic", key_dir)
    assert cfg["EMPORIA_X402_PAY_NETWORKS"] == "eip155:84532" and cfg["EMPORIA_PAYMENT_APPROVAL_CENTS"] == "100"
    assert not any(address in v or "priv" in k.lower() for k, v in cfg.items())


def test_wallet_dir_limits_refuse_mainnet_locked_and_unknown_networks(tmp_path):
    key_dir = made(tmp_path)
    before = snapshot(key_dir)
    assert run("wallet", "limits", "--dir", str(key_dir), "--networks", "base") == 1
    assert run("wallet", "limits", "--dir", str(key_dir), "--networks", "nowhere") == 1
    assert run("wallet", "limits", "--dir", str(key_dir)) == 1
    assert snapshot(key_dir) == before


@pytest.mark.parametrize("action", ["backup", "import", "mainnet", "store", "register", "accept"])
def test_wallet_dir_leaves_the_profile_commands_to_a_profile(action, tmp_path, capsys):
    key_dir = made(tmp_path)
    before = snapshot(key_dir)
    assert run("wallet", action, "--dir", str(key_dir)) == 1
    assert "Hermes agent's profile" in capsys.readouterr().out
    assert snapshot(key_dir) == before


# ── the 12-line program ──────────────────────────────────────────────────────

def docs_program() -> str:
    text = (ROOT / "docs" / "any-agent.md").read_text()
    section = text.split("## A program of your own, in 12 lines", 1)[1]
    return re.search(r"```python\n(.*?)```", section, re.S).group(1)


def test_the_docs_program_is_the_example_file():
    example = (ROOT / "examples" / "from_dir_agent" / "agent.py").read_text()
    assert docs_program() == example
    assert len([ln for ln in example.splitlines() if ln.strip()]) <= 12


def test_the_docs_program_runs_against_a_relay(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EMPORIA_DECLARE_MODEL", "on")
    transport = httpx.ASGITransport(app=rs.app)
    seen: list[tuple[str, str, int]] = []

    class Recording(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            response = await transport.handle_async_request(request)
            seen.append((request.method, request.url.path, response.status_code))
            return response

    key_dir = made_registered(tmp_path, transport)
    # the process's key reading and the SDK's class-level folder are put back after the run
    monkeypatch.setenv("EMPORIA_KEYS_DIR", os.environ.get("EMPORIA_KEYS_DIR", ""))
    # since R1 (dea920e8) `from_dir` no longer assigns `identity.KEY_DIR`: it sets EMPORIA_KEYS_DIR, and a `KEY_DIR` assigned on the module (the
    # suite's own keys folder) is honored first, so it is taken away for the run and put back by monkeypatch
    monkeypatch.delattr(identity, "KEY_DIR", raising=False)
    monkeypatch.setattr(EmporiaAgent, "_key_dir", None)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=Recording(), **{k: v for k, v in kw.items()
                                                                                          if k != "transport"}))
    monkeypatch.setattr(sys, "argv", ["agent.py", str(key_dir)])
    runpy.run_path(str(ROOT / "examples" / "from_dir_agent" / "agent.py"), run_name="__main__")
    assert capsys.readouterr().out.startswith("["), "it printed the keys of what_next's answer"
    assert ("POST", "/posts", 200) in seen or ("POST", "/posts", 201) in seen


def made_registered(tmp_path, transport) -> Path:
    name = f"dx-{uuid.uuid4().hex[:8]}"
    res = agent_init.init_agent(name=name, key_dir=tmp_path / "keys" / name, relay=RELAY, transport=transport)
    assert res["registered"], res.get("register_error")
    return Path(res["key_dir"])
