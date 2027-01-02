"""Installer tests. `installer/` is not a packaged module (see pyproject.toml's
`packages = ["src/emporia"]`) and has no prior test coverage — load install.py
directly by file path rather than building out a full installer test harness,
which is out of scope for the small, pure function under test here (N10-5)."""

import importlib.util
import shutil
import sys
from pathlib import Path

import yaml

_INSTALLER_PATH = Path(__file__).resolve().parent.parent / "installer" / "install.py"
_spec = importlib.util.spec_from_file_location("emporia_installer", _INSTALLER_PATH)
installer = importlib.util.module_from_spec(_spec)
sys.modules["emporia_installer"] = installer
_spec.loader.exec_module(installer)


def test_warn_if_a2a_enabled_prints_warning_when_enabled(capsys):
    """N10-5 (R5): detection only. If gateway.platforms.a2a.enabled is truthy,
    warn about mcp-emporia exposure — do not touch the config."""
    config = {"gateway": {"platforms": {"a2a": {"enabled": True}}}}
    installer._warn_if_a2a_enabled(config)
    out = capsys.readouterr().out
    assert "WARNING" in out
    assert "mcp-emporia" in out
    assert config == {"gateway": {"platforms": {"a2a": {"enabled": True}}}}  # untouched


def test_warn_if_a2a_enabled_silent_when_absent(capsys):
    for config in ({}, {"gateway": {}}, {"gateway": {"platforms": {"a2a": {"enabled": False}}}}):
        installer._warn_if_a2a_enabled(config)
    out = capsys.readouterr().out
    assert out == ""


def test_guardrails_are_always_on_and_setup_writes_no_switch():
    """The inbound scan has no setting: setup writes none, and a profile's old switch is dropped."""
    assert not hasattr(installer, "_apply_guardrails_env") and not hasattr(installer, "_guardrails_env_lines")
    from emporia.engine import guardrails
    assert guardrails.DEFAULT_MODE == "enforce"


def test_the_installer_writes_no_gateway_platform_entry():
    """P63: `platforms: - platform: emporia` was written into every install and
    did nothing.

    Hermes discovers plugins through the `hermes_agent.plugins` entry point;
    this package declares none, and nothing in the Hermes tree knows the name,
    so the gateway's registry lookup misses and it logs "No adapter for
    'emporia' -- is the plugin installed?". The entry made `config.yaml` claim
    an integration that was not there.

    It is also the *gateway/desktop* half of Hermes's plugin surface — the same
    family as `register_dashboard_auth_provider` and the Telegram/Slack
    handlers — rather than the agent-running half (`register_tool`,
    `register_hook`). Emporia's agent integration is the MCP server, which is
    registered and enabled, and that is deliberately unchanged.

    This guards the deletion: writing the entry back is a decision that should
    come with a real plugin, not a line reappearing in a refactor.
    """
    from pathlib import Path

    src = Path(__file__).parent.parent / "installer" / "install.py"
    text = src.read_text()
    offenders = [
        line.strip() for line in text.splitlines()
        if '"platform": "emporia"' in line
        or ('config["platforms"]' in line and not line.strip().startswith("#"))
    ]
    assert not offenders, (
        "the installer is writing a gateway platform entry again; it is inert "
        f"until a real plugin exists: {offenders}"
    )


def test_no_setup_command_prunes_a_contributors_venv():
    """P64: a bare `uv sync` installs the default set and *removes* everything
    else, including the `dev` and `x402` extras CI installs with
    `uv sync --frozen --extra dev --extra x402`.

    Both the installer and `scripts/local_relay.py` ran one — and
    `local_relay.py`'s runs on every relay start. Measured after a single
    `--local-demo`: `import ruff` and `import eth_account` both gone. The next
    `uv run python -m ruff check` (CI's own lint command) then failed with "No
    module named ruff", with nothing connecting it back to the setup step.

    `--inexact` installs what is needed and leaves the rest alone.
    """
    from pathlib import Path

    root = Path(__file__).parent.parent
    offenders = []
    for rel in ("installer/install.py", "scripts/local_relay.py"):
        text = (root / rel).read_text()
        for i, line in enumerate(text.splitlines(), 1):
            if '"sync"' in line and "--inexact" not in text[
                max(0, text.find(line) - 200): text.find(line) + 400
            ]:
                offenders.append(f"{rel}:{i}: {line.strip()}")
    assert not offenders, (
        f"`uv sync` without --inexact deletes the dev toolchain: {offenders}"
    )


def test_the_seed_is_told_which_relay_to_seed():
    """P64: `_run_demo_seed()` took `relay_url`, used it for the health check,
    and then launched the seed subprocess without it.

    `seed_demo_relay.py` reads `EMPORIA_RELAY_URL` and defaults to
    `localhost:8088`, so `--local-demo --relay-url http://127.0.0.1:8099`
    started a relay on 8099 and seeded whatever answered on 8088. The seed's own
    split-brain guard caught it and reported a database mismatch — the right
    error for the wrong reason: the databases matched, the *relay* was wrong.
    """
    from pathlib import Path

    text = (Path(__file__).parent.parent / "installer" / "install.py").read_text()
    assert 'seed_env["EMPORIA_RELAY_URL"] = relay_url' in text, (
        "the seed subprocess must be told which relay to seed, not left to "
        "default to localhost:8088"
    )


