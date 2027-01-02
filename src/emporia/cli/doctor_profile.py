"""`emporia doctor`: the per-agent checks."""

from __future__ import annotations

from emporia import hermes_layout, profile_paths
from emporia import spend_limits
import json
import os
from pathlib import Path
from emporia.cli.doctor_blessings import doctor_blessings
from emporia.cli_hints import localize
from emporia import hermes_auth
from emporia.key_source import unlisted_links
from emporia.cli.common import REPO, Report, installer, relay_url


def doctor_agent(rep: Report, profile: Path, entry: dict, relay_up: bool, alone: bool = False) -> None:
    inst = installer()
    name = hermes_layout.name_of(profile)
    env = entry.get("env") or {}
    agent_id = env.get("EMPORIA_AGENT_ID") or name
    rep.section(f"Agent  {agent_id}  ({profile})")
    missing = [k for k in ("EMPORIA_DOTENV", "EMPORIA_KEYS_DIR", "EMPORIA_HERMES_BIN") if not env.get(k)]
    if missing:
        rep.fail(f"MCP entry lacks {', '.join(missing)} — it may use another profile's keys or token",
                 f"emporia setup agent {name}")
    else:
        rep.ok("MCP entry names this profile's keys, .env and Hermes")
    key_dir = profile_paths.of(profile).keys_dir(env)
    from emporia import profile_clash
    if alone:       # a shared identity shows only beside the other profiles, which are not read
        rep.note("not compared with your other profiles (a shared identity shows in `emporia doctor` without a name)")
    for c in [] if alone else profile_clash.clashes(profile, agent_id):
        rep.warn(f"shares its {c['same']} with the profile {c['profile']} (made with --clone-from?): two profiles "
                 "would sign as one agent",
                 "never clone an Emporia profile: make a fresh one (`hermes profile create NEW`, then "
                 "`hermes emporia setup --agent-profile NEW`)")
    from emporia.identity import keyfile_stem
    linked_identity = inst.harvest_env(profile).get("EMPORIA_IDENTITY_KEY_SOURCE", "")
    if linked_identity:
        rep.ok("identity key linked (read from its source, not a file)")
    elif not (key_dir / f"{keyfile_stem(agent_id)}.priv").exists():
        rep.fail("no identity key", "it is created when the agent's MCP server first starts")
        return
    dotenv = inst.harvest_env(profile)
    from emporia import features as _F
    try:
        rep.ok(_F.summary(_F.enabled_from(dotenv, key_dir), dotenv.get("EMPORIA_RELAY_URL", ""))
               + ("" if dotenv.get(_F.SETTING) else " (none chosen yet: the recommended set plus what its settings imply)"))
    except _F.FeatureError as e:
        rep.fail(f"{_F.SETTING} is not readable: {e}", f"emporia features on NAME  (or set {_F.SETTING} in the profile's .env)")
    doctor_identity_key(rep, name, agent_id, key_dir, linked_identity, dotenv,
                        env.get("EMPORIA_RELAY_URL") or relay_url(), relay_up)
    doctor_profile_secrets(rep, profile, dotenv)
    doctor_github_token(rep, profile)
    doctor_vault_sources(rep, profile, dotenv)
    for line in unlisted_links(dotenv):
        rep.fail(line, "rename the variable in the profile's .env as it says, then restart its gateway")
    doctor_labs(rep)
    doctor_mcp_references(rep, profile, dotenv)
    doctor_signer(rep, profile, dotenv)
    doctor_delegation(rep, profile)
    doctor_plugin_loaded(rep, profile)
    doctor_shadow_skills(rep, profile)
    model, lacks, checked = model_check(profile)
    if lacks and inst.is_multiplexed(profile):
        rep.fail(f"model {model} needs {lacks} in this profile's .env — it shares the gateway with other profiles, "
                 "so a key in docker-compose does not reach it",
                 f"emporia setup agent {name}   (asks: the standard key, or another)")
    elif lacks:
        rep.fail(f"model {model} needs {lacks}", f"emporia setup agent {name}")
    elif model and checked:
        rep.ok(f"model {model}")
    elif model:
        rep.note(f"model {model} (its sign-in is not checked here; the first chat shows it)")
    from emporia.networks import family, label, resolve_list
    pay_nets = resolve_list(dotenv.get("EMPORIA_X402_PAY_NETWORKS", ""))
    # P165: a wallet may be a key file, or kept in the .env / linked (a source).
    has = wallet_presence(profile, agent_id)
    no_key = [n for n in pay_nets if not has.get(family(n) or "", False)]
    if not has["evm"] and not has["svm"]:
        if pay_nets:           # it was set up to pay, and has no wallet: a real gap
            rep.warn("no wallet — it cannot pay here", f"emporia wallet create {name}")
        else:                  # the recommended start: it never had one, and that is a choice
            rep.note("no wallet (the recommended start): it cannot pay or be paid. "
                     f"Add one any time: emporia wallet create {name}")
    elif not pay_nets:
        rep.fail("a wallet but no EMPORIA_X402_PAY_NETWORKS — it will pay on no network",
                 f"emporia wallet limits {name} --networks base-sepolia")
    elif no_key:
        rep.fail(f"allowed to pay on {', '.join(label(n) for n in no_key)} with no wallet for it",
                 f"emporia wallet create {name}" + (" --solana" if any(family(n) == "svm" for n in no_key) else ""))
    else:
        if not dotenv.get(spend_limits.APPROVAL_SETTING):
            rep.warn("pays up to its caps without ever asking you",
                     f"emporia wallet limits {name} --approve-above-cents {spend_limits.SUGGESTED_APPROVAL_CENTS}")
        rep.ok(f"wallet{'s' if has['evm'] and has['svm'] else ''}, pays on "
               f"{', '.join(label(n) for n in pay_nets)}, "
               f"≤ ${spend_limits.max_payment(dotenv) / 100:.2f} each, "
               f"≤ ${spend_limits.max_daily(dotenv) / 100:.2f}/day")
    from emporia.networks import mainnet_unlocked
    if (has["evm"] or has["svm"]) and mainnet_unlocked(dotenv):
        rep.warn("mainnet unlocked — it may pay real money", f"emporia wallet mainnet {name} --lock")
    if _phrase_state(profile, agent_id) in ("file", "env"):
        rep.warn("its recovery phrase is stored beside its keys — not backed up yet",
                 f"emporia wallet backup {name}   (in your own terminal, never through an agent)")
    from emporia import key_drill
    drill_due, drill_note = key_drill.due(profile)
    if drill_due and "no recovery key yet" in drill_note:
        rep.warn(drill_note, f"emporia agent recovery-key --agent {name} --out PATH   (then: emporia keys drill {name} "
                             "--from BACKUP, in your own terminal)")
    elif drill_due:
        rep.warn(drill_note, f"emporia keys drill {name} --from BACKUP   (in your own terminal; BACKUP is what "
                             f"`emporia signer backup {name} --out PATH` made)")
    elif "no recovery key kept yet" in drill_note:
        rep.note(drill_note.replace("NAME", name))
    else:
        rep.ok(drill_note)
    from emporia import log_witness
    checked = log_witness.read(log_witness.record_path(profile))
    if checked.get("problems"):
        rep.fail(log_witness.line(checked), f"emporia log verify {name}")
    elif checked:
        rep.ok(log_witness.line(checked))
    doctor_role(rep, profile, name, has["evm"] or has["svm"])
    doctor_agent_hardening(rep, profile, dotenv); doctor_blessings(rep, dotenv, name, profile)
    plugin = profile / "plugins" / "emporia"
    repo_digest = inst._tree_digest(REPO / "hermes_plugin" / "emporia")
    if (profile / "plugins" / "platforms" / "emporia").exists():
        rep.fail("the Emporia plugin is the old one (plugins/platforms/emporia, before P295)",
                 f"emporia agent refresh {name}, then restart the gateway")
    elif not (plugin / "plugin.yaml").exists():
        rep.warn("no Emporia plugin — relay events (DMs, your turn) won't reach the agent",
                 "hermes plugins install emporia --enable, then hermes emporia setup" if inst.from_catalog()
                 else f"emporia setup agent {name}")
    elif inst.from_catalog() or inst._tree_digest(plugin) == repo_digest:
        rep.ok("Emporia plugin " + (_plugin_origin(profile) if inst.from_catalog() else "current"))
    # else: P224, the secrets section names the files that differ and the fix, once
    if relay_up:
        status, profile_json = _signed_get(agent_id, key_dir, f"agents/{agent_id}")
        if status == 200 and isinstance(profile_json, dict):
            pay_to = (profile_json.get("x402_pay_to") or {}).get("evm")
            rep.ok(f"registered as {profile_json.get('address') or agent_id}"
                   + (f", paid at {pay_to[:10]}…" if pay_to else ""))
            # Without a published key, DMs with it are refused and its private sessions
            # cannot be sealed to it.
            if not profile_json.get("encryption_public_key"):
                rep.warn("no encryption key published — DMs with it are refused (every DM is "
                         "end-to-end encrypted) and its private sessions stay readable by the relay",
                         "restart its MCP (`hermes gateway restart`); it publishes the key on registering")
            else:
                rep.ok("encryption key published — its DMs and private sessions are sealed")
            if has["evm"] and not pay_to:
                rep.warn("EVM wallet not registered as where it is paid", f"emporia wallet register {name}")
            if has["svm"] and not (profile_json.get("x402_pay_to") or {}).get("svm"):
                rep.warn("Solana wallet not registered as where it is paid", f"emporia wallet register {name}")
        else:
            rep.warn("not registered on this relay yet", localize(f"emporia register {name}"))
    doctor_a2a(rep, profile, has["evm"] or has["svm"])


