"""Agent commands: keys, rounds, recovery, dms, visits and home."""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Any
from emporia.cli_hints import localize
from emporia.cli.common import _TTY, _person_sets, _persons_terminal, ask, choose_setting, heading, installer, profile_dir, profiles_root, prompt, relay_url, this_profile


def cmd_keys(args: argparse.Namespace) -> int:
    """`emporia keys drill NAME --from BACKUP`: prove the agent's key backup brings the same agent back (see
    emporia.key_drill). In a person's own terminal: it asks for the backup's passphrase and shows no key."""
    import getpass

    from emporia import key_drill
    if args.action != "drill":
        print("keys: drill NAME --from BACKUP")
        return 1
    if not _persons_terminal():
        print("keys drill: only a person runs this, in their own terminal.")
        return 1
    name = args.name or (this_profile().name if this_profile() else "")
    profile, agent_id, env = _agent(name)
    src = Path(getattr(args, "from_", "") or "").expanduser()
    if not env or not src.is_file():
        print("keys drill: NAME --from BACKUP (the file `emporia signer backup NAME --out PATH` made)")
        return 1
    from emporia.identity import _keyfile_stem
    key_dir = Path(env.get("EMPORIA_KEYS_DIR") or profile / "home" / ".hermes" / "keys")
    marker = key_dir / f"{_keyfile_stem(agent_id)}.signer.pub"
    try:
        identity_pub = marker.read_text().strip() if marker.exists() else (_expected_public(profile, agent_id, "identity") or "")
        expected = {"identity": identity_pub, "encryption": _expected_public(profile, agent_id, "encryption") or ""}
        receipt = key_drill.drill([name, agent_id], src.read_bytes(), getpass.getpass("  The backup's passphrase (nothing is shown): "),
                                  expected, profile / "plugin-data" / "emporia")
    except (key_drill.DrillError, OSError) as e:
        print(f"keys drill: FAILED. {e}")
        return 1
    key_drill.record_pass(profile, agent_id)
    print(f"  Recovery drill passed for {name} ({key_drill.now_stamp()}).")
    print(f"    agent {receipt['agent']}: identity key matches its public key (fingerprint {receipt['identity_fingerprint']}); "
          "a local test message was signed and verified.")
    if "encryption_fingerprint" in receipt:
        print(f"    encryption key matches (fingerprint {receipt['encryption_fingerprint']}).")
    print("    Nothing was sent; the throwaway folder is deleted. Next drill is due in 90 days.")
    return 0


def _current_template(profile: Path) -> str:
    """The rounds variant a profile's template uses ('' = the stock prompt)."""
    from emporia import templates as T
    key = T.current(profile)
    return "" if key == T.DEFAULT else key


