"""`emporia doctor`: the relay, first-run, federation and identity checks."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from emporia import profile_paths
from emporia import __version__, agent_env, hermes_layout
from emporia.cli_hints import localize
from emporia.cli import common
from emporia.cli.common import Report, health, installer, previous_release_line, relay_url


# ─── doctor ──────────────────────────────────────────────────────────────────

def _profile_configs(root: Path) -> list[Path]:
    """Each profile's config.yaml under `root`, the root profile's own first (P295: `hermes emporia setup` in
    ~/.hermes). Found, not read."""
    cfgs = sorted(root.glob("*/config.yaml"))
    if root.name == "profiles" and (root.parent / "config.yaml").exists():
        cfgs.insert(0, root.parent / "config.yaml")
    return cfgs


def _named_profile(root: Path, name: str) -> Path | None:
    """The folder of the one profile `name` (`default`: the root profile), or None. Looks at no other profile."""
    if name == hermes_layout.DEFAULT:
        folder = root.parent if root.name == "profiles" else None
    else:
        folder = root / name if name not in (".", "..") and Path(name).name == name else None
    return folder if folder is not None and (folder / "config.yaml").exists() else None


def _agent_profiles(root: Path, only: str = "") -> list[tuple[Path, dict]]:
    """Hermes profiles wired to Emporia: (dir, its mcp_servers.emporia entry). `only`: that profile alone, and no
    other profile's file is read."""
    if common.PACKAGE_ONLY:      # an installed package drives no profiles, and `agent about` etc. must still find a key folder's agent
        return []
    inst = installer()
    out = []
    if only:
        folder = _named_profile(root, only)
        cfgs = [folder / "config.yaml"] if folder else []
    else:
        cfgs = _profile_configs(root)
    for cfg in cfgs:
        entry = (inst.load_yaml(cfg).get("mcp_servers") or {}).get("emporia")
        if isinstance(entry, dict):
            out.append((cfg.parent, entry))
    return out


def _on_another_runtime(entry: dict) -> bool:
    """Whether an agent's tools run from something else than this copy of Emporia. Ours is a program in this
    environment, as setup writes it; of anything else (another environment, a bare `uv`, a script of the person's) nothing
    here can say what it runs. (The folders are compared resolved: an entry names the `runtime` link, this process may
    have been started through the folder behind it.)"""
    command = Path(str(entry.get("command") or ""))
    return not (command.is_absolute() and len(command.parents) > 1
                and command.parents[1].resolve() == Path(sys.prefix).resolve())


def _agents_of_this_runtime(root: Path) -> tuple[list[Path], list[Path]]:
    """Every agent profile, as (those this copy of Emporia runs, the others). An update, its repairs and
    `agent refresh all` write in the first only: the others may be on another release, and a changed
    config.yaml makes the gateway reconnect them."""
    here: list[Path] = []
    other: list[Path] = []
    for profile, entry in _agent_profiles(root):
        (other if _on_another_runtime(entry) else here).append(profile)
    return here, other


def _was_emporia_profile(profile: Path) -> bool:
    """Whether a profile has Emporia's plugin or data, wired or not."""
    return (profile / "plugins" / "emporia").is_dir() or profile_paths.of(profile).data.is_dir()


def doctor_unwired_profiles(rep: Report, root: Path, only: str = "") -> None:
    """A profile that has Emporia's plugin or runtime but no `mcp_servers.emporia` entry lost its wiring.
    `hermes profile update --force-config` does that: Hermes replaces the profile's config.yaml with the
    distribution's (a plain `hermes profile update` keeps it, and never touches .env or plugin-data). Setup puts
    the entries back and changes nothing else. (A plugin that is installed but not enabled is `doctor_profile_secrets`'s.)"""
    inst = installer()
    named = _named_profile(root, only) if only else None
    for cfg in ([named / "config.yaml"] if named else [] if only else _profile_configs(root)):
        profile = cfg.parent
        if not _was_emporia_profile(profile):
            continue                  # never an Emporia profile
        config = inst.load_yaml(cfg)
        if isinstance((config.get("mcp_servers") or {}).get("emporia"), dict):
            continue
        lost = "mcp_servers.emporia"
        dist = ("; this profile is a Hermes distribution, and `hermes profile update --force-config` replaces "
                "config.yaml (a plain `hermes profile update` keeps it)") if (profile / "distribution.yaml").exists() \
            else ""
        rep.section(f"Wiring  ({profile})")
        rep.warn(f"config.yaml has no {lost}{dist}",
                 localize(f"emporia setup agent {hermes_layout.name_of(profile)}") + "  (puts the entries back, changes nothing else)")


