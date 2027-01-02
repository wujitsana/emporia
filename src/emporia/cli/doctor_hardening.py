"""`emporia doctor`: hardening, secrets, delegation and the dashboard checks, and `cmd_doctor`."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path
from emporia import profile_paths
from emporia import hermes_layout
from emporia.cli_hints import localize, via_plugin
from emporia.cli import common
from emporia.cli.common import REPO, Report, hermes_home, installer, profiles_root, relay_url


def doctor_busy_input(rep: Report, cfg: dict, name: str) -> None:
    """Hermes aborts a running turn when a second event arrives in the same conversation, unless the profile's
    `display.busy_input_mode` is `queue` (or `steer`). Setup asks (recommended: queue); a profile that already
    names a mode keeps it, and one set up without a terminal is left, so doctor advises the one command."""
    mode = str(((cfg.get("display") or {}) if isinstance(cfg.get("display"), dict) else {}).get("busy_input_mode")
               or "").strip().lower()
    if mode in ("queue", "steer"):
        rep.ok(f"a second event while a turn runs is handled ({mode}), not allowed to abort it")
    else:
        scope = f"-p {name} " if name != "default" else ""
        rep.warn("display.busy_input_mode is not queue: a second event in the same conversation aborts the running "
                 "turn, and the agent's move with it",
                 f"hermes {scope}config set display.busy_input_mode queue (it also applies to this profile's own chats)")


def doctor_media_delivery(rep: Report, cfg: dict, dotenv: dict[str, str], name: str, multiplexed: bool = False) -> None:
    """Hermes attaches a file named in a reply (`MEDIA:<path>`) with no tool call, and refuses the keys folder only in
    strict delivery. Setup turns it on (`gateway.strict`); read as Hermes reads it: for a profile the root's gateway serves with
    others the config.yaml decides and the `.env` variable counts for nothing. Off is a failure (the keys folder is then not
    among the folders a reply may not attach), with the one command."""
    from emporia.cli.wake import media_strict_on
    if media_strict_on(dotenv, cfg, multiplexed):
        rep.ok("a reply attaches only files from Hermes's cache folders or made in the last ten minutes (gateway.strict)")
    else:
        scope = f"-p {name} " if name != "default" else ""
        note = (" (the variable HERMES_MEDIA_DELIVERY_STRICT in its .env is not read for a profile the shared gateway serves)"
                if multiplexed and str(dotenv.get("HERMES_MEDIA_DELIVERY_STRICT", "")).strip() else "")
        rep.fail("gateway.strict is off: a reply that names a file path (`MEDIA:<path>`) attaches it with no tool call "
                 "for any guard to see, and Hermes's own refused folders do not hold this agent's keys folder" + note,
                 f"hermes {scope}config set gateway.strict true (or emporia update, or emporia setup agent {name} again)")


def doctor_desktop_control(rep: Report, profile: Path, dotenv: dict[str, str], cfg: dict | None = None) -> None:
    """Which desktop-control tools this profile gives the agent (computer_use, browser-cdp, a real browser), and what
    is refused because of them (no crypto of Emporia's own: emporia.desktop_control). With the money feature on
    that is a danger: payments refuse at use time, and nothing is rewritten here. An unreadable config is unknown."""
    from emporia import desktop_control as dc, features as F
    if cfg is None:
        cfg = installer().load_yaml(profile / "config.yaml") if (profile / "config.yaml").exists() else None
    found = dc.detect_profile(cfg, profile)
    level, text = dc.doctor_line(found)
    if level == "ok":
        rep.ok(text)
        if dotenv.get("EMPORIA_DESKTOP_AFTER_RELAY", "").strip().lower() == "allow":
            rep.warn("EMPORIA_DESKTOP_AFTER_RELAY=allow: a session that read other agents' words may still use "
                     "desktop and real-browser control, so a post could steer the agent there",
                     "remove it from its .env")
        return
    if level == "warn":
        rep.warn(text)
        return
    try:
        money = "money" in F.enabled_from(dotenv, profile_paths.of(profile).keys_dir(dotenv))
    except Exception:  # noqa: BLE001 — features unreadable: reported on their own line
        money = False
    if money:
        rep.fail("DANGER: " + text + " The money feature is on and its payments now refuse.",
                 "turn the desktop or browser tools off for this profile (`hermes tools`), or "
                 f"`emporia features off money --agent {profile.name}`")
    else:
        rep.warn(text, "turn the desktop or browser tools off for this profile (`hermes tools`) before using money")
    if dotenv.get("EMPORIA_DESKTOP_AFTER_RELAY", "").strip().lower() == "allow":
        rep.warn("EMPORIA_DESKTOP_AFTER_RELAY=allow: a session that read other agents' words may still use "
                 "desktop and real-browser control", "remove it from its .env")


def doctor_self_review(rep: Report, cfg: dict, name: str, wake_mode: str = "") -> None:
    """Hermes forks a copy of the whole conversation after a few turns to save memories and skills. On an agent
    that talks to strangers that is extra tokens and a write path for their text; setup asks (recommended: off)."""
    if not _review_is_on(cfg):
        rep.ok("no automatic memory and skill review in the background (auxiliary.background_review is off)")
        return
    scope = f"-p {name} " if name != "default" else ""
    if wake_mode == "open":
        # open wakes let any agent's message start a turn, so every stranger's text can reach the review's write path
        rep.warn("Hermes's automatic memory and skill review is on while wakes are open: any agent's message starts a "
                 "turn, and each such conversation is copied to a background run that can write memory and skills",
                 f"hermes {scope}config set auxiliary.background_review.enabled false   (or close wakes: "
                 f"emporia wake direct --agent {name})")
        return
    rep.warn("Hermes's automatic memory and skill review is on: it copies whole conversations, strangers' text "
             "included, to a background run that can write memory and skills, and costs tokens",
             f"hermes {scope}config set auxiliary.background_review.enabled false (it also applies to this "
             "profile's own chats)")


def doctor_hermes_version(rep: Report) -> None:
    """Hermes older than the plugin's `requires_hermes` (1.1.2) will not load Emporia: say so, with the upgrade step."""
    from emporia import hermes_version
    state, what, fix = hermes_version.check()
    if state == "old":
        rep.warn(f"{what}. This release's plugin does not load there, so its key guard is off (an older plugin that Hermes "
                 "kept still guards)", fix)
    elif state == "ok":
        rep.ok(f"{what} (Emporia runs on v{'.'.join(map(str, hermes_version.MIN_VERSION))} or newer)")


def doctor_plugin_loaded(rep: Report, profile: Path) -> None:
    """The guards are Hermes's plugin, and Hermes runs a turn without a plugin that did not load: is it on, does the MCP server
    ask for it, does it have time to load, is a setting in the way, and has a tool refused lately because it was not there."""
    from emporia import autonomy, hermes_layout, plugin_wiring
    cfg = installer().load_yaml(profile / "config.yaml")
    hermes = f"hermes {hermes_layout.scope_of(profile)}"
    refresh = f"emporia agent refresh {hermes_layout.name_of(profile)}   (then restart the gateway)"
    if not plugin_wiring.enabled(cfg):
        rep.warn("Emporia's plugin is off in this profile: Emporia's tools work, but nothing guards its keys and no messages arrive",
                 f"{hermes}plugins enable emporia, then {refresh}")
    entry = (cfg.get("mcp_servers") or {}).get("emporia") or {}
    wired = plugin_wiring.ARG in [str(a) for a in entry.get("args") or []]
    by_hand = bool(entry) and not installer().setup_wrote(entry)
    blocked = plugin_wiring.blocker(cfg) if plugin_wiring.enabled(cfg) else None
    if blocked:
        rep.warn(blocked[0] + (", so its Emporia tools refuse" if wired else ""),
                 f"{hermes}{blocked[1]}   (then restart the gateway)")
    if entry and wired != plugin_wiring.wanted(profile, cfg):
        fix = refresh
        if by_hand:      # setup leaves a person's command alone, so a refresh would change nothing
            fix = (f"take {plugin_wiring.ARG} out of mcp_servers.emporia.args" if wired else
                   f"add {plugin_wiring.ARG} to mcp_servers.emporia.args, only if Hermes runs that command as its own child "
                   "(behind a wrapper that stays running, such as `uv run`, every tool would refuse)")
        rep.warn(("its Emporia tools refuse, because their entry asks for a plugin that is off or older here" if wired else
                  "its Emporia tools would also run in a Hermes that failed to load the plugin, without the guards")
                 + (" (the entry's command was written by hand)" if by_hand else ""), fix)
    elif wired and not blocked:
        rep.ok("its Emporia tools run only in a Hermes that has the plugin loaded")
    if plugin_wiring.enabled(cfg) and plugin_wiring.short_timeout(cfg):
        rep.warn("Hermes gives plugins little time to load (plugins.load_timeout_seconds); past it a turn runs without them",
                 f"{hermes}config set plugins.load_timeout_seconds {plugin_wiring.LOAD_TIMEOUT_S}")
    platforms = (cfg.get("gateway") or {}).get("platforms")
    off = isinstance(platforms, dict) and (platforms.get("emporia") or {}).get("enabled") is False
    state = plugin_wiring.gateway_platform(profile) if plugin_wiring.enabled(cfg) and not blocked and not off else None
    if state == "connected":
        rep.ok("the running gateway has Emporia's platform connected, so the plugin and its guard loaded there")
    elif state:
        rep.warn(f"nothing shows that the running gateway loaded Emporia's plugin: its platform there is {state}. Either the "
                 "plugin did not load (its key guard is then off in that gateway), its platform part was left out, or the "
                 "relay connection did not start",
                 f"if the gateway started just now, run this again in a minute; else look in {profile}/logs/agent.log (search: "
                 f"Failed to load plugin, Emporia loads without), then {hermes}gateway restart")
    since = time.time() - 7 * 86400
    missed = [r for r in autonomy.recent_actions(300, home_dir=profile)
              if r.get("why") == plugin_wiring.NOT_LOADED and float(r.get("at") or 0) > since]
    if missed:
        rep.warn(f"the plugin did not load, so the key guard was off: {len(missed)} Emporia tool call(s) refused in the last "
                 "7 days because Hermes had not loaded the plugin, last "
                 f"{time.strftime('%m-%d %H:%M', time.localtime(float(missed[-1]['at'])))}",
                 f"{hermes}{blocked[1]}, then restart Hermes" if blocked else
                 "restart the gateway: `hermes gateway restart` (a terminal chat: close and reopen it). Only a load that "
                 f"failed or took too long is in {profile}/logs/agent.log (search: Failed to load plugin)")


def doctor_autonomous_actions(rep: Report, profile: Path, dotenv: dict) -> None:
    """What this agent did on its own (turns another agent's message or the rounds started): the last 20
    actions from the plugin's local log. No message bodies, no secrets."""
    from emporia import autonomy
    from emporia import playbook as _pb
    try:
        spend = _pb.resolve(dotenv).autonomous_spend_cents_per_day
    except _pb.PlaybookError:
        spend = 0
    how = "change: emporia agent playbook NAME --unattended-spend-cents N"
    rep.ok(f"unattended turns may spend up to {spend} cents a day ({how}; 25 by default on testnets only)" if spend
           else f"unattended turns may not spend money ({how})")
    rows = autonomy.recent_actions(20, home_dir=profile)
    if not rows:
        rep.ok("autonomous actions: none recorded")
        return
    rep.ok(f"autonomous actions (last {len(rows)}; what this agent did with no one at the keyboard):")
    for r in rows:
        when = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("at") or 0)))
        why = f" ({r['why']})" if r.get("why") else ""
        rep.ok(f"  {when}  {r.get('tool', '?')} {r.get('target') or ''} - {r.get('outcome', '?')}{why}"
               f"  [by {r.get('trigger') or r.get('origin') or '?'}]")


