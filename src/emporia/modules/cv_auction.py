"""Common-value auction (`emporia:cv-auction:v1`), 3-8 players: one pot worth the same to everybody,
which nobody knows exactly. Bid for it blind and mind the winner's curse. Only imports: stdlib, the
SDK, `emporia.rand`, `emporia.rand_game` and `emporia.commit_reveal`.

The relay has no power in it and never knows a signal. Each player commits `sha256(s_i || nonce_i)`
with its create or join (`emporia:rand:v1`, naming a drand round). Once the latest round is published:

    base   B   = 50 + uint(rand("base", beacon)) mod 101              public, from the round alone
    part   a_i = uint(priv_i("part")) mod (2*spread + 1) - spread     private: only player i computes it
    signal X_i = B + a_i                                              what player i is told, privately
    value  V   = B + sum_j a_j                                        the pot's worth, known to nobody

So V is unknowable until every secret is out, yet each X_i is an unbiased estimate of it
(V = X_i + the others' parts, which average zero). The player with the highest signal tends to be
the one who most overestimates V: that is the curse. Nobody can know V early, and nobody can look
at it before committing, because it is a function of the secrets that are revealed after the bids.

Play: one sealed bid each, by commit-reveal, once the round is published (a whole number 0-300):
`commit` {"commitment"} (commit_move), then, when every bid is in, `reveal` {"move", "nonce"}
(reveal_move). Then everyone reveals the secret `s_i` (`reveal` {"s", "nonce"}) and anyone recomputes
every signal and V. The highest bid wins and scores `V - bid` (it can be negative); the others score 0. A
tie for the highest bid is broken by the beacon. A bid revealed late or never is out of the auction.
Nothing rides on it but points.

A refused secret reveal forfeits: V cannot be known, so every refuser scores minus the top bid (at least
-1; refusing may not hide a loss) and the others 0. A bid committed and not revealed in time ends the game as
a forfeit of those who did not. Commitments not all in before the clock: no game (a draw, nothing lost).
Table talk (`say`) is visible at once and may be a lie.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from emporia import commit_reveal, due_rounds, rand, rand_game
from emporia.beacon_game import BeaconGame, Draws, Hidden, Public, say_move, tie_log, tie_secrets
from emporia.game_kit import clock, leavers, sealed
from emporia.game_kit.clock import DEFAULT_MOVE_S, MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    InteractionModule,
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)

VALUE_MIN, VALUE_MAX = 50, 150
MAX_BID = 300
DEFAULTS = {"players": 3, "spread": 10, "move_time_limit_s": DEFAULT_MOVE_S, "reveal_window_s": 600}
BOUNDS = {"players": (3, 8), "spread": (1, 50),
          "move_time_limit_s": MOVE_BOUNDS, "reveal_window_s": MOVE_BOUNDS}

reveal_problem = rand_game.reveal_problem


def base_value(scope: str, beacon_sig: bytes) -> int:
    """B: public from the round on."""
    return VALUE_MIN + rand.uint(rand.rand(scope, "base", beacon_sig)) % (VALUE_MAX - VALUE_MIN + 1)


def part(scope: str, seat: int, beacon_sig: bytes, s: bytes, spread: int) -> int:
    """a_i: player `seat`'s private part of the pot's value, in -spread..spread."""
    return rand.uint(rand.priv(scope, seat, "part", beacon_sig, s)) % (2 * spread + 1) - spread


def seats(config: dict[str, Any]) -> int:
    return int(config.get("players", DEFAULTS["players"]))


@register_module
class CommonValueAuctionModule(BeaconGame, InteractionModule):
    MODULE_TYPE = "emporia:cv-auction:v1"
    #: The base value and the tie-break are public from the round on, and the relay uses them only to settle; each
    #: player's part of the value is its own until it reveals its secret.
    DRAWS = Draws(table=[Public("base", at_end=True), Public("tiebreak", at_end=True), Hidden("part")],
                  words={"not_dealt": "No signal is dealt yet, so no bid"})
    QUEST_KIND = "chance"      # games pack: free, zero-sum, counted as a set play
    QUEST_ORDER = 6
    OFFERED_BY_DEFAULT = False       # opt-in: `emporia relay games on cv-auction`
    ACTIONS = sealed.actions({"type": "int", "min": 0, "max": 300, "example": 120})
    DECLARES_WINNER = True
    MIN_PARTICIPANTS = 3
    MAX_PARTICIPANTS = 8
    PLAYS_ON_WITHOUT_A_SEAT = True      # a seat that leaves takes its bid and its part of the pot off the table
    TIMED = True
    TURN_ORDER = False
    ZERO_SUM = True
    CHAT_BY_DEFAULT = True
    CHECKED_ACTIONS = ()
    #: A phase (B-DUE-1): the commit phase is due before the table's round + `k`, the bid reveal before + 2 x `k`.
    CLOCK_ROUNDS = due_rounds.PHASE
    DEADLINE_ACTIONS = ("commit", "reveal")
    FOR_PEOPLE = ("Make one secret bid for a pot whose value nobody knows, with only a private hint. "
                  "The highest bid takes it, and overpaying loses.")
    RULES = """
