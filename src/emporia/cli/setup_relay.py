"""`emporia setup relay`, `setup log` and `setup dashboard`."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path
from emporia import hermes_layout
from emporia.cli.common import _TTY, ask, choose, choose_many, choose_setting, heading, installer, profile_dir, profiles_root, prompt, relay_url, this_profile, wizard, wizard_commit


#: Money on Base Sepolia: x402 payments only, paid agent to agent; the relay holds nothing.
_BASE_SEPOLIA = {
    "EMPORIA_X402_ENABLED": "1",
    "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.payai.network",
    "EMPORIA_X402_NETWORKS": "eip155:84532",
    "EMPORIA_X402_ASSET_EIP155_84532": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    "EMPORIA_X402_EXTRA_EIP155_84532": '{"name":"USDC","version":"2"}',
    "EMPORIA_X402_RPC_EIP155_84532": "https://sepolia.base.org",
}


#: Escrow holds, only on their own opt-in (`--escrow`, or yes to the escrow question): the
#: relay's operator key then captures or voids each hold, so the relay has a say in who gets paid.
_BASE_SEPOLIA_ESCROW = {
    "EMPORIA_ESCROW_NETWORK": "eip155:84532",
    "EMPORIA_ESCROW_RPC_URL": "https://sepolia.base.org",
    "EMPORIA_ESCROW_CONTRACT": "0xf96815976523E00e65Be8f34cA5e64b4f41EB19c",
    "EMPORIA_ESCROW_COLLECTOR": "0x8612dfdc421f80336cd14E8EF9cb1E765dB5ab88",
    "EMPORIA_OPERATOR_SIGNER": "env",
}


#: Escrow turned off: the settings that make `escrow_chain.load_config` find none.
_ESCROW_OFF = {"EMPORIA_ESCROW_NETWORK": ""}


_FEE_ADDRESS_RE = r"0x[0-9a-fA-F]{40}"


def _ask_fee_address(given: str, current: str) -> str | None:
    """The relay's fee address: '' for no fee (the recommended answer), else a 0x address.
    `given`: --fee-receiver. Without a terminal, the current setting stays. None: not an address."""
    if given:
        return given if re.fullmatch(_FEE_ADDRESS_RE, given) else None
    if not _TTY:
        return current
    # A re-run keeps what is set: with a fee address already there, Enter keeps the fee.
    if choose_setting("relay_fee", default=1 if current else None) == "none":
        return ""
    for _ in range(3):
        fee = prompt("Fee address (0x…, a wallet you control; blank: no fee)", current).strip()
        if not fee or re.fullmatch(_FEE_ADDRESS_RE, fee):
            return fee
        print("  Not an address (0x and 40 hex). Blank for no fee.")
    return None


ESCROW_OFF_MESSAGE = ("--escrow is refused: escrow is off in 2.1. With escrow the relay's operator key decides "
                      "who is paid at settlement, and the relay never decides who gets paid. Payments go "
                      "straight to the payee (x402). --no-escrow is harmless; older holds can still be "
                      "reclaimed by their payer.")


def _ask_escrow(given: bool | None) -> bool | None:
    """Escrow is off in 2.1, so nothing is asked and nothing is turned on: False when --no-escrow
    (clears the settings), None otherwise (what is set stays as it is, and the relay ignores it)."""
    return False if given is False else None


def _money_settings(fee: str, escrow: bool | None, env: dict[str, str]) -> dict[str, str]:
    """What money writes: the x402 preset, the fee address ('' clears one that is set), and the
    escrow settings only when escrow was chosen (cleared when it was turned down)."""
    out = dict(_BASE_SEPOLIA)
    if fee or env.get("EMPORIA_FEE_ADDRESS"):
        out["EMPORIA_FEE_ADDRESS"] = fee
    if escrow:
        out.update(_BASE_SEPOLIA_ESCROW)
    elif escrow is False and env.get("EMPORIA_ESCROW_NETWORK"):
        out.update(_ESCROW_OFF)
    return out


def _extra_networks(names: list[str], facilitator: str) -> dict[str, str]:
    """P160: settings that add a testnet beside the base preset. Solana needs
    the facilitator's fee payer, read from its /supported list (public)."""
    import re

    import httpx

    from emporia.networks import NETWORKS, resolve
    updates: dict[str, str] = {}
    for name in names:
        net = resolve(name)
        if net == "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1":
            kinds = httpx.get(f"{facilitator.rstrip('/')}/supported", timeout=15).json().get("kinds") or []
            fee_payer = next(((k.get("extra") or {}).get("feePayer") for k in kinds
                              if k.get("network") == net and k.get("scheme") == "exact"), None)
            if not fee_payer:
                raise ValueError(f"the facilitator {facilitator} does not offer Solana devnet")
            suffix = re.sub(r"[:-]", "_", net.upper())
            updates[f"EMPORIA_X402_ASSET_{suffix}"] = NETWORKS[net].usdc
            updates[f"EMPORIA_X402_EXTRA_{suffix}"] = json.dumps({"feePayer": fee_payer})
            updates["EMPORIA_X402_NETWORKS"] = ",".join(
                [*_BASE_SEPOLIA["EMPORIA_X402_NETWORKS"].split(","), net])
        elif net == "eip155:42431":
            updates["EMPORIA_TEMPO_NETWORK"] = net
            updates["EMPORIA_TEMPO_TOKEN"] = NETWORKS[net].usdc
        else:
            raise ValueError(f"no testnet preset for {name!r} — choose solana-devnet or tempo-moderato")
    return updates


