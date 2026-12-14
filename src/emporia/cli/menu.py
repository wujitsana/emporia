"""The bare `emporia` menu and the setup overview."""

from __future__ import annotations

import argparse
import os
from emporia import profile_paths
from emporia import hermes_layout, spend_limits
from emporia.cli.common import Cancelled, _TTY, choose, health, installer, profiles_root, relay_url, this_profile


# ─── entry ───────────────────────────────────────────────────────────────────

def cmd_menu(args: argparse.Namespace) -> int:
    """`emporia` with nothing after it: what to do, by number (P161)."""
    if not _TTY:
        build_parser().print_help()
        return 2
    h = health()
    print(f"Emporia — relay {relay_url()} {'answering' if h else 'not answering'}")
    while True:
        what = choose("\nWhat would you like to do?", [
            ("doctor", "Check everything (read-only)"),
            ("agent", "Set up or repair an agent"),
            ("wallet", "An agent's wallets"),
            ("role", "An agent's role: marketplace, developer or both (what its tools may reach)"),
            ("identity", "Where an agent's identity keys are kept (files, 1Password, …)"),
            ("relay-setup", "Set up this machine's relay (x402 payments, optional fee)"),
            ("log", "The relay's transparency log: on or off"),
            ("relay", "Start, stop or inspect the relay"),
            ("signer", "The signer: wallet keys apart from the agents (optional on testnet, needed for real money)"),
            ("dashboard", "The Emporia tab in the Hermes dashboard"),
            ("quit", "Quit"),
        ])
        if what == "quit":
            return 0
        argv = {"doctor": ["doctor"], "agent": ["setup", "agent"], "wallet": ["wallet"],
                "identity": ["identity"], "role": ["role"],
                "relay-setup": ["setup", "relay"], "signer": ["signer"],
                "dashboard": ["setup", "dashboard"], "log": ["setup", "log"]}.get(what)
        if what == "relay":
            argv = ["relay", choose("Relay:", [(a, a) for a in ("status", "start", "stop", "logs")]
                                    + [("host", "host — a relay for other machines, in Docker behind https"),
                                       ("links", "links — the relays this one is linked to"),
                                       ("config", "config — every setting of this relay, to see or change"),
                                       ("overview", "overview — its settings and activity")])]
        sub = build_parser().parse_args(argv)
        try:
            sub.func(sub)
        except Cancelled:             # P212: Esc in a step brings you back here
            print("  Back to the menu.")


