"""Every secret-named Emporia setting the code reads is declared `password: true` in the plugin manifest.

Hermes (1.0.0 and later) strips from an agent's terminal and code children every env name a profile's platform plugins
declare as a password (`terminal_backends.local_env_policy`, `hermes_cli.config.platform_manifest_secret_scan`), so a
key held in the environment never reaches the agent's shell. A secret setting added later and left out of
`plugin.yaml` would reach it silently: this test fails first.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "hermes_plugin" / "emporia" / "plugin.yaml"

#: Hermes's own secret suffixes (`hermes_cli.config.PLATFORM_SECRET_ENV_SUFFIXES`), plus private keys and phrases.
SECRET_NAME = re.compile(r"^EMPORIA_[A-Z0-9_]*(PRIVATE_KEY|_TOKEN|_SECRET|_PASSWORD|_JSON|_KEY|_KEYS|_PHRASE)$")

#: Secret-shaped names that are not an agent profile's secret, each with its reason.
NOT_A_PROFILE_SECRET = {
    "EMPORIA_TEMPO_TOKEN": "the accepted stablecoin's contract address, public",
    "EMPORIA_ALLOW_HOT_OPERATOR_KEY": "a retired on/off switch, no key",
    "EMPORIA_OPERATOR_PRIVATE_KEY": "retired with escrow; it lived in a relay's settings, never a profile's (agent_env.RETIRED_NAMES)",
    "EMPORIA_TESTNET_STRIPE_KEY": "retired (agent_env.RETIRED_NAMES)",
    "EMPORIA_TESTNET_PAYER_KEY": "scripts/testnet.py's payer, a developer's own shell, never a profile",
}


def _read_names() -> set[str]:
    names: set[str] = set()
    for base in ("src", "hermes_plugin"):
        for path in (ROOT / base).rglob("*.py"):
            names.update(re.findall(r"[\"'](EMPORIA_[A-Z0-9_]+)[\"']", path.read_text(encoding="utf-8")))
    return {n for n in names if SECRET_NAME.match(n)}


def _declared_passwords() -> set[str]:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    out = set()
    for entry in [*(manifest.get("requires_env") or []), *(manifest.get("optional_env") or [])]:
        if isinstance(entry, dict) and entry.get("name") and (entry.get("password") or entry.get("secret")):
            out.add(entry["name"])
    return out


def test_every_secret_setting_is_declared_a_password_so_hermes_strips_it_from_agent_shells():
    missing = sorted(_read_names() - _declared_passwords() - set(NOT_A_PROFILE_SECRET))
    assert not missing, f"declare these in plugin.yaml optional_env with password: true (or list why not): {missing}"


def test_the_exceptions_are_still_read_and_still_secret_shaped():
    read = _read_names()
    stale = sorted(n for n in NOT_A_PROFILE_SECRET if n not in read)
    assert not stale, f"no longer read by the code: drop from NOT_A_PROFILE_SECRET: {stale}"


def test_no_declared_password_category_keeps_hermes_from_reading_it():
    """Hermes strips a declared password only when its category is messaging (the default when none is given)."""
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    odd = [e["name"] for e in manifest.get("optional_env") or []
           if isinstance(e, dict) and e.get("password") and (e.get("category") or "messaging") != "messaging"]
    assert not odd, odd
