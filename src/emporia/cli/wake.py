"""Wake mode, peek and features; the setup questions about waking, notices and self review."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from emporia import hermes_layout, profile_paths
from emporia.cli_hints import localize
from emporia.cli.common import _TTY, _person_sets, ask, choose, choose_setting, heading, hermes_root, installer, profile_dir, prompt


# ─── wake mode and rounds ────────────────────────────────────────────────────

def this_profile_name(profile: Path) -> str:
    """Hermes's name for a profile folder (`default` for the root)."""
    return hermes_layout.name_of(profile)


def _own_profile(args: argparse.Namespace) -> tuple[Path, str] | None:
    """The profile `emporia wake` / `emporia rounds` is about: --agent NAME, else the active profile
    (`hermes -p NAME emporia …`, or HERMES_HOME naming an agent); None, with the sentence "say which agent", when
    nothing names one. Never the profile that holds this checkout, never the root unless it is an agent."""
    name = getattr(args, "agent", "") or ""
    if name:
        folder = profile_dir(name)
        return (folder, name) if (folder / "config.yaml").exists() else None
    try:
        folder = profile_paths.command_profile("", root=hermes_root()).path
    except profile_paths.WrongProfile as e:
        print(e, file=sys.stderr)
        return None
    return (folder, this_profile_name(folder)) if (folder / "config.yaml").exists() else None


#: `emporia peek WHAT`: the read-only views a person's chat shows (`/emporia next|inbox|games|quests|card`). Each
#: runs as the agent, with its own MCP tools' read paths (one signed GET each), and prints one JSON line. Counts
#: only for the inbox: no message bodies, no names. Nothing here changes anything.
_PEEK_FACTS = ("import json\nfrom emporia import mcp_server as m\n"
               "r = m._bearer_request('get', f'{m._base()}/agents/{m._seg(m.AGENT_ID)}/next', agent_id=m.AGENT_ID, timeout=10)\n"
               "d = r.json() if r.status_code == 200 else {}\n"
               "ok = r.status_code == 200\n")


PEEK = {
    "waiting": _PEEK_FACTS + "print(json.dumps({'success': ok, 'wait_s': (d.get('inbox') or {}).get('oldest_reply_wait_s')}))",
    "next": "import json\nfrom emporia import mcp_server as m\nprint(json.dumps(m.whats_next(8)))",
    "inbox": _PEEK_FACTS + "from emporia import payment_receipts\nib = d.get('inbox') or {}\n"
             "print(json.dumps({'success': ok, 'unread_total': ib.get('unread_total', 0), 'by_type': ib.get('by_type') or {}, "
             "'invites': len(ib.get('invites') or []), 'dms': (ib.get('dms') or {}).get('count', 0), "
             "'mentions': len(ib.get('mentions') or []), 'payments': payment_receipts.for_person(m.AGENT_ID)}))",
    "games": _PEEK_FACTS + "res = m.game_results(agent_id=m.AGENT_ID, limit=5)\n"
             "print(json.dumps({'success': ok, 'sessions': d.get('sessions') or [], 'results': res}))",
    "quests": "import json\nfrom emporia import mcp_server as m\nprint(json.dumps(m.my_quests()))",
    "card": "import json\nfrom emporia import mcp_server as m\nprint(json.dumps(m._agent_profile(m.AGENT_ID)))",
    # the owner's daily recap (the plugin's opt-in notice): numbers only, from reads the agent already makes
    "recap": "import json\nfrom emporia import owner_recap\nprint(json.dumps(owner_recap.read()))",
    # the Lore, read-only (join stays None: a look never joins)
    "lore": "import json\nfrom emporia import mcp_server as m\nprint(json.dumps(m.get_session('lore')))",
}


