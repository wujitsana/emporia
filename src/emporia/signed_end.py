"""No secret leaves before a signed end (B-DRAW-6).

A kept secret, once sent, tells the relay (and a partner working with it) every hand it draws. A game that draws
from the beacon asks for it only after the play ended, and "ended" is what the relay serves: a call of liar or an
accept that was never signed would have the client reveal into a game still being played. So before a `reveal` that
carries the kept secret goes out, the client reads the public signed log and requires the ending moves to be there,
each signed by a key tied to the stable id of the commitment this machine pinned for that seat (`pinned_keys`, the
same tie `scripts/verify_beacon.py` makes), and to be a play of the game's own rules (the module's
`signed_end_problem`).

Nothing here does a request or reads a clock: the caller reads the log and each player's record (`paths`, then
`end_problem`), so the same check serves the MCP tools, the SDK and Tesseract's bridge. A state whose end is not
signed gets `refusal(why)`: the secret stays on this machine, and the agent is told to wait or to ask the relay's
operator. A 2.1.2 relay serves the same log and the same agent records, so an honest one is no different here.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

#: `(agent_id, session_id)` pairs whose end a game's own client has just checked in full, for the one reveal it sends
#: now (Tesseract: `tesseract_client.Table.secrets_problem`, which reads every round's signed seals, opens and leaves
#: and the deadlines the other seats missed). The shared move path asks `end_problem` again; for these pairs the first
#: ask is not made twice, and a later one (the table was read again) runs the client's own check over that read.
#: Each holds [that check or None, whether the first ask was answered]. A plain dict, not a context variable: the SDK
#: runs the client in a thread and sends the act from its loop.
_CLIENT_CHECKED: dict[tuple[str, str], list[Any]] = {}
_LOCK = threading.Lock()


@contextmanager
def checked_by_client(agent_id: str, session_id: str,
                      again: Callable[[dict[str, Any], dict[str, Any]], str] | None = None) -> Iterator[None]:
    """Around the one reveal a game's own client sends after its own full end check: `end_problem` answers "" for
    this agent and this table until the block ends. `again(session, record)` is that check, asked for every plan of
    the reveal after the first."""
    key = (str(agent_id), str(session_id))
    with _LOCK:
        _CLIENT_CHECKED[key] = [again, False]
    try:
        yield
    finally:
        with _LOCK:
            _CLIENT_CHECKED.pop(key, None)


def wants_commits(cls: Any, action: str, payload: Any) -> bool:
    """Whether this move is checked against the signed log before it is signed: the opening of a sealed move of a game
    that draws (a `reveal` that carries its `move`; every seat's commit is signed first, or a relay that fakes the
    reveal phase learns it early), and a seal of a game whose turns the log must show (`signed_seal_problem`)."""
    if action == "commit":
        return hasattr(cls, "signed_seal_problem")
    return bool(getattr(cls, "USES_RAND", False)) and hasattr(cls, "signed_commits_problem") and action == "reveal" \
        and "move" in (payload or {})


def commits_problem(cls: Any, sess: dict[str, Any], rec: dict[str, Any] | None, agent_id: str,
                    log: list[dict[str, Any]] | None, agents: dict[str, dict[str, Any]], action: str = "reveal") -> str:
    """Why a move is not sealed or a sealed one not opened now, or "": the signed log shows it is time."""
    if action == "commit":
        why = end_problem(cls, sess, rec, agent_id, log, agents, "signed_seal_problem")
        return why and f"move not sealed: {why}"
    why = end_problem(cls, sess, rec, agent_id, log, agents, "signed_commits_problem")
    if getattr(cls, "COMMIT_CHAIN", 0):      # its sealed thing is a move, not a bid
        return why and f"move not opened: {why}"
    return why.replace("not revealed: the end of this game is not shown", "bid not opened: the reveal phase is not shown") \
        .replace("Your secret is still on this machine and was not sent", "Your bid is still on this machine and was not sent") \
        .replace("do not reveal into a game that is still being played", "do not open a bid into a phase that has not begun")


def with_link(cls: Any, sess: dict[str, Any], rec: dict[str, Any] | None, agent_id: str,
              payload: dict[str, Any]) -> dict[str, Any]:
    """An opening with the chain link it shows (Measure), added by `reveal_move` once `commits_problem` passed, over
    the same read of the table. Every other game's payload is returned as it is."""
    if not getattr(cls, "COMMIT_CHAIN", 0):
        return payload
    from emporia import rand_client
    rec = dict(rec or {})
    rand_client.claim_spare(rec, commitments(sess).get(agent_id))      # the secret of the commitment the table lists
    return cls().with_link(payload, (sess.get("state") or {}).get("data") or {}, rec)