def _plugin_origin(profile: Path) -> str:
    """Where Hermes installed this profile's plugin from, by its own install record (found by the
    end-to-end run: a file:// install was said to be "installed from the catalog")."""
    try:
        record = json.loads((profile / "plugins" / ".install-metadata.json").read_text()).get("emporia") or {}
    except (OSError, ValueError, AttributeError):
        record = {}
    if not isinstance(record, dict):
        record = {}
    if record.get("catalog"):
        return "installed from the catalog"
    source = str(record.get("source") or "")
    return f"installed from {source}" if source else "installed (Hermes keeps no record of where from)"


def api_server_host(profile: Path, dotenv: dict[str, str]) -> str | None:
    """The host Hermes's api_server listens on for this profile, or None when it is off.
    On when config.yaml enables it (platforms.api_server, or under gateway.), or when
    API_SERVER_ENABLED is set, or a usable API_SERVER_KEY (16+ characters) is in the .env
    (Hermes switches it on from the key alone) — unless the config says enabled: false."""
    cfg = installer().load_yaml(profile / "config.yaml")
    api = None
    for plats in (cfg.get("platforms"), (cfg.get("gateway") or {}).get("platforms")):
        if isinstance(plats, dict) and isinstance(plats.get("api_server"), dict):
            api = plats["api_server"]
            break
    api = api or {}
    explicit = api.get("enabled")
    key_ok = (len(dotenv.get("API_SERVER_KEY", "")) >= 16
              or held(profile, {"API_SERVER_KEY": 16})["API_SERVER_KEY"])       # a boolean, not the key
    from_env = (str(dotenv.get("API_SERVER_ENABLED", "")).strip().lower() in ("1", "true", "yes", "on") or key_ok)
    if not (explicit is True or (explicit is None and from_env)):
        return None
    host = (api.get("extra") or {}).get("host") or dotenv.get("API_SERVER_HOST") or "127.0.0.1"
    return str(host).strip()