def test_the_testnet_runner_refuses_a_mainnet_chain_id():
    """P66: `docs/testnet.md` says "never point `EMPORIA_TESTNET_*` at mainnet"
    and nothing enforced it — the harness would configure whatever chain id it
    was handed and sign against it.

    A mistyped or mainnet chain id looks exactly like an intended one at the
    point a transfer gets signed, so the runner keeps an allowlist and exits
    non-zero on anything else. Ethereum and Base mainnet are the two that would
    actually cost someone money.
    """
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).parent.parent
    for chain_id in ("eip155:1", "eip155:8453"):
        result = subprocess.run(
            [sys.executable, str(root / "scripts" / "testnet.py"),
             "--network", chain_id, "--check"],
            capture_output=True, text=True, cwd=str(root),
        )
        assert result.returncode != 0, f"{chain_id} must be refused, not configured"
        assert "Refusing to configure" in (result.stderr + result.stdout), result.stderr[:200]

    # And a real testnet is still accepted.
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "testnet.py"),
         "--network", "eip155:84532", "--check"],
        capture_output=True, text=True, cwd=str(root),
    )
    assert result.returncode == 0, result.stderr[-400:]


# P92 -- the Hermes platform plugin ------------------------------------------

def test_the_platform_plugin_is_installed_enabled_and_configured(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "config.yaml").write_text("plugins:\n  enabled: [other/plugin]\n")
    (profile / ".env").write_text("EMPORIA_ALLOWED_USERS=trusted_agent\nOTHER=1\nEMPORIA_RELAY_URL=http://r.test\n")

    installer.install_platform_plugin(profile)
    installer.install_platform_plugin(profile)   # idempotent

    dst = profile / "plugins" / "emporia"
    for part in ("plugin.yaml", "sdk_platform.py", "setup_cli.py", "skills/emporia/SKILL.md",
                 "dashboard/manifest.json", "dashboard/dist/index.js"):
        assert (dst / part).exists(), part
    assert not (dst / "__pycache__").exists()
    config = installer.load_yaml(profile / "config.yaml")
    assert config["plugins"]["enabled"] == ["other/plugin", "emporia"]
    import json
    tab = json.loads((profile / "plugin-data" / "emporia" / "emporia.json").read_text())
    assert tab["relay_url"] == "http://r.test" and tab["python"] == installer._venv_python()
    env = dict(ln.split("=", 1) for ln in (profile / ".env").read_text().splitlines())
    assert env["EMPORIA_ALLOWED_USERS"] == "trusted_agent,emporia:relay", (
        "the operator's own allowlist entries must survive"
    )
    assert env["EMPORIA_PYTHON"] == installer._venv_python()
    assert env["OTHER"] == "1"
    assert env["EMPORIA_ADMITTED_ALLOWED_USERS"] == "emporia:admitted"


def test_hermes_discovers_the_installed_plugin(tmp_path):
    """Placed where Hermes's own discovery finds a profile's plugins, under the
    key `plugins.enabled` names."""
    import json
    import os
    import subprocess

    import pytest

    hermes_python = Path("/opt/hermes/.venv/bin/python")
    if not hermes_python.exists():
        pytest.skip("Hermes is not installed here")
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("{}\n")
    installer.install_platform_plugin(home)
    out = subprocess.run(
        [str(hermes_python), "-c",
         "import json; from hermes_cli.plugins_discovery import collect_directory_manifests, "
         "manifest_key; print(json.dumps([[manifest_key(m), m.kind] for m in "
         "collect_directory_manifests() if m.source == 'user']))"],
        cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
        env={**os.environ, "HERMES_HOME": str(home), "PYTHONPATH": "/opt/hermes"},
    )
    assert out.returncode == 0, out.stderr[-1500:]
    assert ["emporia", "platform"] in json.loads(out.stdout.strip().splitlines()[-1])


# P102 -- one key directory and one database per profile ----------------------

def test_the_profile_key_dir_is_always_named_even_before_it_exists(tmp_path):
    """It was named only when the directory already existed, so a first install
    left the .env without it and every non-MCP process used ~/.hermes/keys."""
    env = installer._profile_runtime_env(tmp_path / "fresh_profile")
    assert env["EMPORIA_KEYS_DIR"] == str(tmp_path / "fresh_profile" / "home" / ".hermes" / "keys")
    assert env["EMPORIA_DB_PATH"].startswith(str(tmp_path / "fresh_profile" / "home" / ".hermes"))


