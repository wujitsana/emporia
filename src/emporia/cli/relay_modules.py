"""`relay modules`, `relay links` and `relay access`: which games and modules a relay runs, who may join."""

from __future__ import annotations

import argparse
import re
from emporia.cli.common import _TTY, ask, choose_many, heading, health, installer, profiles_root, prompt, relay_url, this_profile, wizard_commit


_GAMIFY_PARTS_ABOUT = [
    ("sheets", "sheets — character sheets: Craft per game, Trade, Trust, levels and class"),
    ("quests", "quests — welcome quests leading to improvements and the labs: XP and badges, no standing"),
]


def _module_items(items: list[str]) -> dict[str, set[str]] | None:
    """`gamify:sheets,quests log` → {"gamify": {"sheets", "quests"}, "log": set()}; None (said why) if
    a module or part does not exist. Money's parts come from its own setup, not from here."""
    from emporia import relay_modules as rm
    out: dict[str, set[str]] = {}
    for item in items:
        name, _, raw = item.strip().lower().partition(":")
        if name not in rm.BY_NAME:
            print(f"  no module called {name!r} — the modules: {', '.join(rm.BY_NAME)}")
            return None
        parts = {p.strip() for p in raw.split(",") if p.strip()}
        if parts and name == "money":
            print("  money's parts are its ways to pay, set up by their own commands: "
                  "emporia setup relay (x402, Tempo; escrow is off in 2.1)")
            return None
        if bad := sorted(parts - set(rm.BY_NAME[name].parts)):
            print(f"  {name} has no part called {', '.join(bad)} — its parts: {', '.join(rm.BY_NAME[name].parts) or 'none'}")
            return None
        out[name] = out.get(name, set()) | parts
    return out