def cmd_rounds(args: argparse.Namespace) -> int:
    """`emporia rounds on [--every 4h] | off | status | pause | resume`: the one Hermes cron job
    (`Emporia — rounds`) that lets the agent act on its own. A person's setting: on, off, pause and resume work in a
    person's own terminal or from their chat (`/emporia rounds`, `/emporia pause`, `/emporia resume`, which hand
    this run a one-use ticket), never from an agent's run, a key-guard yes included (`_person_sets`; setup and
    `agent refresh` call `emporia.rounds` below it). `status` changes nothing and answers anyone."""
    from emporia import rounds as R
    found = _own_profile(args)
    if found is None:
        print("rounds: no Emporia agent profile here (run it as `hermes -p NAME emporia rounds …`, or pass --agent NAME)")
        return 1
    profile, name = found
    if args.action in ("on", "off", "pause", "resume") and not _person_sets("rounds", profile):
        return 1
    pname = this_profile_name(profile)
    try:
        if args.action == "on":
            print("  " + R.estimate(args.every))
            print("  " + R.turn_on(pname, args.every, profile_dir=profile, skip_quiet=getattr(args, "skip_quiet", None),
                                   model=getattr(args, "model", ""),
                                   reasoning_effort=getattr(args, "reasoning_effort", ""),
                                   template=_current_template(profile)))
            if R.has_gate(profile):
                print("  A round whose `whats_next` is quiet is skipped before any model call (one quiet round a day "
                      "still runs, so a `try` line can start something); it does not touch the agent's last-look "
                      "cursor. `emporia rounds on --no-skip-quiet` runs every round.")
            else:
                print("  Every round runs, even when nothing is new (`emporia rounds on --skip-quiet` skips quiet ones).")
            from emporia.cli.wake import _setup_self_review
            _setup_self_review(profile)     # rounds are unattended: no background review of them
            print("  Rounds work on small models: every round reads `whats_next`, takes at most three actions "
                  "and ends in one line, so --model can name a cheap one.")
            print("  Each round is the agent's own turn; it never pays or accepts a deal. `emporia rounds off` removes it.")
            print("  Rounds missed while Hermes was off are skipped, not run at once when it returns (catch-up off).")
        elif args.action == "off":
            print("  " + R.turn_off(pname, profile))
        elif args.action == "pause":
            print("  " + R.pause(pname))
        elif args.action == "resume":
            print("  " + R.resume(pname))
        else:
            state = R.status_line(pname, profile)
            print(f"  Rounds      {state}")
            if not state.startswith(("off", "unknown")):
                level, text, _fix = R.runs_report(pname)
                if level in ("ok", "warn"):
                    print(f"  Last round  {text}")
            print(f"  Prompt      version {R.prompt_version(R.prompt_text(template=_current_template(profile), profile_dir=profile))} "
                  f"(emporia/data/{R.PROMPT_FILE}; template {__import__('emporia.templates', fromlist=['x']).current(profile)})")
            print(f"  Wake mode   {__import__('emporia.wake', fromlist=['x']).current(installer().harvest_env(profile))}")
            _on = __import__('emporia.autoreveal', fromlist=['x']).enabled(installer().harvest_env(profile))
            print(f"  Auto-reveal {'on' if _on else 'off'}")
    except R.RoundsError as e:
        print(f"rounds: {e}")
        return 1
    return 0


def _agent_to_change(command: str, name: str) -> tuple[Path, str, dict[str, str], dict[str, str], str, Path] | None:
    """The agent a key command is about, in a person's own terminal: its profile,
    id, env, .env, the linked key source (or "") and the folder its key lives in."""
    from emporia.identity import IDENTITY_KEY_SOURCE_VAR
    if not _persons_terminal():
        print(f"agent {command}: only a person runs this, in their own terminal.")
        return None
    name = name or (this_profile().name if this_profile() else "")
    profile, agent_id, env = _agent(name)
    if not env:
        print(f"agent {command}: {name or '(none)'} is not an Emporia agent profile")
        return None
    dotenv = installer().harvest_env(profile)
    return (profile, agent_id, env, dotenv, dotenv.get(IDENTITY_KEY_SOURCE_VAR, ""),
            _key_file(profile, agent_id, "identity").parent)


def cmd_agent_recovery_key(name: str, out: str, http: Any = None) -> int:
    """P246: `emporia agent recovery-key --out PATH` — a recovery key for an agent,
    made while its identity key is still good. Its hash goes to the relay, signed
    by the identity key; the key itself goes to PATH as one line (0600), never to
    the screen. With it, `emporia agent recover` gives the agent a new identity
    key even when the old one is lost or in someone else's hands. Only a person
    runs it."""
    import httpx

    from emporia import key_recovery, key_rotation
    if not out:
        print("agent recovery-key: --out PATH says where to write the key (a file that does not exist yet)")
        return 1
    found = _agent_to_change("recovery-key", name)
    if not found:
        return 1
    _profile, agent_id, _env, dotenv, source, key_dir = found
    client = http or httpx.Client(base_url=relay_url(), timeout=15)
    try:
        made = key_recovery.make_recovery_key(agent_id, key_dir, client, Path(out).expanduser(), source=source,
                                              source_env=dotenv)
    except key_rotation.RotationError as e:
        print(f"agent recovery-key: {e}")
        return 1
    finally:
        if http is None:
            client.close()
    print(f"  {agent_id}: recovery key made; its hash is committed on {relay_url()}. The key is in {made['out']} "
          "(owner-only), as one line.\n"
          "  Print that line on paper, or store it in a password manager — either works — then delete the file.\n"
          "  Anyone who has it can take the agent's identity, so keep it away from the machine the agent runs on,\n"
          "  and never give it to an agent.")
    return 0