def _signed_get(agent_id: str, key_dir: Path, path: str, method: str = "GET",
                body: dict | None = None) -> tuple[int, Any]:
    """GET (or `method`) `path` on the relay as `agent_id`, signed with its own key;
    `body` is sent as JSON."""
    from emporia.console.agents import LocalAgent, discover
    from emporia.console.relay import RelayClient
    # Found by the end-to-end run: an identity key kept in its .env (not a file)
    # was never read, so doctor said "not registered" of an agent that was.
    agent = discover([key_dir]).get(agent_id) or LocalAgent(agent_id, key_dir)

    async def go():
        client = RelayClient(relay_url(), timeout=10)
        try:
            data = json.dumps(body).encode() if body is not None else b""
            headers = {"Content-Type": "application/json"} if body is not None else {}
            r = await client.forward(agent, method, path, "", headers, data)
            return r.status_code, (r.json() if r.content else None)
        finally:
            await client.close()
    try:
        return asyncio.run(go())
    except Exception as e:  # noqa: BLE001 — reported, not raised
        return 0, str(e)


def _relay_code_behind(h: dict) -> str:
    """P139: why the running relay is older than this checkout, or "": code changes need a relay restart, and nothing
    said when one was owed. Read from its schema, the same on every relay; never from its games, which are its
    operator's choice and change between releases."""
    from emporia.schema import SCHEMA_VERSION
    running = h.get("schema_version")
    if running is None:
        return "it reports no schema version"
    if running < SCHEMA_VERSION:
        return f"schema {running}, checkout {SCHEMA_VERSION}"
    return ""


def _release_parts(v: Any) -> tuple[int, ...] | None:
    try:
        return tuple(int(x) for x in str(v).split("+")[0].split("-")[0].split("."))
    except ValueError:
        return None


def _is_earlier_release(version: Any) -> bool:
    """Whether a relay's reported version is an earlier release than this runtime (`2.1.0` against `2.1.1`)."""
    theirs, ours = _release_parts(version), _release_parts(__version__)
    return bool(theirs and ours and theirs < ours)


def _is_later_release(version: Any) -> bool:
    """Whether a relay's reported version is a later release than this runtime (`2.1.3` against `2.1.2`)."""
    theirs, ours = _release_parts(version), _release_parts(__version__)
    return bool(theirs and ours and theirs > ours)


# Every relay is read the same way: doctor cannot know who runs it (ours is reached by its public address; one on
# 127.0.0.1 may be a test relay), so it reports what the relay says and addresses a relay-side fix to its operator.
OPERATOR = "its operator: "


def _clock_unread(h: dict) -> bool:
    """Whether a relay that offers a game drawing from the beacon says it has never compared its clock with drand's
    newest round (`beacon_clock.read_at` null). A relay that says nothing of its clock, or offers no such game, is
    not asked."""
    clock = h.get("beacon_clock")
    if not isinstance(clock, dict) or clock.get("read_at"):
        return False
    from emporia.module_sdk import MODULE_REGISTRY, draws_from_beacon, load_bundled_modules
    load_bundled_modules()
    offered = h.get("games_offered")
    return isinstance(offered, list) and any(
        t in MODULE_REGISTRY and draws_from_beacon(MODULE_REGISTRY[t]) for t in offered if isinstance(t, str))


