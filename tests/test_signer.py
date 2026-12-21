"""P203: wallet keys and limits in a process of their own."""
import json
import os
import re
import time
from unittest.mock import patch

import pytest
from eth_account import Account
from fastapi.testclient import TestClient

from emporia import agent_wallet, identity, signer, signer_client
from tests.test_wallet_setup import BASE, _challenge

AGENT = "signed_agent"


def _challenge_for(amount_cents: int) -> dict:
    body = _challenge(BASE)
    body["x402"]["accepts"][0]["amount"] = str(amount_cents * 10_000)
    return body


@pytest.fixture
def held(tmp_path, monkeypatch):
    """A signer holding AGENT's key and limits; the agent's own process holds neither."""
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "signer"))
    account = Account.create()
    with agent_wallet.scope(agent_wallet.Scope(env={}, key_dir=signer.agent_dir(AGENT) / "keys")):
        path = agent_wallet.wallet_path(AGENT)
    path.parent.mkdir(parents=True)
    identity._write_secret_atomically(path, bytes(account.key))
    signer.save_policy(AGENT, {"EMPORIA_X402_PAY_NETWORKS": BASE, "EMPORIA_X402_MAX_PAYMENT_CENTS": "500",
                               "EMPORIA_X402_MAX_DAILY_CENTS": "2000", "EMPORIA_PAYMENT_APPROVAL_CENTS": "300"})
    token = signer.new_agent_token(AGENT)
    app = TestClient(signer.app, base_url="http://signer")
    monkeypatch.setattr(signer_client.Client, "_http", lambda self: app)
    signer_client._CACHE.clear()
    agent_side = {"EMPORIA_SIGNER_URL": "unix:///x/signer.sock", "EMPORIA_SIGNER_TOKEN": token,
                  "EMPORIA_AGENT_ID": AGENT,
                  # The agent raising its own limits, as one with a terminal could: ignored.
                  "EMPORIA_X402_MAX_PAYMENT_CENTS": "999999", "EMPORIA_PAYMENT_APPROVAL_CENTS": ""}
    with patch.object(identity, "KEY_DIR", tmp_path / "agent-keys"), patch.dict(os.environ, agent_side):
        yield account, app


def test_the_agent_pays_through_the_signer_holding_nothing_itself(held):
    account, _ = held
    assert agent_wallet.address(AGENT) == account.address
    assert agent_wallet.allowed_networks() == [BASE]
    assert agent_wallet.sign_exact(AGENT, _challenge_for(250))
    assert agent_wallet.spent_today_atomic(AGENT) == 250 * 10_000
    assert not (identity.KEY_DIR).exists()                            # no key on the agent's side
    with pytest.raises(agent_wallet.AgentWalletError, match="per-payment cap"):
        agent_wallet.sign_exact(AGENT, _challenge_for(600))           # its own 999999 does not count


def test_above_the_threshold_only_the_operator_approves_and_only_once(held):
    _, app = held
    with pytest.raises(agent_wallet.AgentWalletError, match="emporia signer approve int_") as e:
        agent_wallet.sign_exact(AGENT, _challenge_for(400))
    intent = re.search(r"int_[0-9a-f]+", str(e.value)).group()
    with pytest.raises(agent_wallet.AgentWalletError, match=intent):  # asking again: the same intent
        agent_wallet.sign_exact(AGENT, _challenge_for(400))
    token = os.environ["EMPORIA_SIGNER_TOKEN"]
    assert app.post(f"/admin/intents/{intent}/approve",
                    headers={"authorization": f"Bearer {token}"}).status_code == 401   # the agent's token: no
    admin = signer_client.Admin("unix:///x", signer.admin_token())
    assert admin.decide(intent, True)["status"] == "approved"
    assert agent_wallet.sign_exact(AGENT, _challenge_for(400))        # paid, once
    with pytest.raises(agent_wallet.AgentWalletError, match="approval"):
        agent_wallet.sign_exact(AGENT, _challenge_for(400))


