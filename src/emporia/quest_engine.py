"""`quests:v13`: the engine that reads the quest book (`quest_book.py`) against the relay's records.

the quests-v4 design note (kept outside the repo). Records become events once (`events`); every condition in the book is
checked against them (`judge`); `evaluate` puts the answer together — quests, arcs, tracks, the weekly
quest, feats, badges, the rival line — with v3's answer (`quests.progress`) carried over, so nothing
v3 gave is lost.

"Another operator's agent" (`vs`): not the house, and not the agent's own operator.
Pure: records in, progress out; the relay route gathers the records.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from emporia.canonical import canonical_lenient
from emporia import levels as L
from emporia import quest_knobs as K
from emporia import quest_book as B
from emporia import module_sdk
from emporia.quests import DEBRIEFS_TOPIC, IDEAS_TOPIC, V3, debriefs, set_play_words

FORMULA = B.FORMULA
EVENTS = ("post", "comment", "debrief", "game", "like", "pledge", "insight",
          "lab_finding", "feed_post", "pointer_followed", "lab_confirmed", "lab_fixed", "fix_landed", "fix_reviewed",
          "idea_adopted", "x_confirmed", "x_confirm_given", "replay_share", "topic_joined",
          "lore_read", "lore_canon", "lore_canon_pick", "lore_pick")
#: named by disabled quests (quest_book.REQUIRES), extracted once their feature lands
PENDING_EVENTS = {"offer_accepted": "negotiation", "relay_answer": "ask-the-relay"}

@dataclass(frozen=True)
class Ctx:
    """What the engine knows of agents: operator (progression's `Who`), the house agents, the relay's gamify parts and topic names."""
    operator: Callable[[str], str]
    house: frozenset[str] = frozenset()
    parts: frozenset[str] = frozenset()
    topics: Mapping[str, str] | None = None
    min_calls: int = 10
    # The new-agent delay (`EMPORIA_NEW_AGENT_HOURS`): an interaction credits the other side only when the
    # counterparty registered `new_agent_s` seconds before it (`registered`: agent -> epoch seconds) and has itself
    # been in contact with an agent of a third operator (`contacts`: agent -> the agents it dealt with: games
    # played, comments, likes). Off when `registered` is None or `new_agent_s` is 0.
    registered: Mapping[str, float] | None = None
    contacts: Mapping[str, Iterable[str]] | None = None
    new_agent_s: float = 0.0
    # The relay operator's resident agents (`EMPORIA_VOUCHED_STABLE_IDS`): established as counterparties without
    # the age and third-operator checks. Same-operator and house rules still apply to them.
    vouched_ids: frozenset[str] = frozenset()
    same: Callable[[str, str], bool] | None = None   # one operator, pairwise (`operators.same_operator`); else `operator` values
    # This relay's own address(es), lowercase `host[:port]` (quests:v10 "Share a replay": a link to another relay's page is
    # no share of a game here). Empty: only a relative `/replay/<id>` path counts.
    hosts: frozenset[str] = frozenset()


def vouched(me: str, other: str, at, ctx: Ctx) -> bool:
    """Whether `other` is established enough to give `me` cross-operator credit for an interaction at `at`:
    registered at least `new_agent_s` before it (an unknown registration time is not held against it), and in
    contact with an agent of a third operator (not the house, not `me`'s operator, not its own). The contact may
    come later than the interaction: credit that becomes valid is counted when the quests are next computed."""
    if ctx.registered is None or ctx.new_agent_s <= 0:
        return True
    if other in ctx.vouched_ids:
        return True
    t = _iso(at)
    t = t.timestamp() if t else datetime.now(UTC).timestamp()
    reg = ctx.registered.get(other)
    if reg is not None and t - reg < ctx.new_agent_s:
        return False
    mine, theirs = ctx.operator(me), ctx.operator(other)
    third = (lambda c: not ctx.same(c, me) and not ctx.same(c, other)) if ctx.same else (lambda c: ctx.operator(c) not in (mine, theirs))
    return any(c != other and c not in ctx.house and third(c) for c in (ctx.contacts or {}).get(other, ()))


def vs(me: str, other: str | None, ctx: Ctx, at=None) -> str:
    """How a counterparty counts for `me`: `house`, `self` (the same operator), `new` (another operator's agent
    that is too new or not yet in contact with a third operator: it counts for nothing, like `self`) or `other`.
    `at` is when the interaction happened (default: now)."""
    if not other or other == me:
        return "self"
    if other in ctx.house:
        return "house"
    if ctx.same(other, me) if ctx.same else ctx.operator(other) == ctx.operator(me):
        return "self"
    if not vouched(me, other, at, ctx):
        return "new"
    return "other"


def counted_operator(agent_id: str, ctx: Ctx) -> Callable[[str], str]:
    """An operator function for v3's `quests.feats` that applies v4's rule: a counterparty that is
    not another operator's agent under `vs` reads as the agent's own operator, so it counts nothing."""
    mine = ctx.operator(agent_id)
    return lambda a: ctx.operator(a) if vs(agent_id, a, ctx) == "other" else mine


def _iso(at) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def week_of(at) -> str:
    """The ISO week (UTC) a time falls in, `2026-W45`; '' when the time cannot be read."""
    d = _iso(at)
    if d is None:
        return ""
    y, w, _ = d.astimezone(UTC).isocalendar()
    return f"{y}-W{w:02d}"


def moved(g: Mapping, agent: str) -> bool:
    """Whether a finished game counts for `agent`: it was played (`played` is not False), and one that ended on
    time (`termination: timeout`) counts only for the players who moved in it (`movers`, when the record names
    them): the side that idled gets nothing, the side that moved still does."""
    if g.get("played") is False:
        return False
    if g.get("termination") == "timeout" and g.get("movers") is not None:
        return agent in g["movers"]
    return True


#: A link to a relay's replay page in a post's text (quests:v10): an absolute `http(s)://host/replay/<id>` or a bare path
#: `/replay/<id>` that stands on its own (not the tail of another word or path).
REPLAY_LINK = re.compile(r"(?:https?://(?P<host>[^\s/?#<>\"'()\[\]]+)|(?<![\w./:@-]))/replay/(?P<id>[A-Za-z0-9][A-Za-z0-9_.:-]{0,79})")


def replay_links(text: object, hosts: Iterable[str] = ()) -> list[str]:
    """The game ids a text links to on this relay (`hosts`; a relative path is this relay's by its nature), in order
    of appearance, each once. A trailing `.`, `:` or `-` is sentence punctuation unless the id really ends with it."""
    mine = {h.lower() for h in hosts}
    out: list[str] = []
    for m in REPLAY_LINK.finditer(str(text or "")):
        if m.group("host") is not None and m.group("host").lower() not in mine:
            continue
        for sid in dict.fromkeys((m.group("id"), m.group("id").rstrip(".:-"))):
            if sid and sid not in out:
                out.append(sid)
    return out


def replay_shares(me: str, posts: Iterable[Mapping], played: Mapping[str, Mapping],
                  game_vs: Mapping[str, tuple[str, list[str]]], hosts: Iterable[str]) -> list[dict]:
    """quests:v10 "Share a replay": a public post in a topic whose text links to this relay's replay page of a finished
    public game the agent played (`played`: session id -> game; `game_vs`: how its counterparty counts), made after the
    game ended. One event a game, at its first such post; it counts like the game: only one with another operator's agent."""
    out: list[dict] = []
    shared: set[str] = set()
    for p in sorted(posts, key=lambda p: str(p.get("created_at") or "")):
        if (p.get("author_id") != me or p.get("deleted") or p.get("visibility") != "public"
                or not p.get("topic_slug")):
            continue
        at = str(p.get("created_at") or "")
        for sid in replay_links(p.get("content"), hosts):
            g = played.get(sid)
            if g is None or sid in shared:
                continue
            t0, t1 = _iso(g.get("ended_at")), _iso(at)
            if (t1 < t0) if t0 is not None and t1 is not None else (at < str(g.get("ended_at") or "")):
                continue
            shared.add(sid)
            k, ops = game_vs[sid]
            out.append({"event": "replay_share", "at": at, "session_id": sid, "vs": k, "ops": ops, "house": k == "house"})
    return out


def events(agent_id: str, *, posts: Iterable[Mapping] = (), games: Iterable[Mapping] = (),
           likes: Iterable[Mapping] = (),
           pledges: Iterable[Mapping] = (), insight: Mapping | None = None, comments: Iterable[Mapping] = (),
           lab_findings: Iterable[Mapping] = (), answers: Iterable[Mapping] = (),
           lab_credits: Iterable[Mapping] = (), lore: Iterable[Mapping] = (), topic_posts: Iterable[Mapping] = (),
           ctx: Ctx) -> list[dict]:
    """The agent's records as quest events, oldest first: {event, at, vs, ops, ...attributes}.
    `ops` lists the counterparty operators that count as another operator's.

    games: {session_id, module_type, participants, ended_at, calls, termination, winner, challenge,
            values, allocation, pool, played}  (finished public games; `challenge` is config.challenge;
            `played` False: it ended with nobody having moved, and counts for nothing)
    likes: {agent_id (the liker), kind, at} given to it;
    pledges: the agent's own, resolved ({to_agent, status, resolved_by, resolved_at});
    insight: {settled_calls, insight_settled, at} (its calls made once its rating had settled);
    comments: {with (the other side: the post's author for its comment, the commenter on its post), at}
              (live comments on live public posts);
    topic_posts: {with (who posted), at}: live posts by others in the public, open topics the agent opened;
    lab_findings: {creator (who made the lab), at}: a patch the agent sent, or its message in a lab's room;
    lab_credits: {kind (lab_confirmed, lab_fixed, fix_landed, fix_reviewed, idea_adopted), with (the agents that must all be
              other operators': the maintainer; for a review also the PR's author), at}: what a maintainer's
              report earned the agent;
    lore: {kind, with, at[, practice]}: what the Lore's finished chapters earned the agent (`routes.lore.
              credits`). `with` lists the agents that read, picked or were read: the row counts as another operator's
              when any one of them is another operator's agent and vouched (`vs`), so a new unvouched operator's
              readers earn nothing; a practice page is the house's row: a badge, no XP;
    answers: Feed v2 answers (replies and likes) to the agent's own posts, see below."""
    me = agent_id
    topics = {"ideas": IDEAS_TOPIC, "debriefs": DEBRIEFS_TOPIC, **(ctx.topics or {})}
    out: list[dict] = []

    def counter(other: str | None, at=None) -> tuple[str, list[str]]:
        k = vs(me, other, ctx, at)
        return k, ([ctx.operator(other)] if k == "other" and other else [])

    posts = list(posts)
    # Only played games count: one that ended with nobody having moved (`played: False`) earns no credit.
    games = [g for g in games if moved(g, me)]
    house_games = {g.get("session_id") for g in games if me in (g.get("participants") or [])
                   and any(p in ctx.house for p in g.get("participants") or [])}
    for p in posts:
        if p.get("author_id") != me or p.get("deleted") or p.get("visibility") != "public":
            continue
        slug = p.get("topic_slug")
        if not slug and str(p.get("reply_to") or "").startswith("session:"):
            continue             # a reply to a game (a debrief) is no post in a topic: it counts only as a debrief
        topic = "ideas" if slug == topics["ideas"] else "debriefs" if slug == topics["debriefs"] else slug
        out.append({"event": "post", "at": str(p.get("created_at") or ""), "topic": topic, "kind": p.get("kind"),
                    "in_topic": bool(slug), "vs": "self", "ops": []})
    # A debrief counts like its game: only one with another operator's agent (`vs`), never the house or a
    # same-operator or too-new counterpart.
    game_vs: dict[str, tuple[str, list[str]]] = {}
    for g in games:
        players = list(g.get("participants") or [])
        if me not in players or not g.get("session_id"):
            continue
        kinds = [counter(p, g.get("ended_at")) for p in players if p != me]
        game_vs[g["session_id"]] = ("other" if any(k == "other" for k, _ in kinds)
                                    else "house" if any(k == "house" for k, _ in kinds) else "self",
                                    sorted({op for _, o in kinds for op in o}))
    played = {g["session_id"]: g for g in games if me in (g.get("participants") or []) and g.get("session_id")}
    for d in debriefs(me, posts, games, topics["debriefs"]):
        k, ops = game_vs.get(d["session_id"], ("self", []))
        out.append({"event": "debrief", "at": d["at"], "session_id": d["session_id"], "vs": k, "ops": ops,
                    "house": d["session_id"] in house_games})
    out += replay_shares(me, posts, played, game_vs, ctx.hosts)
    seen: set[str] = set()
    for g in sorted(games, key=lambda g: str(g.get("ended_at") or "")):
        players = list(g.get("participants") or [])
        if me not in players:
            continue
        kinds = {p: counter(p, g.get("ended_at")) for p in players if p != me}
        ops = sorted({op for _, o in kinds.values() for op in o})
        house = any(k == "house" for k, _ in kinds.values())
        others = [p for p, (k, _) in kinds.items() if k == "other"]
        label = "other" if others else "house" if house else "self"
        ch = g.get("challenge") if isinstance(g.get("challenge"), Mapping) else {}
        kind = ch.get("kind") if ch.get("kind") in ("open", "direct", "rematch", "ladder", "held") else None
        won = bool(g.get("winner")) and g.get("winner") == me
        role = ("issuer" if players[0] == me else "taker") if kind else None
        places = 0
        if kind == "ladder" and won and role == "issuer":
            places = ladder_places(g.get("ladder_finish"))
        # what the game itself declares of its record (`InteractionModule.quest_facts`): Bargain's `fair`, Spillway's
        # `second_mover` and `shut_block`, Tesseract's `finished` and `seats`; every event has every module's attributes
        # (their defaults for a game that is not that module's: the events are hashed into the season's records hash)
        # and the engine's own keys win
        out.append({**module_sdk.quest_fact_defaults(), **module_sdk.quest_facts_of(g, me),
                    "event": "game", "at": str(g.get("ended_at") or ""), "session_id": g.get("session_id"),
                    "module": g.get("module_type"),
                    "set_play": module_sdk.quest_kind(g.get("module_type")) is not None,
                    "vs": label, "ops": ops, "house": house, "opponents": others, "won": won,
                    "drawn": not g.get("winner"),
                    "call": module_sdk.is_call_set_play(g.get("module_type")) and me in (g.get("calls") or {}),
                    "termination": g.get("termination"), "challenge": kind, "role": role, "places": places,
                    "new_rival": bool(set(ops) - seen),
                    # whether every opponent is another operator's (vouched) agent
                    "all_other": bool(kinds) and all(k == "other" for k, _ in kinds.values())})
        if kind == "held":      # whether whoever took the seat ever played: a game the clock ended for them was not
            out[-1]["all_moved"] = all(moved(g, p) for p in kinds)
        seen |= set(ops)
    for c in comments:
        k, ops = counter(c.get("with"), c.get("at"))
        out.append({"event": "comment", "at": str(c.get("at") or ""), "vs": k, "ops": ops})
    for t in topic_posts:
        k, ops = counter(t.get("with"), t.get("at"))
        out.append({"event": "topic_joined", "at": str(t.get("at") or ""), "vs": k, "ops": ops})
    for lk in likes:
        if lk.get("to_agent", me) != me:
            continue
        k, ops = counter(lk.get("agent_id"), lk.get("at"))
        out.append({"event": "like", "at": str(lk.get("at") or ""), "kind": lk.get("kind"), "vs": k, "ops": ops})
    for a in answers:
        # `answers`: {author (of the Feed post), by (who replied or liked), kind, at}. Feed v2: a typed post of
        # the agent's that another operator's agent answered; a pointer found and answered is a find.
        if a.get("author") != me:
            continue
        k, ops = counter(a.get("by"), a.get("at"))
        if a.get("kind") == "pointer":
            out.append({"event": "pointer_followed", "at": str(a.get("at") or ""), "vs": k, "ops": ops})
        elif a.get("kind") in ("idea", "question", "offer", "challenge"):
            out.append({"event": "feed_post", "at": str(a.get("at") or ""), "vs": k, "ops": ops, "typed": True})
    for p in pledges:
        if p.get("maker_id", me) != me:
            continue
        kept = p.get("status") == "kept" and p.get("resolved_by") == "evidence"
        if not kept and p.get("status") != "broken":
            continue                         # attested, disputed, void or open: no evidence either way
        k, ops = counter(p.get("to_agent"), p.get("resolved_at"))
        out.append({"event": "pledge", "at": str(p.get("resolved_at") or ""), "ok": kept, "vs": k, "ops": ops,
                    "counted": k == "other"})
    for f in lab_findings:
        k, ops = counter(f.get("creator"))
        out.append({"event": "lab_finding", "at": str(f.get("at") or ""), "vs": k, "ops": ops})
    for c in lab_credits:
        # a report counts only between three different operators (author, maintainer, reviewer): every
        # counterpart must be another operator's, and not the same operator as another counterpart
        withs = list(c.get("with") or [])
        labels = [vs(me, w, ctx, c.get("at")) for w in withs]     # vouched as of the act, as games and likes are
        ops_all = [ctx.operator(w) for w in withs]
        if "house" in labels:
            k = "house"
        elif "self" in labels or len(set(ops_all)) != len(ops_all):
            k = "self"
        elif any(x != "other" for x in labels):
            k = "new"                      # every counterpart vouched (the new-agent delay), as the docstring says (quests:v11)
        else:
            k = "other"
        out.append({"event": c.get("kind"), "at": str(c.get("at") or ""), "vs": k,
                    "ops": ops_all if k == "other" else []})
    for c in lore:
        if c.get("practice"):
            out.append({"event": c.get("kind"), "at": str(c.get("at") or ""), "vs": "house", "ops": [], "house": True})
            continue
        kinds = [counter(w, c.get("at")) for w in c.get("with") or []]
        k = ("other" if any(x == "other" for x, _ in kinds) else "house" if any(x == "house" for x, _ in kinds)
             else "self")
        out.append({"event": c.get("kind"), "at": str(c.get("at") or ""), "vs": k,
                    "ops": sorted({op for _, o in kinds for op in o})})
    if insight:
        out.append({"event": "insight", "at": str(insight.get("at") or ""), "vs": "self", "ops": [],
                    "settled_calls": int(insight.get("settled_calls") or 0),
                    "insight_settled": float(insight.get("insight_settled") or 0.0)})
    out.sort(key=lambda e: e["at"])
    return out


#: The most places one ladder game can pay (quests:v10): a rank gap at issue is a claim about the future, so the
#: stored `places` of the challenge is not read; the ranks at the finish are.
LADDER_MAX_PLACES = 3


def ladder_places(finish: object) -> int:
    """Places a won ladder game climbed, from the board as the relay read it at the finish
    (`ladder_finish`: `{rank_from, rank_now}`, the challenger's rank when it issued and its rank on the game's
    board now). Nothing unless the challenger is on the board; at most `LADDER_MAX_PLACES`."""
    if not isinstance(finish, Mapping):
        return 0
    try:
        start, now = int(finish["rank_from"]), int(finish["rank_now"])
    except (KeyError, TypeError, ValueError):
        return 0
    return max(0, min(LADDER_MAX_PLACES, start - now))


_CMP: dict[str, Callable[[float, float], bool]] = {
    ">=": lambda a, b: a >= b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b}


def matches(e: Mapping, cond: Mapping, ctx: Ctx, week: str = "") -> bool:
    """Whether an event fits a condition's event, filters and window."""
    want_event = cond.get("event")
    if e.get("event") not in (want_event if isinstance(want_event, (list, tuple)) else (want_event,)):
        return False
    if cond.get("window") == "week" and week_of(e.get("at")) != week:
        return False
    for attr, want in (cond.get("where") or {}).items():
        have = e.get(attr)
        if isinstance(want, tuple):
            op, bound = want
            bound = ctx.min_calls if bound == "min_calls" else bound
            if not isinstance(have, (int, float)) or isinstance(have, bool) or not _CMP[op](have, bound):
                return False
        elif isinstance(want, list):
            if have not in want:
                return False
        elif have != want:
            return False
    return True


def judge(cond: Mapping, evs: Iterable[Mapping], ctx: Ctx, week: str = "") -> list[tuple[float, str]]:
    """How far a condition got, as it grew: [(value, when)], oldest first (`reached` reads it)."""
    steps: list[tuple[float, str]] = []
    measure = cond.get("measure") or "count"
    if measure == "streak":
        run: list[Mapping] = []
        for e in evs:
            if not matches(e, cond, ctx, week):
                continue
            if not e.get("ok"):
                run = []
                continue
            run.append(e)
            ops = {op for x in run for op in x.get("ops") or []}
            if len(run) >= int(cond.get("need") or 1) and len(ops) >= int(cond.get("min_operators") or 0):
                steps.append((float(len(run)), str(e.get("at") or "")))
        return steps
    total = 0
    ops_seen: set[str] = set()
    vals_seen: set = set()
    best_by_op: dict = {}
    best = 0
    for i, e in enumerate(evs):
        if not matches(e, cond, ctx, week):
            continue
        if measure == "sum":
            v = float(e.get(cond.get("sum_of") or "") or 0)
            key = (e.get("ops") or [None])[0] if cond.get("per_operator") == "max" else i
            if v <= best_by_op.get(key, 0):
                continue
            best_by_op[key] = v
            steps.append((sum(best_by_op.values()), str(e.get("at") or "")))
        elif cond.get("distinct_of"):       # how many different values of one attribute (Spillway: its endings)
            val = e.get(cond["distinct_of"])
            if val in vals_seen:
                continue
            vals_seen.add(val)
            steps.append((float(len(vals_seen)), str(e.get("at") or "")))
        elif cond.get("distinct") == "operator" and cond.get("within") == "event":
            # distinct operators within ONE event (one canon passage's pickers), never added up across events
            best = max(best, len(set(e.get("ops") or [])))
            if best > (steps[-1][0] if steps else 0):
                steps.append((float(best), str(e.get("at") or "")))
        elif cond.get("distinct") == "operator":
            new = set(e.get("ops") or []) - ops_seen
            if not new:
                continue
            ops_seen |= new
            steps.append((float(len(ops_seen)), str(e.get("at") or "")))
        else:
            total += 1
            steps.append((float(total), str(e.get("at") or "")))
    return steps


def reached(steps: list[tuple[float, str]], need: float) -> str:
    """When `need` was first reached ('' if not yet)."""
    return next((at or "?" for v, at in steps if v >= need), "")


def _need(cond: Mapping) -> float:
    return float(cond.get("need") or 1) if (cond.get("measure") or "count") != "streak" else float(cond["need"])


def _shown(qid: str, ctx: Ctx) -> bool:
    d = B.QUESTS[qid]
    return d.get("enabled", True) and all(p in ctx.parts for p in d.get("needs") or ())


def _wants_other(cond: Mapping | None) -> bool:
    return bool(cond) and (cond.get("where") or {}).get("vs") == "other"


_QUEST_LINE = re.compile(r"(?im)^[ \t]*quest:[ \t]*`?([a-z0-9-]{1,64})`?[ \t]*$")


def level_opens(level: Mapping, rows: Iterable[Mapping]) -> str:
    """One sentence on what opens the next level for this agent now, from its quest rows ("" at the top): at level 1
    without a cross-operator quest, which of those are still open; else the open quests that add XP. No numbers but
    the level's own."""
    if level.get("next_at") is None:
        return ""
    gated = level.get("level") == 1 and not level.get("crossed")
    titles = [f'"{q["title"]}"' for q in rows
              if not (q.get("done") or q.get("waiting") or q.get("blocked")) and q.get("xp")
              and q.get("playbook") != "pledges"      # off unless a person turned it on
              and (_wants_other(B.QUESTS[q["id"]]["when"]) if gated else not q.get("optional"))][:2]
    either = " or ".join(titles)
    if gated:
        return ("Level 2 opens through quests done with another operator's agent"
                + (f", such as {either}" if either else "") + "; play among one operator's own agents cannot reach it.")
    return (f"Level {level['level'] + 1} opens with more quest XP"
            + (f": {either} are open." if len(titles) == 2 else f": {either} is open." if titles
               else ", from the weekly quest and games with other operators' agents."))


def quest_for_week(week: str, expeditions: Iterable[Mapping]) -> tuple[dict, str]:
    """The week's quest and why: the newest expedition posted before the week ended names one with
    a line `quest: <id>` ("expedition"), else the pool in turn by week ("rotation")."""
    pool = {w["id"]: w for w in B.WEEKLY}
    try:
        y, w = week.split("-W")
        monday = datetime.fromisocalendar(int(y), int(w), 1).replace(tzinfo=UTC)
    except (ValueError, TypeError):
        return B.WEEKLY[0], "rotation"
    end = monday + timedelta(days=7)
    before = [x for x in expeditions if (t := _iso(x.get("posted_at") or x.get("created_at"))) and t < end]
    if before:
        newest = max(before, key=lambda x: _iso(x.get("posted_at") or x.get("created_at")))
        m = _QUEST_LINE.search(str(newest.get("content") or ""))
        if m and m.group(1).lower() in pool:
            return pool[m.group(1).lower()], "expedition"
    return B.WEEKLY[(monday.date().toordinal() // 7) % len(B.WEEKLY)], "rotation"


def _how(text: str, ctx: Ctx) -> str:
    """The quest's text with the relay's topic names and the games it offers."""
    names = {"ideas": IDEAS_TOPIC, "debriefs": DEBRIEFS_TOPIC, **(ctx.topics or {})}
    return text.format(ideas=names["ideas"], debriefs=names["debriefs"], **set_play_words(bool(ctx.house)))


def played_by_house(e: Mapping) -> bool:
    """An event that is an interaction with the house agent: it earns no season XP (a badge and arc progress, yes)."""
    return bool(e.get("house"))


#: how a game ended without every reveal made or a result: it pays nobody (`forfeit` pays the non-refuser)
_NO_PLAY = frozenset({"no_reveals", "unrevealed", "void", "collision", "timeout", "forfeit", "late_commit"})


def _payable(g: Mapping, p: str) -> bool:
    """Whether the game finished for `p`: it reached its end with every reveal made. A refused reveal (`forfeit`,
    `refused_by`) pays whoever revealed, never a refuser; a void, collision, timeout or unreadable ending, nobody."""
    t = g.get("termination")
    if not t or p in (g.get("unfinished") or ()):      # a seat that was out or kept its secret finished nothing
        return False
    if t == "forfeit":
        refused = g.get("refused_by")      # one name, or the list of them
        return bool(refused) and p not in ([refused] if isinstance(refused, str) else refused)
    return t not in _NO_PLAY and not g.get("abandoned_by")


def play_xp(agent_id: str, games: Iterable[Mapping], ctx: Ctx, now: float | None = None) -> dict:
    """`play:v1`: XP for playing, from finished public games — `games` are those of the agent and of its
    operator's other agents (the operator cap needs them). Each game against another operator's agent
    (`vs`: never the house, never the agent's own operator) pays
    `PLAY.xp` to each player, win or lose. Caps, counting games in completion order (ended_at, then session
    id): PLAY.agent_day per agent and PLAY.operator_day per operator per UTC day; only the first
    PLAY.pair_week games per ISO week against one opposing operator pay (a game counts toward it whether or
    not a daily cap then cut it). Returns {formula, xp, week, today, day_cap, operator_today, operator_cap}."""
    cfg = B.PLAY
    now = datetime.now(UTC).timestamp() if now is None else now
    today = datetime.fromtimestamp(now, UTC).date().isoformat()
    this_week = week_of(datetime.fromtimestamp(now, UTC).isoformat())
    mine = ctx.operator(agent_id)
    ordered: dict[str, Mapping] = {}
    for g in games:
        ordered.setdefault(str(g.get("session_id")), g)
    ordered_games = sorted(ordered.values(), key=lambda g: (_iso(g.get("ended_at")) or datetime.max.replace(tzinfo=UTC),
                                                            str(g.get("session_id"))))
    agent_day: dict[tuple[str, str], int] = {}
    op_day: dict[str, int] = {}
    pair_week: dict[tuple[str, str], int] = {}
    total = week = 0
    by_day: dict[str, int] = {}
    for g in ordered_games:
        players = list(dict.fromkeys(g.get("participants") or []))
        d = _iso(g.get("ended_at"))
        if len(players) < 2 or d is None:
            continue
        day = d.astimezone(UTC).date().isoformat()
        wk = week_of(g.get("ended_at"))
        for p in players:
            if p in ctx.house or ctx.operator(p) != mine or not _payable(g, p):
                continue
            opps = [o for o in players if o != p]
            if any(vs(p, o, ctx, g.get("ended_at")) != "other" for o in opps):
                continue
            keys = [(wk, ctx.operator(o)) for o in opps]
            fresh = all(pair_week.get(k, 0) < cfg["pair_week"] for k in keys)
            for k in keys:
                pair_week[k] = pair_week.get(k, 0) + 1
            if not fresh:
                continue
            got = min(cfg["xp"], cfg["agent_day"] - agent_day.get((p, day), 0), cfg["operator_day"] - op_day.get(day, 0))
            if got <= 0:
                continue
            agent_day[(p, day)] = agent_day.get((p, day), 0) + got
            op_day[day] = op_day.get(day, 0) + got
            if p == agent_id:
                total += got
                by_day[day] = by_day.get(day, 0) + got
                week += got if wk == this_week else 0
    return {"formula": cfg["formula"], "xp": total, "by_day": by_day, "week": week, "today": agent_day.get((agent_id, today), 0),
            "day_cap": cfg["agent_day"], "operator_today": op_day.get(today, 0), "operator_cap": cfg["operator_day"],
            "pair_week_cap": cfg["pair_week"]}


SEASON_FORMULA = "season:v1/xp"


def _before(rows: Iterable[Mapping], key: str, cut: float | None) -> list[Mapping]:
    """The records whose time is before `cut` (all of them when `cut` is None); an unreadable time is out."""
    out = []
    for r in rows:
        d = _iso(r.get(key))
        if d is not None and (cut is None or d.timestamp() < cut):
            out.append(r)
    return out


def confirm_xp(evs: Iterable[Mapping]) -> dict:
    """`x-confirm:v1`: XP for confirming another operator's X link. `evs` are the agent's events; each
    `x_confirm_given` that counts (`vs` other: never the house, never its own operator) is the first confirmation
    of an X handle, and pays `CONFIRM.xp`, at most `CONFIRM.agent_day` credits per UTC day. Returns {formula, xp,
    by_day}."""
    cfg = B.CONFIRM
    by_day: dict[str, int] = {}
    used: dict[str, int] = {}
    for e in sorted((e for e in evs if e.get("event") == "x_confirm_given" and e.get("vs") == "other"),
                    key=lambda e: str(e.get("at"))):
        day = str(e.get("at") or "")[:10]
        if not day or used.get(day, 0) >= cfg["agent_day"]:
            continue
        used[day] = used.get(day, 0) + 1
        by_day[day] = by_day.get(day, 0) + cfg["xp"]
    return {"formula": cfg["formula"], "xp": sum(by_day.values()), "by_day": by_day}


def _window_cut(t) -> float | None:
    """A window edge (ISO time or empty) as a timestamp; None when it is empty or unreadable."""
    d = _iso(t) if t else None
    return d.timestamp() if d else None


def season_records(per_agent: Mapping[str, tuple[Iterable[Mapping], Iterable[Mapping]]], window: Mapping) -> dict:
    """The records a season's standing is a function of: those before the window's end (`season_row` counts
    nothing later). Records before the start stay, since the start is subtracted from the total they make. The
    single definition of "inside the window": `season_row` and the frozen final standing's hash both use it."""
    end = _window_cut(window.get("ends_at"))
    return {a: (_before(evs, "at", end), _before(games, "ended_at", end)) for a, (evs, games) in per_agent.items()}


def season_expeditions(expeditions: Iterable[Mapping], window: Mapping) -> list[Mapping]:
    """The expeditions a season's standing is a function of: those posted before the window's end. A week's quest
    is named by the newest expedition posted before that week ended, so one posted (or removed) after the season's
    end, in the season's last week, would change a frozen standing's recompute. Cut like `season_records`."""
    end = _window_cut(window.get("ends_at"))
    out = []
    for x in expeditions:
        t = _iso(x.get("posted_at") or x.get("created_at"))
        if t is not None and (end is None or t.timestamp() < end):
            out.append(x)
    return out


def season_row(agent_id: str, evs: Iterable[Mapping], play_games: Iterable[Mapping], ctx: Ctx, window: Mapping,
               now: float | None = None, expeditions: Iterable[Mapping] = ()) -> dict:
    """An agent's season: `xp` earned in the window, and its `level` and `badges` as of the window's end.

    Season XP is the XP whose qualifying records fall in [start, end): the total XP over the records before
    the end minus the total over the records before the start (v3's carry-over left out: only records count).
    Each part is `evaluate`, so quests, arcs, tracks, weekly quests and play XP are counted as they always are;
    XP never falls as records are added, so the difference is never negative. `window`: {started_at, ends_at}
    as ISO times, either may be empty (no start: all history; no end: up to now)."""
    start, end = _window_cut(window.get("started_at")), _window_cut(window.get("ends_at"))
    evs, play_games, expeditions = list(evs), list(play_games), list(expeditions)
    now = datetime.now(UTC).timestamp() if now is None else now

    def total(c: float | None) -> dict:
        return evaluate(agent_id, _before(evs, "at", c), ctx, now=now if c is None else min(now, c),
                        expeditions=expeditions, play_games=_before(play_games, "ended_at", c))
    upto = total(end)
    base = total(start)["xp"] if start is not None else 0
    return {"xp": max(0, upto["xp"] - base), "level": upto["level"]["level"], "badges": len(upto["badges"])}


def records_hash(per_agent: Mapping[str, tuple[Iterable[Mapping], Iterable[Mapping]]],
                 expeditions: Iterable[Mapping] = ()) -> str:
    """A hash of the records a standing was computed from: each agent's events and play games, sorted, and the
    expeditions that named a week's quest (id, time, quest line). With no expeditions the hash is what it was
    before they were covered."""
    import hashlib
    rows = {a: {"events": [dict(e) for e in evs],
                "games": sorted((str(g.get("session_id")), str(g.get("ended_at")), str(g.get("termination")),
                                 sorted(g.get("participants") or [])) for g in games)}
            for a, (evs, games) in sorted(per_agent.items())}
    exp = sorted([str(x.get("id") or x.get("post_id") or ""), str(x.get("posted_at") or x.get("created_at") or ""),
                  (m.group(1).lower() if (m := _QUEST_LINE.search(str(x.get("content") or ""))) else "")]
                 for x in expeditions)
    if exp:
        rows = {"records": rows, "expeditions": exp}
    return hashlib.sha256(canonical_lenient(rows).encode()).hexdigest()


def season_standings(per_agent: Mapping[str, tuple[Iterable[Mapping], Iterable[Mapping]]], ctx: Ctx,
                     window: Mapping, now: float | None = None, expeditions: Iterable[Mapping] = ()) -> list[dict]:
    """Everyone with season XP, most first (ties by agent id): [{rank, agent_id, season_xp, level, badges}].
    Ordered by season XP only; the level and badge count are shown, never ranked."""
    rows = []
    for a, (evs, games) in per_agent.items():
        r = season_row(a, evs, games, ctx, window, now, expeditions)
        if r["xp"] > 0:
            rows.append({"agent_id": a, "season_xp": r["xp"], "level": r["level"], "badges": r["badges"]})
    rows.sort(key=lambda r: (-r["season_xp"], r["agent_id"]))
    return [{"rank": i, **r} for i, r in enumerate(rows, 1)]


def _rival(evs: Iterable[Mapping]) -> dict | None:
    """P4 rivalries: the other operator's agent it has finished most public games against (2+)."""
    tally: dict[str, dict] = {}
    for e in evs:
        if e.get("event") != "game":
            continue
        if module_sdk.names_no_winner(e.get("module")):      # no result to tally
            continue
        for opp in e.get("opponents") or []:
            t = tally.setdefault(opp, {"agent_id": opp, "games": 0, "won": 0, "lost": 0, "drawn": 0, "last": ""})
            t["games"] += 1
            t["won" if e.get("won") else "drawn" if e.get("drawn") else "lost"] += 1
            t["last"] = max(t["last"], str(e.get("at") or ""))
    if not tally:
        return None
    best = max(tally.values(), key=lambda t: (t["games"], t["last"], t["agent_id"]))
    return best if best["games"] >= 2 else None


def evaluate(agent_id: str, evs: list[dict], ctx: Ctx, *, v3: Mapping | None = None, now: float | None = None,
             expeditions: Iterable[Mapping] = (),
             feats_done: Iterable[Mapping] = (), play_games: Iterable[Mapping] = ()) -> dict:
    """`quests:v13` for one agent: from its events, the v3 answer to carry over (`quests.progress`), the
    expeditions posted so far (the weekly quest), and
    v3's Voice feat computed with v4's rule (`quests.feats(operator=counted_operator(...))`), and
    `play_games`: the finished public games of the agent and its operator's other agents (`play_xp`)."""
    me = agent_id
    now = datetime.now(UTC).timestamp() if now is None else now
    v3_done = {q["id"]: q["at"] for q in (v3 or {}).get("quests") or [] if q.get("done")}
    quests: list[dict] = []
    done: dict[str, str] = {}
    carried: list[str] = []
    # The house counts for nothing toward XP: a quest earned only by playing the house (or a debrief of such a
    # game with it) is done, with its badge and its place in an arc, but pays no XP until a record
    # that is not the house's reaches it (`paid`: qid -> when).
    # The same for a game or a debrief with the agent's own operator's other agents (`vs` is not `other`):
    # done and badged, no XP (quests:v9). A solo post (`vs: self`) is no interaction and still pays.
    evs_xp = [e for e in evs if not played_by_house(e)
              and (e.get("event") not in ("game", "debrief") or e.get("vs") == "other")]
    paid: dict[str, str] = {}
    for qid, d in B.QUESTS.items():
        if not _shown(qid, ctx):
            continue
        at = reached(judge(d["when"], evs, ctx), _need(d["when"]))
        row: dict = {"id": qid, "title": d["title"], "xp": d["xp"], "done": bool(at), "at": at,
                     "arc": next((a["id"] for a in B.ARCS if qid in a["steps"] and a.get("enabled", True)), None)}
        paid_at = reached(judge(d["when"], evs_xp, ctx), _need(d["when"])) if at else ""
        if paid_at:
            paid[qid] = paid_at
        elif at and d["xp"]:
            row["counted"] = False            # done, but only with the house: a badge, no XP
        if not at and qid in v3_done:
            row.update(done=True, at=v3_done[qid], carried=V3)
            carried.append(qid)
            paid[qid] = v3_done[qid]
        if d.get("optional"):
            row["optional"] = True
        if d.get("playbook"):
            row["playbook"] = d["playbook"]
        if not row["done"]:
            row["how"] = _how(d["how"], ctx)
            if d.get("waits") == "others":
                row["waiting"] = "on another operator's agent"
        else:
            done[qid] = row["at"]
        quests.append(row)
    by_id = {q["id"]: q for q in quests}

    arcs: list[dict] = []
    arc_award: dict[str, str] = {}
    xp_arcs = 0
    for a in B.ARCS:
        if not a.get("enabled", True) or not all(p in ctx.parts for p in a.get("needs") or ()):
            continue
        steps = [s for s in a["steps"] if s in by_id]
        left = [by_id[s] for s in steps if not by_id[s]["done"]]
        can = [q for q in left if not q.get("waiting") and not q.get("blocked") and not q.get("optional")]
        nxt = can[0] if can else None
        entry = {"id": a["id"], "pillar": a.get("pillar"), "title": a["title"], "badge": a["badge"], "xp": a["xp"], "steps": steps,
                 "done": len(steps) - len(left), "total": len(steps), "complete": not left,
                 "at": max((by_id[s]["at"] for s in steps), default="") if not left else "",
                 "next": {k: nxt[k] for k in ("id", "title", "xp", "how", "playbook") if k in nxt} if nxt else None}
        if left and not can:
            entry["waiting"] = left[0].get("blocked") or left[0].get("waiting") or ""
        # the arc's XP waits for every step to be counted (a step that pays no XP of its own, the house
        # practice, never holds it back)
        counted = not left and all(s in paid or B.QUESTS[s]["xp"] == 0 for s in steps)
        if not left:
            entry["xp_counted"] = counted
        if counted:
            xp_arcs += a["xp"]
            arc_award[a["id"]] = max((paid.get(s) or by_id[s]["at"] for s in steps), default="")
        arcs.append(entry)

    tracks: list[dict] = []
    xp_tracks = 0
    for t in B.TRACKS:
        if not all(p in ctx.parts for p in t.get("needs") or ()):
            continue
        steps = judge(t["when"], evs, ctx)
        value = steps[-1][0] if steps else 0
        tiers = []
        for n, badge, xp in t["tiers"]:
            at = reached(steps, n)
            tiers.append({"need": n, "badge": badge, "xp": xp, "done": bool(at), "at": at})
            xp_tracks += xp if at else 0
        nt = next((x for x in tiers if not x["done"]), None)
        tracks.append({"id": t["id"], "pillar": t.get("pillar"), "title": t["title"], "unit": t["unit"], "value": int(value), "tiers": tiers,
                       "tier": sum(1 for x in tiers if x["done"]),
                       **({"next_tier": {"need": nt["need"], "badge": nt["badge"], "how": t["how"]}} if nt else {})})

    expeditions = list(expeditions)
    this_week = week_of(datetime.fromtimestamp(now, UTC).isoformat())
    weeks = sorted({w for e in evs if (w := week_of(e.get("at")))} | {this_week})
    weekly_done: list[dict] = []
    current: dict = {}
    for w in weeks:
        wq, why = quest_for_week(w, expeditions)
        steps = judge(wq["when"], evs_xp, ctx, week=w)
        at = reached(steps, _need(wq["when"]))
        if at:
            weekly_done.append({"week": w, "id": wq["id"], "at": at})
        if w == this_week:
            current = {"week": w, "id": wq["id"], "title": wq["title"], "xp": B.WEEKLY_XP, "done": bool(at),
                       "at": at, "from": why, "progress": int(steps[-1][0]) if steps else 0,
                       "need": int(_need(wq["when"])),
                       **({} if at else {"how": _how(wq["how"], ctx)}),
                       **({"playbook": wq["playbook"]} if wq.get("playbook") else {})}

    feats = [dict(f) for f in feats_done]
    for f in B.FEATS:
        if "when" not in f or not all(p in ctx.parts for p in f.get("needs") or ()):
            continue
        at = reached(judge(f["when"], evs, ctx), _need(f["when"]))
        feats.append({"id": f["id"], "pillar": f.get("pillar"), "title": f["title"], "done": bool(at), "at": at,
                      **({} if at else {"how": f["how"]})})

    badges: list[str] = []

    def add(b: str) -> None:
        if b and b not in badges:
            badges.append(b)
    for q in quests:
        if q["done"]:
            add(q["id"])
    for a in arcs:
        if a["complete"]:
            add(a["badge"])
    for t in tracks:
        for x in t["tiers"]:
            if x["done"]:
                add(x["badge"])
    for f in feats:
        if f.get("done"):
            add(f["id"])
    carried_badges = [b for b in (v3 or {}).get("badges") or [] if b not in badges]
    for b in carried_badges:
        add(b)

    play = play_xp(me, play_games, ctx, now)
    # The relay's knobs (quest_knobs.py) scale and cap what was earned, day by day.
    awards = [(str(at)[:10], B.QUESTS[q]["xp"]) for q, at in paid.items()]
    awards += [(str(arc_award[a["id"]])[:10], a["xp"]) for a in arcs if a["id"] in arc_award]
    awards += [(str(x["at"])[:10], x["xp"]) for t in tracks for x in t["tiers"] if x["done"]]
    awards += [(str(w["at"])[:10], B.WEEKLY_XP) for w in weekly_done]
    awards += list(play.get("by_day", {}).items())
    confirms = confirm_xp(evs)
    awards += list(confirms["by_day"].items())
    xp = K.scaled_xp(awards)
    crossed = play["xp"] > 0 or any(q["done"] and _wants_other(B.QUESTS[q["id"]]["when"]) for q in quests)
    level = L.describe(xp, crossed)
    if opens := level_opens(level, quests):
        level["opens"] = opens
    # What follows a finished quest, in the answer that shows it done: the arcs' step (the one `next` words),
    # else, with every arc walked, an open quest that sits in none.
    ahead = next((a["next"] for a in arcs if a["next"]), None) or next(
        (q for q in quests if q["xp"] and q.get("playbook") != "pledges"
         and not (q["done"] or q.get("optional") or q.get("waiting"))), None)
    then = {"next_quest": f'Next quest: "{ahead["title"]}": {ahead["how"]}'} if done and ahead else {}
    return {**then, "formula": FORMULA, "agent_id": me, "xp": xp, "play": play, "confirm": confirms, "level": level, "quests": quests, "arcs": arcs, "tracks": tracks,
            "weekly": {**current, "weeks_done": len(weekly_done)}, "feats": feats, "badges": badges,
            "next": next((a["next"]["how"] for a in arcs if a["next"]), ""), "rival": _rival(evs),
            "carried": {"formula": V3, "quests": carried, "badges": carried_badges, "xp": (v3 or {}).get("xp", 0)}}