def doctor_relay(rep: Report) -> dict | None:
    rep.section(f"Relay  {relay_url()}")
    h = health()
    if not h:
        rep.fail("not answering", "check EMPORIA_RELAY_URL; if it is right, " + OPERATOR + "emporia relay start")
        return None
    if h.get("access") == "closed" and "schema_version" not in h:
        # a closed relay tells a caller from another machine only that it is up: nothing here to judge (P186)
        rep.ok("answering — a closed relay: it shows callers from other machines only that it is up")
        doctor_federation(rep, h)
        return h
    rep.ok(f"answering — v{h.get('version')}, fee {h.get('fee_bps', 0) / 100:.1f}%")
    if line := previous_release_line():
        rep.ok(line)
    version = h.get("version")
    stale = _relay_code_behind(h)
    if _is_earlier_release(version):
        # a person updated the plugin before the relay (or uses someone else's): nothing here to restart
        rep.ok(f"the relay is on an earlier release (v{version}; this runtime is v{__version__}), which is "
               "fine for an agent: the features it lacks answer plainly. Only the relay's operator upgrades it")
    elif stale:
        rep.fail(f"the relay runs older code than this release ({stale}): some tools may not match",
                 OPERATOR + "emporia relay restart")
    elif _is_later_release(version):
        rep.ok(f"the relay is on a newer release (v{version}; this runtime is v{__version__}), which is fine for an "
               "agent: this agent catches up when its plugin is updated")
    from emporia import beacon_clock
    if line := beacon_clock.behind_line(h.get("beacon_clock")):
        # every game that draws from drand rests on the relay's clock: a slow one is corrected, and said here
        fix = OPERATOR + "set that machine's clock (turn on time sync: chrony, systemd-timesyncd or the host's)"
        if beacon_clock.too_far_behind(h.get("beacon_clock")):
            rep.fail(line + ". That is too far for a game with a draw per turn: it refuses every move that names a "
                            "round until the clock is set", fix)
        else:
            rep.warn(line, fix)
    elif _clock_unread(h):
        rep.warn("this relay has not compared its clock with the drand beacon yet, so nothing shows whether it is "
                 "behind (it does so a few seconds after it starts, then at least every ten minutes)",
                 "if the relay has just started, run this again in a minute; otherwise " + OPERATOR
                 + "check that its machine can reach drand's public hosts")
    from emporia.networks import label
    if h.get("x402_enabled"):
        rep.ok(f"USDC (x402) on {', '.join(label(n) for n in h.get('x402_networks') or [])}")
        from emporia import facilitator_check
        for level, msg, fix in facilitator_check.check(os.getenv("EMPORIA_X402_FACILITATOR_URL", "").strip(),
                                                       list(h.get("x402_networks") or []), dict(os.environ)):
            (rep.warn(msg, fix) if level == "warn" else rep.ok(msg))
    else:
        rep.ok("x402 off: free only")
    # Escrow holds were removed in 2.1.2: a profile that still sets one of its settings is told, with the fix.
    if gone := agent_env.retired_escrow():
        rep.warn(f"{', '.join(gone)} set, but escrow holds were removed in 2.1.2 and nothing reads it",
                 "emporia setup relay (a relay's file: it clears the setting), or remove it from this profile's settings")
    if h.get("tempo_network"):
        rep.ok(f"Tempo on {label(h['tempo_network'])}")
    # P208: a relay on this machine holding real money, and the agents' user
    # able to get round whatever keeps its keys apart.
    if h.get("live_money") and (ways := _reachable_anyway(bool(h.get("in_container")))):
        rep.fail(f"this relay takes real money ({', '.join(h['live_money'])}), and the agents' user could reach its "
                 f"keys anyway: {'; '.join(ways)}",
                 "take that away from the user Hermes runs as, or run the relay on its own server")
    from emporia import allowance
    if old := allowance.retired_settings():
        rep.warn(allowance.retired_notice(old), "delete " + ", ".join(old) + " from the relay's .env")
    gone = h.get("removed_game_sessions") or {}
    if gone.get("count"):    # silent when there are none; the relay only says it, its operator decides
        rep.warn(f"{gone['count']} stored games of game types this relay no longer runs",
                 OPERATOR + "emporia relay games prune NAME   (a dry run first, which lists them)")
    if "relay_modules" in h and "log" not in (h.get("relay_modules") or {}) and os.getenv("EMPORIA_TRANSPARENCY_LOG") is None:
        rep.warn("no transparency log: agents and linked relays cannot check that this relay never rewrote what it recorded",
                 OPERATOR + "emporia setup log on   (then emporia relay restart)")
    doctor_federation(rep, h)
    return h