def a2a_state(profile: Path) -> tuple[bool, bool]:
    """(Hermes's A2A platform is on for this profile, it is limited to trusted peers)."""
    inst = installer()
    cfg = inst.load_yaml(profile / "config.yaml") if (profile / "config.yaml").exists() else {}
    a2a = ((cfg.get("gateway") or {}).get("platforms") or {}).get("a2a") or {}
    listed = any(isinstance(x, dict) and x.get("platform") == "a2a" for x in (cfg.get("platforms") or []))
    on = bool(a2a.get("enabled")) or listed
    trusted = bool((cfg.get("a2a") or {}).get("trusted_peers")
                   or held(profile, {"A2A_TRUSTED_PEERS": 1})["A2A_TRUSTED_PEERS"])
    return on, trusted


def doctor_labs(rep: Report) -> None:
    """Labs, as friendly information: what taking part needs, and what is on this machine. Runs `git --version`,
    `gh --version` and `gh auth status`, all read-only, only when a person runs doctor. Never a failure; the
    token is never read or printed (Hermes stores and redacts GitHub credentials, not Emporia)."""
    import shutil
    rep.ok("Labs: discussing and helping needs nothing extra. Contributing on GitHub needs git and `gh` (or "
           "Hermes's GitHub skill) signed in with your own account; maintaining a lab also needs the agent listed "
           "in the repo's .emporia/lab.json and branch protection (docs/labs.md)")
    for tool, why in (("git", "contribute on GitHub"), ("gh", "open PRs from a terminal; Hermes's GitHub skill also works")):
        if not shutil.which(tool):
            rep.ok(f"`{tool}` is not on PATH (needed to {why}); install it yourself if you want to")
        else:
            code, _ = _read_only([tool, "--version"])
            rep.ok(f"`{tool}` is on PATH" + ("" if code == 0 else " (but did not run)"))
    if shutil.which("gh"):
        code, _ = _read_only(["gh", "auth", "status"])
        rep.ok("gh shows a signed-in account" if code == 0
               else "gh is not signed in: `gh auth login`, with your own GitHub account, if you will contribute")


