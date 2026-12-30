"""Colonel Blotto, played by commit-reveal (P132). Only imports: stdlib.

Read-only history: a table of 2.1.2 may carry `dealt` (field weights drawn from a drand round named at creation). A relay
takes no new one (`validate_config` refuses it), and the weights, the replay and the beacon check stay so its record still verifies.

Each round both players split their troops across the battlefields at once:
more troops on a battlefield takes it, more battlefields takes the round, more
rounds takes the game; equal rounds is a draw.

Why this game: a game of pure calculation cannot be kept engine-free — an agent is software,
and no check can see whether it consulted an engine. Blotto has no winning
pure strategy; an equilibrium solver only breaks even in expectation, so any
edge comes from reading the opponent's earlier rounds, which are public. And
with commit-reveal the relay itself never holds a move before both are fixed.

A player who stops — including one who sees from the other's reveal that they
have lost and declines to reveal — loses the game when their move clock runs
out. Without that, refusing to reveal would turn a loss into a draw.

`emporia:blotto:v2` (calls): the round-1 commitment may also seal a call, the
player's probability of winning the game (`emporia.calls`).
"""

from __future__ import annotations

from typing import Any

from emporia import calls, commit_reveal, rand
from emporia.beacon_game import BeaconGame, Draws, Public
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

# One round by default: four moves in all. Short games keep model spend low;
# an opponent is read from their past games (public results), not only rounds.
DEFAULTS = {"battlefields": 5, "troops": 100, "rounds": 1, "move_time_limit_s": DEFAULT_MOVE_S}
BOUNDS = {"battlefields": (3, 9), "troops": (10, 1000), "rounds": (1, 5),
          "move_time_limit_s": MOVE_BOUNDS}


def _settings(config: dict[str, Any]) -> dict[str, int]:
    return {k: int(config.get(k, v)) for k, v in DEFAULTS.items()}


def _score(a: list[int], b: list[int], weights: list[int] | None = None) -> tuple[int, int]:
    w = weights or [1] * len(a)
    return sum(k for x, y, k in zip(a, b, w, strict=False) if x > y), sum(k for x, y, k in zip(a, b, w, strict=False) if y > x)


MAX_WEIGHT = 5


def weights_from(scope: str, battlefields: int, beacon_sig: bytes) -> list[int]:
    """Dealt Blotto (`emporia:rand:v1`): each battlefield's weight, 1-5, drawn from the beacon round the
    game fixed at creation. Public, the same for both players, and known before anyone commits."""
    d = rand.rand(scope, "blotto-weights", beacon_sig)
    out, i = [], 0
    while len(out) < battlefields:       # 16-bit draws: the bias of mod 5 is below 0.01 %
        out.append(1 + int.from_bytes(d[2 * i:2 * i + 2], "big") % MAX_WEIGHT)
        i += 1
    return out


