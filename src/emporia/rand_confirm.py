"""The closed-table confirmation of `emporia:rand:v1` (B-COMMIT-6). Pure: no request, no clock of its own.

A table's round is the latest any commitment names, and a relay could show each seat a different last commitment,
or add one after the round is known, with nothing in the record to show it. Each seat that declared it (its create or
join carried `rand_confirm`) and is not the last to join therefore signs, once the table is full and before its round
can be known, "I saw this closed set" as an act like any other (`wire.signed_rand_confirm_payload`): its `witness`
(`emporia.turn_witness`) names the log head it read, strictly, and the newest drand round it could read, which must
be `turn_witness.MARGIN_ROUNDS` before the table's round. A confirmation witnesses the set: it never moves the round,
so nobody who supplies one last can choose the draw.

* The relay refuses the join that would close a table of declared seats with less than `MIN_WINDOW_S` before the
  cutoff (`near_round`: nothing is seated, and the answer names the round to name), and states the rule at the table's
  start in `state.metadata["rand_confirm"]` (never in `state.data`, which a replay and an older verifier read): `rule`. It takes a confirmation on its route (`payload_problem`, its own checks
  before the signature), keeps it in the same block, and ends the table with no loser when an owed seat has none by
  `round_gate.confirm_by` (`missing`). Only seats that declared are owed, so a seat of an older client never causes
  an end.
* Each kept confirmation also joins the public log (sender "table" as a leave's, action `rand_confirm`, the signed
  payload with the seat's `agent_id`; no step: `game_kit.leavers.is_confirm`, not a move to any reader). A reader of
  the record (`record_problem`: `verify`, the export check, the scripts, through `beacon_game._committed`) takes the
  log's confirmations as the evidence, each its seat's own word: its signature under the seat's key of its time (the
  entry's), `closed` the hash of the record's commitments, the round the record's, the reading far enough before it.
  A confirmation over a different set FAILs: that is a relay that showed that seat a set the record does not hold.
  Every seat but the last to join owes one; a seat with none in the record (a 2.1.2 client, a relay that states no
  rule, or one that kept it away) reads "unverified", and a game that was played while the relay marked a seat
  `unconfirmed` is a FAIL (the relay ended the table for that, so nothing was to be played). `REQUIRED` False (the
  suite's legacy mode) owes nothing but what the rule or a declaration names.

Imports `emporia.rand`, `emporia.round_gate`, `emporia.turn_witness`; `identity` and `wire` when a signature is checked.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from emporia import rand, round_gate, turn_witness

#: Where a table keeps its rule and the confirmations: `state.metadata[RULE_KEY]`.
RULE_KEY = "rand_confirm"
#: A record is read as owing a confirmation from every seat but the last to join. The suite's legacy mode (made-up
#: rounds, `conftest.rand_testmode`) cannot confirm a round that is already past, and sets it False.
REQUIRED = True
REQUIRED_WINDOW_OFF = False      # a test with a table whose round is near switches the window off (`near_round`)
FAIL_, UNCHECKED_ = "fail", "unchecked"      # the verdicts of `beacon_game` (named here to import nothing from it)


#: The hash domain of `retry_share`.
RETRY_DOMAIN = "emporia:confirm-retry:v1"


def retry_share(me: str, session_id: str, attempt: int) -> float:
    """Where in its range a seat's wait before try `attempt` of a confirmation falls: 0.0 up to (not including) 1.0,
    from a SHA-256 over the seat, the table and the try. No draw and no clock: the same on every machine and under any
    `PYTHONHASHSEED`, different for each seat, and independent from one try to the next. (Python's own `hash()` of
    the three moved every seat by nearly the same amount from one try to the next, so two seats that raced once went
    on racing.)"""
    digest = hashlib.sha256(rand._f(RETRY_DOMAIN, me, session_id, int(attempt))).digest()
    return int.from_bytes(digest[:8], "big") / 2 ** 64


def table_round(commits: dict[str, Any]) -> int:
    """The round the table draws from: the latest any commitment names."""
    return max(int(c["beacon_round"]) for c in commits.values())


def owed_of(confirming: Any, players: list[str]) -> list[str]:
    """The seats that owe a confirmation: those that declared one, except the last to join (it has seen every
    commitment when it signs its own)."""
    declared = set(confirming) if isinstance(confirming, (list, tuple, set)) else set()
    return [p for p in players[:-1] if p in declared]


#: The seats that confirm a closed table have at least this long for it, from the table's start to `confirm_by`: no step
#: may need a model turn inside a few seconds. The relay refuses the join that would close such a table with less
#: (`near_round`): the least a commitment may name is 30 s ahead, and clients name 90 s.
MIN_WINDOW_S = 60


def near_round(commits: dict[str, Any], players: list[str], confirming: Any, now_ts: float | None = None) -> int:
    """B-COMMIT-6: 0 when the join that closes this table may be taken, else the least round its joiner may name.
    `commits` are the full table's, the joiner's among them, `players` the seats in order, the joiner last. A table
    whose seats owe a confirmation (`owed_of`) and whose round would leave them less than `MIN_WINDOW_S` before
    `round_gate.confirm_by` at `now_ts` (default: now) is not closed by this join: the rule would be owed with no time
    to sign it, and whatever the last joiner names, a seat that declared must not be stopped or dropped for it. A table
    that owes none (older clients, nobody declared) takes any round a commitment may name, as before."""
    if REQUIRED_WINDOW_OFF or not owed_of(confirming, players) or any(p not in commits for p in players):
        return 0
    now = round_gate._now(now_ts)
    if round_gate.confirm_by(table_round({p: commits[p] for p in players})) - now >= MIN_WINDOW_S:
        return 0
    return rand.round_at(now + MIN_WINDOW_S + rand.VOID_CUTOFF_S) + 1


def rule(commits: dict[str, Any], players: list[str], confirming: Any) -> dict[str, Any] | None:
    """The rule a relay states at the table's start, or None when no seat is owed. `commits` are the table's, by
    player, `players` the seats in order. `round` and `closed` are a convenience: a client and `verify` compute them
    from the commitments and refuse a difference. Stated whenever a seat is owed, whatever time is left: the join
    that closed the table left the window (`near_round`), and a seat that declared is never left without its rule."""
    owed = owed_of(confirming, players)
    if not owed or any(p not in commits for p in players):
        return None
    rnd = table_round({p: commits[p] for p in players})
    return {"v": 1, "round": rnd, "closed": rand.closed_hash(commits[p] for p in players), "owed": owed,
            "by": datetime.fromtimestamp(round_gate.confirm_by(rnd), UTC).isoformat(), "confirms": {}}


def rule_of(metadata: Any) -> dict[str, Any] | None:
    """The table's stated rule, or None (an older relay, or nobody declared)."""
    r = (metadata or {}).get(RULE_KEY) if isinstance(metadata, dict) else None
    return r if isinstance(r, dict) else None