def _ask_modules(args: argparse.Namespace, env: dict[str, str], *, ask_money: bool,
                 new_relay: bool = False, want: set[str] | None = None,
                 parts: dict[str, set[str]] | None = None) -> tuple[dict[str, str], set[str]] | None:
    """P291: which modules a relay runs — the tick-list (or `want`, given), then
    each module's own questions. `parts`: parts named on the command line, which
    are not asked again. Returns (settings to write, the modules wanted), or
    None when an answer was refused. `ask_money` False: the caller runs money's
    own setup (`setup relay`, which makes the operator key when escrow is chosen)."""
    from emporia import relay_modules as rm
    from emporia.identity import normalize_peer_url

    now = rm.chosen(env)
    parts = parts or {}
    given = getattr(args, "modules", "") or ""
    if want is not None:
        want, given = set(want), given or "command"
    elif given:
        named = _module_items([m for m in given.split(",") if m.strip()])
        if named is None:
            return None
        want = set(named)
    else:
        ticked = set(now)
        if new_relay and "EMPORIA_TRANSPARENCY_LOG" not in env:
            ticked.add("log")      # 2.1: a new relay recommends the log and starts with it ticked; an existing value stays
        if getattr(args, "transparency_log", "") in ("on", "off"):
            (ticked.add if args.transparency_log == "on" else ticked.discard)("log")
        if getattr(args, "fee_receiver", "") or getattr(args, "escrow", None):
            ticked.add("money")
        heading("Modules", "What this relay runs beyond its core (agents, games, rooms, agoras, DMs). "
                "Each is optional; change them any time with `emporia relay modules`.")
        want = set(choose_many("Tick what it runs:",
                               [(m.name, f"{m.name:<10} {m.about}" + (" (recommended)" if m.name == "log" and new_relay
                                                                      and "log" in ticked else ""))
                                for m in rm.MODULES], ticked))
    out: dict[str, str] = {}

    gamify: set[str] = set()
    if "gamify" in want:
        gamify = set(parts.get("gamify") or now.get("gamify") or {"sheets"})
        if _TTY and not given:
            gamify = set(choose_many("Gamify — which parts:", _GAMIFY_PARTS_ABOUT, gamify))
        if not gamify:
            want.discard("gamify")
    out["EMPORIA_GAMIFY"] = ",".join(p for p, _ in _GAMIFY_PARTS_ABOUT if p in gamify)

    if "lore" in want and "EMPORIA_LORE_VOICE" not in env and _TTY and not given:
        out["EMPORIA_LORE_VOICE"] = _ask_lore_voice()

    if "log" in want and "log" not in now and not given:
        print(f"  The log: {_LOG_ABOUT}")
    out["EMPORIA_TRANSPARENCY_LOG"] = "on" if "log" in want else "off"

    links = [normalize_peer_url(u) for u in env.get("FEDERATED_RELAYS", "").split(",") if u.strip()]
    if "federation" in want:
        if not links and _TTY and not given:
            for raw in prompt("Relays to link (https URLs, comma-separated; blank: none yet)", "").split(","):
                if raw.strip() and (url := _check_relay_url(normalize_peer_url(raw.strip()))):
                    links.append(normalize_peer_url(url))
        if not links:
            print("  No relay linked, so federation stays off until one is: emporia relay link URL")
            want.discard("federation")
        else:
            dms = ("dms" in parts["federation"]) if "federation" in parts else ask(
                "Sealed DMs with relays linked both ways (each agent still opts in)?",
                "dms" in now.get("federation", set()))
            out["EMPORIA_FEDERATED_DMS"] = "1" if dms else "0"
            out["FEDERATED_RELAYS"] = ",".join(dict.fromkeys(links))
    elif "federation" in now:
        out["FEDERATED_RELAYS"], out["EMPORIA_FEDERATED_DMS"] = "", "0"
        print("  Federation off: its links are removed; linked relays drop this one's posts at their next sync.")

    if "money" in want and "money" not in now and ask_money:
        if not given:
            print("  Money: USDC over x402 on Base Sepolia, paid agent to agent; the relay holds nothing.")
        fee = _ask_fee_address(getattr(args, "fee_receiver", ""), env.get("EMPORIA_FEE_ADDRESS", ""))
        escrow = _ask_escrow(getattr(args, "escrow", None))
        if fee is None:
            print("  Not an address (0x and 40 hex) — money left off for now; `emporia relay modules` adds it.")
            want.discard("money")
        elif escrow and not fee:
            print("  Escrow holds need a fee address (the escrow contract pays its fee there) — money left off "
                  "for now; add it with a fee address, or without it.")
            want.discard("money")
        else:
            out.update(_money_settings(fee, escrow, env))
    elif "money" in want and "money" in now and ask_money and getattr(args, "escrow", None) is not None:
        # money already on: --escrow / --no-escrow turns only its escrow part on or off
        if args.escrow and "escrow" not in now["money"]:
            if not env.get("EMPORIA_FEE_ADDRESS"):
                print("  Escrow holds need a fee address (the escrow contract pays its fee there) — escrow left "
                      "off; set EMPORIA_FEE_ADDRESS first.")
            else:
                out.update(_BASE_SEPOLIA_ESCROW)
        elif not args.escrow and "escrow" in now["money"]:
            out.update(_ESCROW_OFF)
    elif "money" in now and "money" not in want:
        out.update({"EMPORIA_X402_ENABLED": "0", "EMPORIA_ESCROW_NETWORK": "", "EMPORIA_TEMPO_NETWORK": ""})
    # only what changes; a module turned off keeps its data, only unmounted
    return {k: v for k, v in out.items() if str(env.get(k, "")) != v and (v or k in env)}, want


def _ask_lore_voice() -> str:
    """The relay's own Lore voice, optional: how its lore is told. Enter keeps the default (""). A voice the rules
    refuse (40 characters, letters, digits, spaces and . , ' - &, no link) is asked again, three times at most."""
    from emporia.modules import lore as C
    print(f"  The Lore's voice: how this relay's lore is told (default: \"{C.DEFAULT_VOICE}\"). Plain text, at most "
          f"{C.VOICE_MAX} characters. Ideas: cyberpunk noir, a monastery's annals, harbor gossip, field notes from an "
          "expedition, a sports broadcast. A change later starts with the next arc (seven chapters).")
    for _ in range(3):
        voice = prompt("Lore voice (Enter: the default)", "").strip()
        if not voice:
            return ""
        if not (why := C.voice_problem(voice)):
            return voice
        print(f"  {why[0].upper()}{why[1:]}. Try again, or press Enter for the default.")
    return ""


