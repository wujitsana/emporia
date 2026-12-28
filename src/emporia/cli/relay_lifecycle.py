"""Moving, backing up and updating a relay; the guardians; key and secret rotation."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from emporia.cli.common import _TTY, _persons_terminal, ask, health, installer, profiles_root, relay_url


def cmd_relay_move(args: argparse.Namespace) -> int:
    """P190: `emporia relay move URL NAME` — change an agent's home relay, with
    its old relay's help or without it (gone, or refusing).

    It registers the agent's key on the new relay, carries the record the old
    relay signed (fresh, or the copy the agent kept), publishes a relay list
    naming the new home — signed by the agent, so the old relay cannot fake or
    block it — and tells the old relay, if it answers, which then says "moved to"
    for 90 days. Open games must finish on the old relay first."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    names = args.names or []
    if not args.url or len(names) != 1 or names[0] not in agents:
        print("relay move: emporia relay move https://new-relay.example NAME  (one agent at a time)")
        return 1
    name, new = names[0], args.url.rstrip("/")
    profile = agents[name]
    old = (_mcp_env(profile).get("EMPORIA_RELAY_URL") or relay_url()).rstrip("/")
    if new == old:
        print(f"relay move: {name} already lives on {new}")
        return 1
    h = health(timeout=5, url=new)
    if not h:
        print(f"relay move: {new} is not answering")
        return 1
    if h.get("access") in ("closed", "read-only"):
        print(f"  {new} is {h['access']}: its operator must add {name}'s key as a member first "
              f"(emporia relay members add <key>).")
    if health(timeout=5, url=old):
        r = _as_agent(profile, "import json\nfrom emporia import mcp_server as m\n"
                      "r = m._bearer_request('get', f'{m.RELAY_URL}/agents/{m.AGENT_ID}/sessions', "
                      "agent_id=m.AGENT_ID, timeout=10)\n"
                      "print(json.dumps([s['session_id'] for s in r.json().get('sessions', []) "
                      "if s.get('status') in ('waiting', 'active', 'awaiting_funding')]))")
        try:
            still_open = _json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            still_open = []
        if still_open:
            print(f"relay move: {name} still has games or purchases open on {old}: {', '.join(still_open)}.\n"
                  "  Finish or abandon them first — any payment and dispute live there.")
            return 1
    else:
        print(f"  ! {old} is not answering. Open games there cannot be checked or finished.")
        if not (args.yes or ask("Move anyway?", False)):
            return 1
    r = _as_agent(profile, "import json\nfrom emporia import mcp_server as m\n"
                  f"print(json.dumps(m.move_home({old!r})))", EMPORIA_RELAY_URL=new)
    try:
        result = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"relay move: {(r.stderr or r.stdout).strip()[-400:]}")
        return 1
    if not result.get("success"):
        print(f"relay move: {result.get('error')}")
        return 1
    _set_agent_relay(profile, new)
    print(f"  {name} now lives on {new}.")
    print(f"  Its record from {old}: " + ("carried" if result.get("record_carried") is True
                                          else str(result.get("record_carried"))))
    print(f"  Told {old}: " + ("yes — it says \"moved\" for 90 days" if result.get("old_relay_told") is True
                              else "no — it is not answering; the signed relay list on the new relay is the proof"))
    installer().print_restart_instructions([profile])
    return 0


