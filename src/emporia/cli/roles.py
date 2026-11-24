"""`emporia role`: what an agent's tools may reach."""

from __future__ import annotations

import argparse
from pathlib import Path
from emporia.cli.common import Cancelled, _TTY, ask, choose, installer


# ─── roles ───────────────────────────────────────────────────────────────────
# P168: what an agent may do decides what its tools may reach. A wallet and a
# shell on the same disk is the one combination that puts money in reach of a
# prompt-injected agent — so the role is chosen first, and everything after it
# (wallets, tools, warnings) follows from it.

# Hermes toolsets a marketplace agent goes without. Each could reach the keys:
# terminal/file/code directly, the browser through file:// paths, scheduled jobs
# by starting a new agent with full tools. Delegated helpers inherit the cut.
MARKETPLACE_OFF = ["terminal", "file", "code_execution", "computer_use", "browser", "cronjob"]


ROLES = [
    ("marketplace",
     "Marketplace agent (recommended for money) — plays, trades, chats, may hold a wallet. "
     "No terminal, files, code, browser or scheduled jobs, so nothing it runs can reach its keys. "
     "It still improves itself through its skills and memory."),
    ("developer",
     "Developer agent — writes and tests code with full tools, and holds NO wallet, so there is no "
     "money for its tools to reach. Its code reaches a marketplace agent only through review "
     "(a branch you merge), never by editing the running copy."),
    ("both",
     "Both — a wallet AND full tools. Not recommended: on the `local` terminal backend its tools can "
     "read its wallet keys and rewrite its own limits. Only with a sandboxed backend "
     "(docker, modal, daytona, ssh)."),
]


def _disabled_toolsets(profile: Path) -> list[str]:
    cfg = installer().load_yaml(profile / "config.yaml")
    raw = (cfg.get("agent") or {}).get("disabled_toolsets") or []
    return [raw] if isinstance(raw, str) else list(raw)


def _backend(profile: Path) -> str:
    cfg = installer().load_yaml(profile / "config.yaml")
    return str((cfg.get("terminal") or {}).get("backend") or "local")


def profile_role(profile: Path, has_wallet: bool) -> str:
    """The role a profile's settings amount to, whatever it was set up as."""
    if set(MARKETPLACE_OFF) <= set(_disabled_toolsets(profile)):
        return "marketplace"
    return "both" if has_wallet else "developer"


def apply_role(profile: Path, role: str) -> list[str]:
    """Set the profile's Hermes toolsets for `role`; returns the toolsets now off.
    Toolsets the operator switched off for other reasons stay off."""
    inst = installer()
    cfg_path = profile / "config.yaml"
    cfg = inst.load_yaml(cfg_path)
    current = _disabled_toolsets(profile)
    if role == "marketplace":
        new = current + [t for t in MARKETPLACE_OFF if t not in current]
    else:
        new = [t for t in current if t not in MARKETPLACE_OFF]
    if new != current:
        cfg.setdefault("agent", {})["disabled_toolsets"] = new
        inst.save_yaml(cfg_path, cfg)
    return new


def _has_wallet(profile: Path, agent_id: str) -> bool:
    return any(wallet_presence(profile, agent_id).values())


def _role_warnings(role: str, has_wallet: bool, backend: str) -> list[str]:
    out = []
    if role == "both" and backend == "local":
        out.append("It has a wallet AND a terminal on the same disk as its keys (terminal backend: local). "
                   "A prompt-injected agent could read its keys or raise its own limits. Choose "
                   "`marketplace`, or move its terminal to a sandbox (docker, modal, daytona, ssh).")
    elif role == "both":
        out.append(f"It has a wallet and full tools, sandboxed ({backend}). Keep code changes to the running "
                   f"copy behind review: code that can edit its own signer can lift its own limits.")
    if role == "developer" and has_wallet:
        out.append("A developer agent should hold no wallet, but this one has one. Move its funds and "
                   "stop using the wallet, or make it a marketplace agent.")
    if role == "developer" and backend == "local":
        out.append("Its terminal shares a disk with its identity key (backend: local). Prefer a sandboxed "
                   "backend, or keep its keys in its .env, where Hermes hides them from its tools.")
    return out


def cmd_role(args: argparse.Namespace) -> int:
    if not args.name:
        args.name = _pick_agent() if _TTY else ""
    profile, agent_id, env = _agent(args.name)
    if not env:
        print(f"role: {args.name or '(none)'} is not an Emporia agent profile")
        return 1
    has_wallet = _has_wallet(profile, agent_id)
    current = profile_role(profile, has_wallet)
    backend = _backend(profile)
    print(f"{args.name}: role {current}, terminal backend {backend}, "
          f"{'has a wallet' if has_wallet else 'no wallet'}")
    # P237: showing the role and then a menu read as a question with no way out;
    # say that Esc keeps it, and say it was kept.
    try:
        role = args.role or (choose(f"Change its role? (Esc keeps {current})", ROLES, [k for k, _ in ROLES].index(
            "marketplace" if has_wallet else current)) if _TTY else "")
    except Cancelled:
        print(f"  Kept: {current}.")
        return 0
    if not role:
        for w in _role_warnings(current, has_wallet, backend):
            print(f"  ! {w}")
        return 0
    warnings = _role_warnings(role, has_wallet, backend)
    for w in warnings:
        print(f"  ! {w}")
    if role == "both" and backend == "local" and not args.yes and not ask("Set it anyway?", False):
        print("  Nothing changed.")
        return 1
    off = apply_role(profile, role)
    print(f"  role {role}: Hermes toolsets off — {', '.join(off) if off else 'none'}")
    installer().print_restart_instructions([profile])
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.wallet import _agent, wallet_presence
from emporia.cli.wallet_import import _pick_agent
