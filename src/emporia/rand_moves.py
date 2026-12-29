"""What every client of a game that draws from the beacon decides, once.

The agent's tools (`mcp_tools/sessions.py`, `moves.py`, `turns.py`, synchronous), the SDK (`agent_sdk.py`, async)
and Tesseract's client (`tesseract_client.py`) each do their own HTTP; the decisions between the requests are
here, in the shape "plan, then conclude". Each function returns plain data, the caller does the request and
calls the next step:

* a create: `create_extras` (the creation round a dealt game names, the creator's commitment and its signed set),
  then `join_done` on the relay's answer;
* a join: `join_plan` (a table that is not joined, or the commitment, the signed set and the first sight of the
  full table), then `join_done`, or `join_undone` and `join_refused` when the relay did not take it;
* a move: `gate_step` while a draw the move stands on is not stored yet (wait, go, or give up), then `move_plan`
  (the round a drawn move names, the kept secret a reveal carries, or why the move is not sent).

Nothing here does a request, reads a clock or names a host: the time (`now`, the beacon clock's for a create or a
join), the secret record (`store`, which opens the 0600 file next to the agent's keys) and the signature (`sign`)
are arguments. The checks themselves live in `emporia.rand_client`; the rounds are named by `emporia.round_gate`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from emporia import clock_rounds, rand_client, rand_confirm, rand_game, round_gate, turn_witness
from emporia.wire import ERR_ROUND_NEAR, ERR_TABLE_CHANGED, error_code

log = logging.getLogger(__name__)

#: Opens this agent's secret record of one game (a dict, written back on leaving): `commitment_store.Commitments`
#: over the game's `.rand.json` file. Opened only when a step reads or writes it.
Store = Callable[[], AbstractContextManager[dict[str, Any]]]
#: `sign(kind, *args)`: this agent's signature of `kind` ("rand-commit", "rand-seen") over the arguments its wire
#: builder takes (`wire.signed_rand_commit_payload`, `wire.signed_rand_seen_payload`, without the stable id's
#: lookup: the agent's own name stands for it, as in `signing.sign`).
Sign = Callable[..., str]


@dataclass(frozen=True)
class Refusal:
    """Nothing is sent, and `why` is what the agent is told (a tool answers with it, the SDK raises it)."""
    why: str


@dataclass(frozen=True)
class Join:
    """What a join carries: `body` (the fields to add to the request: `rand_commit`, and `rand_seen` when the set
    was signed; empty for a game without commitments) and `before` (the secret record as it was, for
    `join_undone`; None when nothing was written)."""
    body: dict[str, Any]
    before: dict[str, Any] | None = None

    @property
    def committed(self) -> bool:
        return "rand_commit" in self.body


@dataclass(frozen=True)
class Move:
    """A move to sign and send: `payload` as the game takes it."""
    payload: Any


@dataclass(frozen=True)
class Wait:
    """Sleep `seconds`, read the session again, ask `gate_step` again."""
    seconds: float


#: `gate_step`: nothing to wait for (or the draw is too far off to wait for: the plain refusal speaks).
GO = "go"
#: `gate_step`: waited `rand_game.GATE_WAIT_MAX_S` and the draw is still not stored.
GIVE_UP = "give_up"


# ── which games enter with a commitment, and which name a round at their creation ────────────────────────────

def commits(cls: Any, module_type: str = "", listed: Any = None) -> bool:
    """Whether a create or join of the game carries a commitment (`emporia:rand:v1`): from the module installed
    here (`cls`), else from the relay's `/modules` rows (`listed`, each with `uses_rand`), so a game this install
    has never heard of is still entered with one. False when neither says."""
    if cls is not None:
        return bool(getattr(cls, "USES_RAND", False))
    return any(isinstance(m, dict) and m.get("module_type") == module_type and m.get("uses_rand") is True
               for m in listed or [])


def creation_round(cls: Any, config: dict[str, Any] | None, now: float) -> int | None:
    """The round a create names for a public draw made at the game's creation (a dealt game's field weights), or
    None: the settings ask for no such draw, or already name the round. Named by `round_gate.name("weights")` at
    `now`, the one place it is named. Whether the game takes the draw is its module's own word (`creation_round`,
    asked of the settings with the round in), never whether it also keeps commitments. A game this install has no
    module for is taken at its settings' word, and the relay decides."""
    config = config or {}
    if not config.get("dealt") or "weights_round" in config:
        return None
    rnd = round_gate.name("weights", now)
    if cls is None:
        return rnd
    try:
        return rnd if cls().creation_round({**config, "weights_round": rnd}) == rnd else None
    except Exception:  # noqa: BLE001 - a module that cannot read bare settings names no round here
        return None