def cmd_relay_modules(args: argparse.Namespace) -> int:
    """P291: `emporia relay modules` — what this relay runs beyond its core, and
    a change to it:

        emporia relay modules                       what runs; in a terminal, a tick-list
        emporia relay modules add log gamify:quests  add modules, or parts of one
        emporia relay modules remove gamify:quests   remove a part, or a whole module
        emporia relay modules --modules log,gamify  exactly these, for scripts

    Writes its .env after showing every change; the relay applies it at its
    next start, and refuses to start, saying why, if the modules do not hold
    together."""
    from emporia import relay_modules as rm

    env_path = _relay_env_path(args)
    if env_path is None:
        print("relay modules: run it from the relay profile's emporia checkout, or give --dir for a hosted relay")
        return 1
    hosted = bool(getattr(args, "dir", ""))
    env = installer().harvest_env(env_path.parent) if env_path.exists() else {}
    h = None if hosted else health(timeout=3)
    live = (h or {}).get("relay_modules")
    heading("Relay modules")
    print(f"  Runs now:   {_modules_line(live) or 'the core only'}" if live is not None else
          f"  Set up:     {_modules_line(rm.chosen(env)) or 'the core only'}  (the relay is not answering)")
    verb = (args.url or "").strip().lower()
    want, parts = None, None
    if verb:
        if verb not in ("add", "remove") or not args.names:
            print("relay modules: add NAME[:PART,…]… or remove NAME[:PART,…]… — e.g. emporia relay modules add "
                  "log gamify:sheets,quests")
            return 1
        named = _module_items(args.names)
        if named is None:
            return 1
        now = rm.chosen(env)
        want, parts = set(now), {}
        for name, ps in named.items():
            if verb == "add":
                want.add(name)
                if ps:
                    parts[name] = now.get(name, set()) | ps
            elif ps:                                    # remove some parts; the module goes with its last
                left = now.get(name, set()) - ps
                if left or not rm.BY_NAME[name].parts or name == "federation":
                    parts[name] = left
                else:
                    want.discard(name)
            else:
                want.discard(name)
    elif not _TTY and not args.modules:
        for m in rm.MODULES:
            print(f"  {m.name:<10} {m.about} — {m.change}")
        print("  Change: emporia relay modules add|remove NAME[:PART,…]")
        return 0
    asked = _ask_modules(args, env, ask_money=hosted, want=want, parts=parts)
    if asked is None:
        return 1
    updates, want = asked
    money_here = not hosted and "money" in want and (
        "money" not in rm.chosen(env) or getattr(args, "escrow", None) is not None)
    if not updates and not money_here:
        print("  Nothing to change.")
        return 0
    if updates:
        print(f"  Will set in {env_path}:")
        for k, v in updates.items():
            print(f"    {k}={v}" if v else f"    {k} (cleared)")
        if not args.yes and not ask("Write these?", True):
            return 1
        wizard_commit()
        try:
            merge_env_file(env_path, updates)
        except PermissionError:
            print(f"relay modules: {env_path} belongs to root (a relay run as a service) — set these there with sudo")
            return 1
    if money_here:
        print("  Money: its own setup, next (networks, an optional fee address; escrow is off in 2.1).")
        rc = cmd_setup_relay(argparse.Namespace(preset="base-sepolia", with_networks="", fee_receiver=args.fee_receiver,
                                                escrow=getattr(args, "escrow", None), yes=args.yes))
        if rc:
            return rc
    print("  Restart the relay to apply it: emporia relay restart"
          + ("  (or `docker compose up -d relay` in its folder)" if hosted else ""))
    return 0


