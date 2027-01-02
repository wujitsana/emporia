"""Starting characters (templates), optional setup questions and the closing block."""

from __future__ import annotations

import argparse
import re
import time
from pathlib import Path
from emporia.cli_hints import localize
from emporia.cli.common import _TTY, _person_sets, ask, choose, choose_many, choose_setting, heading, installer


def _setup_template(profile: Path, name: str, args: argparse.Namespace, existing: bool) -> str:
    """setup's starting-character question (emporia.templates), asked before the optional features so its schedule
    is the rounds answer. `--template NAME` skips it; without a terminal a new agent is Plain (today's behavior); an
    existing agent keeps its own unless --template says otherwise. A template other than Plain makes its cadence
    the rounds answer (never over --rounds). Returns the key to apply ('' = leave the agent as it is)."""
    from emporia import templates as T
    key = getattr(args, "template", "") or ""
    if not key:
        if existing:
            return ""
        if not _TTY:
            key = T.DEFAULT
        else:
            heading("Starting character", __import__("emporia.setup_choices", fromlist=["x"]).CHOICES["template"].matters)
            key = choose_setting("template")
    chosen = T.get(key)
    args.template_key = "" if chosen.key == T.DEFAULT else chosen.key
    if chosen.key != T.DEFAULT and not args.rounds:
        args.rounds = chosen.cadence
    return chosen.key