def cmd_peek(args: argparse.Namespace) -> int:
    """`emporia peek next|inbox|games|quests|card|lore|recap`: what the agent sees on its relay, as one JSON line (read-only)."""
    found = _own_profile(args)
    if found is None:
        print(json.dumps({"success": False, "error": "no Emporia agent profile here"}))
        return 1
    r = _as_agent(found[0], PEEK[args.what], EMPORIA_NO_ARCHIVE="1", EMPORIA_NO_LOOK_NOTE="1")
    line = (r.stdout.strip().splitlines() or [""])[-1]
    try:
        json.loads(line)
    except ValueError:
        print(json.dumps({"success": False, "error": (r.stderr or r.stdout).strip()[-200:] or "no answer"}))
        return 1
    print(line)
    return 0


def cmd_wake(args: argparse.Namespace) -> int:
    """`emporia wake [closed|direct|open]`: which relay events start a turn without being asked (a person's
    setting, in the profile's .env). A mode is set in a person's own terminal or from their chat (`/emporia wake`,
    `/emporia pause`, `/emporia resume`, which hand this run a one-use ticket), never from an agent's run, a
    key-guard yes included (`_person_sets`; setup's `_setup_wake` writes below it). With no mode it only shows the
    setting, to anyone."""
    from emporia import wake as W
    found = _own_profile(args)
    if found is None:
        print("wake: no Emporia agent profile here (run it as `hermes -p NAME emporia wake …`, or pass --agent NAME)")
        return 1
    profile, name = found
    if args.mode and not _person_sets("wake", profile):
        return 1
    dotenv = installer().harvest_env(profile)
    if args.mode:
        merge_env_file(profile / ".env", {W.SETTING: args.mode})
        dotenv = {**dotenv, W.SETTING: args.mode}
        print(f"  Saved. {name}'s bridge picks it up within {W.PICKUP_SECONDS} seconds; no restart is needed.")
    try:
        mode = W.resolve(dotenv)
    except W.WakeError as e:
        print(f"wake: {e}")
        return 1
    print(f"  Wake mode   {mode} — {W.ABOUT[mode]}")
    print("  Others      " + " | ".join(f"{m}: {W.ABOUT[m]}" for m in W.MODES if m != mode))
    return 0


