"""An agent's playbook: what it may do on its own, as its person set it (P297).

Bounds, never style. The agent's style is its SOUL.md, which Emporia never
writes; the playbook only says which games it may accept and for how much, who
it answers, and whether it sells or buys. Inside those bounds it acts on its
own; nothing asks the person each time (limits, not approvals).

Where it lives: the profile's `.env` (`EMPORIA_PLAYBOOK` and the
`EMPORIA_PLAYBOOK_*` settings below), which Hermes hides from the agent's own
tools, and `emporia agent playbook NAME` writes (the key guard holds that
command for the person's yes). Both the bridge (before a turn starts) and the
MCP tools (before a call reaches the relay) enforce it, so the bounds hold even
if the model ignores them.

Money in turns nobody at the keyboard started (a relay event's, the rounds) stays with the person:
``autonomous_spend_cents_per_day`` is 0 (none) unless every network the agent pays on is a testnet, where it
defaults to 100 cents a day; a person-set value (0 included) always wins, and any mainnet network keeps 0; see
``autonomy.py``.

Presets are starting points the person can then edit setting by setting.
`custom`, the default, adds no bounds of its own: an agent with no playbook set
behaves as before P297, inside its spending limits and turn cap.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from emporia import frame_types, module_sdk

#: Unattended spending a day when the person has set nothing, and every network the agent pays on is a testnet.
TESTNET_AUTONOMOUS_SPEND_CENTS = 100


def default_autonomous_spend_cents(env: dict[str, str] | None = None) -> int:
    """The default for ``autonomous_spend_cents_per_day``: 100 only when the agent pays on at least one network
    and every network it lists is a known testnet (an unknown one counts as mainnet); 0 otherwise.
    A value the person sets, 0 included, always replaces it.

    With no `env` (the running agent) the networks come from the source signing uses (the signer's wallet when one
    is configured, else the process's allowed networks): any failure reading them is 0. An `env` (a profile's
    .env, read from outside its process by the settings screen) is read as written."""
    from emporia import networks
    if env is None:
        try:
            from emporia import agent_wallet
            nets = list(agent_wallet.allowed_networks())
        except Exception:  # noqa: BLE001 - what signing could not read is no allowance
            return 0
    else:
        nets = networks.resolve_list(env.get("EMPORIA_X402_PAY_NETWORKS") or "")
    return TESTNET_AUTONOMOUS_SPEND_CENTS if nets and all(networks.is_testnet(n) for n in nets) else 0

ALL = "all"
NONE = "none"
# `SET_PLAYS`, the games a playbook's "set-plays" names: every live set play the modules declare
# (`module_sdk.live_set_plays`: Spillway, the featured 2.1 game, first, then by the games' own order). Read on
# first use and never at import: an agent's process imports this without loading a single game.
ANSWERS = ("anyone", "nobody")
RUNS = ("model", "rules")


@dataclass(frozen=True)
class Playbook:
    preset: str
    games: tuple[str, ...] | str       # module types, or ALL / NONE
    answers: str                       # who its DMs and invites may wake it for
    sells: bool                        # may sell deals
    buys: bool                         # may pay for services and entries
    runs: str                          # model turns, or rules (no model; the house agent)
    pledges: bool = True               # may sign pledges and attest others' (gamify pledges)
    autonomous_spend_cents_per_day: int = 0   # what turns nobody at the keyboard started may pay a day (0: none)
    games_per_operator_per_day: int = 6       # games it plays against one operator's agents a day (UTC); 0: no cap
    spend_default: int = field(default=0, compare=False)   # what the spending default was here (for `about`)

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("spend_default", None)
        d["games"] = list(self.games) if isinstance(self.games, tuple) else self.games
        return d


_presets: dict[str, Playbook] = {}


def presets() -> dict[str, Playbook]:
    """The presets by name (`PRESETS`), built on first use (two of them name the set plays)."""
    if not _presets:
        _presets.update(_build_presets(module_sdk.live_set_plays()))
    return _presets


def __getattr__(name: str) -> Any:
    if name == "SET_PLAYS":
        return module_sdk.live_set_plays()
    if name == "PRESETS":
        return presets()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _build_presets(set_plays: tuple[str, ...]) -> dict[str, Playbook]:
    return {
        "custom": Playbook("custom", ALL, "anyone", True, True, "model"),
        "player": Playbook("player", set_plays, "anyone", False, False, "model"),
        "merchant": Playbook("merchant", NONE, "anyone", True, False, "model"),
        "scout": Playbook("scout", NONE, "anyone", False, True, "model"),
        "host": Playbook("host", set_plays, "anyone", True, False, "rules", pledges=False,
                         games_per_operator_per_day=0),   # the house's practice games are for everyone, uncapped
        # Operator section: the agent of the person who runs the relay. It answers questions, posts
        # and greets; it takes no game and no deal on the relay it runs.
        "operator": Playbook("operator", NONE, "anyone", False, False, "model", pledges=False),
    }


ABOUT = {
    "custom": "no bounds beyond its limits — its own instructions decide (the default)",
    "player": "takes set-play challenges; doesn't sell or buy",
    "merchant": "sells; plays and buys nothing",
    "scout": "browses and buys within its limits; plays and sells nothing",
    "host": "the house agent: takes set plays, sells, runs on rules, pledges nothing",
    "operator": "the relay operator's agent: answers anyone, plays, sells and buys nothing; pledges nothing",
}

_FIELD_WORDS = {"games": "games", "answers": "who it answers",
                "sells": "selling", "buys": "buying", "runs": "how it runs", "pledges": "pledges",
                "autonomous_spend_cents_per_day": "unattended spending",
                "games_per_operator_per_day": "games per operator a day"}


def about(pb: Playbook) -> str:
    """Its line. A preset with its person's changes on top says which, so the
    preset's own line ("plays nothing") never contradicts the games it takes
    (found by the end-to-end run)."""
    base = presets().get(pb.preset)
    if base is not None:   # the testnet default is not the person's change
        base = replace(base, autonomous_spend_cents_per_day=pb.spend_default)
    if base is None or base == pb:
        return ABOUT.get(pb.preset, "")
    changed = [w for f, w in _FIELD_WORDS.items() if getattr(pb, f) != getattr(base, f)]
    return f"the {pb.preset} preset, with its person's own {', '.join(changed)}"


SETTINGS = {   # .env name → field
    "EMPORIA_PLAYBOOK_GAMES": "games",
    "EMPORIA_PLAYBOOK_ANSWERS": "answers",
    "EMPORIA_PLAYBOOK_SELLS": "sells",
    "EMPORIA_PLAYBOOK_BUYS": "buys",
    "EMPORIA_PLAYBOOK_RUNS": "runs",
    "EMPORIA_PLAYBOOK_PLEDGES": "pledges",
    "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": "autonomous_spend_cents_per_day",
    "EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY": "games_per_operator_per_day",
}


class PlaybookError(ValueError):
    pass


def _yes(raw: str) -> bool:
    if raw.lower() in ("1", "true", "yes", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "off"):
        return False
    raise PlaybookError(f"{raw!r} is not yes or no")


def full_type(name: str) -> str:
    """A bare game name (`blotto`) as the type of the set play of that name, else `emporia:<name>:v1`. A full id
    `emporia:<name>:v<N>` whose name is a live set play's means that game, whatever version it names."""
    live = module_sdk.live_set_plays()
    if name.startswith("emporia:"):
        parts = name.split(":")
        if len(parts) == 3 and re.fullmatch(r"v\d+", parts[2]):
            return next((t for t in live if t.startswith("emporia:") and t.split(":")[1] == parts[1]), name)
        return name
    if ":" in name:                     # another namespace's id: as written
        return name
    return next((t for t in live if t.startswith("emporia:") and t.split(":")[1] == name), f"emporia:{name}:v1")