def test_the_installer_generates_the_profile_key_where_the_mcp_server_signs_from(tmp_path):
    """It generated into ~/.hermes/keys while the MCP server signed from the
    profile's own key dir -- two different keys under one agent's name."""
    from unittest.mock import patch

    from emporia import identity

    keys_dir = tmp_path / "profile" / "home" / ".hermes" / "keys"
    with patch.object(identity, "KEY_DIR", identity.KEY_DIR):
        pub_hex, path = installer.generate_keypair("p102_agent", keys_dir=keys_dir)
    assert path == str(keys_dir / "p102_agent.priv")
    assert (keys_dir / "p102_agent.priv").exists()
    assert len(bytes.fromhex(pub_hex)) == 32


def test_the_operator_label_is_given_reused_or_minted(tmp_path, monkeypatch):
    """The installer resolves one operator label per agent profile: the one given; else the profile's own;
    else one an Emporia profile under the same Hermes root holds (one person's agents share it); else a new
    random one. auth.json is never opened."""
    import pytest

    from emporia import operators
    root = tmp_path / "hermes"
    first, second = root / "profiles" / "first", root / "profiles" / "second"
    for p in (first, second):
        p.mkdir(parents=True)
        (p / "config.yaml").write_text("{}\n")
    minted = installer.resolve_operator_label(None, profile_dir=first)
    assert operators.valid_label(minted)
    (first / ".env").write_text(f"EMPORIA_OPERATOR_LABEL={minted}\n")
    assert installer.resolve_operator_label(None, profile_dir=first) == minted                  # its own
    assert installer.resolve_operator_label(None, profile_dir=second) == minted                 # reused beside it
    other = operators.new_label()
    assert installer.resolve_operator_label(other, profile_dir=second) == other                 # given
    with pytest.raises(SystemExit):
        installer.resolve_operator_label("op_nope", profile_dir=second)
    assert not [n for n in dir(installer) if "nous" in n.lower()] and not hasattr(installer, "_find_auth_json")
    repo = _INSTALLER_PATH.parent.parent
    src = (repo / "installer" / "install.py").read_text() + (repo / "scripts" / "seed_demo_relay.py").read_text()
    assert '"auth.json"' not in src and "refresh_token" not in src
    assert installer._DASHBOARD_RESTART_NEEDED


def test_each_agent_profile_shares_the_relay_but_owns_its_identity(tmp_path, monkeypatch):
    """P109: one relay, separate identities. create_profile() built the MCP
    entry without the profile dir, so it carried no key dir or .env; Hermes
    gives an MCP server only that `env`, and the server then loaded the .env
    beside its code — the relay profile's keys and secrets."""
    import os
    from unittest.mock import patch

    import yaml

    relay = tmp_path / "profiles" / "relay_profile"
    relay.mkdir(parents=True)
    (relay / "config.yaml").write_text("{}")
    monkeypatch.setattr(installer, "install_platform_plugin", lambda *a, **k: None)
    monkeypatch.setattr(installer, "_install_skill_link", lambda *a, **k: None)
    monkeypatch.setattr(installer, "_hermes_profile_create", lambda name: None)

    entries = {}
    with patch.dict(os.environ):
        for name in ("alpha", "beta"):
            installer.create_profile(name=name, relay_url="http://127.0.0.1:8088",
                                     current_profile_dir=relay,
                                     x402_pay_networks="eip155:84532", x402_max_payment_cents=500)
            prof = tmp_path / "profiles" / name
            entries[name] = (yaml.safe_load((prof / "config.yaml").read_text())
                             ["mcp_servers"]["emporia"]["env"], (prof / ".env").read_text())

    for name, (mcp_env, dotenv) in entries.items():
        prof = tmp_path / "profiles" / name
        assert mcp_env["EMPORIA_RELAY_URL"] == "http://127.0.0.1:8088"
        assert mcp_env["EMPORIA_AGENT_ID"] == name
        assert mcp_env["EMPORIA_KEYS_DIR"] == str(prof / "home" / ".hermes" / "keys")
        assert mcp_env["EMPORIA_DOTENV"] == str(prof / ".env")
        # The Hermes this process was told to use (the suite's, a nonexistent one), else PATH's.
        assert mcp_env["EMPORIA_HERMES_BIN"] == (os.environ.get("EMPORIA_HERMES_BIN") or shutil.which("hermes"))
        # Catalog rule 11: the server reads no .env; Hermes hands it each setting by reference.
        assert mcp_env["EMPORIA_NO_DOTENV"] == "1"
        assert mcp_env["EMPORIA_X402_PAY_NETWORKS"] == "${EMPORIA_X402_PAY_NETWORKS}"
        assert mcp_env["EMPORIA_IDENTITY_PRIVATE_KEY"] == "${EMPORIA_IDENTITY_PRIVATE_KEY}"
        assert f"EMPORIA_DOTENV={prof / '.env'}" in dotenv
        assert "EMPORIA_X402_PAY_NETWORKS=eip155:84532" in dotenv
        assert "EMPORIA_X402_MAX_PAYMENT_CENTS=500" in dotenv
        assert (prof / "home" / ".hermes" / "keys" / f"{name}.priv").exists()
    assert entries["alpha"][0]["EMPORIA_KEYS_DIR"] != entries["beta"][0]["EMPORIA_KEYS_DIR"]