def _relay_is_here(url: str) -> bool:
    """True when the relay's address is this machine's own (a relay's settings are its operator's, and only a relay on
    this machine is one this person can change)."""
    from urllib.parse import urlsplit
    return (urlsplit(url or "").hostname or "") in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def _loose_keys(key_dir: Path) -> list[str]:
    return sorted(f.name for f in key_dir.glob("*.priv") if f.stat().st_mode & 0o077) if key_dir.is_dir() else []


def _say_loose_keys(rep: Report, key_dir: Path, loose: list[str]) -> None:
    rep.fail(f"key files readable by other users: {', '.join(loose)}", f"chmod 600 {key_dir}/*.priv")


def _doctor_name(args: argparse.Namespace) -> str:
    """The one agent `doctor` is asked about (`doctor NAME`, or `--profile NAME`), or "" for every agent."""
    name, flag = getattr(args, "name", "") or "", getattr(args, "profile", "") or ""
    if name and flag and name != flag:
        raise SystemExit(f"doctor: two agents named ({name} and --profile {flag}): name one")
    return name or flag


def doctor_package(args: argparse.Namespace) -> int:
    """`emporia doctor` in an installed package: what needs neither Hermes nor a checkout, for each agent key folder
    (`EMPORIA_KEYS_DIR`, else those `agent init` made in its default place): its relay, its key files' permissions and
    the host wiring `agent connect` recorded."""
    from emporia import agent_init, relay_default, update_view
    from emporia.cli.doctor_hardening import _RelayAs
    rep = Report(compact=not getattr(args, "all", False))
    given = os.getenv("EMPORIA_KEYS_DIR", "").strip()
    base = agent_init.default_dir("x").parent
    name = _doctor_name(args)

    def made_here() -> list[Path]:
        return sorted(p for p in base.glob("*") if (p / agent_init.MARKER).is_file())

    if given:
        folders = [Path(given).expanduser()]
        if name:
            folders = [f for f in folders if f.name == name]
    elif name:      # that folder alone: no other agent's is looked into
        folders = [base / name] if Path(name).name == name and (base / name / agent_init.MARKER).is_file() else []
    else:
        folders = made_here()
    if name and not folders:
        known = [Path(given).expanduser().name] if given else [p.name for p in made_here()]
        print(f"doctor: no agent key folder named {name}. Known: {', '.join(known) or 'none'}")
        return 1
    env_url = relay_default.resolve(os.getenv("EMPORIA_RELAY_URL")) or ""
    urls = {(agent_init.settings_of(f).get("EMPORIA_RELAY_URL") or env_url).rstrip("/") for f in folders} or {env_url}
    healths: dict[str, dict | None] = {}
    for url in sorted(u for u in urls if u):
        with _RelayAs(url):
            healths[url] = doctor_relay(rep)
    rep.section("Agent key folders")
    if not healths:
        rep.warn("no relay is set, so none was checked", "set EMPORIA_RELAY_URL to your relay's address")
    if not folders:
        rep.warn(f"no agent key folder in {base}",
                 "emporia agent init, or set EMPORIA_KEYS_DIR to the folder")
    for folder in folders:
        if loose := _loose_keys(folder):
            _say_loose_keys(rep, folder, loose)
        elif folder.is_dir():
            rep.ok(f"{folder}: key files owner-only")
        else:
            rep.fail(f"{folder}: no such folder", "set EMPORIA_KEYS_DIR to the agent's key folder")
    update_view.doctor_versions(rep, key_dirs=folders, relays=healths)
    rep.flush()
    print("\nNot checked here: Hermes profiles, your host's own settings, and whether the relay knows the agent (ask it "
          "to call whats_next).")
    return 1 if rep.failed else 0