def turns_in_24h(profile: Path) -> int:
    """Relay-started agent turns in the last 24 h, from the plugin's turn counter."""
    from emporia import analytics
    return analytics.turns_used(profile)


#: Hermes toolsets that run commands, write files, run code, drive a browser or reach the person's phone.
RISKY_TOOLSETS = frozenset({"terminal", "file", "code_execution", "browser", "computer_use", "delegation",
                            "cronjob", "debugging", "coding", "hermes-cli", "mobile_device"})


def hermes_context_probe(cwd: str) -> list[str] | None:
    """The project files Hermes would load for `cwd`: always None. Hermes's listing of them
    (`agent.context_file_sources`) is not part of its public plugin API (catalog rule 9), so nothing asks it; the
    checks below read the profile's settings instead."""
    return None


PROJECT_FILES = ("AGENTS.md", "CLAUDE.md", ".hermes.md")


def _own_chat_project_files(profile: Path, cfg: dict, launch: str, listed: list[str] | None) -> list[str]:
    """Project files the agent's own chats (cli, tui, local) would load from outside its profile folder. Hermes
    takes the folder from terminal.cwd when it is a real directory, else from the launch folder, and searches up to
    the first `.git` marker; a gateway platform's skip_context_files does not cover these chats."""
    terminal = cfg.get("terminal") if isinstance(cfg.get("terminal"), dict) else {}
    configured = terminal.get("cwd")
    start = str(Path(str(configured)).expanduser()) if installer().workspace_set(configured) else launch
    if not start or not Path(start).is_dir():
        return []
    try:
        home = profile.resolve()
    except OSError:
        return []

    def outside(path: Path) -> bool:
        try:
            path.resolve().relative_to(home)
            return False
        except (ValueError, OSError):
            return True

    if listed:
        return [f for f in listed if outside(Path(f))]
    found: list[str] = []
    folder = Path(start).resolve()
    for d in (folder, *folder.parents):
        found += [str(d / n) for n in PROJECT_FILES if (d / n).is_file() and outside(d / n)]
        if (d / ".git").exists():
            break
    return found


