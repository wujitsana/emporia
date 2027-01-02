"""One list of the once-per-version repairs an update (or `emporia agent refresh`, or setup) makes in an agent's profile.

Each row says what it is, since which release, which settings it touches, whether it may run with nobody at the terminal
(`unattended_safe`), how to tell whether anything is to be done (`find`) and how to do it (`apply`). A row that finds nothing
to do is skipped, so running the list again changes nothing. What ran is written to `repairs.json` beside the update state
(`id@profile` -> when, from, to, result): words and numbers, no key.

The unattended rule (decision D11): a repair may run with no person only if it merely tightens a setting AND touches nothing
of the person's own (spending caps, networks, mainnet, payout addresses, keys, wallets, signer policy, wake). `PERSON_ONLY`
is that set; `tests/test_repairs.py` fails if a row marked safe names a setting it matches. Nothing in this release runs
unattended: the trigger that would (the runtime following the plugin by itself) is not built; the flag is for it.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

#: Names of settings (and Hermes keys) that are the person's, never a repair's to write with no person present.
PERSON_ONLY = re.compile(
    r"(MAX_|PAY_NETWORKS|PAYOUT|APPROVAL|MAINNET|KEY_SOURCE|WALLET|SIGNER|PHRASE|PRIVATE|SECRET|WAKE|_CAP|CAPS|LIMIT|"
    r"BLESSING|AUTONOMY|X402|ROUNDS|FEATURES|ACCEPT|VISIT|DM)", re.I)


@dataclass(frozen=True)
class Repair:
    id: str
    since: str
    words: str                                   # what it does, in the README's disclosure and `repairs list`
    touches: tuple[str, ...]                     # the settings or Hermes keys it may write
    unattended_safe: bool
    find: Callable[[Path], str]                  # "" when nothing is to be done, else what would change; CURRENT + text
                                                 # when nothing is to be done and the person should hear so
    apply: Callable[[Path], str]                 # does it; the line to show


#: A `find` answer that starts with it says the row is current: shown to the person, never applied, recorded or pending.
CURRENT = "current: "


# ── The rows: each wraps what `agent refresh` and setup did inline until now ──

def _old_skills(profile: Path, dry_run: bool) -> str:
    from emporia import old_skills
    moved = old_skills.move_out(profile, dry_run=dry_run)
    return f"old Emporia skill copies {'would be ' if dry_run else ''}moved to its backups ({', '.join(moved)})" if moved else ""


def _feature_groups(profile: Path, dry_run: bool) -> str:
    from emporia.cli.agent import regroup_features
    new = regroup_features(profile, dry_run=dry_run)
    if not new:
        return ""
    return f"its tools would follow the current groups ({new})" if dry_run else f"its tools follow the current groups ({new}); restart the gateway"


def _mcp_references(profile: Path, dry_run: bool) -> str:
    from emporia.cli.common import installer
    added = installer().refresh_mcp_references(profile, dry_run=dry_run)
    if not added:
        return ""
    return (f"{len(added)} item(s) in its MCP entry would be updated for Hermes ({', '.join(added)})" if dry_run else
            f"{len(added)} item(s) in its MCP entry updated for Hermes ({', '.join(added)}) "
            "(restart the gateway, then close and reopen open terminal chats)")


def _load_timeout(profile: Path, dry_run: bool) -> str:
    from emporia.cli.common import installer
    if not installer().raise_load_timeout(profile, dry_run=dry_run):
        return ""
    return ("Hermes would give the plugin a minute to load" if dry_run else
            "Hermes gives the plugin a minute to load (restart the gateway)")


def _isolate_context(profile: Path, dry_run: bool) -> str:
    from emporia.cli.common import installer
    if not installer().isolate_context(profile, dry_run=dry_run):
        return ""
    return "relay turns would stop loading project files" if dry_run else "restart the gateway so relay turns stop loading project files"


def _slim_relay_turns(profile: Path, dry_run: bool) -> str:
    from emporia.cli.common import installer
    if not installer().slim_relay_turns(profile, dry_run=dry_run):
        return ""
    return "relay turns would carry Emporia's tools only" if dry_run else "restart the gateway so relay turns carry Emporia's tools only"


def _rounds_prompt(profile: Path, dry_run: bool) -> str:
    from emporia import rounds
    from emporia.cli.wake import this_profile_name
    try:
        line = rounds.refresh_prompt(this_profile_name(profile), profile, dry_run=dry_run) or ""
    except rounds.RoundsError as e:
        return f"rounds prompt not rewritten: {e}"
    return CURRENT + line if "already current" in line else line


def _gateway_strict(profile: Path, dry_run: bool) -> str:
    """N1 (the Hermes 1.0.4 audit): a profile set up before `gateway.strict` was written is repaired through Hermes's own
    `config set`; a profile that names a value of its own keeps it. Only ever tightens."""
    from emporia.cli import wake
    if not wake.media_repair_needed(profile):
        return ""
    if not dry_run:
        wake._setup_media_delivery(profile)
    return "gateway.strict: true (a reply attaches only files from Hermes's cache folders or made in the last ten minutes)"


def _admitted_sender(profile: Path, dry_run: bool) -> str:
    """The line Hermes's own allowlist needs for relay notices to be taken, in a profile that holds the plugin."""
    from emporia import limits, profile_env
    from emporia.cli.common import installer
    wanted = installer().ADMITTED
    if not limits.holds_plugin(profile):
        return ""
    held = installer().harvest_env(profile)
    if all(held.get(k) == v for k, v in wanted.items()):
        return ""
    if not dry_run:
        profile_env.update(profile / ".env", wanted)
    return f"{', '.join(wanted)} in its .env, so Hermes takes the relay's notices (restart the gateway)"


