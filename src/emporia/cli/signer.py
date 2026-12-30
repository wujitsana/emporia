"""`emporia signer`: the process that holds an agent's wallet keys, and its menus."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path
from emporia.cli.common import REPO, _TTY, _persons_terminal, _wiz_lookup, choose, heading, need_checkout, profiles_root, prompt, this_profile


def _signer_url(args: argparse.Namespace) -> str:
    from emporia import signer
    if args.socket:
        os.environ["EMPORIA_SIGNER_SOCKET"] = args.socket
    # The person's own --url or shell variable only: a URL filled from a profile .env is the agents' file to write,
    # and the admin token goes where this says (`pending`, `approve`, `deny`).
    from emporia import config
    own = "" if config.setting_source("EMPORIA_SIGNER_URL").startswith("dotenv:") else os.getenv("EMPORIA_SIGNER_URL", "")
    return args.url or own or signer.default_url()


def cmd_signer(args: argparse.Namespace) -> int:
    """P203: `emporia signer` — in a terminal with nothing after it, a menu;
    or start|stop|logs|serve|status|add|remove|policy|pending|approve|deny.

    serve runs the signer (as its own user, or in its own container — see the
    docs). add moves an agent's wallet keys and limits into it and points the
    agent at it; policy changes an agent's limits there; pending/approve/deny
    answer payments above the approval threshold. All but status are a person's,
    on the signer's machine, as the signer's user (they read its folder)."""
    from emporia import signer, signer_client
    if args.action == "serve":
        if args.dir:
            os.environ["EMPORIA_SIGNER_DIR"] = args.dir
        url = _signer_url(args)
        print(f"emporia signer: keys and limits in {signer.signer_dir()}; agents reach it at "
              + (f"http://127.0.0.1:{args.port}" if args.port else url))
        signer.serve(socket=args.socket, port=args.port)
        return 0
    if args.dir:
        os.environ["EMPORIA_SIGNER_DIR"] = args.dir
    url = _signer_url(args)
    if args.action in ("start", "stop", "logs"):
        return _signer_daemon(args, url)
    if args.action == "host":
        return _signer_host(args)
    if args.action in ("audit", "log"):
        return _signer_audit(args.name)
    if args.action == "alerts":
        return _signer_alerts(args)
    if args.action == "remove":
        return _signer_remove(args)
    if args.action == "backend":
        return _signer_backend(args)
    if args.action == "backup":
        return _signer_backup(args)
    if args.action == "restore":
        return _signer_restore(args)
    if args.action == "status":
        return _signer_status(url)
    if args.action in ("pending", "approve", "deny"):
        admin = signer_client.Admin(url, signer.admin_token())
        if args.action == "pending":
            items = [i for i in admin.intents() if i["status"] == "pending"]
            for i in items:
                print(f"  {i['id']}  {time.strftime('%m-%d %H:%M', time.localtime(i['at']))}  "
                      f"{_intent_line(i)}")
            print(f"{len(items)} waiting." + (" Approve: emporia signer approve ID · refuse: emporia signer deny ID"
                                               if items else ""))
            return 0
        if not args.name:
            print(f"signer {args.action}: emporia signer {args.action} INTENT_ID")
            return 1
        if args.action == "approve" and not _persons_terminal():
            print("signer approve: only a person approves a payment, in their own terminal.")
            return 1
        try:
            item = admin.decide(args.name, args.action == "approve")
        except RuntimeError as e:
            print(f"signer {args.action}: {e}")
            return 1
        print(f"  {item['id']} {item['status']} — {_intent_line(item)}"
              + ("\n  The agent's next try of this payment, within an hour, is paid." if item["status"] == "approved"
                 else ""))
        return 0
    if args.action == "policy":
        return _signer_policy(args)
    if args.action == "add":
        return _signer_add(args, url)
    return _signer_menu(args, url)


def _signer_status(url: str) -> int:
    from emporia import signer_client
    try:
        h = signer_client.Client(url, "", "").health()
    except Exception as e:  # noqa: BLE001 — an unreachable signer is reported to the person with exit 1
        print(f"signer: not reachable at {url} — {e}")
        return 1
    apart = h.get("uid") != os.getuid()
    ways_round = _reachable_anyway(bool(h.get("in_container"))) if apart else []
    if apart and not h.get("in_container") and (editable := _code_the_agents_can_edit()):
        print(f"signer: running at {url}, as uid {h.get('uid')} — NOT apart: the code it runs is writable by "
              f"the agents' user ({', '.join(editable)}). An agent could change it, and it would run with every "
              "key at the signer's next restart. Testnet only until the signer runs from code only its own user "
              "(or root) can write.")
        return 0
    print(f"signer: running at {url}, as uid {h.get('uid')}" + (
        " — apart from this user, BUT " + "; ".join(ways_round) + ". Close that for it to be a wall."
        if ways_round else " — apart from this user" if apart else
        " — PRACTICE MODE: the same user as the agents, so it adds no protection against a rogue agent "
        "(it can read the signer's folder). Testnet only; apart from them: emporia signer host"))
    try:
        lines = _backends_lines()
    except OSError:
        lines = []
    if len(lines) > 1:
        print("Back ends (emporia signer backend):")
        for line in lines:
            print(line)
    return 0


def _code_the_agents_can_edit(profile: Path | None = None) -> list[str]:
    """Some files of the signer's code (its package, its Python prefix) the agents' user can write, else []."""
    from emporia import signer_host
    return signer_host.code_writable_by(*signer_host.agents_ids(profile))


def _signer_args(action: str, name: str = "", rest: list | None = None, lock: bool = False) -> argparse.Namespace:
    return argparse.Namespace(action=action, name=name, rest=rest or [], dir="", port=0, url="", socket="", lock=lock,
                              run="", make=False, backend=[], out="", from_="", identity=False, key_source=[])


_ESCALATIONS: list[str] | None = None


def _escalations() -> list[str]:
    """P207: ways this user (the agents') could reach a signer that runs apart
    anyway. Any one of them makes its own container or user no wall. Once per
    command (P209): a failed `sudo -n` is written to the host's auth log."""
    global _ESCALATIONS
    if _ESCALATIONS is not None:
        return list(_ESCALATIONS)
    import shutil
    found = []
    if os.getuid() == 0:
        found.append("the agents run as root")
    for sock in ("/var/run/docker.sock", "/run/docker.sock"):
        if os.path.exists(sock) and os.access(sock, os.R_OK | os.W_OK):
            found.append(f"this user can control Docker ({sock}) — an agent could start a container with the "
                         "signer's volume")
            break
    if shutil.which("sudo"):
        try:
            if subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=5).returncode == 0:
                found.append("this user has sudo without a password")
        except (OSError, subprocess.TimeoutExpired):
            pass
    _ESCALATIONS = found
    return list(found)


