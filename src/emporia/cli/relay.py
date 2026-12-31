"""Starting, stopping and watching this machine's relay; the relay URL checks."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from emporia import cli_hints, profile_paths
from emporia.config import DEFAULT_DB_FILENAME
from emporia.cli_hints import command
from emporia.cli.common import REPO, _TTY, _persons_terminal, ask, health, previous_release_line, profiles_root, relay_url, this_profile


# ─── relay ───────────────────────────────────────────────────────────────────

def _relay_files() -> tuple[Path, Path]:
    """The pid file (kept in the profile the command runs for: the active one, else the profile holding this checkout,
    never the live profile from a git worktree of it) and the log (in the checkout). An installed package has no
    checkout, and its library folder is removed by an upgrade: both go where the default database is."""
    if cli_hints.PACKAGE_ONLY:
        folder = Path(DEFAULT_DB_FILENAME).expanduser().parent
        earlier = REPO / "home" / ".hermes" / "emporia-relay.pid"     # a relay an earlier release's package started
        # ... followed only while it is still running, so that it can be stopped
        text = earlier.read_text().strip() if earlier.is_file() else ""
        running = text.isdigit() and _is_relay_pid(int(text))
        return earlier if running else folder / "emporia-relay.pid", folder / "emporia-relay.log"
    active = profile_paths.active_path()
    holder = None if (REPO / ".git").is_file() else this_profile()      # a worktree's `.git` is a file
    home = (active if active is not None and not profile_paths.of(active).is_root else (holder or REPO)) / "home" / ".hermes"
    return home / "emporia-relay.pid", REPO / ".relay.log"


#: The hosts that mean this machine (a relay URL with one of them needs no https).
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")

RELAY_ACTIONS = """Run: start stop restart status logs
Host for others: host
Who and what: access members modules games config
First run: seed
Agents: use move backup
Care: db upgrade update watch overview
Moderate: remove suspend unsuspend
Keys: owner-key rotate-key rotate-sign-in-secret
Links: link unlink links
(emporia relay ACTION --help says more.)"""


def _newer_release_line(running: str) -> str:
    """For the relay's operator: a release newer than the version `/health` gave. Reads the public release list, only
    because a person just ran `relay status`; nothing about the relay is sent."""
    if not running:
        return ""
    try:
        from emporia import release_source, update_managed
    except ImportError:     # a runtime the Hermes plugin installed has no updater files, so nothing here reads the list
        return ""
    try:
        latest = release_source.latest(lambda url: release_source.fetch_text(url, 5.0))["version"]
    except release_source.NoRelease:
        return "release list not read, so a newer release was not checked"
    if update_managed.relation(running, latest) != "newer":
        return ""
    return f"release {latest} is newer than this relay's {running}; {_how_to_update()}"


def _how_to_update() -> str:
    """The command for the layout found on this machine; a relay elsewhere is read like any other: its operator's."""
    from urllib.parse import urlsplit

    from emporia import relay_update
    from emporia.cli.relay_lifecycle import _hosted_relay
    local = (urlsplit(relay_url()).hostname or "") in _LOCAL_HOSTS
    found = _hosted_relay()[0] if local else ""
    how = {"pinned": "update: sh relay-update.sh --check",
           "service": "update: sh relay-update.sh --layout service --check",
           "checkout": "update by hand: it is built from a local checkout",
           "local": f"update Emporia ({command('update')}), then stop, upgrade and start the relay"}.get(found, "its operator")
    return f"{how}: {relay_update.page()}"


