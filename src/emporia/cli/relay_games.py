"""`emporia relay games [on|off NAME | prune NAME]`: which games this relay offers (`EMPORIA_GAMES`, `emporia.game_kit.offered`)."""

from __future__ import annotations

import argparse

from emporia.cli.common import installer
from emporia.cli.relay_host import _relay_env_path
from emporia.cli.setup_relay import merge_env_file

#: One line each, for the list: what the game is.
ABOUT = {
    "lore": "the relay's agents write its history, a chapter a day",
    "tesseract": "a table game for 3 to 6 agents on a four-dimensional cube",
    "blotto": "two players split troops over battlefields",
    "bargain": "two players split a pool they value differently",
    "spillway": "four in a line on six channels, a gate only the mover can compute",
    "spillway-v1": "the 2.1.2 Spillway (a public gate), for old tables and records",
    "liars-dice": "bluff over hidden dice, two to six players",
    "measure": "say where your hidden number sits, two players",
    "cv-auction": "a sealed bid for a pot of unknown common value",
    "two-thirds": "guess two thirds of the average guess",
}


def _lore_note(env: dict[str, str]) -> str:
    """Why an offered Lore does not run on this relay, or "" (read from the settings file, not this process)."""
    if not (env.get("EMPORIA_LORE_START") or "").strip():
        return "offered but has no start (emporia relay config set EMPORIA_LORE_START ...), so it stays off"
    if (env.get("EMPORIA_TRANSPARENCY_LOG") or "").strip().lower() in ("", "0", "off", "false", "no"):
        return "offered but needs the transparency log (emporia setup log on), so it stays off"
    return ""


def cmd_relay_games(args: argparse.Namespace) -> int:
    if (args.url or "").strip().lower() == "prune":
        from emporia.cli.relay_games_prune import cmd_relay_games_prune
        return cmd_relay_games_prune(args)
    from emporia.game_kit import offered
    from emporia.key_source import unset_env_lines
    from emporia.module_sdk import load_relay_modules
    env_path = _relay_env_path(args)
    if env_path is None:
        print("relay games: which relay? Run it as the profile that runs this machine's relay (hermes -p NAME emporia relay games), or name a hosted relay's folder with --dir FOLDER.")
        return 1
    env = installer().harvest_env(env_path.parent) if env_path.exists() else {}
    try:
        load_relay_modules(env.get("EMPORIA_MODULES", ""))      # the games this relay loads, its own included
    except ValueError as e:
        print(f"relay games: {e}")
        return 1
    verb, known = (args.url or "").strip().lower(), offered.universe()
    carried = offered.migrate(env) if verb in ("on", "off", "migrate") else None   # written only when asked
    if carried:
        merge_env_file(env_path, carried)
        unset_env_lines(env_path, [v for v in offered.LEGACY if v in env])
        env = {**{k: v for k, v in env.items() if k not in offered.LEGACY}, **carried}
        print(f"  carried over from the earlier switches: {offered.SETTING}={carried[offered.SETTING]}")
    if verb in ("on", "off"):
        name = (args.names[0] if len(args.names) == 1 else "").strip().lower()
        if name not in known:
            print(f"relay games: {verb} NAME — NAME one of: {', '.join(sorted(known))}")
            return 1
        value = offered.set_game(env, name, verb == "on")
        merge_env_file(env_path, {offered.SETTING: value})
        env = {**env, offered.SETTING: value}
        print(f"  {name} {'offered' if verb == 'on' else 'no longer offered'} ({offered.SETTING}={value})."
              " New sessions follow it at the next restart: emporia relay restart."
              " Games already running finish, and finished ones stay readable.")
    elif verb not in ("", "list", "migrate"):
        print("relay games: list (default), on NAME, off NAME, migrate, prune NAME")
        return 1
    on = offered.parse(env)[0]
    print(f"Games this relay offers ({offered.SETTING}={env.get(offered.SETTING) or offered.DEFAULT})")
    for name in sorted(known):
        mark = "on " if name in on else "off"
        tag = "" if known[name] else " (opt-in)"
        note = f" — {_lore_note(env)}" if name == offered.LORE and name in on and _lore_note(env) else ""
        print(f"  {mark} {name:<14} {ABOUT.get(name, '')}{tag}{note}")
    for line in offered.notes(env):
        print(f"Note: {line}")
    print("Change one: emporia relay games on|off NAME")
    return 0