def _reachable_anyway(in_container: bool) -> list[str]:
    """P208: which of _escalations() undo a separation, for something kept apart
    in a container or not. On Linux any of them does: Docker access is root (a
    container may mount /). On macOS Docker Desktop runs as the user, so its
    containers reach only what the user can — a separate account stays apart;
    something inside Docker Desktop does not."""
    ways = _escalations()
    if sys.platform == "darwin" and not in_container:
        ways = [w for w in ways if "Docker" not in w]
    return ways


def _signer_apart() -> bool:
    """A signer answers, runs as another user than this one, and this user has
    no way around that (P207)."""
    h = _signer_up(_signer_url(_signer_args("")))
    return bool(h) and h.get("uid") != os.getuid() and not _reachable_anyway(bool(h.get("in_container")))


def _signer_up(url: str) -> dict | None:
    from emporia import signer_client

    def look() -> dict | None:
        try:
            return signer_client.Client(url, "", "").health()
        except Exception:  # noqa: BLE001 — any failure answers nothing found; the caller handles None
            return None
    return _wiz_lookup(("signer", url), look)


def _signer_menu(args: argparse.Namespace, url: str) -> int:
    """`emporia signer` in a terminal: the signer's state, then what to do."""
    from emporia import signer
    if not _TTY:
        print("signer: start|stop|logs|status|add NAME [--make]|remove NAME|policy NAME|backend|backup NAME|"
              "restore NAME|pending|approve ID|deny ID|serve "
              "— or run `emporia signer` in a terminal to choose")
        return cmd_signer(_signer_args("status"))
    while True:
        up = _signer_up(url)
        held = sorted(p.name for p in (signer.signer_dir() / "agents").glob("*") if (p / "policy.json").exists())
        print(f"\nSigner — {'running' if up else 'not running'} at {url}" + (
            "" if not up else " — practice mode: as you, no protection against a rogue agent (testnet only)"
            if up.get("uid") == os.getuid() else " — apart from the agents") + f"; holds {', '.join(held) or 'no agent'}")
        options = ([("stop", "Stop it")] if up else [
            ("start", "Start it in practice mode (in the background, as you — testnet only)"),
            ("host", "Run it apart from the agents (its own container or system user)")])
        if up:
            options += [("add", "Add an agent — its wallet keys and limits move in")]
            options += [("remove", "Remove an agent — its keys and limits go back to its profile"),
                        ("pending", "Payments waiting for your approval"),
                        ("audit", "What it signed, refused or held back"),
                        ("limits", "An agent's limits (caps, approval threshold, mainnet)")] if held else []
        options += [("done", "Done")]
        what = choose("What would you like to do?", options, len(options) - 1)
        if what == "done":
            return 0
        if what in ("start", "stop"):
            _signer_daemon(_signer_args(what), url)
        elif what == "host":
            _signer_host(_signer_args("host"))
        elif what == "add":
            wallets = [p.name for p, _ in _agent_profiles(profiles_root())
                       if p.name not in held and _has_wallet(p, p.name)]
            if not wallets:
                print("  No agent with a wallet left to add (emporia wallet create NAME).")
                continue
            _signer_add(_signer_args("add", choose("Which agent?", [(n, n) for n in wallets])), url)
        elif what == "remove":
            _signer_remove(_signer_args("remove", choose("Which agent?", [(n, n) for n in held])))
        elif what == "pending":
            _signer_pending_menu(url)
        elif what == "audit":
            _signer_audit()
        elif what == "limits":
            _signer_limits_menu(choose("Which agent?", [(n, n) for n in held]))