def test_a_wrong_token_is_refused(held, monkeypatch):
    monkeypatch.setenv("EMPORIA_SIGNER_TOKEN", "not-the-token")
    signer_client._CACHE.clear()
    with pytest.raises(agent_wallet.AgentWalletError, match="wrong token"):
        agent_wallet.address(AGENT)


def test_the_signer_says_whether_it_runs_apart_from_the_agents(held):
    _, app = held
    from emporia.relay_host import in_container
    assert app.get("/health").json() == {"service": "emporia-signer", "uid": os.getuid(),
                                         "in_container": in_container()}


def test_a_tester_adds_an_agent_to_the_signer_and_removes_it(profiles, tmp_path, monkeypatch, capsys):
    """Optional on testnet: add, pay, and remove puts everything back."""
    from emporia import cli
    from tests.test_wallet_setup import _env_of
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "taster", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet", "--max-daily-cents", "700"]) == 0
    prof = root / "taster"
    before = _env_of(prof)
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "sig"))
    keys = sorted(p.name for p in (prof / "home" / ".hermes" / "keys").glob("taster.x402.*"))
    assert keys
    ledger = prof / "home" / ".hermes" / "keys" / "taster.x402.spend.json"
    ledger.write_text(json.dumps([[time.time(), 1_230_000]]))          # spent today, before the move
    assert cli.main(["signer", "add", "taster", "--url", "unix:///run/s.sock"]) == 0
    with agent_wallet.scope(signer._scope("taster")):
        assert agent_wallet.spent_today_atomic("taster") == 1_230_000     # P207: the daily cap carries over
    assert "destroyed" in capsys.readouterr().out
    after = _env_of(prof)
    assert after["EMPORIA_SIGNER_URL"] == "unix:///run/s.sock" and after["EMPORIA_SIGNER_TOKEN"]
    assert not list((prof / "home" / ".hermes" / "keys").glob("taster.x402.*"))       # out of the profile
    assert signer.policy("taster")["env"]["EMPORIA_X402_MAX_DAILY_CENTS"] == "700"      # its limits went too
    assert "token" not in capsys.readouterr().out.lower().replace("its own token", "")
    with agent_wallet.scope(signer._scope("taster")):
        held_ledger = agent_wallet._ledger_path("taster")
    held_ledger.write_text(json.dumps(json.loads(held_ledger.read_text()) + [[time.time(), 40_000]]))
    assert cli.main(["signer", "remove", "taster"]) == 0
    assert sum(a for _, a in json.loads(ledger.read_text())) == 1_270_000   # and back again, with what it spent there
    assert set(keys) <= {p.name for p in (prof / "home" / ".hermes" / "keys").glob("taster.x402.*")}
    back = _env_of(prof)
    assert "EMPORIA_SIGNER_URL" not in back and back.get("EMPORIA_X402_MAX_DAILY_CENTS") == before.get(
        "EMPORIA_X402_MAX_DAILY_CENTS")
    assert not signer.agent_dir("taster").exists()


def test_the_signer_menu_starts_it_and_adds_an_agent(profiles, tmp_path, monkeypatch):
    """`emporia signer` in a terminal: start it, add an agent — each by number."""
    from emporia import cli
    from tests.test_wallet_setup import _typing
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "menuist", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "sig"))
    state = {"up": False, "calls": []}
    monkeypatch.setattr(cli, "_signer_up", lambda url: {"uid": os.getuid()} if state["up"] else None)

    def daemon(args, url):
        state["up"] = args.action == "start"
        state["calls"].append(args.action)
        return 0
    monkeypatch.setattr(cli, "_signer_daemon", daemon)
    # start · add · menuist · done (stop, add, remove, pending, audit, limits, done)
    _typing(monkeypatch, "1", "2", "1", "7")
    assert cli.main(["signer"]) == 0
    assert state["calls"] == ["start"] and signer.policy("menuist")["token_sha256"]