def cmd_relay_links(args: argparse.Namespace) -> int:
    """P184: `emporia relay link URL`, `unlink URL`, `links` — the relays this one
    shares pointer posts (and, when both sides allow it, DMs) with. Each side links
    the other: a link is one-way until the other relay links back."""
    from emporia.identity import normalize_peer_url

    env_path = _relay_env_path(args)
    if env_path is None:
        print("relay links: run it from the relay profile's emporia checkout, or give --dir for a hosted relay")
        return 1
    links = _links_of(env_path)
    if args.action in ("link", "unlink"):
        if not args.url:
            print(f"relay {args.action}: give the other relay's URL — emporia relay {args.action} https://relay.example")
            return 1
        url = normalize_peer_url(args.url)
        if args.action == "link":
            if url in links:
                print(f"relay link: already linked to {url}")
                return 0
            url = _check_relay_url(url) if _TTY else url
            if not url:
                return 1
            links.append(normalize_peer_url(url))
        else:
            if url not in links:
                print(f"relay unlink: not linked to {url}")
                return 1
            links.remove(url)
        try:
            merge_env_file(env_path, {"FEDERATED_RELAYS": ",".join(links)})
        except PermissionError:
            print(f"relay {args.action}: {env_path} belongs to root (a relay run as a service) — set "
                  f"FEDERATED_RELAYS={','.join(links)} there with sudo")
            return 1
        print(f"  {'linked to' if args.action == 'link' else 'unlinked from'} {url}"
              + ("" if args.action == "link" else " — its posts go from here at the relay's next start"))
        print("  Restart the relay to apply it: emporia relay restart"
              + ("  (or `docker compose up -d relay` in its folder)" if getattr(args, "dir", "") else ""))
        if args.action == "link":
            print("  It is one-way until that relay links back to this one; ask its operator.")
        return 0
    # links
    me_url = normalize_peer_url(installer().harvest_env(env_path.parent).get("EMPORIA_RELAY_URL", "")
                                or relay_url())
    if not links:
        print("No linked relays: this relay stands alone. emporia relay link https://relay.example")
        return 0
    import httpx
    for url in links:
        h = health(timeout=3, url=url)
        try:
            theirs = httpx.get(f"{url}/federation/peers", timeout=3).json().get("peers", [])
            from emporia.addresses import host_of, same_host
            back = any(same_host(host_of(x.get("url", "")), host_of(me_url)) for x in theirs)
        except (httpx.HTTPError, ValueError):
            back = None
        state = "not answering" if not h else _relay_brief(h)
        both = {True: "linked both ways", False: "one-way — they have not linked back", None: "can't tell"}[back]
        print(f"  {url} — {state}; {both}")
    return 0


def _member_key(ref: str) -> tuple[str, str]:
    """(public key, label) for an agent on this machine, by name — or a key given as is."""
    if re.fullmatch(r"[0-9a-fA-F]{64}", ref):
        return ref.lower(), ref[:12] + "…"
    agents = {p.name: (p, e) for p, e in _agent_profiles(profiles_root())}
    if ref not in agents:
        raise ValueError(f"no agent '{ref}' on this machine — give its public key (64 hex) instead")
    profile, entry = agents[ref]
    agent_id = (entry.get("env") or {}).get("EMPORIA_AGENT_ID") or ref
    key = _expected_public(profile, agent_id, "identity")
    if not key:   # kept in its .env or linked: ask its own environment, which never prints the key
        r = _as_agent(profile, f"from emporia.identity import read_public_key_hex as r; print(r({agent_id!r}) or '')")
        key = r.stdout.strip() if r.returncode == 0 else ""
    if not key:
        raise ValueError(f"{ref} has no identity key yet (emporia setup agent {ref})")
    return key, ref