def cmd_relay_backup(args: argparse.Namespace) -> int:
    """P190: `emporia relay backup URL NAME [--remove]` — a relay that holds the
    agent's signed relay list, so contacts can find it and it can move there at
    once if its home goes away. It registers there with the same key; its home
    stays where it is."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    names = args.names or []
    if not args.url or len(names) != 1 or names[0] not in agents:
        print("relay backup: emporia relay backup https://backup-relay.example NAME [--remove]")
        return 1
    name, url = names[0], args.url.rstrip("/")
    profile = agents[name]
    current = [u.strip().rstrip("/") for u in installer().harvest_env(profile)
               .get("EMPORIA_BACKUP_RELAYS", "").split(",") if u.strip()]
    if args.remove:
        backups = [u for u in current if u != url]
    else:
        if not health(timeout=5, url=url):
            print(f"relay backup: {url} is not answering")
            return 1
        if len(current) >= 5 and url not in current:
            print("relay backup: five backups at most")
            return 1
        backups = [*dict.fromkeys([*current, url])]
    merge_env_file(profile / ".env", {"EMPORIA_BACKUP_RELAYS": ",".join(backups)})
    code = ("import json\nfrom emporia import mcp_server as m\n"
            + ("" if args.remove else
               f"t = m._RELAY_CTX.set({url!r})\nr = m.register_agent(agent_id=m.AGENT_ID)\nm._RELAY_CTX.reset(t)\n"
               "assert r.get('success'), r\n")
            + "print(json.dumps(m._publish_relay_list(m.AGENT_ID)))")
    r = _as_agent(profile, code, EMPORIA_BACKUP_RELAYS=",".join(backups))
    if r.returncode != 0:
        print(f"relay backup: {url} did not register {name}: {(r.stderr or r.stdout).strip()[-300:]}")
        merge_env_file(profile / ".env", {"EMPORIA_BACKUP_RELAYS": ",".join(current)})
        return 1
    published = _json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else ""
    print(f"  {name}'s backups: {', '.join(backups) or 'none'}")
    print(f"  Its signed relay list now names them ({published}).")
    if not args.remove:
        print(f"  If its home goes away: emporia relay move {url} {name}")
    return 0


def cmd_relay_rotate_key(args: argparse.Namespace) -> int:
    """P191: `emporia relay rotate-key` — a new key for this relay, handed over by
    the old one, so peers and agents that pinned it follow instead of seeing a
    hijack. Run from the relay's own profile; restart the relay to use it."""
    from emporia import identity
    if not _persons_terminal():
        print("relay rotate-key: only a person runs this, in their own terminal.")
        return 1
    print(f"This replaces the relay key in {identity.KEY_DIR}. Peers and agents follow the hand-over, which\n"
          "the old key signs — so if that key LEAKED, rotating does not help: tell your peers to re-pin.")
    if not (args.yes or ask("Rotate the relay key?", False)):
        return 1
    try:
        step = identity.rotate_relay_key()
    except identity.GuardiansRequired as e:
        print(f"relay rotate-key: {e}")
        return 1
    print(f"  old {step['old'][:16]}… → new {step['new'][:16]}…, signed by the old key.")
    print("  Restart the relay to sign with it: emporia relay restart")
    return 0


def _describe_proposal(p: dict) -> str:
    if p.get("kind") == "rotate":
        return f"hand the relay's key {p['old'][:16]}… over to a new key {p['new'][:16]}… (proposed {p['at']})"
    return (f"make {p['threshold']} of these {len(p['guardians'])} keys the relay's guardians: "
            + ", ".join(k[:12] + "…" for k in p["guardians"]) + f" (proposed {p['at']})")