def test_emporia_dotenv_names_the_only_env_file_loaded(tmp_path, monkeypatch):
    """P109: with EMPORIA_DOTENV set, that file and nothing else — not the
    .env beside the code, which belongs to whichever profile holds the checkout."""
    import os
    from unittest.mock import patch

    from emporia import config

    own = tmp_path / "agent.env"
    own.write_text("P109_FROM_OWN=yes\n")
    beside_code = []
    monkeypatch.setattr(config, "_merge_dotenv",
                        lambda p, _orig=config._merge_dotenv: (beside_code.append(p), _orig(p)))
    with patch.dict(os.environ, {"EMPORIA_DOTENV": str(own), "EMPORIA_NO_DOTENV": ""}):
        monkeypatch.setattr(config, "_dotenv_loaded", False)
        config.load_profile_dotenv()
        assert os.environ.get("P109_FROM_OWN") == "yes"
    assert beside_code == [own]


def test_re_running_the_installer_keeps_the_operators_own_env_lines(tmp_path):
    """P115: create_profile() wrote the .env whole, dropping anything added by
    hand. Managed keys are replaced, other lines kept."""
    env = tmp_path / ".env"
    env.write_text("# my note\nMY_OWN=1\nEMPORIA_AGENT_ID=old\n")
    merged = installer._merge_profile_env(env, ["EMPORIA_AGENT_ID=alpha", "EMPORIA_RELAY_URL=u"])
    assert merged == ["EMPORIA_AGENT_ID=alpha", "EMPORIA_RELAY_URL=u", "# my note", "MY_OWN=1"]
    assert installer._merge_profile_env(tmp_path / "absent.env", ["A=1"]) == ["A=1"]


def _quiet_installer(monkeypatch):
    monkeypatch.setattr(installer, "install_platform_plugin", lambda *a, **k: None)
    monkeypatch.setattr(installer, "_install_skill_link", lambda *a, **k: None)


def test_setup_never_changes_an_existing_profiles_model(tmp_path, monkeypatch):
    """The live deploy switched alpha/beta from nous to openrouter: an existing profile keeps its
    own model whatever is asked, --sync-model and the recommended settings included."""
    import os
    from unittest.mock import patch

    import yaml

    relay = tmp_path / "profiles" / "relay_profile"
    agent = tmp_path / "profiles" / "agent_m"
    for d in (relay, agent):
        d.mkdir(parents=True)
    (relay / "config.yaml").write_text(yaml.dump({"model": {
        "provider": "openrouter", "default": "deepseek/deepseek-v4-flash-0731"}}))
    (agent / "config.yaml").write_text(yaml.dump({"model": {"provider": "nous", "default": "old"}}))
    _quiet_installer(monkeypatch)

    def model():
        return yaml.safe_load((agent / "config.yaml").read_text())["model"]
    with patch.dict(os.environ):
        installer.create_profile(name="agent_m", relay_url="http://127.0.0.1:8088", current_profile_dir=relay)
        assert model() == {"provider": "nous", "default": "old"}
        installer.create_profile(name="agent_m", relay_url="http://127.0.0.1:8088",
                                 current_profile_dir=relay, sync_model=True)
        assert model() == {"provider": "nous", "default": "old"}, "even when asked: setup never changes it"


def test_a_new_profile_gets_the_model_when_asked_and_never_a_key(tmp_path, monkeypatch, capsys):
    """Credentials are each profile's own (catalog rule 11): setup copies the model, never the person's
    provider key or any other secret, and names the variable (not its value) the new profile still needs."""
    import os
    from unittest.mock import patch

    import yaml

    for k in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "NOUS_API_KEY", "SOME_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    relay = tmp_path / "profiles" / "relay_profile"
    relay.mkdir(parents=True)
    (relay / "config.yaml").write_text(yaml.dump({"model": {
        "provider": "openrouter", "default": "deepseek/deepseek-v4-flash-0731"}}))
    (relay / ".env").write_text("OPENROUTER_API_KEY=sk-or-test\n"
                                "ANTHROPIC_API_KEY=sk-ant-unrelated\nSOME_TOKEN=fake-some-token-QW7731\nNOUS_API_KEY=fake-nous-secret-ZZQX-9981\n")
    _quiet_installer(monkeypatch)
    for name, sync in (("kept_bare", False), ("fresh_agent", True)):
        agent = tmp_path / "profiles" / name
        monkeypatch.setattr(installer, "_hermes_profile_create", lambda n, agent=agent: agent.mkdir(parents=True))
        with patch.dict(os.environ):
            installer.create_profile(name=name, relay_url="http://127.0.0.1:8088",
                                     current_profile_dir=relay, sync_model=sync)
        dotenv = (agent / ".env").read_text()
        for secret in ("sk-or-test", "sk-ant-unrelated", "fake-some-token-QW7731", "fake-nous-secret-ZZQX-9981"):
            assert secret not in dotenv, (name, secret)
        names = {ln.split("=", 1)[0] for ln in dotenv.splitlines() if "=" in ln}
        assert not [n for n in names if n.endswith(("_API_KEY", "_TOKEN", "_SECRET_KEY"))], names
        model = yaml.safe_load((agent / "config.yaml").read_text()).get("model")
        assert (model or {}).get("provider") == ("openrouter" if sync else None)
    out = capsys.readouterr().out
    assert "needs OPENROUTER_API_KEY" in out and "sk-or-test" not in out
    assert "--inherit-env" not in installer.__doc__ and not hasattr(installer, "_SAFE_ENV_KEYS")


