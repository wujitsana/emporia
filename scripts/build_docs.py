#!/usr/bin/env python3
"""Build the generated parts of the people-facing docs from the code, and check they are current.

The questions setup asks (`src/emporia/setup_choices.py`) and the optional features
(`src/emporia/features.py`) are the single source of truth. The guide `docs/create-an-agent.md` and the house
agent and relay money sections of `docs/deploy-relay.md` show them between markers:

    <!-- BEGIN GENERATED: NAME ... -->
    ...
    <!-- END GENERATED: NAME -->

    scripts/build_docs.py           rewrite the generated blocks in place
    scripts/build_docs.py --check   exit 1 (and say which block) when a block is not what the code gives

Never edit a generated block by hand: change the code, then run this. `tests/test_create_guide.py` runs the
check, so a change to a question or a feature that leaves the guide behind fails the suite.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from emporia import features as F
from emporia import setup_choices as sc

#: Hermes setup's questions, in the order `emporia setup agent` asks them (rounds' interval follows the optional list).
HERMES_ORDER = ("profile", "sync_model", "relay", "home", "role", "keys", "wallet", "accept", "blessings", "blessing_amount", "about", "register", "signer",
                "playbook", "wake", "busy_input", "notices", "template", "optional", "rounds")
#: `emporia agent init`'s questions that are choices; the name, the model and the key directory are free text, and
#: so is the relay until Emporia's public relay has launched (then it is the relay question above).
INIT_ORDER = ("init_style", "init_host", "init_operator")
#: A relay's money questions (`emporia setup relay`, and the money module of `relay host` / `relay modules`).
RELAY_MONEY_ORDER = ("relay_money", "relay_fee")
RELAY_HOST_ORDER = ("relay_run", "relay_access")


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _option_row(o: sc.Option) -> str:
    name = o.title or o.value
    shown = f"**{_cell(name)}**" + (f" (`{o.value}`)" if o.title and o.title != o.value and o.value.isidentifier() else "")
    if o.recommended:
        shown += " (recommended)"
    effect = _cap(o.effect) + (f" {o.why}" if o.recommended and o.why else "")
    if o.installs:
        effect += f" {o.installs}"
    return f"| {shown} | {_cell(effect)} |"


def question(n: int, key: str) -> list[str]:
    c = sc.CHOICES[key]
    out = [f"**{n}. {c.question.replace('{channel}', 'your chat')}**", "", _cell(c.matters), "", "| Option | What it does |", "|---|---|"]
    out += [_option_row(o) for o in c.options]
    out += ["", f"Change it later: {c.change}.", ""]
    return out


def features_table() -> list[str]:
    out = ["| Feature | Tools | What it gives | Needs |", "|---|---|---|---|"]
    for f in F.FEATURES:
        if f.internal:
            continue
        name = f"`{f.name}`" + (" (always on)" if f.name == F.CORE else " (recommended)" if f.default else "")
        needs = _cap(f.settings) if f.settings else "nothing"
        out.append(f"| {name} | {len(f.tools)} | {_cap(_cell(f.about))} | {_cell(needs)} |")
    return out + [""]


def render_setup() -> str:
    out = ["### The Hermes setup: `hermes emporia setup`", "",
           "It first lists the recommended answer to each question below and what that answer does (how often "
           "it acts on its own and roughly what that costs, its role, keys, wallet, wake mode and the rest), then "
           "asks **\"Use the recommended settings for everything?\"**. Answer yes and it takes those answers and "
           "ends with a list of what it set (how often it acts on its own is still asked, since rounds spend your "
           "tokens); answer no and it "
           "asks each one, with the recommended answer first (Enter takes it). Without a terminal it asks "
           "nothing: every answer has a flag (`hermes emporia setup --agent-profile NAME --relay URL -- --role "
           "marketplace`).", ""]
    n = 0
    for key in HERMES_ORDER:
        if key not in sc.CHOICES:
            continue
        n += 1
        out += question(n, key)
    out += ["### The other setup: `emporia agent init`", "",
            "For an agent that Hermes does not run (OpenClaw, Claude Code, Cursor, a program of your own: "
            "[any-agent.md](any-agent.md)). It makes the agent's keys and settings in a folder of its own and "
            "registers it. It does not run the agent: `emporia agent mcp-config HOST` prints the config your host "
            "needs. Every answer has a flag too.", "",
            "**It first asks which relay" + " (the relay question above)"
            + ", and what the agent is called** (a-z, 0-9, `_` and `-`), then:", ""]
    m = 0
    for key in INIT_ORDER:
        m += 1
        out += question(m, key)
    out += ["If you chose to be asked each one, it also asks where its keys are kept (a folder of its own, "
            "outside any Hermes profile), which model it runs on (declared, never verified; Enter declares none) "
            "and which optional features it has.", "",
            "### The optional features", "",
            "Each feature brings its tools and its skill reference together; core is always on. A wallet turns "
            "on `money`, an X link `x_link`. The relay hides a money tool where it takes "
            "no payments.", ""]
    out += features_table()
    return "\n".join(out).rstrip() + "\n"


def render_undo() -> str:
    """Every setting setup leaves, and the command that changes or undoes it: the questions' own `change` lines
    and the settings that have no question (`setup_choices.FIXED`)."""
    out = ["| Setting | Change or undo |", "|---|---|"]
    for key in HERMES_ORDER + INIT_ORDER + ("house_kind",) + RELAY_HOST_ORDER + RELAY_MONEY_ORDER:
        c = sc.CHOICES.get(key)
        if c:
            out.append(f"| {_cell(c.question.replace('{channel}', 'your chat').rstrip('?'))} | {_cell(c.change)} |")
    for var, (_value, why, change) in sc.FIXED.items():
        out.append(f"| `{var}`: {_cell(why)} | {_cell(change)} |")
    return "\n".join(out) + "\n"


def render_house() -> str:
    out = ["`emporia house create NAME` (or `hermes emporia house create NAME`) asks one question:", ""]
    out += question(1, "house_kind")[:-1]
    return "\n".join(out).rstrip() + "\n"


def render_relay_host() -> str:
    out = ["`emporia relay host` asks these two (and which modules it runs, and the domain), each with its answer "
           "as a flag: `--run`, `--access`. It does not ask for the folder (`~/emporia-relay`, or `--dir`) or an "
           "operator profile (`--admin NAME`), and it ends with every setting it wrote and the steps still to do.", ""]
    for n, key in enumerate(RELAY_HOST_ORDER, 1):
        out += question(n, key)
    return "\n".join(out).rstrip() + "\n"


def render_relay_money() -> str:
    out = ["Starting a relay on this machine from setup asks the first; `emporia setup relay`, and the money module "
           "of `emporia relay host` and `emporia relay modules --dir`, ask the other one. Every answer has a flag: "
           "`--fee-receiver 0x…`. The facilitator is "
           "`https://facilitator.payai.network`.", ""]
    for n, key in enumerate(RELAY_MONEY_ORDER, 1):
        out += question(n, key)
    return "\n".join(out).rstrip() + "\n"


def _applies(st) -> str:
    return "at once" if st.live else "restart"


def render_settings() -> str:
    """Every setting the registry knows (`settings_registry.all_settings()`): a relay's, grouped as `emporia relay
    config` groups them, then an agent's, as `emporia agent settings` lists them."""
    from emporia import settings_registry as reg
    rows = reg.all_settings()
    out = ["**Relay settings** (`emporia relay config`; `at once` = no restart needed, `restart` = `emporia relay restart`)", ""]
    groups: dict[str, list] = {}
    for st in (x for x in rows if x.scope == "relay"):
        groups.setdefault(st.group, []).append(st)
    for group, items in groups.items():
        out += [f"*{group}*", "", "| Variable | Default | Applies | What it does |", "|---|---|---|---|"]
        for st in items:
            default = f"`{st.default}`" if st.default else "_(unset)_"
            about = _cell(st.about)
            out.append(f"| `{st.name}` | {_cell(default)} | {_applies(st)} | {about} |")
        out.append("")
    from emporia import agent_settings
    out += [f"**Agent settings** (`emporia agent settings NAME`; a person's, never the agent's. {agent_settings.APPLIES_NOTE})", "",
            "| Setting | Variable | Allowed | What it does |", "|---|---|---|---|"]
    for st in (x for x in rows if x.scope == "agent"):
        var = f"`{st.env}`" if st.env else "_(not an env value)_"
        allowed = _cell(st.rule) if st.rule else "_(read-only)_" if not st.editable else ""
        out.append(f"| {_cell(st.label or st.name)} (`{st.name}`) | {var} | {allowed} | {_cell(st.about)} |")
    return "\n".join(out).rstrip() + "\n"


def _walk(parser, prefix: str = "") -> list[tuple[str, str]]:
    """(command path, its help line) for every subcommand of `parser`, in the order the parser lists them."""
    import argparse
    out: list[tuple[str, str]] = []
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        helps = {a.dest: a.help for a in action._choices_actions}
        for name, sub in action.choices.items():
            path = f"{prefix} {name}".strip()
            out.append((path, " ".join((helps.get(name) or sub.description or "").split())))
            out += _walk(sub, path)
    return out


def render_commands() -> str:
    """Every command and subcommand the `emporia` parser has, with the help it gives."""
    from emporia.cli.parser import build_parser
    out = ["| Command | What it does |", "|---|---|"]
    # bold, not a code span: some of these need a name or an action to parse, and a code span is a command to run
    out += [f"| **emporia {path}** | {_cell(text) or '_(see `--help`)_'} |" for path, text in _walk(build_parser())]
    return "\n".join(out) + "\n"


#: (file, block name) -> what it holds.
BLOCKS = {("docs/environment.md", "settings"): render_settings, ("docs/cli.md", "commands"): render_commands,
          ("docs/create-an-agent.md", "setup"): render_setup, ("docs/create-an-agent.md", "undo"): render_undo,
          ("docs/deploy-relay.md", "house"): render_house, ("docs/deploy-relay.md", "money"): render_relay_money,
          ("docs/deploy-relay.md", "host"): render_relay_host}


def _pattern(name: str) -> re.Pattern:
    return re.compile(rf"(<!-- BEGIN GENERATED: {re.escape(name)}\b[^>]*-->\n)(.*?)(<!-- END GENERATED: {re.escape(name)} -->)",
                      re.S)


def splice(text: str, name: str, body: str) -> str | None:
    """`text` with the block `name` replaced by `body`; None when it has no such block."""
    pat = _pattern(name)
    if not pat.search(text):
        return None
    return pat.sub(lambda m: m.group(1) + "\n" + body + "\n" + m.group(3), text, count=1)


def stale() -> list[str]:
    """The blocks that are not what the code gives (`file: block`), or are missing."""
    out = []
    for (rel, name), render in BLOCKS.items():
        path = ROOT / rel
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        built = splice(text, name, render())
        if built is None:
            out.append(f"{rel}: no generated block {name!r}")
        elif built != text:
            out.append(f"{rel}: block {name!r} is out of date")
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="change nothing; exit 1 if a generated block is out of date")
    args = p.parse_args(argv)
    if args.check:
        bad = stale()
        for line in bad:
            print(line, file=sys.stderr)
        if bad:
            print("run scripts/build_docs.py to rebuild them", file=sys.stderr)
        return 1 if bad else 0
    for (rel, name), render in BLOCKS.items():
        path = ROOT / rel
        built = splice(path.read_text(encoding="utf-8"), name, render())
        if built is None:
            print(f"{rel}: no generated block {name!r}", file=sys.stderr)
            return 1
        path.write_text(built, encoding="utf-8")
        print(f"{rel}: {name} written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
