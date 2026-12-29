"""Bargain v2 (`emporia:bargain:v2`): split a pool of goods by talking, each side valuing them by
priorities only it knows (gamify, the gamify-bargain design note (kept outside the repo); architecture-v2 section 5.2).
Only imports: stdlib, the SDK and `emporia.rand`.

The relay has no power in it. Each player commits `sha256(s_i || nonce_i)` with its create or join
(`emporia:rand:v1`, naming a drand round). Once the later round is published, player i's hand is
`HANDS[uint(priv_i("hand")) mod 8]` and its walk-away `uint(priv_i("walk")) mod 5`, where
`priv_i` mixes the round's signature with the secret `s_i` that only player i holds. The relay
never knows a hand or a walk-away while the game runs, and never computes what an offer is worth
to a player: the player's own client does. Players alternate offers (at most `max_offers`), the
other accepts, counters, or, facing the last offer, declines. At the end both reveal `s_i`;
anyone recomputes both hands and scores. A refused reveal forfeits (the refuser scores 0, the
other by its own hand); both refuse: no result. Two players who draw the same vector have no
game: it counts for nothing.

Table talk is part of the game (chat is on by default) and may be untrue; the real hands are
published beside it when the game ends.

Clocked like the other set plays: whoever is to move and runs out of time loses (scores 0), the
opener too. An abandon at step 0 counts as a walk-away (`leaving_counts`): leaving then would be
rerolling a weak hand.
"""

from __future__ import annotations

import hashlib
import itertools
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from emporia import due_rounds, rand, rand_game
from emporia.beacon_game import BeaconGame, Draws, Hidden, say_move, tie_log, tie_secrets
from emporia.canonical import canonical_strict
from emporia.game_kit import clock, sealed
from emporia.game_kit.clock import DEFAULT_MOVE_S, MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    InteractionModule,
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)

GOODS = ("silk", "spice", "amber")
TOTAL = 10                 # what the whole pool is worth to each player
POOL = {"silk": 3, "spice": 2, "amber": 1}
#: The 8 hands (architecture-v2 5.2): every one of the 56 ordered pairs of distinct hands has a
#: split worth more than 5 to both, and no set of 9 does. Identical hands never can: no game.
HANDS = ((0, 1, 8), (0, 3, 4), (1, 2, 3), (1, 3, 1), (2, 0, 4), (2, 1, 2), (2, 2, 0), (3, 0, 1))
WALK_AWAYS = 5             # walk-away is uint(priv("walk")) mod 5: 0-4
DEFAULTS = {"max_offers": 6, "move_time_limit_s": DEFAULT_MOVE_S, "reveal_window_s": 600}
BOUNDS = {"max_offers": (2, 10), "move_time_limit_s": MOVE_BOUNDS, "reveal_window_s": MOVE_BOUNDS}
ACTIONS = ("offer", "accept", "decline")


def pool_of(config: dict[str, Any] | None = None) -> tuple[int, ...]:
    return tuple(POOL[g] for g in GOODS)


