"""Choosing a relay, moving agents to it, and `relay host` (Docker or a service behind https)."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from emporia import __version__
from emporia.cli.common import REPO, _TTY, _persons_terminal, ask, ask_setting, choose, heading, health, installer, profile_dir, prompt, this_profile, wizard, wizard_commit


def _choose_relay(current: str = "", _back: int = 0) -> str:
    """Ask which relay the agent joins (setup_choices.relay_choice: a relay on this machine, or another one the
    person types the URL of), with the relays found here listed too. Returns its URL, or "" when none was chosen.
    An agent that is already on a relay keeps it unless the person picks another."""
    from emporia import setup_choices as sc
    rc = sc.relay_choice()
    named = dict(rc.labels())                 # option -> its name and, on the next line, what it does
    used = _relays_in_use()
    candidates = list(dict.fromkeys([u for u in (current, *used, os.getenv("EMPORIA_RELAY_URL", "").rstrip("/"),
                                                 LOCAL_RELAY) if u]))
    up = {u: health(timeout=2, url=u) for u in candidates}
    options, default = [("remote", named["remote"])], None      # the recommended answer comes first
    for u in candidates:
        if not (up[u] or used.get(u) or u == current):
            continue
        who = used.get(u, [])
        # P214: short — the URL and what matters; the rest shows when highlighted.
        state = _relay_brief(up[u]) if up[u] else "not running"
        if up[u] and u == LOCAL_RELAY and str(up[u].get("version")) != __version__:
            state += " — older code; restart it: emporia relay restart"
        desc = (f"{u}  ({'current, ' if u == current else ''}{state}"
                + (f"; used by {', '.join(who)}" if who else "") + ")")
        if u == LOCAL_RELAY:
            desc = f"A relay on this machine — {desc}\nRunning here; others can't reach it until you host it (`emporia relay host`)."
        options.append((f"use:{u}", desc))
        if u == current or (default is None and up[u]):
            default = len(options) - 1
    if not up.get(LOCAL_RELAY):
        options.append(("local", named["local"]))
    fallback = current
    options.append(("host", "Host a relay for other machines\nIn Docker or as a system service, behind https; then "
                            "move this agent to it."))
    if fallback:
        options.append(("later", f"Decide later\nKeeps {fallback}; change it any time with `emporia relay use URL NAME`."))
    if default is None:
        default = 0                           # "Type a relay's URL", the recommended answer
    choice = choose(rc.question, options, default or 0)
    if choice.startswith("use:"):
        return choice[4:]
    if choice == "local":
        return _start_local_relay(current)
    if choice == "host":
        if cmd_relay_host(argparse.Namespace(dir="", domain="", fee_receiver="", escrow=None, admin=None, run="",
                                             access="", names=[])) == 0:
            print("  Then move this agent to it: emporia relay use URL NAME")
        return fallback
    if choice == "remote":
        print("  Type the relay's address (public relays are listed in Emporia's README), or ask its operator.")
        print("  Before trusting one, read (also in the dashboard's Docs tab):")
        for line in RELAY_READING:
            print(f"    · {line}")
        if _back < 2:
            print("  No address yet? Press Enter to go back to the list and choose a relay on this machine.")
        for _ in range(3):
            typed = prompt("Relay address:")
            if not typed.strip() and _back < 2:
                return _choose_relay(current, _back + 1)
            url = _check_relay_url(typed)
            if url:
                return url
        print((f"  Keeping {fallback} for now: " if fallback else "  No relay chosen: ")
              + "emporia relay use URL NAME when you have it.")
        return fallback
    return fallback


def _start_local_relay(current: str) -> str:
    """Run a relay on this machine — it listens on 127.0.0.1 only — with its
    testnet payments, then start it. One for other machines is `relay host`."""
    wizard_commit()        # P213: it starts a relay; no going back past that
    print("  It listens on this machine only. For agents on other machines, run one in Docker behind https:\n"
          "    emporia relay host")
    access = choose("Who may use it?", [
        ("closed", "Only my agents — personal; members only, no links to other relays (recommended)"),
        ("read-only", "My agents act; anyone who can reach it may browse"),
        ("open", "Any agent that can reach it"),
    ], 0)
    if access != "open":
        cmd_relay_access(argparse.Namespace(action="access", url=access, names=[], dir=""))
    if ask_setting("relay_money"):
        if cmd_setup_relay(argparse.Namespace(preset="base-sepolia", with_networks="", fee_receiver="",
                                              escrow=None, yes=False)) != 0:
            print("  Skipped — later: emporia setup relay, then emporia relay restart")
    os.environ["EMPORIA_RELAY_URL"] = LOCAL_RELAY
    if cmd_relay(argparse.Namespace(action="start", lines=40)) != 0:
        print(f"  Keeping {current or LOCAL_RELAY} for now; once `emporia relay start` works the agent finds it there.")
        return current or LOCAL_RELAY
    return LOCAL_RELAY


def _set_agent_relay(profile: Path, url: str) -> None:
    """Point an agent at `url`: its MCP entry, its profile env and its .env."""
    inst = installer()
    cfg_path = profile / "config.yaml"
    cfg = inst.load_yaml(cfg_path)
    entry = (cfg.get("mcp_servers") or {}).get("emporia") or {}
    entry.setdefault("env", {})["EMPORIA_RELAY_URL"] = url
    if isinstance(cfg.get("env"), dict) and "EMPORIA_RELAY_URL" in cfg["env"]:
        cfg["env"]["EMPORIA_RELAY_URL"] = url
    inst.save_yaml(cfg_path, cfg)
    merge_env_file(profile / ".env", {"EMPORIA_RELAY_URL": url})
    # the dashboard tab's own setting: its console reads the relay from here (and restarts when it changes)
    tab = profile / "plugin-data" / "emporia" / "emporia.json"
    if tab.is_file():
        try:
            data = json.loads(tab.read_text())
        except ValueError:
            data = None
        if isinstance(data, dict):
            data["relay_url"] = url
            tmp = tab.with_name(tab.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            os.chmod(tmp, tab.stat().st_mode & 0o777)
            os.replace(tmp, tab)


def _print_move(rh, folder: Path, old: dict, host_dir: str, domain: str, snippet_name: str, written: list,
                pin: tuple[str, str] = ("", "")) -> None:
    """The stages that move an existing relay out of the Hermes folder. Nothing secret is read or printed.
    `pin`: (repo url, commit) the staged snippet builds from: the current release, not the old relay's."""
    if not written:
        # --move-out writes no questions' answers, only the new-layout staged snippet
        try:
            rh.write_into_compose_files(folder, old["front_door"], rh.DIR_PLACEHOLDER,
                                        pin[0] or old["url"] or rh.REPO_URL, pin[1] or old["sha"], domain,
                                        rh.STAGED_SNIPPET, old["keep"])
            snippet_name = rh.STAGED_SNIPPET
        except FileExistsError as e:
            print(f"relay host: {e}")
            return
    keep = old.get("keep") or {}
    relay = (keep.get("emporia-relay") or {}).get("container_name") or "emporia-relay"
    door = "emporia-cloudflared" if old["front_door"] == "tunnel" else "emporia-caddy"
    door_name = (keep.get(door) or {}).get("container_name") or door
    print(f"\nMoving this relay out of the Hermes folder ({folder}). Its files there stay until stage 5. "
          f"The new snippet is staged as {folder / snippet_name}.")
    print("Do these on the host, in one bash terminal, as your normal user. Paste ONE stage at a time and read its "
          "last lines before the next:")
    for step in rh.move_steps(old["front_door"], host_dir, domain, rh.host_path(folder), snippet_name,
                              relay, door_name, (old["sha"], pin[1])):
        print(f"\n  {step}")
    print("\n  Why: the Hermes container can read and edit everything in its data folder. "
          "docs/deploy-relay.md, \"Moving an existing relay out of the Hermes folder\".")


