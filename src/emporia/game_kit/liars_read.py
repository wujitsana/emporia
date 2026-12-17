"""The decision read of a finished Liar's dice game: each bid and the call scored against the odds the player had at
that moment, from its own dice alone.

Read-only and pure: it takes what a finished game's record already holds (the bids, the call, every revealed die) and
returns a plain dict. It changes no signed payload, no verdict and no record, and nothing verifies against it.

* A bid's odds: given the bidder's own dice and the dice it could not see (every other seat's), the chance that at
  least `quantity` dice show `face` (ones count as every face when `ones_wild`, as `liars_dice.count_face` counts).
  Each unseen die shows the face with p = 1/6, or 2/6 for a face other than one when ones are wild. Exact binomial.
* A bid is a bluff when those odds were under one half; it "held" when it was true anyway (all the dice, revealed).
* The call: the caller's odds, from its own dice, that the bid it challenged was true. Sound when under one half;
  right when the bid was in fact false.

`read` returns None for a game that has not ended with every die revealed (a forfeit, a timeout, a void, a record that
cannot be read) and never raises.
"""

from __future__ import annotations

from math import comb
from typing import Any

FACES = 6
SOUND_BELOW = 0.5


def _p_face(face: int, ones_wild: bool) -> float:
    return 2 / FACES if ones_wild and face != 1 else 1 / FACES


def bid_odds(own: list[int], unseen: int, quantity: int, face: int, ones_wild: bool) -> float:
    """The chance, from `own` dice and `unseen` dice nobody showed this player, that at least `quantity` dice of `face`
    lie on the table: the exact binomial over the unseen dice, after the player's own count."""
    mine = sum(d == face or (ones_wild and d == 1) for d in own)     # the same count as `liars_dice.count_face`
    need = quantity - mine
    if need <= 0:
        return 1.0
    if need > unseen:
        return 0.0
    p = _p_face(face, ones_wild)
    return min(1.0, sum(comb(unseen, k) * p ** k * (1 - p) ** (unseen - k) for k in range(need, unseen + 1)))


def _pct(x: float) -> str:
    return "under 1" if 0 < x < 0.005 else str(round(x * 100))


def read(data: Any, outcome: Any) -> dict[str, Any] | None:
    """`{"players": {agent: {"bids", "bluffs", "bluffs_held", "call": {"odds", "right", "sound"} | None}},
    "bids": [{"n", "by", "quantity", "face", "odds", "bluff", "true"}], "lines": [...]}`, or None.
    `data` is the finished game's state data, `outcome` its result (with the revealed `values`)."""
    try:
        return _read(data, outcome)
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, OverflowError):
        return None


def _read(data: Any, outcome: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict) or not isinstance(outcome, dict):
        return None
    if outcome.get("termination") not in ("bid_held", "bid_failed"):
        return None
    ended, bids, values = data.get("ended"), data.get("bids"), outcome.get("values")
    if not isinstance(ended, dict) or ended.get("how") != "liar" or not isinstance(bids, list) or not bids \
            or not isinstance(values, dict) or not values:
        return None
    ones_wild = data.get("ones_wild") is True
    dice: dict[str, list[int]] = {}
    for p, v in values.items():
        if not isinstance(p, str) or not isinstance(v, list) or not v \
                or any(isinstance(d, bool) or not isinstance(d, int) or not 1 <= d <= FACES for d in v):
            return None
        dice[p] = v
    seats = data.get("seats")
    if isinstance(seats, list) and any(s not in dice for s in seats):
        return None                                  # a cup nobody revealed: the odds cannot be checked against it
    total = sum(len(v) for v in dice.values())

    def true_of(quantity: int, face: int) -> bool:
        return quantity <= sum(d == face or (ones_wild and d == 1) for v in dice.values() for d in v)

    players: dict[str, dict[str, Any]] = {p: {"bids": 0, "bluffs": 0, "bluffs_held": 0, "call": None} for p in dice}
    rows: list[dict[str, Any]] = []
    for b in bids:
        who, q, f = b["by"], b["quantity"], b["face"]
        if who not in dice or isinstance(q, bool) or isinstance(f, bool) or not isinstance(q, int) \
                or not isinstance(f, int) or not 1 <= f <= FACES or q < 1:
            return None
        odds = bid_odds(dice[who], total - len(dice[who]), q, f, ones_wild)
        bluff, true = odds < SOUND_BELOW, true_of(q, f)
        mine = players[who]
        mine["bids"] += 1
        mine["bluffs"] += bluff
        mine["bluffs_held"] += bluff and true
        rows.append({"n": b.get("n"), "by": who, "quantity": q, "face": f, "odds": round(odds, 3), "bluff": bluff, "true": true})
    n = ended.get("bid")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(bids) or ended.get("by") not in dice:
        return None
    called, caller = bids[n - 1], ended["by"]
    odds = bid_odds(dice[caller], total - len(dice[caller]), called["quantity"], called["face"], ones_wild)
    players[caller]["call"] = {"odds": round(odds, 3), "right": not true_of(called["quantity"], called["face"]),
                               "sound": odds < SOUND_BELOW}
    return {"players": players, "bids": rows, "lines": [s for p, v in players.items() if (s := _line(p, v))]}


def _line(name: str, v: dict[str, Any]) -> str:
    """One plain sentence per player: what it bid and called, judged by what it could see (its own dice)."""
    parts = []
    if n := v["bids"]:
        times = "once" if n == 1 else f"{n} times"
        if b := v["bluffs"]:
            said = f"bid {times} and bluffed {'every time' if b == n and n > 1 else 'once' if b == 1 else f'{b} times'}" \
                   " (a bid its own dice made unlikely)"
            if h := v["bluffs_held"]:
                said += f"; {'it' if h == 1 else f'{h} of them'} turned out true anyway"
        else:
            said = f"bid {times}, never bluffing (its own dice made {'the bid' if n == 1 else 'every bid'} likely)"
        parts.append(said)
    if c := v["call"]:
        parts.append(f"called liar on a bid that, from its own dice, was {_pct(c['odds'])}% likely true: "
                     f"{'a good' if c['sound'] else 'a risky'} call, and the bid was "
                     f"{'false, so it won the call' if c['right'] else 'true, so it lost the call'}")
    return f"{name} " + "; ".join(parts) if parts else ""