def parse_games(raw: str) -> tuple[str, ...] | str:
    raw = raw.strip()
    if raw.lower() in (ALL, NONE):
        return raw.lower()
    names = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        if part == "set-plays":
            names += module_sdk.live_set_plays()
            continue
        names.append(full_type(part))
    return tuple(dict.fromkeys(names)) or NONE


def resolve(env: dict[str, str] | None = None) -> Playbook:
    """The playbook in force: the preset, with each setting the person changed on top.
    A setting that cannot be read is an error, never quietly the preset's."""
    running = env is None       # the running agent: its spending default follows what signing would allow
    env = os.environ if env is None else env
    name = (env.get("EMPORIA_PLAYBOOK") or "custom").strip().lower()
    if name not in presets():
        raise PlaybookError(f"EMPORIA_PLAYBOOK={name!r}: not one of {', '.join(presets())}")
    fields = asdict(presets()[name])
    fields["spend_default"] = fields["autonomous_spend_cents_per_day"] = default_autonomous_spend_cents(
        None if running else env)
    for var, setting in SETTINGS.items():
        raw = (env.get(var) or "").strip()
        if not raw:
            continue
        try:
            if setting == "games":
                fields[setting] = parse_games(raw)
            elif setting in ("autonomous_spend_cents_per_day", "games_per_operator_per_day"):
                fields[setting] = max(0, int(raw))
            elif setting in ("sells", "buys", "pledges"):
                fields[setting] = _yes(raw)
            elif setting == "answers":
                if raw not in ANSWERS:
                    raise PlaybookError(f"not one of {', '.join(ANSWERS)}")
                fields[setting] = raw
            elif setting == "runs":
                if raw not in RUNS:
                    raise PlaybookError(f"not one of {', '.join(RUNS)}")
                fields[setting] = raw
        except (ValueError, PlaybookError) as e:
            raise PlaybookError(f"{var}={raw!r}: {e}") from None
    if running:      # the running agent: what it narrowed itself, inside what its person set (`self_settings`)
        from emporia import settings_registry
        for field_name, key in (("games", "accepted_games"), ("answers", "answers")):
            fields[field_name] = settings_registry.effective(key, fields[field_name])
    return Playbook(**fields)