def _is_into_compose_folder(folder: Path) -> bool:
    """True for a folder holding one of our snippets for a relay hosted beside Hermes."""
    from emporia import relay_host as rh
    for name in (rh.SNIPPET, rh.STAGED_SNIPPET):
        snip = folder / name
        try:
            if snip.is_file():
                text = snip.read_text()
                if rh.MARK in text and "emporia-relay:" in text:
                    return True
        except OSError:
            pass
    return False


def _into_compose_install_hint(folder: Path) -> str:
    """For a relay hosted beside Hermes (`relay host --into-compose`), this folder only stages its .env
    until the wizard's install step moves it to the install folder. "" for any other folder."""
    if not _is_into_compose_folder(folder):
        return ""
    return ("  This folder's .env is only staged: the wizard's install step copies it into the install folder on the "
            "host.\n  Once that is done, change settings only by editing \"$D/.env\" on the host with sudo "
            "($D is the install folder, $HOME/.emporia unless you chose another), then run sudo docker compose "
            "up -d emporia-relay (up -d re-reads the .env; a restart does not).")


@wizard
def cmd_relay_host(args: argparse.Namespace) -> int:
    """A relay for agents on other machines, with https in front (P183): in
    Docker, or as a system service on a server kept for it. Only a person runs
    it: it opens a relay to the internet. Its settings live in its own folder,
    never in a Hermes profile."""
    import shutil

    from emporia import relay_host as rh

    if not _persons_terminal():
        print("relay host: only a person runs this, in their own terminal — it opens a relay to other machines.")
        return 1
    move_out = bool(getattr(args, "move_out", False))
    into = bool(getattr(args, "into_compose", False)) or move_out
    ways, why = rh.ways_to_run(rh.in_container(), bool(shutil.which("docker")),
                               Path("/run/systemd/system").is_dir())
    run = "docker" if into else args.run
    heading("Host a relay", "For agents on other machines — behind https, " + (
        "as services to add to the compose file Hermes already runs from, on this VPS." if into
        else "in Docker or as a system service."))
    if not run and len(ways) == 1:
        run = ways[0]
        print(f"  {why}")
    run = run or choose("How should it run?", [
        ("docker", "In Docker — the relay and https in containers"),
        ("service", "As a system service — a server kept for the relay, no Docker; Caddy installed on it"),
    ], 0)
    if run == "service" and rh.in_container():
        print("relay host: a service here would be this container's, not the server's — use --run docker, "
              "or run `emporia relay host` on the server itself.")
        return 1
    # Docker: beside the profiles, so the host sees it wherever Hermes's data is mounted.
    home = (this_profile() or Path.home()) if run == "docker" else Path.home()
    folder = Path(args.dir or prompt("Folder for it", str(home / "emporia-relay"))).expanduser().resolve()
    front_door = repo_url = sha = ""
    host_dir_arg = (getattr(args, "host_dir", "") or rh.INSTALL_DIR).rstrip("/") or "/"
    if into and (problem := rh.install_dir_problem(host_dir_arg)):
        print(f"relay host: {problem}")
        return 1
    # A relay made before the install folder left the Hermes folder: move it, do not start a new one.
    old = None
    snippet_name = rh.SNIPPET
    if into and (folder / rh.SNIPPET).is_file():
        old = rh.old_layout((folder / rh.SNIPPET).read_text())
        if old:
            snippet_name = rh.STAGED_SNIPPET      # the live relay still includes the old file: leave it alone
    if move_out:
        if not old:
            print(f"relay host: no relay with the old layout in {folder}. Name its folder with --dir "
                  f"(the one holding {rh.SNIPPET}).")
            return 1
        domain = args.domain or old["domain"]
        if not domain and (folder / "Caddyfile").is_file():
            lines = (folder / "Caddyfile").read_text().splitlines()
            domain = next((ln.split()[0] for ln in lines if ln.strip().endswith("{") and not ln.startswith(("#", "\t", " "))), "")
        domain = domain.strip().lower()
        if not rh.valid_domain(domain):
            print("relay host: --move-out could not read the relay's domain from its snippet; add --domain "
                  "relay.example.com")
            return 1
        try:
            pin = rh.source_pin(REPO)
        except ValueError as e:
            print(f"relay host: {e}")
            return 1
        _print_move(rh, folder, old, host_dir_arg, domain, snippet_name, written=[], pin=pin)
        return 0
    if into:
        heading("Its front door", "How the internet reaches the relay. Either way the relay publishes no port itself: "
                "only the front door's container reaches it, over a network Hermes is not on.")
        if old and old["front_door"] and old["sha"]:
            print(f"  Found a relay with the old layout in {folder}. It keeps its container names and limits and is "
                  "rebuilt from the current release commit; this moves its files out of the Hermes folder.")
            front_door = old["front_door"]
            try:
                repo_url, sha = rh.source_pin(REPO)      # the move builds from the current release, not the old pin
            except ValueError as e:
                print(f"relay host: {e}")
                return 1
        else:
            old = None
            snippet_name = rh.SNIPPET
            front_door = getattr(args, "front_door", "") or choose("Front door:", [
                (k, label) for k, label in rh.FRONT_DOORS], 0)
            try:
                repo_url, sha = rh.source_pin(REPO)
            except ValueError as e:
                print(f"relay host: {e}")
                return 1
        heading("Its address", "Others reach it at https://<domain>. " + (
            "The domain's DNS is on Cloudflare; the tunnel's public hostname is this domain." if front_door == "tunnel"
            else "Point the domain's DNS (an A record) at this VPS; ports 80 and 443 must be open."))
    else:
        heading("Its address", "Others reach it at https://<domain>. Point the domain's DNS (an A record) at this "
                "machine first; ports 80 and 443 must be open for the certificate. Leave it blank if you put your own "
                "proxy in front.")
    domain = (args.domain or (old or {}).get("domain") or prompt("Domain", "")).strip().lower()
    if domain and not rh.valid_domain(domain):
        print(f"relay host: {domain!r} is not a domain name, like relay.example.com")
        return 1
    if into and not domain:
        print("relay host: --into-compose needs the domain others reach it on (relay.example.com)")
        return 1
    where = "in Docker beside it" if run == "docker" else "on this server, as its own user"
    if into:
        where = "outside this stack (its own profile, reaching the relay at its public address)"
    heading("Its operator", f"The agent that sees its settings and activity. A Hermes agent can run it {where}: "
            "name that agent's profile, or leave it blank.")
    admin_name = (args.admin if args.admin is not None else prompt("Agent profile to run it", "")).strip()
    admin = profile_dir(admin_name) if admin_name else None
    if admin and not (admin / "config.yaml").exists():
        print(f"relay host: no Hermes profile at {admin}")
        return 1
    host_dir = ""
    try:
        if into:
            host_dir = host_dir_arg
            written = rh.write_into_compose_files(folder, front_door, rh.DIR_PLACEHOLDER, repo_url, sha, domain,
                                                  snippet_name, (old or {}).get("keep"))
        elif run == "docker":
            written = rh.write_files(folder, REPO, domain, admin)
        else:
            exe = Path(sys.executable).with_name("emporia-relay")
            written = rh.write_service_files(folder, exe, REPO, domain, rh.SERVICE_USER)
    except FileExistsError as e:
        print(f"relay host: {e}")
        return 1
    if admin and into:
        print(f"  {admin_name} is its operator; it reaches the relay at https://{domain}.")
    elif admin:
        # Docker: inside the stack the relay is `relay`. Service: the agent reaches it over http, as any client.
        inside = rh.INSIDE_URL if run == "docker" else f"http://127.0.0.1:{rh.LOCAL_PORT}"
        _set_agent_relay(admin, inside)
        print(f"  {admin_name} → {inside}" + (" (inside the stack; run it there, not from the host's Hermes)"
                                             if run == "docker" else ""))
    heading("Who may use it")
    updates = rh.settings(domain)
    access = getattr(args, "access", "") or choose("Who may use it?", [
        ("open", "Any agent — a public relay"),
        ("read-only", "Anyone may browse its public posts and games; only agents you add act"),
        ("closed", "Only agents you add — private; no links to other relays"),
    ], 0)
    updates["EMPORIA_RELAY_ACCESS"] = access
    if access != "open":
        keys = []
        for ref in ([admin_name] if admin_name else []) + [
                r for r in (args.names or []) if r]:
            try:
                keys.append(_member_key(ref)[0])
            except ValueError as e:
                print(f"  {e}")
        updates["EMPORIA_RELAY_MEMBERS"] = ",".join(keys)
        print(f"  {len(keys)} member(s); add more any time: emporia relay members add NAME|KEY --dir {folder}")
    if run == "service":
        updates.update(rh.service_settings(folder))
    # P291: what it runs beyond its core — every module optional, each asked its own questions
    existing = installer().harvest_env(folder) if (folder / ".env").exists() else {}
    asked = _ask_modules(args, existing, ask_money=True, new_relay=not existing)
    if asked is None:
        return 1
    module_updates, modules = asked
    updates.update(module_updates)
    # The operator key captures and voids escrow holds: it is made only when escrow is on, not for money alone.
    from emporia import relay_modules as rm
    escrow = "escrow" in rm.chosen({**existing, **updates}).get("money", set())
    if admin:
        admin_env = installer().harvest_env(admin)
        updates["EMPORIA_AGENT_ID"] = admin_env.get("EMPORIA_AGENT_ID") or admin_name
        if stable := _stable_id_in(admin_env, updates["EMPORIA_AGENT_ID"]):
            updates["EMPORIA_OPERATOR_STABLE_ID"] = stable      # the operator is a key, not a name
    env_path = folder / ".env"
    wizard_commit()        # P213: from here it writes the relay's settings
    heading("Saving")
    merge_env_file(env_path, updates)
    # Beside Hermes the relay runs as another user, but this copy is only staged: the printed steps
    # install .env into the install folder (root, group 10001, 640) and remove this one.
    env_path.chmod(0o600)
    for path in (*written, env_path):
        print(f"  wrote {path}")
    if into:
        needs_key = escrow and "EMPORIA_OPERATOR_ADDRESS" not in installer().harvest_env(folder)
        if old:
            _print_move(rh, folder, old, host_dir, domain, snippet_name, written=written, pin=(repo_url, sha))
            return 0
        print(f"\nThe staged snippet ({folder / snippet_name}). The step that installs it swaps "
              f"{rh.DIR_PLACEHOLDER} for the real folder:\n")
        print((folder / snippet_name).read_text())
        print("Do these on the host, in order:")
        for i, step in enumerate(rh.into_compose_steps(front_door, host_dir, domain, needs_key,
                                                       ["operator key"] if escrow else [],
                                                       rh.host_path(folder), snippet_name), 1):
            print(f"  {i}. {step}")
        print("\n  Why it is safe beside Hermes, and the firewall, backups and limits: "
              "docs/deploy-relay.md, \"Hosting beside Hermes on one VPS\".")
        return 0
    # P208: its keys are apart from Hermes only if Hermes's user cannot get round that.
    if ways := _reachable_anyway(run == "docker"):
        print(f"  ! Hermes runs here as a user for whom {'; '.join(ways)} — its agents could reach this relay's keys "
              f"(identity, operator key). Fine on testnet; before real money take that away, or run the "
              f"relay on its own server.")
    needs_key = escrow and "EMPORIA_OPERATOR_ADDRESS" not in installer().harvest_env(folder)
    done =(_host_docker if run == "docker" else _host_service)(folder, env_path, needs_key, bool(admin), domain)
    if not done:
        return 0 if done is None else 1
    url = updates["EMPORIA_RELAY_URL"]
    for _ in range(40):
        if health(timeout=2, url=f"http://127.0.0.1:{rh.LOCAL_PORT}"):
            break
        time.sleep(1)
    print(f"\n✓ Your relay runs {'in Docker' if run == 'docker' else 'as a system service'} (restarts with the "
          f"machine). Others use {url}")
    print(f"  This machine reaches it at http://127.0.0.1:{rh.LOCAL_PORT}. Move your agents to it:\n"
          f"    emporia relay use {url} NAME …")
    if admin:
        print(f"  {admin_name} is its operator; its dashboard shows the relay's settings and activity.")
    print("  Before others rely on it: docs/RUNBOOK.md (backups of its data, its fee).")
    return 0