def _intent_line(item: dict) -> str:
    """An approval's one line for a person (S-7): the amount, rail, network and payee as the signer computed
    them first, then the message with every control character removed. What an agent or a relay put in the
    free text cannot repaint the amount."""
    from emporia.agent_wallet import plain_text
    t = item.get("terms") or {}
    head = ""
    if t.get("amount_atomic"):
        head = (f"[{int(t['amount_atomic']) / 1e6:.6f} {plain_text(t.get('rail', ''), 20)} on "
                f"{plain_text(t.get('network', ''), 60)} to {plain_text(t.get('pay_to', ''), 80)}] ")
    return f"{plain_text(item.get('agent', ''), 64)}: {head}{plain_text(item.get('what', ''), 600)}"


def _signer_pending_menu(url: str) -> None:
    from emporia import signer, signer_client
    admin = signer_client.Admin(url, signer.admin_token())
    items = [i for i in admin.intents() if i["status"] == "pending"]
    if not items:
        print("  Nothing waiting.")
    for i in items:
        print(f"\n  {_intent_line(i)}  ({time.strftime('%m-%d %H:%M', time.localtime(i['at']))})")
        answer = choose("  Approve this payment?", [("skip", "Not now"), ("approve", "Approve"), ("deny", "Refuse")])
        if answer != "skip":
            cmd_signer(_signer_args(answer, i["id"]))


def _signer_limits_menu(name: str) -> None:
    from emporia import signer
    env = signer.policy(name).get("env", {})
    labels = {"EMPORIA_X402_MAX_PAYMENT_CENTS": "Most it pays at once (cents)",
              "EMPORIA_X402_MAX_DAILY_CENTS": "Most it pays in 24 hours (cents)",
              "EMPORIA_PAYMENT_APPROVAL_CENTS": "Ask you above (cents; 0 = always)",
              "EMPORIA_X402_PAY_NETWORKS": "Networks it pays on"}
    from emporia.networks import mainnet_unlocked
    pick = choose(f"{name}'s limits:", [(k, f"{v}: {env.get(k, '—')}") for k, v in labels.items()]
                  + [("mainnet", "Mainnet: " + ("unlocked — lock it" if mainnet_unlocked(env) else "locked — unlock (real money)")),
                     ("back", "Back")], len(labels) + 1)
    if pick == "back":
        return
    if pick == "mainnet":
        _signer_policy(_signer_args("policy", name, ["mainnet"], lock=mainnet_unlocked(env)))
        return
    value = prompt(labels[pick], env.get(pick, ""))
    if value:
        _signer_policy(_signer_args("policy", name, ["set", pick, value]))


