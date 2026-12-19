"""`emporia update`, the MCP reference check, the log check and helpers for the agent's own child processes."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from emporia import profile_paths, spend_limits
from emporia.cli.common import REPO, Report, health, hermes_root, installer, profiles_root, relay_url


# ─── login ───────────────────────────────────────────────────────────────────

def _run(argv: list[str], cwd: Path, timeout: int = 900) -> bool:
    """One step of `emporia update`, its output shown as it runs."""
    print(f"  $ {' '.join(argv)}")
    try:
        return subprocess.run(argv, cwd=cwd, timeout=timeout).returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"  failed: {e}")
        return False


def cmd_update(args: argparse.Namespace) -> int:
    """P252: `emporia update` — this checkout brought up to date, and everything
    that runs from it: the Python packages, the dashboard tab, each profile's
    plugin and the relay. It pulls only the branch already checked out, and only
    when that is a fast-forward with no local changes. Hermes's gateway and
    dashboard are restarted by the person, as the last lines say."""
    import shutil
    # Catalog rule 3: a runtime the catalog plugin installed follows that plugin's pinned
    # commit only. It is never pulled, synced or refreshed here — before anything is done.
    if installer().from_catalog():
        print("update: this Emporia came with the catalog plugin, and moves only with it: "
              "`hermes plugins update emporia`, then `hermes emporia update`. Nothing was changed.")
        return 1
    # An install that is not a git checkout (managed, pip, uv tool, an SDK's dependency), or one asked to move by `--to`,
    # `--check`, `--rollback` or `--adopt`: the versioned-runtime path, the same mechanism as the Hermes plugin's update.
    from emporia import managed
    asked = any(getattr(args, k, False) for k in ("to", "check", "rollback", "adopt"))
    if asked or managed.kind() not in ("checkout", "hermes"):
        if managed.kind() == "checkout" and not getattr(args, "adopt", False) and not getattr(args, "check", False):
            print("update: this is a git checkout: it follows its branch (`emporia update`), and `git checkout <commit>` goes back. "
                  "`--adopt` moves to the managed layout instead.")
            return 1
        from emporia import update_managed
        return update_managed.cmd(args)
    if not args.no_pull:
        git = shutil.which("git")
        if not git or not (REPO / ".git").exists():
            print(f"update: {REPO} is not a git checkout — update it the way it was installed, "
                  f"then run `emporia update --no-pull`")
            return 1
        dirty = subprocess.run([git, "status", "--porcelain", "--untracked-files=no"], cwd=REPO,
                               capture_output=True, text=True).stdout.strip()
        if dirty:
            print("update: this checkout has changes of its own; commit or stash them first:\n" + dirty)
            return 1
        before = subprocess.run([git, "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
        if not _run([git, "pull", "--ff-only"], REPO):
            print("update: the pull did not go through (see above); nothing else was changed")
            return 1
        after = subprocess.run([git, "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
        if before == after:
            print("  already up to date with its branch")
        else:
            print(f"  was at {before[:12]}: `git checkout {before[:12]}` goes back")
        # The rest runs as the code just pulled, not as this process's copy of it.
        return subprocess.run([sys.executable, "-m", "emporia.cli", "update", "--no-pull"]).returncode

    uv = shutil.which("uv")
    in_repo_venv = Path(sys.prefix).resolve() == (REPO / ".venv").resolve()
    # With the x402 extra, and --inexact (11-06 release review): a bare `uv sync` removes what it
    # was not asked for, and the relay imports eth-abi at start (its money module), so an update
    # left a relay that would not start again ("No module named 'eth_abi'").
    # And the relay extra: a checkout is what runs a relay (an agent's runtime has no relay packages).
    ok = (_run([uv, "sync", "--frozen", "--inexact", "--extra", "x402", "--extra", "relay"], REPO)
          if uv and in_repo_venv and (REPO / "uv.lock").exists()
          else _run([sys.executable, "-m", "pip", "install", "-q", "-e", f"{REPO}[x402,relay]"], REPO))
    if not ok:
        print("update: the Python packages did not install (see above); stopping here")
        return 1

    # P295: each agent profile's plugin carries the dashboard tab (its bundle
    # committed), so refreshing the agents' plugins updates the tab too. Nothing
    # else is touched: a profile that is not an Emporia agent is left alone.
    if _agent_profiles(profiles_root()):
        cmd_agent_refresh("all", yes=True)
        # N1 (Hermes 1.0.4 audit): a profile set up before `gateway.strict` was written to its config.yaml is repaired, through
        # Hermes's own `config set`; a profile that names a value of its own keeps it. Says so for each it changes.
        from emporia.cli.wake import _setup_media_delivery
        for folder, _name in _agent_profiles(profiles_root()):
            _setup_media_delivery(folder)

    pid_file, _ = _relay_files()
    if pid_file.exists() and (why := _relay_schema_behind()):
        # audit 12-19: a restart onto a database of an older schema is refused at start, and the relay stayed down
        print(f"  relay: {why}, so it was not restarted (a relay still running keeps the code it started with). Carry the database "
              "forward (a backup is made first), then restart it:\n    emporia relay upgrade\n    emporia relay restart")
    elif pid_file.exists():
        cmd_relay(argparse.Namespace(action="restart"))
    elif health():
        print(f"  relay: one is answering at {relay_url()}, not started by `emporia relay start`; "
              f"restart it where it was started so it runs the new code")
    installer().print_restart_instructions([])
    print("Then: hermes gateway restart (on a busy gateway it asks first; -y interrupts running turns; one gateway serves every profile; /reload mcp in a chat reloads its tools), "
          "and `emporia doctor`. (On Hermes 0.23.5 or older the reload command is /reload-mcp.)")
    return 0


def _relay_schema_behind() -> str:
    """Why this profile's relay database must go through `emporia relay upgrade` before the new code can start on it, or
    "" (it is current, or cannot be read here: the restart then says what is wrong, as before)."""
    from emporia import schema_upgrade
    from emporia.cli.relay_lifecycle import _relay_db_path
    try:
        plan = schema_upgrade.dry_run(_relay_db_path(argparse.Namespace(db="", dir="")))
    except Exception:  # noqa: BLE001 - nothing known about the database: the restart reports it
        return ""
    if plan.from_version >= plan.to_version:
        return ""
    return f"its database is schema {plan.from_version} and this code reads {plan.to_version}"


def _calling_profile() -> str:
    """The named Hermes profile this command was run for, when `hermes -p NAME emporia …` ran it
    (the plugin hands the runtime that profile's HERMES_HOME). Found by the 11-06 release review:
    `hermes -p shop emporia login` signed in the profile holding the runtime, which a profile setup
    made shares with the one that made it, and `hermes emporia login --profile shop` cannot say
    otherwise (Hermes takes `--profile` as its own switch)."""
    try:
        active = profile_paths.active()
    except profile_paths.WrongProfile:
        return ""
    if active is not None and not active.is_root and active.config.is_file() and active.root.resolve() == hermes_root().resolve():
        return active.name
    return ""


# ─── setup ───────────────────────────────────────────────────────────────────

def doctor_mcp_references(rep: Report, profile: Path, dotenv: dict[str, str]) -> None:
    """Catalog rule 11: the MCP server reads no .env; Hermes hands it each setting its entry
    names as `${NAME}`. A setting the profile holds that the entry does not name would not
    reach it — say which, and the fix."""
    from emporia import agent_env
    entry = (installer().load_yaml(profile / "config.yaml").get("mcp_servers") or {}).get("emporia") or {}
    env = {k: str(v) for k, v in (entry.get("env") or {}).items()}
    if not entry:
        return
    if env.get("EMPORIA_NO_DOTENV") != "1":
        rep.fail("its MCP server still reads the profile's .env itself",
                 f"emporia agent refresh {profile.name}   (Hermes hands it its settings instead)")
        return
    want = installer().features_arg(profile)
    got = [str(a) for a in (entry.get("args") or []) if str(a).startswith(installer().FEATURES_ARG)]
    if got != [want]:
        rep.warn(f"its MCP entry's {installer().FEATURES_ARG}… argument does not match its feature setting "
                 f"(entry: {got[0] if got else 'none'}, setting: {want}); Hermes would keep a stale tool list",
                 f"emporia agent refresh {profile.name}")
    missing = agent_env.unreferenced(dotenv, env)
    if missing:
        rep.fail(f"settings its MCP server is not handed: {', '.join(missing)}",
                 f"emporia agent refresh {profile.name}")
    else:
        rep.ok("its MCP server gets every setting through Hermes (no .env read)")


_WHOLE_REF = re.compile(r"^\$\{([A-Z][A-Z0-9_]*)\}$")


def _mcp_env(profile: Path) -> dict[str, str]:
    """The environment the agent's MCP server runs with: its entry's `env`, each `${NAME}`
    filled from the profile's settings as Hermes fills it (an unset one dropped), read
    through Hermes (catalog rule 11)."""
    if not (profile / "config.yaml").is_file():     # no Hermes config here: no entry, so no environment
        return {}
    entry = (installer().load_yaml(profile / "config.yaml").get("mcp_servers") or {}).get("emporia") or {}
    raw = {k: str(v) for k, v in (entry.get("env") or {}).items() }
    values = installer().harvest_env(profile) if any(_WHOLE_REF.match(v) for v in raw.values()) else {}
    out = {}
    for k, v in raw.items():
        m = _WHOLE_REF.match(v)
        if not m:
            out[k] = v
        elif values.get(m.group(1)):
            out[k] = values[m.group(1)]
    return out


def cmd_log_verify(args: argparse.Namespace) -> int:
    """P281: `emporia log verify NAME [--compare-with URL ...]` — check the relay
    agent NAME uses: its log only grew since NAME last checked, the key changes
    NAME followed are in it, and other relays were shown the same log. Run as
    the agent, with its own pins; exits 1 on anything caught. `--dir KEY_DIR` is the same for an agent that is not
    Hermes's (made with `emporia agent init`): its key directory holds its pins and the states it kept."""
    import json as _json
    others = [u.rstrip("/") for u in (args.compare_with or [])]
    code = ("import json, os\nfrom emporia import logcheck\n"
            f"print(json.dumps(logcheck.verify_relay(os.environ['EMPORIA_RELAY_URL'].rstrip('/'), "
            f"compare_with={others!r} or None)))")
    if getattr(args, "dir", ""):
        from emporia import host_configs
        try:
            env = host_configs.settings_for("generic", Path(args.dir).expanduser())
        except host_configs.ConfigError as e:
            print(f"log verify: {e}")
            return 1
        if not env.get("EMPORIA_RELAY_URL"):
            print(f"log verify: {args.dir} names no relay (EMPORIA_RELAY_URL in its emporia.env)")
            return 1
        args.name = env.get("EMPORIA_AGENT_ID", args.dir)
        done = subprocess.run([sys.executable, "-c", code], env={"PATH": os.defpath, "HOME": str(Path.home()), **env},
                              capture_output=True, text=True, timeout=120)
    else:
        agents = {p.name: p for p, _ in _agent_profiles(profiles_root())}
        if args.name not in agents:
            print(f"log verify: no agent {args.name!r} ({', '.join(agents) or 'none set up'}); "
                  "an agent that is not Hermes's: --dir KEY_DIR")
            return 1
        done = _as_agent(agents[args.name], code)
    try:
        out = _json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"log verify: the check did not run\n{done.stderr.strip()[-2000:]}")
        return 1
    print(f"{args.name}'s relay: {out.get('detail', '')}")
    steps = out.get("key_steps")
    if steps:
        print(f"  key changes followed: {steps['logged']} in the log, {steps['pending']} not yet signed into it")
    for c in out.get("compared_with") or []:
        print(f"  as {c['relay']} was shown it: {c['detail']}")
    if out.get("problems"):
        print("\n  ! " + "\n  ! ".join(out["problems"]))
        print("  The evidence is kept in the agent's log_states.json. Do not trust this relay with money.")
        return 1
    return 0