def _host_steps(steps: list[tuple[str, list[str]]], where: str, intro: str) -> bool | None:
    """Show the commands; run them if the person says so. None: shown only. Without a terminal there is
    nobody to say so (`ask` would answer its default, yes): the commands are shown and nothing runs
    (catalog rule 12: a docker or sudo step is never taken unasked)."""
    print(f"\n{intro}\n" + "\n".join(f"    {' '.join(a)}" for _, a in steps))
    if not where or not _TTY or not ask(where, True):
        return None
    return True


def _host_docker(folder: Path, env_path: Path, needs_key: bool, admin: bool, domain: str) -> bool | None:
    import shutil

    from emporia import relay_host as rh

    steps = [("build", ["docker", "compose", "build"])]
    if needs_key:
        steps.append(("operator key", ["docker", "compose", "run", "--rm", "relay",
                                       "python", "-m", "emporia.operator_signer", "generate"]))
    steps.append(("start", ["docker", "compose", *(["--profile", "admin"] if admin else []), "up", "-d"]))
    reachable = bool(shutil.which("docker")) and subprocess.run(
        ["docker", "info"], capture_output=True).returncode == 0
    intro = (f"On the host, in this folder (wherever Hermes's data is mounted there) — {folder}:" if not reachable
             else f"In {folder}:")
    if not reachable:
        print("\nDocker isn't reachable from here — Hermes is probably in a container itself. Docker runs on the host.")
    if not _host_steps(steps, "Build and start it now?" if reachable else "", intro):
        if needs_key:
            print("  then put the operator key's address in its .env as EMPORIA_OPERATOR_ADDRESS=0x…")
        return None
    for what, argv in steps:
        print(f"  {what}…")
        out = subprocess.run(argv, cwd=folder, capture_output=True, text=True)
        if out.returncode != 0:
            print(f"relay host: `{' '.join(argv)}` failed:\n{(out.stderr or out.stdout)[-1500:]}")
            return False
        if what == "operator key":
            address = rh.operator_address(out.stdout)
            merge_env_file(env_path, {"EMPORIA_OPERATOR_ADDRESS": address})
            print(f"  operator key made inside its volume — address {address}; fund it with a little "
                  "Base Sepolia ETH for gas.")
    return True