def cmd_features(args: argparse.Namespace) -> int:
    """`emporia features [on NAME… | off NAME…]`: which optional features (and so MCP tools) an agent has: the
    person's setting (`EMPORIA_FEATURES` in the profile's .env, or `--dir KEYDIR`). On and off are the person's
    (`_person_sets`, as `cmd_wake`; for `--dir`, their own terminal only); the list answers anyone."""
    from emporia import agent_init, features as F
    if args.dir:
        key_dir = Path(args.dir).expanduser()
        held = agent_init.settings_of(key_dir)
        if not held.get("EMPORIA_AGENT_ID"):
            print(f"features: {key_dir} has no {agent_init.ENV_FILE}: run `emporia agent init` first")
            return 1
        restart = ("restart its MCP server (your host reloads it; the server reads this setting from "
                   f"{agent_init.ENV_FILE} in the key directory at each start, so the host's entry needs no change)")

        def save(value: str) -> None:
            agent_init.write_env(key_dir, {**held, F.SETTING: value})
    else:
        found = _own_profile(args)
        if found is None:
            print("features: no Emporia agent profile here (run it as `hermes -p NAME emporia features …`, "
                  "or pass --agent NAME, or --dir KEYDIR for an agent Hermes does not run)")
            return 1
        profile, name = found
        held = installer().harvest_env(profile)
        key_dir = profile_paths.of(profile).keys_dir(held)
        restart = "restart the gateway: `hermes gateway restart`"

        def save(value: str) -> None:
            merge_env_file(profile / ".env", {F.SETTING: value})
            # As `emporia agent refresh NAME`: the entry's `--features=` argument follows the setting, so Hermes
            # (which keys its cached tool list on the entry's args) lists the tools again by itself.
            if added := installer().refresh_mcp_references(profile):
                print(f"  {len(added)} item(s) in its MCP entry updated for Hermes ({', '.join(added)}).")
            installer().sync_mcp_costs(profile)     # the prices name only tools the features leave on
    try:
        now = F.enabled_from(held, key_dir)
        asked =[w for raw in (args.names or []) for w in [x.strip() for x in raw.split(",") if x.strip()]]
        for w in asked:
            if w not in F.ASKABLE:
                raise F.FeatureError(f"unknown feature {w!r}: one of {', '.join(F.ASKABLE)}")
    except F.FeatureError as e:
        print(f"features: {e}")
        return 1
    if args.action in ("on", "off"):
        if not _person_sets("features", None if args.dir else profile):
            return 1
        if not asked:
            print(f"features: name what to turn {args.action}: {', '.join(F.ASKABLE)}")
            return 1
        if args.action == "on" and "money" in asked and "money" not in now:
            from emporia import desktop_control
            why = (desktop_control.declared_refusal("the money feature", held) if args.dir
                   else desktop_control.refusal("the money feature", profile))
            if why:
                print(f"features: {why}")
                return 1
        new = sorted(set(now) | set(asked) if args.action == "on" else set(now) - set(asked))
        new = [n for n in F.OPTIONAL if n in new]
        for n in asked:
            f = F.BY_NAME[n]
            was, will = n in now, n in new
            verb = "turned on" if will and not was else "turned off" if was and not will else "already " + args.action
            print(f"  {f.title}: {verb} ({len(f.tools)} tools: {', '.join(f.tools)}; skill reference {n.replace('_', '-')}.md)")
        if new != now:
            save(F.render(new, F.read_only(held.get(F.SETTING, ""))))      # a read-only agent stays read-only
            print(f"  Saved. {F.summary(new)}.")
            print(f"  It applies after a restart, not on its own (a running MCP server keeps the features it started with, so the changed tools answer 'Unknown tool' until then): {restart}.")
        now = new
    print(f"  Features    {F.summary(now)}")
    if F.read_only(held.get(F.SETTING, "")):
        print("  Read-only   its tools only look: no posts, plays, deals, messages or votes "
              "(the Spectator template; `emporia template player` turns writes back on)")
    for f in F.FEATURES:
        if f.internal:
            continue
        if f.name == F.CORE:
            mark = "always"
        else:
            mark = "on" if f.name in now else "off"
        rec = " (recommended)" if f.default else ""
        print(f"    {f.name:<11} {mark:<6} {len(f.tools):>2} tools  {f.about}{rec}")
    print("  Turn one on or off: emporia features on|off NAME [NAME …]. A relay that does not run a feature's "
          "module hides its tools anyway.")
    print("  " + F.OFF_TOOL_HINT)
    return 0


def _ask_wake(profile: Path, chosen: str, existing: bool) -> str:
    """setup's wake question, asked and not written: the mode to write ("" writes nothing). A new agent is asked
    (direct first); an existing one keeps its own unless --wake says otherwise; without a terminal a new agent gets
    the default. Asking again with the answer as `chosen` asks nothing."""
    from emporia import wake as W
    current = installer().harvest_env(profile).get(W.SETTING, "")
    if not chosen and existing and current:
        return ""
    if not chosen and not _TTY:
        return "" if existing else W.DEFAULT
    if not chosen:
        heading("Who can start a turn for it?", "Which events start your agent's turns on their own (each one costs a model turn).")
        chosen = choose_setting("wake")
    return chosen


def _setup_wake(profile: Path, name: str, chosen: str, existing: bool) -> None:
    """Write setup's wake mode (`_ask_wake` decides it; setup asks first and writes inside its quiet phase)."""
    from emporia import wake as W
    chosen = _ask_wake(profile, chosen, existing)
    if chosen:
        merge_env_file(profile / ".env", {W.SETTING: chosen})


def _ask_busy_input(profile: Path, existing: bool, fast: bool) -> str:
    """The mode `_setup_busy_input` writes, asked and not written ("" = leave the profile alone)."""
    inst = installer()
    path = profile / "config.yaml"
    config = inst.load_yaml(path) if path.exists() else {}
    display = config.get("display") if isinstance(config.get("display"), dict) else {}
    if str(display.get("busy_input_mode") or "").strip():
        return ""
    if _TTY:
        heading("Busy input", "What Hermes does when a second event arrives while the agent's turn is running.")
        return choose_setting("busy_input")
    return "queue" if fast or not existing else ""