def test_setup_offers_to_start_the_signer_and_keep_the_new_wallet_there(profiles, tmp_path, monkeypatch):
    from emporia import cli
    root, _ = profiles
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "sig"))
    state = {"up": False}
    monkeypatch.setattr(cli, "_signer_up", lambda url: {"uid": os.getuid()} if state["up"] else None)
    monkeypatch.setattr(cli, "_signer_daemon", lambda args, url: state.update(up=True) or 0)
    asked = []
    monkeypatch.setattr(cli, "ask", lambda q, default=False: asked.append((q, default)) or ("signer" in q or default))
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "offered", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    question = next((q, d) for q, d in asked if "signer" in q)
    assert "this starts the signer" in question[0] and question[1] is False      # optional: no by default
    assert state["up"] and signer.policy("offered")["token_sha256"]


def test_an_approval_is_for_that_payee_only_and_every_outcome_is_audited(held):
    """P206: an address sharing the approved one's first characters is not approved. P262: it is
    not even put to the operator — it is not the wallet the payee signed."""
    with pytest.raises(agent_wallet.AgentWalletError) as e:
        agent_wallet.sign_exact(AGENT, _challenge_for(400))
    intent = re.search(r"int_[0-9a-f]+", str(e.value)).group()
    signer_client.Admin("unix:///x", signer.admin_token()).decide(intent, True)
    lookalike = _challenge_for(400)
    lookalike["x402"]["accepts"][0]["payTo"] = "0x" + "11" * 10 + "99" * 10      # same first 12 characters
    with pytest.raises(agent_wallet.AgentWalletError, match="not the evm wallet its payee signed"):
        agent_wallet.sign_exact(AGENT, lookalike)
    assert agent_wallet.sign_exact(AGENT, _challenge_for(400))                    # the approved one pays
    with pytest.raises(agent_wallet.AgentWalletError, match="per-payment cap"):
        agent_wallet.sign_exact(AGENT, _challenge_for(600))
    rows = signer.audit_rows()
    assert [r["result"] for r in rows] == ["waiting", "refused", "signed", "refused"]
    assert rows[2]["amount_atomic"] == 400 * 10_000 and oct((signer.signer_dir() / "audit.jsonl").stat().st_mode)[-3:] == "600"


def test_the_signer_takes_the_agents_network_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "s"))
    monkeypatch.delenv("EMPORIA_X402_SOLANA_RPC_URL", raising=False)
    assert signer.add_settings({"EMPORIA_X402_SOLANA_RPC_URL": "https://rpc.example/key", "OPENROUTER_API_KEY": "x"}) \
        == ["EMPORIA_X402_SOLANA_RPC_URL"]
    assert signer.add_settings({"EMPORIA_X402_SOLANA_RPC_URL": "https://other.example"}) == []   # the first stays
    signer.load_settings()
    assert os.environ["EMPORIA_X402_SOLANA_RPC_URL"] == "https://rpc.example/key"
    assert oct(signer.settings_path().stat().st_mode)[-3:] == "600"
    monkeypatch.delenv("EMPORIA_X402_SOLANA_RPC_URL")


def test_real_money_needs_the_signer_to_run_as_another_user(profiles, tmp_path, monkeypatch, capsys):
    """P206: as the agents' user, its folder is in their reach — testnet only."""
    from emporia import cli
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "richer", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "same-user"))
    assert cli.main(["signer", "add", "richer", "--url", "unix:///run/s.sock"]) == 0
    monkeypatch.delenv("EMPORIA_ALLOW_HOT_AGENT_WALLET", raising=False)
    # The same-user check alone, wherever the suite runs: in a container the earlier checks are skipped, and on a CI
    # runner the checkout is writable by this user and sudo needs no password (each judged in its own test).
    from emporia import relay_host as rh
    monkeypatch.setattr(rh, "in_container", lambda: False)
    monkeypatch.setattr("emporia.cli.signer._escalations", lambda: [])
    monkeypatch.setattr("emporia.cli.signer._code_the_agents_can_edit", lambda profile=None: [])
    assert cli.main(["signer", "policy", "richer", "mainnet"]) == 1
    assert "own user or container" in capsys.readouterr().out
    assert signer.policy("richer")["env"].get("EMPORIA_X402_MAINNET") != "1"