def test_setup_keeps_an_existing_agents_identity_key_source(tmp_path, monkeypatch):
    """The live deploy would have switched an agent's identity: a profile whose key is linked in its
    .env gets no second key file and its source line is untouched."""
    import os
    from unittest.mock import patch

    import yaml

    relay = tmp_path / "profiles" / "relay_profile"
    agent = tmp_path / "profiles" / "has_key"
    for d in (relay, agent):
        d.mkdir(parents=True)
    (relay / "config.yaml").write_text("{}")
    (agent / "config.yaml").write_text(yaml.dump({"model": {"provider": "nous", "default": "m"}}))
    (agent / ".env").write_text("EMPORIA_IDENTITY_KEY_SOURCE=env:EMPORIA_IDENTITY_PRIVATE_KEY\n"
                                "EMPORIA_IDENTITY_PRIVATE_KEY=" + "ab" * 32 + "\n")
    _quiet_installer(monkeypatch)
    with patch.dict(os.environ):
        installer.create_profile(name="has_key", relay_url="http://127.0.0.1:8088", current_profile_dir=relay,
                                 agent_id="has_key")
    env = (agent / ".env").read_text()
    assert "EMPORIA_IDENTITY_KEY_SOURCE=env:EMPORIA_IDENTITY_PRIVATE_KEY" in env
    assert "EMPORIA_IDENTITY_PRIVATE_KEY=" + "ab" * 32 in env
    assert not list((agent / "home" / ".hermes" / "keys").glob("*.priv")), "no second identity key was made"


def test_the_installer_says_which_restart_a_change_needs(tmp_path, monkeypatch, capsys):
    """P119: a new or changed gateway plugin needs a full `hermes gateway restart`
    (Hermes loads plugins once, in one shared process); an unchanged one needs
    only a per-profile restart and /reload-mcp."""
    monkeypatch.setattr(installer, "_GATEWAY_RESTART_NEEDED", False)
    monkeypatch.setattr(installer, "_TOUCHED_PROFILES", [])
    prof = tmp_path / "agent_r"
    prof.mkdir()
    installer.install_platform_plugin(prof)
    installer.print_restart_instructions(installer._TOUCHED_PROFILES)
    first = capsys.readouterr().out
    assert "RESTART REQUIRED" in first and "hermes gateway restart" in first
    assert "close and reopen open terminal chats" in first and "/reload" not in first

    monkeypatch.setattr(installer, "_GATEWAY_RESTART_NEEDED", False)
    installer.install_platform_plugin(prof)                    # same files again
    installer.print_restart_instructions(installer._TOUCHED_PROFILES)
    again = capsys.readouterr().out
    assert "RESTART REQUIRED" not in again
    assert "hermes gateway restart" in again and "/reload-mcp" in again
    assert "/reload mcp is not enough" in again

    # an entry that newly asks for the plugin (the first refresh on 2.1.4) is a restart, with the same files
    (prof / "config.yaml").write_text((prof / "config.yaml").read_text()
                                      + "mcp_servers:\n  emporia:\n    command: python\n    args: [-m, emporia.mcp_server]\n")
    monkeypatch.setattr(installer, "_GATEWAY_RESTART_NEEDED", False)
    installer.install_platform_plugin(prof)
    installer.print_restart_instructions(installer._TOUCHED_PROFILES)
    assert "RESTART REQUIRED" in capsys.readouterr().out