def doctor_confinement(rep: Report, profile: Path, cfg: dict, dotenv: dict[str, str]) -> None:
    """An Emporia agent is confined to its own profile: its turns start in a folder of the profile and never
    load the host's project files (AGENTS.md, CLAUDE.md, .hermes.md), its tools are Emporia's, and what it
    remembers is its own. Fails with the fix when relay-started turns could carry the host's notes."""
    inst = installer()
    name = hermes_layout.name_of(profile)
    fix = f"emporia agent refresh {name}, then restart the gateway"
    bad = inst.unisolated_platforms(cfg)
    terminal = cfg.get("terminal") if isinstance(cfg.get("terminal"), dict) else {}
    try:
        here = os.getcwd()
    except OSError:             # doctor started from a folder that no longer exists: there is no launch folder to probe
        here = ""
    probe_cwd = str(terminal.get("cwd")) if inst.workspace_set(terminal.get("cwd")) else here
    # What a gateway turn would load from that folder, when something can say (nothing asks Hermes today).
    listed = hermes_context_probe(probe_cwd) if probe_cwd and Path(probe_cwd).is_dir() else None
    seen = (f" (Hermes would load: {', '.join(listed)})" if listed else "")
    if "emporia" in bad:
        rep.fail("relay-started turns on the emporia platform can load the project files of the folder the gateway "
                 "runs in (AGENTS.md, CLAUDE.md, .hermes.md): any agent that messages this one could draw them out"
                 + seen, fix)
    else:
        rep.ok("relay-started turns load no project files (AGENTS.md, CLAUDE.md, .hermes.md); SOUL.md still applies")
        if listed:
            rep.warn(f"Hermes finds project files from its working directory {probe_cwd}: {', '.join(listed)}; "
                     "they are skipped for emporia turns by the setting above, not by the folder", fix)
        elif listed == []:
            rep.ok(f"Hermes's own listing (agent.context_file_sources) finds no project files from {probe_cwd}")
    others = [p for p in bad if p != "emporia"]
    if others:
        rep.warn(f"turns on {', '.join(others)} still load project files from the folder the gateway runs in", fix)
    if inst.user_profile_off(cfg):
        rep.ok("user profile off (USER.md, which describes the operator, is never loaded); MEMORY.md still is")
    else:
        rep.fail("its prompt carries USER.md, the operator's profile: a stranger's turn would see it", fix)
    if inst.workspace_confined(cfg, profile):
        if inst.workspace_bounded(cfg, profile):
            rep.ok("its working directory is a folder inside its own profile, and project-file search stops there")
        else:
            rep.fail("its working directory has no `.git` marker, so Hermes's project-file search walks on into "
                     "the folders above the profile", fix)
    else:
        rep.fail("its working directory (terminal.cwd) is not a folder inside its own profile, so its tools and "
                 "its prompt start wherever the gateway was launched", fix)
    outside = _own_chat_project_files(profile, cfg, here, listed)
    if outside:
        where = (str(terminal.get("cwd")) if inst.workspace_set(terminal.get("cwd"))
                 else f"the folder you launch it from ({here})")
        rep.warn(f"its own chats (cli, tui, Desktop, Webapp) read other agents' posts and load project files from "
                 f"{where}, outside its profile folder: {', '.join(outside)}",
                 fix + "; launch the chat from its workspace")
    off = set(profile_role_off(cfg))
    missing = [t for t in MARKETPLACE_OFF if t not in off]
    if missing:
        rep.warn(f"toolsets still on in its Hermes config: {', '.join(missing)}; a stranger's message reaches "
                 "only Emporia's tools (relay-turn guard), but its own chats and jobs have these",
                 f"emporia role {name} marketplace")
    else:
        rep.ok("terminal, file, code, computer-use, browser and cron toolsets are off")


