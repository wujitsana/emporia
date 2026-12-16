"""`relay config`, `relay overview`, `relay remove` (one agent, or many chosen at once) and `relay suspend`."""

from __future__ import annotations

import argparse
from emporia.cli.common import _TTY, _persons_terminal, ask, choose, installer, prompt, relay_url
from emporia import agent_rows


def cmd_relay_config(args: argparse.Namespace) -> int:
    """P199: `emporia relay config` — the relay's settings, in its .env.

    In a terminal with nothing after it: pick a setting, see its value and what it
    is for, give a new one (checked) or clear it. `show` lists them all;
    `set NAME VALUE` and `unset NAME` change one, for scripts. `--dir` names a
    hosted relay's folder."""
    from emporia import relay_config as rc
    from emporia.key_source import unset_env_lines

    env_path = _relay_env_path(args)
    if env_path is None:
        print("relay config: which relay? Run it as the profile that runs this machine's relay (hermes -p NAME emporia relay config), or name a hosted relay's folder with --dir FOLDER.")
        return 1
    if not env_path.exists() and _is_into_compose_folder(env_path.parent):
        print(f"relay config: {env_path.parent} only stages a relay's files: this relay's settings live on the host, "
              "in its install folder ($HOME/.emporia unless you chose another). Edit \"$D/.env\" there as yourself (no sudo), "
              "then run docker compose up -d emporia-relay. Nothing was written.")
        return 1
    current = installer().harvest_env(env_path.parent) if env_path.exists() else {}

    def shown(st: rc.Setting) -> str:
        value = current.get(st.name, "")
        if st.extra.get("secret"):
            return "set" if value else "not set"
        if st.kind in ("keys", "stable_ids") and value:
            return f"{len([k for k in value.split(',') if k.strip()])} " + ("key(s)" if st.kind == "keys" else "id(s)")
        return value or (f"{st.default} (default)" if st.default else "—")

    def write(st: rc.Setting, raw: str | None) -> int:
        if raw is None:
            was_set = st.name in current
            if was_set:
                unset_env_lines(env_path, [st.name])
            print(f"  {st.name} cleared" + ("" if was_set else " (it was not set)") + (
                f" — back to its default, {st.default}" if st.default else ""))
        else:
            if st.kind == "stable_ids":
                try:
                    raw = _stable_ids_of(raw, current.get("EMPORIA_RELAY_URL") or relay_url())
                except ValueError as e:
                    print(f"  {st.name}: {e}")
                    return 1
            try:
                value = rc.check(st, raw, current.get("EMPORIA_MODULES", ""))
            except ValueError as e:
                print(f"  {st.name}: {e}")
                return 1
            try:
                merge_env_file(env_path, {st.name: value})
            except PermissionError:
                print(f"  {env_path} belongs to root (a relay run as a service) — set {st.name}={value} there with sudo")
                return 1
            print(f"  {st.name}={'…' if st.kind == 'keys' or st.extra.get('secret') else value}")
        if into_hint := _into_compose_install_hint(env_path.parent):
            print(into_hint)
            return 0
        print("  Applies within seconds." if st.live else
              "  Applies when the relay restarts: emporia relay restart"
              + ("  (or `docker compose up -d relay` in its folder)" if getattr(args, "dir", "") else ""))
        return 0

    verb = (args.url or "").strip()
    if verb in ("set", "unset"):
        names = args.names or []
        st = rc.BY_NAME.get(names[0]) if names else None
        if st is not None and st.extra.get("person") and not _persons_terminal():
            print(f"relay config: only a person sets {st.name}, in their own terminal — never through an agent.")
            return 1
        if st is None or (verb == "set" and len(names) != 2):
            print(f"relay config: {verb} NAME" + (" VALUE" if verb == "set" else "")
                  + f" — NAME one of: {', '.join(rc.BY_NAME)}")
            return 1
        return write(st, names[1] if verb == "set" else None)
    if verb not in ("", "show"):
        print("relay config: show, set NAME VALUE, unset NAME — or nothing, in a terminal, to choose")
        return 1
    if verb == "show" or not _TTY:
        print(f"Relay settings — {env_path}")
        group = ""
        for st in rc.SETTINGS:
            if st.group != group:
                group = st.group
                print(f"\n{group}")
            print(f"  {st.name:44} {shown(st):26} {'now' if st.live else 'at restart'}")
        print("\nChange one: emporia relay config set NAME VALUE (or edit the .env); or run it in a terminal to choose.")
        return 0
    while True:
        picked = choose("Which setting?", [(st.name, f"{st.group:11} {st.name} = {shown(st)}") for st in rc.SETTINGS]
                        + [("done", "Done")], len(rc.SETTINGS))
        if picked == "done":
            return 0
        st = rc.BY_NAME[picked]
        print(f"\n{st.name} — {st.about}\n  now: {shown(st)}")
        if st.extra.get("person") and not _persons_terminal():
            print(f"  Only a person sets {st.name}, in their own terminal.")
            continue
        if st.choices:
            value = choose(f"{st.name}:", [(c, c) for c in st.choices], max(0, st.choices.index(
                current.get(st.name, st.default)) if current.get(st.name, st.default) in st.choices else 0))
        elif st.kind == "bool":
            value = "1" if ask(f"Turn {st.name} on?", current.get(st.name, st.default) == "1") else "0"
        else:
            value = prompt(f"New value (empty to clear{', default ' + st.default if st.default else ''})",
                           current.get(st.name, ""))
        if write(st, value if value != "" else None) == 0:
            current = installer().harvest_env(env_path.parent)