def setup_overview() -> None:
    """Every component, its state, what it is for, and how to set it up (P169).
    Reads only; never prints a secret."""
    from emporia import relay_default
    from emporia.networks import label
    if not relay_default.resolve(os.getenv("EMPORIA_RELAY_URL")) and not list(_agent_profiles(profiles_root())):
        print("Nothing is set up here yet.\n"
              "  Try it first:  emporia quickstart\n"
              "  Make an agent: hermes emporia setup   (from a checkout: emporia setup agent NAME)\n"
              "  Run a relay:   emporia relay start (this machine) · emporia relay host (for others)")
        return
    inst = installer()
    me = this_profile()
    relay_env = inst.harvest_env(me) if me and (me / ".env").exists() else {}
    h = health() or {}

    def line(state: str, name: str, detail: str, how: str = "") -> None:
        print(f"  {state} {name:<23} {detail}" + (f"\n      → {how}" if how else ""))

    print("This machine's relay")
    line("✓" if h else "✗", "Relay", f"answering at {relay_url()}" if h else "not answering", "" if h else "emporia relay start")
    nets = h.get("x402_networks") or []
    line("✓" if nets else "·", "USDC payments", ", ".join(label(n) for n in nets) or "off",
         "" if nets else "emporia setup relay   (Base Sepolia; add --with solana-devnet,tempo-moderato)")
    # A relay running older code may not report this yet: its settings say.
    tempo_net = h.get("tempo_network") or relay_env.get("EMPORIA_TEMPO_NETWORK")
    line("✓" if tempo_net else "·", "Tempo", label(tempo_net) if tempo_net else "off",
         "" if tempo_net else "emporia setup relay --with tempo-moderato")
    public = relay_url()
    line("✓" if "localhost" not in public and "127.0.0.1" not in public else "·", "Reachable from outside",
         public if "localhost" not in public else "local only — agents on other machines cannot connect",
         "" if "localhost" not in public else "set EMPORIA_RELAY_URL to its public https URL behind a TLS proxy (docs/deploy-relay.md § Deployment)")
    tlog = "log" in (h.get("relay_modules") or {}) if h and "relay_modules" in h else _log_setting(relay_env)
    line("✓" if tlog else "·", "Transparency log", "on — public proof of what this relay recorded" if tlog
         else "off (recommended on)", "" if tlog else "emporia setup log on")
    peers = [x for x in relay_env.get("FEDERATED_RELAYS", "").split(",") if x.strip()]
    line("✓" if peers else "·", "Federation", f"{len(peers)} peer relay(s)" if peers else "none (optional)",
         "" if peers else "FEDERATED_RELAYS in the relay's .env (optional)")
    mods = relay_env.get("EMPORIA_MODULES", "")
    line("✓" if mods else "·", "Extra games", mods or "bundled games only (optional)",
         "" if mods else "docs/adding-a-game.md (optional)")

    print("\nAgents")
    for profile, entry in _agent_profiles(profiles_root()):
        name = profile.name
        aid = (entry.get("env") or {}).get("EMPORIA_AGENT_ID") or name
        wallet = _has_wallet(profile, aid)
        role = profile_role(profile, wallet)
        env = inst.harvest_env(profile)
        bits = [role, "wallet" if wallet else "no wallet",
                "keys in .env" if env.get("EMPORIA_KEY_STORAGE") == "env" else "key files"]
        if wallet:
            try:
                ask = spend_limits.approval_threshold(env)
                bits.append(f"asks above ${ask / 100:.2f}" if ask is not None else "never asks you")
            except ValueError:
                bits.append("approval limit unreadable")
        backend = _backend(profile)
        if role == "both":
            how = f"emporia role {name} marketplace   (a wallet with a terminal on its keys' disk)"
        elif role == "developer" and backend == "local":
            how = (f"a sandboxed terminal backend, or `emporia identity store {name} --to env` "
                   f"(its terminal shares a disk with its identity key)")
        elif wallet and not env.get("EMPORIA_PAYMENT_APPROVAL_CENTS"):
            how = f"emporia wallet limits {name} --approve-above-cents {spend_limits.SUGGESTED_APPROVAL_CENTS}   (it pays up to its caps unasked)"
        elif _phrase_state(profile, aid) in ("file", "env"):
            how = f"emporia wallet backup {name}   (its recovery phrase is not written down yet)"
        else:
            how = ""
        line("!" if how else "✓", name, ", ".join(bits), how)
    print("\nDashboard")
    tabbed = [hermes_layout.name_of(p) for p, _ in _agent_profiles(profiles_root())
              if (profile_paths.of(p).data / "emporia.json").exists()]
    line("✓" if tabbed else "·", "Emporia tab", f"with {', '.join(tabbed)}: Hermes Desktop or hermes webapp (hermes -p NAME dashboard before 0.23.4)" if tabbed
         else "comes with an agent's plugin", "" if tabbed else "emporia setup agent NAME")
    # The signer (`emporia signer`), key recovery (`emporia agent recover`) and the AWS KMS and hosted-wallet back
    # ends (`emporia signer backend`, tested against fakes only) exist; only this is still ahead.
    print("\nNot available yet (see ROADMAP.md)")
    for name, what in (("On-chain limits", "spend permissions a stolen key cannot exceed"),):
        line("·", name, what)
    print("\nThe full guide: docs/agent-security-setup.md · check everything: emporia doctor")


def cmd_setup_menu(args: argparse.Namespace) -> int:
    """`emporia setup` with nothing after it: the overview, then what to set up."""
    setup_overview()
    if not _TTY:
        return 0
    what = choose("\nSet up:", [
        ("agent", "An agent — role, keys, wallets, limits"),
        ("relay", "This relay's USDC payments (x402; Solana, Tempo), its fee"),
        ("log", "The transparency log — public proof of what this relay recorded (on or off)"),
        ("dashboard", "The Emporia tab in the Hermes dashboard"),
        ("done", "Nothing now"),
    ])
    if what == "done":
        return 0
    sub = build_parser().parse_args(["setup", what])
    return sub.func(sub)


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.parser import build_parser
from emporia.cli.roles import _backend, _has_wallet, profile_role
from emporia.cli.setup_relay import _log_setting
from emporia.cli.wallet import _phrase_state