def merge_env_file(path: Path, updates: dict[str, str]) -> list[str]:
    """Set `updates` in a .env, keeping every other line as it was. Returns the
    keys whose value changed. A dated 0600 backup is kept beside it first.

    Catalog rule 11: a Hermes profile's .env is Hermes's, and is changed through Hermes
    (emporia.profile_env), under Hermes's own lock; no copy of it is made, since a
    backup of a .env is one more file holding its keys."""
    from emporia import profile_env
    if profile_env.through_hermes(path):
        changed = profile_env.update(path, updates)
        if changed:
            _signer_follows(path, {k: updates[k] for k in changed})
        return changed
    lines = path.read_text().splitlines() if path.exists() else []
    changed, seen = [], set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in updates:
            seen.add(key)
            if line != f"{key}={updates[key]}":
                lines[i] = f"{key}={updates[key]}"
                changed.append(key)
    for key, value in updates.items():
        if key not in seen:
            lines.append(f"{key}={value}")
            changed.append(key)
    if changed:
        if path.exists():
            # P165: <dir>/.env-backups/<time>/.env — a file named .env, which
            # Hermes's tools refuse to read, since a .env may now hold keys.
            folder = path.parent / ".env-backups" / time.strftime("%Y%m%dT%H%M%S")
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup = folder / ".env"
            backup.write_bytes(path.read_bytes())
            backup.chmod(0o600)
        path.write_text("\n".join(lines) + "\n")
        path.chmod(0o600)
        _signer_follows(path, {k: updates[k] for k in changed})
    return changed


def _signer_follows(path: Path, changed: dict[str, str]) -> None:
    """P293: an agent behind a signer is held to the signer's copy of its rules
    (home, backups, the relays it may visit, payout addresses). When a person
    changes them in its profile, the signer's copy follows — here, if this user
    can write the signer's folder (practice mode); otherwise it says what to run."""
    from emporia import signer
    names = {k: v for k, v in changed.items() if k in signer.SIGNING_POLICY}
    if not names or path.name != ".env" or not (path.parent / "config.yaml").exists():
        return
    agent = path.parent.name
    try:
        held = (signer.agent_dir(agent) / "policy.json").exists()
    except OSError:
        held = False
    from emporia import profile_env
    behind = "EMPORIA_SIGNER_URL" in profile_env.read(path)
    if not behind:
        return
    if held:
        try:
            env = dict(signer.policy(agent).get("env", {}))
            env.update(names)
            signer.save_policy(agent, env)
            print(f"  The signer holds {agent}'s rules too: {', '.join(names)} changed there.")
            return
        except OSError:
            pass
    sets = " ".join(f"set {k} {v!r}" for k, v in names.items())
    print(f"  {agent} is behind a signer apart from this user: change it there too — "
          f"docker compose run --rm admin policy {agent} {sets}")