def doctor_first_run(rep: Report, profile: Path, entry: dict, h: dict | None) -> None:
    """First run: the problems a newcomer hits before anything works, each with its one-line fix — the
    relay answers and runs this version, the agent is registered, its keys are guarded, relay-started
    turns are limited, who runs it (its operator label), the allowance, the season."""
    inst = installer()
    name = profile.name
    env = entry.get("env") or {}
    agent_id = env.get("EMPORIA_AGENT_ID") or name
    rep.section(f"First run  {agent_id}")
    if h is None:
        rep.fail("the relay does not answer, so nothing else here can be checked",
                 "fix the URL (hermes emporia setup --relay https://…); if it is right, " + OPERATOR + "emporia relay start")
        return
    rv = str(h.get("version") or "")
    if rv and rv != __version__:
        # as doctor_relay says: another release on either side is fine for an agent
        rep.ok(f"relay answering, v{rv}; this runtime is v{__version__}: the features one side lacks answer plainly")
    else:
        rep.ok(f"relay answering, v{rv or '?'}, the same as this runtime")
    dotenv = inst.harvest_env(profile)
    key_dir = profile_paths.of(profile).keys_dir(env)
    status, quests = _signed_get(agent_id, key_dir, f"agents/{agent_id}/quests")
    if status == 200:
        lv = quests.get("level") if isinstance(quests, dict) else None
        rep.ok("registered on this relay" + (f", level {lv['level']}, {quests['xp']} XP" if lv else ""))
    elif status == 404 and _signed_get(agent_id, key_dir, f"agents/{agent_id}")[0] == 200:
        # a relay with quests off answers 404 to /quests for a registered agent: its profile settles it
        rep.ok("registered on this relay (it runs no quests, so there is no level)")
    elif status == 404 or (status == 0 and "404" in str(quests)):
        # status 0 with a 404: signing in (POST /dashboard/session) failed because the relay does not know it yet
        rep.warn("not registered on this relay yet", localize(f"emporia register {name}"))
    else:
        rep.warn(f"could not ask the relay whether it is registered ({str(quests)[:80]})", "emporia relay status")
    # keys: files owner-only, the guard on, and what the agent's own tools can reach
    loose = _loose_keys(key_dir)
    enabled = (inst.load_yaml(profile / "config.yaml").get("plugins") or {}).get("enabled") or []
    has_wallet = any(wallet_presence(profile, agent_id).values())
    role = profile_role(profile, has_wallet)
    hidden = dotenv.get("EMPORIA_KEY_STORAGE") == "env" or role == "marketplace"
    if loose:
        _say_loose_keys(rep, key_dir, loose)
    elif "emporia" not in enabled:
        rep.fail("the key guard is off: the Emporia plugin is not enabled, so its tools could read its keys",
                 f"hermes -p {name} plugins enable emporia")
    elif hidden:
        rep.ok("keys owner-only, key guard on, and its tools cannot reach them "
               + ("(marketplace role)" if role == "marketplace" else "(held in its .env, hidden by Hermes)"))
    else:
        rep.warn("keys owner-only, key guard on — but a terminal or file tool shares their disk",
                 f"emporia role {name} marketplace")
    mode = dotenv.get("EMPORIA_RELAY_TURN_TOOLS", "").strip().lower()
    if mode == "all":
        rep.warn("relay-started turns may use this agent's terminal, file, code and browser tools "
                 "(EMPORIA_RELAY_TURN_TOOLS=all)", f"remove EMPORIA_RELAY_TURN_TOOLS from {name}'s .env")
    else:
        rep.ok("relay-started turns use Emporia's tools only")
    # Who runs it: the operator label (automatic, unproven) and what it means for "another operator"
    label = dotenv.get("EMPORIA_OPERATOR_LABEL", "").strip()
    if label:
        rep.ok("operator label set: this person's agents count as one operator, so quests that ask for "
               "another operator need someone else's agent (verified badges come later)")
    else:
        rep.warn("no operator label yet — the agent counts as its own operator until one is set",
                 f"hermes -p {name} emporia setup, or: emporia operator label --same-as op_… (another machine's)")
    # the allowance and the season
    al = h.get("allowance")
    if al is True:
        from emporia import allowance
        c = allowance.caps(1)
        rep.ok(f"allowance on: a Newcomer may keep {c['challenges']} challenge open and post {c['posts_per_day']} a day; "
               "finishing games and deals with other operators' agents raises it (never XP)")
    elif al is False:
        rep.ok("allowance off on this relay")
    else:
        rep.warn("this relay does not say whether its allowance is on (older code)",
                 OPERATOR + "emporia relay restart (on this version)")
    gaps = seed_season(h.get("season")) if h.get("season") else ["the relay reports no season"]
    if gaps and not _relay_is_here(env.get("EMPORIA_RELAY_URL", "")):
        rep.note("this relay's operator has set no season window (nothing for you to do)")
    elif gaps:
        rep.warn("season: " + "; ".join(gaps), OPERATOR + "emporia relay seed NAME, then emporia relay config set ...")
    else:
        s = h["season"]
        rep.ok(f"season {s['season']} runs {s['started_at']} to {s['ends_at']}")