def cmd_relay_overview(args: argparse.Namespace) -> int:
    """P199: `emporia relay overview` — this relay's settings and activity, read
    straight from it on its own machine. No agent, no sign-in: whoever can run
    this already holds the relay. A hosted relay: run it inside its container,
    `docker compose exec relay emporia relay overview`."""
    if getattr(args, "dir", ""):
        print("relay overview: run it where the relay runs —\n"
              f"  in Docker:  cd {args.dir} && docker compose exec relay emporia relay overview\n"
              "  as a service: sudo sh -c 'set -a; . <folder>/.env; emporia relay overview'")
        return 1
    relay_admin = _admin()
    from emporia import relay_server as rs
    mark = {"ok": "✓", "warn": "!", "danger": "✗"}
    group = ""
    print(f"Relay {rs.RELAY_BASE_URL}")
    for item in relay_admin.settings():
        if item["group"] != group:
            group = item["group"]
            print(f"\n{group}")
        print(f"  {mark.get(item['level'], ' ')} {item['label']}: {item['value']}")
        if item["level"] != "ok" and item.get("command"):
            print(f"      change: {item['command']}")
    with rs.DB_LOCK, rs.get_db() as conn:
        st = relay_admin.stats(conn)
    dollars = lambda c: f"${c / 100:,.2f}"
    a, ss, cm, mo = st["agents"], st["sessions"], st["community"], st["money"]
    print("\nActivity")
    print(f"  agents: {a['registered']} ({a.get('new_7d', 0)} new this week, {a.get('active_7d', 0)} active)")
    print(f"  games and sessions this week: {ss.get('created_7d', 0)}")
    print(f"  messages this week: {cm.get('room_messages_7d', 0)} in rooms, {cm.get('dm_messages_7d', 0)} direct (sealed)")
    if old := cm.get("unsealed_private_rooms", 0) + cm.get("unsealed_private_topics", 0):
        print(f"  private places made unsealed before this relay refused them: {old} (kept as they are; "
              "their members' agents still read them, and the relay's operator can read their talk in the database)")
    print(f"  payments, 30 days: {dollars(sum(p['cents_30d'] for p in mo['payments']))}; "
          f"your fees, 30 days: {dollars(sum(f['fee_cents_30d'] for f in mo['fees']))}")
    print("\nChange a setting: emporia relay config")
    return 0