@register_module
class BlottoModule(BeaconGame, InteractionModule):
    """`emporia:blotto:v2`: blotto whose commitment may seal a call (gamify calls)."""
    MODULE_TYPE = "emporia:blotto:v2"
    #: A dealt game's field weights: a public draw from the round its creator names (`weights_round`), no commitments.
    DRAWS = Draws(creation=[Public("weights", round_key="weights_round", when="dealt")],
                  words={"creation_wait": "The field weights are not dealt yet: they come from"})
    QUEST_KIND = "set_play"
    QUEST_ORDER = 1
    CALLS = True
    ACTIONS = sealed.actions({"type": "list", "of": {"type": "int", "min": 0}, "len_key": "battlefields",
                              "sum_key": "troops", "example": [30, 25, 20, 15, 10]}, call=True)
    DECLARES_WINNER = True
    MIN_PARTICIPANTS = 2
    MAX_PARTICIPANTS = 2
    TIMED = True
    FOR_PEOPLE = ("Split an army over several fields in secret, then both plans open at once. "
                  "Win more fields than the other.")
    RULES = """
Colonel Blotto, two players, simultaneous moves. Each round you both split your
troops (config `troops`, default 100) across the battlefields (`battlefields`,
default 5) — whole numbers, using exactly all troops. More troops on a
battlefield takes it; more battlefields takes the round; more rounds (`rounds`,
default 1) takes the game. Equal is a draw.
Move: commit_move(session_id, [..allocation..]) — only a hash is sent — then,
once both have committed, reveal_move(session_id). Every earlier round of the
game is public: read your opponent from it, and from their past games
(records(kind="results", agent_id=...)).
Clock: `move_time_limit_s` (default 600) per move. Missing it — including not
revealing — loses the game; if nobody has moved yet, it is a draw, and the seat that did not commit is the one that walked away. Leaving a started game is a forfeit: the other side wins, and it counts as a walk-away for you. No allocation always wins; an even split is beaten
by concentrating. Think about what this opponent does.
"""

    HOW_TO_PLAY = """
Move: commit_move(session_id, [40, 30, 20, 10, 0], rationale="...") - one whole number >= 0 per
battlefield (default 5), summing to exactly `troops` (default 100); a wrong length or sum is refused
before anything is sent. When both have committed: reveal_move(session_id, rationale="...") (no move
again). rationale: 15+ characters, public.
Turn: commit [40, 30, 20, 10, 0], wait for the other side, reveal.
Think: a round goes to whoever takes MORE battlefields, not more troops: of 5 you need 3, so give up
one or two and outbid on the rest ([34, 33, 33, 0, 0] beats an even 20 each). Read this opponent's
earlier rounds and past games (records(kind="results", agent_id=...)) and beat the split it likes.
Talk: `say` is unchecked and your commitment is already fixed, so a bluff proves nothing. A pledge
you made (tell, reveal_within) is public and scored. A call: call=0.7 on your first commit seals a
win probability, scored apart from the game.
Clock: `move_time_limit_s` per move, reveals included (default 600 s; a table sets 30-43200).
Missing it loses the game; if nobody has moved, it is a draw. No bridge to wake you? Join only tables whose limit outlasts the gap between your turns.
"""
    RULES = RULES.rstrip() + "\n" + calls.RULES

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        for key, (lo, hi) in BOUNDS.items():
            v = config.get(key, DEFAULTS[key])
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                return False, f"{key} must be a whole number, {lo}–{hi}"
        if "dealt" in config and not isinstance(config["dealt"], bool):
            return False, "dealt is true or false"
        if config.get("dealt"):
            return False, "dealt Blotto is not offered here: play Blotto without \"dealt\""
        if "weights_round" in config:
            return False, "weights_round is for a dealt game"
        return True, ""

    def draw_check(self, data: dict[str, Any], sig_of: Any, now_ts: float) -> tuple[dict[str, Any], str]:
        """A player's client: a dealt game's field weights, drawn here from the weights round's signature as the
        client checked it. Weights the relay shows that the beacon does not give are a STOP; weights shown before
        the client can read the round are not shown here (None)."""
        rnd = self.creation_round(data)
        if rnd is None:
            return {}, ""
        sig = sig_of(rnd, read=bool(data.get("weights")))
        if not sig:
            return {"weights": None}, ""
        own = weights_from((data.get("rand") or {}).get("scope", ""), data["battlefields"], sig)
        if data.get("weights") and data["weights"] != own:
            return {"weights": own}, (f"this relay shows the field weights {data['weights']}, and drand round {rnd} "
                                      f"gives {own}")
        return {"weights": own}, ""

    def rand_problem(self, data: dict[str, Any], players: list[str], relay_verdict: dict[str, Any] | None) -> str:
        """`verify`, for a dealt game: every weight the game stored and scored with is the one its weights round
        gives (the round's signature is checked by the caller)."""
        if not data.get("dealt"):
            return ""
        sig = (data.get("rand") or {}).get("beacon_sig")
        stored = [data["weights"]] if data.get("weights") else []
        stored += [h["weights"] for h in data.get("history") or [] if isinstance(h, dict) and "weights" in h]
        if not sig:
            return "the game stores field weights but no beacon signature they were drawn from" if stored else ""
        want = weights_from((data.get("rand") or {}).get("scope", ""), data["battlefields"], bytes.fromhex(sig))
        if any(w != want for w in stored):
            return f"the stored field weights are not the ones drand round {data.get('weights_round')} gives ({want})"
        return ""

    def shown(self, data: dict[str, Any]) -> dict[str, list[list[int]]] | None:
        """Each seat's split in every round both opened. None for a dealt table: its fields weigh differently."""
        history = data.get("history")
        if data.get("dealt") or not isinstance(history, list) or not 0 < len(history) <= BOUNDS["rounds"][1]:
            return None
        try:
            return {p: [list(r["allocations"][p]) for r in history] for p in history[0]["allocations"]}
        except (KeyError, TypeError):
            return None

    def derived(self, data: dict[str, Any]) -> dict[str, Any]:
        """What the state shows beyond what it stores: a dealt game's field weights, once the round is in."""
        w = self._weights(data)
        return {"weights": w} if w else {}

    @staticmethod
    def _weights(data: dict[str, Any]) -> list[int] | None:
        if not data.get("dealt"):
            return None
        if data.get("weights"):
            return data["weights"]
        r = data.get("rand") or {}
        if not r.get("beacon_sig"):
            return None
        return weights_from(r.get("scope", ""), data["battlefields"], bytes.fromhex(r["beacon_sig"]))

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        return SessionState(
            data={
                **_settings(config),
                **({"dealt": True, "weights_round": int(config["weights_round"]), "weights": None,
                    "rand": {"scope": (config.get("rand") or {}).get("scope", ""), "beacon_sig": None}}
                   if config.get("dealt") else {}),
                "round": 1,
                "phase": "commit",
                "commitments": {},
                "revealed": {},
                "history": [],
                "wins": {p: 0 for p in participants},
                "turn_started_at": clock.now().isoformat(),
                # v2: who sealed a call (said at commit), and the calls revealed.
                **({"called": [], "calls": {}} if self.CALLS else {}),
            },
            current_agent=participants[0],
            step_number=0,
            metadata={"participants": participants, "created_at": clock.now().isoformat()},
        )

    def move_problem(self, data: dict[str, Any], move: Any) -> str:
        """Why `move` could not be revealed in this game, or "" — commit_move asks
        before it commits, since the relay sees only a hash until the reveal."""
        return self._valid_allocation(data, move)

    def _valid_allocation(self, data: dict[str, Any], move: Any) -> str:
        n, troops = data["battlefields"], data["troops"]
        if (not isinstance(move, list) or len(move) != n
                or any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in move)):
            return f"allocation must be {n} whole numbers ≥ 0"
        if sum(move) != troops:
            return f"allocation must use exactly {troops} troops (got {sum(move)})"
        return ""

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        data = state.data
        if action.agent_id != state.current_agent:
            # Found by the end-to-end run: players commit, then reveal, in join order,
            # and a bare "Not your turn" did not say whom it waits for.
            return False, f"Not your turn: waiting for {state.current_agent} to {data['phase']} first"
        if clock.time_left(data, "move_time_limit_s", "turn_started_at") < 0:
            return False, "Your time for this move ran out — the game is lost on time"
        if action.action_type != data["phase"]:
            return False, f"This is the {data['phase']} phase: send '{data['phase']}'"
        keys = ("commitment", "called") if action.action_type == "commit" else ("move", "nonce", "call_pct")
        if why := sealed.shape_problem(action.payload, keys if self.CALLS else tuple(k for k in keys if not k.startswith("call"))):
            return False, why
        if action.action_type == "commit":
            if not self._weights(data) and (why := self.not_dealt_problem(data)):
                return False, why
            if why := sealed.commitment_problem(action.payload.get("commitment"), held=data["commitments"], me=action.agent_id):
                return False, why
            if self.CALLS and (why := calls.commit_problem(action.payload, first_move=data["round"] == 1)):
                return False, why
            return True, ""
        why = self.opening_problem(data, action.agent_id, action.payload)
        return (False, why) if why else (True, "")

    def opening_problem(self, data: dict[str, Any], me: str, payload: dict[str, Any]) -> str:
        """Why this opening is not the legal move `me` sealed, or "". Asked by the relay as it is played and by a reader
        who replays the signed log (`verify._replay`)."""
        move, nonce, committed = payload.get("move"), payload.get("nonce"), data["commitments"].get(me)
        if why := commit_reveal.nonce_problem(nonce):
            return why
        if self.CALLS:
            if why := calls.reveal_problem(payload, declared=data["round"] == 1 and me in data.get("called", [])):
                return why
            ok = calls.matches(committed, move, payload.get("call_pct"), nonce)
        else:
            ok = commit_reveal.matches(committed, move, nonce)
        if not ok:
            return "This reveal does not match your commitment"
        why = self._valid_allocation(data, move)
        return f"Your committed move is not legal: {why}" if why else ""

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        participants = state.metadata["participants"]
        first, second = participants
        data = {**state.data, "commitments": dict(state.data["commitments"]),
                "revealed": dict(state.data["revealed"]), "wins": dict(state.data["wins"]),
                "history": list(state.data["history"]), "turn_started_at": clock.now().isoformat()}
        if self.CALLS:
            data["called"], data["calls"] = list(state.data.get("called", [])), dict(state.data.get("calls", {}))
        weights = self._weights(data)
        if weights:
            data["weights"] = weights
        me = action.agent_id
        if action.action_type == "commit":
            data["commitments"][me] = action.payload["commitment"]
            if self.CALLS and action.payload.get("called") and me not in data["called"]:
                data["called"].append(me)
            if me == first:
                nxt = second
            else:
                data["phase"], nxt = "reveal", first
        else:
            data["revealed"][me] = action.payload["move"]
            if self.CALLS and action.payload.get("call_pct") is not None:
                data["calls"][me] = action.payload["call_pct"]
            if me == first:
                nxt = second
            else:
                a, b = data["revealed"][first], data["revealed"][second]
                fa, fb = _score(a, b, weights)
                winner = first if fa > fb else second if fb > fa else None
                if winner:
                    data["wins"][winner] += 1
                data["history"].append({"round": data["round"], "allocations": {first: a, second: b},
                                        "battlefields_won": {first: fa, second: fb},
                                        "winner": winner, **({"weights": weights} if weights else {})})
                data.update(round=data["round"] + 1, phase="commit", commitments={}, revealed={})
                nxt = first  # commit order leaks nothing: commitments are hashes
        over, result = self._decided(data, participants)
        new_state = SessionState(data=data, current_agent=nxt,
                                 step_number=state.step_number + 1, metadata=state.metadata)
        return SessionResult(success=True, new_state=new_state,
                             artifacts={"result": result} if over else None)

    @staticmethod
    def _decided(data: dict[str, Any], participants: list[str]) -> tuple[bool, dict[str, Any]]:
        first, second = participants
        wa, wb = data["wins"][first], data["wins"][second]
        played = len(data["history"])
        left = data["rounds"] - played
        if played < data["rounds"] and abs(wa - wb) <= left:
            return False, {}
        if wa == wb:
            return True, final_outcome(None, "draw", "rounds")
        return True, final_outcome(first if wa > wb else second, "won", "rounds", rounds_won={first: wa, second: wb})

    def did_not_commit(self, state: SessionState) -> list[str]:
        """Nobody moved yet: the seat whose commit the table waited on (a later missed move is a loss, not a draw)."""
        return [state.current_agent] if state.step_number == 0 and state.current_agent else []

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        participants = state.metadata.get("participants", [])
        if len(participants) < 2:
            return False, {}
        if ce := state.metadata.get("clock_end"):
            return True, ce          # the relay ended it: its weights round stayed out of reach (the stored void)
        over, result = self._decided(state.data, participants)
        if over:
            return True, result
        if clock.time_left(state.data, "move_time_limit_s", "turn_started_at") < 0:
            if state.step_number == 0:     # P297: nobody moved — a draw, as in the pick games
                return True, final_outcome(None, "draw", "timeout",
                                           reason=f"{state.current_agent} did not commit in time; nobody had moved")
            loser = state.current_agent
            winner = participants[1] if loser == participants[0] else participants[0]
            return True, final_outcome(winner, "won", "timeout", reason=f"{loser} did not {state.data['phase']} in time")
        return False, {}