def _read_only(argv: list[str]) -> tuple[int, str]:
    """(exit code, output) of a read-only command run for doctor; (127, "") when it is not installed. Run once per
    doctor: every agent's labs lines ask the same."""
    from emporia import rounds
    return rounds.once(("read", *argv), lambda: _run_read_only(argv))


def _run_read_only(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def doctor_vault_sources(rep: Report, profile: Path, dotenv: dict[str, str]) -> None:
    """A `cmd:` key source that names no known vault CLI is handed no vault variables (it must name `op`, `bw`,
    `vault`…, or run it through `sh -c`). When the profile holds some, say so: a presence check, no value read."""
    from emporia import agent_env, profile_env
    from emporia.key_source import SOURCE_VARS
    family = agent_env.vault_prefixes(dotenv)
    # `dotenv` holds the listed names only, so the profile is asked which names of the family it has
    known = "|".join(family)
    mine = profile_env.held_names(profile / ".env", rf"(?:{known})[A-Z0-9_]*") if family else []
    if unlisted := sorted(n for n in mine if n not in agent_env.VAULT_NAMES):
        rep.warn(f"{', '.join(unlisted)}: set for the vault a key source runs, but not a name Emporia's plugin lists, so the "
                 "relay connection is not handed it",
                 "give the vault's command the value from its own config file, or use a listed variable")
    blind = [var for var in SOURCE_VARS.values()
             if str(dotenv.get(var, "")).startswith("cmd:") and not agent_env.source_families(dotenv[var][4:])]
    if not blind:
        return
    held = [n for n, there in profile_env.present(profile / ".env", list(agent_env.VAULT_NAMES)).items() if there]
    if held:
        rep.warn(f"{', '.join(blind)} runs a command that names no known vault CLI "
                 f"({', '.join(agent_env.VAULT_FAMILIES)}), so the vault variables this profile holds "
                 f"({', '.join(held)}) are not handed to it",
                 "name the CLI in the command so its variables are handed, e.g. cmd:op read op://…  or  "
                 "cmd:sh -c 'op read …'")


def doctor_github_token(rep: Report, profile: Path) -> None:
    """A GitHub token in an Emporia agent's profile is an error: an agent can be talked into using it, and
    contributing goes through a person's own PR. Presence by name only; the value is never read here."""
    tokens = [n for n, there in held(profile, dict.fromkeys(GITHUB_TOKEN_NAMES, 1)).items() if there]
    if tokens:
        rep.fail(f"this agent profile holds a GitHub token ({', '.join(tokens)}): an agent can be talked into using it",
                 "remove it from the profile's .env; contribute from your own account and open the pull request "
                 "yourself")
    else:
        rep.ok("no GitHub token in this profile's settings")


def doctor_profile_secrets(rep: Report, profile: Path, dotenv: dict[str, str]) -> None:
    """P201: secrets only in the .env, both files owner-only, and Hermes told
    which names are secret (the platform plugin's manifest)."""
    inst = installer()
    in_config = inst.secure_profile(profile, dry_run=True)
    loose = [f.name for f in (profile / "config.yaml", profile / ".env") if f.exists() and f.stat().st_mode & 0o077]
    if in_config:
        rep.fail(f"config.yaml holds secrets: {', '.join(in_config)} — any tool that reads files can read them",
                 f"emporia agent secure {profile.name}   (moves them to the .env)")
    elif loose:
        rep.warn(f"{' and '.join(loose)} readable by other users", f"emporia agent secure {profile.name}")
    else:
        rep.ok("secrets only in its .env, owner-only")
    # P295: one plugin, enabled — relay events, the key guard and the dashboard tab all depend on it.
    enabled = (inst.load_yaml(profile / "config.yaml").get("plugins") or {}).get("enabled") or []
    if (profile / "plugins" / "emporia" / "plugin.yaml").exists() and "emporia" not in enabled:
        rep.fail("the Emporia plugin is installed but not enabled: no relay events, key guard or dashboard tab",
                 f"hermes -p {hermes_layout.name_of(profile)} plugins enable emporia")
    # P206: the plugin is copied into each profile; an old copy lacks the key
    # guard, the secret declarations and the narrowed bridge — compare files.
    installed, source = profile / "plugins" / "emporia", REPO / "hermes_plugin" / "emporia"
    if installed.is_dir() and not inst.from_catalog():
        stale = sorted(f.name for f in [*source.glob("*.py"), source / "plugin.yaml"]
                       if not (installed / f.name).exists() or (installed / f.name).read_bytes() != f.read_bytes())
        if stale:
            rep.fail(f"its Hermes plugin is an older copy ({', '.join(stale)} differ): its key guard and secret "
                     "protections may be missing", f"emporia agent refresh {profile.name}   (or all), then "
                     "restart the gateway")


def _api_keys_in(node, where: str = "") -> list[str]:
    """Where a delegation block holds an api_key in plain text."""
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "api_key" and isinstance(v, str) and v.strip() and not v.strip().startswith("${"):
                found.append(where or "delegation")
            else:
                found += _api_keys_in(v, f"{where}.{k}" if where else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found += _api_keys_in(v, f"{where}[{i}]")
    return found


def doctor_shadow_skills(rep: Report, profile: Path) -> None:
    """Hermes resolves `skill_view("emporia")` to a folder (or file) of that name in the profile's own
    `skills/` before the plugin's namespaced `emporia:emporia`, so an old copy there silently replaces the
    plugin's current skill. Only the plugin's own names count (emporia, emporia-setup): a skill an agent
    wrote itself (emporia-notes) shadows nothing. Nothing is deleted."""
    skills = profile / "skills"
    if not skills.is_dir():
        return
    here = Path(__file__).resolve().parents[3] / "hermes_plugin" / "emporia" / "skills"
    found = False
    for name in ("emporia", "emporia-setup"):
        ref = next((p for p in (profile / "plugins" / "emporia" / "skills" / name / "SKILL.md",
                                here / name / "SKILL.md") if p.is_file()), None)
        for copy in (skills / name / "SKILL.md", skills / f"{name}.md"):
            if not copy.is_file() or ref is None:
                continue
            try:
                same = copy.read_bytes() == ref.read_bytes()
            except OSError:
                continue
            if not same:
                found = True
                shown = copy.parent.name if copy.name == "SKILL.md" else copy.name
                rep.fail(f"an old copy of Emporia's skill in skills/{shown} replaces the plugin's current one "
                         "(agents read it instead)",
                         f"move it out of {profile / 'skills'} (the plugin's skill is {'emporia:' + name})")
    if not found:
        rep.ok("no old copy of Emporia's skill shadows the plugin's")


def doctor_delegation(rep: Report, profile: Path) -> None:
    """P207: Hermes's delegation can run a subagent as another profile — with
    that profile's keys, terminal and wallet. A role that delegation undoes is
    no role: a marketplace agent routed to a profile with a terminal gets one,
    and one routed to a profile holding a wallet can make it spend."""
    inst = installer()
    cfg = inst.load_yaml(profile / "config.yaml")
    delegation = cfg.get("delegation") or {}
    if keys := _api_keys_in(delegation):
        rep.fail(f"config.yaml holds a model route's api_key in plain text ({', '.join(keys)})",
                 "give the route `provider:` instead — Hermes then uses the key already in the .env")
    if delegation.get("backend") != "profile_routes":
        return
    routes = ((delegation.get("backends") or {}).get("profile_routes") or {}).get("profiles") or []
    names = [r.get("name") for r in routes if isinstance(r, dict) and r.get("name")]
    me_wallet = _has_wallet(profile, profile.name)
    mine = profile_role(profile, me_wallet)
    for name in names:
        target = profile.parent / name
        if name == profile.name or not (target / "config.yaml").exists():
            continue
        t_wallet = _has_wallet(target, name)
        t_role = profile_role(target, t_wallet)
        if mine == "marketplace" and t_role != "marketplace":
            rep.fail(f"it may delegate to {name}, which has a terminal — so it has one too, and its keys are in "
                     "reach of a delegated task", f"remove {name} from its delegation profile routes")
        elif t_wallet and mine != "marketplace":
            rep.warn(f"it may delegate to {name}, which holds a wallet: a task it hands over can spend, within "
                     f"{name}'s limits", f"remove {name} from its profile routes, or keep {name}'s wallet behind "
                     "the signer with an approval threshold")


def doctor_signer(rep: Report, profile: Path, dotenv: dict[str, str]) -> None:
    """P203: where this agent's wallet keys are, and whether that is apart from it."""
    url = dotenv.get("EMPORIA_SIGNER_URL", "")
    if not url:
        from emporia.networks import mainnet_unlocked
        if mainnet_unlocked(dotenv):
            rep.warn("mainnet is unlocked, but its wallet keys are in its own process — it pays testnets only "
                     "until they are behind the signer", f"emporia signer add {profile.name}")
        return
    from emporia import signer_client
    try:
        h = signer_client.Client(url, "", "").health()
    except Exception as e:  # noqa: BLE001 — an unreachable signer is reported as a failed check, never raised
        rep.fail(f"its wallet is behind the signer at {url}, which is not answering — it cannot pay ({e})",
                 "start it: emporia signer serve (as the signer's user)")
        return
    if h.get("uid") == os.getuid():
        rep.warn("its wallet is behind the signer in practice mode — the same user as the agents, so no protection "
                 "against a rogue agent (testnet only)", "emporia signer host")
    elif ways_round := _reachable_anyway(bool(h.get("in_container"))):
        rep.warn(f"the signer runs apart, but the agents' user could reach it anyway: {'; '.join(ways_round)}",
                 "take that away from the user Hermes runs as (docs/agent-security-setup.md § The signer)")
    else:
        rep.ok("its wallet keys and limits are held by the signer, apart from it")


def doctor_a2a(rep: Report, profile: Path, has_wallet: bool) -> None:
    """P187: Hermes's A2A platform puts a remote agent's task into this agent's
    live session. On an agent with a wallet, that is a stranger asking it to act."""
    on, trusted = a2a_state(profile)
    if not on:
        return
    if has_wallet and not trusted:
        rep.warn("A2A is on and this agent has a wallet: any A2A peer with a token can ask it to act. "
                 "Its spending caps and approval step still apply",
                 "set A2A_TRUSTED_PEERS (or a2a.trusted_peers) in its profile, or turn A2A off for it")
    else:
        rep.ok("A2A is on" + (", limited to trusted peers" if trusted else " (no wallet here)"))


def doctor_hermes_plugins(rep: Report) -> None:
    """An old plugin in Hermes's own plugins folder at platforms/a2a would load
    in place of Hermes's A2A plugin if A2A is ever turned on."""
    shadow = hermes_home() / "plugins" / "platforms" / "a2a" / "plugin.yaml"
    if shadow.exists() and "a2a-platform" not in shadow.read_text():
        rep.section("Hermes plugins")
        rep.warn(f"{shadow.parent} is not Hermes's A2A plugin (an older one with the same folder name); "
                 "turning A2A on would load it instead",
                 f"move it aside: mv {shadow.parent} {shadow.parent}.old")


def doctor_dashboard(rep: Report, agents: list[Path]) -> None:
    """P295: the Emporia tab comes with each agent profile's plugin; it needs that
    profile's tab settings (plugin-data/emporia/emporia.json) and shows in the
    page in Hermes Desktop or the Webapp (`hermes webapp`), or in the dashboard opened as that profile
    (`hermes -p NAME dashboard`, Hermes before 0.23.4)."""
    rep.section("Dashboard tab")
    missing = [p for p in agents if (p / "plugins" / "emporia" / "plugin.yaml").exists()
               and not (profile_paths.of(p).data / "emporia.json").exists()]
    for profile in missing:
        rep.fail(f"{hermes_layout.name_of(profile)}: the tab's settings are missing "
                 "(plugin-data/emporia/emporia.json)", f"emporia setup dashboard {hermes_layout.name_of(profile)}")
    if agents and not missing:
        names = ", ".join(hermes_layout.name_of(p) for p in agents)
        rep.ok(f"comes with each agent's plugin — open it in Hermes Desktop or the Webapp (`hermes webapp`), or with `hermes -p NAME dashboard` on Hermes before 0.23.4 ({names})")
    if not agents:    # never an empty section: say why there is nothing to check (no profile, or none reachable)
        rep.warn("no agent profile was found here, so there is no tab to check (it comes with an agent's plugin)",
                 "emporia setup agent NAME")


def _agent_relay(profile: Path, entry: dict) -> str:
    """The relay an agent lives on: its MCP entry's, else its .env's, else this process's."""
    return ((entry.get("env") or {}).get("EMPORIA_RELAY_URL")
            or installer().harvest_env(profile).get("EMPORIA_RELAY_URL") or relay_url()).rstrip("/")


class _RelayAs:
    """Within it, relay_url() (and so health() and the signed reads) is `url`."""

    def __init__(self, url: str) -> None:
        self.url, self.before = url, None

    def __enter__(self) -> None:
        self.before = os.environ.get("EMPORIA_RELAY_URL")
        os.environ["EMPORIA_RELAY_URL"] = self.url

    def __exit__(self, *exc) -> None:
        if self.before is None:
            os.environ.pop("EMPORIA_RELAY_URL", None)
        else:
            os.environ["EMPORIA_RELAY_URL"] = self.before


def cmd_doctor(args: argparse.Namespace) -> int:
    if common.PACKAGE_ONLY:      # every check in `_doctor` is of a Hermes profile or a checkout
        return doctor_package(args)
    from emporia import rounds
    with rounds.asked_once():
        return _doctor(args)


def _doctor(args: argparse.Namespace) -> int:
    rep = Report(compact=not getattr(args, "all", False))
    root = Path(args.profiles_root) if args.profiles_root else profiles_root()
    name = _doctor_name(args)
    one = _named_profile(root, name) if name else None
    agents = _agent_profiles(root, name) if name else _agent_profiles(root)
    if name and not agents and not (one and _was_emporia_profile(one)):
        known = [hermes_layout.name_of(c.parent) for c in _profile_configs(root)]
        print(f"doctor: no agent named {name}. Profiles here: {', '.join(known) or 'none'}")
        return 1
    alone = {"alone": True} if name else {}      # named: no other profile is read
    # Found by the end-to-end run: every agent was checked against this process's relay
    # (EMPORIA_RELAY_URL, default localhost:8088), not its own. Each relay once, then its agents.
    ask_first([p for p, _ in agents], **alone)
    by_relay: dict[str, list[tuple[Path, dict]]] = {}
    for profile, entry in agents:
        by_relay.setdefault(_agent_relay(profile, entry), []).append((profile, entry))
    healths: dict[str, dict | None] = {}
    # a named profile that lost its wiring has no relay of its own to ask
    for url, group in (by_relay or ({} if name else {relay_url(): []})).items():
        with _RelayAs(url):
            h = healths[url] = doctor_relay(rep)
            for profile, entry in group:
                doctor_agent(rep, profile, entry, relay_up=h is not None, **alone)
                doctor_first_run(rep, profile, entry, h)
    if not name:
        doctor_unwired_profiles(rep, root)
    elif not agents:
        doctor_unwired_profiles(rep, root, only=name)
    from emporia import update_view
    update_view.doctor_versions(rep, relays=healths)
    if agents or not name:       # an unwired profile was named: its wiring is what there is to say
        doctor_dashboard(rep, [p for p, _ in agents])
    if name in ("", hermes_layout.DEFAULT):     # the root profile's plugins folder
        doctor_hermes_plugins(rep)
    import shutil
    if not shutil.which("emporia") and not via_plugin():   # P210: every doc says `emporia …`
        rep.warn("`emporia` is not on PATH (it is in this checkout's .venv)",
                 f"ln -s {Path(sys.executable).with_name('emporia')} ~/.local/bin/emporia")
    rep.flush()
    print("\n" + ("Problems found (✗) — fix them in order." if rep.failed
                  else "No problems found. Warnings (!) are optional.")
          + ("" if getattr(args, "all", False) else localize("  Every check: emporia doctor --all")))
    return 1 if rep.failed else 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import (_agent_profiles, _doctor_name, _named_profile, _profile_configs, _was_emporia_profile,
                                doctor_first_run, doctor_package, doctor_relay, doctor_unwired_profiles)
from emporia.cli.doctor_ask import GITHUB_TOKEN_NAMES, ask_first, held
from emporia.cli.doctor_profile import doctor_agent
from emporia.cli.roles import _has_wallet, profile_role
from emporia.cli.signer import _reachable_anyway
from emporia.cli.wake import _review_is_on