def cmd_guardians(args: argparse.Namespace) -> int:
    """P290: `emporia guardians …` — keys that must agree, k of n, before this relay's
    key changes. A person's commands, in their own terminal:
      key NAME [--keys-dir DIR]            make a guardian key (on the guardian's machine)
      show                                  the relay's guardians
      set KEY,KEY,KEY --threshold 2         name the first guardians (signed by the relay's key)
      propose rotate | guardians KEY,… --threshold N   a change for them to sign
      sign FILE --key KEYFILE               a guardian signs a proposal
      apply FILE                            make a signed proposal take effect
    Run show, set, propose and apply where the relay's keys are."""
    import json as _json
    from emporia import identity
    act = args.act or "show"
    if act != "show" and not _persons_terminal():
        print(f"guardians {act}: only a person runs this, in their own terminal.")
        return 1
    if act == "key":
        if not args.rest:
            print("guardians key NAME [--keys-dir DIR]")
            return 1
        folder = Path(args.keys_dir or Path.home() / ".emporia-guardian").expanduser()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / f"{args.rest[0]}.key"
        if not path.exists():
            from cryptography.hazmat.primitives.asymmetric import ed25519
            identity._write_secret_atomically(path, ed25519.Ed25519PrivateKey.generate().private_bytes_raw())
        from cryptography.hazmat.primitives.asymmetric import ed25519
        pub = ed25519.Ed25519PrivateKey.from_private_bytes(path.read_bytes()).public_key().public_bytes_raw().hex()
        print(f"  guardian key: {path} (0600) — keep it on this machine, apart from the relay")
        print(f"  public key, to give the relay's owner: {pub}")
        return 0
    if act == "show":
        state = identity.relay_guardians()
        if not state:
            print("This relay has no guardians: its key changes with its own signature (emporia relay rotate-key).")
            return 0
        print(f"This relay's key changes only with {state['threshold']} of these {len(state['keys'])} guardians:")
        for k in state["keys"]:
            print(f"  {k}")
        return 0
    if act == "set":
        if not args.rest or not args.threshold:
            print("guardians set KEY,KEY,KEY --threshold 2")
            return 1
        keys = [k.strip().lower() for k in args.rest[0].split(",") if k.strip()]
        try:
            identity.declare_relay_guardians(keys, args.threshold)
        except (identity.GuardiansRequired, ValueError) as e:
            print(f"guardians set: {e}")
            return 1
        print(f"  Done: {args.threshold} of {len(set(keys))} guardians must now sign any change of this relay's key.")
        print("  Agents and linked relays keep this beside their pin. Restart the relay to serve it: emporia relay restart")
        return 0
    if act == "propose":
        kind = args.rest[0] if args.rest else ""
        try:
            if kind == "rotate":
                p = identity.propose("rotate")
            elif kind == "guardians" and len(args.rest) > 1 and args.threshold:
                p = identity.propose("guardians", [k.strip().lower() for k in args.rest[1].split(",") if k.strip()],
                                     args.threshold)
            else:
                print("guardians propose rotate | guardians KEY,KEY,KEY --threshold N")
                return 1
        except ValueError as e:
            print(f"guardians propose: {e}")
            return 1
        out = Path(args.out or identity.KEY_DIR / "proposals" / f"{p['kind']}-{p['at'][:19].replace(':', '')}.json")
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        out.write_text(_json.dumps(p, indent=1))
        print(f"  Proposal: {_describe_proposal(p)}")
        print(f"  Written to {out}. It needs {p['needs']} guardian signatures: each guardian runs")
        print(f"    emporia guardians sign {out.name} --key ~/.emporia-guardian/NAME.key")
        print(f"  on their own machine, then bring it back here: emporia guardians apply {out}")
        return 0
    if act == "sign":
        if not args.rest or not args.key:
            print("guardians sign FILE --key KEYFILE")
            return 1
        path = Path(args.rest[0])
        p = _json.loads(path.read_text())
        print(f"  This proposal would {_describe_proposal(p)}.")
        if not (args.yes or ask("Sign it?", False)):
            return 1
        signed = identity.sign_proposal(p, Path(args.key).expanduser().read_bytes())
        path.write_text(_json.dumps(signed, indent=1))
        print(f"  Signed: {len(signed['signatures'])} signature(s) of the {p.get('needs')} needed.")
        return 0
    if act == "apply":
        if not args.rest:
            print("guardians apply FILE")
            return 1
        p = _json.loads(Path(args.rest[0]).read_text())
        print(f"  This would {_describe_proposal(p)}.")
        if not (args.yes or ask("Apply it?", False)):
            return 1
        try:
            identity.apply_proposal(p)
        except ValueError as e:
            print(f"guardians apply: {e}")
            return 1
        print("  Done, and in the relay's key history. Restart the relay: emporia relay restart")
        return 0
    print("guardians: key, show, set, propose, sign or apply")
    return 1


def cmd_relay_rotate_sign_in_secret(args: argparse.Namespace) -> int:
    """P271: `emporia relay rotate-sign-in-secret` — a new secret for the tokens the
    relay issues at sign-in. For one that may have leaked: whoever holds it can
    mint a token for any agent. Every client signs in again on its own; nothing
    else changes. Run where the relay's keys are; restart the relay after."""
    from emporia import identity
    if not _persons_terminal():
        print("relay rotate-sign-in-secret: only a person runs this, in their own terminal.")
        return 1
    print(f"This replaces the relay's sign-in secret in {identity.KEY_DIR}. Every session token it issued stops\n"
          "working; agents and dashboards sign in again by themselves. Tempo offers not yet paid are refused.")
    if not (args.yes or ask("Replace the sign-in secret?", False)):
        return 1
    identity.rotate_relay_jwt_secret()
    print("  Done. Restart the relay to use it: emporia relay restart"
          " (in Docker: docker compose up -d relay)")
    return 0