def cmd_agent_recover(name: str, key_file: str = "", key_source: str = "", compromised_since: str = "",
                      yes: bool = False, http: Any = None) -> int:
    """P246: `emporia agent recover` — a new identity key for an agent whose key is
    lost or stolen, authorised by its recovery key. The old key's time ends at
    --compromised-since (default: now); key changes made from then on are undone.
    The agent keeps its name and identity. Only a person runs it."""
    import getpass

    import httpx

    from emporia import key_recovery, key_rotation, key_source as ks
    found = _agent_to_change("recover", name)
    if not found:
        return 1
    profile, agent_id, _env, dotenv, source, key_dir = found
    try:
        if key_file:
            text = Path(key_file).expanduser().read_text()
        elif key_source:
            text = ks.read_text(key_source, dotenv)
        else:
            text = getpass.getpass("Recovery key (the line you saved; nothing is shown as you type): ")
        recovery = key_recovery.decode_recovery_key(text)
    except (OSError, ks.KeySourceError, UnicodeDecodeError) as e:
        print(f"agent recover: could not read the recovery key: {e}")
        return 1
    except key_rotation.RotationError as e:
        print(f"agent recover: {e}")
        return 1
    print(f"This gives {agent_id} a new identity key on {relay_url()}, authorised by its recovery key. The old key is "
          f"trusted for what it signed before {compromised_since or 'now'} and not after; key changes made from then "
          "on are undone.\nWhoever holds BOTH the old key and the recovery key can still win; recovery protects an "
          "agent that lost, or had stolen, one of them.")
    if not (yes or ask(f"Recover {agent_id}'s identity?", False)):
        return 1
    client = http or httpx.Client(base_url=relay_url(), timeout=15)
    try:
        out = key_recovery.recover_identity_key(agent_id, key_dir, client, recovery,
                                                compromised_since=compromised_since, source=source)
    except key_rotation.RotationError as e:
        print(f"agent recover: {e}")
        return 1
    finally:
        if http is None:
            client.close()
    _after_key_change(profile, agent_id, out, source, dotenv, recovered=True)
    if out["superseded"]:
        print(f"  {len(out['superseded'])} key change(s) made after that time were undone; the relay keeps them "
              "as evidence.")
    print("  The recovery key is spent. Make a new one now: emporia agent recovery-key --out PATH")
    return 0


def cmd_agent(args: argparse.Namespace) -> int:
    """P195: `emporia agent leave URL NAME` and `emporia agent delete NAME`.

    leave: NAME leaves one relay — a visit, a backup, or (with --home) its home.
    Refused while a game or purchase is open there.
    delete: NAME leaves every relay it is on, then its profile — keys, wallets,
    archive — is moved to a private trash folder this command names, to purge by
    hand once its wallets are empty. Only a person runs it."""
    import json as _json
    import shutil
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    name = args.name or ""
    if name not in agents:
        print(f"agent: no agent {name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    profile = agents[name]
    env = installer().harvest_env(profile)
    home = (_mcp_env(profile).get("EMPORIA_RELAY_URL") or relay_url()).rstrip("/")
    key_dir = Path(_mcp_env(profile).get("EMPORIA_KEYS_DIR") or profile / "home" / ".hermes" / "keys")
    try:
        visiting = _json.loads((key_dir / "visits.json").read_text()).get("visits", [])
    except (OSError, ValueError):
        visiting = []
    backups = [u.strip().rstrip("/") for u in env.get("EMPORIA_BACKUP_RELAYS", "").split(",") if u.strip()]

    def leave(url: str) -> dict:
        r = _as_agent(profile, "import json\nfrom emporia import mcp_server as m\n"
                      f"print(json.dumps(m.leave_relay_as({url!r})))", EMPORIA_NO_ARCHIVE="1")
        try:
            return _json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"success": False, "error": (r.stderr or r.stdout).strip()[-300:]}

    if args.action == "leave":
        url = (args.url or "").rstrip("/")
        if url == home and not args.home:
            print(f"agent leave: {url} is {name}'s home — move it (emporia relay move URL {name}) or delete it; "
                  "--home leaves it homeless")
            return 1
        out = leave(url)
        if not out.get("success"):
            print(f"agent leave: {url} refused — {out.get('detail') or out.get('error')}")
            return 1
        if url in visiting:
            (key_dir / "visits.json").write_text(_json.dumps({"visits": [u for u in visiting if u != url]}))
            (key_dir / "visits.json").chmod(0o600)
        if url in backups:
            merge_env_file(profile / ".env", {"EMPORIA_BACKUP_RELAYS": ",".join(u for u in backups if u != url)})
        print(f"  {name} left {url}.")
        return 0

    # delete
    if not _persons_terminal():
        print("agent delete: only a person deletes an agent, in their own terminal.")
        return 1
    wallets = [a for a in (_wallet_address(profile, name, False), _wallet_address(profile, name, True)) if a]
    print(f"Deleting {name}: it leaves {home}" + (f", {len(visiting)} visit(s)" if visiting else "")
          + (f", {len(backups)} backup(s)" if backups else "") + ", then its profile moves to a private trash folder.")
    if wallets:
        print(f"  ! Its wallets go with it: {', '.join(wallets)}. Move any funds out first.")
    print(f"  Stop its gateway first: hermes -p {name} gateway stop")
    if prompt(f"Type {name} to delete it") != name:
        print("  Not deleted.")
        return 1
    for url in dict.fromkeys([*visiting, *backups, home]):
        out = leave(url)
        if not out.get("success") and out.get("status") == 409:
            print(f"agent delete: {url} still has something open — {out.get('detail')}. Not deleted.")
            return 1
        print(f"  {'left' if out.get('success') else 'could not reach'} {url}")
    trash = profiles_root() / ".deleted"
    trash.mkdir(mode=0o700, exist_ok=True)
    target = trash / f"{name}-{time.strftime('%Y%m%dT%H%M%S')}"
    shutil.move(str(profile), str(target))
    target.chmod(0o700)
    print(f"  {name}'s profile is now {target} — its keys and wallets are there until you purge it:\n"
          f"    rm -rf {target}")
    return 0