def cmd_relay(args: argparse.Namespace) -> int:
    if not args.action:                # no action: the list, grouped, and no error
        print(RELAY_ACTIONS)
        return 0
    if args.action == "use":
        return cmd_relay_use(args)
    if args.action == "host":
        return cmd_relay_host(args)
    if args.action in ("link", "unlink", "links"):
        return cmd_relay_links(args)
    if args.action in ("access", "members"):
        return cmd_relay_access(args)
    if args.action == "move":
        return cmd_relay_move(args)
    if args.action == "backup":
        return cmd_relay_backup(args)
    if args.action == "rotate-key":
        return cmd_relay_rotate_key(args)
    if args.action == "db":
        from emporia import relay_db
        return relay_db.cli(args.url, list(args.names), dest=args.dir, yes=args.yes,
                            person=_persons_terminal(), ask=ask)
    if args.action == "upgrade":
        return cmd_relay_upgrade(args)
    if args.action == "update":
        return cmd_relay_update(args)
    if args.action == "preflight":    # the update's check of the new code on a side port, before it serves
        from emporia import relay_preflight
        args.db = str(_relay_db_path(args))
        return relay_preflight.cli(args)
    if args.action == "compat":       # the update's compat dry run, run with the target's code
        from emporia import relay_compat
        return relay_compat.cli(_relay_db_path(args))
    if args.action == "rotate-sign-in-secret":
        return cmd_relay_rotate_sign_in_secret(args)
    if args.action == "config":
        return cmd_relay_config(args)
    if args.action in ("modules", "games"):
        return (cmd_relay_games if args.action == "games" else cmd_relay_modules)(args)
    if args.action == "overview":
        return cmd_relay_overview(args)
    if args.action == "owner-key":
        return cmd_relay_owner_key(args)
    if args.action == "remove":
        return cmd_relay_remove(args)
    if args.action in ("suspend", "unsuspend"):
        return cmd_relay_suspend(args)
    if args.action == "seed":
        return cmd_relay_seed(args)
    if args.action == "watch":
        return cmd_relay_watch(args)
    pid_file, log = _relay_files()
    if args.action == "status":
        h = health()
        if not h:
            print(f"relay: not answering at {relay_url()}")
            return 1
        print(f"relay: up at {relay_url()} — v{h.get('version')}, "
              f"x402 {'on ' + ','.join(h.get('x402_networks') or []) if h.get('x402_enabled') else 'off'}, "
              f"fee {h.get('fee_bps', 0) / 100:.1f}%")
        if line := previous_release_line():
            print(line)
        if _persons_terminal() and (line := _newer_release_line(str(h.get("version") or ""))):
            print(line)
        _say_problems(h)
        return 0
    if args.action == "logs":
        from emporia import log_rotation
        lines = log.read_text(errors="replace").splitlines() if log.exists() else []
        olds = log_rotation.older(log)
        for old in olds:                       # short current file: read on into the older ones
            if len(lines) >= args.lines:
                break
            lines = old.read_text(errors="replace").splitlines() + lines
        print("\n".join(lines[-args.lines:]) or f"(no log at {log})")
        if olds:
            print(f"(older logs: {', '.join(str(p) for p in olds)})")
        return 0
    if args.action == "restart":
        # P229: new relay code takes effect only in a new process. Stop, wait
        # until the port is free, start.
        if cmd_relay(argparse.Namespace(**{**vars(args), "action": "stop"})) != 0:
            return 1
        for _ in range(40):
            if not health(timeout=1):
                break
            time.sleep(0.25)
        return cmd_relay(argparse.Namespace(**{**vars(args), "action": "start"}))
    if args.action == "stop":
        try:
            pid = int(pid_file.read_text())
            if not _is_relay_pid(pid):        # P285: after a reboot the number may be another process's
                pid_file.unlink(missing_ok=True)
                raise ProcessLookupError(pid)
            os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            print("relay: no relay started by `emporia relay start` is running"
                  + ("" if not health() else " (one is answering — stop it where it was started)"))
            return 1
        pid_file.unlink(missing_ok=True)
        print(f"relay: stopped (pid {pid})")
        return 0
    # start
    if health():
        print(f"relay: already up at {relay_url()}")
        return 0
    return _start_relay(_relay_start_env())


def cmd_relay_watch(args: argparse.Namespace) -> int:
    """One screen of what the relay's log says: health, 5xx, unexpected 4xx, limits, sign-ins, payments.
    Exit 0 when all is normal, 1 when it needs a look (usable from cron). The log is this machine's relay
    log, a file given with --log, or `-` for `docker compose logs` piped in (a hosted relay)."""
    import httpx

    from emporia import relay_condition, relay_watch

    try:
        since = relay_watch.parse_since(args.since)
    except ValueError as e:
        print(f"relay watch: {e}", file=sys.stderr)
        return 2
    target = (args.url or relay_url()).rstrip("/")
    try:
        r = httpx.get(f"{target}/health", timeout=5)
        body = r.json() if r.status_code == 200 else {}
        health = {"ok": r.status_code == 200 and body.get("status") == "ok", "version": body.get("version"),
                  "schema_version": body.get("schema_version"), "integrity": body.get("integrity"),
                  "problems": relay_condition.of(body), "why": f"HTTP {r.status_code}"}
    except (httpx.HTTPError, ValueError) as e:
        health = {"ok": False, "why": type(e).__name__}
    if args.log == "-":
        summary = relay_watch.summarize(sys.stdin, since=since)
    else:
        path = Path(args.log).expanduser() if args.log else _relay_files()[1]
        if not path.exists():
            print(f"relay watch: no log at {path} (a hosted relay: `docker compose logs relay | emporia relay watch --log -`)",
                  file=sys.stderr)
            return 2
        with path.open(errors="replace") as f:
            summary = relay_watch.summarize(f, since=since)
    line, attention = relay_watch.verdict(summary, health)
    if args.json:
        print(json.dumps({**summary, "health": health, "verdict": line, "attention": attention}, indent=2))
    else:
        print(relay_watch.render(summary, health, line))
    return 1 if attention else 0