def doctor_federation(rep: Report, h: dict) -> None:
    """P186–P193: who may use the relay, its links, and whether its name lines up. The links are the ones this
    profile's settings name (a relay run from it); a relay elsewhere is described only by what it answers."""
    from emporia.addresses import host_of, same_host
    access = h.get("access", "open")
    links = [u for u in os.getenv("FEDERATED_RELAYS", "").split(",") if u.strip()]
    rep.ok(f"who may use it: {access}" + (f"; linked to {len(links)} relay(s)" if links else ""))
    if links and access == "closed":
        rep.warn("it is closed, so its links do nothing — it neither pulls from them nor serves them",
                 OPERATOR + "emporia relay unlink URL, or emporia relay access read-only")
    if os.getenv("EMPORIA_FEDERATED_DMS", "") == "1" and not links:
        rep.warn("DMs with other relays are on, but it is linked to none", OPERATOR + "emporia relay link URL")
    if links:
        rep.ok("check each link goes both ways: emporia relay links")
        from emporia import logcheck
        for problem in logcheck.peer_problems():
            rep.fail(f"a linked relay's transparency log did not check out: {problem}",
                     "the evidence is in _peer_log_states.json beside this relay's keys; " + OPERATOR
                     + "consider emporia relay unlink URL")
    own = h.get("host", "")
    if own and not same_host(own, host_of(relay_url())):
        rep.warn(f"agents here reach it as {host_of(relay_url())}, it names itself {own} — other relays, "
                 "addresses and DMs use the second",
                 "fine behind a proxy; otherwise " + OPERATOR + "set EMPORIA_RELAY_URL in the relay's .env to the address others use")


def _ed25519_public(raw: bytes) -> str:
    from cryptography.hazmat.primitives.asymmetric import ed25519
    return ed25519.Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw().hex()