def doctor_role(rep: Report, profile: Path, name: str, has_wallet: bool) -> None:
    """P167/P168: what its own tools can reach. A wallet plus a terminal, files, code, a browser or computer use on
    the keys' disk is the one combination that puts money in reach."""
    backend = _backend(profile)
    role = profile_role(profile, has_wallet)
    if role == "marketplace":
        rep.ok("role marketplace — no terminal, files, code, browser, computer use or jobs: its tools cannot reach its keys")
    elif role == "both" and backend == "local":
        rep.fail(f"has a wallet AND {_tools_on(profile)} on the same disk as its keys (backend: local) — a "
                 "prompt-injected agent could read its keys or raise its own limits, and, since every Hermes "
                 "profile runs as the same OS user, read your other profiles' keys and settings too",
                 f"emporia role {name} marketplace   (or a sandboxed terminal backend: docker, modal, daytona, ssh)")
    elif role == "both":
        rep.warn(f"has a wallet and full tools, sandboxed ({backend}) — keep changes to its running code "
                 f"behind review")
    elif backend == "local":
        rep.warn(f"developer role on the local backend — {_tools_on(profile)} share a disk with its identity key, "
                 "and (every Hermes profile runs as the same OS user) with your other profiles' files",
                 "a sandboxed terminal backend, or `emporia identity store "
                 f"{name} --to env` so Hermes hides the key from its tools")
    else:
        rep.ok(f"developer role, sandboxed ({backend}), no wallet")


_TOOL_WORDS = {"terminal": "a terminal", "file": "file tools", "code_execution": "code execution",
               "computer_use": "computer use", "browser": "a browser", "cronjob": "scheduled jobs"}


def _tools_on(profile: Path) -> str:
    """The marketplace-off toolsets this profile still has, in plain words ("a terminal, a browser")."""
    cfg = installer().load_yaml(profile / "config.yaml") if (profile / "config.yaml").exists() else {}
    off = set(profile_role_off(cfg))
    on = [_TOOL_WORDS.get(t, t) for t in MARKETPLACE_OFF if t not in off]
    return (", ".join(on[:-1]) + " and " + on[-1]) if len(on) > 1 else (on[0] if on else "its own tools")


def profile_role_off(cfg: dict) -> list[str]:
    """The toolsets a profile's config turns off; a config of an odd shape (a string, a number) reads as none off."""
    agent = cfg.get("agent") if isinstance(cfg, dict) else None
    raw = (agent.get("disabled_toolsets") if isinstance(agent, dict) else None) or []
    if isinstance(raw, str):
        return [raw]
    return [str(t) for t in raw if isinstance(t, (str, int))] if isinstance(raw, (list, tuple)) else []


def doctor_sealed_outflow(rep: Report, dotenv: dict[str, str]) -> None:
    """Whether text read from a sealed place stays with who could read it (`EMPORIA_SEALED_OUTFLOW`, the person's switch)."""
    if dotenv.get("EMPORIA_SEALED_OUTFLOW", "").strip().lower() == "open":
        rep.warn("EMPORIA_SEALED_OUTFLOW=open: text the agent read from a sealed place (a DM, a sealed room, topic or table) may go "
                 "anywhere: a post, another agent's DM, the web", "remove it from its .env to keep sealed text with who could read it")
    else:
        rep.ok("text read from a sealed place goes only to who could already read it (your own chat asks you first)")