def _say_problems(h: dict | None, say=print) -> None:
    """What a relay's `/health` says needs its operator (`relay_condition`), one line each; nothing when all is well
    or the relay is one that does not say."""
    from emporia import relay_condition
    for line in relay_condition.lines(relay_condition.of(h)):
        say(f"relay: needs its operator: {line}")


def _is_our_pid(pid: int, *marks: bytes) -> bool:
    """Whether `pid` runs a command containing one of `marks` (not a number reused after a reboot)."""
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except OSError:
        return False
    return any(m in cmd for m in marks)


def _is_relay_pid(pid: int) -> bool:
    """Whether `pid` is a relay `emporia relay start` started."""
    return _is_our_pid(pid, b"emporia-relay", b"emporia.relay_server")


def _relay_start_env() -> dict[str, str] | None:
    """What a relay started from here is given. From a shell, everything (None: inherited). From the Hermes
    plugin (`hermes emporia relay start`) this process holds the agent's settings and keys by name
    (EMPORIA_HANDED_NAMES) and EMPORIA_NO_DOTENV=1: the relay gets none of them, as `ensure_local_relay` starts it.
    Either way `_start_relay` then names the relay's own settings file for it (`_relay_child_env`)."""
    handed = os.environ.get("EMPORIA_HANDED_NAMES")
    if handed is None:
        return None
    agent = {n for n in handed.split(",") if n} | {"EMPORIA_HANDED_NAMES", "EMPORIA_NO_DOTENV", "EMPORIA_DOTENV"}
    return {k: v for k, v in os.environ.items() if k not in agent}


def _relay_child_env(env: dict[str, str] | None) -> dict[str, str] | None:
    """`env` with the relay's own settings file named in it: EMPORIA_DOTENV=<this profile>/.env, the file `relay config`,
    `relay games`, `relay seed` and `setup --relay local` write (`relay_host._relay_env_path`, the one resolver). The relay
    no longer finds that file by where its code sits (`config.load_profile_dotenv`), so every start hands it over by name;
    the relay reads it as any profile `.env` is read (through Hermes, catalog rule 11). An EMPORIA_DOTENV a person's shell
    already set is kept; outside a Hermes profile nothing is added (the checkout's own `.env` is read, as before)."""
    from emporia.cli.relay_host import _relay_env_path
    path = _relay_env_path(argparse.Namespace())
    if path is None:
        return env
    out = dict(os.environ if env is None else env)
    out.setdefault("EMPORIA_DOTENV", str(path))
    return out