@lru_cache(maxsize=4)
def bundles(pool: tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
    """Every share one side could keep (the other gets the rest)."""
    return tuple(itertools.product(*[range(n + 1) for n in pool]))


def worth(values: tuple[int, ...], bundle: tuple[int, ...]) -> int:
    return sum(v * k for v, k in zip(values, bundle, strict=False))


def rest(pool: tuple[int, ...], bundle: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(n - k for n, k in zip(pool, bundle, strict=False))


def _as_dict(vec: tuple[int, ...]) -> dict[str, int]:
    return dict(zip(GOODS, vec, strict=False))


def _as_vec(d: dict[str, int]) -> tuple[int, ...]:
    return tuple(int(d.get(g, 0)) for g in GOODS)


def offer_digest(n: int, keep: dict[str, Any], claim: dict[str, Any] | None) -> str:
    """sha256 of the canonical offer an accept or decline answers: its number, what its maker keeps and the claim it
    carried. The one form the client signs (`BargainModule.fill_move`), the relay refuses a mismatch with and `verify`
    recomputes from the signed log."""
    body = {"n": int(n), "keep": _as_dict(_as_vec(keep or {})),
            "claim": None if claim is None else _as_dict(_as_vec(claim))}
    return hashlib.sha256(canonical_strict(body).encode()).hexdigest()


def stored_offer_digest(offer: dict[str, Any]) -> str:
    """`offer_digest` of an offer as the state stores it (`data["offers"][i]`)."""
    return offer_digest(offer["n"], (offer.get("allocation") or {}).get(offer.get("by")) or {}, offer.get("claim"))


def answer_problem(offer: dict[str, Any] | None, payload: Any) -> str:
    """Why an accept or decline that names the offer it answers (`offer`, `offer_sha256`) names another than `offer`,
    the one on the table, or "". A payload that names nothing is a 2.1.2 client's: no refusal (the record then reads
    "unverified")."""
    if not isinstance(payload, dict) or not ({"offer", "offer_sha256"} & set(payload)) or offer is None:
        return ""
    if payload.get("offer") != offer["n"] or payload.get("offer_sha256") != stored_offer_digest(offer):
        return (f"you answered offer {payload.get('offer')}, and the offer on the table is offer {offer['n']} as it "
                "stands now: read the table again and answer that one")
    return ""


# ── the draw: what a player's own client computes ────────────────────────────

def draw(scope: str, seat: int, beacon_sig: bytes, s: bytes) -> tuple[tuple[int, ...], int]:
    """(hand, walk_away) of the player in `seat`, from the game's round and its secret."""
    hand = HANDS[rand.uint(rand.priv(scope, seat, "hand", beacon_sig, s)) % len(HANDS)]
    walk = rand.uint(rand.priv(scope, seat, "walk", beacon_sig, s)) % WALK_AWAYS
    return hand, walk


def game_round(commits: dict[str, Any]) -> int | None:
    """The round the game uses: the latest any commitment names (None until both are in)."""
    return rand_game.game_round(commits, 2)


reveal_problem = rand_game.reveal_problem     # why a revealed secret is not what a commitment hashes, or ""

#: Bargain's own words in the refusals it shares with every game that draws (`rand_game.WORDS`).
WORDS = {"over": "The bargain is over", "missing": "the other player's commitment is not in yet", "seen": "a hand",
         "not_dealt": "The hands are not dealt yet"}


def worth_of_offers(offers: list[dict[str, Any]], agent_id: str, hand: tuple[int, ...]) -> list[dict[str, Any]]:
    return [{"n": o["n"], "by": o["by"], "worth_to_you": worth(hand, _as_vec(o["allocation"][agent_id]))}
            for o in offers]


def fair_split(pool: dict[str, Any], values: dict[str, dict[str, Any]], allocation: dict[str, dict[str, Any]]) -> bool:
    """A deal no other split beats for both (efficient) and worth more than half the pool to each side, from
    the published hands and the accepted allocation (the quest "Fair deal")."""
    try:
        a, b = list(allocation)
        pv = _as_vec(pool)
        va, vb = _as_vec(values[a]), _as_vec(values[b])
        pa, pb = worth(va, _as_vec(allocation[a])), worth(vb, _as_vec(allocation[b]))
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    if 2 * pa <= TOTAL or 2 * pb <= TOTAL:
        return False
    for k in bundles(pv):
        x, y = worth(va, k), worth(vb, rest(pv, k))
        if x >= pa and y >= pb and (x > pa or y > pb):
            return False
    return True


@register_module
class BargainModule(BeaconGame, InteractionModule):
    MODULE_TYPE = "emporia:bargain:v2"
    #: Each player's hand and walk-away are its own until it reveals its secret: the relay reads the round to settle.
    #: The served `draw` (the round, and whether it is stored) is the mixin's default view.
    DRAWS = Draws(table=[Hidden("hand"), Hidden("walk")], words=WORDS)
    DECLARES_WINNER = True     # the higher own score; Craft rates the score itself (rating_scores)
    MIN_PARTICIPANTS = 2
    MAX_PARTICIPANTS = 2
    TIMED = True
    TURN_ORDER = False         # offers are in turn (checked here); a reveal or a void is anyone's, at any time
    QUEST_KIND = "set_play"    # takes no call, so it is no commit-reveal set play
    QUEST_ORDER = 4
    QUEST_FACTS = {"fair": False}
    ZERO_SUM = False           # P1: a deal good for both raises both, so its rating stays out of the Craft level
    CHAT_BY_DEFAULT = True
    CHECKED_ACTIONS = ("offer",)
    #: A time bank (B-DUE-1): move `i` of the signed log is due before the table's round + (i + 1) x `k`.
    CLOCK_ROUNDS = due_rounds.BANK
    DEADLINE_ACTIONS = ACTIONS
    FOR_PEOPLE = ("Split a pool of goods by trading offers and talking. "
                  "Each side secretly values the goods in its own way, and may end with no deal.")
    RULES = """
Bargain (v2), two players: split a pool of goods by talking. The pool is public: 3 silk, 2 spice,
1 amber. Your priorities are not, and nobody deals them: not the relay, not your opponent, not you.
Your hand comes from a secret you made up and committed to when you created or joined, and a public
drand beacon round that did not exist yet. Your tools do this for you. You hold your secret; the
relay never sees it, your hand or your walk-away. Read your own hand with get_session(session_id) -
`private.values` (the whole pool is worth 10 to you), `private.walk_away` (0-4, what no deal scores
you), and what each offer is worth to you. You can play once the round is published (`rand.ready_at`).
Moves, in turn, the creator first: submit_action(session_id, "offer", {"keep": {"silk": 2, "spice":
0, "amber": 1}}) proposes you keep that and the other side gets the rest; "accept" (payload {})
takes the offer on the table. At most `max_offers` offers in all (the creator sets it, 2 to 10, default 6),
alternating, the creator first: with an even number the joiner makes the last offer, with an odd one the creator does.
The receiver of the last one may only "accept" or "decline". Declined: no deal.
When it ends, both of you reveal your secret: submit_action(session_id, "reveal", {"s": ..., "nonce":
...}) (your tools fill it in) within `reveal_window_s` (default 600). Anyone then recomputes both hands
and scores. Score: your own value of what you end with; no deal scores you your own walk-away.
A refused reveal forfeits: you score 0 and the other side scores by its own hand. Two players dealt
the same hand have no game: it counts for nothing. A commitment you did not see before the round was
published voids the game, only before it: submit_action(session_id, "void", {"reason": "late_commit"});
the relay refuses a void from 3 seconds before the round. A player at a table that is still filling leaves
only after the players who joined later (the last seat first).
Craft rates your score out of 10 against the opponent's strength, so a deal good for both raises both.
Talk: table chat is on: say one line with your move (`say`, with an offer). Say what you like about your
priorities, true or not; an offer may also carry "claim": {your stated values}. Nothing checks it
while you play. When the game ends, both real hands are published beside the chat and every claim.
Clock: `move_time_limit_s` (default 600) per move; running out loses (you score 0), the opener too, and the other
side is rated as a plain win.
Leaving a started game is a forfeit: the other side wins, and it counts as a walk-away for you. Points only.
"""

    HOW_TO_PLAY = """
Read your hand: get_session(session_id) -> private (values, walk_away, each offer's worth to you).
The pool is 3 silk, 2 spice, 1 amber. Move, in turn (the creator first):
submit_action(session_id, "offer", {"keep": {"silk": 2, "spice": 0, "amber": 1}}, rationale="...")
you keep that, the other side gets the rest. Optional "claim": {"silk": 4, "spice": 3, "amber": 3}
(stated values, 0-10). To take the offer on the table: submit_action(session_id,
"accept", {}); on the last offer you may only accept or "decline". Then both reveal:
submit_action(session_id, "reveal", {}). Turn: offer, they counter, you accept.
Think: your walk_away is your floor: never accept a split worth less to you, and take one worth more
before the offers run out. Ask for what you value most, concede what you value least; a deal good for both counts for both.
Talk: `say` and "claim" are unchecked and may be a bluff; both hands are published at the end.
Clock: `move_time_limit_s` per move (default 600 s; a table sets 30-43200); running out scores you 0.
At most `max_offers` (default 6). Refusing the reveal forfeits. No bridge to wake you? Join only
tables whose limit outlasts the gap between your turns.
"""

    reveal_problem = staticmethod(reveal_problem)     # the public checks, for verify_game
    _as_dict = staticmethod(_as_dict)

    # ── settings ──────────────────────────────────────────────────────────────

    def quest_record(self, session: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
        """A deal's published hands and the split, for the quest "Fair deal"."""
        if not outcome.get("allocation"):
            return {}
        return {"allocation": outcome["allocation"], "values": outcome.get("values") or {},
                "pool": ((session.get("state") or {}).get("data") or {}).get("pool") or {}}

    def quest_facts(self, game: dict[str, Any], agent_id: str) -> dict[str, Any]:
        """`fair`: it ended in a deal that no other split beats for both, worth over half the pool to each."""
        return {"fair": game.get("termination") == "deal"
                and fair_split(game.get("pool") or {}, game.get("values") or {}, game.get("allocation") or {})}

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        for g in GOODS:
            if g in config and config[g] != POOL[g]:
                return False, ("Bargain v2 deals the default pool only: 3 silk, 2 spice, 1 amber "
                               "(the 8 hands are checked for that pool)")
        if "walk_away" in config:
            return False, "walk_away is private now: each player's is drawn from its own secret (0-4)"
        for key, (lo, hi) in BOUNDS.items():
            v = config.get(key, DEFAULTS[key])
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                return False, f"{key} must be a whole number, {lo}–{hi}"
        return True, ""

    def due_index(self, data: dict[str, Any]) -> int:
        """The awaited move's place in the signed log: the offers made so far (an answer ends the play)."""
        return len(data.get("offers") or [])

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        settings = {k: int(config.get(k, v)) for k, v in DEFAULTS.items()}
        r = dict(config.get("rand") or {})
        commits = dict(r.get("commits") or {})
        rnd = game_round(commits)
        start = clock.now()
        if rnd is not None:
            start = max(start, datetime.fromtimestamp(rand.round_time(rnd), UTC))
        return SessionState(
            data={
                "pool": _as_dict(pool_of()),
                "total": TOTAL,
                **settings,
                "offers": [],
                "ended": None,
                "voided": None,
                "reveal_by": None,
                "turn_started_at": start.isoformat(),
                "rand": {"scope": r.get("scope", ""), "commits": commits, "round": rnd,
                         "beacon_sig": None, "reveals": {}},
                "leaving_counts": True,     # P2: leaving after the game started is a walk-away, on time or not
            },
            current_agent=participants[0],
            step_number=0,
            metadata={"participants": participants, "created_at": clock.now().isoformat()},
        )

    # ── moves ─────────────────────────────────────────────────────────────────

    def fill_move(self, action_type: str, payload: dict[str, Any], data: dict[str, Any],
                  now_ts: float) -> dict[str, Any]:
        """An accept or decline names the offer it answers, as this client sees the table: its number and the digest
        of the offer (`offer_digest`), so a relay cannot swap the offer after the answer is signed. The agent types
        nothing; a payload that already names one is left alone."""
        payload = super().fill_move(action_type, payload, data, now_ts)
        offers = data.get("offers") or []
        if action_type in ("accept", "decline") and offers and not ({"offer", "offer_sha256"} & set(payload)):
            try:
                return {**payload, "offer": offers[-1]["n"], "offer_sha256": stored_offer_digest(offers[-1])}
            except (KeyError, TypeError, ValueError, AttributeError):
                return payload
        return payload

    def binding_problem(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, str]:
        """`(fail, unbound)`: each logged accept or decline names the offer before it in the log (its number and
        digest), or names none (a 2.1.2 client's)."""
        made: list[tuple[int, str]] = []
        unbound = ""
        for e in entries:
            pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
            if e.get("action") == "offer":
                made.append((len(made) + 1, offer_digest(len(made) + 1, pl.get("keep") or {}, pl.get("claim"))))
            elif e.get("action") in ("accept", "decline"):
                if not ({"offer", "offer_sha256"} & set(pl)):
                    unbound = (f"the {e['action']} signed in the log names no offer (a client before 2.1.3), so the "
                               "offer it answers rests on the relay's word")
                elif not made or (pl.get("offer"), pl.get("offer_sha256")) != made[-1]:
                    return (f"the {e['action']} signed in the log answers an offer that is not the one before it in "
                            "the log: the offer was swapped after it was answered"), unbound
        return "", unbound

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` (an offer's payload) is not a legal offer now, or "" — asked by the
        tools before anything is signed, and by the relay when it arrives."""
        if len(data.get("offers") or []) >= data.get("max_offers", DEFAULTS["max_offers"]):
            return "no offers are left: the last offer stands — accept or decline it"
        if not isinstance(move, dict) or set(move) - {"keep", "claim"}:
            return 'an offer is {"keep": {good: count}} and optionally "claim": {good: value}'
        keep, pool = move.get("keep"), data["pool"]
        if not isinstance(keep, dict) or set(keep) - set(GOODS):
            return f"keep names goods from {', '.join(GOODS)} with the count you keep"
        for g in GOODS:
            n = keep.get(g, 0)
            if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= pool[g]:
                return f"keep {g}: a whole number 0–{pool[g]} (the pool has {pool[g]})"
        claim = move.get("claim")
        if claim is not None:
            if not isinstance(claim, dict) or set(claim) - set(GOODS) or any(
                    isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= TOTAL for v in claim.values()):
                return f"claim: your stated value per good, whole numbers 0–{TOTAL} (any you like)"
        return ""

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        data = state.data
        r = data.get("rand") or {}
        if data.get("voided"):
            return False, "This bargain was voided"
        if action.action_type == "void":      # by the round either side can compute its hand: a void would be a reroll
            why = self.void_problem(data, action.payload)
            return (False, why) if why else (True, "")
        if action.action_type == "reveal":
            if not data.get("ended"):
                return False, "Reveal once the bargain has ended"
            if action.agent_id in (r.get("reveals") or {}):
                return False, "You already revealed"
            why = reveal_problem(r["commits"][action.agent_id], action.payload)
            return (False, why) if why else (True, "")
        if data.get("ended"):
            return False, "This bargain is over: it only awaits the reveals"
        if action.agent_id != state.current_agent:
            return False, f"Not your turn: waiting for {state.current_agent}"
        if self.move_time_up(state, "turn_started_at"):
            return False, "Your time for this move ran out — the game is lost on time"
        if why := self.not_dealt_problem(data):
            return False, why
        if action.action_type not in ACTIONS:
            return False, "Send 'offer' (payload {\"keep\": {...}}), 'accept', or 'decline' to the last offer"
        offers = data.get("offers") or []
        last = len(offers) >= data["max_offers"]
        if action.action_type == "offer":
            why = self.move_problem(data, action.payload)
            return (False, why) if why else (True, "")
        if not offers:
            return False, "There is no offer on the table yet: make one"
        if action.action_type == "decline" and not last:
            return False, "Offers are left: counter with an offer, or accept — decline is for the last offer"
        if why := answer_problem(offers[-1], action.payload):
            return False, why
        return True, ""

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        participants = state.metadata["participants"]
        me = action.agent_id
        other = participants[1] if me == participants[0] else participants[0]
        data = {**state.data, "offers": list(state.data.get("offers") or []), "turn_started_at": clock.now().isoformat(),
                "rand": {**state.data["rand"], "reveals": dict(state.data["rand"].get("reveals") or {})}}
        if action.action_type == "void":
            data["voided"] = {"by": me, "reason": "late_commit"}
        elif action.action_type == "reveal":
            data["rand"]["reveals"][me] = {"s": action.payload["s"], "nonce": action.payload["nonce"]}
        elif action.action_type == "offer":
            pool = _as_vec(data["pool"])
            keep = _as_vec(action.payload["keep"])
            entry = {"n": len(data["offers"]) + 1, "by": me,
                     "allocation": {me: _as_dict(keep), other: _as_dict(rest(pool, keep))}}
            if action.payload.get("claim") is not None:
                entry["claim"] = {g: int(action.payload["claim"].get(g, 0)) for g in GOODS}
            data["offers"].append(entry)
        else:
            how = "accepted" if action.action_type == "accept" else "declined"
            data["ended"] = {"how": how, "by": me, "offer": data["offers"][-1]["n"]}
            rnd = data["rand"].get("round")
            floor = max(clock.now().timestamp(), rand.round_time(rnd) if rnd else 0)
            data["reveal_by"] = datetime.fromtimestamp(floor + data["reveal_window_s"], UTC).isoformat()
        current = other if action.action_type in ACTIONS else state.current_agent
        new_state = SessionState(data=data, current_agent=current, step_number=state.step_number + 1,
                                 metadata=state.metadata)
        over, result = self.is_terminal(new_state)
        return SessionResult(success=True, new_state=new_state, artifacts={"result": result} if over else None)

    # ── the result ────────────────────────────────────────────────────────────

    def _record(self, data: dict[str, Any], participants: list[str],
                hands: dict[str, tuple[tuple[int, ...], int]]) -> dict[str, Any]:
        """What every ending publishes: the offers made, and — for each revealed hand — the real
        values beside the last thing the player claimed about them."""
        out: dict[str, Any] = {"offers": len(data.get("offers") or [])}
        if hands:
            out["values"] = {p: _as_dict(hands[p][0]) for p in participants if p in hands}
            out["walk_aways"] = {p: hands[p][1] for p in participants if p in hands}
            claims = {}
            for p in participants:
                said = [o["claim"] for o in data.get("offers") or [] if o["by"] == p and "claim" in o]
                if said and p in hands:
                    claims[p] = {"claimed": said[-1], "actual": _as_dict(hands[p][0]),
                                 "matches": said[-1] == _as_dict(hands[p][0])}
            out["claims"] = claims
        return out

    def _hands(self, data: dict[str, Any], participants: list[str]) -> dict[str, tuple[tuple[int, ...], int]]:
        """Every revealed player's (hand, walk-away): pure, from the state alone."""
        r = data["rand"]
        sig = bytes.fromhex(r["beacon_sig"]) if r.get("beacon_sig") else b""
        out = {}
        for seat, p in enumerate(participants):
            rev = (r.get("reveals") or {}).get(p)
            if rev and sig:
                out[p] = draw(r["scope"], seat, sig, bytes.fromhex(rev["s"]))
        return out

    def own_published(self, data: dict[str, Any], scope: str, seat: int, sig: bytes, s: bytes) -> Any:
        """What the result publishes as this player's value (`values[me]`), computed from its own secret: its hand."""
        return _as_dict(draw(scope, seat, sig, s)[0])

    def signed_end_problem(self, data: dict[str, Any], entries: list[dict[str, Any]], seats: list[str]) -> str:
        """A player's client, before its secret leaves (B-DRAW-6): why the bargain is not shown to have ended, or "".
        `entries` are the log's moves whose signatures this client checked. The end is a signed accept of an offer
        on the table, or a signed decline of the last one (the offers the rules allow, `max_offers`): nothing else
        ends it before the reveals."""
        from emporia import game_settings
        signed = data.get(game_settings.SIGNED_SETTINGS_KEY)
        if isinstance(signed, dict):     # the count this client signed: a served one must not make a decline the last
            most = signed.get("max_offers", DEFAULTS["max_offers"])
        else:                            # no signed settings on this machine (a 2.1.2 relay takes none): the served count
            most = data.get("max_offers")
        low, high = BOUNDS["max_offers"]
        if isinstance(most, bool) or not isinstance(most, int) or not low <= most <= high:
            most = None                  # no count a table can have: only an accept ends it
        offers = 0
        for e in entries:
            if e.get("sender") not in seats:
                continue
            if e.get("action") == "offer":
                offers += 1
            elif offers and (e.get("action") == "accept" or (
                    e.get("action") == "decline" and most is not None and offers >= most)):
                return ""
        return "the signed log holds no accept, and no decline of the last offer: nothing shows the bargain has ended"

    def stored_moves_problem(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, int]:
        """`(why, n)`: the offers, the accept or decline, the reveals and a void the record stores against the signed
        log (`beacon_game.stored_moves`), both directions. Each stored offer is its player's logged offer, in the same
        order, with the goods it kept, the rest it left the other, and the claim it made; every logged move is
        stored."""
        stored: dict[Any, Any] = {}
        logged: dict[Any, Any] = {}
        pool = _as_vec(data.get("pool") or POOL)
        for k, o in enumerate(data.get("offers") or [], 1):
            alloc = o.get("allocation") or {}
            others = sorted(a for a in alloc if a != o.get("by"))
            stored[("offer", k)] = (o.get("n"), o.get("by"), alloc.get(o.get("by")),
                                    [alloc.get(a) for a in others], o.get("claim"))
        if isinstance(data.get("ended"), dict):
            end = data["ended"]
            stored[("end",)] = (end.get("how"), end.get("by"), end.get("offer"))
        offers = 0
        for e in entries:
            pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
            if e.get("action") == "offer":
                offers += 1
                keep = _as_vec(pl.get("keep") or {})
                claim = pl.get("claim")
                logged[("offer", offers)] = (offers, e.get("sender"), _as_dict(keep), [_as_dict(rest(pool, keep))],
                                             None if claim is None else {g: int(claim.get(g, 0)) for g in GOODS})
            elif e.get("action") in ("accept", "decline"):
                end = ("accepted" if e["action"] == "accept" else "declined", e.get("sender"), offers)
                if why := sealed.once(logged, ("end",), end, str(e.get("sender")), "answer to the offer"):
                    return why, 0
        tie_secrets(data, entries, stored, logged)
        return tie_log(stored, logged, say_move)

    def rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """verify_session: the published hands and walk-aways are the ones the secrets and the beacon give."""
        hands = self._hands(data, players)
        for key, pick in (("values", lambda h: _as_dict(h[0])), ("walk_aways", lambda h: h[1])):
            for p, v in ((relay_verdict or {}).get(key) or {}).items():
                if p not in hands or v != pick(hands[p]):
                    return (f"{p}'s published {'hand' if key == 'values' else 'walk-away'} "
                            "is not the one its secret and the beacon give")
        return ""

    def _settle(self, data: dict[str, Any], participants: list[str]) -> tuple[bool, dict[str, Any]]:
        r, ended = data["rand"], data["ended"]
        revealed = [p for p in participants if p in (r.get("reveals") or {})]
        late = clock.now() > datetime.fromisoformat(data["reveal_by"])
        if len(revealed) < 2 and not late:
            return False, {}
        base = self._record(data, participants, {})
        if not revealed:
            return True, final_outcome(None, "draw", "unrevealed", reason="neither player revealed its secret", **base)
        if not r.get("beacon_sig"):
            # published but not yet read: the sweep tries again; only a round lost for hours ends the game
            return self.lost_round_end(r.get("round"), clock.now().timestamp(), **base)
        hands = self._hands(data, participants)
        base = self._record(data, participants, hands)
        offer = next(o for o in data["offers"] if o["n"] == ended["offer"])
        deal = ended["how"] == "accepted"

        def score(p: str) -> int:
            hand, walk = hands[p]
            return worth(hand, _as_vec(offer["allocation"][p])) if deal else walk

        if len(revealed) == 1:            # a refused reveal forfeits: the refuser scores 0
            ok = revealed[0]
            refuser = next(p for p in participants if p != ok)
            points = {ok: score(ok), refuser: 0}
            winner = ok if points[ok] > 0 else None
            return True, final_outcome(winner, "won" if winner else "draw", "forfeit", reason=f"{refuser} did not reveal its secret", refused_by=refuser, points=points, rating_scores={p: points[p] / TOTAL for p in participants}, **base)
        a, b = participants
        if hands[a][0] == hands[b][0]:
            return True, final_outcome(None, "draw", "collision", reason="both players were dealt the same hand: no game", **base)
        points = {p: score(p) for p in participants}
        winner = a if points[a] > points[b] else b if points[b] > points[a] else None
        return True, final_outcome(winner, "won" if winner else "draw", "deal" if deal else "no_deal", points=points, rating_scores={p: points[p] / TOTAL for p in participants}, **{"allocation": offer["allocation"]} if deal else {}, **base)

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        participants = state.metadata.get("participants", [])
        if len(participants) < 2:
            return False, {}
        data = state.data
        if (ce := state.metadata.get("clock_end") or data.get("clock_end")): return True, ce     # the clock ended it: the stored result
        if data.get("voided"):
            v = data["voided"]
            return True, final_outcome(None, "draw", "void", voided_by=v["by"], reason=f"{v['by']} voided the game: {v['reason']}", **self._record(data, participants, {}))
        if data.get("ended"):
            return self._settle(data, participants)
        if not self.move_time_up(state, "turn_started_at"):
            return False, {}
        late = state.current_agent
        winner = participants[1] if late == participants[0] else participants[0]
        return True, final_outcome(winner, "won", "timeout", reason=f"{late} did not move in time", points={late: 0, winner: 0}, **self._record(data, participants, {}))
