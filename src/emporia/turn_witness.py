"""What a signed act says its signer had seen: the witness (B-WITNESS-1 to B-WITNESS-7).

A signature carries no time and does not name the log it was made on. So a relay working with one player could take
that player's act late and record it early, swap an act the player signed earlier for another signed at the same
step, or put a leave where it chose. The only statement that can show otherwise is another seat's, signed when that
seat had read only rounds before the one in question, saying the act was already in the log.

So every signed act of every game that draws from the beacon (a move of any kind, a secret's reveal, a seat's leave,
a closed-table confirmation, a round proof) carries, INSIDE its signed payload (never as a new top-level signed field:
a 2.1.2 verifier rebuilds the signed bytes from a fixed list of fields with `payload` whole),

    "witness": {"prev": <block hash of the log head the signer read>, "seen": <a drand round>,
                "sights": {<head>: <round>, ...}}          # sights: optional

* `prev`: strict. The relay takes the act only when `prev` is the head of the log now (409 `table_changed`
  otherwise: the client reads again and signs again by itself); a verifier reads `prev` as the entry just before the
  act. The log's first act names none of the log's entries (there is none): it names `start_hash`, a hash of the
  table (its id, its settings and its closed set of commitments), so the whole chain is tied to this table.
* `seen`: the newest drand round the signer had read when it FIRST read that head, or, in a game where no check reads
  that (`_sight_read`: Blotto), when it signed (`latest_round`, the one definition;
  `MARGIN_ROUNDS`, the one margin: an act's `seen` covers a round R when `seen + MARGIN_ROUNDS < R`). A client signs the
  smallest round that gives its checks the same answer (`witness_need`), so the moment itself is not told.
* `sights`: only in a game whose acts name a round (Tesseract, Spillway v1): the newest heads the signer noted (at most
  `SIGHTS_MAX`), each with the round it first read it at, so an act that
  lands after a move (a round proof, a leave) does not throw an early sight away.

Four rules read it (the spec rows B-WITNESS-1 to 7):
* a malformed witness, a `prev` that is not the entry just before, a `sights` head that is not a block before the act,
  and an act that names a round its own `seen` has already reached, are FAIL;
* a move that names a round R (a drop's, a Tesseract v2 open's draw round) is covered when another seat acted after
  it with a head (its `prev` or one of its `sights`) at or after the move and a `seen` that covers R: without that cover
  the record reads unverified, never ok; and an act with no witness (a 2.1.2 client) reads unverified, except in a game
  that takes none from older clients (`WITNESS_REQUIRED`: Tesseract v2), where it is a FAIL;
* a witness may change a verdict, never a draw or a result.

One module does all of it: `fill` (a client puts it on), `relay_problem` (a relay checks it, one function for every
route that takes a signed act, `routes.sessions.action.check_witness`), `read` (a verifier reads a log; one function,
called from `beacon_game.check_record`). A relay takes the key only where `/health` says `witness` (a 2.1.2 relay
refuses a payload key its game does not know), so a client asks first (`takes`).

Pure apart from the drand read of `latest_round`, which is asked when a client notes a head.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from typing import Any

from emporia import rand, round_gate
from emporia.clock_rounds import is_round

KEY = "witness"
HEALTH = "witness"
GENESIS = "GENESIS"          # the block hash of the log's genesis entry, before any act
LABEL_START = "emporia:witness-start:v1"
#: An act's `seen` covers a named round R when `seen + MARGIN_ROUNDS < R`: the one margin (a drand read of the newest
#: round can lag the round the beacon has published by one).
MARGIN_ROUNDS = 1
SIGHTS_MAX = 8               # heads a witness may list besides `prev`
_KEPT = 64                   # heads a client keeps a first sight of


def covers(seen: Any, rnd: Any) -> bool:
    """Whether a reading of the newest round `seen` shows its signer had not yet read round `rnd` (the one margin)."""
    return is_round(seen) and is_round(rnd) and seen + MARGIN_ROUNDS < rnd


def shape_problem(witness: Any) -> str:
    """Why `witness` is not `{"prev": <block hash>, "seen": <round>[, "sights": {<block hash>: <round>}]}`, or ""."""
    ok = isinstance(witness, dict) and {"prev", "seen"} <= set(witness) <= {"prev", "seen", "sights"} \
        and rand.is_hex(witness["prev"], 32) and is_round(witness["seen"])
    if ok and "sights" in witness:
        sights = witness["sights"]
        ok = isinstance(sights, dict) and len(sights) <= SIGHTS_MAX and all(
            rand.is_hex(h, 32) and is_round(r) for h, r in sights.items())
    if not ok:
        return ('a witness is {"prev": <the block hash of the log head you read, 64 hex>, "seen": <the newest drand '
                'round you had read when you first read it>, optionally "sights": {<head>: <round>}}')
    return ""


def of(entry: Any) -> Any:
    """The witness an act of the log carries (as signed), or None."""
    pl = entry.get("payload") if isinstance(entry, dict) else None
    return pl.get(KEY) if isinstance(pl, dict) else None


def without(payload: Any) -> Any:
    """`payload` as the game's own rules read it: the witness is the relay's and the record's, never the game's."""
    if isinstance(payload, dict) and KEY in payload:
        return {k: v for k, v in payload.items() if k != KEY}
    return payload


#: The key a sealed move may carry for a later release (the timelock box of a value sealed in a phase). Nothing here reads it:
#: the signer's own signed bytes, kept in the log, and left out of what the game's rules see (`as_played`).
BOX_KEY = "box"
BOX_MAX = 4096         # characters: a box is text, and a log entry stays small


def box_problem(payload: Any) -> str:
    """Why the `box` a move carries is not taken, or "": it is a string of at most `BOX_MAX` characters (a hex string, in the
    release that makes one). Any game may carry one; no game reads it (B-ZERO-3)."""
    if not isinstance(payload, dict) or BOX_KEY not in payload:
        return ""
    box = payload[BOX_KEY]
    if isinstance(box, str) and 0 < len(box) <= BOX_MAX:
        return ""
    return f"`{BOX_KEY}` is a text of 1 to {BOX_MAX} characters (a later release seals a value in it); nothing reads it yet"


def as_played(payload: Any) -> Any:
    """`payload` as a game's own rules read it, in every place that applies a logged move (the relay, `verify`, the replay of
    a leave's table): without the witness (the record's, `without`) and without a `box` (a later release's, which decides no
    draw, no result and no clock: B-ZERO-3). A 2.1.3 game that refuses a key it does not know never sees either."""
    out = without(payload)
    if isinstance(out, dict) and BOX_KEY in out:
        return {k: v for k, v in out.items() if k != BOX_KEY}
    return out


def readings(witness: Mapping[str, Any]) -> list[tuple[str, int]]:
    """Every `(head, round first read)` a (well-formed) witness states: its `prev` and its `sights`."""
    return [(witness["prev"], witness["seen"]), *dict(witness.get("sights") or {}).items()]


# ── the table's start: what the log's first act names as its `prev` ─────────────────────────────────────────────

def start_hash(session_id: str, settings_sha256: str, closed: str) -> str:
    """The `prev` of a log's first act: sha256 over the table's id, the settings' sha256 (`game_settings`, the hash the
    players' signed claims carry) and the closed set of commitments (`rand.closed_hash`; of no commitments for a game
    that has none). Defined here, used by clients, the relay and every verifier."""
    return hashlib.sha256(rand._f(LABEL_START, session_id, settings_sha256, closed)).hexdigest()


def start_of(session: Mapping[str, Any]) -> str:
    """`start_hash` of the table as `session` (served, or a record) shows it; "" when the record cannot be read."""
    from emporia import game_settings
    try:
        commits = (((session.get("config") or {}).get("rand") or {}).get("commits")) or {}
        closed = rand.closed_hash([c for c in commits.values() if isinstance(c, dict)])
        return start_hash(str(session.get("session_id") or ""), game_settings.settings_sha256(session.get("config")),
                          closed)
    except (KeyError, TypeError, ValueError, AttributeError):
        return ""


def prev_for(head: Any, session: Mapping[str, Any]) -> str:
    """The `prev` an act names for a log whose last block is `head` ("GENESIS": no act yet, so the table's start)."""
    if head == GENESIS:
        return start_of(session)
    return head if rand.is_hex(head, 32) else ""


def head_of_chain(chain: Any) -> str:
    """The block hash of a log's last block ("GENESIS" when only the genesis entry is there, "" when the log has no entry or its
    last block names none): the ONE reading of a chain's head, the relay's (`session_audit.head_of`, over the file's last
    line) and a client's (over the audit chain it fetched, for a table that is over and serves no `log_head`) alike. An act
    kept beside the chain (`side`) is no block: it is looked past, as `expected_before` does."""
    for entry in reversed(chain if isinstance(chain, list) else []):
        if isinstance(entry, Mapping) and entry.get("side") is not True:
            head = entry.get("block_hash")
            return head if isinstance(head, str) else ""
    return ""


def kept_delivery(chain: Any, session: Mapping[str, Any], kept: Any) -> Any:
    """The round the model was handed its turn at, from `kept` (the record's `TURN_DELIVERED`: prev -> round), for the head
    the awaited step is at: the chain's last block, or, when blocks that are no move were appended after it (a closed-table
    confirmation, a round proof, a leave on a table that goes on), the head of any such block back to the last move. Newest
    first. The search stops at that move (or the genesis): a head before it is a head before the awaited step, never taken.
    None when the model was handed none of these heads."""
    if not isinstance(kept, Mapping):
        return None
    from emporia.game_kit import leavers
    for entry in reversed(chain if isinstance(chain, list) else []):
        if not isinstance(entry, Mapping) or entry.get("side") is True:
            continue
        head = entry.get("block_hash")
        seen = kept.get(prev_for(head, session)) if isinstance(head, str) and prev_for(head, session) else None
        if seen is not None:
            return seen
        if entry.get("genesis") or not leavers.not_a_move(entry):
            return None            # the last move (or the start): nothing before it can be the awaited step's head
    return None


def expected_before(chain: list[dict[str, Any]], i: int, start: str) -> str:
    """The `prev` the act at `chain[i]` must name: the block hash of the entry just before it, or the table's start when
    only the genesis entry (or nothing) is."""
    j = i - 1
    while j >= 0 and chain[j].get("side") is True:      # an act kept beside the chain is no block: look before it
        j -= 1
    if j < 0 or chain[j].get("genesis"):
        return start
    return str(chain[j].get("block_hash") or "")


# ── the relay ───────────────────────────────────────────────────────────────────────────────────────────────────

def relay_problem(witness: Any, head: str, now: float | None = None) -> tuple[str, str]:
    """`(kind, why)` for a witness the relay is asked to take, `head` being the `prev` it must name now (`prev_for`
    over the log's last block): `("", "")` when it holds. `kind` is `shape` (400), `changed` (409: the log moved since
    the signer read it: read again and sign again) or `ahead` (400: a round beyond what this relay can read, plus
    `round_gate.WITNESS_SLACK_ROUNDS`)."""
    if why := shape_problem(witness):
        return "shape", why
    if not head or witness["prev"] != head:
        return "changed", ("the log moved since you read it (your witness names another last entry than the table's "
                           "now): read the table and sign again")
    for rnd in (witness["seen"], *dict(witness.get("sights") or {}).values()):
        if round_gate.read_ahead(rnd, now):
            return "ahead", (f"your witness says you had read drand round {rnd}, which this relay cannot read yet: "
                             "your clock or your read of drand is ahead")
    return "", ""


def takes(get: Callable[[str], Any]) -> bool:
    """Whether the relay takes a witness (`/health`): `get(path)` answers the parsed body or raises."""
    try:
        health = get("/health")
    except Exception:  # noqa: BLE001 - a relay that cannot say so is not sent the key
        return False
    return isinstance(health, dict) and health.get(HEALTH) is True


# ── a client ────────────────────────────────────────────────────────────────────────────────────────────────────

def latest_round(now: float, get: Callable[[str], dict | None] | None = None) -> int:
    """THE reading a witness's `seen` (and the closed-table confirmation's) is made of: the newest drand round this
    machine can read at `now`. The round its own (beacon-corrected) clock is in, held against the round drand itself
    answers as its latest (asked of drand, never of the relay):

    * drand's round is later: it is the reading only when its signature verifies (`beacon.verify`, which also proves
      the time to the beacon clock). An answer with no true signature raises nothing: a round nobody published cannot
      be read, and a relay refuses a witness that names one.
    * the clock's round is later, by more than a relay tolerates (`round_gate.WITNESS_SLACK_ROUNDS`) and no more than a
      signed time may be ahead at all (`rand.MAX_RELAY_AHEAD_ROUNDS`): this machine's clock runs ahead, and the reading
      is drand's round plus that tolerance. Named by the clock alone, every act of this seat was refused as "read
      ahead" and it lost its games on the clock (audit 12-22). An answer further behind than that is a stale one and
      is not believed over the clock, and no answer lowers the reading under the round this machine has proven with a
      signature it checked (`beacon_clock.floor`, carried forward): a server that hands out an old round cannot make a
      seat sign that it had read less than it had.

    drand unreadable leaves the clock's round."""
    from emporia import beacon, beacon_clock
    latest = rand.round_at(now)
    get = get or beacon.http_get
    for base in beacon.DRAND_URLS:
        try:
            d = get(f"{base.rstrip('/')}/{rand.CHAIN_HASH}/public/latest")
        except Exception:  # noqa: BLE001 - an unreadable host is the next one, or the clock's own reading
            continue
        got = d.get("round") if isinstance(d, dict) else None
        if not is_round(got):
            continue
        if got > latest:
            if beacon.verify(got, str(d.get("signature") or "")):
                return got
            continue
        if round_gate.WITNESS_SLACK_ROUNDS < latest - got <= rand.MAX_RELAY_AHEAD_ROUNDS:
            proven = beacon_clock.floor()
            return min(latest, max(got + round_gate.WITNESS_SLACK_ROUNDS, 0 if proven is None else rand.round_at(proven)))
        return latest
    return latest


def newest() -> int:
    """`latest_round` now, by this machine's beacon-corrected clock."""
    from emporia import beacon_clock
    return latest_round(beacon_clock.now())


def head_of_session(sess: Mapping[str, Any] | None) -> str:
    """The `prev` a client names for the table it just read (`log_head` as the relay serves it), "" when the table
    shows none."""
    return prev_for(sess.get("log_head"), sess) if isinstance(sess, Mapping) else ""


#: The key, in this machine's record of a game, of `{head: round}`: the newest drand round read when this seat's MODEL was
#: first handed its turn at that head (a turn notice for it) or read the table at it (B-DUE-3). Never set by the bridge's own
#: read on the relay's `move_landed` frame, which the relay sends with no word to the model: a lapse is signed only for a
#: miss the model could have made.
TURN_DELIVERED = "turn_delivered"


def note_head(rec: dict[str, Any] | None, head: str, now_round: Callable[[], int] | None = None,
              delivered: bool = False) -> int | None:
    """Keep, in this machine's record of the game, the newest drand round read when `head` was first read, and return it
    (the first sight is the one that binds: a head already noted is left alone). `delivered`: the model was handed its turn
    at this head or read the table at it (a model's read, a turn notice): kept apart as `TURN_DELIVERED`, first time wins.
    Best effort."""
    if rec is None or not rand.is_hex(head, 32):
        return None
    if not isinstance(rec.get(ATTEMPTS), list):
        rec[ATTEMPTS] = []        # from the first read of the table this seat's record says what it tried to send (B-DUE-4)
    kept = rec.get("head_seen")
    if not isinstance(kept, dict):
        kept = rec["head_seen"] = {}
    if head not in kept:
        kept[head] = int((now_round or newest)())
        while len(kept) > _KEPT:
            kept.pop(next(iter(kept)))
    if delivered:
        given = rec.get(TURN_DELIVERED)
        if not isinstance(given, dict):
            given = rec[TURN_DELIVERED] = {}
        if head not in given:
            given[head] = int((now_round or newest)())     # the round of THIS delivery, not of an earlier bridge read
            while len(given) > _KEPT:
                given.pop(next(iter(given)))
    return kept[head]


#: The key, in this machine's record of a game, of the drand round at which this machine FIRST learned the game was over (the first
#: `session_completed` frame, `note_end`): written once, never reset or advanced by a frame the relay sends again. The client's wait
#: for a lapse (B-DUE-4) is measured to it, so a relay that ends a game at once and tells the client again later gets no signature.
END_SEEN = "end_seen"


def note_end(rec: dict[str, Any] | None, now_round: Callable[[], int] | None = None) -> int | None:
    """Keep the round the game's end was first seen at (`END_SEEN`, first time wins) and return it; None for no record."""
    if rec is None:
        return None
    if not (isinstance(rec.get(END_SEEN), int) and not isinstance(rec.get(END_SEEN), bool) and rec[END_SEEN] >= 1):
        rec[END_SEEN] = int((now_round or newest)())
    return rec[END_SEEN]


#: The key, in this machine's record of a game (the kept secret's file), of every act this client ATTEMPTED to send for it
#: (B-DUE-4): `[{"step", "kind", "at"}]`, written BEFORE the request goes out, whatever the answer. It is what lets a client
#: tell "I never acted" from "I acted and the relay dropped, refused or never answered it": only the first may sign a lapse.
ATTEMPTS = "attempts"
#: Kinds of attempt that could have been the act a table waited on (a confirmation and a round proof never are, but are kept).
ACT_KINDS = ("move", "reveal", "leave")
_ATTEMPTS_KEPT = 64
#: The step written for an attempt whose table step is not known: after every step, so it always blocks a lapse.
UNKNOWN_STEP = 2 ** 31


def play_of(sess: Any) -> tuple[int, str, list[str]] | None:
    """`(epoch, act, pending)`: the round of play (and the phase: `seal` or `open`) the table is in, by the clock, and whom it waits
    on, as the game says (`play_of` on its module: Tesseract v2 only). None for any other game or a record it cannot read. The
    one place the client tags what it did and what it was shown with a round of play (B-DUE-5)."""
    if not isinstance(sess, Mapping) or not isinstance((sess.get("state") or {}).get("data"), Mapping):
        return None
    try:
        from emporia import due_rounds
        module = due_rounds._module_of(sess)
        hook = getattr(module, "play_of", None)
        got = hook(dict(sess["state"]["data"])) if hook is not None else None
    except Exception:  # noqa: BLE001 - a table this cannot read has no tag, which signs nothing
        return None
    if (isinstance(got, tuple) and len(got) == 3 and isinstance(got[0], int) and not isinstance(got[0], bool)
            and isinstance(got[1], str) and isinstance(got[2], list)):
        return got[0], got[1], [str(p) for p in got[2]]
    return None


#: The tag of an act that is for no seal or open phase: a reveal sent once only secrets are owed (matches no `[epoch, phase]` a mark names).
SECRETS = (0, "secrets")


def _in_secrets(sess: Any) -> bool:
    """Whether the game says the table owes only secrets now (`in_secrets` on its module, Tesseract v2 only)."""
    try:
        from emporia import due_rounds
        hook = getattr(due_rounds._module_of(sess), "in_secrets", None)
        return bool(hook is not None and hook(dict(sess["state"]["data"])))
    except Exception:  # noqa: BLE001 - a table this cannot read has no tag, which signs nothing
        return False


def _play_tag(sess: Any, kind: str, payload: Any, act: str = "") -> list[list[Any]] | None:
    """The rounds of play an attempt may have been for: the one the table showed (`play_of`) and the one the act names (a seal or
    open names its `epoch`). None when the table shows none: an attempt with no tag blocks every phase lapse (B-DUE-5)."""
    shown = play_of(sess)
    if shown is None:
        # A reveal sent while the table shows only secrets owed (every seal and open phase over) is for no phase: its tag names
        # none (`SECRETS`), so it does not block a lapse for a seal or open the table closed on this seat before. Any other
        # act on a table that shows no round of play stays untagged, and blocks every phase lapse.
        return [list(SECRETS)] if kind == "reveal" and _in_secrets(sess) else None
    tag = [[shown[0], shown[1]]]
    ep = payload.get("epoch") if isinstance(payload, Mapping) else None
    if kind in ("move", "reveal") and isinstance(ep, int) and not isinstance(ep, bool):
        for phase in ((act,) if act in ("seal", "open") else ("seal", "open")):
            if [ep, phase] not in tag:
                tag.append([ep, phase])    # the phase the act names (both when the caller did not say which)
    return tag


def note_attempt(store: Callable[[], Any], kind: str, step: Any, now: float | None = None, sess: Any = None,
                 payload: Any = None, act: str = "") -> None:
    """THE one place an attempt is recorded: call it before sending a move, a reveal, a leave, a confirmation or a round proof
    for the table. `store`: the opener of this game's record (`lambda: Commitments(...)`, as `fill` takes). Best effort: a record
    that cannot be written leaves no attempt, and a record with no `attempts` list signs no lapse (`attempt_problem`).
    `sess`, `payload` and `act` (the table as the client read it, the act it is sending and its action type): tag the attempt with the round of play it was
    for (`play`, additive: an attempt without it, from an older client or a call that gave neither, can sign no phase lapse)."""
    from emporia import beacon_clock
    s = step if isinstance(step, int) and not isinstance(step, bool) and step >= 0 else UNKNOWN_STEP
    try:
        with store() as saved:
            kept = saved.get(ATTEMPTS)
            kept = kept if isinstance(kept, list) else []
            one = {"step": s, "kind": str(kind)[:24], "at": beacon_clock.now() if now is None else now}
            if sess is not None:
                one["play"] = _play_tag(sess, str(kind), payload, act)
            kept.append(one)
            saved[ATTEMPTS] = kept[-_ATTEMPTS_KEPT:]
    except Exception:  # noqa: BLE001 - a note that cannot be kept must not stop the act; the missing note blocks the lapse
        return


#: The key, in this machine's record of a game, of `{"<epoch>:<act>": {"round", "pending"}}`: the drand round this seat's MODEL was
#: first handed its turn at (or read the table at) for each round of play and phase, and whom the table then waited on (B-DUE-5).
PLAYS_HANDED = "plays_handed"
_PLAYS_KEPT = 32


def note_play(rec: dict[str, Any] | None, sess: Any, now_round: Callable[[], int] | None = None) -> None:
    """Keep, first sight wins, the round the model was handed its turn at for the round of play the table shows (`play_of`)."""
    shown = play_of(sess)
    if rec is None or shown is None:
        return
    kept = rec.get(PLAYS_HANDED)
    if not isinstance(kept, dict):
        kept = rec[PLAYS_HANDED] = {}
    key = f"{shown[0]}:{shown[1]}"
    if key not in kept:
        kept[key] = {"round": int((now_round or newest)()), "pending": shown[2]}
        while len(kept) > _PLAYS_KEPT:
            kept.pop(next(iter(kept)))


def attempt_problem(rec: Any, step: int, receipts: list[Any] | None) -> str:
    """Why this seat may not sign a lapse for the act the table waited on at `step` ("" when it may): its record is missing or
    unreadable, it ATTEMPTED an act (move, reveal, leave) at or after `step`, or it holds a receipt of the relay's at or after it
    (the relay took an act the log does not hold). Any doubt (an entry that is not one) refuses."""
    if not isinstance(rec, dict) or not isinstance(rec.get(ATTEMPTS), list):
        return "this machine keeps no record of what this seat tried to send for this game"
    for a in rec[ATTEMPTS]:
        if not (isinstance(a, dict) and isinstance(a.get("step"), int) and isinstance(a.get("kind"), str)):
            return "this machine's record of what this seat tried to send cannot be read"
        if a["kind"] in ACT_KINDS and a["step"] >= step:
            return "this seat sent an act for the step the table waited on (the relay may have dropped or refused it)"
    for r in receipts or []:
        n = r.get("step_number") if isinstance(r, dict) else None
        if not isinstance(n, int) or isinstance(n, bool) or n >= step:
            return "this seat holds the relay's receipt of an act at or after the step the table waited on"
    return ""


def phase_problem(rec: Any, aid: str, mark: Any, own_steps: set[int], receipts: list[Any] | None, now_lead: int) -> str:
    """Why this seat may not sign a lapse for the phase `mark` names (a `lapse.PHASE` mark: its `epoch` and `act`, "" when it may).
    Every guard of the end's lapse (`attempt_problem`) and one more: the client's own record must say, round of play by round of
    play, that the model was handed its turn for exactly this phase (the table showed it waiting on this seat) at least `now_lead`
    rounds before the act was due, and that nothing it tried to send was, or could have been, for it. A record with an attempt
    that carries no tag (an older client's, a leave) refuses: when unsure, no lapse."""
    if not isinstance(rec, dict) or not isinstance(rec.get(ATTEMPTS), list):
        return "this machine keeps no record of what this seat tried to send for this game"
    here = [mark.epoch, mark.act]
    for a in rec[ATTEMPTS]:
        if not (isinstance(a, dict) and isinstance(a.get("step"), int) and isinstance(a.get("kind"), str)):
            return "this machine's record of what this seat tried to send cannot be read"
        if a["kind"] not in ACT_KINDS:
            continue
        tag = a.get("play")
        if not (isinstance(tag, list) and tag and all(isinstance(t, list) and len(t) == 2 for t in tag)):
            return "an act this seat tried to send carries no round of play, so it may have been for this phase"
        if here in tag:
            return "this seat sent an act for this phase (the relay may have dropped or refused it)"
    if receipts is None:
        return "this machine's receipts for this game cannot be read"
    for r in receipts:
        n = r.get("step_number") if isinstance(r, dict) else None
        if not isinstance(n, int) or isinstance(n, bool) or n not in own_steps:
            return "this seat holds the relay's receipt of an act the signed log does not hold"
    given = (rec.get(PLAYS_HANDED) or {}).get(f"{mark.epoch}:{mark.act}") if isinstance(rec.get(PLAYS_HANDED), dict) else None
    if not (isinstance(given, dict) and is_round(given.get("round")) and isinstance(given.get("pending"), list)):
        return "this machine holds no record that this seat's model was given its turn for this phase"
    if aid not in given["pending"]:
        return "the table did not wait on this seat when its model was given the phase"
    if mark.round - given["round"] < now_lead:
        return "this seat first read its turn too late for the miss to be shown as its own"
    return ""


def note(rec: dict[str, Any] | None, sess: dict[str, Any], now_round: Callable[[], int] | None = None,
         delivered: bool = False) -> None:
    """Called on every read of the game: note the head the table shows (`delivered`: a read the model made, or its turn
    notice: see `note_head`)."""
    note_head(rec, head_of_session(sess), now_round, delivered)
    if delivered:
        note_play(rec, sess, now_round)


#: The key of this client's own record of a game that names its type: noted with the claim it signs (`note_claim`), where a
#: joiner has just checked the creator's signature over it. The start hash does not fix the type, so a relay that serves
#: another one later (whose acts name no round to wait for) could have this client sign "in time" for a late act.
#: A game never changes its type: once two have been signed for one game the note is "" for good, and the witness exact.
GAME = "game_type"


def note_game(saved: dict[str, Any], game: Any) -> None:
    """Note that this client signed for this game as a `game` (None: nothing to note). Never taken back: a join the relay
    says it did not take may still have been taken."""
    if game is not None:
        saved[GAME] = game if saved.get(GAME, game) == game else ""


def _sight_read(sess: Any, rec: Any) -> tuple[Any, bool, bool]:
    """`(the game's class or None, first sight, earlier sights)`: which of them any check of this game reads. When a machine
    first read a move is its person's business, so it is signed only for a check that needs it, and then only what that
    check asks (`witness_need`):
    * both, where an act names a round someone could have waited for (`witness_named`: another seat's sight covers it);
    * the first sight alone, where it answers for a deadline (`CLOCK_ROUNDS`) or a closed table (`Draws.commits`);
    * neither in any other game (Blotto): its acts say the round they were signed at, which their own time shows too.
    A game this release does not know, or one served as another type than this client's own record (`GAME`) names, or that
    the record does not name, is signed with both."""
    from emporia.beacon_game import BeaconGame
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    game = str(sess.get("module_type") or "") if isinstance(sess, Mapping) else ""
    cls = MODULE_REGISTRY.get(game) if isinstance(rec, Mapping) and game and rec.get(GAME) == game else None
    if cls is None or not issubclass(cls, BeaconGame):
        return None, True, True
    named = cls.DRAWS.turn is not None or cls.witness_named is not BeaconGame.witness_named
    return cls, named or bool(cls.CLOCK_ROUNDS or cls.DRAWS.commits), named


def tells_sight(sess: Any) -> bool:
    """Whether a witness of the game as served says when its signer first read the head (else the log is not needed for it;
    without a log the witness is exact, so a false type gains nothing here)."""
    return _sight_read(sess, {GAME: str(sess.get("module_type") or "")} if isinstance(sess, Mapping) else None)[1]


def log_from(get: Callable[[str], Any], sess: Any) -> Callable[[], Any]:
    """The `log` of `witness_for` over a client's own `get(path)` (the parsed answer, or raises): the table's signed log, None
    when it cannot be read. Asked only when the witness needs it (`witness_need`)."""
    def read_log() -> Any:
        try:
            if not tells_sight(sess):
                return None
            got = get(f"/sessions/{sess['session_id']}/audit")
        except Exception:  # noqa: BLE001 - with no log the witness is exact, as 2.1.3 signs it
            return None
        return got.get("chain") if isinstance(got, dict) else None
    return read_log


def witness_for(rec: dict[str, Any] | None, sess: dict[str, Any], now_round: Callable[[], int] | None = None,
                head: str = "", log: Callable[[], Any] | None = None, action: str = "",
                payload: Any = None) -> dict[str, Any] | None:
    """`{"prev", "seen"[, "sights"]}` for an act made on `sess` (the head just read, or `head`: the head of a log this
    client checked, which a reveal names), or None when this machine cannot say (no head shown). Only what a check of
    this game reads is told (`_sight_read`), and with `log` (`log_from`: the table's signed log) only its answer, not the
    moment (`witness_need.said`). `action` and `payload`: the move it is for (none for a leave, a confirmation, a proof)."""
    if rec is None:
        return None
    if head:
        note_head(rec, head, now_round)
    else:
        note(rec, sess, now_round)
        head = head_of_session(sess)
    kept = rec.get("head_seen") or {}
    seen = kept.get(head) if rand.is_hex(head, 32) else None
    if not is_round(seen):
        return None
    cls, first, earlier = _sight_read(sess, rec)
    if not first:
        return {"prev": head, "seen": max(seen, int((now_round or newest)()))}
    sights = {h: r for h, r in list(kept.items())[-(SIGHTS_MAX + 1):] if h != head and is_round(r)} if earlier else {}
    sights = dict(list(sights.items())[-SIGHTS_MAX:])
    out = {"prev": head, "seen": seen, **({"sights": sights} if sights else {})}
    if cls is None or log is None:
        return out
    from emporia import witness_need
    return witness_need.said(out, cls, sess, None if head == start_of(sess) else log(), action, payload)


#: The key of this client's own record of a game (the kept secret's file) that says it signed the `witness` guard for it
#: (B-WITNESS-8): set when it signs its claim, never read from the relay. A client that owes a witness never signs an act
#: without one, whatever /health answers at the time.
OWED = "witness_owed"
NOT_MADE = ("not sent: you signed that every act of yours in this game carries a witness (the log head you read and the "
            "drand round you first read it at), and this one cannot be made now ({why}). Nothing was sent and nothing is "
            "lost: try again in a moment. If this does not clear, the clock is the only fallback, as for any act that "
            "cannot be sent.")


class Unwitnessed(ValueError):
    """An act this client owes a witness (it signed the guard) that no witness can be made for now: it is not sent."""

    def __init__(self, why: str) -> None:
        super().__init__(NOT_MADE.format(why=why))


def owe(saved: dict[str, Any] | None, on: bool = True) -> None:
    """Record, in this game's record (`saved`, in place), that this client signed the `witness` guard for it (or, `on`
    False, that its claim was not taken)."""
    if saved is None:
        return
    if on:
        saved[OWED] = True
    else:
        saved.pop(OWED, None)


def served(sess: Any, me: str) -> bool:
    """Whether the session as served carries `me`'s own settings claim with the `witness` guard. It can only ADD the
    obligation (the safe direction: a relay that serves a guard that is not there only makes this client insist on
    witnesses, and it cannot take away one the record holds), so no signature is checked here. It is what a client whose
    record was lost (a restore, another machine, a secret file never written) still knows of what it signed."""
    claim = ((((sess or {}).get("creation") or {}).get("joins") or {}).get(me) or {}).get("settings") \
        if isinstance(sess, dict) and me else None
    return isinstance(claim, dict) and isinstance(claim.get("guards"), list) and "witness" in claim["guards"]


def owed(rec: Any, sess: Any = None, me: str = "") -> bool:
    """Whether this client owes a witness on every act of this game: its own record of the claim it signed says so
    (`OWED`), or the session as served carries its own claim with the guard (`served`, which only adds). THE one question
    every act path asks; `sess` and `me` (this seat's name) are given wherever the session is at hand."""
    return (isinstance(rec, dict) and rec.get(OWED) is True) or served(sess, me)


def note_claim(store: Callable[[], Any], claim: Any, game: str, on: bool = True) -> None:
    """Record in this game's record (`store()`) the type of the `game` (`GAME`), the settings `claim` this client signs for it
    (its hash, `game_settings.note_signed`) and that it carries the `witness` guard (`on` False: the claim was not taken, so nothing is kept or owed). Called before the create or join is sent, never from what the
    relay serves: the client's own signed claim decides whether it signs a witness on every act (B-WITNESS-8)."""
    if not isinstance(claim, dict):
        return
    from emporia import game_settings
    with store() as saved:
        if saved.get("s") or not on:        # a game with a kept secret: the settings a signed end reads a limit from
            game_settings.note_signed(saved, claim, on)
        if "witness" in (claim.get("guards") or []):
            owe(saved, on)
            note_game(saved, game)


def owes(store: Callable[[], Any], sess: Any = None, me: str = "") -> bool:
    """`owed` of the record `store()` opens (as `fill` takes it); a record that cannot be opened owes what the served
    session says."""
    try:
        with store() as saved:
            return owed(saved, sess, me)
    except Exception:  # noqa: BLE001 - an unreadable record owes nothing of its own
        return served(sess, me)


def wants(cls: Any, action: str = "") -> bool:
    """Whether an act of this game carries a witness: any act of a game that declares what it draws from the beacon."""
    from emporia.beacon_game import Draws
    draws = getattr(cls, "DRAWS", None)
    return isinstance(draws, Draws) and bool(draws.table or draws.turn or draws.creation)


def fill(cls: Any, action: str, payload: Any, sess: dict[str, Any], store: Callable[[], Any],
         relay_takes: Callable[[], bool], now_round: Callable[[], int] | None = None, head: str = "",
         me: str = "", log: Callable[[], Any] | None = None) -> Any:
    """`payload` with the witness added, for the act `action` of the game whose module is `cls`: the one place a
    client puts it on a move. Left as it is when the game draws nothing or the payload names a witness already. A seat
    that signed the guard (`owed`, from its own record or the served claim of `me`) is always given one: `relay_takes()` is not asked, and when none
    can be made (no head shown) this raises `Unwitnessed` and nothing is sent. Any other seat gets one only where
    `relay_takes()` (`takes` over /health) says so. `store` opens this player's record of the game (the kept secret's
    file), `log` reads the table's signed log (`log_from`). Call it last, on the payload that is signed: the game's own
    checks of a move do not know the key."""
    if not wants(cls, action) or not isinstance(payload, dict) or KEY in payload:
        return payload
    with store() as saved:
        owing = owed(saved, sess, me)
        if not owing and not relay_takes():
            return payload
        w = witness_for(saved, sess, now_round, head, log, action, payload)
        if w is None and owing:
            raise Unwitnessed("the log head of the table could not be read")
    return {**payload, KEY: w} if w else payload


# ── a verifier ──────────────────────────────────────────────────────────────────────────────────────────────────

def read(chain: list[dict[str, Any]], seat: list[str], start: str, named: Mapping[int, int], *,
         required: bool = False, unused: frozenset[int] | set[int] = frozenset(),
         guarded: frozenset[str] | set[str] = frozenset()) -> tuple[str, str]:
    """`(status, why)` for every witness the signed log holds: the one reading, from whatever act carries one.
    `chain`: the whole log (genesis entry included) whose signatures the caller checked; `seat[i]`: whose act entry
    `i` is; `start`: `start_of` the table; `named`: `{entry index: the drand round the act names}` (the game says which
    acts name one); `required`: an act with no witness is a FAIL (a game no 2.1.2 client plays); `unused`: acts whose
    round no later turn draws from; `guarded`: the seats whose signed settings carry the `witness` guard
    (`game_settings.signs_witness`): an act of one of them with no witness is a FAIL (B-WITNESS-8), except a v1 leave.
    An act of a kind this release does not know (`leavers.is_unknown_act`) is skipped: no witness of it is read or
    counted as a cover (a relay could have made one), and the reading says "unchecked" for it (B-ZERO-2).

    FAIL: a malformed witness; a `prev` that is not the entry just before (entries were put in, taken out, moved or
    swapped after the signer read the log: with a strict `prev` every later act of another seat pins the earlier
    entries); a `sights` head that is not a block before the act; an act whose own `seen` has reached the round it
    names; with `required`, an act with no witness. "unchecked": acts with no witness (a 2.1.2 client), a leave the relay
    took on its own word for a 2.1.2 client (no seat signed it), and a named
    round no other seat's act covers (`covers`). OK otherwise."""
    from emporia.beacon_game import FAIL, OK, UNCHECKED
    from emporia.game_kit import leavers
    block_at = {e["block_hash"]: i for i, e in enumerate(chain) if isinstance(e, dict) and isinstance(e.get("block_hash"), str)}
    bare: list[int] = []
    guarded_bare: list[int] = []      # an act with no witness by a seat that signed it takes one on every act
    unknown = {i for i, e in enumerate(chain) if leavers.is_unknown_act(e)}
    relayed: list[int] = []      # a leave the relay took on its own word (a 2.1.2 client's bare abandon): no seat signed it
    for i, e in enumerate(chain):
        if not isinstance(e, dict) or e.get("genesis"):
            continue
        w = of(e)
        what = f"entry {i} ({seat[i]} {e.get('action')})"
        if leavers.is_unsigned_leave(e):
            relayed.append(i)       # never a FAIL for a missing witness (`required`): no seat signed one to leave out
            continue
        if i in unknown:
            continue                # an act of a newer version: its witness is not read, and covers nothing
        if w is None:
            bare.append(i)
            if seat[i] in guarded and not (leavers.is_leave(e) and not leavers.v2_leave(e)):
                guarded_bare.append(i)
            continue
        if why := shape_problem(w):
            return FAIL, f"{what}: {why}"
        if w["prev"] != expected_before(chain, i, start):
            return FAIL, (f"{what} says the last entry its signer read was another than the one just before it in the "
                          "log: entries were put in, taken out, moved or swapped after it was signed")
        for head in dict(w.get("sights") or {}):
            if head != start and block_at.get(head, i) >= i:
                return FAIL, f"{what} lists a sight of a block that is not in the log before it"
    if guarded_bare:
        i = guarded_bare[0]
        return FAIL, (f"entry {i} ({seat[i]} {chain[i].get('action')}) carries no witness, and {seat[i]} signed that its "
                      "acts in this game do: the witness was taken off the act, or the act is not its client's")
    if required and bare:
        i = bare[0]
        return FAIL, (f"entry {i} ({seat[i]} {chain[i].get('action')}) carries no witness: this game takes none from an "
                      "older client, so its place in the log is not shown")
    uncovered: list[str] = []
    for i, rnd in sorted(named.items()):
        own = of(chain[i])
        if isinstance(own, dict) and is_round(own.get("seen")) and own["seen"] >= rnd:
            return FAIL, (f"entry {i} ({seat[i]}'s {chain[i].get('action')}) names drand round {rnd}, and its own witness "
                          f"says its signer had read round {own['seen']} by then: the round was named after it could "
                          "be known")
        if i in unused:
            continue
        if any(j not in unknown and seat[j] != seat[i] and isinstance(w := of(chain[j]), dict) and not shape_problem(w)
               and any(block_at.get(h, -1) >= i and covers(s, rnd) for h, s in readings(w))
               for j in range(i + 1, len(chain)) if not chain[j].get("genesis")):
            continue
        uncovered.append(f"{seat[i]}'s {chain[i].get('action')} (entry {i}, round {rnd})")
    said: list[str] = []
    if unknown:
        said.append(f"{len(unknown)} act(s) were not read here: each is {leavers.UNKNOWN_NOTE}")
    if relayed:
        said.append(f"{len(relayed)} unsigned leave(s) were taken from a 2.1.2 client on the relay's word (nothing signed them), so "
                    "that the seat left, and its place in the log, rest on the relay")
    if bare:
        said.append(f"{len(bare)} act(s) carry no witness (a client before 2.1.3), so their place in the log, and when "
                    "they were taken, rests on the relay")
    if uncovered:
        said.append(f"{len(uncovered)} act(s) name a drand round that no other seat's signed witness shows was named in "
                    f"time ({uncovered[0]}{', ...' if len(uncovered) > 1 else ''}): a seat that first read the move only "
                    "after its round was public, or no later act by another seat. A relay working with that act's player "
                    "could have taken it late")
    if said:
        return UNCHECKED, "; ".join(said)
    return OK, "every act is witnessed in the log's order, and every round an act names is covered by another seat's read"