@wizard
def cmd_setup_relay(args: argparse.Namespace) -> int:
    """This machine's relay: x402 payments on Base Sepolia, paid agent to agent, and
    an optional fee address (blank: no fee). Escrow holds and the operator key that
    captures or voids them are off in 2.1 (--escrow is refused). Every value written is public (contract and token addresses, URLs,
    your fee address); the operator key goes to its own 0600 file, never the .env."""
    from emporia import operator_signer

    me = this_profile()
    if me is None:
        print("setup relay: run it from the relay profile's emporia checkout")
        return 1
    if args.preset != "base-sepolia":
        print("setup relay: the only preset so far is base-sepolia (testnet)")
        return 1
    env_path = me / ".env"
    env = installer().harvest_env(me) if env_path.exists() else {}
    heading("Relay payments", "USDC over x402 on Base Sepolia: each payment goes straight from the payer to the "
            f"payee, through the facilitator {_BASE_SEPOLIA['EMPORIA_X402_FACILITATOR_URL']}; the relay holds nothing.")
    extra: dict[str, str] = {}
    if not args.with_networks and not args.yes and _TTY:
        args.with_networks = ",".join(choose_many(
            "Base Sepolia (USDC over x402) is always set up. Also take payments on (optional; none is fine "
            "for testing):",
            [("solana-devnet", "Solana devnet — USDC, fees paid by the facilitator"),
             ("tempo-moderato", "Tempo Moderato — stablecoin straight to the payee")], set()))
    if args.with_networks:
        try:
            extra = _extra_networks([n for n in args.with_networks.split(",") if n.strip()],
                                    _BASE_SEPOLIA["EMPORIA_X402_FACILITATOR_URL"])
        except Exception as e:  # noqa: BLE001
            print(f"setup relay: {e}")
            return 1
    fee = _ask_fee_address(args.fee_receiver, env.get("EMPORIA_FEE_ADDRESS") or os.getenv("EMPORIA_FEE_ADDRESS", ""))
    if fee is None:
        print("setup relay: --fee-receiver is not an address (0x and 40 hex); leave it out for no fee")
        return 1
    escrow = _ask_escrow(getattr(args, "escrow", None))
    if escrow and not fee:
        print("setup relay: escrow holds need a fee address (the escrow contract pays its fee there) — "
              "give --fee-receiver 0x…, or leave escrow off")
        return 1
    updates = {**_money_settings(fee, escrow, env), **extra}
    address = None
    if escrow:
        try:
            signer = operator_signer.load_operator_signer("eip155:84532")
            address, made = signer.address, False
        except Exception:  # noqa: BLE001 — no key yet
            address, made = None, True
        if made:
            if not ask("No operator key yet. Create one (it captures and voids escrow holds, and pays gas)?", True):
                return 1
            wizard_commit()    # P213: a key is made once
            address = operator_signer.generate_key()
            print(f"  operator key created: {operator_signer.key_path()} (0600), address {address}")
        updates["EMPORIA_OPERATOR_ADDRESS"] = address
    print(f"  Will set in {env_path}:")
    for k, v in updates.items():
        print(f"    {k}={v}" if v else f"    {k} (cleared)")
    if not args.yes and not ask("Write these?", True):
        return 1
    wizard_commit()
    changed = merge_env_file(env_path, updates)
    print(f"  {len(changed)} setting(s) changed" + (" (backup beside it)" if changed else ""))
    print(f"  Fee: {f'to {fee}' if fee else 'none (the card says fee 0)'}. "
          "Escrow: off in 2.1 (paid directly; the relay ignores any escrow settings).")
    if address:
        print(f"  Fund the operator {address} with a little Base Sepolia ETH for gas.")
    print("  Restart the relay: emporia relay restart")
    return 0