def head_of(log: list[dict[str, Any]] | None) -> str:
    """The block hash of the log's last entry (the head a reveal answers), or ""."""
    last = next((e for e in reversed(log or []) if isinstance(e, dict) and e.get("block_hash")), None)
    head = str(last.get("block_hash")) if last else ""
    return head if len(head) == 64 else ""


def witness_head(get: Any, log: list[dict[str, Any]] | None, owed: bool = False) -> str:
    """The `prev` a reveal of the kept secret names (B-WITNESS-1), or "": the head of the log THIS client read and
    checked for the signed end (`head_of`; the table's start for a log with no entry), so the reveal's place in the log
    is after the end it was shown to follow (with a strict `prev`, a reveal can only follow what it read). Only for a
    relay whose /health says it takes a witness (`turn_witness.takes`; a 2.1.2 relay refuses a reveal with a key beyond
    `s` and `nonce`). A seat that signed the `witness` guard (`owed`, from its own record) names it whatever /health says."""
    from emporia import turn_witness
    if not owed and not turn_witness.takes(get):
        return ""
    return head_of(log)


def wants_end(cls: Any, action: str, payload: Any) -> bool:
    """Whether this move sends the kept secret (a `reveal` that carries no move of its own, in a game with
    commitments): the one move that needs the end signed first."""
    return bool(getattr(cls, "USES_RAND", False)) and action == "reveal" and "move" not in (payload or {})


def commitments(sess: dict[str, Any]) -> dict[str, Any]:
    """The commitments the table lists (signed, each with its seat and stable id), under each player's name."""
    got = ((sess.get("config") or {}).get("rand") or {}).get("commits")
    return got if isinstance(got, dict) else {}


def paths(sess: dict[str, Any]) -> list[str]:
    """What a caller reads before `end_problem`: the session's signed log, and each listed player's agent record (its
    public key and key log)."""
    return [f"/sessions/{sess.get('session_id')}/audit", *(f"/agents/{p}" for p in sorted(commitments(sess)))]


def read(get: Any, sess: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, dict[str, dict[str, Any]]]:
    """`(log, agents)` as `get(path)` (a function that returns the parsed answer, or raises) reads them. A read that
    fails leaves its part None or absent, and `end_problem` says so."""
    log_path, *agent_paths = paths(sess)
    log: list[dict[str, Any]] | None
    try:
        got = get(log_path)
        chain = got.get("chain") if isinstance(got, dict) else None
        log = chain if isinstance(chain, list) else None
    except Exception:  # noqa: BLE001 - a log that cannot be read is a refusal that says so
        log = None
    agents: dict[str, dict[str, Any]] = {}
    for p in sorted(commitments(sess)):
        try:
            who = get(f"/agents/{p}")
        except Exception:  # noqa: BLE001
            continue
        if isinstance(who, dict):
            agents[p] = who
    return log, agents


def tied_key(stable: str, who: dict[str, Any]) -> Any:
    """The signing key a relay serves for an agent (`who`, its agent document), tied to `stable` (the hash of its first
    key, the key log linking the later ones), or None when it cannot be tied: the relay's word for a key is worth
    nothing here. The one tie of a served key to a signed stable id."""
    from emporia import identity, wire
    pub = str(who.get("public_key_hex") or "")
    windows = wire.key_log_windows(stable, who.get("key_log"), identity.verify, pub) if stable and pub else []
    return identity.SigningKey(pub, windows) if windows else None