# ── a create and a join ──────────────────────────────────────────────────────────────────────────────────────

#: B-COMMIT-6: how many rounds a relay's clock read ahead of this machine's when it refused this agent's join of a game
#: as closing the table too near its round (`join_refused`), by game. The next join of that game names its round that
#: much further out (`round_gate.name`), so it passes whichever of the two clocks is off. Kept for the process only.
_RELAY_AHEAD: dict[str, int] = {}


def _commit(saved: dict[str, Any], session_id: str, me: str, seat: int, now: float, sign: Sign,
            game: Any = None) -> dict[str, Any]:
    """A fresh commitment for `seat`, its secret kept in the open record `saved`. The commitment to send."""
    commit, rec = rand_client.make_commit(
        lambda sid, seat_, h, rnd, at: sign("rand-commit", sid, me, seat_, h, rnd, at), session_id, me, seat, now,
        _RELAY_AHEAD.get(session_id, 0), game)
    saved.update(rec)
    turn_witness.note_game(saved, getattr(game, "MODULE_TYPE", None))     # what the kept secret was made for
    return commit


def commit(session_id: str, me: str, seat: int, now: float, store: Store, sign: Sign) -> dict[str, Any]:
    """`emporia:rand:v1`: commit to a fresh secret for this game, naming a drand round ahead of `now`. The secret
    stays in the record and is sent nowhere until the reveal. A create and a join make theirs through
    `create_extras` and `join_plan`, which also sign the set."""
    with store() as saved:
        return _commit(saved, session_id, me, seat, now, sign)


#: Whether this client declares, with a create or join, that it signs the closed-table confirmation by itself
#: (B-COMMIT-6). On where the agent's bridge or loop can do it with no model turn (the tools also ask the person's
#: setting: `mcp_tools.sessions._declares_confirmation`); a test switches it.
DECLARE_CONFIRMATION = True


def _enter(saved: dict[str, Any], session: dict[str, Any] | None, session_id: str, me: str, seat: int, now: float,
           sign: Sign, confirm: bool = False, game: Any = None) -> dict[str, Any]:
    """The fields a create or join carries for `seat`: the commitment, and this agent's signed word of the
    commitments already in (`rand_client.bind_seen`; left out when it could not be signed), and with `confirm` the
    declaration that this seat signs the closed-table confirmation (kept in the secret record: `declared_confirm`)."""
    body: dict[str, Any] = {"rand_commit": _commit(saved, session_id, me, seat, now, sign, game)}
    seen = rand_client.bind_seen(lambda sid, seat_, h, s: sign("rand-seen", sid, me, seat_, h, s),
                                 session_id, seat, saved, session, now)
    if seen:
        body["rand_seen"] = seen
    if confirm:
        body["rand_confirm"] = True
        saved["declared_confirm"] = True
    return body


def create_extras(cls: Any, config: dict[str, Any] | None, session_id: str, me: str, now: float, store: Store,
                  sign: Sign, *, with_commit: bool, confirm: bool = False) -> dict[str, Any]:
    """The fields a create adds to its body, for the game whose module here is `cls` (None: not installed):
    `config` with the creation round named (`creation_round`; only when one is named), and for a game with
    commitments (`with_commit`, the caller's answer to `commits`) the creator's `rand_commit` and `rand_seen`,
    seat 0. `{}` for a plain game."""
    out: dict[str, Any] = {}
    if (rnd := creation_round(cls, config, now)) is not None:
        out["config"] = {**(config or {}), "weights_round": rnd}
    if with_commit:
        with store() as saved:
            out.update(_enter(saved, None, session_id, me, 0, now, sign, confirm, cls))
    return out