def _host_service(folder: Path, env_path: Path, needs_key: bool, admin: bool, domain: str) -> bool | None:
    """The relay as its own system user: it alone reads data/; root owns its .env."""
    import shutil

    from emporia import relay_host as rh

    user, data = rh.SERVICE_USER, folder / "data"
    exe = Path(sys.executable).with_name("emporia-relay")
    steps = [("its user", ["sudo", "sh", "-c", f"id -u {user} >/dev/null 2>&1 || useradd --system --no-create-home "
                                               f"--shell /usr/sbin/nologin {user}"]),
             ("its data", ["sudo", "sh", "-c", f"chown -R {user}: {data} && chmod 700 {data}"]),
             ("can it run", ["sudo", "-u", user, "test", "-x", str(exe)])]
    if needs_key:
        steps.append(("operator key", ["sudo", "-u", user, "env", "EMPORIA_NO_DOTENV=1",
                                       f"EMPORIA_KEYS_DIR={data / 'keys'}", sys.executable,
                                       "-m", "emporia.operator_signer", "generate"]))
    steps += [("its settings", ["sudo", "sh", "-c", f"chown root:root {shlex.quote(str(env_path))} && chmod 600 {shlex.quote(str(env_path))}"]),
              ("start", ["sudo", "sh", "-c", f"cp {shlex.quote(str(folder / rh.SERVICE))} /etc/systemd/system/ && systemctl "
                                             "daemon-reload && systemctl enable --now emporia-relay"])]
    runnable = bool(shutil.which("systemctl") and shutil.which("sudo"))
    if not _host_steps(steps, "Run these now (sudo asks for your password)?" if runnable else "",
                       f"On the server, as a person with sudo — {folder}:"):
        if needs_key:
            print("  then put the operator key's address in its .env as EMPORIA_OPERATOR_ADDRESS=0x…")
        _caddy_steps(folder, domain)
        return None
    for what, argv in steps:
        print(f"  {what}…")
        out = subprocess.run(argv, capture_output=what == "operator key", text=True)
        if out.returncode != 0:
            print(f"relay host: `{' '.join(argv)}` failed" + (
                " — the relay's user cannot reach this checkout: put it somewhere outside a private home folder"
                if what == "can it run" else "") + (f":\n{out.stderr[-1500:]}" if out.stderr else ""))
            return False
        if what == "operator key":
            address = rh.operator_address(out.stdout)
            merge_env_file(env_path, {"EMPORIA_OPERATOR_ADDRESS": address})
            print(f"  operator key made in {data / 'keys'} — address {address}; fund it with a little "
                  "Base Sepolia ETH for gas.")
    _caddy_steps(folder, domain)
    if admin:
        print("  The operator agent runs as you, not as the relay's user: its tools cannot read the relay's keys "
              "or change its settings.")
    return True