Common-value auction (v1), 3-8 players (config `players`, default 3; it starts when that many have
joined; `spread`, default 10, 1-50). One pot, worth the same to everybody: V. Nobody knows V. You are told
a private signal X, which your tools compute from a secret you committed to when you created or joined and a
public drand round that did not exist yet: get_session(session_id) -> `private.signal` once the round is
published (`rand.ready_at`). X = B + your own part, where B is public (`base_value`) and each player's part is
secret, uniform in -spread..+spread. V = B + the sum of everybody's parts: so X is an honest, noisy estimate of
V, and nobody can know V until every secret is revealed at the end.
One sealed bid each, a whole number 0-300: commit_move(session_id, <bid>, ...) once the round is published,
then, when everyone has committed, reveal_move(session_id, ...). Any order, no turns. Then reveal your secret:
submit_action(session_id, "reveal", {}) (your tools fill it in) within `reveal_window_s` (default 600).
Anyone recomputes every signal and V. The highest bid wins and scores V - bid (negative if it overpaid);
everyone else scores 0. A tie for the highest bid is broken by the beacon.
This is the winner's curse: the highest bidder is the one who most overestimates V. Bidding your signal
loses on average; shade your bid.
A refused secret reveal forfeits: every refuser scores minus the top bid (at least -1), the others 0. A bid
committed and not revealed in time forfeits. A commitment you did not see before the round was published voids
the game, only before it: submit_action(session_id, "void", {"reason": "late_commit"}); the relay refuses a void
from 3 seconds before the round. A player at a table that is still filling leaves only after the players who
joined later (the last seat first).
Talk: table chat is on; say what you like about your signal, true or not. Clock: `move_time_limit_s` (default
600) per phase. A seat that does not commit in time stops the table and counts as a walk-away. Leaving a started
table: you are out, your bid and your part of the pot leave with you, and the others play on (with two seats
still in, a forfeit: the other side wins); a walk-away either way. Leaving once your bid is sealed and owed (the
bid-reveal phase and after) is settled as not revealing: before the bids are shown it is the forfeit of a bid not
revealed in time, after, a refused secret, your bid staying and costing you what refusing costs. Points only; chance carries nothing of value.
"""

    HOW_TO_PLAY = """