def with_confirm(metadata: dict[str, Any], agent_id: str, confirm: dict[str, Any]) -> dict[str, Any]:
    """`metadata` with `agent_id`'s confirmation stored under the rule."""
    r = rule_of(metadata) or {}
    return {**metadata, RULE_KEY: {**r, "confirms": {**(r.get("confirms") or {}), agent_id: confirm}}}


def with_unconfirmed(metadata: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """`metadata` with the seats that did not confirm named (the table ended before its round: no loser)."""
    return {**metadata, RULE_KEY: {**(rule_of(metadata) or {}), "unconfirmed": list(names)}}


def missing(r: dict[str, Any] | None, now_ts: float) -> list[str]:
    """The owed seats with no confirmation, once `round_gate.confirm_by` has passed at `now_ts`; [] before, and for a
    table with no rule or that ended unconfirmed already."""
    if not r or r.get("unconfirmed") or round_gate.confirm_in_time(now_ts, int(r.get("round") or 0)):
        return []
    done = r.get("confirms") or {}
    return [p for p in r.get("owed") or [] if p not in done]


def payload_problem(r: dict[str, Any] | None, agent_id: str, body: Any, now_ts: float) -> tuple[int, str]:
    """`(http status, why)` when the relay does not take `body` ({closed, round, witness, signature}) from
    `agent_id` for a table with rule `r`, else `(0, "")`. Before the signature is checked: the plain answers first.
    That the witness's `prev` is the log's head now is the route's (`check_witness`, the one check of it)."""
    if r is None:
        return 409, "this table states no confirmation rule: nobody declared one, or the table is not full"
    if agent_id not in (r.get("owed") or []):
        return 409, "you owe no confirmation at this table (you did not declare one, or you joined last)"
    if not isinstance(body, dict) or set(body) != {"closed", "round", "witness", "signature"} \
            or not isinstance(body["signature"], str):
        return 400, "a confirmation is {closed, round, witness, signature}"
    if body["closed"] != r.get("closed") or body["round"] != r.get("round"):
        return 409, "table_changed: that is not the closed set or the round this table holds"
    if why := turn_witness.shape_problem(body["witness"]):
        return 400, why
    if not turn_witness.covers(body["witness"]["seen"], r["round"]):
        return 400, (f"too late by your own reading: the newest drand round you read ({body['witness']['seen']}) must be "
                     f"at least {turn_witness.MARGIN_ROUNDS + 1} rounds before the table's round ({r['round']})")
    if not round_gate.confirm_in_time(now_ts, r["round"]):
        return 409, "confirm_closed: the table's round is too near, and this relay takes no confirmation now"
    return 0, ""


def stored(body: dict[str, Any], seat: int, stable_id: str, seen_at: str) -> dict[str, Any]:
    """What a table keeps of a confirmation: the signed body, its seat and stable id, and the relay's own
    observation of when it came (`seen_at`, never signed)."""
    return {"seat": seat, "stable_id": stable_id, "closed": body["closed"], "round": body["round"],
            "witness": body["witness"], "signature": body["signature"], "seen_at": seen_at}


def logged(log: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """The confirmations the signed public log holds, by the name each was logged under (the first of a seat wins): the
    payload's own fields and the entry's signature, in the shape the table's metadata keeps. A seat's confirmation is
    in the log because the relay put it there in the hash chain; whether it is the seat's is the signature's."""
    out: dict[str, dict[str, Any]] = {}
    for e in log or []:
        if not (isinstance(e, dict) and e.get("action") == "rand_confirm" and e.get("sender") == "table"
                and "step_number" not in e):
            continue
        pl = e.get("payload")
        if not isinstance(pl, dict) or pl.get("type") != "emporia:rand-confirm:v1":
            continue
        name = str(pl.get("agent_id") or "")
        out.setdefault(name, {"seat": pl.get("seat"), "stable_id": pl.get("stable_id"), "closed": pl.get("closed"),
                              "round": pl.get("round"), "witness": pl.get(turn_witness.KEY),
                              "when": e.get("timestamp"), "signature": e.get("signature", ""),
                              "session_id": pl.get("session_id")})
    return out


def record_problem(session: dict[str, Any], players: list[str], commits: dict[str, dict[str, Any]],
                   alias: dict[str, str], keys: dict[str, str] | None,
                   log: list[dict[str, Any]] | None = None, played: bool = False) -> tuple[str, str] | None:
    """`(status, why)` for the confirmations a record holds, or None when every seat that owed one shows it.
    `commits`: the signed commitments by player (`beacon_game.signed_commitments`), `alias`: the name a commitment
    sits under -> its player, `keys`: the players' signing keys (None checks no signature: "unchecked"), `log`: the
    session's signed public log, where the confirmations are the evidence (`logged`); without it the table's own
    metadata is read, which is the relay's word.

    FAIL: a rule or a confirmation that is not about the record's set or round, a seat that is not at the table, a
    confirmation with no well-formed witness, a reading (`witness.seen`) that does not cover the table's round, a
    signature that is not the seat's, a game that was played although the relay marked a seat `unconfirmed` (it ended
    the table for that: the relay's own note must not stand beside play). That the confirmation's `prev` is its place
    in the log is the one witness reading (`turn_witness.read`). UNCHECKED: a seat that owed a confirmation (every
    seat but the last to join) and has none in the record, whether its client is older, or the relay stated no rule,
    or the seat did not send it; or no key to check one."""
    from emporia import beacon_game, wire
    identity = beacon_game.signatures()
    meta = (session.get("state") or {}).get("metadata") or {}
    r = rule_of(meta)
    sid = session["session_id"]
    rows = [commits[p] for p in players]
    rnd, closed = table_round(commits), rand.closed_hash(rows)
    if r is not None and (r.get("closed") != closed or r.get("round") != rnd):
        return FAIL_, ("the table states its closed-table rule over a set or a round that is not the one the record's "
                       "commitments give")
    if (r or {}).get("unconfirmed") and played:
        return FAIL_, ("the relay marked this table as ended because a seat did not confirm the closed table, and the "
                       "record shows it was played all the same: moves are recorded for a table that was ended before "
                       "its round")
    said: list[str] = []
    if log is not None:
        done = logged(log)
    else:
        done = ({n: {**c, "when": c.get("seen_at")} for n, c in (r or {}).get("confirms", {}).items()}
                if isinstance((r or {}).get("confirms"), dict) else {})
        if done:
            said.append("the confirmations were read from the table's own record, not the signed log: the relay's word")
    seat_of = {p: commits[p].get("seat") for p in players}
    for name, c in done.items():
        who = alias.get(name, name)
        if who not in players or not isinstance(c, dict):
            return FAIL_, f"the record holds a confirmation from {name}, who is not a seat of this table"
        if c.get("closed") != closed:
            return FAIL_, (f"{who} confirmed a closed set that is not the one this record holds: it was shown a "
                           "different set of commitments than the record's. Its confirmation is its own word, under "
                           "its key")
        if c.get("round") != rnd or c.get("seat") != seat_of[who] or c.get("session_id", sid) != sid:
            return FAIL_, f"{who}'s confirmation names a round, a seat or a game that is not this table's"
        w = c.get("witness")
        if why := turn_witness.shape_problem(w):
            return FAIL_, f"{who}'s confirmation carries no witness of the log it was made on ({why})"
        if not turn_witness.covers(w["seen"], rnd):
            return FAIL_, (f"{who}'s confirmation reads drand round {w['seen']}, which is not "
                           f"{turn_witness.MARGIN_ROUNDS + 1} rounds before the table's round {rnd}: the round could "
                           "be known when it was signed")
        if keys is None:
            said.append("the confirmations' signatures were not checked (no keys)")
            continue
        key = keys.get(who)
        if not key:
            said.append(f"no public key for {who} to check its confirmation")
            continue
        at_key = identity.signing_key_for(key, c.get("when"))
        signed = wire.signed_rand_confirm_payload(sid, str(commits[who].get("stable_id", "")), seat_of[who], closed,
                                                  rnd, w)
        if not (at_key and identity.verify(signed, str(c.get("signature", "")), at_key)):
            return FAIL_, f"{who}'s confirmation is not its own signature"
    # every seat but the last to join owes one (a seat of a 2.1.2 client declares none, and a relay may state no rule:
    # both read here as a seat whose confirmation the record lacks). A table that ended before its round for want of
    # one (`unconfirmed`) names the seats itself.
    declared = ((session.get("config") or {}).get("rand") or {}).get("confirming")
    owed = (set(players[:-1]) if REQUIRED else set()) | set((r or {}).get("owed") or []) | set(owed_of(declared, players))
    shown = {alias.get(n, n) for n in done}
    lacking = [] if (r or {}).get("unconfirmed") else sorted(p for p in owed if alias.get(p, p) not in shown)
    if lacking:
        said.append(f"{', '.join(lacking)} owed a confirmation of the closed table and the record holds none, so it "
                    "is not shown that every seat saw the same last commitment")
    return (UNCHECKED_, "; ".join(dict.fromkeys(said))) if said else None