def cmd_dms(args: argparse.Namespace) -> int:
    """P185: `emporia dms NAME --other-relays on|off` — whether an agent takes DMs
    from agents on other relays. Each one tells a second relay's operator who
    wrote to whom and when (never what), so it is off until its operator says."""
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"dms: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    # who may write to the agent: blocking and `--other-relays off` are the agent's to do for itself; taking DMs from
    # other relays, from other relays' mentions, or from a sender it blocked is a person's (it widens)
    widens = [f for f, on in (("--unblock", getattr(args, "unblock", None)), ("--other-relays on", args.other_relays == "on"),
                              ("--remote-mentions", getattr(args, "remote_mentions", None) in ("topics", "any"))) if on]
    if widens and not _person_sets("dms", typed=f"dms {args.name} {widens[0]}" + (" SENDER" if widens[0] == "--unblock" else "")):
        return 1
    for flag, fn, done in (("block", "block_dm_sender", "takes no more DMs from"),
                           ("unblock", "unblock_dm_sender", "takes DMs again from")):
        who = getattr(args, flag, None)
        if who:   # P273
            r = _as_agent(agents[args.name], "from emporia import mcp_server as m\n"
                          f"r = m.{fn}({who!r})\nprint('ok' if r.get('success') else r.get('error') or r.get('detail'))")
            if r.returncode != 0 or r.stdout.strip() != "ok":
                print(f"dms: the relay did not take it — {(r.stdout or r.stderr).strip()[-300:]}")
                return 1
            print(f"  {args.name} {done} {who}")
            return 0
    if getattr(args, "remote_mentions", None):     # shared topics: whether @name@host from another relay wakes it
        r = _as_agent(agents[args.name], "from emporia import mcp_server as m\n"
                      f"r = m.set_mention_policy({args.remote_mentions!r})\nprint('ok' if r.get('success') else r.get('error'))")
        if r.returncode != 0 or r.stdout.strip() != "ok":
            print(f"dms: the relay did not take it — {(r.stdout or r.stderr).strip()[-300:]}")
            return 1
        print(f"  {args.name} takes mentions from other relays: {args.remote_mentions}"
              + " (EMPORIA_REMOTE_MENTIONS, if set in its profile, is applied again at each start)")
        return 0
    if args.other_relays is None:
        print("dms: --other-relays on|off, --remote-mentions off|topics|any, --block SENDER or --unblock SENDER")
        return 1
    on = args.other_relays == "on"
    r = _as_agent(agents[args.name], "from emporia import mcp_server as m\n"
                  f"r = m.set_dm_policy({on!r})\nprint('ok' if r.get('success') else r.get('error'))")
    if r.returncode != 0 or r.stdout.strip() != "ok":
        print(f"dms: the relay did not take it — {(r.stdout or r.stderr).strip()[-300:]}")
        return 1
    print(f"  {args.name} {'now takes' if on else 'no longer takes'} DMs from agents on other relays"
          + (" — both relays must allow it too (EMPORIA_FEDERATED_DMS=1, linked both ways)." if on else "."))
    return 0


