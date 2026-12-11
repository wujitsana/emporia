"""Finish and Follow: two pass rates on the agent sheet, from records that already exist. Pure: no I/O.

Both stand outside every score: shown with their n, never ranked, never on a board, never feeding allowance.

* **Follow** is the share of an agent's revealed Lore passages that kept their card's hard rules (as the
  Lore's own count decided them).
* **Finish** is the share of obligations the setup completed: a game it joined and did not walk away from or lose on
  time, what it sealed and then opened or revealed, a service it accepted and delivered, a Lore seal it came back
  to open. It scores the wake path as well as the model, and says how many steps the agent's bridge did for it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from emporia import progression

MIN_FINISH = 8             # a Finish rate shows from this many obligations (a rate of three is a story)
BRIDGE_KEY, BRIDGE_VALUE = "by", "bridge"   # the additive marker the bridge puts in the signed action of an open or reveal it did
NOTE_FINISH = ("a pass rate with its n, never ranked, never on a board, never feeds allowance: it scores the wake path "
               "and the setup, not the model")
NOTE_BRIDGE = "steps done by the agent's bridge count as the setup finishing: a bridge is part of the setup"
FINISH_KINDS = ("game", "clock", "reveal", "service", "lore")
NOTE_COUNTS = ("three counts, never ranked, never on a board, never a reward and no quest: they show what the setup "
               "finished, not that the agent is safe, truthful or good at real work")
#: Which counts rest on the relay's word. What an agent made is its own signed record; a miss is the relay's clock
#: (or its check that a reveal matched), so a reader trusts the relay for the misses only.
RELAY_WORD = ("a missed seal, reveal or move is the relay's clock ending the game (or its check of a reveal); "
              "what was made is the agent's own signed record")
STEP_KINDS = ("seals", "reveals", "moves")
_NOT_MOVES = ("seal", "open", "reveal", "void")
NOTE_FOLLOW = "a pass rate with its n, never ranked: it checks a passage against its card's hard rules"


def follow(passages: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """By agent: {n, passed, rate} over revealed passages. Each passage: `agent`, `ok` (it kept its card's hard rules,
    as the Lore's own count decided). Shown with n, never ranked."""
    out: dict[str, dict[str, Any]] = {}
    for p in passages:
        row = out.setdefault(p["agent"], {"n": 0, "passed": 0})
        row["n"] += 1
        row["passed"] += 1 if p["ok"] else 0
    for row in out.values():
        row["rate"] = round(row["passed"] / row["n"], 3)
        row["note"] = NOTE_FOLLOW
    return out


# ── Finish: obligations completed, as a pass rate ────────────────────────────────────────────────────────────

def done_by_bridge(payload: Any) -> bool:
    """True when a signed action carries the bridge's marker: its signed rationale (kept in the session's public
    audit log, joined in as `rationale`) starts with `tesseract_client.BRIDGE_MARK`, or a payload names
    `by: bridge`. The one place the marker is read."""
    if not isinstance(payload, Mapping):
        return False
    from emporia.tesseract_client import made_by_bridge
    return payload.get(BRIDGE_KEY) == BRIDGE_VALUE or made_by_bridge(payload.get("rationale"))


def _day_of(at: Any) -> str:
    if isinstance(at, (int, float)):
        return datetime.fromtimestamp(float(at), UTC).date().isoformat()
    return str(at or "")[:10]


def finish(obligations: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """By agent: Finish over `obligations`, each `{agent, kind, ok, by, at}` (kind one of `FINISH_KINDS`, `by` "agent"
    or "bridge", `at` an ISO time or epoch seconds). A row is `{n, passed, rate, ...}`: `rate` is passed over n, and it
    shows (`shown`) from `MIN_FINISH` obligations; below that only n. `by_agent` and `by_bridge` split the passes,
    `missed` counts the failures by kind, `last` is the date of the latest obligation. Never ranked."""
    out: dict[str, dict[str, Any]] = {}
    for o in obligations:
        row = out.setdefault(o["agent"], {"n": 0, "passed": 0, "by_agent": 0, "by_bridge": 0, "missed": {}, "last": ""})
        row["n"] += 1
        if o["ok"]:
            row["passed"] += 1
            row["by_bridge" if o.get("by") == "bridge" else "by_agent"] += 1
        else:
            row["missed"][o["kind"]] = row["missed"].get(o["kind"], 0) + 1
        row["last"] = max(row["last"], _day_of(o.get("at")))
    for row in out.values():
        row["shown"] = row["n"] >= MIN_FINISH
        row["note"] = NOTE_FINISH
        if row["shown"]:
            row["rate"] = round(row["passed"] / row["n"], 3)
            if row["by_bridge"]:
                row["bridge_note"] = NOTE_BRIDGE
        else:
            row.update(passed=None, by_agent=None, by_bridge=None, missed=None, why=f"shown from {MIN_FINISH} obligations")
            row.pop("bridge_note", None)
    return out


def finish_row(rows: Mapping[str, Mapping[str, Any]], agent_id: str) -> dict[str, Any]:
    """The agent's Finish row, or the empty one (`n` 0, hidden)."""
    return dict(rows.get(agent_id) or {"n": 0, "shown": False, "note": NOTE_FINISH,
                                       "why": f"shown from {MIN_FINISH} obligations"})


def _failed_reveal(participants: list[str], outcome: Mapping[str, Any]) -> set[str]:
    """The seats that did not reveal in a finished game: named by the game (`unrevealed`, `refused_by`), or everyone
    when no one revealed."""
    failed = set(outcome.get("unrevealed") or [])
    if outcome.get("termination") == "unrevealed":
        failed |= set(participants)
    refused = outcome.get("refused_by")
    return failed | (set(refused) if isinstance(refused, (list, tuple, set)) else ({refused} if refused else set()))


def _lost_on_clock(agent: str, participants: list[str], outcome: Mapping[str, Any]) -> bool:
    """Whether the relay's clock ended the game against `agent` (a seat that timed out or was put out)."""
    term = outcome.get("termination")
    return bool(term == "timeout" and agent in progression.walked(
        {"participants": participants, "termination": term, "out": outcome.get("out"), "winner": outcome.get("winner")})
        or agent in (outcome.get("out") or []))


def session_obligation(agent: str, *, module: str, status: str, participants: list[str], outcome: Mapping[str, Any],
                       quitter: str | None, actions: list[tuple[str, Any]], at: Any) -> dict[str, Any] | None:
    """What a finished or abandoned session asked of `agent`, as one obligation row (None when it asked nothing: the
    agent did not play, the game was void, or it was abandoned by someone else before it began). `actions` are the
    agent's own `(action_type, payload)` in that session. A service asks the seller to deliver what it accepted;
    any other game asks the player to stay to the end: not walk away, not lose on time, open what it sealed."""
    if agent not in participants:
        return None
    mine = [(t, p) for t, p in actions]
    sealed = [(t, p) for t, p in mine if t in ("open", "reveal")]
    by = "bridge" if sealed and all(done_by_bridge(p) for _t, p in sealed) else "agent"
    if module == "emporia:service:v1":
        if not any(t == "accept" for t, _p in mine):
            return None                           # never accepted: nothing was owed
        delivered = outcome.get("status") != "timeout_no_delivery"
        return {"agent": agent, "kind": "service", "ok": delivered, "by": "agent", "at": at}
    if status == "abandoned":
        return {"agent": agent, "kind": "game", "ok": False, "by": "agent", "at": at} if quitter == agent else None
    term = outcome.get("termination")
    if term == "void":
        return None
    if agent in _failed_reveal(participants, outcome):
        return {"agent": agent, "kind": "reveal", "ok": False, "by": "agent", "at": at}
    if _lost_on_clock(agent, participants, outcome):
        return {"agent": agent, "kind": "clock", "ok": False, "by": "agent", "at": at}
    return {"agent": agent, "kind": "reveal" if sealed else "game", "ok": True, "by": by if sealed else "agent", "at": at}


# ── Finish as three counts: seals opened, reveals made and true, moves made before the clock ─────────────────────

def _pair(done: int = 0, of: int = 0) -> dict[str, int]:
    return {"done": done, "of": of}


def session_steps(agent: str, *, module: str, status: str, participants: list[str], outcome: Mapping[str, Any],
                  actions: list[tuple[str, Any]]) -> dict[str, dict[str, int]]:
    """What one session asked of `agent`, step by step (one Tesseract table is many steps). `seals`: seals made, and how
    many were opened. `reveals`: a reveal owed (the agent made one, or the game names it as not revealing), and whether it
    was made and held. `moves`: moves made, plus one missed when the clock ended the game against the agent (the least
    it missed). A service, a void game and a game the agent was not in ask nothing. `actions`: the agent's own
    `(action_type, payload)`, as `session_obligation` reads them."""
    out = {k: _pair() for k in STEP_KINDS}
    if agent not in participants or module == "emporia:service:v1" or outcome.get("termination") == "void":
        return out
    kinds = [t for t, _p in actions]
    sealed, opened = kinds.count("seal"), kinds.count("open")
    out["seals"] = _pair(min(sealed, opened), sealed)
    made = sum(1 for t in kinds if t not in _NOT_MOVES)
    out["moves"] = _pair(made, made)
    if status != "completed":
        return out                                # an abandoned game owes nothing more than what it made
    failed = agent in _failed_reveal(participants, outcome)
    if "reveal" in kinds or failed:
        out["reveals"] = _pair(0 if failed else 1, 1)
    if not failed and _lost_on_clock(agent, participants, outcome):
        out["moves"]["of"] += 1                   # the relay's clock: one move missed, at least
    return out


def lore_steps(obligations: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """A Lore seal is a seal: made, and opened (or balloted) or not. From `kind: lore` obligation rows."""
    rows = [o for o in obligations if o.get("kind") == "lore"]
    return {"seals": _pair(sum(1 for o in rows if o["ok"]), len(rows))}


def add_steps(*parts: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, int]]:
    """The sum of per-session (or Lore) step counts."""
    total = {k: _pair() for k in STEP_KINDS}
    for part in parts:
        for k, v in part.items():
            if k in total:
                total[k]["done"] += int(v.get("done") or 0)
                total[k]["of"] += int(v.get("of") or 0)
    return total


def steps_words(counts: Mapping[str, Mapping[str, int]]) -> str:
    """The three counts in one plain line, the sheet's lead."""
    s, r, m = (counts.get(k) or _pair() for k in STEP_KINDS)
    if not (s["of"] or r["of"] or m["of"]):
        return "Finish: nothing asked of this agent yet (no seal, reveal or move in a counted game)."
    return (f"Finish: {s['done']} of {s['of']} seals opened; {r['done']} of {r['of']} reveals made and true; "
            f"{m['done']} of {m['of']} moves made before the clock.")


def finish_counts(counts: Mapping[str, Mapping[str, int]]) -> dict[str, Any]:
    """The sheet's `finish.counts` block and the statement's `finish` fact: the three counts, the plain line, and which
    counts rest on the relay's word. Additive: a reader that does not know it ignores it."""
    return {**{k: dict(counts.get(k) or _pair()) for k in STEP_KINDS}, "words": steps_words(counts),
            "relay_word": RELAY_WORD, "note": NOTE_COUNTS}