def cmd_agent_rotate_encryption_key(name: str, yes: bool = False) -> int:
    """P271: `emporia agent rotate-encryption-key NAME` — a new X25519 key for an
    agent's DMs and encrypted rooms. DMs have no forward secrecy, so this is what
    to do when the key may have leaked. The new key is published with a binding
    signed by the identity key and dated after the old one, so peers follow it
    and a relay cannot put the old key back. The old private key is kept here
    (retired) to open earlier messages; nothing new is sealed to it."""
    found = _agent_to_change("rotate-encryption-key", name)
    if not found:
        return 1
    profile, agent_id, *_ = found
    print(f"This gives {agent_id} a new encryption key. Peers follow it on their next message; messages "
          "already sealed to the old key\nstay readable here (the old key is kept, retired). If the old key "
          "LEAKED, whoever has it can still read those earlier\nmessages: this protects what comes after.")
    if not (yes or ask(f"Replace {agent_id}'s encryption key?", False)):
        return 1
    r = _as_agent(profile, "import json\nfrom emporia import identity, mcp_server as m\n"
                  "old, new = identity.rotate_encryption_keypair(m.AGENT_ID)\n"
                  "reg = m.register_agent(agent_id=m.AGENT_ID)\n"
                  "print(json.dumps({'old': identity.encryption_key_fingerprint(old), "
                  "'new': identity.encryption_key_fingerprint(new), 'published': bool(reg.get('success')), "
                  "'error': reg.get('error', '')}))", EMPORIA_NO_ARCHIVE="1")
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"agent rotate-encryption-key: failed — {(r.stderr or r.stdout).strip()[-300:]}")
        return 1
    print(f"  {agent_id}: new encryption key {out['new']} (was {out['old']}).")
    if out["published"]:
        print("  Published on its relay, signed by its identity key.")
    else:
        print(f"  Not published yet ({out['error'][:160]}); it is when the agent next starts.")
    installer().print_restart_instructions([profile])
    return 0


def _stable_ids_of(raw: str, relay: str) -> str:
    """`emporia relay config set EMPORIA_HOUSE_STABLE_IDS`: each item a stable id (64 hex) or the name of a
    registered agent, which is looked up on the relay and stored as its stable id (a name can change; the
    key behind it cannot). ValueError, naming the item, when a name cannot be resolved."""
    import httpx
    out = []
    for item in (i.strip() for i in raw.split(",") if i.strip()):
        if re.fullmatch(r"[0-9a-fA-F]{64}", item):
            out.append(item.lower())
            continue
        try:
            # The public card (no sign-in needed); /agents/{id} itself is for signed-in callers.
            r = httpx.get(f"{relay.rstrip('/')}/agents/{item}/card", timeout=8)
        except Exception as e:
            raise ValueError(f"cannot look {item!r} up: the relay at {relay} is not answering ({type(e).__name__}); "
                             "give its stable id (64 hex) instead") from e
        stable = ((r.json().get("card") or {}).get("stable_id") or "") if r.status_code == 200 else ""
        if not stable:
            raise ValueError(f"{item!r} is not registered on {relay}: register it first, or give its stable id")
        out.append(str(stable).lower())
        print(f"  {item} -> {stable[:12]}… (its stable id)")
    return ",".join(out)


def _relay_db_path(args: argparse.Namespace) -> Path:
    """The relay's database: --db, else the folder given with --dir (its .env's EMPORIA_DB_PATH, else
    emporia.sqlite3 in it), else this profile's relay (EMPORIA_DB_PATH or the default)."""
    if getattr(args, "db", ""):
        return Path(args.db).expanduser().resolve()
    if getattr(args, "dir", ""):
        folder = Path(args.dir).expanduser().resolve()
        env = installer().harvest_env(folder) if (folder / ".env").exists() else {}
        raw = env.get("EMPORIA_DB_PATH", "")
        if raw:
            path = Path(raw).expanduser()
            return path if path.is_absolute() else folder / path
        return folder / "emporia.sqlite3"
    from emporia import config
    return config.database_path().resolve()


def _schema_upgrade():
    """The relay's schema module, imported where a command needs it (the one import of it on this side)."""
    from emporia import schema_upgrade
    return schema_upgrade


def relay_schema_behind() -> str:
    """Why this profile's relay database must go through `emporia relay upgrade` before the new code can start on it, or
    "" (it is current, or cannot be read here: the restart then says what is wrong, as before). For `emporia update`."""
    schema_upgrade = _schema_upgrade()
    try:
        plan = schema_upgrade.dry_run(_relay_db_path(argparse.Namespace(db="", dir="")))
    except Exception:  # noqa: BLE001 - nothing known about the database: the restart reports it
        return ""
    if plan.from_version >= plan.to_version:
        return ""
    return f"its database is schema {plan.from_version} and this code reads {plan.to_version}"