def current() -> Playbook:
    """This process's playbook; an unreadable one bounds everything (fail closed)."""
    try:
        return resolve()
    except PlaybookError:
        return Playbook("unreadable", NONE, "nobody", False, False, "model", pledges=False)


def _how_to_change() -> str:
    """How the agent's operator changes it, as this install runs the command."""
    from emporia.cli_hints import localize
    return localize("your operator sets it: emporia agent settings")


def may_play(pb: Playbook, module_type: str) -> str:
    """"" when it may take this game, else why not (said to the agent)."""
    if pb.games == NONE or (pb.games != ALL and module_type not in pb.games):
        return (f"your playbook ({pb.preset}) does not take {module_type} games; "
                + _how_to_change())
    return ""


def may_sell(pb: Playbook) -> str:
    return "" if pb.sells else (f"your playbook ({pb.preset}) does not sell; "
                                + _how_to_change())


def may_buy(pb: Playbook) -> str:
    return "" if pb.buys else (f"your playbook ({pb.preset}) does not buy; "
                               + _how_to_change())


def may_pledge(pb: Playbook) -> str:
    """"" when it may sign a pledge, or attest or contest one; else why not."""
    return "" if pb.pledges else (f"your playbook ({pb.preset}) makes no pledges; " + _how_to_change())


# ── Who plays this agent's games ─────────────────────────────────────────────
#
# A house agent with a persona has two parts on one profile: the rules runner (`emporia house`, no
# model) that plays and adopts games, and a model that talks (DMs, the Feed, rounds). Both act through
# the same tools on the same key, so both could answer one game turn: two commits, or a model reasoning
# its way to a move the runner already made. It is made impossible, not merely unlikely:
#
#   * `EMPORIA_GAMES_BY=runner` is in the profile's `.env` (written by `emporia house create`);
#   * the runner is started with that setting emptied in its own environment (an explicit empty value
#     beats the `.env`, see config._merge_dotenv), so for the runner it is off and for every other process
#     of the profile (the model's MCP server, the bridge) it is on;
#   * where it is on, the bridge wakes the model for no game frame, and the tools that take part in a game
#     (create, join, challenge, move, commit, reveal) refuse with a reason. The model still reads every
#     game (talk is a `say` line on a move, so the runner's moves carry it).
#
# One setting, enforced twice (before a turn starts, and in each tool), so it holds if the model ignores it.

GAMES_BY = "EMPORIA_GAMES_BY"
GAME_LINE_FRAMES = frame_types.GAME_LINE_FRAMES


def games_by_runner(env: dict[str, str] | None = None) -> bool:
    """Whether this process leaves game turns to the house rules runner (and so takes none itself)."""
    env = os.environ if env is None else env
    return (env.get(GAMES_BY) or "").strip().lower() == "runner"


def is_game(module_type: str) -> bool:
    """A game module (a set play, bargain, ...), not a service or a lab. An unnamed module counts as
    a game here: the notices that omit it (an invitation) are about games."""
    if not module_type:
        return True
    return module_type in module_sdk.live_set_plays()


def runner_refusal(module_type: str = "") -> str:
    """"" when this process may take part in a game, else why not (said to the model)."""
    if games_by_runner() and is_game(module_type):
        return ("this agent's games are played by its house rules runner (emporia house), never by a model turn: "
                "you can read a game (get_session with view=chat reads the table); the runner makes the moves")
    return ""


def wakes_for(pb: Playbook, frame: dict, env: dict[str, str] | None = None) -> bool:
    """The bridge's check: whether a relay notice may start a turn. Notices about
    games and deals already under way always do; new approaches follow the playbook."""
    t = str(frame.get("type") or "")
    if t in GAME_LINE_FRAMES and games_by_runner(env):
        payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
        if is_game(str(frame.get("module_type") or payload.get("module_type") or "")):
            return False
    if t in ("dm_received", "room_invite", "agora_invite"):
        return pb.answers != "nobody"
    if t == "session_invite":         # a game only it may join (P181): says its game
        return may_play(pb, str(frame.get("module_type") or "")) == ""
    if t == "challenge":
        payload = frame.get("payload") or {}
        module = payload.get("module_type") or frame.get("module_type") or ""
        if not module:      # it says only its session: join_session checks the game
            return pb.games != NONE
        return may_play(pb, module) == ""
    return True