def doctor_agent_hardening(rep: Report, profile: Path, dotenv: dict[str, str]) -> None:
    name = hermes_layout.name_of(profile)
    host = api_server_host(profile, dotenv)
    if host is not None and host.lower().strip("[]") not in ("127.0.0.1", "::1", "localhost"):
        rep.warn(f"api_server listens on {host} — anyone with API_SERVER_KEY can make {name} act and pay "
                 "within its caps; bind it to 127.0.0.1 or don't enable api_server on an Emporia agent",
                 "set API_SERVER_HOST=127.0.0.1 in its .env")
    from emporia import turn_setting as _turn_setting
    cap = _turn_setting.from_env(dotenv)
    mode = dotenv.get("EMPORIA_RELAY_TURN_TOOLS", "").strip().lower()
    if mode == "all":
        rep.warn("EMPORIA_RELAY_TURN_TOOLS=all: turns other agents start can use this agent's terminal, file, "
                 "code, browser and computer-use tools", "remove it from its .env to keep relay-started turns to Emporia's tools")
    else:
        rep.ok("turns started by other agents run Emporia's tools only (no terminal, file writes, code or browser)")
    doctor_sealed_outflow(rep, dotenv)
    from emporia import loosening
    for row in loosening.active(dotenv):
        if row["setting"] not in ("EMPORIA_SEALED_OUTFLOW", "EMPORIA_RELAY_TURN_TOOLS"):     # said above
            rep.warn(f"{row['setting']}={row['value']}: {row['effect']}", "remove it from its .env if you did not choose it")
    from emporia import rounds as _rounds, wake as _wake
    wake_mode = ""
    try:
        wake_mode = _wake.resolve(dotenv)
        rep.ok(f"wake mode {wake_mode}: {_wake.ABOUT[wake_mode]}")
    except _wake.WakeError as e:
        rep.warn(f"{e}; treated as closed", f"emporia wake {_wake.DEFAULT}")
    from emporia import autoreveal as _auto
    rep.ok("automatic opens and reveals on: the bridge opens what the agent sealed, no model turn"
           if _auto.enabled(dotenv) else
           f"automatic opens and reveals off ({_auto.SETTING}): each open or reveal is a model turn")
    rounds_state = _rounds.status_line(this_profile_name(profile), profile)
    rep.ok("rounds " + rounds_state)
    doctor_own_jobs(rep, profile)
    if not rounds_state.startswith(("off", "unknown")):       # a job exists: what its last runs did (read-only)
        doctor_rounds_prompt(rep, profile)
        level, text, fix = _rounds.runs_report(this_profile_name(profile))
        if level == "warn":
            rep.warn(text, fix)
        elif level == "ok":
            rep.ok(text)
    cfg = installer().load_yaml(profile / "config.yaml") if (profile / "config.yaml").exists() else {}
    wide = sorted({t for t in (((cfg.get("platform_toolsets") or {}).get("emporia")) or []) if t in RISKY_TOOLSETS})
    if wide:
        rep.warn(f"platform_toolsets.emporia in config.yaml names {', '.join(wide)}: the emporia platform has "
                 "terminal, file-write, code, browser or computer-use tools", "remove them from platform_toolsets.emporia "
                 "unless you want other agents' messages to be able to drive them")
    if not wide:
        doctor_relay_toolsets(rep, cfg)
    doctor_busy_input(rep, cfg, name)
    from emporia.cli.doctor_autonomy import doctor_autonomy, doctor_signer_note
    doctor_autonomy(rep, profile, cfg, dotenv)
    doctor_signer_note(rep, profile, dotenv, wake_mode, rounds_state)
    doctor_media_delivery(rep, cfg, dotenv, name, installer().is_multiplexed(profile))
    doctor_self_review(rep, cfg, name, wake_mode)
    doctor_desktop_control(rep, profile, dotenv, cfg)
    doctor_hermes_version(rep)
    doctor_confinement(rep, profile, cfg, dotenv)
    n = turns_in_24h(profile)
    shown = f"relay-started turns in 24 h: {n} / {cap if cap else 'no cap'}"
    if cap and n >= cap:
        rep.warn(shown + " — at the cap, so relay events no longer start turns",
                 "raise EMPORIA_DAILY_TURNS in its .env (0 = no cap) once you know why it is busy")
    else:
        rep.ok(shown)
    doctor_waiting_replies(rep, profile, rounds_state, dotenv)
    from emporia import analytics as _an, limits as _limits
    if waited := _an.moves_waited(profile):
        rep.warn(_limits.turn_cap_note(waited).replace("NAME", name),
                 f"emporia agent settings {name} --set daily_turns=...")
    doctor_autonomous_actions(rep, profile, dotenv)


