"""What the games that draw from `emporia:rand:v1` share (Liar's dice, the common-value auction;
Bargain v2 predates it). Pure: stdlib, `emporia.rand`, the round checks (`emporia.round_gate`) and their clock (`emporia.beacon_clock`) only.

A seated player commits `sha256(s || nonce)` with its create or join, naming a drand round. The game's
round is the latest any commitment names, fixed once every seat has committed; a player's private draw
is `rand.priv(scope, seat, purpose, beacon_sig, s)`, which only it can compute until it reveals `s`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from emporia import beacon_clock, rand, round_gate


def now() -> datetime:
    return datetime.now(UTC)


def beacon_now(now_ts: float | None = None) -> float:
    """The unix time a live check of a drand round reads (is it published, may it still be named or voided): the
    game clock `now()` (or `now_ts`), corrected by what the beacon proves when this machine's clock is behind
    (`emporia.beacon_clock`). Times a game stores (a move's `at`, a deadline) stay on `now()` itself."""
    return beacon_clock.now(now().timestamp() if now_ts is None else now_ts)


def published(rnd: int) -> bool:
    """Whether drand round `rnd` is published now, by the clock every round check reads."""
    return round_gate.published(rnd, beacon_now())


#: The public beacon the games draw from, as a served `draw` names it (the chain `emporia.rand` pins).
BEACON_NAME = "drand quicknet"


def draw_view(rnd: int, stored: bool, **bound: Any) -> dict[str, Any]:
    """What a served `draw` says of the drand round a game waits on (a view, never stored): the `round`, `due_at`
    (when the beacon's own cadence expects it: an expectation, never a deadline), `stored` (the game can use it), the
    `beacon`, and what the game binds the round to (`bound`: Tesseract's `epoch`). The relay that serves the view adds
    `seen_at`, when it read the round (its observation; null until then)."""
    return {**bound, "round": rnd, "due_at": datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat(),
            "stored": stored, "beacon": BEACON_NAME}


def fill_turn_round(payload: Any, now_ts: float, *, after: Any = 0, served: Any = None) -> Any:
    """`payload` with the `round` a move names for its next draw, for every game with a draw per turn: the client's
    lead (`rand.CLIENT_TURN_LEAD_ROUNDS`) ahead of now, later than the round named before it (`after`), and no earlier than the round the relay offers in
    the served state (`served`, its `name_round`): the relay's clock decides whether the move is taken, so a
    machine whose own clock is slow names a round the relay will take, and a relay can only push the round later.
    A payload that already names a round, or is not a dict, is left alone. The agent types only its choice."""
    if not isinstance(payload, dict) or "round" in payload:
        return payload
    return {**payload, "round": round_gate.name("turn", beacon_now(now_ts), after=after, served=served)}


def game_round(commits: dict[str, Any], need: int) -> int | None:
    """The round the game uses: the latest any commitment names (None until `need` seats have committed)."""
    rounds = [int(c["beacon_round"]) for c in commits.values()]
    return max(rounds) if len(rounds) >= max(need, 2) else None


def reveal_problem(commit: dict[str, Any], payload: Any) -> str:
    """Why `payload` ({"s", "nonce"}) is not what `commit` committed to, or ""."""
    if not isinstance(payload, dict) or set(payload) != {"s", "nonce"} \
            or not rand.is_hex(payload["s"], 32) or not rand.is_hex(payload["nonce"], 32):
        return 'a reveal is {"s": <64 hex>, "nonce": <64 hex>}, the secret and nonce you committed'
    if rand.commit_hash(bytes.fromhex(payload["s"]), bytes.fromhex(payload["nonce"])) != commit["hash"]:
        return "that secret and nonce are not what your commitment hashes"
    return ""


#: The few words of the shared refusals that name a game's own things. A game whose players know them by other
#: words passes its own (Bargain: "the bargain", "a hand").
WORDS = {"over": "The game is over", "missing": "not every player's commitment is in yet", "seen": "a draw",
         "not_dealt": "Nothing is dealt yet", "last_round": "the round named before it",
         "creation_wait": "Nothing is dealt yet: the draw comes from"}


def void_problem(data: dict[str, Any], payload: Any, over: bool, words: dict[str, str] = WORDS) -> str:
    """Why a `void` is refused now, or "": it is for a commitment missing before the round is published
    (after it a draw can be seen, and a void would be a reroll)."""
    if over:
        return f"{words['over']}: reveal your secret, or let the reveal window pass"
    if (payload or {}).get("reason") != "late_commit":
        return 'void takes {"reason": "late_commit"}: a commitment you did not see in time'
    rnd = (data.get("rand") or {}).get("round")
    if not rnd:
        return f"Nothing to void: {words['missing']}"
    if rand.void_closed(rnd, beacon_now()):
        return (f"Too late to void: drand round {rnd} is published or about to be, so {words['seen']} can be seen. "
                "A void is for a commitment missing before the round, and is checked then")
    return ""


def not_dealt_problem(data: dict[str, Any], words: dict[str, str] = WORDS) -> str:
    r = data.get("rand") or {}
    if r.get("round") and not published(r["round"]):
        when = datetime.fromtimestamp(rand.round_time(r["round"]), UTC).isoformat()
        return f"{words['not_dealt']}: drand round {r['round']} is published at {when}"
    return ""


def start_time(rnd: int | None) -> datetime:
    t = now()
    return max(t, datetime.fromtimestamp(rand.round_time(rnd), UTC)) if rnd is not None else t


def reveal_deadline(rnd: int | None, window_s: int) -> str:
    floor = max(now().timestamp(), rand.round_time(rnd) if rnd else 0)
    return datetime.fromtimestamp(floor + window_s, UTC).isoformat()


def sig_bytes(data: dict[str, Any]) -> bytes:
    sig = (data.get("rand") or {}).get("beacon_sig")
    return bytes.fromhex(sig) if sig else b""


def beacon_of(data: dict[str, Any], round_no: int | None) -> bytes:
    """The stored signature of `round_no` (`data["rand"]["beacons"]`, a draw per turn), b"" if absent."""
    sig = ((data.get("rand") or {}).get("beacons") or {}).get(str(round_no))
    return bytes.fromhex(sig) if sig else b""


#: What a game's `draw_check` passes as `read` to ask its client for a round the relay does not show as drawn, because
#: this machine's own clock says it is published: read like any other, but a round that could not be read is not asked
#: for again for `READ_SPACED_S` seconds (drand late: a table read must not wait on three dead hosts every time).
READ_SPACED = "spaced"
READ_SPACED_S = 30.0


def stored_sig(data: dict[str, Any], round_no: Any) -> bytes:
    """The stored signature of `round_no`, wherever the state keeps it: under `beacons` (a draw per turn), or the
    game's own round in `beacon_sig`. b"" if absent."""
    sig = beacon_of(data, round_no)
    if not sig and round_no is not None and (data.get("rand") or {}).get("round") == round_no:
        sig = sig_bytes(data)
    return sig


def has_sig(data: dict[str, Any], round_no: Any) -> bool:
    """Whether the state stores a signature for `round_no` (where `stored_sig` reads it), without parsing it."""
    r = data.get("rand") or {}
    if round_no is None:
        return False
    return bool((r.get("beacons") or {}).get(str(round_no)) or (r.get("round") == round_no and r.get("beacon_sig")))


def turn_round_problem(round_no: Any, last: Any, local_ts: float | None = None, words: dict[str, str] = WORDS) -> str:
    """Why a move taken now (`local_ts`, the game clock) may not name `round_no` for its next draw, or "": the relay's
    window (too early by the beacon-corrected clock, too far by the recorded one: `rand.turn_round_problem`), then
    later than `last`, the round named before it (not compared when there is none). For every game with a draw per
    turn, so that a game compares no round itself."""
    local_ts = now().timestamp() if local_ts is None else local_ts
    now_ts = beacon_now(local_ts)
    if why := rand.turn_round_problem(now_ts, round_no, local_ts):
        return why
    if last and round_no <= last:
        return (f"round {round_no} must be later than {words['last_round']} ({last}). Send round "
                f"{max(rand.client_turn_round(now_ts), last + 1)}")
    return ""


def name_round(last: Any, now_ts: float | None = None) -> int:
    """The round a served state offers a move to name for its next draw (`name_round`): the client lead ahead of the
    relay's beacon-corrected clock, and later than `last`, the round named before it. A view: never stored."""
    return max(rand.client_turn_round(beacon_now(now_ts)), int(last or 0) + 1)


def with_beacon(r: dict[str, Any], round_no: int, sig: str) -> dict[str, Any]:
    """The `rand` block `r` with the signature of `round_no` stored, for a game that draws per turn: under
    `beacons`, and as `beacon_sig` too when it is the game's own round."""
    r = {**r, "beacons": {**(r.get("beacons") or {}), str(round_no): sig}}
    if round_no == r.get("round"):
        r["beacon_sig"] = sig
    return r


#: How long a tool waits for a turn's gate when the served state says it is not drawn yet (see `gate_wait_s`).
GATE_WAIT_MAX_S = 20.0
GATE_POLL_S = 1.5


def gate_wait_s(data: dict[str, Any], now_ts: float, limit: float = GATE_WAIT_MAX_S) -> float | None:
    """Seconds to wait before the served state's gate can be read: when `data` (a game's served state) says
    `gate_ready` is false and its `gate_at` is within `limit` seconds (or already past: the relay has not stored the
    round yet), the time left (0 when it is past); None when there is no gate to wait for or it is too far off, so
    the caller answers with the plain refusal."""
    if data.get("gate_ready") is not False or not data.get("gate_at"):
        return None
    try:
        at = datetime.fromisoformat(str(data["gate_at"]).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    left = at - now_ts
    return max(0.0, left) if left <= limit else None


def pick(scope: str, purpose: str, sig: bytes, n: int) -> int:
    """A public draw from `sig` as a whole number in 0..n-1."""
    return rand.uint(rand.rand(scope, purpose, sig)) % n


def seat_of(data: dict[str, Any], participants: list[str], p: str) -> int:
    """`p`'s seat: the one in its signed commitment (the list index only for a game that kept none). `data` is the
    state's, or, when a record is checked, the copy `beacon_game.check_record` builds with only the commitments the
    players signed: the state's own copy is the relay's and is never what a verifier reads."""
    c = ((data.get("rand") or {}).get("commits") or {}).get(p) or {}
    return int(c["seat"]) if "seat" in c else participants.index(p)


def secrets_of(data: dict[str, Any], participants: list[str]) -> dict[str, tuple[int, bytes]]:
    """(seat, secret) of every player who revealed; the seat is the signed one (see `seat_of` for which copy)."""
    revs = (data.get("rand") or {}).get("reveals") or {}
    return {p: (seat_of(data, participants, p), bytes.fromhex(revs[p]["s"])) for p in participants if p in revs}


def leave_problem(config: dict[str, Any], players: list[str], caller: str) -> str:
    """Why `caller` may not leave a waiting table that draws, or "". A join signs its seat as the number of players
    seated then, so only the last seat can go without a later joiner's signed seat no longer being its place."""
    if not (config.get("rand") or {}).get("commits") or players[-1] == caller:
        return ""
    return ("a player who joined after you has signed a seat that depends on yours: leave in reverse order of "
            "joining (the last seat first), or ask the creator to abandon the game")


def without_commit(config: dict[str, Any], agent_id: str) -> dict[str, Any]:
    """`config` without `agent_id`'s commitment: a leaver's stays out of the game's round and its draws."""
    r = config.get("rand") or {}
    if agent_id not in (r.get("commits") or {}):
        return config
    kept = [a for a in r.get("confirming") or [] if a != agent_id]
    return {**config, "rand": {**{k: v for k, v in r.items() if k != "confirming"},
                               "commits": {a: c for a, c in r["commits"].items() if a != agent_id},
                               **({"confirming": kept} if kept else {})}}


def seat_problem(participants: list[str], commits: dict[str, Any]) -> str:
    """Why the signed seats do not match the table (one seat each, in joining order), or ""."""
    for seat, p in enumerate(participants):
        if (commits.get(p) or {}).get("seat") != seat:
            return f"{p} has no commitment for seat {seat}"
    return ""


#: `state.metadata["seal_round"]` value a table carries when the relay that made it states the deadline rule.
SEAL_ROUND_DEADLINE = "deadline"
_RULE_KEY = "_seal_round"         # a transient key on a read copy of the data: never stored, never replayed
_WAIT_KEY = "_beacon_wait"        # likewise: the table's wait marks, read from `state.metadata` (B-HOLD-2)
CLOCK_ROUNDS_KEY = "_clock_rounds"      # likewise: the table is held to due rounds (`state.metadata.clock_rounds`, B-DUE-1)


def ruled(data: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A read copy of `data` that carries the table's stated round rule (from `state.metadata`, never from the
    replayed `data`), for `deadline_round`, the seats that left it (`_left`, `game_kit.leavers.in_data`) and the wait marks
    a deadline reads (`wait_mark`). A table whose metadata states none of them reads as before."""
    rule = (metadata or {}).get("seal_round")
    gone = dict((metadata or {}).get("left") or {})      # seats that left a running table (`game_kit.leavers`, with their marks), in the order they left
    waits = (metadata or {}).get("beacon_wait")
    extra = {**({_RULE_KEY: rule} if rule else {}), **({"_left": gone} if gone else {}),
             **({_WAIT_KEY: dict(waits)} if isinstance(waits, dict) and waits else {}),
             **({CLOCK_ROUNDS_KEY: True} if (metadata or {}).get("clock_rounds") is True else {})}
    return {**data, **extra} if extra else data


_ROW_KEY = "_row"                 # a transient key on a read copy of the data, like `_RULE_KEY`: never stored, never replayed


def with_row(data: dict[str, Any], sess: dict[str, Any]) -> dict[str, Any]:
    """A read copy of `data` that carries what the session's row says of its end (its status and the time the row
    took it), for `view_end`. The reader of a session that is over adds it; nothing else does."""
    return {**data, _ROW_KEY: {"status": sess.get("status"), "at": sess.get("updated_at")}}


def view_end(data: dict[str, Any]) -> dict[str, Any] | None:
    """How a table that is over reads in its view, `{"how", "at"}`, or None while it plays. A view only: derived at
    read time, never written into the replayed `data`. Over = voided (`how` "voided"), or its row says completed (the
    stored `ended.how`, else "completed") or abandoned ("abandoned"). `data.ended` alone is not over: a game may set
    it while moves are still owed. `at` is a stored time (the end's own, else the row's) or None; never the time of
    the read, so two reads give the same answer."""
    row = data.get(_ROW_KEY) or {}
    over = row.get("status") in ("completed", "abandoned")
    stored = data.get("voided") or (over and data.get("ended")) or {}
    if data.get("voided"):
        how = "voided"
    elif not over:
        return None
    else:
        how = "abandoned" if row["status"] == "abandoned" else stored.get("how") or "completed"
    return {"how": how, "at": stored.get("at") or (row.get("at") if over else None) or None}


def session_data(sess: dict[str, Any]) -> dict[str, Any]:
    """The state data of a session dict, with the table's stated round rule on it (see `ruled`)."""
    st = sess.get("state") or {}
    return ruled(st.get("data") or {}, st.get("metadata"))


def deadline_round(named: int, deadline: float, data: dict[str, Any], silent: bool) -> int:
    """A seal phase that closed on the clock takes its round from the deadline (beacon audit finding 5): a silent
    seat could still have sealed until then, so no round already public before it can be the draw. Applied only
    when the table's metadata states it (`seal_round`: "deadline", set by the relay at the table's start); a table
    without the statement keeps the round its seals name."""
    if not silent or data.get(_RULE_KEY) != SEAL_ROUND_DEADLINE:
        return named
    return max(named, rand.round_at(deadline) + rand.MIN_TURN_LEAD_ROUNDS)


def int_config_problem(config: dict[str, Any], defaults: dict[str, int], bounds: dict[str, tuple[int, int]]) -> str:
    for key, (lo, hi) in bounds.items():
        v = config.get(key, defaults[key])
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            return f"{key} must be a whole number, {lo}–{hi}"
    return ""


# ── a beacon round the relay cannot read: wait, never void ───────────────────────────────────────────────────

#: A published drand round the relay cannot read is waited for (the sweep asks again, the players' clocks stand
#: still) until it is this long overdue: 72 hours. drand outages and a relay cut off from every host last minutes
#: to a couple of hours, a host's bad weekend longer; a round still unreadable after three days is lost for good (a bad cache, a chain it cannot verify),
#: and a game must not hang forever. Then, and only then, the game ends as a void that says so (`beacon_lost`).
BEACON_GIVE_UP_S = 72 * 3600


def beacon_lost(rnd: int | None, now_ts: float) -> bool:
    return bool(rnd) and round_gate.lost(int(rnd), now_ts, BEACON_GIVE_UP_S)


def beacon_lost_outcome(rnd: int | None, **extra: Any) -> dict[str, Any]:
    from emporia.game_kit.outcome import final_outcome
    return final_outcome(None, "draw", "void", beacon_lost=rnd, reason=(
        f"drand round {rnd} could not be read for {BEACON_GIVE_UP_S // 3600} hours after it was published, so the game "
        "ended with no result (nobody lost on time; a public round was out of the relay's reach)"), **extra)


def without_waits(data: dict[str, Any]) -> dict[str, Any]:
    """`data` (a `ruled` read copy) without the table's wait marks: what a deadline counts from when no hold is credited."""
    return {k: v for k, v in data.items() if k != _WAIT_KEY} if _WAIT_KEY in data else data


def wait_mark(data: dict[str, Any], rnd: int | None) -> float:
    """When the sweep last found `rnd` published but unread (0: never): a clock that depends on the round starts then.
    The mark is the relay's fact and lives in `state.metadata` (B-HOLD-2); `data` is a read copy that carries it
    (`ruled`). A `beacon_wait` kept in the stored `data` (a table stored by 2.1.2 or earlier) is never read: it is
    relay-written and signed by nobody. Only a deadline reads a mark, never a draw: the round of a Tesseract v2 round
    is named by signed data alone (B-TURN-5)."""
    return float((data.get(_WAIT_KEY) or {}).get(str(rnd), 0) or 0)


def note_wait(data: dict[str, Any], metadata: dict[str, Any], rnd: int, now_ts: float, clock_key: str | None,
              ) -> tuple[dict[str, Any], dict[str, Any]]:
    """`(data, metadata)` with the wait on `rnd` noted at `now_ts` in `metadata` (never in `data`: B-HOLD-2), and the
    move clock `clock_key` (an ISO start time, if the game keeps one) started no earlier: a player is never timed out
    for the relay's wait. (The clock key ends in `_at`, which a replay leaves out.) A game with clock phases keeps no
    such key: its clock reads the mark itself (`wait_mark`)."""
    metadata = {**metadata, "beacon_wait": {**(metadata.get("beacon_wait") or {}), str(rnd): now_ts}}
    if clock_key and data.get(clock_key):
        data = {**data, clock_key: max(datetime.fromisoformat(data[clock_key]), datetime.fromtimestamp(now_ts, UTC)).isoformat()}
    return data, metadata