def test_the_mainnet_unlock_holds_every_payment_unless_a_threshold_was_chosen(profiles, tmp_path, monkeypatch, capsys):
    """Audit 12-17 (F2), review 12-20 (M2): the signer holds every mainnet payment whatever its policy stores, so the
    unlock writes no threshold and keeps one the person chose (it governs testnets)."""
    from emporia import cli
    from emporia.cli import signer_add
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "richer", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "apart"))
    assert cli.main(["signer", "add", "richer", "--url", "unix:///run/s.sock"]) == 0
    monkeypatch.setattr(signer_add, "_mainnet_not_apart", lambda name: False)
    seeded = {k: v for k, v in signer.policy("richer")["env"].items() if k != "EMPORIA_PAYMENT_APPROVAL_CENTS"}
    signer.save_policy("richer", seeded)                        # no threshold chosen
    answers = iter(["eip155:8453", "richer"])
    monkeypatch.setattr(signer_add, "prompt", lambda *a, **k: next(answers))
    assert cli.main(["signer", "policy", "richer", "mainnet"]) == 0
    env = signer.policy("richer")["env"]
    # no threshold is written: the signer holds every mainnet payment whatever the policy stores (review 12-20, M2)
    assert env["EMPORIA_X402_MAINNET"] == "1" and "EMPORIA_PAYMENT_APPROVAL_CENTS" not in env
    assert "Every payment waits for `emporia signer approve richer`" in capsys.readouterr().out
    # a threshold the person chose before is theirs
    signer.save_policy("richer", {**env, "EMPORIA_X402_MAINNET": "0", "EMPORIA_PAYMENT_APPROVAL_CENTS": "500"})
    answers = iter(["eip155:8453", "richer"])
    assert cli.main(["signer", "policy", "richer", "mainnet"]) == 0
    assert signer.policy("richer")["env"]["EMPORIA_PAYMENT_APPROVAL_CENTS"] == "500"


def test_an_agent_setting_up_a_wallet_is_not_offered_the_signer(profiles, monkeypatch, capsys):
    from emporia import cli
    monkeypatch.setattr(cli, "_persons_terminal", lambda: False)
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "helped", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    out = capsys.readouterr().out
    assert "the operator runs `emporia signer add helped`" in out
    assert not signer.agent_dir("helped").exists()


def test_signer_host_writes_its_own_container_or_a_service(profiles, tmp_path, monkeypatch, capsys):
    """P207: apart from the agents — a container beside Hermes's, or a system user."""
    import yaml

    from emporia import cli
    from emporia import relay_host as rh
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(rh, "in_container", lambda: True)            # Hermes in Docker, no Docker here
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert cli.main(["signer", "host", "--dir", str(tmp_path / "box")]) == 0
    compose = yaml.safe_load((tmp_path / "box" / "compose.yaml").read_text())
    signer_svc = compose["services"]["signer"]
    assert signer_svc["user"] == "10001" and "emporia-signer-socket:/run/emporia-signer" in signer_svc["volumes"]
    assert not any("/opt/data" in v for v in signer_svc["volumes"])          # Hermes's data never in the signer
    assert compose["volumes"]["emporia-signer-socket"]["name"] == "emporia-signer-socket"
    out = capsys.readouterr().out
    assert "external: true" in out and "docker compose run --rm admin add NAME" in out
    assert cli.main(["signer", "host", "--run", "service", "--dir", str(tmp_path / "box")]) == 1   # not in a container
    monkeypatch.setattr(rh, "in_container", lambda: False)
    assert cli.main(["signer", "host", "--run", "service", "--dir", str(tmp_path / "svc")]) == 0
    unit = (tmp_path / "svc" / "emporia-signer.service").read_text()
    assert "User=emporia-signer" in unit and "StateDirectoryMode=0700" in unit and "RuntimeDirectoryMode=0755" in unit
    assert "sudo env HERMES_HOME=" in capsys.readouterr().out