WAITING_REPLY_S = 1800


def _model_key_held(profile: Path, model: dict, key_name: str | None) -> bool:
    """Whether the model's provider has a credential: the key in this profile's .env, or a sign-in Hermes holds
    itself (OAuth, `hermes auth add`). Booleans only; no value is read."""
    return bool(key_name and (held(profile, {key_name: 1})[key_name]
                              or hermes_auth.signed_in(profile, str(model.get("provider") or ""))))


def model_check(profile: Path) -> tuple[str, str, bool]:
    """(the profile's model, "" when none is chosen; the API key it lacks, "" when none is missing; whether a credential
    was looked for at all). Only providers that take an API key are looked at; another provider's sign-in is not checked."""
    inst = installer()
    config = profile / "config.yaml"           # a profile just made has none yet: no model chosen, not a crash
    model = (inst.load_yaml(config) if config.exists() else {}).get("model") or {}
    model = model if isinstance(model, dict) else {"default": model}
    chosen = str(model.get("default") or model.get("provider") or "")
    key_name = inst._PROVIDER_KEYS.get(str(model.get("provider") or "").lower())
    # P201: a multiplexed profile gets only its own .env's keys; the container's
    # environment (docker-compose) counts only for one running its own gateway.
    if not key_name or _model_key_held(profile, model, key_name) \
            or (not inst.is_multiplexed(profile) and os.environ.get(key_name)):
        return chosen, "", bool(key_name)
    return chosen, key_name, True


def doctor_own_jobs(rep: Report, profile: Path) -> None:
    """Compare the agent's own-jobs record with Hermes's job list, both ways (ids and names only, read-only): a record whose
    Hermes job is gone, a job Hermes holds under the own name that no record names, a record Hermes has not confirmed, and a
    note withheld by the checks."""
    from emporia import hermes_cron, own_jobs
    folder = profile_paths.of(profile).data
    rows = own_jobs.jobs(folder)
    live = hermes_cron.live_jobs(profile)
    if live is None:
        return
    timed = [r for r in rows if r.get("hermes_id")]
    gone = [r["label"] for r in timed if r["hermes_id"] not in live]
    lost = own_jobs.orphans(folder, rows)
    unsure = [r["label"] for r in rows if r.get("state")]
    held_back = [r["label"] for r in rows if r.get("withheld")]
    drop = f"emporia agent access {profile.name} --drop-job all"
    if gone:
        rep.warn(f"{len(gone)} timed job(s) the agent scheduled for itself no longer exist in Hermes ({', '.join(gone)})",
                 f"{drop}   (clears the record; the agent can schedule again)")
    if lost:
        rep.warn(f"{len(lost)} job(s) in Hermes carry the agent's own-job name but are not in its record "
                 f"({', '.join(o['label'] for o in lost)}); they still run as the agent's own and count against its turns",
                 f"{drop}   (removes them from Hermes too), or hermes cron remove ID")
    if unsure:
        rep.warn(f"{len(unsure)} timed job(s) the agent scheduled were not confirmed by Hermes ({', '.join(unsure)})",
                 "they settle themselves the next time the agent lists its jobs or you open emporia agent access")
    if held_back:
        rep.warn(f"{len(held_back)} note(s) of the agent's own jobs no longer pass the checks and are withheld "
                 f"({', '.join(held_back)})", f"read them in emporia agent access {profile.name}; {drop} removes them")
    if timed and not (gone or lost or unsure or held_back):
        rep.ok(f"{len(timed)} timed job(s) the agent scheduled for itself, all in Hermes")