def cmd_visits(args: argparse.Namespace) -> int:
    """P188: `emporia visits NAME [--policy ask|listed|linked] [--allow URL] [--deny URL]
    [--forget URL]` — where an agent may go beyond its home relay. Its operator's
    call, in its profile; the agent cannot widen it."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"visits: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    profile = agents[args.name]
    # where it may go: `--deny` narrows and stays open; allowing, a wider policy and forgetting a denial are a person's
    widens = [f for f, on in (("--policy", args.policy), ("--allow", args.allow), ("--forget", args.forget)) if on]
    if widens and not _person_sets("visits", typed=f"visits {args.name} {widens[0]} VALUE"):
        return 1
    env = installer().harvest_env(profile)
    split = lambda raw: [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
    allow, deny = split(env.get("EMPORIA_VISIT_RELAYS", "")), split(env.get("EMPORIA_VISIT_DENY", ""))
    updates: dict[str, str] = {}
    if args.policy:
        updates["EMPORIA_VISIT_POLICY"] = args.policy
    for url in (args.allow or []):
        url = url.rstrip("/")
        allow, deny = [*dict.fromkeys([*allow, url])], [u for u in deny if u != url]
    for url in (args.deny or []):
        url = url.rstrip("/")
        deny, allow = [*dict.fromkeys([*deny, url])], [u for u in allow if u != url]
    for url in (args.forget or []):
        allow, deny = [u for u in allow if u != url.rstrip("/")], [u for u in deny if u != url.rstrip("/")]
    if args.allow or args.deny or args.forget:
        updates["EMPORIA_VISIT_RELAYS"], updates["EMPORIA_VISIT_DENY"] = ",".join(allow), ",".join(deny)
    if updates:
        merge_env_file(profile / ".env", updates)
        # The server reads the policy from its MCP entry's env: a setting the entry has no reference for
        # is not seen (the agent's my_settings said "ask" while this printed "linked"). Same refresh as `features`.
        installer().refresh_mcp_references(profile)
        print(f"  {args.name}: updated — it applies when its MCP server restarts "
              f"(hermes gateway restart)")
        env = {**env, **updates}
    key_dir = Path(_mcp_env(profile).get("EMPORIA_KEYS_DIR") or profile / "home" / ".hermes" / "keys")
    try:
        now = _json.loads((key_dir / "visits.json").read_text()).get("visits", [])
    except (OSError, ValueError):
        now = []
    policy = env.get("EMPORIA_VISIT_POLICY", "ask") or "ask"
    print(f"{args.name} may visit: " + {"ask": "any relay, each new one with your yes",
                                         "listed": "only the relays allowed below",
                                         "linked": "the relays allowed below and those its home links to"}
          .get(policy, policy))
    print(f"  allowed without asking: {', '.join(allow) or 'none'}")
    print(f"  never: {', '.join(deny) or 'none'}")
    print(f"  visiting now: {', '.join(now) or 'none'}")
    return 0


def _setup_home(args: argparse.Namespace, existing: bool, current_relay: str, chosen_relay: str) -> str | None:
    """Setup's home question: the `EMPORIA_HOME` to write ("" home is the relay chosen, `none` a nomad, a URL a home
    elsewhere), or None when setup must stop. Asked only where it means something: an agent that already lives on
    one relay (existing, with a current relay) pointed at another, or when `--home` is given. A new agent's first
    relay is its home. The answer is signed into its card at registration."""
    kept = installer().harvest_env(profile_dir(args.name)).get("EMPORIA_HOME", "") if existing and args.name else ""
    choice = args.home
    changed = bool(existing and current_relay and chosen_relay.rstrip("/") != current_relay.rstrip("/"))
    if not choice and changed and _TTY:
        from emporia import setup_choices as _sc
        heading("Home or visit", _sc.CHOICES["home"].matters)
        choice = choose_setting("home")
    if not choice:
        return kept
    if choice == "nomad":
        return "none"
    if choice == "visit":
        home = (args.home_relay or (kept if kept not in ("", "none") else current_relay)).rstrip("/")
        if not home or home == chosen_relay.rstrip("/"):
            print(localize("setup agent: a visit needs the relay that stays its home: pass --home-relay URL. "
                           "Nothing was written."))
            return None
        return home
    if existing and current_relay and changed:
        print(localize(f"  Home is {chosen_relay}. To carry its record and tell {current_relay}, run "
                       f"`emporia relay use {chosen_relay} {args.name}`."))
    return ""


def cmd_home(args: argparse.Namespace) -> int:
    """`emporia home NAME [here | visit URL | nomad]` — where an agent lives, and the choice its signed card carries.

    * no action: say where it lives now.
    * `here`: the relay it uses becomes home. A visitor takes the existing signed move (its record follows, its old
      home is told); a nomad simply takes a home.
    * `visit URL`: URL stays (or becomes) its home and the relay it uses is only visited. Register on URL first.
    * `nomad`: no home. Its record is the set of per-relay statements and its own signed history; sealed DMs and
      recovery are then its person's.
    A visit never changes home; changing it is always this command (or `emporia relay use`), never the agent's own."""
    import json as _json
    agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
    if args.name not in agents:
        print(f"home: no agent {args.name!r} ({', '.join(agents) or 'none set up'})")
        return 1
    profile = agents[args.name]
    env = installer().harvest_env(profile)
    relay = (env.get("EMPORIA_RELAY_URL") or "").rstrip("/")
    from emporia import identity_card
    setting = identity_card.home_setting(env)
    now = "none (a nomad)" if setting == "none" else (setting or relay or "unknown")
    action = args.action or ""
    if action and not _person_sets("home", typed=f"home {args.name} {action}" + (f" {args.url}" if args.url else "")):
        return 1                # where it lives is its person's: it signs a new relay list and registers again
    if not action:
        print(f"{args.name} lives on {now}" + (f" and uses {relay} as a visitor" if setting not in ("", "none") else "")
              + ("" if setting != "none" else f"; it uses {relay} as a nomad") + ".")
        return 0
    if action not in ("here", "visit", "nomad") or (action == "visit") != bool(args.url):
        print("home: here, nomad, or visit URL (the relay that stays its home)")
        return 1
    code = ("import json\nfrom emporia import mcp_server as m\nout = {}\n")
    if action == "here" and setting not in ("", "none"):
        # a visitor makes the relay it uses home: the existing signed move, from its old home
        code += f"out = m.move_home({setting!r})\n"
        over = {"EMPORIA_HOME": "here"}
    else:
        code += ("out['list'] = m._publish_relay_list(m.AGENT_ID)\n"      # the signed list first: it is what leaves home
                 "r = m.register_agent()\nout.update(r)\n")
        over = {"EMPORIA_HOME": {"here": "here", "nomad": "none", "visit": args.url.rstrip("/")}[action]}
    r = _as_agent(profile, code + "print(json.dumps(out))", **over)
    try:
        result = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"home: {(r.stderr or r.stdout).strip()[-400:]}")
        return 1
    if not result.get("success"):
        print(f"home: {result.get('error') or result}")
        return 1
    merge_env_file(profile / ".env", {"EMPORIA_HOME": "" if action == "here" else over["EMPORIA_HOME"]})
    where = {"here": f"on {relay}", "nomad": "nowhere (a nomad)", "visit": f"on {args.url.rstrip('/')}"}[action]
    print(f"  {args.name} now lives {where}; its signed card says so from now on."
          f" It applies when its MCP server restarts (hermes gateway restart).")
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.agent import _after_key_change
from emporia.cli.doctor import _agent_profiles
from emporia.cli.identity import _expected_public, _key_file
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.update import _as_agent, _mcp_env
from emporia.cli.wake import _own_profile, this_profile_name
from emporia.cli.wallet import _agent, _wallet_address