def test_a_developer_may_hold_a_wallet_behind_a_signer_running_apart(profiles, monkeypatch, capsys):
    from emporia import cli
    added = []
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(cli, "_signer_apart", lambda: True)
    monkeypatch.setattr(cli, "_signer_add", lambda args, url: added.append(args.name) or 0)
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "builder", "--relay-url", "http://127.0.0.1:9", "--role", "developer", "--keys", "files", "--wallet"]) == 0
    assert added == ["builder"] and "out of its tools' reach" in capsys.readouterr().out
    monkeypatch.setattr(cli, "_signer_apart", lambda: False)       # practice mode, or none: no wallet
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "builder2", "--relay-url", "http://127.0.0.1:9", "--role", "developer", "--keys", "files", "--wallet"]) == 0
    assert added == ["builder"] and "Wallet flags ignored" in capsys.readouterr().out


def test_a_way_round_the_wall_means_it_is_not_apart(monkeypatch, capsys):
    """P207: Docker or passwordless sudo for the agents' user undoes any separation."""
    from emporia import cli
    monkeypatch.setattr(cli, "_signer_up", lambda url: {"uid": os.getuid() + 1})
    monkeypatch.setattr(cli, "_escalations", lambda: [])
    assert cli._signer_apart()
    monkeypatch.setattr(cli, "_escalations", lambda: ["this user can control Docker (/var/run/docker.sock)"])
    assert not cli._signer_apart()
    monkeypatch.setattr(signer_client.Client, "health", lambda self: {"uid": os.getuid() + 1})
    monkeypatch.setattr("emporia.cli.signer._code_the_agents_can_edit", lambda profile=None: [])   # judged in test_signer_code_writable
    assert cli.main(["signer", "status", "--url", "unix:///x.sock"]) == 0
    assert "BUT this user can control Docker" in capsys.readouterr().out


def test_hermes_on_the_host_reaches_its_signer_container_on_a_loopback_port(tmp_path, monkeypatch, capsys):
    """P207: a host process cannot reach a socket in a Docker volume (Docker Desktop passes none)."""
    import yaml

    from emporia import cli
    from emporia import relay_host as rh
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(rh, "in_container", lambda: False)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1})())
    monkeypatch.setattr(cli, "_escalations", lambda: ["this user can control Docker (/var/run/docker.sock)"])
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    assert cli.main(["signer", "host", "--run", "docker", "--dir", str(tmp_path / "box")]) == 0
    compose = yaml.safe_load((tmp_path / "box" / "compose.yaml").read_text().replace("${HERMES_DATA}", "/h"))
    assert compose["services"]["signer"]["ports"] == ["127.0.0.1:8790:8790"]
    assert "/h:/h" in compose["services"]["admin"]["volumes"]                  # profiles' paths match
    assert f"HERMES_DATA={tmp_path / 'hermes'}" in (tmp_path / "box" / ".env").read_text()
    out = capsys.readouterr().out
    assert "--url http://127.0.0.1:8790" in out and "Not a wall yet" in out


def test_what_gets_round_a_separation_depends_on_the_os_and_the_container(monkeypatch):
    """P208: Docker access is root on Linux; on macOS Docker Desktop reaches only the user's files."""
    from emporia import cli
    monkeypatch.setattr(cli, "_escalations", lambda: ["this user can control Docker (/var/run/docker.sock)"])
    monkeypatch.setattr(cli.sys, "platform", "linux")
    assert cli._reachable_anyway(False) and cli._reachable_anyway(True)
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    assert cli._reachable_anyway(False) == []          # a separate macOS account stays apart
    assert cli._reachable_anyway(True)                  # a container in Docker Desktop does not