def _row(id: str, since: str, words: str, touches: tuple[str, ...], fn: Callable[[Path, bool], str], safe: bool = False) -> Repair:
    return Repair(id, since, words, touches, safe, lambda p: fn(p, True), lambda p: fn(p, False))


ROWS: tuple[Repair, ...] = (
    _row("old-skills", "2.1.0", "moves old copies of Emporia's skills out of the profile into its backups", (), _old_skills),
    _row("feature-groups", "2.1.0", "writes the agent's tool selection in the current groups", ("EMPORIA_FEATURES",), _feature_groups),
    _row("mcp-references", "2.1.0", "names every setting Hermes hands the MCP server in its entry", ("mcp_servers.emporia.env", "mcp_servers.emporia.args"), _mcp_references),
    _row("load-timeout", "2.1.4", "gives the plugin at least a minute to load (`plugins.load_timeout_seconds`), so a busy machine does not start "
         "a turn without its guards", ("plugins.load_timeout_seconds",), _load_timeout),
    _row("isolate-context", "2.1.0", "relay-started turns never load the host's project files", ("agent.context",), _isolate_context),
    _row("slim-relay-turns", "2.1.0", "relay-started turns carry Emporia's tools only", ("platform_toolsets",), _slim_relay_turns),
    _row("rounds-prompt", "2.1.0", "rewrites an existing rounds job's stored prompt (the job is kept)", ("cron.rounds.prompt",), _rounds_prompt),
    _row("gateway-strict", "2.1.3", "turns strict media delivery on (`gateway.strict: true`) unless the profile names a value",
         ("gateway.strict", "HERMES_MEDIA_DELIVERY_STRICT"), _gateway_strict, safe=True),
    _row("admitted-sender", "2.1.4", "writes the one sender id Hermes's own list lets in, so relay notices are taken after "
         "the restart", ("EMPORIA_ADMITTED_ALLOWED_USERS",), _admitted_sender),
)
#: What `emporia agent refresh` runs: every row but the one that writes through Hermes's own `config set`.
REFRESH_ROWS = tuple(r for r in ROWS if r.id != "gateway-strict")