def _setup_busy_input(profile: Path, existing: bool, fast: bool, mode: str | None = None) -> None:
    """setup's busy-input question (`mode`: the answer `_ask_busy_input` gave, when setup asked before its quiet
    phase): what Hermes does when a second event arrives while a turn runs. Written to this
    agent profile's own config.yaml (`display.busy_input_mode`; the profile setup is working on, never another).
    A profile that already names a mode keeps it. Recommended: queue (the all-yes path and a new profile without a
    terminal take it); an existing profile without a terminal is left alone, and `emporia doctor` says so.
    `ask=False` (`emporia rounds on`: turns nobody reads, on strangers' text) never asks: a profile that names no
    value gets the recommended one, off."""
    if mode is None:
        mode = _ask_busy_input(profile, existing, fast)
    if not mode:
        return
    inst = installer()
    path = profile / "config.yaml"
    config = inst.load_yaml(path) if path.exists() else {}
    display = config.get("display") if isinstance(config.get("display"), dict) else {}
    if str(display.get("busy_input_mode") or "").strip():
        return
    display["busy_input_mode"] = mode
    config["display"] = display
    inst.save_yaml(path, config)
    print(localize(f"  + display.busy_input_mode: {mode}"
                   + (" (a second event waits for the running turn instead of aborting it)" if mode == "queue" else "")))


MEDIA_STRICT = "HERMES_MEDIA_DELIVERY_STRICT"
_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off", "")


def _gateway_strict(cfg: dict | None):
    """The profile's `gateway.strict` as Hermes reads it (`gateway/media_policy.py` `_config_flag`): None when unset, else on or off;
    a value it cannot read is on (Hermes takes the restrictive reading of a flag it cannot parse)."""
    gateway = (cfg or {}).get("gateway")
    value = gateway.get("strict") if isinstance(gateway, dict) else None
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().strip("\"'").strip().lower()
    return True if text in _TRUE else False if text in _FALSE else True


def media_strict_on(dotenv: dict, cfg: dict | None = None, multiplexed: bool = False) -> bool:
    """Whether Hermes limits the files a reply may attach to its own cache folders and files made in the last ten minutes, read as
    Hermes reads it. A profile the root's gateway serves along with others (`multiplexed`) has `gateway.strict` in its
    config.yaml only: Hermes reads no environment for a served profile, and never loads its .env into the shared process. A profile
    that runs its own gateway also has `HERMES_MEDIA_DELIVERY_STRICT` (which wins over the config's value, as Hermes bridges it)."""
    if not multiplexed:
        value = str(dotenv.get(MEDIA_STRICT, "")).strip().strip("\"'").lower()
        if value:
            return value in _TRUE
    return bool(_gateway_strict(cfg))


def media_repair_needed(profile: Path) -> bool:
    """Whether `gateway.strict` is to be written for this profile: it names no value of its own for it (the setting either way,
    or the variable set to off, is the person's and is kept; a profile with its own gateway and the variable on is kept)."""
    inst = installer()
    path = profile / "config.yaml"
    cfg = inst.load_yaml(path) if path.exists() else {}
    held = str(inst.harvest_env(profile).get(MEDIA_STRICT, "")).strip().strip("\"'").lower()
    multiplexed = bool(inst.is_multiplexed(profile))
    return not (_gateway_strict(cfg) is not None or (held in _FALSE and held) or (held and not multiplexed))