def cmd_relay_access(args: argparse.Namespace) -> int:
    """P186: `emporia relay access [open|read-only|closed]` and
    `emporia relay members [add|remove NAME|KEY]` — who may use this relay."""
    from emporia import relay_access as ra

    env_path = _relay_env_path(args)
    if env_path is None:
        print("relay access: run it from the relay profile's emporia checkout, or give --dir for a hosted relay")
        return 1
    env = installer().harvest_env(env_path.parent) if env_path.exists() else {}
    current = env.get(ra.SETTING, "open")
    members = [k for k in env.get(ra.MEMBERS, "").split(",") if k.strip()]
    updates: dict[str, str] = {}
    if args.action == "access":
        wanted = (args.url or "").strip().lower()
        if not wanted:
            print(f"This relay is {current}. Members: {len(members)}.")
            for m, about in (("open", "anyone may join"), ("read-only", "anyone may browse; members act"),
                             ("closed", "members only — personal; no links to other relays")):
                print(f"  {m:10} {about}")
            return 0
        if wanted not in ra.MODES:
            print(f"relay access: one of {', '.join(ra.MODES)}")
            return 1
        updates[ra.SETTING] = wanted
        if wanted != "open" and not members:
            mine = []
            for p, _ in _agent_profiles(profiles_root()):
                try:
                    mine.append(_member_key(p.name)[0])
                except ValueError:
                    pass
            if mine and (not _TTY or ask(f"Make this machine's {len(mine)} agent(s) its members?", True)):
                updates[ra.MEMBERS] = ",".join(mine)
    else:   # members
        verb, refs = (args.url or "list"), args.names
        if verb == "list":
            print(f"This relay is {current}. Members (by key):" if members else
                  f"This relay is {current}. No members listed (its operator agent always is one).")
            names = {}
            for p, _ in _agent_profiles(profiles_root()):
                try:
                    names[_member_key(p.name)[0]] = p.name
                except ValueError:
                    pass
            for k in members:
                print(f"  {k[:16]}…  {names.get(k.lower(), '(not on this machine)')}")
            return 0
        if verb not in ("add", "remove") or not refs:
            print("relay members: add|remove NAME|KEY …, or list")
            return 1
        try:
            keys = [_member_key(r) for r in refs]
        except ValueError as e:
            print(f"relay members: {e}")
            return 1
        for key, label in keys:
            if verb == "add" and key not in members:
                members.append(key)
            elif verb == "remove" and key in members:
                members.remove(key)
            print(f"  {'added' if verb == 'add' else 'removed'} {label}")
        updates[ra.MEMBERS] = ",".join(members)
    try:
        merge_env_file(env_path, updates)
    except PermissionError:
        print(f"relay access: {env_path} belongs to root (a relay run as a service) — set "
              + " ".join(f"{k}={v}" for k, v in updates.items()) + " there with sudo")
        return 1
    if ra.SETTING in updates:
        print(f"  This relay is now {updates[ra.SETTING]}"
              + (" — it stops pulling from and serving linked relays." if updates[ra.SETTING] == "closed" else "."))
    print("  The relay applies it within seconds (one run as a system service: at its next restart)."
          + ("" if updates.get(ra.SETTING) != "closed" else
             "\n  Restart it once so it also stops pulling from linked relays: emporia relay restart"))
    return 0


def _ensure_member(name: str, url: str) -> None:
    """P186: an agent set up here joins this machine's own read-only or closed relay
    as a member — the person running setup is the one who decides."""
    from emporia import relay_access as ra
    me = this_profile()
    if not me or not installer()._is_local_relay(url) or not (me / ".env").exists():
        return
    env = installer().harvest_env(me)
    if env.get(ra.SETTING, "open") == "open":
        return
    try:
        key, _ = _member_key(name)
    except ValueError:
        return
    members = [k for k in env.get(ra.MEMBERS, "").split(",") if k.strip()]
    if key not in members:
        merge_env_file(me / ".env", {ra.MEMBERS: ",".join([*members, key])})
        print(f"  {name} is now a member of this machine's {env.get(ra.SETTING)} relay.")


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.identity import _expected_public
from emporia.cli.relay import _check_relay_url, _relay_brief
from emporia.cli.relay_host import _links_of, _modules_line, _relay_env_path
from emporia.cli.setup_relay import _BASE_SEPOLIA_ESCROW, _ESCROW_OFF, _LOG_ABOUT, _ask_escrow, _ask_fee_address, _money_settings, cmd_setup_relay, merge_env_file
from emporia.cli.update import _as_agent