def _signer_host(args: argparse.Namespace) -> int:
    """P207: `emporia signer host` — the signer apart from the agents. Hermes in
    Docker: its own container beside Hermes's, sharing only a socket volume.
    Hermes on the host: a system service under its own user. Writes the files and
    shows the commands; runs them when it can and the person says so."""
    import shutil

    from emporia import relay_host as rh
    from emporia import signer_host as sh
    if not _persons_terminal():
        print("signer host: only a person sets up where agents' wallet keys live, in their own terminal.")
        return 1
    in_box, docker, systemd = rh.in_container(), bool(shutil.which("docker")), bool(shutil.which("systemctl"))
    ways = ["docker"] if in_box else [w for w, ok in (("docker", docker), ("service", systemd)) if ok] or [
        "docker", "service"]
    heading("The signer, apart from the agents", "Its own container beside Hermes's, or a system service "
            "under its own user.")
    run = getattr(args, "run", "") or (ways[0] if len(ways) == 1 else choose("How should it run?", [
        ("docker", "In its own container, beside Hermes's (Hermes runs in Docker)"),
        ("service", "As a system service under its own user (Hermes runs on this host, without Docker)")]))
    if in_box and run == "service":
        print("signer host: Hermes runs in a container here — a service would be the container's. Its own "
              "container it is (--run docker).")
        return 1
    folder = Path(args.dir).expanduser() if args.dir else (this_profile() or Path.home()) / "emporia-signer"
    if run == "docker":
        # P211: Hermes's data is wherever its container mounts it (/opt/data in the
        # official image, not always), and on the host a folder or a named volume.
        mount = str(Path(os.getenv("HERMES_HOME") or Path.home() / ".hermes").expanduser().resolve())
        kind, source = sh.data_source(mount) if in_box else ("", "")
        hermes_data = mount if not in_box else source if kind == "bind" else "/path/to/hermes-data"
        need_checkout("signer setup in Docker")      # its image is built from this folder
        written = sh.write_docker(folder, REPO, hermes_data, hermes_in_docker=in_box, hermes_mount=mount,
                                  hermes_volume=source if kind == "volume" else "")
        print(f"Wrote {', '.join(str(p) for p in written)}")
        if in_box:
            print("  Hermes's data: " + (
                f"the Docker volume {source!r}, mounted at {mount} in its container" if kind == "volume" else
                f"{source} on the host, mounted at {mount} — check HERMES_DATA in {folder / '.env'}" if kind == "bind"
                else f"mounted at {mount}; set HERMES_DATA in {folder / '.env'} to where it is on the host"))
        reachable = docker and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
        intro = (f"1. On the host, in this folder (wherever Hermes's data is mounted there) — {folder}:"
                 if not reachable else f"1. In {folder}:")
        steps = [("start", ["docker", "compose", "up", "-d", "--build", "signer"])]
        if _host_steps(steps, "Build and start it now?" if reachable else "", intro):
            out = subprocess.run(steps[0][1], cwd=folder, capture_output=True, text=True)
            print("  started" if out.returncode == 0 else f"  failed:\n{(out.stderr or out.stdout)[-1200:]}")
        if in_box:
            print("\n2. Add to Hermes's own compose file, then recreate its container (docker compose up -d):\n"
                  + "\n".join("    " + ln for ln in sh.hermes_compose_lines().splitlines())
                  + f"\n\n3. Move an agent's wallet in (on the host, in {folder}):\n"
                  "    docker compose run --rm admin add NAME\n"
                  "   then restart the gateway. Approvals and the log, the same way: docker compose run --rm admin "
                  "pending | approve ID | audit\n"
                  f"\nCheck from Hermes: emporia signer status --url {sh.URL}   (it should say: apart from this user)")
            return 0
        print(f"\n2. Move an agent's wallet in (in {folder}):\n"
              f"    docker compose run --rm admin add NAME --url {sh.PORT_URL}\n"
              "   then restart its gateway. Approvals and the log: docker compose run --rm admin pending | approve ID "
              f"| audit\n\nCheck: emporia signer status --url {sh.PORT_URL}")
        if ways_round := _escalations():
            print(f"\n  ! Not a wall yet: Hermes runs here as a user for whom {'; '.join(ways_round)} — its agents "
                  "could reach this container through Docker. It works, as practice. For a wall: on Linux, "
                  "`emporia signer host --run service` (and keep Hermes's user out of the docker group); on macOS or "
                  "Windows, run Hermes itself in Docker, with the signer beside it.")
        return 0
    exe = Path(sys.executable).with_name("emporia")
    written = sh.write_service(folder, exe)
    print(f"Wrote {', '.join(str(p) for p in written)}")
    steps = [("its user", ["sudo", "sh", "-c", f"id -u {sh.SERVICE_USER} >/dev/null 2>&1 || useradd --system "
                                               f"--no-create-home --shell /usr/sbin/nologin {sh.SERVICE_USER}"]),
             ("can it run", ["sudo", "-u", sh.SERVICE_USER, "test", "-x", str(exe)]),
             ("start", ["sudo", "sh", "-c", _service_install_command(folder / sh.SERVICE, "emporia-signer")])]
    runnable = systemd and bool(shutil.which("sudo"))
    if _host_steps(steps, "Run these now (sudo asks for your password)?" if runnable else "",
                   "1. On this machine, as a person with sudo:"):
        for what, argv in steps:
            out = subprocess.run(argv)
            if out.returncode != 0:
                print(f"signer host: `{' '.join(argv)}` failed" + (
                    " — the signer's user cannot reach this checkout: put it outside a private home folder"
                    if what == "can it run" else ""))
                return 1
    hermes_home = os.getenv("HERMES_HOME", str(Path.home() / ".hermes"))
    print(f"\n2. Move an agent's wallet in, then restart its gateway:\n"
          f"    sudo env HERMES_HOME={hermes_home} {sh.service_env()} {exe} signer add NAME\n"
          f"   Approvals and the log: sudo env {sh.service_env()} {exe} signer pending | approve ID | audit\n"
          f"\nCheck: emporia signer status --url {sh.URL}   (it should say: apart from this user)")
    return 0