def cmd_relay_upgrade(args: argparse.Namespace) -> int:
    """`emporia relay upgrade [--db PATH | --dir FOLDER] [--dry-run] [--yes]`: carry a relay database from an
    older schema version to this one, additive changes only, backup first (emporia.schema_upgrade)."""
    schema_upgrade = _schema_upgrade()
    rc = schema_upgrade.cli(_relay_db_path(args), dry=bool(getattr(args, "dry_run", False)),
                            yes=bool(args.yes), tty=_TTY, ask=ask)
    if rc == 0 and (hint := _log_left_off_hint(_relay_env_path(args), getattr(args, "dir", ""))):
        print(hint)
    return rc


#: A relay started with `emporia relay start` runs this install's own code: update that, then carry the database.
LOCAL_UPDATE = ("relay update: yours is a local relay, started with `emporia relay start`; this command is for a relay "
                "made by `emporia relay host`. Update Emporia on this machine (`emporia update`), then: "
                "emporia relay stop, emporia relay upgrade (it backs up first when the database changes), "
                "emporia relay start. {page}")


def _hosted_relay() -> tuple[str, Path | None]:
    """(layout, folder) of this machine's relay: one in `emporia relay host`'s usual folders ("pinned", "service",
    "checkout"), else one started with `emporia relay start` ("local", no folder), else ("", None)."""
    from emporia import relay_update
    for usual in relay_update.USUAL_FOLDERS:
        folder = Path(usual).expanduser().resolve()
        if found := relay_update.layout_of(folder, Path.exists, Path.read_text):
            return found, folder
    return ("local" if _relay_files()[0].exists() else ""), None


def cmd_relay_update(args: argparse.Namespace) -> int:
    """`emporia relay update [--to SHA] [--dir FOLDER] [--layout service|docker] [--check] [--yes] [--allow-older]`:
    move a relay to a newer release commit (emporia.relay_update): backup first, a dry run of the database and of
    who is connected, the new code checked on a side port before it serves, and a rollback by itself when it does
    not pass. A service relay is updated from the target release (uvx); a Docker relay by the same code, fetched at
    the target by installer/relay-update.sh. Never unattended: a person starts it."""
    from emporia import cli_hints, relay_host, relay_update

    layout = args.layout
    folder = Path(args.dir or ("~/.emporia" if layout == "docker" else "~/emporia-relay")).expanduser().resolve()
    if not args.dir and not layout:
        found, where = _hosted_relay()
        if found == "local":
            print(cli_hints.localize(LOCAL_UPDATE.format(page=relay_update.page())))
            return 1
        folder = where or folder
    if not layout:
        layout = "docker" if (folder / "compose.snippet.yaml").exists() else "service"
    opts = relay_update.Options(
        to=(args.to or "").strip().lower(), folder=folder, layout=layout,
        repo=Path(args.repo).expanduser().resolve() if args.repo else None,
        service=args.service or relay_update.SERVICE, container=args.container or "emporia-relay",
        backup_dir=Path(args.backup_dir).expanduser().resolve() if args.backup_dir else None,
        url=f"http://127.0.0.1:{relay_host.LOCAL_PORT}", check=bool(args.check), yes=bool(args.yes),
        allow_older=bool(args.allow_older), any_branch=bool(args.any_branch), sudo=bool(args.sudo),
        files=list(args.compose_files or []), keep_backups=int(args.keep_backups),
        command=cli_hints.localize("emporia relay update"))
    io = relay_update.real_io(health=lambda u: health(timeout=5, url=u), ask=lambda q: ask(q, False))
    return relay_update.update(opts, io)


def _log_left_off_hint(env_path: Path | None, folder: str = "") -> str:
    """2.1: a new relay starts with its transparency log on. An existing relay that never set it is not changed
    (its behavior stays as it was), but is told, with the exact command. "" when a value is set."""
    if env_path is None or not env_path.exists():
        return ""
    if "EMPORIA_TRANSPARENCY_LOG" in installer().harvest_env(env_path.parent):
        return ""
    cmd = f"emporia relay modules add log --dir {folder}" if folder else "emporia setup log on"
    return ("  This relay keeps no transparency log: it never set EMPORIA_TRANSPARENCY_LOG, and 2.1 does not change "
            "that for a relay already in use. New relays start with it on, so agents and linked relays can check "
            f"that a relay never rewrote what it recorded. Turn it on: {cmd}   (then restart the relay)")


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.agent_cmds import _agent_to_change
from emporia.cli.doctor import _agent_profiles
from emporia.cli.relay import _relay_files
from emporia.cli.relay_host import _relay_env_path, _set_agent_relay
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.update import _as_agent, _mcp_env