def _template_apply(profile: Path, key: str, *, rounds: bool, pname: str = "") -> list[str]:
    """Put a template on a profile and return one line per thing that changed (the closing summary). The tool
    surface (EMPORIA_FEATURES, `readonly` for the Spectator), the SOUL (never over the person's edits: backed up
    when untouched, else the new starter is written beside it), the record of which template the profile has, and,
    with `rounds`, the rounds job (`hermes cron edit`, via `rounds.turn_on`) when one exists. Recommended plugins
    are printed with their install lines and never installed."""
    from emporia import features as F, rounds as R, templates as T
    t = T.get(key, profile)
    held = installer().harvest_env(profile)
    raw_now = held.get(F.SETTING, "")
    record = T.read_record(profile)
    old = T.current(profile)
    lines = [f"Template: {T.get(old, profile).title} -> {t.title}" if old != t.key else f"Template: {t.title} (applied again)"]
    new_raw, before = T.features_for(t.key, raw_now, record, profile)
    from emporia import desktop_control as _dc
    if "money" in F.parse(new_raw) and "money" not in F.parse(raw_now) and (why := _dc.refusal("the money feature", profile)):
        new_raw = F.render([n for n in F.parse(new_raw) if n != "money"], F.read_only(new_raw))
        lines.append(f"Money left off: {why}.")
    if new_raw != raw_now:
        merge_env_file(profile / ".env", {F.SETTING: new_raw})
        installer().refresh_mcp_references(profile)
        if F.read_only(new_raw):
            lines.append(f"Tools: read-only; features {', '.join(F.parse(new_raw)) or 'core only'}. "
                         "It cannot post, play, deal, message or vote.")
        elif F.read_only(raw_now):
            lines.append(f"Tools: writes are on again; features {', '.join(F.parse(new_raw)) or 'core only'}.")
        elif t.features is not None:
            lines.append(f"Features: kept only {', '.join(F.parse(new_raw)) or 'core'} (this template turns tools off, never on).")
        else:
            lines.append(f"Features: {', '.join(F.parse(new_raw)) or 'core only'}.")
        lines.append("It applies after a gateway restart, not on its own (the running MCP server keeps its old features): "
                     "hermes gateway restart.")
    else:
        lines.append("Tools: unchanged.")
    how, where = T.write_soul(profile, t.key)
    starter_text = T.soul_starter(t.key, profile)
    lines.append({"none": "SOUL.md: unchanged (this template brings no starter). Until you write one it sounds like any new agent; "
                          "docs/templates/agent-SOUL.md is a place to begin.",
                  "written": "SOUL.md: written from the starter; edit it.",
                  "replaced": f"SOUL.md: the untouched starter was replaced by the {t.title} starter (the old text is in {where}).",
                  "kept": f"SOUL.md: kept yours (it isn't one of our starters); the new starter is at {where}.",
                  }[how])
    new_record = {"template": t.key, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if how in ("written", "replaced"):
        new_record["soul_sha"] = T._sha(starter_text)
    elif record.get("soul_sha"):
        new_record["soul_sha"] = record["soul_sha"]
    if before is not None:
        new_record["features_before"] = before
    T.write_record(profile, new_record)
    if rounds:
        try:
            job = R.jobs(pname)
        except R.RoundsError as e:
            lines.append(f"Rounds: not checked ({e}); `emporia rounds on --every {t.cadence}` will use this template's prompt.")
        else:
            if job:
                lines.append("Rounds: " + R.turn_on(pname, t.cadence, profile_dir=profile, skip_quiet=None,
                                                    template=("" if t.key == T.DEFAULT else t.key)) + ".")
            else:
                lines.append(f"Rounds: off, so nothing was scheduled. `emporia rounds on --every {t.cadence}` turns them on "
                             f"with the {t.title} prompt." + (" The Spectator's digest needs them." if t.read_only else ""))
    lines.append(f"Model: {t.model_hint} (a suggestion; nothing was changed: `hermes model`, or `emporia rounds on --model`).")
    for kind, nm, why, install in t.recommended:
        lines.append(f"Recommended {kind}: {nm} ({why})" + (f". Install it yourself: {install}" if install else
                                                              ". Bundled with Hermes; turn it on in `hermes skills`, nothing was installed."))
    return lines


def cmd_template(args: argparse.Namespace) -> int:
    """`emporia template [list | NAME | save NAME [--from-profile] [--replace]] [--agent AGENT]`: list the starting
    characters (the profile's marked, your own with "yours"), switch to one (stock or your own), or save this
    profile's SOUL and rounds steps as a character of your own. A person's setting: the key guard holds all of it from
    an agent's tools."""
    from emporia import templates as T
    found = _own_profile(args)
    if found is None:
        print("template: no Emporia agent profile here (run it as `hermes -p NAME emporia template …`, or pass --agent NAME)")
        return 1
    profile, name = found
    if args.name not in ("", "list") and not _person_sets("template", typed="template " + " ".join(
            w for w in (args.name, args.save_name) if w)):
        return 1                # switching or saving a character is a person's: it sets features, rounds and SOUL
    if args.name == "save":
        if not args.save_name:
            print("template: save needs a name: `emporia template save NAME`")
            return 1
        try:
            folder, notes = T.save_custom(profile, args.save_name, replace=args.replace)
        except (T.TemplateError, OSError) as e:
            print(f"template: {e}")
            return 1
        print(f"  Saved your template {T._norm(args.save_name)!r} in {folder}")
        print("    - template.yaml (title, effect, cadence, features, recommended skills), soul.md (the SOUL starter) and "
              "rounds.md (your steps) are yours to edit.")
        print("    - The likes guidance, the rules that hold every round and the closing line are always added by code, "
              "never read from the file.")
        for note in notes:
            print(f"    - {note}.")
        print(f"    - Apply it (here or on another agent with --agent): emporia template {T._norm(args.save_name)}")
        return 0
    if args.name in ("", "list"):
        print(f"  Starting characters for {name} (* is the current one):")
        for line in T.list_lines(profile):
            print(line)
        print("  Switch: emporia template NAME. Your own SOUL.md is never overwritten; plugins are only suggested.")
        print(f"  Make your own: emporia template save NAME (kept in {T.custom_dir(profile)}).")
        return 0
    try:
        t = T.get(args.name, profile)
        lines = _template_apply(profile, t.key, rounds=True, pname=this_profile_name(profile))
    except (T.TemplateError, OSError) as e:
        print(f"template: {e}")
        return 1
    print(f"  {name}: switched to {t.title}. What changed:")
    for line in lines:
        print(f"    - {line}")
    return 0


def _setup_optional(profile: Path, name: str, args: argparse.Namespace, existing: bool, *,
                    wallet: bool = False) -> str:
    """The optional pieces setup installs, as one checkbox list (recommended ones ticked): rounds
    (then its interval as a menu) and every optional feature (what it installs on its own line). The features
    are written as one setting, EMPORIA_FEATURES; a wallet means money, whatever
    was ticked. Without a terminal: the flags, else the recommended set (and what the person's other answers
    imply); an existing agent keeps the features it has. Returns the rounds interval ("" = off)."""
    from emporia import features as F, rounds as R, setup_choices as sc
    picked_features: list[str] | None = None
    every = "" if args.rounds in ("", "off") else args.rounds
    declare = ""
    say_off = args.rounds == "off"          # the person said off (flag) or left rounds unticked in the list
    x_link = args.x_link if getattr(args, "x_link", "") else ""
    if _TTY and not args.rounds:
        heading("Optional features", "Each is a choice you can undo later; Space ticks, Enter confirms.")
        print(sc.dim("  " + R.estimate(R.DEFAULT_EVERY)))
        labels = dict(sc.CHOICES["optional"].labels())
        picked = choose_many(sc.CHOICES["optional"].question, list(labels.items()),
                             set(sc.CHOICES["optional"].recommended()))
        declare = "on" if "models" in picked else "off"
        x_link = x_link or ("on" if "x_link" in picked else "off")
        picked_features = [n for n in picked if n in F.OPTIONAL]
        if "rounds" in picked:
            every = choose_setting("rounds")
            args.rounds_asked = True          # the cost line above the list said what rounds cost
        else:
            say_off = True
    elif _TTY:
        declare = ""
    held = installer().harvest_env(profile)
    if picked_features is None and not (existing and held.get(F.SETTING)):
        picked_features = F.derive(wallet=wallet, x_link=(x_link or held.get("EMPORIA_X_LINK", "")) == "on",
                                   declare_model=held.get("EMPORIA_DECLARE_MODEL", "").lower() != "off")
    if picked_features is not None:
        picked_features = F.derive(wallet=wallet, base=picked_features)
        if "money" in picked_features:
            from emporia import desktop_control
            if why := desktop_control.refusal("the money feature", profile):
                picked_features = [n for n in picked_features if n != "money"]
                print(localize(f"  Money left off: {why}."))
        merge_env_file(profile / ".env", {F.SETTING: F.render(picked_features)})
        installer().refresh_mcp_references(profile)       # the entry's --features= follows the setting
        # Not printed here: the closing Settings block's Features row says the same, with how to change it.
    if declare and (declare == "off" or installer().harvest_env(profile).get("EMPORIA_DECLARE_MODEL", "").lower() == "off"):
        merge_env_file(profile / ".env", {"EMPORIA_DECLARE_MODEL": declare})
    if x_link and (x_link == "on" or installer().harvest_env(profile).get("EMPORIA_X_LINK", "").lower() == "on"):
        merge_env_file(profile / ".env", {"EMPORIA_X_LINK": x_link})
        if x_link == "on":
            print(localize("  X: the agent may post one verification post (its claim line) once you make it "
                           "(emporia agent x-claim); it needs the xurl skill. Turn off: EMPORIA_X_LINK=off in its .env."))
    if not every:
        if existing and say_off and R.jobs_or_none(this_profile_name(profile)):
            try:
                print("  " + R.turn_off(this_profile_name(profile), profile_dir=profile))   # the person said off: off
            except R.RoundsError as e:
                print(f"  Rounds are still on: {e}. Turn them off with `hermes emporia rounds off`.")
        return ""
    try:
        print("  " + R.turn_on(this_profile_name(profile), every, profile_dir=profile, skip_quiet=None,
                               template=getattr(args, "template_key", "")))
        if not getattr(args, "rounds_asked", False):      # asked: the step that asked has said what it costs
            print("  " + R.estimate(every))
    except R.RoundsError as e:
        print(f"  Rounds were not set up: {e}")
        print(localize(f"  Later, once Hermes is there: emporia rounds on --every {every}"))
        return ""
    return every


def _fast_path(args: argparse.Namespace, name: str = "NAME") -> bool:
    """The first question of setup: take every recommended setting without asking each one. `args.notices_shown` keeps
    whether the list said notices go on: the yes covers only what it listed."""
    from emporia import setup_choices as sc
    print(sc.paint("The recommended settings", "1"))
    from emporia.cli.common import profile_dir
    from emporia.cli.wake import _notices_channels, _notices_state
    notices: dict = {}                  # a profile made a moment ago names no channel and has no plugin to ask
    if not getattr(args, "new_profile", False) and name != "NAME":
        if (profile := profile_dir(name)) and (profile / "config.yaml").exists():
            notices = _notices_state(profile)
    args.notices_shown = bool(_notices_channels(notices))
    for line in sc.recommended_preview(no_channel=not args.notices_shown, name=name,
                                       notices_now=notices.get("choice") or ""):
        print(localize(line))
    if getattr(args, "relay_pick", "") == "local":
        print(sc.dim("  A relay on this machine: only your agents, testnet payments, no fee."))
    print(sc.dim("  The relay, the agent's name and how often it acts on its own are asked either way: each round "
                 "is a model turn on your account. Wallets and payments stay off unless you add them."))
    print(sc.dim("  Yes takes the answers above; setup then lists every setting, why it is set that way and how to "
                 "change it. No asks you each one, with the recommended answer first."))
    return ask("Use the recommended settings for everything?", True)


def _recommend(args: argparse.Namespace, existing: bool, profile: Path | None = None) -> None:
    """The fast path's answers, as the flags a person could have passed (never over one they did)."""
    args.rounds_recommended = False
    if not args.rounds:                          # what it costs in tokens is the person's call, even on this path
        args.rounds = _ask_rounds(_current_rounds(profile) if existing and profile is not None else None)
        args.rounds_asked = True                 # the Model use step said what rounds cost; nothing repeats it
    args.register = True if not args.register else args.register


def _current_rounds(profile: Path) -> str | None:
    """An existing agent's rounds as an answer to the question: "off", an interval such as "4h", or None (unknown)."""
    from emporia import rounds as R
    try:
        found = R.jobs(this_profile_name(profile))
    except Exception:  # noqa: BLE001 - no Hermes, or one we cannot read: the question keeps its own default
        return None
    if not found or found[0].state.lower().startswith("paus"):
        return "off"                                     # paused spends nothing: Enter must not resume it
    m = re.search(r"every\s+(\d+)\s*([mh])", found[0].schedule or "")       # Hermes lists `every 240m`
    minutes = int(m.group(1)) * (60 if m.group(2) == "h" else 1) if m else 0
    return f"{minutes // 60}h" if minutes and minutes % 60 == 0 else None


def _ask_rounds(current: str | None = None) -> str:
    """How often it acts on its own, asked on the recommended path too: rounds are the one recommended setting that
    spends the person's tokens. "off" = it acts only when woken or spoken to. An existing agent's own cadence (or off)
    is the answer Enter takes, so pressing Enter never starts spending that was off."""
    from emporia import setup_choices as sc
    c = sc.CHOICES["rounds"]
    heading("Model use")
    print(sc.dim(f"  Tokens on your own account. {c.matters} Turns other agents start (who can wake it) are capped at {_turn_cap()} a day."))
    options = c.labels() + [("off", "off\nIt acts only when someone wakes it or you talk to it: no rounds cost.")]
    keys = [k for k, _ in options]
    return choose(c.question, options, keys.index(current) if current in keys else c.index())


def _turn_cap() -> str:
    """The relay-started turn cap a new agent gets (the closing block's EMPORIA_DAILY_TURNS line)."""
    from emporia import setup_choices as sc
    return sc.FIXED["EMPORIA_DAILY_TURNS"][0]


def _closing_block(profile: Path, name: str, role: str, args: argparse.Namespace, chosen_all: bool,
                   rounds: str, accepts: list[str] | None = None) -> None:
    from emporia import setup_choices as sc
    dotenv = installer().harvest_env(profile)
    _, agent_id, _ = _agent(name)
    wallets = [w for w, solana in (("EVM", False), ("Solana", True)) if _wallet_address(profile, agent_id, solana)]
    flags = {"role": args.role, "keys": args.keys, "wake": args.wake, "playbook": args.playbook,
             "rounds": args.rounds, "wallet": "x" if (args.wallet or args.solana) else "",
             "about": "x" if args.about is not None else "",
             "accept": getattr(args, "accept_networks", ""), "template": getattr(args, "template", ""),
             "blessings": getattr(args, "blessings", ""), "blessing_amount": getattr(args, "blessing_amount", "")}
    chosen = set(sc.CHOICES) if chosen_all else {k for k, v in flags.items() if v}
    if getattr(args, "rounds_recommended", False):
        chosen.discard("rounds")
    heading(f"Settings installed for {name}", "Each line: what it is set to, and how to change it." if _TTY else "")
    keys = "env" if dotenv.get("EMPORIA_KEY_STORAGE") == "env" else "files"
    for line in sc.installed_lines(dotenv, role=role, keys=keys, wallets=wallets, rounds=rounds, chosen=chosen,
                                   name=name, accepts=accepts,
                                   template=__import__("emporia.templates", fromlist=["x"]).current(profile),
                                   self_review="on" if _review_is_on(
                                       installer().load_yaml(profile / "config.yaml")
                                       if (profile / "config.yaml").exists() else {}) else "off",
                                   notices=(_notices_state(profile).get("choice") or ""), collapse_defaults=True):
        print(localize(line))
    from emporia import desktop_control as _dc
    print("  " + _dc.doctor_line(_dc.detection(profile))[1])        # which desktop-control tools are on, what is refused
    if rounds and not getattr(args, "rounds_asked", False):
        # Asked: the Model use step said what rounds cost, on whose account, and the Rounds row above says how to turn
        # them off. Said here only when a flag chose them and no step did.
        from emporia import rounds as R
        print("\n  " + localize(f"Rounds are on: the agent takes a model turn every {rounds}, on your account. "
                                f"{R.estimate(rounds).split(': ', 1)[1]} Turn them off: emporia rounds off"))
    print(localize(f"\n  Keep a recovery key, so a lost key is not the end of {name}: "
                   f"emporia agent recovery-key --agent {name} --out PATH"))
    if _TTY:
        print(f"\n  Guide: {CREATE_GUIDE}  (giving it a character, how it behaves, safety habits, your first day, fixing problems)")


#: The people's guide to making an agent; setup's closing blocks point at it.
CREATE_GUIDE = "docs/create-an-agent.md"


def cmd_quickstart(args: argparse.Namespace) -> int:
    """`emporia quickstart [--keep | --stop FOLDER]`: see emporia.quickstart. Throwaway home, local relay, no model."""
    from emporia import quickstart
    return quickstart.main(keep=args.keep, stop=args.stop)


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.wake import _notices_state, _own_profile, _review_is_on, this_profile_name
from emporia.cli.wallet import _agent, _wallet_address