# ─── P258: the transparency log ──────────────────────────────────────────────

_LOG_ABOUT = ("A public, append-only record of what this relay recorded and when — key changes, posts, "
              "moves, payments (private things only as fingerprints). Anyone can check the relay "
              "never rewrote it. About 0.35 KB a record; a relay already in use logs everything it holds on "
              "its first run.")


def _log_setting(env: dict[str, str]) -> bool:
    return env.get("EMPORIA_TRANSPARENCY_LOG", "off").strip().lower() not in ("0", "off", "false", "no")


def _choose_log(now: bool = False, set_off: bool = False) -> bool:
    """On is recommended and the default, unless the operator already set it off."""
    return choose("Transparency log:", [
        ("on", "On (recommended) — keep it: agents and linked relays check this relay never rewrote what it recorded"),
        ("off", "Off — no log; turned on later, it logs everything the relay holds by then"),
    ], 1 if (not now and set_off) else 0) == "on"


def cmd_setup_log(args: argparse.Namespace) -> int:
    """`emporia setup log [on|off]`: whether this machine's relay keeps a transparency log."""
    me = this_profile()
    if me is None:
        print("setup log: run it from the relay profile's emporia checkout")
        return 1
    env_path = me / ".env"
    now = _log_setting(installer().harvest_env(me) if env_path.exists() else {})
    heading("Transparency log", _LOG_ABOUT)
    print(f"  Now: {'on' if now else 'off'}")
    if args.state:
        on = args.state == "on"
    elif _TTY:
        on = _choose_log(now, set_off=not now and "EMPORIA_TRANSPARENCY_LOG" in (
            installer().harvest_env(me) if env_path.exists() else {}))
    else:
        print("setup log: on or off")
        return 1
    if on == now and env_path.exists() and "EMPORIA_TRANSPARENCY_LOG" in installer().harvest_env(me):
        print("  Nothing to change.")
        return 0
    wizard_commit()
    merge_env_file(env_path, {"EMPORIA_TRANSPARENCY_LOG": "on" if on else "off"})
    print(f"  Transparency log {'on' if on else 'off'} in {env_path}. Restart the relay: emporia relay restart")
    if not on:
        print("  What is already in the log stays; turned on again, it logs what it missed.")
    return 0


def cmd_setup_dashboard(args: argparse.Namespace) -> int:
    """P295: the Emporia tab is part of each agent profile's plugin. This refreshes
    that plugin and the tab's settings for one agent and says how to open it. It
    never places the plugin in a profile that is not an Emporia agent (the Hermes
    root of a machine whose agents are named profiles stays as it is)."""
    name = args.name or (hermes_layout.name_of(this_profile()) if this_profile() else "")
    profile = profile_dir(name) if name else None
    if profile is None or not any(p == profile for p, _ in _agent_profiles(profiles_root())):
        print(f"setup dashboard: {name or 'this profile'!r} is not an Emporia agent. The tab comes with an "
              "agent's plugin: `emporia setup agent NAME` (or `hermes emporia setup`), then "
              "`hermes -p NAME dashboard`.")
        return 1
    inst = installer()
    if not inst.from_catalog():
        inst.install_platform_plugin(profile)
    else:
        env = _mcp_env(profile)
        inst.write_tab_settings(profile, profile, env.get("EMPORIA_RELAY_URL") or relay_url())
    print(f"  The Emporia tab: hermes -p {hermes_layout.name_of(profile)} dashboard, then the Emporia tab.")
    inst.print_restart_instructions([])
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.update import _mcp_env