_CMD_SOURCE_VARS = ("EMPORIA_IDENTITY_KEY_SOURCE", "EMPORIA_ENCRYPTION_KEY_SOURCE", "EMPORIA_X402_EVM_KEY_SOURCE",
                    "EMPORIA_X402_SOLANA_KEY_SOURCE", "EMPORIA_X402_PHRASE_SOURCE")


def _agent_child_env(profile: Path, env_over: dict[str, str]) -> dict[str, str]:
    """The environment `_as_agent` runs with: a fixed allow-list, the names the MCP server is handed
    (`agent_env.names`: EMPORIA_*, the vault family of a linked `cmd:` source, each `env:NAME` a key source
    points at), with values from the profile's MCP entry or settings. Never PYTHON*, LD_*, PATH (the person
    may run this as root), nor a relay-only or retired name. A `cmd:` key source in the MCP entry is refused
    as root, as it is for the .env."""
    from emporia import agent_env
    entry = _mcp_env(profile)
    bad = [k for k in _CMD_SOURCE_VARS if entry.get(k, "").strip().startswith("cmd:")]
    if bad and os.getuid() == 0:
        raise RuntimeError(f"{', '.join(bad)} in the profile's MCP entry is a cmd: source; not run as root")
    try:
        held = dict(installer().harvest_env(profile))
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        held = {}
    values = {**held, **entry}
    handed = {n: values[n] for n in agent_env.names(values)
              if values.get(n) and not n.startswith(("PYTHON", "LD_")) and n not in ("PATH", "HOME")
              and n not in agent_env.RELAY_ONLY_NAMES and n not in agent_env.CLI_ONLY_NAMES}
    literal = {k: v for k, v in entry.items() if k.startswith("EMPORIA_") and k not in agent_env.RELAY_ONLY_NAMES
               and k not in agent_env.CLI_ONLY_NAMES and not agent_env.is_retired(k)}
    # The child imports emporia, which merges the nearest .env (by where the code sits) into whatever the
    # profile did not set. A checkout inside another profile would fill the gaps from THAT profile's .env
    # (its relay, its keys folder). The agent's own settings are all it gets.
    return {"PATH": os.defpath, "HOME": str(Path.home()), **literal, **handed, **env_over,
            "EMPORIA_NO_DOTENV": "1"}