def join_plan(session: dict[str, Any] | None, session_id: str, me: str, now: float, store: Store, sign: Sign, *,
              with_commit: bool, confirm: bool = False) -> Join | Refusal:
    """What a join of `session` (the table as just read) carries. A table that already shows a signed set that is
    not its own is not joined: nothing is committed, signed or sent (`rand_client.table_problem`). Otherwise the
    seat is the next one, the commitment and the signed set are made and kept, and the last to join has now seen
    every commitment (`seen_all_at`: the late-commit clock starts here). A game without commitments
    (`with_commit` false) carries nothing."""
    if not with_commit:
        return Join({})
    session = session or {}
    if why := rand_client.table_problem(session):
        return Refusal(f"not joined: {why}. Nothing was sent")
    if rnd := round_gate.far(((session.get("config") or {}).get("rand") or {}).get("commits"), now):
        return Refusal("not joined: " + round_gate.far_words(rnd, now).replace("Nothing was seated", "Nothing was sent"))
    seat = len(session.get("participants") or [])
    with store() as saved:
        before = dict(saved)          # put back if the relay does not take this join (nothing else replaces it)
        body = _enter(saved, session, session_id, me, seat, now, sign, confirm, rand_client.module_of(session))
        if seat + 1 >= rand_client.need_of(session):
            saved["seen_all_at"] = now
    return Join(body, before)


def confirm_step(session: dict[str, Any] | None, session_id: str, me: str, now: float, store: Store, sign: Sign,
                 newest: Callable[[], int] | None = None,
                 get: Callable[[str], Any] | None = None) -> dict[str, Any] | None:
    """The confirmation of the closed table this agent owes `session` (the table as just read), signed and kept in its
    secret record, or None: it owes none, the table is not as it signed, or its reading of drand leaves less than
    `turn_witness.MARGIN_ROUNDS` before the table's round (the relay then ends the table with no loser). The caller
    posts the body to `POST /sessions/{id}/rand_confirm` and calls `confirm_taken` on a 200; a 404 (a relay before
    2.1.3) is left alone. `newest()` reads drand's newest round (`turn_witness.latest_round`), `get(path)` the relay."""
    if not session or not rand_confirm.rule_of((session.get("state") or {}).get("metadata")):
        return None
    with store() as saved:
        if not saved or not saved.get("declared_confirm"):
            return None
        return rand_client.confirm_plan({**session, "session_id": session_id}, saved, me, now,
                                        sign, newest, get)


def confirmation_to_send(session: dict[str, Any] | None, session_id: str, me: str, now: float, store: Store,
                         sign: Sign, newest: Callable[[], int] | None = None,
                         get: Callable[[str], Any] | None = None) -> dict[str, Any] | None:
    """B-COMMIT-6, the half before the post: the confirmation this agent owes the table (`confirm_step`) with the attempt
    noted (B-DUE-4: written before the request goes out, so a send that never answered is not turned into a lapse), or None
    when it owes none. The agent's tool and the SDK both call it, then post the body their own way."""
    body = confirm_step(session, session_id, me, now, store, sign, newest, get)
    if body:
        turn_witness.note_attempt(store, "confirm", (session or {}).get("step_number"))
    return body


#: B-COMMIT-6: how often one read of a table sends its confirmation when the relay's answer is one that passes on another
#: try (`passes_later`), and the wait before each further try, spread over this range by seat and try (seconds). Every seat that owes
#: one signs on the same frame and the relay takes one act of a table at a time, so of n seats sending at once one is taken
#: and the others are told the log's head moved: at worst a seat is taken on its n-th try. Tesseract seats six, of which
#: five owe one, and a move made meanwhile moves the head too: eight tries, about five seconds of waiting in all, against
#: a window of about 80 s (`round_gate.confirm_by`).
CONFIRM_TRIES = 8
CONFIRM_WAIT_S = (0.2, 1.0)
#: The same policy for every other witnessed act of a table (a move, an open, a reveal: `submit_action` in both clients):
#: how often it is read and signed again after the log's head moved under it. Six bridges that open, or reveal, on the
#: same frame are taken one per try; with three further tries and no wait, two of six were given up (audit 12-22).
ACT_RETRIES = CONFIRM_TRIES - 1