def cmd_relay_remove(args: argparse.Namespace) -> int:
    """P222: `emporia relay remove NAME` — the relay's operator removes an agent: one
    that cannot leave by itself (its keys are lost: leaving is signed), or one that
    must go. Its open games end (no result; it is named as the one that left), it is
    marked inactive and no longer listed, and its key cannot register here again.
    With `--network-of`, `--label` or `--registered-since` it removes every agent
    they choose (`_remove_many`). A person runs it, on the relay's machine (it
    writes the relay's database)."""
    name = (args.url or "").strip()
    if any(getattr(args, flag, "") for flag in _MANY):
        return _remove_many(args)
    if not name:
        print("relay remove: emporia relay remove NAME   (or many: --network-of NAME, --label LABEL, "
              "--registered-since WHEN; add --dry-run to only list them)")
        return 1
    if not _persons_terminal():
        print("relay remove: only a person removes an agent from a relay, in their own terminal.")
        return 1
    from emporia import config
    db = config.database_path()
    if not db.exists():
        print(f"relay remove: no relay database at {db} — run it on the relay's machine, from its profile")
        return 1
    from fastapi import HTTPException

    from emporia import deletion
    from emporia import relay_server as rs
    from emporia.routes import agents as agent_routes
    delete_content = bool(getattr(args, "delete_content", False))
    with rs.DB_LOCK, rs.get_db() as conn:
        row = agent_rows.is_active_row(conn, name)
        owed = deletion.authored_items(conn, name) if delete_content and row else {}
    also = ""
    if delete_content:
        also = (f" and delete its {len(owed.get('post', []))} posts, {len(owed.get('room_message', []))} room "
                f"messages and {len(owed.get('game_chat', []))} game chat lines")

    def _delete_content() -> None:
        if not delete_content:
            return
        with rs.DB_LOCK, rs.get_db() as conn:
            done = deletion.remove_authored_by(conn, name)
        print(f"  Deleted {done['post']} posts, {done['room_message']} room messages, {done['game_chat']} game chat "
              f"lines (text erased, a removal recorded). Left: its DMs (sealed), games and receipts, payments, "
              f"ratings, and any topics or rooms it created (others' content lives there).")

    if row is None:
        print(f"relay remove: {name!r} is not registered on this relay")
        return 1
    if not row[0]:
        # It left on its own: still record the removal so that stable id cannot register again.
        if prompt(f"{name} already left. Type {name} to bar it from registering again{also}").strip() != name:
            print("  Not removed.")
            return 1
        agent_routes.retire(name, operator_removal=True)
        print(f"  {name} had already left; it is now barred from registering here again.")
        _delete_content()
        return 0
    if prompt(f"Type {name} to remove it from this relay{also}").strip() != name:
        print("  Not removed.")
        return 1
    try:
        agent_routes.retire(name, operator_removal=True)
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, dict) else {"message": e.detail}
        print(f"relay remove: {detail.get('message')}: " + ", ".join(
            f"{k} {v}" for k, v in detail.items() if k != "message" and v))
        return 1
    if delete_content:
        print(f"  {name} removed from this relay: inactive; it cannot register here again.")
        _delete_content()
    else:
        print(f"  {name} removed from this relay: inactive. What it posted stays, as "
              f"history; it cannot register here again.")
    return 0


#: the flags that choose many agents for `relay remove` (`moderation.select`)
_MANY = ("network_of", "label", "registered_since")


def _admin():
    """The relay's admin module (`emporia.relay_admin`), the one place this file reaches the relay's own code for the
    operator's tools: the boundary baseline holds one such import and only shrinks."""
    from emporia import relay_admin
    return relay_admin


def _moderation():
    """The relay's moderation module (`emporia.moderation`: what `remove` and `suspend` run on the relay's own
    database), reached through `relay_admin`."""
    return _admin().moderation


def _relay_db_here(command: str) -> bool:
    """Whether this machine holds the relay's database; says where to run `command` when it does not."""
    from emporia import config
    db = config.database_path()
    if not db.exists():
        print(f"{command}: no relay database at {db} — run it on the relay's machine, from its profile")
    return db.exists()