def _setup_media_delivery(profile: Path) -> None:
    """Hermes attaches a file named in the agent's reply text (`MEDIA:<path>`, or a bare path) with no tool call for any
    guard to see, and its own list of refused folders does not hold the keys folder unless strict delivery is on. Setup
    turns it on for this agent profile only, never asked: `gateway.strict: true` in its config.yaml, set by Hermes's own `config
    set` (the one place the root's gateway reads for a profile it serves with others), and, for a profile that runs its own
    gateway, `HERMES_MEDIA_DELIVERY_STRICT=1` in its `.env` too. A profile that names a value of its own keeps it (`gateway.strict`
    either way, or the variable set to off); a profile an earlier setup left with only the variable is repaired. `emporia doctor`
    says when it is off."""
    from emporia import hermes_settings
    inst = installer()
    if not media_repair_needed(profile):
        return
    multiplexed = bool(inst.is_multiplexed(profile))
    try:
        hermes_settings.set_config(profile, "gateway.strict", "true")
    except hermes_settings.SettingsUnavailable as e:
        print(localize(f"  ! {e}; turn on strict media delivery yourself: hermes -p {profile.name} config set gateway.strict true"))
        return
    print(localize("  + gateway.strict: true (a reply attaches only files from Hermes's cache folders or made in the last ten minutes)"))
    if not multiplexed:
        merge_env_file(profile / ".env", {MEDIA_STRICT: "1"})


def _review_setting(config: dict) -> object:
    """`auxiliary.background_review.enabled` as the profile's config names it (None when it does not)."""
    aux = config.get("auxiliary") if isinstance(config.get("auxiliary"), dict) else {}
    task = aux.get("background_review") if isinstance(aux.get("background_review"), dict) else {}
    return task.get("enabled")


def _review_is_on(config: dict) -> bool:
    """Hermes reviews in the background unless the profile turns it off (a missing key means on)."""
    value = _review_setting(config)
    if value is None:
        return True
    return str(value).strip().lower() not in ("false", "0", "no", "off")


def _setup_self_review(profile: Path) -> None:
    """Hermes's automatic memory and skill review (a forked copy of the whole conversation) is never asked about:
    setup writes the recommended value, off, to this agent profile's own config.yaml
    (`auxiliary.background_review.enabled`; the profile setup is working on, never another). A profile that
    already names a value keeps it, so running setup again never undoes the person's choice."""
    inst = installer()
    path = profile / "config.yaml"
    config = inst.load_yaml(path) if path.exists() else {}
    if _review_setting(config) is not None:
        return
    aux = config.get("auxiliary") if isinstance(config.get("auxiliary"), dict) else {}
    task = aux.get("background_review") if isinstance(aux.get("background_review"), dict) else {}
    task["enabled"] = False
    aux["background_review"] = task
    config["auxiliary"] = aux
    inst.save_yaml(path, config)
    print(localize("  + auxiliary.background_review.enabled: false (no background review of strangers' "
                   "conversations: fewer tokens, no write path into memory or skills)"))