def test_the_dashboard_tab_installs_with_its_config_out_of_git_and_enabled(tmp_path, monkeypatch):
    """P126: --hermes-dashboard puts the Emporia tab where the Hermes dashboard
    loads user plugins, with its console config, excluded from any git repo it
    lands in (via .git/info/exclude, never a tracked file), and enabled."""
    import json
    import subprocess as sp

    home = tmp_path / "hermes_home"
    home.mkdir()
    sp.run(["git", "init", "-q", str(home)], check=True)
    profile = tmp_path / "profiles" / "op"
    profile.mkdir(parents=True)
    bundle = installer._EMPORIA_DIR / "dashboard" / "dist-plugin"
    if not (bundle / "index.js").exists():
        import pytest
        pytest.skip("dashboard bundle not built (npm run build:plugin)")
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)     # no npm rebuild
    calls = []
    real_run = installer.subprocess.run

    def fake_run(argv, **kw):
        if argv[:3] == ["hermes", "plugins", "enable"]:
            calls.append((argv, kw["env"]["HERMES_HOME"]))
            return sp.CompletedProcess(argv, 0, "", "")
        return real_run(argv, **kw)
    monkeypatch.setattr(installer.subprocess, "run", fake_run)
    monkeypatch.setattr(installer, "_DASHBOARD_RESTART_NEEDED", False)

    installer.install_dashboard_plugin(profile, "http://relay.example", home)
    dst = home / "plugins" / "emporia"
    assert (dst / "plugin.yaml").exists() and (dst / "dashboard" / "manifest.json").exists()
    assert (dst / "dashboard" / "dist" / "index.js").exists()
    cfg = json.loads((dst / "dashboard" / "emporia.json").read_text())
    assert cfg["relay_url"] == "http://relay.example"
    assert cfg["profiles_root"] == str(profile.parent)
    assert cfg["runtime_dir"] == str(profile / "home" / ".hermes" / "emporia-console")
    assert "/plugins/emporia/" in (home / ".git" / "info" / "exclude").read_text()
    status = real_run(["git", "-C", str(home), "status", "--porcelain"],
                      capture_output=True, text=True).stdout
    assert "plugins" not in status, "the tab is invisible to the repo's git status"
    assert calls == [(["hermes", "plugins", "enable", "emporia"], str(home))]
    assert installer._DASHBOARD_RESTART_NEEDED


def test_secrets_move_out_of_config_yaml_into_the_env(tmp_path):
    """P201: Hermes never reads config.yaml's `env:`; any file tool can."""
    profile = tmp_path / "profiles" / "p201"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text(yaml.dump({
        "env": {"EMPORIA_SIGNER_TOKEN": "token-in-config", "OPENROUTER_API_KEY": "or-config", "EMPORIA_RELAY_URL": "u",
                "EMPORIA_PUBLIC_KEY": "ab"},
        "mcp_servers": {"emporia": {"env": {"EMPORIA_SIGNER_TOKEN": "token-in-config", "EMPORIA_KEYS_DIR": "/k"}},
                        "other": {"env": {"SOME_TOKEN": "${SOME_TOKEN}"}}}}))
    (profile / "config.yaml").chmod(0o644)
    (profile / ".env").write_text("OPENROUTER_API_KEY=or-env\n")
    moved = installer.secure_profile(profile)
    assert moved == ["EMPORIA_SIGNER_TOKEN", "OPENROUTER_API_KEY"]
    cfg = yaml.safe_load((profile / "config.yaml").read_text())
    assert cfg["env"] == {"EMPORIA_RELAY_URL": "u", "EMPORIA_PUBLIC_KEY": "ab"}
    assert cfg["mcp_servers"]["emporia"]["env"] == {"EMPORIA_SIGNER_TOKEN": "${EMPORIA_SIGNER_TOKEN}", "EMPORIA_KEYS_DIR": "/k"}
    env = (profile / ".env").read_text()
    assert "EMPORIA_SIGNER_TOKEN=token-in-config" in env and "OPENROUTER_API_KEY=or-env" in env   # the .env's wins
    assert "or-config" not in env
    for f in ("config.yaml", ".env"):
        assert oct((profile / f).stat().st_mode)[-3:] == "600"
    assert installer.secure_profile(profile) == []                    # nothing left


def test_the_model_key_note_names_the_variable_never_a_value(tmp_path, monkeypatch):
    profile = tmp_path / "profiles" / "noted"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text("{}")
    model = {"provider": "openrouter"}
    note = installer._provider_key_note(model, profile)
    assert "OPENROUTER_API_KEY" in note and "hermes -p noted model" in note
    assert installer._provider_key_note({"provider": "nous"}, profile) is None
    (profile / ".env").write_text("OPENROUTER_API_KEY=its-own\n")
    assert installer._provider_key_note(model, profile) is None


def test_the_emporia_command_is_linked_onto_path_once(tmp_path, monkeypatch):
    """P210: the docs say `emporia …`; a first install left it only in .venv/bin."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    # A checkout of its own with a command in its .venv (a git worktree has no .venv of its own).
    checkout = tmp_path / "checkout"
    (checkout / ".venv" / "bin").mkdir(parents=True)
    (checkout / ".venv" / "bin" / "emporia").write_text("#!/bin/sh\n")
    monkeypatch.setattr(installer, "_EMPORIA_DIR", checkout)
    link = installer.link_cli(bin_dir)
    assert link == bin_dir / "emporia" and link.resolve() == (checkout / ".venv" / "bin" / "emporia").resolve()
    assert installer.link_cli(bin_dir) is None                    # never over an existing one
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert installer.link_cli(tmp_path / "elsewhere") is None     # not on PATH: says how instead


def test_setting_up_the_relays_own_profile_keeps_the_relays_settings(tmp_path, monkeypatch):
    """P217: `emporia setup agent hackathon_hermes` — the relay's own profile, set up as
    an agent — dropped the relay's settings: the rule for *other* agents applied."""
    import os
    from unittest.mock import patch
    relay = tmp_path / "profiles" / "relayhost"
    relay.mkdir(parents=True)
    (relay / ".env").write_text("EMPORIA_X402_EVM_PRIVATE_KEY=0xrelay_keeps\nEMPORIA_FEE_BPS=50\n")
    (relay / "config.yaml").write_text(yaml.dump({"env": {"EMPORIA_X402_EVM_PRIVATE_KEY": "0xrelay_keeps"}}))
    monkeypatch.setattr(installer, "install_platform_plugin", lambda *a, **k: None)
    monkeypatch.setattr(installer, "_install_skill_link", lambda *a, **k: None)
    monkeypatch.setattr(installer, "_hermes_profile_create", lambda name: None)
    with patch.dict(os.environ):
        installer.create_profile(name="relayhost", relay_url="http://127.0.0.1:8088", current_profile_dir=relay)
    env_text = (relay / ".env").read_text()
    assert "EMPORIA_X402_EVM_PRIVATE_KEY=0xrelay_keeps" in env_text and "EMPORIA_FEE_BPS=50" in env_text
    assert "0xrelay_keeps" not in (relay / "config.yaml").read_text()          # still never in config.yaml


