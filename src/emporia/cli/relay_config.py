"""`relay config`, `relay overview` and `relay remove`."""

from __future__ import annotations

import argparse
from emporia.cli.common import _TTY, _persons_terminal, ask, choose, installer, prompt, relay_url


def cmd_relay_config(args: argparse.Namespace) -> int:
    """P199: `emporia relay config` — the relay's settings, in its .env.

    In a terminal with nothing after it: pick a setting, see its value and what it
    is for, give a new one (checked) or clear it. `show` lists them all;
    `set NAME VALUE` and `unset NAME` change one, for scripts. `--dir` names a
    hosted relay's folder. A secret is never a value on the command line:
    `set NAME` alone asks for it hidden (P200), and a relay in Docker keeps it
    as a file in its folder's secrets/, not in its .env."""
    import getpass

    from emporia import relay_config as rc
    from emporia.identity import _write_secret_atomically
    from emporia.key_source import unset_env_lines

    env_path = _relay_env_path(args)
    if env_path is None:
        print("relay config: run it from the relay profile's emporia checkout, or give --dir for a hosted relay")
        return 1
    if not env_path.exists() and _is_into_compose_folder(env_path.parent):
        print(f"relay config: {env_path.parent} only stages a relay's files: this relay's settings live on the host, "
              "in its install folder ($HOME/.emporia unless you chose another). Edit \"$D/.env\" there with sudo, "
              "then run sudo docker compose up -d emporia-relay. Nothing was written.")
        return 1
    current = installer().harvest_env(env_path.parent) if env_path.exists() else {}
    # A relay in Docker reads secrets from files (its folder's secrets/, mounted
    # at /run/secrets); one on this machine's Python, from its .env.
    in_docker = (env_path.parent / "compose.yaml").exists()
    secrets = env_path.parent / "secrets"

    def shown(st: rc.Setting) -> str:
        if st.secret:
            if current.get(st.name):
                return "set, in the .env — move it: set it again" if in_docker else "set"
            return "set (file)" if in_docker and (secrets / st.name).exists() else "not set"
        value = current.get(st.name, "")
        if st.kind in ("keys", "stable_ids") and value:
            return f"{len([k for k in value.split(',') if k.strip()])} " + ("key(s)" if st.kind == "keys" else "id(s)")
        return value or (f"{st.default} (default)" if st.default else "—")

    def write_secret(st: rc.Setting, clear: bool) -> int:
        if clear:
            (secrets / st.name).unlink(missing_ok=True)
            value = ""
        else:
            print(f"  {st.about} {st.secret}")
            value = getpass.getpass(f"  {st.name} (hidden; Enter to leave it): ").strip() if _TTY else ""
            if not value:
                print("  Nothing written." + ("" if _TTY else " It is typed hidden, so run this in a terminal."))
                return 1
            try:
                value = rc.check(st, value)
            except ValueError as e:
                print(f"  {st.name}: {e}; nothing written.")
                return 1
        try:
            if st.name in current:
                unset_env_lines(env_path, [st.name])     # the environment would win over the file
            if in_docker and value:
                secrets.mkdir(mode=0o700, exist_ok=True)
                _write_secret_atomically(secrets / st.name, (value + "\n").encode())
            elif value:
                merge_env_file(env_path, {st.name: value})
        except PermissionError:
            print(f"  {env_path} belongs to root (a relay run as a service) — set {st.name} there with sudoedit")
            return 1
        where = f"{secrets / st.name}" if in_docker else str(env_path)
        print(f"  {st.name} {'cleared' if clear else 'written to ' + where} (value not shown)")
        print("  Applies when the relay restarts" + (": docker compose up -d, in its folder" if in_docker
                                                   else ": emporia relay restart"))
        return 0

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
            print(f"  {st.name}={value if st.kind != 'keys' else '…'}")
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
        if st is not None and st.secret:
            if len(names) > 1:
                print(f"relay config: {st.name} is a secret — never on the command line, where shell history "
                      f"keeps it. Run `emporia relay config set {st.name}` and type it hidden.")
                return 1
            return write_secret(st, clear=verb == "unset")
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
        if st.secret:
            if write_secret(st, clear=False) == 0:
                current = installer().harvest_env(env_path.parent)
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
    from emporia import relay_admin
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
    print(f"  payments, 30 days: {dollars(sum(p['cents_30d'] for p in mo['payments']))}; "
          f"your fees, 30 days: {dollars(sum(f['fee_cents_30d'] for f in mo['fees']))}")
    print("\nChange a setting: emporia relay config")
    return 0


def cmd_relay_remove(args: argparse.Namespace) -> int:
    """P222: `emporia relay remove NAME` — the relay's operator removes an agent
    that cannot leave by itself (its keys are lost: leaving is signed). The same
    as leaving: refused while it has games, purchases or escrow open;
    it is marked inactive and no longer listed. A person runs
    it, on the relay's machine (it writes the relay's database)."""
    name = (args.url or "").strip()
    if not name:
        print("relay remove: emporia relay remove NAME")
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
        row = conn.execute("SELECT is_active FROM authorized_agents WHERE agent_id = ?", (name,)).fetchone()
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


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.relay_host import _into_compose_install_hint, _is_into_compose_folder, _relay_env_path
from emporia.cli.relay_lifecycle import _stable_ids_of
from emporia.cli.setup_relay import merge_env_file