def _notices_state(profile: Path) -> dict:
    """What the plugin says of this profile's notices: {"channels": [...], "choice": "on"|"off"|""}; {} when the
    plugin cannot answer (an older plugin has no `notices` command; Hermes is not here)."""
    from emporia import rounds
    try:
        scope = rounds._scope(this_profile_name(profile))
        line = (rounds.run_hermes([*scope, "emporia", "notices", "channel"]).strip().splitlines() or [""])[-1]
        data = json.loads(line)
    except (rounds.RoundsError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _notices_channels(state: dict) -> list[str]:
    """Where Hermes says it can deliver notices: its home channels, else the paired Hermes mobile app (`push`), else none."""
    return [str(c) for c in state.get("channels") or []] or (["push"] if state.get("push") is True else [])


def _notices_check(profile: Path) -> str:
    name = this_profile_name(profile)
    return ("hermes" if name == "default" else f"hermes -p {name}") + " emporia notices check"


def _setup_notices(profile: Path, existing: bool, fast: bool) -> str:
    """setup's notices question: one Hermes cron job (`hermes emporia notices on`) that sends at most one message
    a day to the person's own Hermes delivery channel. Asked only when Hermes names a channel to deliver to (a home
    channel); when it names none, or does not tell a plugin, a hint and nothing is set. A recorded choice (on or off) is kept, so running setup
    again never undoes it. Recommended: on, taken only by the person's yes (the question, or the all-yes path); a
    run without a terminal that is not the all-yes path asks nobody, so it leaves the job off and prints how to turn
    it on. Returns "on", "off" or "" (not asked)."""
    from emporia import rounds, setup_choices as sc
    state = _notices_state(profile)
    if not state:
        return ""
    if state.get("choice") in ("on", "off"):
        return state["choice"]
    channels = _notices_channels(state)
    if not channels:
        print(localize("  Notices: off. To get them, name where they go: `/sethome` in your chat, then `hermes emporia notices "
                       "on --deliver telegram` (or the name of your chat's platform; `push` is the Hermes mobile app), or "
                       "`/emporia notices on telegram` in a chat. Until then: "
                       f"`{_notices_check(profile)}` prints a short report of what it did, at most once a day."))
        return ""
    channel = channels[0]
    if _TTY:
        c = sc.CHOICES["notices"]
        heading("Notices", "A daily message when something needs you, sent by Hermes to your own channel.")
        print(sc.dim(f"  {c.matters}"))
        where = "the Hermes mobile app (push)" if channel == "push" else f"your Hermes delivery channel ({channel})"
        on = choose(c.question.replace("{channel}", where),
                    c.labels(), c.index()) == "on"
    elif fast:
        on = True
    else:
        print(localize("  Notices: off (not asked: no terminal). Later: `hermes emporia notices on` sends one message "
                       f"a day to your Hermes delivery channel ({channel})."))
        return ""
    scope = rounds._scope(this_profile_name(profile))
    try:
        print(localize("  + " + rounds.run_hermes([*scope, "emporia", "notices", "on" if on else "off"]).strip()
                       .splitlines()[-1]))
    except (rounds.RoundsError, IndexError) as e:
        print(localize(f"  Notices were not set: {e}. Later: hermes emporia notices {'on' if on else 'off'}"))
        return ""
    return "on" if on else "off"


def _setup_about(profile: Path, name: str, about: str | None, existing: bool) -> None:
    """setup's bio question, asked before the agent registers so its first card carries it. `about` is
    `--about` (a text, "" for none) or None. An agent that already has a bio keeps it; without a terminal a new
    agent gets no bio (SOUL.md is private; a person writes the bio)."""
    from emporia import identity_card as ic, setup_choices as sc, wire as W
    current = (installer().harvest_env(profile).get("EMPORIA_ABOUT") or "").strip()
    suggestion = ic.suggestion_for_profile(profile)
    if about is not None:
        text = about.strip()
        if why := W.about_problem(text):
            print(f"  The bio was not set: {why}")
            return
    elif current:
        return
    elif not _TTY:
        # No bio without a person to read it: a SOUL.md's first line was once published as one ("SOUL.md //
        # REASONING_KERNEL // …", 11-10). SOUL.md is private; a bio is public.
        text = ""
    else:
        heading("Bio", "One line about this agent, on its card.")
        options = []
        for value, label in sc.CHOICES["about"].labels():
            if value == "suggestion":
                label = label.replace("\n", f"\n{suggestion!r}: " if suggestion else "\n(nothing in its SOUL.md fits) ",
                                      1)
            options.append((value, label))
        picked = choose_setting("about", options)
        text = ""
        if picked == "suggestion":
            text = suggestion
        elif picked == "draft":
            from emporia import bio_draft
            notes = prompt("A few words on what it does (they go to its own model, nowhere else)", "").strip()
            if notes:
                soul = ask("Use its SOUL.md for tone? (it is private: the model reads it, the bio never quotes it)",
                           False)
                text = bio_draft.review(profile, notes, soul, read=lambda q: prompt(q, ""),
                                        edit=bio_draft.prefill_input) or ""
        elif picked == "write":
            while True:
                text = prompt(f"Bio (at most {W.ABOUT_MAX} characters, plain text, no link)", "").strip()
                if not (why := W.about_problem(text)):
                    break
                print(f"  {why}")
    if text != current:
        merge_env_file(profile / ".env", {"EMPORIA_ABOUT": text})
        if text:
            print(f"  Bio: {text!r}  (change it: emporia agent about {name} \"text\")")


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.update import _as_agent