def retry_wait(me: str, session_id: str, attempt: int) -> float:
    """Seconds to wait before try number `attempt` (1 and later) of a signed act whose answer passes later: within
    `CONFIRM_WAIT_S`, spread by seat and try with no draw, so seats refused together do not come back together."""
    low, high = CONFIRM_WAIT_S
    return low + (high - low) * rand_confirm.retry_share(me, session_id, attempt)


def passes_later(status_code: int, detail: Any = None) -> bool:
    """Whether a relay's refusal of a signed act of a table is one the same act passes on another try, by the relay's own
    answer: the log's head moved under it (409 with the code `wire.ERR_TABLE_CHANGED`, read from the answer's `code`, never
    from its words: `rand_confirm.payload_problem` says "table_changed:" in plain words for another closed set, which never
    passes), the sign-in ran out (401), or the relay asks for time or gave no answer of its own (408, 425, 429, 5xx). Every
    other refusal is the relay's answer to the act itself."""
    if status_code == 409:
        return error_code(detail) == ERR_TABLE_CHANGED
    return status_code in (401, 408, 425, 429) or status_code >= 500


def confirmation_answer(store: Store, status_code: int, detail: Any = None) -> str:
    """B-COMMIT-6, the half after the post: what the relay's answer to the confirmation means. "sent" (a 200: kept, so not
    sent again), "nothing" (a 404: a relay before 2.1.3, left alone), "again" (`passes_later`: read the table and sign over
    the head it shows now) or "refused" (it never passes as sent: another closed set, no rule, none owed, the window closed,
    a signature that does not verify). `detail`: the answer's `detail`."""
    if status_code == 200:
        confirm_taken(store)
        return "sent"
    if status_code == 404:
        return "nothing"
    return "again" if passes_later(status_code, detail) else "refused"


def _answer_of(response: Any) -> tuple[int, Any]:
    """`(status, detail)` of a relay's answer, whichever HTTP client made the request."""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - an answer with no JSON body has no detail
        body = None
    return int(response.status_code), body.get("detail") if isinstance(body, dict) else None


def confirm_table(session: dict[str, Any] | None, session_id: str, me: str, store: Store, sign: Sign, *,
                  read: Callable[[], dict[str, Any]], post: Callable[[dict[str, Any]], Any], now: Callable[[], float],
                  sleep: Callable[[float], Any], newest: Callable[[], int] | None = None,
                  get: Callable[[str], Any] | None = None) -> str:
    """B-COMMIT-6, the whole step, the one place both clients make it (the agent's tool and the SDK each pass their own
    requests): sign the confirmation this agent owes `session` (the table as just read) and send it, and when the relay's
    answer is one that passes on another try (`confirmation_answer`: "again"), wait a moment, read the table again and sign
    over the head it shows now, at most `CONFIRM_TRIES` times and never past the window by this machine's clock
    (`round_gate.confirm_by`). `get(path)` is this client's read of the relay (the table's signed log, for the witness).
    `read()` answers the table as the relay serves it now, `post(body)` the relay's answer to
    `POST /sessions/{id}/rand_confirm` (an object with `status_code` and `json()`); either may raise, which is a try that
    got no answer. "sent", "nothing" (it owes none now, or has sent it, or the relay has no such route), "refused" (the
    relay's answer never passes, or the window closed) or "failed" (no try was taken: the caller tries again on its next
    read of the game, and the bridge on its next pass)."""
    for attempt in range(CONFIRM_TRIES):
        if attempt:
            sleep(retry_wait(me, session_id, attempt))
            try:
                session = read()
            except Exception:  # noqa: BLE001 - a read that got no answer is made again
                continue
        body = confirmation_to_send(session, session_id, me, now(), store, sign, newest, get)
        if not body:
            return "nothing"
        try:
            answer = confirmation_answer(store, *_answer_of(post(body)))
        except Exception:  # noqa: BLE001 - a post that got no answer is made again (the relay answers the same body the same)
            continue
        if answer != "again":
            return answer
        if not round_gate.confirm_in_time(now(), body["round"]):
            return "refused"
    return "failed"