def _signer_alerts(args: argparse.Namespace) -> int:
    """P293: `emporia signer alerts [show|telegram|test|off]` — where the signer tells its
    person what it refused and what changed who an agent is. The signer sends them itself,
    never through an agent's chat. Its person's, in their own terminal."""
    import getpass

    from emporia import signer_alerts
    what = args.name or "show"
    if what == "show":
        d = signer_alerts.describe()
        print("  Alerts: " + (", ".join(f"{c} ({v.get('chat_id', '')})" for c, v in d.get("channels", {}).items())
                              if d.get("channels") else "none — emporia signer alerts telegram"))
        return 0
    if not _persons_terminal():
        print("signer alerts: only a person sets where the signer's alerts go, in their own terminal.")
        return 1
    if what == "telegram":
        print("  A Telegram bot of yours: its token from @BotFather, and your chat id (message the bot, then "
              "https://api.telegram.org/bot<token>/getUpdates shows it). Kept in the signer's folder only.")
        token = getpass.getpass("  Bot token (hidden): ").strip() if _TTY else ""
        chat = (args.rest[0] if args.rest else prompt("  Chat id", "")).strip()
        try:
            signer_alerts.set_telegram(token, chat)
        except ValueError as e:
            print(f"signer alerts: {e}")
            return 1
        results = signer_alerts.notify_sync("signer", "test", "alerts are on")
        print("  " + "; ".join(f"{c}: {'sent' if ok else why}" for c, ok, why in results))
        return 0 if all(ok for _, ok, _ in results) else 1
    if what == "test":
        results = signer_alerts.notify_sync("signer", "test", "a test alert")
        print("  " + ("; ".join(f"{c}: {'sent' if ok else why}" for c, ok, why in results) or "no channel set"))
        return 0 if results and all(ok for _, ok, _ in results) else 1
    if what == "off":
        for c in signer_alerts.channels():
            signer_alerts.clear(c)
        print("  Alerts off.")
        return 0
    print("signer alerts: show, telegram, test or off")
    return 1


def _signer_audit(name: str = "") -> int:
    """What the signer signed, refused and held for approval — newest last."""

    from emporia import signer
    path = signer.signer_dir() / "audit.jsonl"
    rows = [r for r in signer.audit_rows() if not name or r.get("agent") == name][-40:]
    for r in rows:
        detail = (f"{r['amount_atomic'] / 1e6:.2f} USDC" if r.get("result") == "signed" and r.get("amount_atomic")
                  else r.get("intent") or r.get("why", ""))
        op = f"{r.get('op', '')}:{r['kind']}" if r.get("kind") else r.get("op", "")
        print(f"  {time.strftime('%m-%d %H:%M:%S', time.localtime(r['at']))}  {_audit_text(r.get('agent', ''), 16):16} "
              f"{_audit_text(op, 40):22} {_audit_text(r.get('result', ''), 12):8} {_audit_text(detail)}")
    print(f"{len(rows)} shown ({path})" if rows else "signer: nothing signed or refused yet")
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.relay_host import _host_steps
from emporia.cli.roles import _has_wallet
from emporia.cli.signer_add import _signer_add, _signer_backup, _signer_policy, _signer_restore
from emporia.cli.signer_manage import _backends_lines, _signer_backend, _signer_daemon, _signer_remove
from emporia.cli.update import _audit_text, _service_install_command