# ── Running them ─────────────────────────────────────────────────────────────

def _record_root() -> Path | None:
    """The folder `update-state.json` lives in (the runtime's root, one folder above `runtime-<sha12>`), when this
    runtime sits in the versioned layout; a development checkout records nothing."""
    here = Path(__file__).resolve().parents[2]
    root = here.parent
    return root if here.name.startswith("runtime-") and (root / "runtime").is_symlink() else None


def _version() -> str:
    from emporia import __version__
    return __version__


def run(profiles: list[Path], *, unattended: bool = False, dry_run: bool = False, say: Callable[[str], object] = print,
        record: Path | None = None, rows: tuple[Repair, ...] | None = None) -> dict:
    """Run every row for every profile. Returns {"ran": [{id, profile, words}], "pending": [text]}. `unattended` runs
    only rows marked safe and lists the rest as pending (the one step left, the person's). `dry_run` writes nothing."""
    ran: list[dict] = []
    pending: list[str] = []
    done: dict[str, dict] = {}
    for row in ROWS if rows is None else rows:      # read at the call: the list is the module's, not a default's copy
        for profile in profiles:
            try:
                found = row.find(profile)
            except Exception as exc:  # noqa: BLE001 — one row that cannot look never stops the others
                say(f"  {profile.name}: {row.id}: could not check ({str(exc)[:100]})")
                continue
            if not found:
                continue
            if found.startswith(CURRENT):
                if not unattended:
                    say(f"  {profile.name}: {found[len(CURRENT):]}")
                continue
            if unattended and not row.unattended_safe:
                pending.append(f"`emporia agent refresh {profile.name}` ({row.id}: {found})")
                continue
            if dry_run:
                say(f"  {profile.name}: {found}")
                continue
            try:
                line = row.apply(profile) or found
                result = "ran"
            except Exception as exc:  # noqa: BLE001
                line, result = f"{row.id} failed: {str(exc)[:150]}", "failed"
                pending.append(f"`emporia agent refresh {profile.name}` ({line})")
            say(f"  {profile.name}: {line}")
            if result == "ran":
                ran.append({"id": row.id, "profile": profile.name, "words": line})
            done[f"{row.id}@{profile.name}"] = {"ran_at": int(time.time()), "to": _version(), "result": result}
    where = record if record is not None else _record_root()
    if done and where is not None and not dry_run:
        from emporia import runtime_swap
        path = Path(where) / runtime_swap.REPAIRS
        try:
            old = json.loads(path.read_text())
        except (OSError, ValueError):
            old = {}
        runtime_swap._write_json(path, {**(old if isinstance(old, dict) else {}), **done})
    return {"ran": ran, "pending": pending}


def cmd_repairs(args) -> int:
    """`emporia agent repairs list|run [--json] [--unattended] [--dry-run]`: the list, or run it for every agent this copy of
    Emporia runs."""
    from emporia.cli.common import profiles_root
    from emporia.cli.doctor import _agents_of_this_runtime
    if args.url_or_name not in ("list", "run"):
        print("usage: emporia agent repairs list|run [--json] [--unattended] [--dry-run]")
        return 2
    if args.url_or_name == "list":
        for r in ROWS:
            print(f"{r.id:18} since {r.since:6} {'unattended-safe' if r.unattended_safe else 'person runs it':16} {r.words}")
        return 0
    profiles, _ = _agents_of_this_runtime(profiles_root())
    if args.json:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            out = run(profiles, unattended=args.unattended, dry_run=args.dry_run, say=lambda m: None)
        print(json.dumps({"ran": [f"{x['profile']}: {x['id']}" for x in out["ran"]], "pending": out["pending"]}))
        return 0
    out = run(profiles, unattended=args.unattended, dry_run=args.dry_run)
    if not out["ran"] and not out["pending"] and not args.dry_run:
        print("repairs: nothing to do")
    for text in out["pending"]:
        print(f"  left for you: {text}")
    return 0
