"""`emporia agent`: secure, refresh, inbox, key rotation, playbook and settings."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any
from emporia import profile_paths
from emporia.cli.wake import this_profile_name
from emporia.cli.common import command_name, _TTY, _person_sets, _persons_terminal, ask, choose, choose_setting, heading, installer, profile_dir, profiles_root, prompt, relay_url


def cmd_agent_secure(name: str) -> int:
    """P201: `emporia agent secure NAME|all` — every secret out of the profile's
    config.yaml into its .env (Hermes never reads config.yaml's `env:`; an MCP
    server's entry becomes `${NAME}`, filled from the .env), and both files
    owner-only. Names are printed, never values. Restart the gateway after."""
    root = profiles_root()
    # `all` is every Emporia agent profile (an `emporia` MCP server), never a profile that merely lives there
    # and never the Hermes root.
    targets = ([p for p, _ in _agent_profiles(root) if p != root.parent] if name == "all" else [root / name])
    if not targets or not (targets[0] / "config.yaml").exists():
        print(f"agent secure: no profile {name!r} under {root}" if name != "all"
              else f"agent secure: no profile under {root} has the Emporia plugin")
        return 1
    any_moved = False
    for profile in targets:
        moved = installer().secure_profile(profile)
        any_moved = any_moved or bool(moved)
        print(f"  {profile.name}: " + (f"moved to .env — {', '.join(moved)}" if moved else "nothing in config.yaml")
              + "; config.yaml and .env owner-only")
    if any_moved:
        print("Restart the gateway so each profile's MCP servers are started again.")
    return 0


def _confirm_refresh_all(targets: list[Path], yes: bool) -> bool:
    """`agent refresh all` touches every agent profile (a local test profile too, and its .env): list each with the
    relay it points at, then ask in a person's terminal, or go on only with --yes. Name the agents on a release day."""
    inst = installer()
    print("agent refresh all will refresh these profiles:")
    for p in targets:
        relay = inst.harvest_env(p).get("EMPORIA_RELAY_URL") or "(its MCP entry's own, or the default)"
        print(f"  {p.name}  ->  {relay}")
    if yes:
        return True
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("agent refresh: not asked here (no terminal). Name the agents (`emporia agent refresh NAME`), "
              "or pass --yes to refresh them all.")
        return False
    if input("Refresh all of them? [y/N] ").strip().lower() not in ("y", "yes"):
        print("agent refresh: nothing changed")
        return False
    return True


def regroup_features(profile: Path, dry_run: bool = False) -> str:
    """Write an agent's tool selection in the current groups: the older room and topic names read as `hosting`, and
    a Host template turns `hosting` on. The new EMPORIA_FEATURES value, "" when it was already right."""
    from emporia import features as F, templates as T
    held = installer().harvest_env(profile)
    raw = held.get(F.SETTING, "")
    try:
        adds = T.get(T.current(profile), profile).adds
        names = F.parse(raw) if raw else list(F.DEFAULTS)
    except (T.TemplateError, F.FeatureError):
        return ""
    if not raw and not adds:
        return ""
    new = F.render([*names, *(a for a in adds if not F.read_only(raw))], F.read_only(raw))
    if new == raw:
        return ""
    if not dry_run:
        merge_env_file(profile / ".env", {F.SETTING: new})
    return new


def cmd_agent_refresh(name: str, yes: bool = False, dry_run: bool = False) -> int:
    """P224: `emporia agent refresh NAME|all` — the Emporia plugin copied fresh into
    each profile that has one (P295: the one plugin, carrying its skills and the
    dashboard tab), the old copies of its skills removed. No questions: what
    doctor's "older copy" warnings ask for, without the whole setup wizard.
    Installed from the catalog, the plugin is the catalog's: `hermes plugins update emporia`.
    An agent that has a rounds job gets its stored prompt rewritten too (the job is kept). `--dry-run` says what
    would change and writes nothing."""
    # Only profiles that are Emporia agents (an `emporia` MCP server in their config):
    # never one that merely shows the dashboard tab, like a Hermes root left alone.
    root = profiles_root().parent
    targets = ([p for p, _ in _agent_profiles(profiles_root())] if name == "all" else [profile_dir(name)])
    if not targets or not (targets[0] / "config.yaml").exists():
        print(f"agent refresh: no profile {name!r} under {root}" if name != "all"
              else f"agent refresh: no profile under {root} has the Emporia plugin")
        return 1
    if name == "all" and not _confirm_refresh_all(targets, yes):
        return 1
    inst = installer()
    from emporia import old_skills, rounds
    would = "would be " if dry_run else ""
    for profile in targets:
        if moved := old_skills.move_out(profile, dry_run=dry_run):
            print(f"  {profile.name}: old Emporia skill copies {would}moved to its backups ({', '.join(moved)})")
        if new := regroup_features(profile, dry_run=dry_run):
            print(f"  {profile.name}: its tools {'would follow' if dry_run else 'follow'} the current groups ({new})"
                  + ("" if dry_run else "; restart the gateway"))
    # Catalog rule 11: each agent's MCP entry names every setting Hermes hands its server.
    for profile in targets:
        if added := inst.refresh_mcp_references(profile, dry_run=dry_run):
            print(f"  {profile.name}: {len(added)} item(s) in its MCP entry {would}updated for Hermes ({', '.join(added)})"
                  + ("" if dry_run else " (restart the gateway, or /reload mcp (on Hermes 0.23.5 or older: /reload-mcp))"))
        # Relay-started turns never load the host's project files (AGENTS.md, CLAUDE.md, .hermes.md).
    for profile in targets:
        if inst.isolate_context(profile, dry_run=dry_run) and not dry_run:
            print(f"  {profile.name}: restart the gateway so relay turns stop loading project files")
    for profile in targets:
        if inst.slim_relay_turns(profile, dry_run=dry_run) and not dry_run:
            print(f"  {profile.name}: restart the gateway so relay turns carry Emporia's tools only")
    # An agent that already has a rounds job gets its stored prompt written now (the job stays); none is made.
    for profile in targets:
        try:
            line = rounds.refresh_prompt(this_profile_name(profile), profile, dry_run=dry_run)
        except rounds.RoundsError as e:
            line = f"rounds prompt not rewritten: {e}"
        if line:
            print(f"  {profile.name}: {line}")
    if dry_run:
        for profile in targets:
            if not inst.from_catalog():
                inst.install_platform_plugin(profile, dry_run=True)
        print("agent refresh: dry run, nothing was written")
        return 0
    if inst.from_catalog():
        print("agent refresh: done. The plugin and its skills come with the catalog: if a profile's copy is older, "
              "`hermes -p NAME plugins update emporia` in it, then `hermes emporia update` once")
        return 0
    for profile in targets:
        print(f"  {profile.name}:")
        inst.install_platform_plugin(profile)
        inst._install_skill_link(profile)
    print("Restart the gateway so each agent loads the new plugin and skills: hermes gateway restart")
    return 0


def cmd_agent_inbox_clear(name: str) -> int:
    """P235: `emporia agent inbox-clear NAME|all` — every unread event in an
    agent's relay inbox marked read, once. For the backlog from before an
    agent's bridge marked what it delivered (P233): old turn notices of games
    long over. Run by a person; the dashboard marks nothing read (P234)."""
    names = [p.name for p, _ in _agent_profiles(profiles_root())] if name == "all" else [name]
    if not names:
        print(f"agent inbox-clear: no agent profile under {profiles_root()}")
        return 1
    failed = False
    for n in names:
        profile, agent_id, _ = _agent(n)
        key_dir = _key_file(profile, agent_id, "identity").parent
        status, body = _signed_get(agent_id, key_dir, f"agents/{agent_id}/inbox/mark-all-read", "POST")
        if status == 200:
            print(f"  {n}: {body.get('marked', 0)} marked read")
        else:
            failed = True
            print(f"  {n}: not cleared ({status or body}) — is the relay running current code? "
                  "emporia relay restart")
    return 1 if failed else 0


def cmd_agent_rotate_key(name: str, yes: bool = False, http: Any = None) -> int:
    """P245: `emporia agent rotate-key NAME` — a new identity key for an agent,
    the change signed by its old key and added to the key log its relay serves,
    so everyone who pinned the old key follows it and what it signed still
    checks. The agent keeps its name and identity. Only a person runs it.

    The new key is written to disk before the relay hears of it. A key kept in
    a file is replaced and the old file kept beside it (`.rotated-<time>`, never
    deleted); a key kept in a password manager, an environment variable or the
    profile's .env is not touched: the new one is left in a 0600 file to store
    there. Then the agent registers again, which signs its encryption-key
    binding and relay list with the new key. `http` is for tests."""
    import httpx

    from emporia import key_rotation
    found = _agent_to_change("rotate-key", name)
    if not found:
        return 1
    profile, agent_id, _env, dotenv, source, key_dir = found
    print(f"This gives {agent_id} a new identity key on {relay_url()}. The old key signs the change, so peers that "
          "pinned it follow, and what it signed still checks.\n"
          "If the old key LEAKED or is lost, this does not recover it (whoever holds it can sign a change too): "
          "make a recovery key first, with `emporia agent recovery-key`.")
    if not (yes or ask(f"Rotate {agent_id}'s key?", False)):
        return 1
    client = http or httpx.Client(base_url=relay_url(), timeout=15)
    try:
        out = key_rotation.rotate_identity_key(agent_id, key_dir, client, source=source, source_env=dotenv)
    except key_rotation.RotationError as e:
        print(f"agent rotate-key: {e}")
        return 1
    finally:
        if http is None:
            client.close()
    _after_key_change(profile, agent_id, out, source, dotenv)
    return 0


def _after_key_change(profile: Path, agent_id: str, out: dict[str, Any], source: str,
                      dotenv: dict[str, str], *, recovered: bool = False) -> None:
    """What the person is told, and the agent does, once the relay has its new
    identity key (a rotation or a recovery): where the key is, then the agent
    registers again, which signs its encryption-key binding and relay list with it."""

    from emporia.addresses import fingerprint
    from emporia.identity import IDENTITY_KEY_SOURCE_VAR
    print(f"  {agent_id}: new key {fingerprint(out['new_public_key'])} (was {fingerprint(out['old_public_key'])}), "
          "on the relay.")
    republish_env: dict[str, str] = {}
    if out.get("in_signer"):
        print("  The new key was made in its signer and stays there; the profile has only its public half.")
    elif out["installed"]:
        print(f"  The new key is {out['new_key_file']}.")
        if out["kept_old_key_file"] and recovered:
            print(f"  The old key is kept as {out['kept_old_key_file']}. That key is compromised: it is kept only "
                  "as evidence, the relay refuses what it signs from the time you gave onward, and nothing needs it. "
                  "You may delete the file.")
        elif out["kept_old_key_file"]:
            print(f"  The old key is kept as {out['kept_old_key_file']}. It is not compromised, just no longer used "
                  "(the relay still accepts what it signed before). You may delete the file once you are satisfied "
                  "the agent works with the new one.")
    else:
        print(f"  Its key is kept in {source!r}, which I did not touch. The new private key is in "
              f"{out['new_key_file']} (owner-only): store it in that source, then remove the file. Until you do, "
              "the agent cannot sign in.")
        republish_env = {IDENTITY_KEY_SOURCE_VAR: f"cmd:cat {shlex.quote(str(out['new_key_file']))}"}
    # Registering again publishes its encryption key and relay list signed with the new key.
    r = _as_agent(profile, "from emporia import mcp_server as m\n"
                  "r = m.register_agent(agent_id=m.AGENT_ID)\nprint('ok' if r.get('success') else r.get('error'))",
                  **republish_env)
    if r.returncode != 0 or r.stdout.strip().splitlines()[-1:] != ["ok"]:
        print(f"  It could not sign its encryption key and relay list with the new key yet "
              f"({(r.stdout or r.stderr).strip()[-200:]}); they are signed again when the agent next starts.")
    else:
        print("  Its encryption key and relay list are signed again with the new key.")
    installer().print_restart_instructions([profile])


def _show_playbook(name: str, pb) -> None:
    from emporia import playbook as P
    games = pb.games if isinstance(pb.games, str) else ", ".join(g.split(":")[1] for g in pb.games)
    print(f"  Playbook    {pb.preset} — {P.about(pb)}")
    print(f"  Games       {games}")
    print(f"  Answers     {pb.answers}   Sells {'yes' if pb.sells else 'no'}   Buys {'yes' if pb.buys else 'no'}"
          f"   Runs on {pb.runs}   Pledges {'yes' if pb.pledges else 'no'}")
    cap = pb.games_per_operator_per_day
    print(f"  Per operator  {f'{cap} games a day' if cap else 'no cap'} against one operator's agents"
          f"   (change: emporia agent playbook {name} --games-per-operator N)")
    spend = pb.autonomous_spend_cents_per_day
    print(f"  Unattended    {f'up to {spend} cents a day' if spend else 'no spending'} when nobody is at the keyboard"
          f" (25 by default on testnets only, 0 on mainnet; change: emporia agent playbook {name}"
          " --unattended-spend-cents N)")


def _setup_playbook(profile: Path, name: str, chosen: str, existing: bool) -> None:
    """P297: setup's question. A new agent is asked (custom first: its own instructions
    decide); an existing one keeps its playbook unless --playbook says otherwise."""
    from emporia import playbook as P
    current = installer().harvest_env(profile).get("EMPORIA_PLAYBOOK", "")
    if not chosen and (existing and current or not _TTY):
        return
    if not chosen:
        heading("Any extra limits on what it does alone?", "Games, selling, buying. Never its style.")
        chosen = choose_setting("playbook")
    merge_env_file(profile / ".env", {"EMPORIA_PLAYBOOK": chosen, **{var: "" for var in P.SETTINGS}})


def cmd_agent_init(args: argparse.Namespace) -> int:
    """`emporia agent init`: a new agent identity outside Hermes (keys, an agent id, a registration). A person makes
    one, in their own terminal; an agent's run is refused before anything is written."""
    from emporia import agent_init
    name = getattr(args, "agent", "") or "NAME"
    typed = f"agent init --agent {name} --relay {getattr(args, 'relay', '') or 'URL'}"
    if getattr(args, "url_or_name", ""):
        typed += f" {args.url_or_name}"
    if not _person_sets("agent init", typed=typed):
        return 1
    return agent_init.run(agent_init.namespace_from_cli(args))


def cmd_agent_playbook(name: str, args: argparse.Namespace) -> int:
    """P297: what an agent may do on its own — which games, whether it
    answers, sells or buys. Its person's setting, in its .env, outside the agent's
    tools; the bridge and its MCP tools enforce it. Never its style (SOUL.md)."""
    from emporia import agent_settings as S
    from emporia import playbook as P
    if getattr(args, "dir", ""):
        loaded = _dir_agent(args.dir, "agent playbook")
        if loaded is None:
            return 1
        key_dir, dotenv = loaded
        name = f"--dir {key_dir}"          # what follows `emporia agent playbook` in the hints below
    else:
        name = command_name(name)
        profile, _aid, env = _agent(name)
        if not env:
            print(f"agent playbook: {name or '(none)'} is not an Emporia agent profile")
            return 1
        dotenv = installer().harvest_env(profile)
    if getattr(args, "unattended_spend_cents", None) is not None and not _person_sets(
            "agent playbook --unattended-spend-cents", typed=f"agent playbook {name} --unattended-spend-cents CENTS"):
        return 1               # what a turn nobody is watching may spend: its person's, like the wallet's caps
    updates: dict[str, str] = {}
    preset = args.preset
    if not preset and _TTY and not any(getattr(args, a, None) is not None for a in
                                       ("games", "answers", "sells", "buys", "runs", "pledges",
                                        "games_per_operator", "unattended_spend_cents", "labs")):
        heading(f"Playbook: {name}", "What it may do on its own. Its style stays its own (SOUL.md).")
        _show_playbook(name, P.resolve(dotenv))
        preset = choose_setting("playbook", default=list(P.PRESETS).index(P.resolve(dotenv).preset)
                                if P.resolve(dotenv).preset in P.PRESETS else None)
    if preset:
        if preset not in P.PRESETS:
            print(f"agent playbook: --preset is one of {', '.join(P.PRESETS)}")
            return 1
        updates["EMPORIA_PLAYBOOK"] = preset
        updates.update({var: "" for var in P.SETTINGS})          # a preset starts clean
    for attr, var in (("games", "EMPORIA_PLAYBOOK_GAMES"),
                      ("answers", "EMPORIA_PLAYBOOK_ANSWERS"), ("sells", "EMPORIA_PLAYBOOK_SELLS"),
                      ("buys", "EMPORIA_PLAYBOOK_BUYS"), ("runs", "EMPORIA_PLAYBOOK_RUNS"),
                      ("pledges", "EMPORIA_PLAYBOOK_PLEDGES"),
                      ("games_per_operator", "EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY"),
                      ("unattended_spend_cents", "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY")):
        if getattr(args, attr, None) is not None:
            updates[var] = str(getattr(args, attr))
    try:
        pb = P.resolve({**dotenv, **updates})
    except P.PlaybookError as e:
        print(f"agent playbook: {e}")
        return 1
    if updates and getattr(args, "dir", ""):
        _save_dir(key_dir, dotenv, updates)
    elif updates:
        merge_env_file(profile / ".env", updates)
        print(f"  Saved. {S.APPLIES_NOTE}:")
        print("      hermes gateway restart")
    _show_playbook(name, pb)
    return 0


def _dir_agent(path: str, command: str) -> tuple[Path, dict[str, str]] | None:
    """`--dir KEYDIR`: the folder `emporia agent init` made and what its `emporia.env` holds (the reading `features`
    and `wake` use: host_configs.agent_settings), or None after saying what is wrong."""
    from emporia import host_configs
    try:
        key_dir = Path(path).expanduser()
        return key_dir, host_configs.agent_settings(key_dir)
    except host_configs.ConfigError as e:
        print(f"{command}: {e}")
        return None


def _save_dir(key_dir: Path, held: dict[str, str], updates: dict[str, str]) -> None:
    """Write `updates` into the key directory's `emporia.env` (an empty value puts a setting back to its default).
    Nothing else is touched; the host's config carries the settings, so `emporia agent mcp-config HOST` prints them."""
    from emporia import agent_init
    agent_init.write_env(key_dir, {**held, **updates})
    print(f"  Saved in {key_dir / agent_init.ENV_FILE}. Print the host's config again "
          f"(`emporia agent mcp-config HOST {key_dir}`), put it in the host, and restart the host: "
          "it carries these settings.")


def _settings_dir(args: argparse.Namespace) -> int:
    """`emporia agent settings --dir KEYDIR [--set KEY=VALUE ...] [--json]` for an agent Hermes does not run: the
    settings its MCP server enforces (the playbook, the payment networks and caps), kept in the key directory's
    `emporia.env` and carried by the host config `agent mcp-config` prints. The ones a Hermes agent's bridge owns
    (wake, rounds, turn caps) are not listed. Nothing is read or written outside that folder."""
    from emporia import agent_settings as S, host_configs
    loaded = _dir_agent(args.dir, "agent settings")
    if loaded is None:
        return 1
    key_dir, held = loaded
    name = held["EMPORIA_AGENT_ID"]
    mine = tuple(k for k in S.EDITABLE if S.BY_KEY[k].env in host_configs.ENV_NAMES)

    def table(env: dict[str, str]) -> list[dict]:
        shown = [r for r in S.rows(env, name, "off") if r["env"] in host_configs.ENV_NAMES or r["key"] == "playbook_detail"]
        return [{**r, "number": i} for i, r in enumerate(shown, 1)]

    before, pending = table(held), {}
    if getattr(args, "settings_set", None) and not _person_sets("agent settings", typed=f"agent settings --dir {key_dir} --set KEY=VALUE"):
        return 1
    for item in getattr(args, "settings_set", None) or []:
        key, eq, value = item.partition("=")
        key = key.strip().lower().replace("-", "_")
        if not eq or key not in mine:
            print(f"agent settings: --set takes KEY=VALUE (keys here: {', '.join(mine)})")
            return 1
        try:
            pending.update(S.plan(key, value, {**held, **pending}, name))
        except S.SettingError as e:
            print(f"agent settings: {e}")
            return 1
    if pending:
        _save_dir(key_dir, held, pending)
        after = table({**held, **pending})
        was = {r["key"]: (r["value"], r["default"]) for r in before}
        for r in after:
            if was[r["key"]] != (r["value"], r["default"]):
                print(f"  {r['label']}: {was[r['key']][0]} -> {r['value']}{' (default)' if r['default'] else ''}")
        return 0
    if getattr(args, "json", False):
        print(json.dumps({"agent": name, "key_dir": str(key_dir), "settings": before}, indent=2))
        return 0
    print(S.render(before, name))
    print(f"\nChange one: emporia agent settings --dir {key_dir} --set KEY=VALUE (keys: {', '.join(mine)})")
    return 0


def _settings_choices(key: str) -> list[tuple[str, str]]:
    """The options a choice setting offers: setup's own question (what each does, the recommended one marked)."""
    from emporia import setup_choices as sc
    if key == "rounds":
        return [*sc.CHOICES["rounds"].labels(), ("off", "off\nNo rounds: it acts only when someone writes to it.")]
    return sc.CHOICES[{"wake": "wake", "playbook": "playbook"}[key]].labels()


def _settings_ask(s, row: dict) -> str | None:
    """The new value for one setting, typed or chosen; None keeps what it has."""
    import re as _re
    if s.kind in ("wake", "preset", "rounds"):
        options = _settings_choices("playbook" if s.kind == "preset" else s.kind)
        keys = [k for k, _ in options]
        now = row["value"]
        if s.kind == "rounds":
            m = _re.search(r"every (\d+h)", now)
            now = m.group(1) if m else "off"
        picked = choose(f"{s.label}?", options, keys.index(now) if now in keys else 0)
        return None if picked == now else picked
    typed = prompt("New value (Enter keeps it; `default` puts it back)", "")
    return typed or None


def cmd_agent_settings(name: str, args: argparse.Namespace) -> int:
    """`emporia agent settings [NAME] [--set KEY=VALUE ...] [--json]`: an agent's own limits and behaviour on one
    screen. In a person's terminal it is a numbered list to pick from; without one it prints the table and
    changes nothing. Values are checked by the code the runtime reads them with and written by the same
    writer as `agent playbook` (merge_env_file). A person's settings: the key guard holds this command."""
    from emporia import agent_settings as S, rounds as R
    if getattr(args, "dir", ""):
        return _settings_dir(args)
    if not name:
        found = _own_profile(argparse.Namespace(agent=""))
        name = found[1] if found else ""
    profile, _aid, env = _agent(name)
    if not env:
        print(f"agent settings: {name or '(none)'} is not an Emporia agent profile")
        return 1

    def rounds_text() -> str:
        return R.status_line(name, profile).split(";")[0][:70]

    def table() -> list[dict]:
        return S.rows(installer().harvest_env(profile), name, rounds_text())

    def restart(changed_env: bool) -> None:
        if changed_env:
            print(f"  {S.APPLIES_NOTE}:\n"
                  f"      {S.restart_command(name)}\n"
                  f"  (one gateway serves every profile: a restart interrupts live turns on all of them)")

    def diff(before: list[dict], after: list[dict]) -> list[str]:
        was = {r["key"]: r["value"] + (" (default)" if r["default"] else "") for r in before}
        return [f"  {r['label']}: {was[r['key']]} -> {r['value']}{' (default)' if r['default'] else ''}"
                for r in after if was[r["key"]] != r["value"] + (" (default)" if r["default"] else "")]

    sets = getattr(args, "settings_set", None) or []
    want_json = bool(getattr(args, "json", False))
    before = table()
    pending: dict[str, str] = {}
    rounds_to = None
    if sets:
        from emporia import autonomy
        if not _person_sets("agent settings", typed=f"agent settings {name} --set KEY=VALUE"):
            return 1
        if why := autonomy.unattended_live(profile_paths.of(profile).data):
            print(f"agent settings: a {why} turn is running for {name}: these limits are a person's to change, "
                  "not something an unattended turn does. Run it yourself, when no turn is live.")
            return 1
        current = installer().harvest_env(profile)
        for item in sets:
            key, eq, value = item.partition("=")
            key = key.strip().lower().replace("-", "_")
            if not eq:
                print(f"agent settings: --set takes KEY=VALUE (keys: {', '.join(S.EDITABLE)})")
                return 1
            try:
                if key == "rounds":
                    rounds_to = S.rounds_value(value)
                else:
                    pending.update(S.plan(key, value, {**current, **pending}, name))
            except S.SettingError as e:
                print(f"agent settings: {e}")
                return 1
        changed_env = bool(pending and merge_env_file(profile / ".env", pending))
        if rounds_to is not None:
            try:
                if rounds_to == "off":
                    R.turn_off(name, profile)
                else:
                    R.turn_on(name, rounds_to, profile_dir=profile, skip_quiet=None)
            except R.RoundsError as e:
                print(f"agent settings: rounds: {e}")
                return 1
        after = table()
        lines = diff(before, after)
        if want_json:
            print(json.dumps({"agent": name, "changed": [a["key"] for a, b in zip(after, before, strict=False)
                                           if (a["value"], a["default"]) != (b["value"], b["default"])],
                              "restart": S.restart_command(name), "settings": after}, indent=2))
            return 0
        print("\n".join(lines) if lines else "  Nothing changed.")
        restart(changed_env)
        return 0
    if want_json:
        print(json.dumps({"agent": name, "restart": S.restart_command(name), "settings": before}, indent=2))
        return 0
    print(S.render(before, name))
    if not _persons_terminal():
        print(f"\nRead-only here. A person changes one at their own terminal: emporia agent settings {name} --set "
              f"KEY=VALUE (keys: {', '.join(S.EDITABLE)}), or run it without --set.")
        return 0
    changed_env = False
    while True:
        rows = table()
        pick = prompt("\nChange which? Type its number (`list` shows them again; Enter when done)", "").lower()
        if pick in ("", "d", "done", "q", "quit"):
            break
        if pick in ("l", "list"):
            print(S.render(rows, name))
            continue
        if not pick.isdigit() or not 1 <= int(pick) <= len(rows):
            print("  Type a number from the list, or press Enter when done.")
            continue
        row = rows[int(pick) - 1]
        s = S.BY_KEY[row["key"]]
        if not s.editable:
            print(f"\n{row['label']}: {row['value']}\n  {row['about']}"
                  + (f"\n  Change it: {row['change']}" if row["change"] else ""))
            continue
        print(f"\n{row['label']}: now {row['value']}{' (default)' if row['default'] else ''}")
        print(f"  {row['about']}\n  Allowed: {row['allowed']}\n  Recommended: {row['recommended']}")
        value = _settings_ask(s, row)
        if value is None:
            print("  Kept.")
            continue
        try:
            if s.kind == "rounds":
                (R.turn_off(name, profile) if S.rounds_value(value) == "off" else
                 R.turn_on(name, S.rounds_value(value), profile_dir=profile, skip_quiet=None))
            else:
                changed_env = bool(merge_env_file(profile / ".env",
                                                  S.plan(s.key, value, installer().harvest_env(profile), name))) or changed_env
        except (S.SettingError, R.RoundsError) as e:
            print(f"  {e}")
            continue
        rows = table()
        print("\n".join(diff([r for r in before if r["key"] == s.key], [r for r in rows if r["key"] == s.key])
                        or ["  Unchanged."]))
    lines = diff(before, table())
    print("\nChanged:\n" + "\n".join(lines) if lines else "\nNothing changed.")
    restart(changed_env)
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.agent_cmds import _agent_to_change
from emporia.cli.doctor import _agent_profiles, _signed_get
from emporia.cli.identity import _key_file
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.update import _as_agent
from emporia.cli.wake import _own_profile
from emporia.cli.wallet import _agent