def test_doctor_fails_a_live_relay_whose_keys_the_agents_user_could_reach(monkeypatch, capsys):
    from emporia import cli
    monkeypatch.setattr(cli, "_reachable_anyway", lambda in_container: ["this user has sudo without a password"])
    monkeypatch.setattr(cli, "health", lambda timeout=3.0, url="": {
        "version": "x", "live_money": ["USDC on a mainnet"], "in_container": True})
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    rep = cli.Report()
    cli.doctor_relay(rep)
    assert rep.failed and "takes real money (USDC on a mainnet)" in capsys.readouterr().out


def test_the_admin_service_finds_hermes_data_however_it_is_mounted():
    """P211: /opt/data in the official image, not always; a host folder or a named volume."""
    from emporia import signer_host as sh
    bind = "284 224 253:2 /home/wuji/.hermes /opt/data rw,relatime - ext4 /dev/vda2 rw"
    volume = "301 224 253:2 /var/lib/docker/volumes/team_hermes/_data /srv/hermes rw - ext4 /dev/vda2 rw"
    assert sh.data_source("/opt/data", bind) == ("bind", "/home/wuji/.hermes")
    assert sh.data_source("/srv/hermes", volume) == ("volume", "team_hermes")
    assert sh.data_source("/elsewhere", bind) == ("", "")
    composed = sh.compose_yaml("../..", True, "/srv/hermes", "team_hermes")
    assert "hermes-data:/srv/hermes" in composed and "name: team_hermes" in composed
    assert "HERMES_HOME=/srv/hermes" in composed