def confirm_taken(store: Store) -> None:
    """The relay took this agent's confirmation: it is not sent again."""
    try:
        with store() as saved:
            rand_client.confirm_sent(saved)
    except Exception:  # noqa: BLE001 - a note about a step already done
        log.warning("emporia: could not note a confirmation of the closed table as sent")


def join_done(answer: Any, me: str, store: Store) -> None:
    """After a create or join the relay took (a create is the join of seat 0): when its answer shows the set this
    agent signed, remember that this relay keeps it (`rand_client.note_kept`). Never fails the create or join it
    follows."""
    try:
        with store() as saved:
            rand_client.note_kept(saved, answer, me)
    except Exception:  # noqa: BLE001 - a note about the game; the game itself is entered
        log.warning("emporia: could not note the signed set kept for a game of %s", me)


def join_undone(before: dict[str, Any] | None, store: Store) -> None:
    """A join the relay did not take leaves this game's secret record as it was before the attempt (`before`,
    `Join.before`; None: nothing was written), except that the secret of the commitment the join signed is never
    deleted: it is kept under its hash (`rand_client.shelve`), because an answer that was lost (a timeout, a 502
    from a relay that kept the join) leaves this player seated with that commitment, and the secret is the only way
    to reveal it. `rand_client.claim_spare` takes it back when the table lists the commitment. Best effort: the
    join's own error is what the agent sees."""
    if before is None:
        return
    try:
        with store() as saved:
            rand_client.shelve(saved, before)
    except Exception:  # noqa: BLE001
        log.warning("emporia: could not put the earlier secret record of a game back")


#: The relay's words for a join of a game with commitments that carried none (`routes/sessions/rand_commits.py`).
NO_COMMITMENT = "carry rand_commit"
UNREAD_JOIN = ("not joined: this table could not be read before the join, so your tools made no commitment for its "
               "draw and the relay seats nobody without one. Nothing was seated and nothing is lost: join again")


def join_refused(status_code: int, answer: Any, session_id: str = "", now: float | None = None,
                 committed: bool = True) -> str:
    """What a join the relay refused says when the refusal is one the next join passes, else "" and the relay's own
    answer speaks: 409 `table_changed` (the signed set was not the table's), or 400 `round_near` (B-COMMIT-6: the round
    this join named would close the table too near it for the seats that confirm the closed table). For the second,
    how far the relay's clock read ahead of this machine's at `now` is kept for the game (`_RELAY_AHEAD`), so the next
    join of `session_id` names a round the relay takes. A join that went out with no commitment because the table
    could not be read (`committed` false) and is refused for it says that, not the relay's "carry rand_commit"."""
    detail = answer.get("detail") if isinstance(answer, dict) else None
    if status_code == 400 and not committed and isinstance(detail, str) and NO_COMMITMENT in detail:
        return UNREAD_JOIN          # (`committed` false: the join carried no commitment, its read of the table failed)
    if status_code == 409 and error_code(detail) == ERR_TABLE_CHANGED:
        return rand_client.TABLE_CHANGED
    if status_code == 400 and error_code(detail) == ERR_ROUND_NEAR:
        if session_id and (ahead := max(round_gate.relay_ahead(detail.get("relay_round"), now), 1)):
            if len(_RELAY_AHEAD) > 256:
                _RELAY_AHEAD.clear()
            _RELAY_AHEAD[session_id] = ahead
        return ("not joined: the round your join named would close this table too near its drand round for the seats "
                "that confirm the closed table (this machine's clock may be behind the relay's). Nothing was seated: "
                "join again, your tools name a later round now")
    return ""


# ── a move ───────────────────────────────────────────────────────────────────────────────────────────────────