def _as_agent(profile: Path, code: str, run_timeout: int = 120, **env_over: str) -> subprocess.CompletedProcess:
    """Run `code` the way the agent's MCP server runs: its own EMPORIA settings, nothing else. A refused
    environment comes back as a failed result carrying the reason, not as a traceback."""
    try:
        env = _agent_child_env(profile, env_over)
    except RuntimeError as e:
        return subprocess.CompletedProcess([], 1, "", f"refused: {e}")
    return subprocess.run([sys.executable, "-I", "-c", code], env=env, capture_output=True, text=True,
                          timeout=run_timeout)


def _audit_text(value, limit: int = 300) -> str:
    """An audit field as a person may be shown it: agent-supplied text with control characters and escape
    sequences replaced (printable ASCII only), so it cannot forge or hide lines on the terminal."""
    from emporia.agent_wallet import plain_text
    return plain_text(value, limit)


def _service_install_command(unit_file: Path, service: str) -> str:
    """The `sh -c` text that installs and starts a systemd unit, the path quoted (it may hold spaces or shell
    characters, and this runs under sudo)."""
    return (f"cp {shlex.quote(str(unit_file))} /etc/systemd/system/ && systemctl daemon-reload "
            f"&& systemctl enable --now {shlex.quote(service)}")


def _approval_phrase(env: dict[str, str]) -> str:
    """What the mainnet unlock says about approvals, true to what the signer enforces."""
    try:
        cents = spend_limits.approval_threshold(env)
    except ValueError:
        cents = None
    if cents is None:
        return ("no approval threshold at the signer: the agent's own app asks you before every mainnet payment, but a "
                "process holding the agent's signer token can pay up to the caps without it (set a threshold with "
                "`emporia signer policy NAME set EMPORIA_PAYMENT_APPROVAL_CENTS 0` to hold every payment for "
                "`emporia signer approve`)")
    if cents <= 0:
        return "every mainnet payment waits for `emporia signer approve` at the signer, besides the question in the agent's app"
    return (f"the agent's own app asks you before every mainnet payment, and payments above ${cents / 100:.2f} wait for "
            "`emporia signer approve` at the signer")