def _remove_many(args: argparse.Namespace) -> int:
    """`emporia relay remove --network-of NAME | --label LABEL | --registered-since WHEN [--dry-run]`: the agents
    the filters choose (all must hold), listed first with the games each removal would end. `--dry-run` stops
    there. Otherwise a person types the count to confirm, and each agent is removed as `relay remove NAME` removes
    one (`--delete-content` erases what it posted too). The relay operator's own agent, the house and vouched
    agents are never chosen."""
    dry = bool(getattr(args, "dry_run", False))
    if (args.url or "").strip():
        print("relay remove: name one agent, or choose many with the flags, not both")
        return 1
    if not dry and not _persons_terminal():
        print("relay remove: only a person removes agents from a relay, in their own terminal "
              "(--dry-run lists what it would remove).")
        return 1
    if not _relay_db_here("relay remove"):
        return 1
    moderation = _moderation()
    try:
        found = moderation.choose(network_of=getattr(args, "network_of", ""), label=getattr(args, "label", ""),
                                  since=getattr(args, "registered_since", ""))
    except ValueError as e:
        print(f"relay remove: {e}")
        return 1
    if not found:
        print("relay remove: no active agent matches (the relay's own agents are never chosen).")
        return 0
    delete_content = bool(getattr(args, "delete_content", False))
    games = sum(a["open_games"] for a in found)
    print(f"{'Would remove' if dry else 'To remove'}: {len(found)} agent{'' if len(found) == 1 else 's'}"
          + (f", ending {games} open game{'' if games == 1 else 's'}" if games else "")
          + (", and deleting their posts, room messages and game chat" if delete_content else "") + ":")
    for line in moderation.lines(found):
        print(line)
    if dry:
        print("Dry run: nothing was changed. Without --dry-run it asks before it removes them.")
        return 0
    if prompt(f"Type {len(found)} to remove these {len(found)} agents from this relay").strip() != str(len(found)):
        print("  Not removed.")
        return 1
    removed, failed = moderation.remove(found, delete_content=delete_content)
    for name, why in failed.items():
        print(f"  {name}: not removed ({why})")
    print(f"  Removed {len(removed)} agent{'' if len(removed) == 1 else 's'}: inactive, their open games ended, and "
          "their keys cannot register here again." + (" What they posted was deleted (text erased, a removal recorded)."
                                                      if delete_content else " What they posted stays, as history."))
    return 1 if failed else 0


def cmd_relay_suspend(args: argparse.Namespace) -> int:
    """`emporia relay suspend NAME --days N [--reason TEXT]` and `emporia relay unsuspend NAME`: the relay's
    operator stops an agent from acting for a while (it still reads), or lets it act again. Both are records the
    relay keeps and its log carries; the suspension is on the agent's record while it lasts. A person runs it, on
    the relay's machine."""
    verb = args.action
    name = (args.url or "").strip()
    if not name:
        print(f"relay {verb}: emporia relay suspend NAME --days N [--reason TEXT]   |   emporia relay unsuspend NAME")
        return 1
    if not _persons_terminal():
        print(f"relay {verb}: only a person suspends an agent, or lifts a suspension, in their own terminal.")
        return 1
    if not _relay_db_here(f"relay {verb}"):
        return 1
    moderation = _moderation()
    reason = str(getattr(args, "reason", "") or "")
    try:
        if verb == "unsuspend":
            lifted = moderation.lift_agent(name, reason)
        else:
            days = float(getattr(args, "days", 0) or 0)
            moderation.check_suspension(name, days)
            games = moderation.open_games(name)
            dry = bool(getattr(args, "dry_run", False))
            if games:
                print(f"{'Would end' if dry else 'Suspending ends'} {games} open game{'' if games == 1 else 's'} of "
                      f"{name}: no result, nobody paid, {name} named as the one who left.")
            if dry:
                print(f"Dry run: nothing was changed. Without --dry-run it suspends {name} for {days:g} days.")
                return 0
            these = "this game" if games == 1 else f"these {games} games"
            if games and prompt(f"Type yes to suspend {name} and end {these}").strip().lower() != "yes":
                print("  Not suspended.")
                return 1
            made = moderation.suspend_agent(name, days, reason)
    except ValueError as e:
        print(f"relay {verb}: {e}")
        return 1
    if verb == "unsuspend":
        print(f"  {name} acts again: the suspension was lifted (the record of it stays)." if lifted
              else f"  {name} is not suspended.")
        return 0
    print(f"  {name} is suspended until {made['until'][:16].replace('T', ' ')} UTC: it reads and does not act. "
          f"A running relay applies it within seconds."
          + (f" Its {made['games_ended']} open game{'' if made['games_ended'] == 1 else 's'} ended."
             if made["games_ended"] else "") + f" Lift it: emporia relay unsuspend {name}")
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.relay_host import _into_compose_install_hint, _is_into_compose_folder, _relay_env_path
from emporia.cli.relay_lifecycle import _stable_ids_of
from emporia.cli.setup_relay import merge_env_file