def gate_step(session: dict[str, Any], waited_s: float, now: float, ready: bool | None = None,
              opens_in: float = 0.0) -> Wait | str:
    """A move right after another's can land before the drand round its turn stands on is stored. One step of the
    wait every client makes: `GO`, `GIVE_UP`, or `Wait(seconds)` (sleep, read the session again, ask again with
    the time waited so far).

    `ready` is the caller's own reading of the served state (Tesseract's board); None reads the gate the state
    serves (`gate_ready`, `gate_at`: `rand_game.gate_wait_s`), where a gate further off than the whole wait is
    not waited for (`GO`: the plain refusal speaks). `opens_in`: with `ready` False, the seconds the caller reads until
    the phase opens; further off than the whole wait is `GIVE_UP` at once. The wait ends after `rand_game.GATE_WAIT_MAX_S` in all."""
    left = 0.0
    if ready is None:
        due = rand_game.gate_wait_s((session.get("state") or {}).get("data") or {}, now)
        ready, left = due is None, due or 0.0
    if ready:
        return GO
    budget = rand_game.GATE_WAIT_MAX_S - waited_s
    if budget <= 0 or opens_in > rand_game.GATE_WAIT_MAX_S:
        return GIVE_UP
    return Wait(min(max(left, rand_game.GATE_POLL_S), budget))


def turn_round(payload: Any, data: dict[str, Any], now: float) -> Any:
    """The round a drawn move names, for a game known only by its declared actions: `rand.CLIENT_TURN_LEAD_ROUNDS` ahead of `now`,
    later than the round the last move (or the game) named, and no earlier than a `name_round` the relay serves
    (`rand_game.fill_turn_round`, the one fill every game with a draw per turn uses). A payload that already
    names one, or is not a dict, is left alone."""
    if not isinstance(payload, dict):
        return payload
    moves = data.get("moves") or []
    last = moves[-1]["round"] if moves and isinstance(moves[-1], dict) and "round" in moves[-1] \
        else (data.get("rand") or {}).get("round") or 0
    return rand_game.fill_turn_round(payload, now, after=last, served=data.get("name_round"))


def stop_problem(cls: Any, session: dict[str, Any], action: str, now: float) -> str:
    """Why a client sends no act now though the relay might still take it, or "" (B-DUE-1): the table is held to due rounds
    (every seat's signed claim carries `clock-rounds`, read from the record's signed entries, never from the relay's flag)
    and the act is due before a round that is `clock_rounds.CLIENT_MARGIN_ROUNDS` away or nearer by this machine's own
    drand clock: the relay's "is it published" can be a round off (B-CLOCK-5), and an honest seat stays out of that band.
    The due round is computed here from the table's round, its move limit and the moves so far, never taken from the relay."""
    from emporia import due_rounds
    if cls is None or action not in getattr(cls, "DEADLINE_ACTIONS", ()):
        return ""
    module = cls() if isinstance(cls, type) else cls
    if not due_rounds.marked_session(module, session):
        return ""
    due = module.due_round(rand_game.session_data(session))
    if due is None or not round_gate.client_stops(due, now):
        return ""
    return (f"this move is due before drand round {due}, and this machine already reads a round within "
            f"{clock_rounds.CLIENT_MARGIN_ROUNDS} of it: the relay would refuse it, or take it too late to count. Nothing was sent")


def once(read: Callable[[], Any]) -> Callable[[], Any]:
    """`read`, asked at most once: a private view is a network read (the beacon), and the plan of one move asks for it
    twice (`move_plan`'s fill of what only this player knows, then its check)."""
    done: list[Any] = []

    def asked() -> Any:
        if not done:
            done.append(read())
        return done[0]
    return asked