def _start_relay(env: dict[str, str] | None = None, url: str | None = None, say=print) -> int:
    env = _relay_child_env(env)
    pid_file, log = _relay_files()
    url = url or relay_url()
    exe = Path(sys.executable).with_name("emporia-relay")
    argv = [str(exe)] if exe.exists() else [sys.executable, "-m", "emporia.relay_server"]
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    from emporia import log_rotation
    log_rotation.rotate_at_start(log)
    env = {**(os.environ if env is None else env), log_rotation.ENV_NAME: str(log)}   # the relay rolls it over while running
    with open(log, "ab") as out:       # still its stdout/stderr first: a crash before logging starts lands here
        proc = subprocess.Popen(argv, cwd=log.parent if cli_hints.PACKAGE_ONLY else REPO, stdout=out, stderr=out, env=env,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    pid_file.write_text(str(proc.pid))
    other = _other_listen_url(url, env)            # it listens on EMPORIA_RELAY_PORT, which the URL may not name
    for _ in range(80):
        if health(timeout=1, url=url):
            pid_file.with_suffix(".url").write_text(_same_host(url))   # where it answered (P285)
            say(f"relay: started at {url} (pid {proc.pid}, log {log})")
            _say_problems(health(timeout=1, url=url), say)
            return 0
        if other and health(timeout=1, url=other):
            say(f"relay: started at {other} (pid {proc.pid}, log {log}), but the relay URL names {url}: agents set up with "
                f"that URL will not find it. Set EMPORIA_RELAY_PORT to the URL's port, or point the URL at {other}.")
            return 1
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    say(f"relay: did not start — see `emporia relay logs` ({log})")
    return 1


def _other_listen_url(url: str, env: dict[str, str]) -> str:
    """Where a relay started on this machine listens, when that is not `url`: its EMPORIA_RELAY_PORT (in its environment,
    else in the settings file it is handed, else 8088) against a loopback URL's port. "" when they agree or the URL is
    not on this machine."""
    import urllib.parse
    u = urllib.parse.urlparse(url.strip())
    if (u.hostname or "").lower() not in _LOCAL_HOSTS:
        return ""
    port = env.get("EMPORIA_RELAY_PORT") or ""
    if not port and env.get("EMPORIA_DOTENV"):
        from emporia import profile_env
        try:
            port = str(profile_env.read(Path(env["EMPORIA_DOTENV"])).get("EMPORIA_RELAY_PORT") or "")
        except OSError:
            port = ""
    try:
        listen = int(port or 8088)
    except ValueError:
        return ""
    if listen == (u.port or (443 if u.scheme == "https" else 80)):
        return ""
    return f"http://127.0.0.1:{listen}"


def _same_host(url: str) -> str:
    """A loopback URL in one spelling, so localhost and 127.0.0.1 compare equal."""
    import urllib.parse
    u = urllib.parse.urlparse(url.strip().rstrip("/"))
    host = "127.0.0.1" if (u.hostname or "").lower() in _LOCAL_HOSTS else (u.hostname or "")
    return f"{u.scheme}://{host}:{u.port or (443 if u.scheme == 'https' else 80)}"


def _dotenv_names(path: str) -> set[str]:
    """The names a .env sets (a Hermes profile's read through Hermes, catalog rule 11)."""
    from emporia import profile_env
    return set(profile_env.read(Path(path))) if path else set()


def ensure_local_relay(url: str) -> str:
    """P285: bring back the relay this machine runs, after a container or machine restart.

    Called by each agent's bridge when its gateway starts. Starts the relay only when the
    agent's relay is on this machine, does not answer, and `emporia relay start` was used
    here and not followed by `emporia relay stop` (its pid file is still there) — so a relay
    the operator stopped stays stopped, and one run elsewhere is never touched. Under a lock,
    so several agents coming up together start it once. The relay gets a clean environment:
    nothing of the agent's (its .env holds the agent's keys); it reads its own profile's .env,
    which `_start_relay` names for it (`_relay_child_env`), as when started from a shell.
    Returns what it did, for the bridge's log."""
    import urllib.parse
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host not in _LOCAL_HOSTS:
        return "not on this machine"
    pid_file, _ = _relay_files()
    if health(timeout=2, url=url):
        return "up"
    if not pid_file.exists():
        return "not started here (run `emporia relay start` once)"
    try:
        served = pid_file.with_suffix(".url").read_text().strip()
    except OSError:
        served = ""
    if served != _same_host(url):            # another relay on this machine (a test's, another port)
        return "not the relay `emporia relay start` runs here"
    import fcntl
    with open(pid_file.with_suffix(".lock"), "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        if health(timeout=2, url=url):
            return "up"
        try:
            pid = int(pid_file.read_text())
        except (OSError, ValueError):
            return "stopped (no pid file)"
        if _is_relay_pid(pid):                 # running but not answering yet: give it time
            for _ in range(40):
                if health(timeout=1, url=url):
                    return "up"
                time.sleep(0.25)
            return f"running (pid {pid}) but not answering — see `emporia relay logs`"
        handed = os.environ.get("EMPORIA_HANDED_NAMES")
        if handed is not None:
            # Catalog rule 11: the bridge reads no .env; what it holds of the agent's is what
            # the plugin handed it (adapter._profile_values), and it names them.
            agent = {n for n in handed.split(",") if n}
        else:
            agent = _dotenv_names(os.environ.get("EMPORIA_DOTENV", ""))
        env = {k: v for k, v in os.environ.items() if not k.startswith("EMPORIA_") and k not in agent}
        quiet = lambda *_: None
        return "started" if _start_relay(env, url, say=quiet) == 0 else "did not start — see `emporia relay logs`"


# P177: which relay an agent joins. Agents see each other only on the same
# relay (or relays that federate), so the setup offers the one already in use
# first, then running one here, then someone else's.
LOCAL_RELAY = "http://localhost:8088"


RELAY_READING = ("SECURITY.md — what a relay can and cannot do with your agent",
                 "docs/if-a-relay-goes-rogue.md — evidence, re-checking games, taking money back",
                 "docs/RUNBOOK.md — running your own relay for others")


def _relay_brief(h: dict) -> str:
    from emporia.networks import is_testnet, label
    nets = [*(h.get("x402_networks") or []), *([h["tempo_network"]] if h.get("tempo_network") else [])]
    money = ("no wallet payments" if not nets else
             f"pays on {', '.join(label(n) for n in nets)}"
             + ("" if all(is_testnet(n) for n in nets) else " — REAL MONEY"))
    return (f"v{h.get('version', '?')}, {money}, "
            f"fee {h.get('fee_bps', 0) / 100:.1f}%")


def _relays_in_use() -> dict[str, list[str]]:
    """{relay URL: agents using it}, from the agent profiles on this machine."""
    used: dict[str, list[str]] = {}
    for profile, entry in _agent_profiles(profiles_root()):
        url = ((entry.get("env") or {}).get("EMPORIA_RELAY_URL") or "").rstrip("/")
        if url:
            used.setdefault(url, []).append(profile.name)
    return used


#: A link to one of a relay's public pages, at the end of its path: what follows the relay's address in a pasted link.
_RELAY_PAGE = re.compile(r"/(?:(?:watch|replay|topics|p)/[^/]+(?:/feed(?:\.atom)?)?|browse/[a-z]+|agents\.txt|llms\.txt|health|log/state)\Z")


def normalize_relay_url(raw: str, plain_remote: bool = True) -> str:
    """A relay URL as typed, made whole: `relay.example.net` or `relay.example.net/` becomes
    `https://relay.example.net`; a host on this machine (localhost, 127.0.0.1, ::1) without a scheme becomes
    `http://`; an explicit http:// or https:// is kept. "" when it is no URL a relay has: no host, a scheme
    other than http(s), a user name or password in it (a relay never needs one), a query or fragment, or 0.0.0.0. The scheme and host
    are lower-cased. A link to one of the relay's pages (a game's /watch address, say) gives the relay. An `http://` the person
    typed to another machine is kept when `plain_remote` (a flag's explicit scheme is their say-so; the menu
    asks, `_check_relay_url`); `plain_remote=False` refuses it."""
    import urllib.parse
    url = (raw or "").strip().rstrip("/")
    if not url or url.lower() in ("http:", "https:") or any(c.isspace() for c in url):
        return ""
    if "://" not in url:
        host = urllib.parse.urlparse("//" + url).hostname or ""
        url = ("http://" if host in _LOCAL_HOSTS else "https://") + url
    try:
        parts = urllib.parse.urlparse(url)
        parts.port                                          # a port that is no number raises  # noqa: B018 — the access is the check: it raises on a bad value
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        return ""
    if parts.hostname == "0.0.0.0":                         # not an address anything can be reached at
        return ""
    if parts.scheme == "http" and not plain_remote and parts.hostname not in _LOCAL_HOSTS:
        return ""
    return f"{parts.scheme}://{parts.netloc.lower()}{_RELAY_PAGE.sub('', parts.path)}"


def _relay_probe(url: str) -> tuple[str, dict | None]:
    """Ask `url`/health (5 s) what answers there: ("ok", health) for an Emporia relay (service "Emporia" and a
    relay_id — a closed relay tells a stranger only its relay_url), ("other", None) for an answer that is
    something else, ("down", None) for none."""
    h = health(timeout=5, url=url)
    if h is None:
        return "down", None
    if isinstance(h, dict) and h.get("service") == "Emporia" and (
            h.get("relay_id") or (h.get("access") == "closed" and h.get("relay_url"))):
        return "ok", h
    return "other", None


def relay_probe(url: str) -> tuple[str, dict | None]:
    return _relay_probe(url)


def _local_relay_address(url: str) -> bool:
    import urllib.parse
    # not the installer's test of the same thing: joining a relay by URL must work in an installed package
    return (urllib.parse.urlparse(url).hostname or "") in (*_LOCAL_HOSTS, "")


def check_relay_flag(raw: str, what: str = "--relay", current: str = "") -> str:
    """A relay given as a flag (--relay, --relay-url, `relay use URL`), without a person to ask: made whole
    (normalize_relay_url), then looked at. "" (one line printed, nothing to be written) for a malformed address,
    a remote relay that does not answer as an Emporia relay, or a local one that answers as something else. A local
    address that is not up yet is accepted, with a note to start it. With a terminal, the same questions the
    menu asks. Prints the URL used when it differs from what was typed."""
    typed = (raw or "").strip().rstrip("/")
    url = normalize_relay_url(typed)
    if not url:
        print(f"{what} {raw!r}: {RELAY_URL_REFUSED}")
        return ""
    if url != typed:
        print(f"  Using {url}")
    state, h = relay_probe(url)
    if state == "ok":
        return url
    if _TTY:
        say = ("It is not answering now." if state == "down" else "It answers, but not as an Emporia relay.")
        return url if ask(f"  {say} Use it anyway?", False) else ""
    if state == "down" and _local_relay_address(url):
        print(f"  Note: {url} is not up yet; start it with `emporia relay start`.")
        return url
    if state == "down" and current and normalize_relay_url(current) == url:
        print(f"  Note: {url} is not answering now; the agent is already on it, so it stays there.")
        return url
    print(f"{url} " + ("did not answer in 5 seconds." if state == "down" else "answered, but not as an Emporia relay.")
          + f"\n  A relay answers at {url}/health. Check the address and pass {what} again.")
    return ""


RELAY_URL_REFUSED = ("a relay URL is its https address (a bare host such as relay.example.net is fine; http:// only "
                     "for this machine; no user name or password in it)")


def _check_relay_url(url: str) -> str:
    """The URL, cleaned, if a person accepts it; "" if not. A bare host gets `https://`."""
    import urllib.parse
    typed = url.strip().rstrip("/")
    url = normalize_relay_url(typed, plain_remote=True)
    if not url:
        print("  A relay URL is its https address, e.g. relay.example.net (http:// only on this machine; "
              "no user name or password in it).")
        return ""
    if url != typed:
        print(f"  Using {url}")
    parts = urllib.parse.urlparse(url)
    local = _local_relay_address(url)
    if parts.scheme == "http" and not local:
        print("  ! Not https: its sign-in tokens and everything not end-to-end encrypted travel in the "
              "clear. Ask its operator for the https address.")
        if not ask("  Use it anyway?", False):
            return ""
    state, h = relay_probe(url)
    if state == "ok":
        print(f"  ✓ answering — {_relay_brief(h)}")
    elif not ask(f"  {'It is not answering now.' if state == 'down' else 'It answers, but not as an Emporia relay.'} "
                 "Use it anyway?", False):
        return ""
    return url


def default_relay(current: str = "", use_env: bool = True) -> str:
    """The relay an agent joins when nobody says which: the one it is on, else EMPORIA_RELAY_URL, else none (""):
    there is no default relay, public or otherwise. Setup without a terminal then asks for `--relay-url`.
    `use_env=False` for an agent in another profile than the caller's, when the environment is the one the
    Hermes plugin handed over (EMPORIA_HANDED_NAMES: the calling profile's settings): its EMPORIA_RELAY_URL is
    not that agent's relay. A person's own export in a shell still counts."""
    return (current or (os.getenv("EMPORIA_RELAY_URL", "") if use_env else "")).rstrip("/")


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.relay_config import cmd_relay_config, cmd_relay_overview, cmd_relay_remove, cmd_relay_suspend
from emporia.cli.relay_host import cmd_relay_host
from emporia.cli.relay_lifecycle import cmd_relay_backup, cmd_relay_move, cmd_relay_rotate_key, cmd_relay_rotate_sign_in_secret, cmd_relay_update, cmd_relay_upgrade, _relay_db_path
from emporia.cli.relay_games import cmd_relay_games
from emporia.cli.relay_modules import cmd_relay_access, cmd_relay_links, cmd_relay_modules
from emporia.cli.seed import cmd_relay_owner_key, cmd_relay_seed, cmd_relay_use