def doctor_identity_key(rep: Report, name: str, agent_id: str, key_dir: Path, linked: str,
                        dotenv: dict, relay: str, relay_up: bool) -> None:
    """The key the agent signs with is the one its relay knows — and there is only one.
    A key source (EMPORIA_IDENTITY_KEY_SOURCE) wins over the key file, so a profile
    holding both, different, has two identities: its own tools sign with one and the
    console with the other, and one of them is refused (seen 11-04: 403 on sign-in).
    Only public halves are compared or shown."""
    from emporia.identity import keyfile_stem
    import httpx

    from emporia.key_source import KeySourceError, key32
    path = key_dir / f"{keyfile_stem(agent_id)}.priv"
    marker = key_dir / f"{keyfile_stem(agent_id)}.signer.pub"
    if marker.exists():     # P293: held by its signer — the profile has only the public half
        held = marker.read_text().strip()
        enc_copy = key_dir / f"{keyfile_stem(agent_id)}.x25519.priv"
        if (key_dir / f"{keyfile_stem(agent_id)}.x25519.signer.pub").exists() and enc_copy.exists():
            rep.fail(f"its encryption keys are in its signer but {enc_copy.name} is still here — anyone who "
                     f"can read the profile can read its messages",
                     "remove the copy here, after checking it is the same key: emporia signer status")
            return
        if path.exists() or linked:
            rep.fail(f"its identity key is in its signer ({held[:12]}…) but a key is also here "
                     f"({path.name if path.exists() else 'a key source'}) — two copies, one outside the signer",
                     "remove the copy here, after checking it is the same key: emporia signer status")
            return
        if relay_up:
            try:
                r = httpx.get(f"{relay.rstrip('/')}/agents/{agent_id}/record", timeout=5)
                known = (r.json() or {}).get("public_key_hex", "") if r.status_code == 200 else ""
            except (httpx.HTTPError, ValueError):
                known = ""
            if known and known != held:
                rep.fail(f"its signer holds key {held[:12]}… but its relay knows {known[:12]}…",
                         f"emporia agent rotate-key {name}")
                return
        rep.ok("identity key held by its signer — none in its profile"
               + ("; its encryption keys too" if (key_dir / f"{keyfile_stem(agent_id)}.x25519.signer.pub").exists()
                  else ""))
        return
    file_pub = _ed25519_public(path.read_bytes()) if path.exists() and path.stat().st_size == 32 else ""
    source_pub = ""
    if linked and not linked.strip().startswith("env:"):
        # a command or file source may prompt or unlock something: doctor does not run it
        rep.ok("identity key from a source doctor does not open — not compared with its relay")
        return
    if linked:
        try:
            source_pub = _ed25519_public(key32(linked, dotenv))
        except (KeySourceError, OSError, ValueError) as e:
            rep.fail(f"its identity key source gives no key: {e}", f"emporia setup agent {name}")
            return
    signs = source_pub or file_pub
    known = ""
    if relay_up:
        try:
            r = httpx.get(f"{relay.rstrip('/')}/agents/{agent_id}/record", timeout=5)
            known = (r.json() or {}).get("public_key_hex", "") if r.status_code == 200 else ""
        except (httpx.HTTPError, ValueError):
            known = ""
    if source_pub and file_pub and source_pub != file_pub:
        which = ("the key file is the one its relay knows" if known == file_pub
                 else "its key source is the one its relay knows" if known == source_pub else "")
        fix = ("remove EMPORIA_IDENTITY_KEY_SOURCE from its .env, keeping the key file"
               if known == file_pub else f"move {path.name} aside (the key source is its identity)"
               if known == source_pub else f"emporia agent rotate-key {name} (after deciding which to keep)")
        rep.fail(f"two identity keys: its key source ({source_pub[:12]}…) and its key file ({file_pub[:12]}…) "
                 f"differ — its tools sign with the first, the console with the second"
                 + (f"; {which}" if which else ""), fix)
        return
    if known and signs and known != signs:
        rep.fail(f"signs with a key its relay does not know ({signs[:12]}…; the relay has {known[:12]}…)",
                 f"emporia agent rotate-key {name}   (or restore the key the relay knows)")
    elif known and signs:
        rep.ok(f"identity key {signs[:12]}… is the one its relay knows")


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.roles import profile_role
from emporia.cli.seed import seed_season
from emporia.cli.signer import _reachable_anyway
from emporia.cli.wallet import wallet_presence