def move_plan(session: dict[str, Any], action: str, payload: Any, now: float, store: Store, *, cls: Any,
              check: Callable[[], str], row: dict[str, Any] | None = None,
              ended: Callable[[dict[str, Any]], str] | None = None, head: str = "", me: str = "",
              view_of: Callable[[], Any] | None = None, log: Any = None) -> Move | Refusal:
    """The move as it is signed and sent, or why it is not, for `action` of the game whose module here is `cls`
    (None: not installed; `row` is then its declared `act` row, if the relay declares one).

    * The round a drawn move names is filled in (the module's `fill_move`, or `turn_round` for a declared row
      marked `draw`): the agent types only its choice.
    * In a game with commitments, a `reveal` that carries no move of its own is the secret's: the kept secret
      goes into the payload (it leaves this machine now), but only when `ended(record)` says "" (B-DRAW-6: the
      game's end is shown by moves the players signed, `emporia.signed_end.end_problem`, which the caller answers
      with the log it read). No `ended` is no reveal: the secret never leaves on the relay's word that the game is
      over. `head` (the block hash of the log head that was read and checked for the end, when the relay takes a
      witness: `signed_end.witness_head`) is the reveal's witness `prev`, with the drand round it was first read at, so a
      record shows the secret followed the end (the reveal's place in the log is its `prev`). `log`: that log.
      Before `ended` is asked the private view is read once (`view_of`): the rounds an end check rests on are then
      checked and kept on this machine, in every client.
    * A move whose payload holds what only this player's secret gives (Spillway v2: the gate of its own turn,
      `fill_private`) is filled from its private view (`view_of`, which the caller shares with `check`: ask `once`),
      for the actions the module lists in `FILLS_FROM_PRIVATE`. The agent states nothing of it.
    * Once the secret has been put into a reveal, no other act of the game is sent (`rand_client.after_secret_problem`):
      a relay that took the secret and plays on gets no move made with this seat's hidden draws known.
    * Every other move is sent only when `check()` answers "": the caller's `rand_client.may_move` over this
      player's private view (void it, a STOP, or nothing is dealt yet). It is called at most once, after the
      fill."""
    data = rand_game.session_data(session)
    if cls is not None:
        payload = cls().fill_move(action, dict(payload or {}), data, now)
    elif row is not None and row.get("draw"):
        payload = turn_round(dict(payload or {}), data, now)
    if getattr(cls, "USES_RAND", False) and action == "reveal" and "move" not in (payload or {}):
        if view_of is not None and ended is not None:
            # Before the end is asked: this player's own read of the table (its private view), which checks the drand
            # rounds the game stands on and keeps them in the record (`rand_client.checked_beacons`). An end check
            # that rests on a round (Spillway v2: the round the last drop named) reads it from there, so every
            # client reads it here, in this order, whether or not the agent looked at the table first.
            try:
                view_of()
            except Exception:  # noqa: BLE001 - a read only: without it the end check below refuses and says what is missing
                pass
        with store() as saved:        # (a sealed bid's reveal carries its move, and is checked like any other)
            for c in ((session.get("config") or {}).get("rand") or {}).get("commits", {}).values():
                if rand_client.claim_spare(saved, c):          # the secret of the commitment the table lists
                    break
            kept = rand_client.reveal_payload(dict(saved))
            if kept is not None:
                if why := rand_client.whole_secret_problem(dict(saved), session.get("module_type")):
                    return Refusal(why)
                if ended is None:
                    return Refusal("not revealed: nothing checked that the game's end is signed. Your secret was not sent")
                if why := ended(dict(saved)):
                    return Refusal(why)
            if kept and turn_witness.owed(saved, session, me) and not (head and turn_witness.witness_for(saved, session, head=head)):
                return Refusal(turn_witness.NOT_MADE.format(why="the head of the log you checked for the end could not be named"))
            if kept:
                rand_client.note_secret_sent(saved)       # from here on this seat sends no other act of this game
            if kept and head:
                w = turn_witness.witness_for(saved, session, head=head, log=lambda: log)
                return Move({**kept, **({turn_witness.KEY: w} if w else {})})
            return Move(kept if kept else payload)
    if view_of is not None and cls is not None and action in getattr(cls, "FILLS_FROM_PRIVATE", ()):
        payload = cls().fill_private(action, payload, view_of())
    if why := stop_problem(cls, session, action, now):
        return Refusal(why)
    if why := check():
        return Refusal(why)
    if getattr(cls, "USES_RAND", False) and action not in rand_client.AFTER_SECRET_ACTIONS:
        with store() as saved:        # (asked last: a move refused above reads nothing from the secret record)
            if why := rand_client.after_secret_problem(dict(saved), action):
                return Refusal(why)
    return Move(payload)