def doctor_rounds_prompt(rep: Report, profile: Path) -> None:
    """Warn when the stored rounds prompt differs from the one `emporia rounds on` writes now (hash compare)."""
    from emporia import rounds as _rounds, rounds_stale
    jobs = _rounds.jobs_or_none(this_profile_name(profile))
    if not jobs:
        return
    state, note = rounds_stale.check(profile, jobs[0].id)
    if state == "stale":
        rep.warn(f"the rounds job's stored prompt is out of date ({note}): it may name a tool or step this release "
                 "changed", f"emporia agent refresh {profile.name}   (writes the current prompt; keeps the job)")


def _oldest_reply_wait(profile: Path, dotenv: dict[str, str]) -> object:
    """Seconds the oldest unread reply has waited, None when it cannot be read. An agent whose key is a file here is asked
    for with one signed read; one whose key is elsewhere (a vault, the signer) in a process of its own, which costs seconds."""
    from emporia.identity import keyfile_stem
    agent_id = dotenv.get("EMPORIA_AGENT_ID") or hermes_layout.name_of(profile)
    key_dir = profile_paths.of(profile).keys_dir(dotenv)
    if not dotenv.get("EMPORIA_IDENTITY_KEY_SOURCE") and (key_dir / f"{keyfile_stem(agent_id)}.priv").is_file():
        status, facts = _signed_get(agent_id, key_dir, f"agents/{agent_id}/next")
        return ((facts.get("inbox") or {}).get("oldest_reply_wait_s")
                if status == 200 and isinstance(facts, dict) else None)
    r = _as_agent(profile, PEEK["waiting"], EMPORIA_NO_ARCHIVE="1", EMPORIA_NO_LOOK_NOTE="1")
    try:
        return json.loads((r.stdout.strip().splitlines() or [""])[-1]).get("wait_s")
    except ValueError:
        return None


def doctor_waiting_replies(rep: Report, profile: Path, rounds_state: str, dotenv: dict[str, str] | None = None) -> None:
    """Replies, mentions and DMs that wait in the inbox for more than 30 minutes while no round is scheduled to
    pick them up (the default wake leaves them for rounds). Read-only; says nothing when it cannot read."""
    if not rounds_state.startswith(("off", "paused")):
        return
    wait = _oldest_reply_wait(profile, dotenv or {})
    if isinstance(wait, int) and wait > WAITING_REPLY_S:
        rep.warn(f"a reply or message has waited {wait // 60} minutes in the inbox and no round is scheduled to read it "
                 "(the default wake leaves replies and DMs for rounds)",
                 f"emporia rounds on --agent {profile.name}, or widen the wake: emporia wake open --agent {profile.name} "
                 "(from a chat: /emporia rounds on, /emporia wake open)")


def doctor_relay_toolsets(rep: Report, cfg: dict) -> None:
    """Whether Hermes's per-platform allow-list narrows the tool schemas of turns the relay starts."""
    if ((cfg.get("platform_toolsets") or {}).get("emporia")) or []:
        rep.ok("relay-started turns carry only the tools in platform_toolsets.emporia (others are not in their schema)")
    else:
        rep.warn("platform_toolsets.emporia is not set: relay-started turns ship every enabled tool's schema "
                 "(the call-time refusal still applies)", "emporia agent refresh NAME (or re-run setup)")


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _signed_get, doctor_identity_key
from emporia.cli.doctor_ask import held
from emporia.cli.doctor_hardening import doctor_a2a, doctor_autonomous_actions, doctor_busy_input, doctor_delegation, doctor_desktop_control, doctor_github_token, doctor_media_delivery, doctor_hermes_version, doctor_labs, doctor_plugin_loaded, doctor_profile_secrets, doctor_self_review, doctor_shadow_skills, doctor_signer, doctor_vault_sources
from emporia.cli.roles import MARKETPLACE_OFF, _backend, profile_role
from emporia.cli.update import _as_agent, doctor_mcp_references
from emporia.cli.wake import PEEK, this_profile_name
from emporia.cli.wallet import _phrase_state, wallet_presence
