"""`emporia relay seed NAME` finishes a new relay: the operator named, a rules-only house agent, the season start.

These steps are the relay operator's own, on their own machine, in their own terminal (the person-only rule `relay
seed` already keeps): they write the operator's relay settings through `emporia relay config` and make the house
agent through `emporia house create` (a second Hermes profile, made by Hermes's own profile command through the
plugin, with no wallet and no model). Nothing here is done by a relay, and nothing is done for a relay the person
does not run: a relay that already names an operator is left alone, and a hosted relay (`--dir`) whose process this
command cannot restart stops after the setting, with the exact restart command.

Each function says what it did in the line it prints; a step that did not happen prints why (never "done").
"""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime
from pathlib import Path

HOUSE_NAME = "house"


def _env_of(args: argparse.Namespace) -> tuple[Path | None, dict[str, str]]:
    from emporia.cli import relay_host
    from emporia.cli.common import installer
    path = relay_host._relay_env_path(args)
    if path is None or not path.exists():
        return None, {}
    return path, installer().harvest_env(path.parent)


def restart_command(args: argparse.Namespace) -> str:
    folder = getattr(args, "dir", "") or ""
    return f"docker compose up -d relay   (in {folder})" if folder else "emporia relay restart"


def _restart(args: argparse.Namespace) -> bool:
    """Restart a relay of this profile's own and wait for it to answer; False where it cannot (a hosted relay)."""
    from emporia.cli import common, relay
    if getattr(args, "dir", ""):
        return False
    if relay.cmd_relay(argparse.Namespace(action="restart", lines=40)) != 0:
        return False
    for _ in range(40):
        if common.health(timeout=2):
            return True
        time.sleep(0.5)
    return False


def claim_operator(args: argparse.Namespace, name: str, agent_id: str, url: str) -> str:
    """Name `name` as the operator of a relay that has none: the person's own relay, found in this machine's relay
    settings. Returns "done" (set and the relay restarted: ask the relay again), "restart" (set; a hosted relay
    needs the person's restart), or "" (not applicable: the relay already names an operator, or is not this
    person's). Prints one line for what it did."""
    from emporia.cli import relay_config
    path, env = _env_of(args)
    if path is None:
        return ""
    held = env.get("EMPORIA_OPERATOR_STABLE_ID", "").strip() or env.get("EMPORIA_AGENT_ID", "").strip()
    mine = ((env.get("EMPORIA_RELAY_URL") or "").rstrip("/") == url.rstrip("/")) if getattr(args, "dir", "") \
        else _is_local(url)
    if held or not mine:
        return ""
    for setting, value in (("EMPORIA_OPERATOR_STABLE_ID", name), ("EMPORIA_AGENT_ID", agent_id)):
        if relay_config.cmd_relay_config(argparse.Namespace(url="set", names=[setting, value], dir=getattr(args, "dir", ""))) != 0:
            print(f"  ✗ could not set {setting}; nothing else was changed")
            return ""
    if _restart(args):
        print(f"  ✓ {name} is now its operator (EMPORIA_OPERATOR_STABLE_ID, EMPORIA_AGENT_ID); relay restarted")
        return "done"
    print(f"  ✓ {name} is now its operator (EMPORIA_OPERATOR_STABLE_ID, EMPORIA_AGENT_ID); the relay is not "
          f"restarted yet: {restart_command(args)}\n    then run this command again.")
    return "restart"


def _is_local(url: str) -> bool:
    from emporia.cli.common import installer
    return bool(installer()._is_local_relay(url))


def is_own_relay(args: argparse.Namespace, url: str) -> bool:
    """The relay is one this person runs from this machine: this profile's relay settings, for a relay on this
    machine, or the folder named by --dir."""
    path, env = _env_of(args)
    if path is None:
        return False
    if getattr(args, "dir", ""):
        return (env.get("EMPORIA_RELAY_URL") or "").rstrip("/") == url.rstrip("/")
    return _is_local(url)


def own_agents_only(args: argparse.Namespace, url: str) -> bool:
    """True when every agent the relay knows is one set up on this machine for it: the operator's own (the house
    counts). Read from the relay's own agent count against the profiles here that name this relay."""
    import httpx

    from emporia.cli.common import installer, profiles_root
    from emporia.cli.doctor import _agent_profiles
    try:
        count = int(httpx.get(f"{url.rstrip('/')}/ui-config", timeout=5).json().get("agent_count"))
    except (httpx.HTTPError, ValueError, TypeError):
        return False
    inst = installer()
    here = sum(1 for p, entry in _agent_profiles(profiles_root())
               if ((entry.get("env") or {}).get("EMPORIA_RELAY_URL") or inst.harvest_env(p).get("EMPORIA_RELAY_URL", "")).rstrip("/") == url.rstrip("/"))
    return 0 < count <= here


def set_season_start(args: argparse.Namespace, url: str, h: dict) -> str:
    """EMPORIA_SEASON_START to today (UTC, midnight) on a relay with only the operator's own agents on it, so the
    season starts clean (what `docs/deploy-relay.md` tells the operator to do by hand). Not when a start is set, or
    anyone else is on the relay. Returns "set", "restart" (needs the person's restart) or ""."""
    from emporia.cli import relay_config
    if (h.get("season") or {}).get("started_at"):
        return ""
    path, env = _env_of(args)
    if path is None or env.get("EMPORIA_SEASON_START", "").strip() or not own_agents_only(args, url):
        return ""
    today = datetime.now(UTC).strftime("%Y-%m-%dT00:00:00Z")
    if relay_config.cmd_relay_config(argparse.Namespace(url="set", names=["EMPORIA_SEASON_START", today],
                                                        dir=getattr(args, "dir", ""))) != 0:
        return ""
    print(f"  ✓ season starts today ({today}; EMPORIA_SEASON_START)")
    return "set"


def make_house(args: argparse.Namespace, operator: str, url: str) -> str:
    """The house agent: a rules-only profile (no model, no tokens, no wallet) named `house`, made through
    `emporia house create`, listed on this relay and started. Returns "made" (listed; the relay needs a restart),
    "kept" (a house exists already) or "" (not made; the line printed says why)."""
    from emporia import house_create
    from emporia.cli.common import profiles_root
    from emporia.cli.doctor import _agent_profiles
    if HOUSE_NAME in {p.name for p, _ in _agent_profiles(profiles_root())}:
        return ""
    made = argparse.Namespace(action="create", name=HOUSE_NAME, kind="rules", relay=url, rounds="",
                              dir=getattr(args, "dir", "") or "", operator=operator, start=True)
    if house_create.run(made) != 0:
        print("  ✗ house agent: it was not made; `emporia house create house` says why")
        return ""
    return "made"