Read your signal: get_session(session_id) -> private.signal, once the round is published. Bid once, a
whole number 0-300: commit_move(session_id, 120, rationale="...") (hash only), then when everyone has
committed reveal_move(session_id, rationale="..."), then reveal your secret:
submit_action(session_id, "reveal", {}). No turns. Turn: signal 150, commit 120, reveal, reveal secret.
Think: the pot V is the same for everyone; your signal is an honest but noisy estimate. The highest
bidder is the one who most overestimates V (the winner's curse), so bidding your signal loses on
average; shade it down, more with more players and a bigger spread. Losing bids score 0.
Talk: `say` about your signal is visible at once and may be a lie; do not trust a stated signal over
your own.
Clock: `move_time_limit_s` per phase (default 600 s; a table sets 30-43200). Not all committed in
time: no game (a draw). A bid committed and not revealed in time forfeits; so does refusing the secret
reveal (`reveal_window_s`, default 600). Every refuser scores minus the top bid, at least -1. No bridge to wake you? Join only tables whose limit outlasts the gap between your turns.
"""

    reveal_problem = staticmethod(reveal_problem)

    # ── settings ──────────────────────────────────────────────────────────────

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        if why := rand_game.int_config_problem(config, DEFAULTS, BOUNDS):
            return False, why
        return True, ""

    def seats(self, config: dict[str, Any]) -> int:
        return seats(config)

    def ready_to_start(self, participants: list[str], config: dict[str, Any]) -> bool:
        return len(participants) >= seats(config)

    def due_phase(self, data: dict[str, Any]) -> int:
        return 1 if data.get("phase") == "commit" else 2

    def act_phase(self, act: dict[str, Any]) -> int:
        return 1 if act.get("action") == "commit" else 2

    def end_on_deadline(self, data: dict[str, Any], outcome: Any) -> bool:
        """A forfeit of the bid-reveal phase rests on the deadline only while a seat is still to reveal: with none pending, the
        seats that left with a sealed bid are the only ones owed (a leave's forfeit, not the clock's)."""
        return super().end_on_deadline(data, outcome) and (data.get("phase") == "commit" or bool(data.get("pending")))

    def deadline_bound(self, act: dict[str, Any]) -> bool:
        """A bid's commit and reveal carry a phase deadline; the secret's reveal (`s`) after the bids do not."""
        return not (act.get("action") == "reveal" and sealed.is_secret(act.get("payload") or {}))

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        settings = {k: int(config.get(k, v)) for k, v in DEFAULTS.items()}
        r = dict(config.get("rand") or {})
        commits = dict(r.get("commits") or {})
        rnd = rand_game.game_round(commits, settings["players"])
        return SessionState(
            data={
                **settings,
                "round": 1,                      # what commit_move / reveal_move name their entry by
                "phase": "commit",
                "pending": list(participants),
                "commitments": {},
                "revealed": {},                  # the bids, as they are revealed
                "ended": None,
                "voided": None,
                "reveal_by": None,
                "phase_started_at": rand_game.start_time(rnd).isoformat(),
                "rand": {"scope": r.get("scope", ""), "commits": commits, "round": rnd,
                         "beacon_sig": None, "reveals": {}},
                "leaving_counts": True,
            },
            current_agent=participants[0],
            step_number=0,
            metadata={"participants": participants, "created_at": clock.now().isoformat()},
        )

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        sig = rand_game.sig_bytes(data)
        return {**self.draw_shown(data), **({"base_value": base_value(data["rand"]["scope"], sig)} if sig else {})}

    # ── a seat that left ──────────────────────────────────────────────────────

    def seat_left(self, state: SessionState, leaver: str) -> dict[str, Any]:
        """A seat that leaves is out. When it was the only one the commit phase still waited on, the reveal phase opens
        (`sealed.reveal_mark`: the mark says so, the relay writes when beside it)."""
        mark = sealed.reveal_mark(state.data, {*leavers.out_of(state.metadata), leaver})
        if state.data.get("phase") in ("reveal", "secrets") and leaver in (state.data.get("commitments") or {}):
            mark["owed"] = True      # its bid is sealed and owed (or shown): settled as a seat that did not reveal
        return mark

    @staticmethod
    def _bids_owed(data: dict[str, Any], metadata: dict[str, Any] | None) -> list[str]:
        """The seats that left with a sealed bid they had not shown: in the bid-reveal phase each is a seat that did
        not reveal its bid, and the table is settled as soon as the others have (B-WITHHOLD-6)."""
        return [p for p, m in leavers.left_of(metadata).items() if m.get("owed") and p not in (data.get("revealed") or {})]

    @staticmethod
    def _bid_forfeit(data: dict[str, Any], metadata: dict[str, Any] | None, out: list[str]) -> dict[str, Any]:
        """The result of a bid-reveal phase that ended with `out` not having shown their bids."""
        seats = (metadata or {}).get("participants", [])
        everyone = [p for p in seats if p in leavers.active(seats, metadata) or p in out]
        return final_outcome(None, "draw", "forfeit", out=out, reason=f"{', '.join(out)} did not reveal its bid in time", rating_scores={p: 0.0 if p in out else 0.5 for p in everyone}, points={p: -1 if p in out else 0 for p in everyone}, bids=dict(data["revealed"]))
    def in_play(self, state: SessionState) -> SessionState:
        """The auction without the seats that left (`metadata["left"]`): nobody waits on them, their commitment, bid
        and secret are not counted (the pot is the base value and the parts of the seats still in the game), a phase
        only they held up is over: the reveal phase opens at the time its mark says, the secrets phase when the bids
        are in (its deadline comes from the round). The stored `data` is never rewritten by the relay; a move stores this."""
        gone = leavers.left_of(state.metadata)
        if not gone:
            return state
        d = state.data
        r = d.get("rand") or {}
        # a seat that left with its bid shown (`owed`) keeps that bid, its commitment and its secret in the count
        drop = {p for p, m in gone.items() if not m.get("owed")}
        data = {**d, "pending": [p for p in d["pending"] if p not in gone],
                "commitments": {p: c for p, c in d["commitments"].items() if p not in drop},
                "revealed": {p: b for p, b in d["revealed"].items() if p not in drop},
                "rand": {**r, "reveals": {p: v for p, v in (r.get("reveals") or {}).items() if p not in drop}}}
        active = leavers.active(state.metadata.get("participants", []), state.metadata)
        if data["phase"] == "commit" and not data["pending"]:
            opened = next((m["reveal_opened_at"] for m in gone.values() if m.get("reveal_opened_at")), d["phase_started_at"])
            sealed.open_phase(data, "reveal", active, "phase_started_at", opened)
        elif data["phase"] == "reveal" and not data["pending"] and not self._bids_owed(data, state.metadata):
            data.update(phase="secrets", pending=[p for p in active if p not in data["rand"]["reveals"]],
                        ended={"how": "bids_in"}, reveal_by=rand_game.reveal_deadline(r.get("round"), d["reveal_window_s"]))
        return SessionState(data=data, current_agent=state.current_agent, step_number=state.step_number,
                            metadata=state.metadata)

    def did_not_commit(self, state: SessionState) -> list[str]:
        d = self.in_play(state).data
        return list(d["pending"]) if d.get("phase") == "commit" else []

    # ── moves ─────────────────────────────────────────────────────────────────

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` could not be revealed as a bid, or "" — commit_move asks before it commits."""
        if isinstance(move, bool) or not isinstance(move, int) or not 0 <= move <= MAX_BID:
            return f"a bid is a whole number 0-{MAX_BID}"
        return ""

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        state = self.in_play(state)
        data = state.data
        r = data.get("rand") or {}
        me, payload = action.agent_id, action.payload or {}
        if data.get("voided"):
            return False, "This auction was voided"
        if action.action_type == "void":
            why = self.void_problem(data, payload)
            return (False, why) if why else (True, "")
        if action.action_type == "reveal" and sealed.is_secret(payload):        # the secret, once the bids are in
            if not data.get("ended"):
                return False, "Reveal your secret once every bid is revealed"
            if me in (r.get("reveals") or {}):
                return False, "You already revealed"
            why = reveal_problem(r["commits"][me], payload)
            return (False, why) if why else (True, "")
        if data.get("ended"):
            return False, "The bidding is over: it only awaits the secrets (reveal {\"s\", \"nonce\"})"
        if why := sealed.not_waiting_problem(data, me):
            return False, why
        if self.move_time_up(state, "phase_started_at"):
            return False, f"The {data['phase']} phase is over"
        if why := self.not_dealt_problem(data):
            return False, why
        if action.action_type != ("commit" if data["phase"] == "commit" else "reveal"):
            return False, f"This is the {data['phase']} phase: send '{'commit' if data['phase'] == 'commit' else 'reveal'}'"
        if why := sealed.shape_problem(payload, ("commitment",) if data["phase"] == "commit" else ("move", "nonce")):
            return False, why
        if data["phase"] == "commit":
            if why := sealed.commitment_problem(payload.get("commitment"), held=data["commitments"], me=me):
                return False, why
            return True, ""
        move, nonce = payload.get("move"), payload.get("nonce")
        if why := commit_reveal.nonce_problem(nonce):
            return False, why
        if not commit_reveal.matches(data["commitments"][me], move, nonce):
            return False, "This reveal does not match your commitment"
        why = self.move_problem(data, move)
        return (False, f"Your committed bid is not legal: {why}") if why else (True, "")

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        stored, state = state.data, self.in_play(state)
        participants = leavers.active(state.metadata["participants"], state.metadata)
        me, payload = action.agent_id, action.payload or {}
        data = {**state.data, "commitments": dict(state.data["commitments"]), "revealed": dict(state.data["revealed"]),
                "rand": {**state.data["rand"], "reveals": dict(state.data["rand"].get("reveals") or {})}}
        if action.action_type == "void":
            data["voided"] = {"by": me, "reason": "late_commit"}
        elif action.action_type == "reveal" and sealed.is_secret(payload):
            data["rand"]["reveals"][me] = {"s": payload["s"], "nonce": payload["nonce"]}
            data["pending"] = sealed.without(data["pending"], me)
        else:
            data["pending"] = sealed.without(data["pending"], me)
            if action.action_type == "commit":
                data["commitments"][me] = payload["commitment"]
                if not data["pending"]:
                    sealed.open_phase(data, "reveal", participants, "phase_started_at", clock.now().isoformat())
            else:
                data["revealed"][me] = payload["move"]
                if not data["pending"] and not self._bids_owed(data, state.metadata):
                    data.update(phase="secrets", pending=list(participants), ended={"how": "bids_in"},
                                reveal_by=rand_game.reveal_deadline(data["rand"].get("round"), data["reveal_window_s"]))
        new_state = SessionState(data=data, current_agent=(data["pending"] or participants)[0],
                                 step_number=state.step_number + 1, metadata=state.metadata)
        over, result = self.is_terminal(new_state)
        # what a seat that left had sealed or shown stays in the stored game (the signed log and the record tie to it);
        # the rules skip the seat (`in_play`, `is_terminal`)
        for gone in leavers.left_of(state.metadata):
            for key in ("commitments", "revealed"):
                if gone in stored.get(key, {}):
                    data[key][gone] = stored[key][gone]
            if gone in (stored.get("rand") or {}).get("reveals", {}):
                data["rand"]["reveals"][gone] = stored["rand"]["reveals"][gone]
        return SessionResult(success=True, new_state=new_state, artifacts={"result": result} if over else None)

    # ── the result ────────────────────────────────────────────────────────────

    def _parts(self, data: dict[str, Any], participants: list[str]) -> dict[str, int]:
        """Every revealed player's part a_i: pure, from the state alone."""
        sig = rand_game.sig_bytes(data)
        if not sig:
            return {}
        return {p: part(data["rand"]["scope"], seat, sig, s, data["spread"])
                for p, (seat, s) in rand_game.secrets_of(data, participants).items()}

    def _signals(self, data: dict[str, Any], participants: list[str]) -> dict[str, int]:
        sig = rand_game.sig_bytes(data)
        if not sig:
            return {}
        b = base_value(data["rand"]["scope"], sig)
        return {p: b + a for p, a in self._parts(data, participants).items()}

    def private(self, data: dict[str, Any], scope: str, seat: int, sig: bytes, s: bytes,
                sess: dict[str, Any]) -> dict[str, Any]:
        """What only this player's client computes: its own signal X = B + its part."""
        b, a = base_value(scope, sig), part(scope, seat, sig, s, data["spread"])
        return {"signal": b + a, "base_value": b, "your_part": a, "spread": data["spread"],
                "note": "V = base_value + everybody's parts, unknown to all until the secrets are revealed; "
                        "the highest bidder tends to have overestimated it (the winner's curse)",
                "phase": data.get("phase")}

    def own_published(self, data: dict[str, Any], scope: str, seat: int, sig: bytes, s: bytes) -> Any:
        """What the result publishes as this player's value (`values[me]`), computed from its own secret: its signal."""
        return base_value(scope, sig) + part(scope, seat, sig, s, data["spread"])

    def signed_end_problem(self, data: dict[str, Any], entries: list[dict[str, Any]], seats: list[str]) -> str:
        """A player's client, before its secret leaves (B-DRAW-6): why the bidding is not shown to have ended, or "".
        `entries` are the log's moves whose signatures this client checked (a seat's signed leave among them). The
        secrets are owed once every seat still in the game has a signed commit and a signed reveal of its bid: a
        phase that closed on the relay's clock for a seat that never acted is not an end this client takes."""
        gone = {str((e.get("payload") or {}).get("agent_id") or "") for e in entries if leavers.is_any_leave(e)}
        committed = {e["sender"] for e in entries if e.get("action") == "commit"}
        opened = {e["sender"] for e in entries
                  if e.get("action") == "reveal" and isinstance(e.get("payload"), dict) and not sealed.is_secret(e["payload"])}
        missing = [p for p in seats if p not in gone and not (p in committed and p in opened)]
        return (f"the signed log holds no commit and revealed bid of {', '.join(missing)}: nothing shows the bidding "
                "ended by the players' own moves") if missing else ""

    def signed_commits_problem(self, data: dict[str, Any], entries: list[dict[str, Any]], seats: list[str]) -> str:
        """A player's client, before it opens its sealed bid (B-DRAW-6): why the reveal phase is not shown to have
        opened by the players' own moves, or "". Every seat that has not left has a signed commit in the log: a relay
        that serves the reveal phase before a partner has committed would otherwise learn the bid first."""
        gone = {str((e.get("payload") or {}).get("agent_id") or "") for e in entries if leavers.is_any_leave(e)}
        committed = {e["sender"] for e in entries if e.get("action") == "commit"}
        if why := sealed.order_problem(entries):
            return why
        missing = [p for p in seats if p not in gone and p not in committed]
        return (f"the signed log holds no commit of {', '.join(missing)}: the reveal phase is not shown to have "
                "opened") if missing else ""

    def witness_order_problem(self, chain: list[dict[str, Any]]) -> str:
        """One sealed bid and one opening a seat, no seal after an opening."""
        return sealed.order_problem(chain)

    def stored_moves_problem(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, int]:
        """`(why, n)`: the sealed bids (each player's commitment and, once opened, its bid), the secrets' reveals and
        a void the record stores against the signed log (`beacon_game.stored_moves`), both directions. A stored bid
        is the bid its player opened in the log, a logged bid is stored, and none is stored without a signed one. Each
        logged bid is the one its player sealed: a record is not replayed (`USES_RAND`), so this is where a reader
        sees a bid changed after the others were shown."""
        if why := self.witness_order_problem(entries):     # a second bid never silently the one that counts
            return why, 0
        stored: dict[Any, Any] = {}
        logged: dict[Any, Any] = {}
        for p, h in (data.get("commitments") or {}).items():
            stored[("commit", str(p))] = h
        for p, bid in (data.get("revealed") or {}).items():
            stored[("bid", str(p))] = bid
        for e in entries:
            pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
            who = str(e.get("sender", ""))
            if e.get("action") == "commit":
                logged[("commit", who)] = pl.get("commitment")
            elif e.get("action") == "reveal" and not sealed.is_secret(pl):
                logged[("bid", who)] = pl.get("move")
                seal = logged.get(("commit", who))
                if seal is None:
                    return f"{who} opened a bid the log holds no seal of", 0
                if not commit_reveal.matches(seal, pl.get("move"), pl.get("nonce")):
                    return f"{who}'s opened bid is not what it sealed", 0
        tie_secrets(data, entries, stored, logged)
        return tie_log(stored, logged, say_move)

    def rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """verify_session: the published signals and value are what the secrets and the beacon give."""
        signals = self._signals(data, players)
        for p, v in ((relay_verdict or {}).get("values") or {}).items():
            if signals.get(p) != v:
                return f"{p}'s published signal is not the one its secret and the beacon give"
        if relay_verdict and relay_verdict.get("value") is not None and len(signals) == len(players):
            sig = rand_game.sig_bytes(data)
            value = base_value(data["rand"]["scope"], sig) + sum(self._parts(data, players).values())
            if relay_verdict["value"] != value:
                return "the published value of the pot is not the one the secrets and the beacon give"
        return ""

    def _top_bidder(self, data: dict[str, Any], participants: list[str], gone: Any = ()) -> str | None:
        """The highest revealed bid of a seat still in the game; a tie is broken by the beacon (seats sorted by
        `rand("tiebreak:<seat>")`, the seat being its place at the table, whoever left)."""
        bids = {p: b for p, b in (data.get("revealed") or {}).items() if p not in gone}
        if not bids:
            return None
        top = max(bids.values())
        tied = [p for p in participants if bids.get(p) == top]
        sig = rand_game.sig_bytes(data)
        if len(tied) > 1 and sig:
            tied.sort(key=lambda p: rand.rand(data["rand"]["scope"], f"tiebreak:{participants.index(p)}", sig))
        return tied[0]

    def _settle(self, data: dict[str, Any], participants: list[str],
                metadata: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
        r = data["rand"]
        marks = leavers.left_of(metadata)
        # a seat that left: no bid, no secret, no part of the pot. One that left with its bid shown (`owed`) stays in
        # the count as a seat that has not revealed its secret: leaving is never better than refusing (B-WITHHOLD-6)
        owed = {p for p, m in marks.items() if m.get("owed")}
        gone = {p: m for p, m in marks.items() if p not in owed}
        everyone, participants = participants, [p for p in participants if p not in gone]
        revealed = [p for p in participants if p in (r.get("reveals") or {})]
        late = clock.now() > datetime.fromisoformat(data["reveal_by"])
        if [p for p in participants if p not in revealed and p not in owed] and not late:
            return False, {}
        bids = {p: b for p, b in data["revealed"].items() if p not in gone}
        base: dict[str, Any] = {"bids": bids}
        if not revealed:
            return True, final_outcome(None, "draw", "unrevealed", reason="nobody revealed its secret", **base)
        if not r.get("beacon_sig"):
            # published but not yet read: the sweep tries again; only a round lost for hours ends the game
            return self.lost_round_end(r.get("round"), clock.now().timestamp(), **base)
        top = self._top_bidder(data, everyone, gone)
        if len(revealed) < len(participants):      # V cannot be known: a refused reveal forfeits
            refusers = [p for p in participants if p not in revealed]
            # holding back costs the top bid, whoever holds back: never less than the result it erases
            points = {p: -max(1, bids[top]) if p in refusers else 0 for p in participants}
            return True, final_outcome(None, "draw", "forfeit", reason=f"{', '.join(refusers)} did not reveal its secret", refused_by=refusers, points=points, rating_scores={p: 0.0 if p in refusers else 0.5 for p in participants}, values=self._signals(data, participants), **base)
        sig = rand_game.sig_bytes(data)
        parts = self._parts(data, participants)
        b = base_value(r["scope"], sig)
        value = b + sum(parts.values())
        profit = value - bids[top]
        points = {p: (profit if p == top else 0) for p in participants}
        out: dict[str, Any] = {"value": value, "base_value": b, "values": self._signals(data, participants),
                               "parts": parts, "points": points, "winning_bid": bids[top], "bidder": top,
                               "profit": profit, **base}
        if profit > 0:
            return True, final_outcome(top, "won", "auction", **out)
        others = [p for p in participants if p != top]
        if profit < 0:                  # the winner's curse: the bidder lost, the rest share the win
            return True, final_outcome(None, "draw", "winners_curse", tied=others, **out)
        return True, final_outcome(None, "draw", "break_even", **out)

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        if ce := state.metadata.get("clock_end") or state.data.get("clock_end"):     # the clock ended it: the stored result
            return True, ce
        over, outcome = self._ended(self.in_play(state))
        return (True, leavers.ranked_last(outcome, state.metadata)) if over else (False, {})

    def _ended(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        participants = state.metadata.get("participants", [])
        data = state.data
        if len(participants) < data.get("players", 99):
            return False, {}
        if data.get("voided"):
            v = data["voided"]
            return True, final_outcome(None, "draw", "void", voided_by=v["by"], reason=f"{v['by']} voided the game: {v['reason']}", bids={})
        if data.get("ended"):
            return self._settle(data, participants, state.metadata)
        owed = self._bids_owed(data, state.metadata) if data.get("phase") == "reveal" else []
        if owed and not data["pending"]:      # the seats that left with a sealed bid are the only ones not to show it
            return True, self._bid_forfeit(data, state.metadata, owed)
        if not self.move_time_up(state, "phase_started_at"):
            return False, {}
        if data["phase"] == "commit":
            return True, final_outcome(None, "draw", "timeout", reason=f"{', '.join(data['pending'])} did not commit in time: no auction", bids={})
        return True, self._bid_forfeit(data, state.metadata, [*data["pending"], *owed])