def _print_seeded_policy(name: str, policy: dict[str, str]) -> None:
    """Show the rules the signer took from the profile (the profile is agent-writable, so the person sees them)."""
    labels = (("EMPORIA_X402_MAX_PAYMENT_CENTS", "per payment (cents)"), ("EMPORIA_X402_MAX_DAILY_CENTS", "per day (cents)"),
              ("EMPORIA_PAYMENT_APPROVAL_CENTS", "approval threshold (cents)"),
              ("EMPORIA_X402_PAY_NETWORKS", "pay networks"), ("EMPORIA_PAYOUT_ADDRESSES", "payout addresses"),
              ("EMPORIA_RELAY_URL", "home relay"), ("EMPORIA_BACKUP_RELAYS", "backup relays"),
              ("EMPORIA_VISIT_RELAYS", "visit relays"))
    print(f"  These became {name}'s rules in the signer (copied from its profile; check them: "
          f"emporia signer policy {name}):")
    for key, label in labels:
        print(f"    {label}: {policy.get(key) or 'not set'}")
    if not policy.get("EMPORIA_PAYMENT_APPROVAL_CENTS"):
        print("    (no approval threshold: nothing waits for approval)")


def _unsafe_profile_key_dir(profile: Path, key_dir: Path) -> str:
    """Why root must not do file work in `key_dir` for `profile` ('' when it may): the folder is a link, or
    (as root) it resolves outside the profile, so a planted link could aim the writes at the signer's files."""
    if key_dir.is_symlink():
        return f"{key_dir} is a symbolic link"
    if os.getuid() == 0:
        try:
            key_dir.resolve().relative_to(profile.resolve())
        except ValueError:
            return f"{key_dir} is outside the profile {profile}"
    return ""


def _write_profile_marker(profile: Path, path: Path, value: str) -> None:
    """Write a public-key marker in a profile's key folder without following a link, owned by the profile's
    owner when run as root. Raises OSError (ELOOP) when `path` is a symlink."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o644)
    try:
        if os.getuid() == 0:
            owner = profile.stat()
            os.fchown(fd, owner.st_uid, owner.st_gid)
        os.write(fd, (value + "\n").encode())
    finally:
        os.close(fd)


def _zero_and_unlink(path: Path) -> None:
    """Overwrite a regular file with zeros, then unlink it; never through a link."""
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        os.write(fd, b"\0" * os.fstat(fd).st_size)
        os.fsync(fd)
    finally:
        os.close(fd)
    path.unlink()


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.agent import cmd_agent_refresh
from emporia.cli.doctor import _agent_profiles
from emporia.cli.relay import _relay_files, cmd_relay