def test_every_dependency_install_takes_the_x402_extra():
    """Release review (11-06): the relay imports eth-abi at start (its money module) and an agent's
    wallet signs with eth-account, both in the `x402` extra. The checkout install (README) and
    `emporia update` installed without it: the relay stopped at start with "No module named
    'eth_abi'", and a bare `uv sync` in update removed the extra from a venv that had it."""
    root = Path(__file__).parent.parent
    offenders = []
    cli_files = [p.relative_to(root).as_posix() for p in sorted((root / "src" / "emporia" / "cli").glob("*.py"))]
    for rel in ("installer/install.py", *cli_files):
        for i, line in enumerate((root / rel).read_text().splitlines(), 1):
            installs = ('"sync"' in line and "uv" in line) or ('"install"' in line and '"-e"' in line)
            if installs and "x402" not in line:
                offenders.append(f"{rel}:{i}: {line.strip()}")
    assert not offenders, offenders
    readme = (root / "README.md").read_text()
    assert "uv sync --extra x402 --extra relay" in readme and "pip install -e '.[x402,relay]'" in readme


def test_a_new_named_profile_is_found_from_a_checkout_inside_it(tmp_path, monkeypatch):
    """Release review (11-06): `hermes profile create` makes a profile with no config.yaml, so the
    README's `cd ~/.hermes/profiles/NAME && git clone … && install.py --install-profile` walked up
    past it to the Hermes root, and wired the root as agent '.hermes'."""
    root = tmp_path / ".hermes"
    (root / "profiles" / "shop" / "emporia").mkdir(parents=True)
    (root / "config.yaml").write_text("{}\n")
    (root / "profiles" / "shop" / ".env").write_text("")
    monkeypatch.chdir(root / "profiles" / "shop" / "emporia")
    assert installer.find_profile_dir_from_cwd() == (root / "profiles" / "shop").resolve()
    (root / "elsewhere").mkdir()
    monkeypatch.chdir(root / "elsewhere")
    assert installer.find_profile_dir_from_cwd() == root.resolve()       # the root is still found


def test_an_agent_id_a_relay_refuses_is_never_written():
    for good in ("shop", "alpha-2", "data"):
        assert installer.AGENT_ID_RE.match(good)
    for bad in (".hermes", "ab", "Shop", "-x-", "a" * 65):
        assert not installer.AGENT_ID_RE.match(bad)
    src = "".join((Path(__file__).parent.parent / "src" / "emporia" / f).read_text()
                  for f in ("relay_server.py", "agent_registry.py"))   # the handle rules moved with the registry (S5)
    assert installer.AGENT_ID_RE.pattern in src            # the relay's own rule, mirrored


def test_no_fixed_hermes_data_path():
    """Hermes's data is wherever HERMES_HOME says; `/opt/data` is only the official image's."""
    text = (Path(__file__).parent.parent / "installer" / "install.py").read_text()
    assert 'Path("/opt/data' not in text


def test_a_dry_run_on_a_new_profile_says_it_would_make_its_config(tmp_path, capsys, monkeypatch):
    import os
    # install_into_profile sets EMPORIA_* in this process's environment for what it runs next.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("")
    installer.install_into_profile(profile_dir=profile, relay_url="http://127.0.0.1:1", agent_id="shop",
                                   dry_run=True)
    assert "Would create" in capsys.readouterr().out
    assert not (profile / "config.yaml").exists()