def test_the_emporia_link_goes_on_the_data_volume_and_is_relative(tmp_path, monkeypatch):
    """P211: in a container only what is on Hermes's data volume survives it being recreated."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("inst_p211", "installer/install.py")
    inst = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inst)
    hermes = tmp_path / "data"
    checkout = hermes / "profiles" / "p" / "emporia"
    (checkout / ".venv" / "bin").mkdir(parents=True)
    (checkout / ".venv" / "bin" / "emporia").write_text("#!/bin/sh\n")
    (hermes / ".local" / "bin").mkdir(parents=True)
    monkeypatch.setattr(inst, "_EMPORIA_DIR", checkout)
    monkeypatch.setattr(inst.shutil, "which", lambda name: None)
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    monkeypatch.setenv("PATH", f"/usr/bin:{hermes / '.local' / 'bin'}")
    link = inst.link_cli()
    assert link == hermes / ".local" / "bin" / "emporia" and not os.path.isabs(os.readlink(link))
    assert link.resolve() == (checkout / ".venv" / "bin" / "emporia").resolve()


def test_an_approval_is_for_the_holds_terms_not_just_how_it_reads(held, monkeypatch):
    """P265: two escrow holds can read the same and differ in who may capture
    them; the approval message carries a hash of the terms, so approving one
    does not pay the other."""
    seen = []
    monkeypatch.setattr(agent_wallet, "approval_threshold_cents", lambda: 100)
    base = {"network": "eip155:84532", "chain_id": 84532, "escrow": "0x" + "e1" * 20, "token": "0x" + "70" * 20,
            "collector": "0x" + "c0" * 20,
            "payment_info": {"receiver": "0x" + "11" * 20, "operator": "0x" + "0a" * 20,
                             "fee_receiver": "0x" + "fe" * 20, "max_amount": "5000000",
                             "min_fee_bps": "250", "max_fee_bps": "250"}}
    other = {**base, "payment_info": {**base["payment_info"], "operator": "0x" + "66" * 20}}
    with agent_wallet.scope(agent_wallet.Scope(env={}, key_dir=held, approver=lambda m: seen.append(m) or None)):
        for offer in (base, other):
            with pytest.raises(agent_wallet.AgentWalletError):
                agent_wallet.require_approval("a", 5_000_000, "into a hold", {
                    "rail": "escrow", **{k: offer[k] for k in ("network", "escrow", "token")},
                    **offer["payment_info"]})
    assert len(seen) == 2 and seen[0] != seen[1] and all("Terms " in m for m in seen)
    assert agent_wallet._exact(5_004_000) == "5.004" and agent_wallet._exact(6_000_000) == "6.00"


def test_doctor_names_a_removed_escrow_setting_and_says_nothing_otherwise(monkeypatch, capsys):
    from emporia import cli
    monkeypatch.delenv("EMPORIA_ESCROW_NETWORK", raising=False)
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    monkeypatch.setattr(cli, "_relay_code_behind", lambda h: "")
    card = {"version": "x", "x402_enabled": True, "x402_networks": ["eip155:84532"]}
    monkeypatch.setattr(cli, "health", lambda timeout=3.0, url="": dict(card))
    rep = cli.Report()
    cli.doctor_relay(rep)
    out = capsys.readouterr().out
    assert not rep.failed and "scrow" not in out
    monkeypatch.setenv("EMPORIA_ESCROW_NETWORK", "eip155:84532")
    rep = cli.Report()
    cli.doctor_relay(rep)
    out = capsys.readouterr().out
    assert not rep.failed and "EMPORIA_ESCROW_NETWORK set" in out and "setup relay" in out


def _agent_with_network_settings(profiles, name, settings, monkeypatch, tmp_path):
    from emporia import cli
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", name, "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    with open(root / name / ".env", "a") as f:
        f.write("".join(f"{k}={v}\n" for k, v in settings.items()))
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "sig"))


def test_signer_add_prints_each_network_setting_value(profiles, tmp_path, monkeypatch, capsys):
    """The first agent sets the signer-wide settings; each name AND value is printed (fails if only names are)."""
    from emporia import cli
    _agent_with_network_settings(profiles, "firstnet", {"EMPORIA_TEMPO_NETWORK": "eip155:42431"}, monkeypatch, tmp_path)
    assert cli.main(["signer", "add", "firstnet", "--url", "unix:///run/s.sock"]) == 0
    assert "EMPORIA_TEMPO_NETWORK=eip155:42431" in capsys.readouterr().out


def test_signer_add_shows_an_rpc_url_by_its_host_only(profiles, tmp_path, monkeypatch, capsys):
    """An RPC URL often carries its key in the path or query: the printout names the host, the signer file keeps it all."""
    from emporia import cli, signer
    url = "https://base-sepolia.example.org/v2/SECRETKEY123?token=QUERYKEY"
    _agent_with_network_settings(profiles, "rpcnet", {"EMPORIA_X402_SOLANA_RPC_URL": url}, monkeypatch, tmp_path)
    assert cli.main(["signer", "add", "rpcnet", "--url", "unix:///run/s.sock"]) == 0
    out = capsys.readouterr().out
    assert "EMPORIA_X402_SOLANA_RPC_URL=https://base-sepolia.example.org/…" in out
    assert "SECRETKEY123" not in out and "QUERYKEY" not in out
    assert url in signer.settings_path().read_text()


def test_signer_add_asks_before_changing_settings_of_a_signer_with_agents(profiles, tmp_path, monkeypatch, capsys):
    """With agents already held, new signer-wide settings need an explicit yes; a no moves nothing."""
    from emporia import cli
    _agent_with_network_settings(profiles, "oldhand", {}, monkeypatch, tmp_path)
    assert cli.main(["signer", "add", "oldhand", "--url", "unix:///run/s.sock"]) == 0
    _agent_with_network_settings(profiles, "newcomer", {"EMPORIA_TEMPO_NETWORK": "eip155:42431"}, monkeypatch, tmp_path)
    monkeypatch.setattr("emporia.cli.signer_add.prompt", lambda q, d="": "")
    assert cli.main(["signer", "add", "newcomer", "--url", "unix:///run/s.sock"]) == 1     # fails without the confirm
    assert not signer.agent_dir("newcomer").exists()
    assert not signer.settings_path().exists() or "EMPORIA_TEMPO_NETWORK" not in signer.settings_path().read_text()
    monkeypatch.setattr("emporia.cli.signer_add.prompt", lambda q, d="": "yes")
    assert cli.main(["signer", "add", "newcomer", "--url", "unix:///run/s.sock"]) == 0
    assert "EMPORIA_TEMPO_NETWORK=eip155:42431" in signer.settings_path().read_text()