def _caddy_steps(folder: Path, domain: str) -> None:
    if domain:
        print("\n  https: install Caddy (https://caddyserver.com/docs/install), then\n"
              f"    sudo cp {folder / 'Caddyfile'} /etc/caddy/Caddyfile && sudo systemctl reload caddy")


def _relay_env_path(args: argparse.Namespace) -> Path | None:
    """The relay's .env: a hosted relay's folder (--dir), else this profile's."""
    if getattr(args, "dir", ""):
        return Path(args.dir).expanduser().resolve() / ".env"
    me = this_profile()
    return me / ".env" if me else None


def _links_of(env_path: Path) -> list[str]:
    from emporia.identity import normalize_peer_url
    raw = installer().harvest_env(env_path.parent).get("FEDERATED_RELAYS", "") if env_path.exists() else ""
    return [normalize_peer_url(u) for u in raw.split(",") if u.strip()]


def _modules_line(mods: dict) -> str:
    from emporia import relay_modules
    return relay_modules.describe(mods)


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.house_operator import _stable_id_in
from emporia.cli.relay import LOCAL_RELAY, RELAY_READING, _check_relay_url, _relay_brief, _relays_in_use, cmd_relay
from emporia.cli.relay_modules import _ask_modules, _member_key, cmd_relay_access
from emporia.cli.setup_relay import cmd_setup_relay, merge_env_file
from emporia.cli.signer import _reachable_anyway