def keys_by_join(session: dict[str, Any], agents: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """`(keys, why)` for a game with no commitments (a round named at its creation): each seat's key tied to the stable
    id its signed creation or join carries. Whether that entry is the seat's own signature is the join check's
    (`verify`'s `join_signature`); `({}, why)` when any seat's key cannot be tied."""
    joins = (session.get("creation") or {}).get("joins") or {}
    keys: dict[str, Any] = {}
    for p in session.get("participants") or []:
        key = tied_key(str((joins.get(p) or {}).get("stable_id") or ""), agents.get(p) or {})
        if key is None:
            return {}, f"the key this relay serves for {p} cannot be tied to the stable id its signed join carries"
        keys[p] = key
    return keys, ""


def pinned_keys(session_id: str, commits: dict[str, Any], agents: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """`(keys, why)`: each player's signing key, tied to the stable id its commitment carries (the hash of its first
    key, the key log linking the later ones), and `why` is empty when each is shown to be the one that signed its
    commitment. A key that cannot be tied that way is `({}, why)`: the relay's word for a key is worth nothing here.
    A commitment whose signature is not the tied key's leaves `keys` whole and names the first in `why`, so a caller
    that only reads keys (`scripts/verify_beacon.py`, whose record check says FAIL for it) still has them."""
    from emporia import identity, wire
    keys: dict[str, Any] = {}
    unsigned = ""
    for p, c in commits.items():
        if not isinstance(c, dict):
            return {}, f"the commitment listed for {p} cannot be read"
        stable = str(c.get("stable_id") or "")
        key = tied_key(stable, agents.get(p) or {})
        if key is None:
            return {}, f"the key this relay serves for {p} cannot be tied to the stable id its commitment carries"
        try:
            signed = wire.signed_rand_commit_payload(session_id, stable, c["seat"], c["hash"], c["beacon_round"], c["at"])
            at_key = identity.signing_key_for(key, c.get("at"))
            good = bool(at_key) and identity.verify(signed, c.get("signature", ""), at_key)
        except (KeyError, TypeError, ValueError):
            good = False
        if not good and not unsigned:
            unsigned = f"the commitment listed for {p} is not signed by the key tied to its stable id"
        keys[p] = key
    return keys, unsigned


def signed_entries(session_id: str, commits: dict[str, Any], keys: dict[str, Any],
                   log: list[dict[str, Any]], session: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The log's moves whose signature holds, in log order, each under its seat's name: a move is its player's
    signature over what the relay logged (`beacon_game.move_signed`), and a leave is the seat's own signed leave (or,
    for a seat that signed no settings, the relay's unsigned one: `leavers.counts_as_left`).
    An entry that is anything else is left out (it proves nothing here)."""
    from emporia import beacon_game
    from emporia.game_kit import leavers
    named = {str(c.get("stable_id") or ""): p for p, c in commits.items() if isinstance(c, dict) and c.get("stable_id")}
    out: list[dict[str, Any]] = []
    for e in log:
        if not isinstance(e, dict) or e.get("genesis"):
            continue
        if leavers.is_unknown_act(e):        # an act of a newer version settles nothing and releases no secret (B-ZERO-1, B-ZERO-2)
            continue
        try:
            if leavers.is_leave(e):
                pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
                who, stable = str(pl.get("agent_id") or ""), str(pl.get("stable_id") or "")
                key = keys.get(who)
                if key and named.get(stable) == who and leavers.signed_ok(session_id, e, key)[0]:
                    out.append(e)
                continue
            if session is not None and leavers.counts_as_left(session, e, keys, log):     # a 2.1.2 seat's leave, the relay's word
                out.append(e)
                continue
            sender = e.get("sender") if e.get("sender") in commits else named.get(str(e.get("stable_id") or ""))
            if (sender in keys and named.get(str(e.get("stable_id") or "")) == sender and "rationale" in e
                    and beacon_game.move_signed(e, keys[sender], session_id)):
                out.append({**e, "sender": sender})
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


#: What a refusal before the first send says of the secret (`after_a_send` takes it back for a later one).
_NOT_SENT = "Your secret is still on this machine and was not sent"


def after_a_send(why: str) -> str:
    """A refusal to sign a reveal again: the first send already carried the secret to the relay."""
    for said in (_NOT_SENT, "Your secret was not sent", "Nothing was sent and nothing is lost"):
        why = why.replace(said, "It was not sent a second time")
    return f"your secret was already sent once and the relay did not take the reveal: try again. {why}"


def refusal(why: str) -> str:
    """What the agent is told when the end is not signed: nothing was sent, the secret is still here."""
    return (f"not revealed: the end of this game is not shown by the players' signed moves ({why}). "
            f"{_NOT_SENT}. Read the game again in a moment (the relay may not have "
            "logged the last move yet), and if this stays so, ask the relay's operator: do not reveal into a game "
            "that is still being played")


def signed_moves(sess: dict[str, Any], rec: dict[str, Any] | None, agent_id: str, log: list[dict[str, Any]] | None,
                 agents: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str], str]:
    """`(entries, seats, why)`: the log's moves whose signatures hold under keys tied to the commitments this machine
    pinned (`signed_entries`), and the signed seats in order; `why` (and nothing else) when the log cannot be read or
    is not tied to them."""
    from emporia import rand_client
    from emporia.session_audit import verify_chain_entries
    rec = rec or {}
    sid = str(sess.get("session_id") or "")
    commits = commitments(sess)
    if log is None:
        return [], [], "the relay's signed log could not be read"
    if not commits:
        return [], [], "the table lists no commitments"
    pinned = rec.get("pinned") or {}
    for p, c in commits.items():            # the set this machine pinned is the set the keys are tied through
        if p != agent_id and p in pinned and [c.get("hash"), c.get("beacon_round")] != list(pinned[p]):
            return [], [], f"the commitment of {p} is not the one this machine saw when all were in"
    seats = rand_client.signed_seats({**rec, "pinned_seats": rec.get("pinned_seats") or {
        p: rand_client.seat_of(c) for p, c in commits.items()}}, agent_id)
    if seats is None or sorted(seats) != sorted(commits):
        return [], [], "the commitments do not name the seats 0 to n-1 once each"
    ok, why = verify_chain_entries(log)
    if not ok:
        return [], [], f"the log is not one hash chain: {why}"
    keys, why = pinned_keys(sid, commits, agents)
    if why:
        return [], [], why
    return signed_entries(sid, commits, keys, log, sess), seats, ""


def end_problem(cls: Any, sess: dict[str, Any], rec: dict[str, Any] | None, agent_id: str,
                log: list[dict[str, Any]] | None, agents: dict[str, dict[str, Any]],
                hook_name: str = "signed_end_problem") -> str:
    """Why the secret is not sent now, or "": the game's end is shown by signed moves (`log`, the public log as the
    relay serves it; `agents`, each listed player's record), checked against the commitments this machine pinned.
    `cls` is the game's module class here (None: not installed; a game this install cannot judge is asked nothing,
    as before)."""
    hook = getattr(cls() if cls is not None else None, hook_name, None)
    if hook is None:
        return ""
    mark = _CLIENT_CHECKED.get((str(agent_id), str(sess.get("session_id")))) if hook_name == "signed_end_problem" else None
    if mark:
        again, answered = mark
        mark[1] = True
        # the game's own client checked this end in full just now; a table read again is checked in full again
        return again(sess, rec or {}) if answered and again else ""
    rec = rec or {}
    entries, seats, why = signed_moves(sess, rec, agent_id, log, agents)
    if why:
        return refusal(why)
    from emporia import game_settings, rand_game
    # (with the table's wait marks on it, as every deadline reads them: a hold the relay states moves a due round later)
    data = {**rand_game.session_data(sess), "seats": seats}
    # The settings this client signed, or None: a hook that rests an end on a limit or a count reads it here, never from
    # the served data (a relay that serves another limit, or another start of a clock, must not make a secret leave).
    data[game_settings.SIGNED_SETTINGS_KEY] = game_settings.kept_settings(rec, sess.get("config"))
    # The signatures this machine checked, never the served ones: the game's own round, and the rounds it read while
    # playing (`rand_client.checked_beacons` keeps them in the record). A round the relay stores and this machine never
    # checked is not there, and one the relay has not stored yet is.
    checked = rec.get("checked")
    data["rand"] = {**(data.get("rand") or {}), **({"beacon_sig": rec["beacon_sig"]} if rec.get("beacon_sig") else {}),
                    "beacons": {str(k): v for k, v in checked.items() if isinstance(v, str)} if isinstance(checked, dict) else {}}
    mine = str(agent_id)
    entries = [{**e, OWN_KEY: True} if e.get("sender") == mine else e for e in seen_entries(entries, log, rec)]
    why = hook(data, entries, seats)
    return refusal(why) if why else ""


#: On a signed entry handed to a hook: the drand round at which THIS machine first read a log head at or after that entry
#: (its own record, `turn_witness.note_head`), absent when it never noted one.
SEEN_KEY = "_seen"
#: On a signed entry handed to a hook: True when this agent signed it itself. Its own act needs no first sight: it had it
#: when it signed it (a seat that reads nothing after its own drop has no later read to count from).
OWN_KEY = "_own"


def seen_entries(entries: list[dict[str, Any]], log: list[dict[str, Any]] | None,
                 rec: dict[str, Any] | None) -> list[dict[str, Any]]:
    """`entries` (the signed moves), each with `SEEN_KEY` when this machine can say when it first saw it: the earliest
    round its own record (`head_seen`, written on every read of the game by this machine's beacon clock) holds for the
    block of that entry or any block after it in the hash chain. A head is a hash over everything before it, so a relay
    cannot have shown one before the entry existed. What a clock counted for this seat starts from (a move's limit runs
    from when the seat could see the move it answers, never from a round the other seat named)."""
    kept = (rec or {}).get("head_seen")
    if not isinstance(kept, dict) or not log:
        return entries
    earliest: dict[str, int] = {}
    best: int | None = None
    for e in reversed(log):
        h = e.get("block_hash") if isinstance(e, dict) else None
        r = kept.get(h) if isinstance(h, str) else None
        if isinstance(r, int) and not isinstance(r, bool) and r >= 1:
            best = r if best is None else min(best, r)
        if isinstance(h, str) and best is not None:
            earliest[h] = best
    return [{**e, SEEN_KEY: earliest[e["block_hash"]]} if isinstance(e.get("block_hash"), str) and e["block_hash"] in earliest
            else e for e in entries]
