"""The commit -> reveal phase the sealed-move games share: who is still to act, the commitment check, the next phase."""

from __future__ import annotations

from typing import Any

from emporia import commit_reveal


def not_waiting_problem(data: dict[str, Any], agent: str) -> str:
    """Why `agent` has nothing to do in the current phase (it is not in `data["pending"]`), or ""."""
    if agent in data["pending"]:
        return ""
    return f"Nothing for you to do in the {data['phase']} phase"


def commitment_problem(value: Any, tool: str = "commit_move()", held: dict[str, Any] | None = None, me: str = "") -> str:
    """Why `value` is not a commitment this seat may send, or "". `held`: the commitments the table already holds, by seat.
    A copy of another seat's is refused (tests/test_game_kit.py, audit 12-19): it would open to the same move once that seat has opened, a draw
    forced in Blotto, a tie in two-thirds, a coin flip in an auction. A fresh nonce never collides."""
    if not commit_reveal.is_commitment(value):
        return f"commitment must be a sha256 hex digest (use {tool})"
    if any(seat != me and value == c for seat, c in (held or {}).items()):
        return f"that commitment is another seat's: seal your own move with a fresh nonce (use {tool})"
    return ""


def reveal_mark(data: dict[str, Any], gone: Any) -> dict[str, Any]:
    """The mark a seat that leaves a running table keeps (`InteractionModule.seat_left`) when the commit phase waited
    only on seats that left: that the reveal phase opened (`reveal_opened`). A function of the table, never of a time:
    the relay writes WHEN beside it (`leavers.stamped`, `reveal_opened_at`: its own clock, never compared), so every
    reader opens the phase at the same moment (a game reads it back in its `in_play`). Empty when the phase waits on
    others still."""
    if data.get("phase") == "commit" and all(p in gone for p in data.get("pending") or []):
        return {"reveal_opened": True}
    return {}


def without(pending: list[str], agent: str) -> list[str]:
    """`pending` once `agent` has acted."""
    return [p for p in pending if p != agent]


def open_phase(data: dict[str, Any], phase: str, seats: list[str], started_key: str, started_at: str,
               **extra: Any) -> None:
    """Move `data` into `phase`, waiting on every seat, with the game's own started-at key set (in place)."""
    data.update(phase=phase, pending=list(seats), **{started_key: started_at}, **extra)


def actions(move: dict[str, Any], *, call: bool = False) -> tuple[Any, Any]:
    """The standard pair a sealed-move game declares in one line (`ACTIONS = sealed.actions(shape)`): a `commit` that
    seals `move` (a shape, see `game_kit.actions`) and the `reveal` that opens it."""
    from emporia.game_kit.actions import Action
    return (Action("commit", "seal", "commit", move, call=call, checked=True), Action("reveal", "reveal", "reveal"))


def once(logged: dict[Any, Any], key: Any, value: Any, by: str, what: str) -> str:
    """Keeps `value` under `key` in what a signed log says, or why not: a second, different one is its signer's fault
    and never silently the one that counts."""
    if key in logged and logged[key] != value:
        return f"{by} signed a second, different {what}: that is {by}'s fault, and it does not replace the first"
    logged[key] = value
    return ""


def order_problem(entries: list[dict[str, Any]], turn_of: Any = None, seats: int = 0) -> str:
    """Why the signed log's sealed moves (`commit`, then `reveal` with its `move`) are not in an order the rules could
    have made, or "". One seal and one opening per seat and turn (`turn_of(entry)`; one turn when None), and no seal of
    a turn after an opening of it. With `seats` (every seat plays every turn), also: an opening only after all the
    seals of its turn, and a turn's seals only after all the openings of the one before."""
    seals: dict[tuple[Any, str], Any] = {}
    opened: dict[tuple[Any, str], Any] = {}
    for e in entries:
        action, pl = e.get("action"), e.get("payload")
        if not isinstance(pl, dict) or action not in ("commit", "reveal") or (action == "reveal" and "s" in pl):
            continue                    # (a reveal with `s` is the secret's, not a sealed move's)
        who, turn = str(e.get("sender", "")), turn_of(e) if turn_of else 1
        if turn is None:
            return f"{who} signed a {action} that names no turn of this game"
        of = f" of turn {turn}" if turn_of else ""
        if action == "commit":
            if any(t == turn for t, _ in opened):
                return f"{who} signed a seal{of} after an opening of it: that is {who}'s fault"
            if seats and turn > 1 and sum(t == turn - 1 for t, _ in opened) < seats:
                return f"{who} signed a seal{of} before turn {turn - 1} was opened by everyone: out of order"
            if why := once(seals, (turn, who), pl.get("commitment"), who, f"seal{of}"):
                return why
        else:
            if seats and sum(t == turn for t, _ in seals) < seats:
                return f"{who} signed an opening{of} before everyone had sealed it: out of order"
            if why := once(opened, (turn, who), pl.get("move"), who, f"opening{of}"):
                return why
    return ""