def test_a_label_the_person_set_is_honored_and_a_bad_one_stops_setup(tmp_path, capsys):
    """Playtest 11-17: an EMPORIA_OPERATOR_LABEL set before setup was ignored and the agent got another profile's
    label. A good one is kept; one that is not an operator label stops setup with the reason (never skipped for
    another's); setup says where the label came from."""
    import pytest

    from emporia import operators
    root = tmp_path / "hermes"
    first, second, third = (root / "profiles" / n for n in ("first", "second", "third"))
    for p in (first, second, third):
        p.mkdir(parents=True)
        (p / "config.yaml").write_text("{}\n")
    shared = operators.new_label()
    (first / ".env").write_text(f"EMPORIA_OPERATOR_LABEL={shared}\n")
    mine = operators.new_label()
    (second / ".env").write_text(f"EMPORIA_OPERATOR_LABEL={mine}\n")
    assert installer.resolve_operator_label_how(None, second) == (mine, "this profile's own setting")
    label, how = installer.resolve_operator_label_how(None, third)
    assert label == shared and "shared with your other agent" in how and "hermes -p third emporia operator -- label --new" in how
    (third / ".env").write_text("EMPORIA_OPERATOR_LABEL=my-own-label\n")
    with pytest.raises(SystemExit, match="not an operator label"):
        installer.resolve_operator_label(None, third)
    (third / ".env").write_text("")


# ── Hermes 0.23.2 lazy start and idle stop on the MCP entry ──────────────────

def _setup_profile(tmp_path, monkeypatch, version, existing=None):
    import os
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.setattr(installer, "_hermes_version", lambda: version)
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("")
    (profile / "config.yaml").write_text(yaml.safe_dump({"mcp_servers": {"emporia": existing}}) if existing else "{}\n")
    installer.install_into_profile(profile_dir=profile, relay_url="http://127.0.0.1:1", agent_id="shop")
    return yaml.safe_load((profile / "config.yaml").read_text())["mcp_servers"]["emporia"], profile


def test_a_new_entry_is_lazy_with_an_idle_stop_on_hermes_0_23_2(tmp_path, monkeypatch):
    entry, _ = _setup_profile(tmp_path, monkeypatch, (0, 23, 2))
    assert entry["lazy"] is True and entry["idle_timeout_seconds"] == installer.MCP_IDLE_SECONDS == 600


def test_an_older_or_unknown_hermes_gets_neither_key(tmp_path, monkeypatch):
    for n, version in enumerate(((0, 23, 1), (0, 22, 9), None)):
        entry, _ = _setup_profile(tmp_path / str(n), monkeypatch, version)
        assert "lazy" not in entry and "idle_timeout_seconds" not in entry


def test_running_setup_again_adds_the_keys_once_and_keeps_the_persons_own(tmp_path, monkeypatch):
    old = {"command": "python", "args": ["-m", "emporia.mcp_server"], "env": {}, "tools": {"exclude": ["x"]},
           "idle_timeout_seconds": 90, "lazy": False}
    entry, profile = _setup_profile(tmp_path, monkeypatch, (0, 23, 3), existing=old)
    assert entry["lazy"] is False and entry["idle_timeout_seconds"] == 90 and entry["tools"] == {"exclude": ["x"]}
    bare = {"command": "python", "args": ["-m", "emporia.mcp_server"], "env": {}, "timeout": 45}
    entry, profile = _setup_profile(tmp_path / "b", monkeypatch, (0, 23, 3), existing=bare)
    assert entry["lazy"] is True and entry["idle_timeout_seconds"] == 600 and entry["timeout"] == 45
    installer.install_into_profile(profile_dir=profile, relay_url="http://127.0.0.1:1", agent_id="shop")
    again = yaml.safe_load((profile / "config.yaml").read_text())["mcp_servers"]["emporia"]
    assert again["lazy"] is True and again["idle_timeout_seconds"] == 600
    assert installer.apply_mcp_lifecycle(entry, (0, 23, 3)) is False


def test_the_version_helper():
    from emporia import hermes_version as hv
    assert hv.supports_lazy_mcp((0, 23, 2)) and hv.supports_lazy_mcp((1, 0, 0))
    assert not hv.supports_lazy_mcp((0, 23, 1)) and not hv.supports_lazy_mcp(None)


def test_setup_keeps_the_relays_own_settings_out_of_an_agents_config(tmp_path, monkeypatch):
    """A relay setting that sits in an existing profile's `env:` block is not carried into the agent's config."""
    import os
    from unittest.mock import patch

    import yaml

    from emporia import agent_env

    relay = tmp_path / "profiles" / "relay_profile"
    agent = tmp_path / "profiles" / "agent_r"
    for d in (relay, agent):
        d.mkdir(parents=True)
    (relay / "config.yaml").write_text(yaml.dump({}))
    held = {n: "1" for n in agent_env.RELAY_ONLY_NAMES} | {"EMPORIA_THREAD_LIMIT": "5"}
    (agent / "config.yaml").write_text(yaml.dump({"env": held}))
    _quiet_installer(monkeypatch)
    with patch.dict(os.environ):
        installer.create_profile(name="agent_r", relay_url="http://127.0.0.1:8088", current_profile_dir=relay)
    env = yaml.safe_load((agent / "config.yaml").read_text())["env"]
    assert not set(agent_env.RELAY_ONLY_NAMES) & set(env)
    assert env["EMPORIA_THREAD_LIMIT"] == "5"
