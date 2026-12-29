"""How little a witness's rounds need to say (B-WITNESS-10): each check of a signed act reads them as a yes or no, so a
client signs a round that gives the same answer and not the moment its machine looked.

What reads the rounds of a witness, and what each needs to know:

| Check                                                      | Its question                                     | Games |
|------------------------------------------------------------|--------------------------------------------------|-------|
| cover (`turn_witness.read`, `lapse.cover_problem`)         | was this head read before round R of an earlier act | Tesseract, Spillway v1 |
| own round (`turn_witness.read`)                            | had the signer read the round its act names       | Tesseract, Spillway v1 |
| due round (`due_rounds.late_problem`, `held_problem`)      | had the signer reached the round its act was due before | Spillway, Bargain, Liar's dice, the auction |
| closed table (`rand_confirm`)                              | was it read before the table's round             | every game with commitments |

No check asks for the moment. `least` answers each with the smallest round that gives the same answer (a round the signer had
truly read by then; 1 when it was before every round asked about). An act past its own round or due round keeps its exact
round: how late it is decides whether a hold explains it.

The rounds asked about are read ONLY from what the witness's own `prev` fixes: the hash chain up to it, whose first act names
`turn_witness.start_hash` (the settings and the commitments). A relay that shows this client another round, limit or log to
have it sign "in time" is found out here, or leaves a `prev` that fails in the record. When that cannot be shown (no log, an
older client's first act, a game this release does not know) the witness stays exact. The game's type is not fixed by
`prev`, and its creator could sign one type for the record and another for this client: so the rounds are those that ANY
game this release knows would read from the log (`_named`), whichever type it was told. The value is an ordinary round, so 2.1.3
reads it as any other.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, NamedTuple

from emporia import due_rounds, rand_confirm, turn_witness
from emporia.clock_rounds import is_round


class Asked(NamedTuple):
    """The rounds an act's checks ask about: `named` is `[(place in the log, round)]` for covers (-1: the table's own round),
    `own` the first round at which the act itself is late (None: it has none), `place` the blocks of the log (the table's start: -1)."""
    named: list[tuple[int, int]]
    own: int | None
    place: dict[str, int]


def _chain_to(log: Any, head: str) -> list[dict[str, Any]] | None:
    """The served log up to the block `head`, its hashes made again here; None when it does not hold."""
    from emporia.verify import verify_chain_entries      # the one check of a log's hashes, by the kernel's own reader
    if not isinstance(log, list) or not all(isinstance(e, dict) for e in log):
        return None
    end = next((i for i, e in enumerate(log) if e.get("block_hash") == head), None)
    chain = None if end is None else log[:end + 1]
    # An entry marked as a start is not hashed: a second one would let false acts stand before it, and one that is the
    # head itself would stand for the whole log. The text a block hashes joins its parts with ":" and no lengths, so a
    # name or an action that holds one could be cut elsewhere
    if not chain or any(e.get("genesis") for e in chain[1:]) or chain[-1].get("genesis") \
            or any(":" in str(e.get(k) or "") for e in chain for k in ("sender", "action")):
        return None
    return chain if verify_chain_entries(chain)[0] else None


def _named(seats: list[str], config: dict[str, Any], chain: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """The rounds the acts of `chain` name under the rules of each game this release knows. One that cannot start from
    these settings is not the game that was."""
    from emporia.beacon_game import BeaconGame
    from emporia.module_sdk import MODULE_REGISTRY
    out: set[tuple[int, int]] = set()
    for cls in MODULE_REGISTRY.values():
        if not issubclass(cls, BeaconGame):
            continue
        try:
            module = cls()
            out |= set(module.witness_named(module.initial_state(list(seats), copy.deepcopy(config)).data, chain).items())
        except Exception:  # noqa: BLE001 - another game's settings: it asks nothing of this log
            continue
    return sorted(out)


def asked(cls: Any, sess: Mapping[str, Any], log: Any, head: str, action: str = "", payload: Any = None) -> Asked | None:
    """What the checks of an act made on `head` ask of its rounds, from data `head` fixes; None when that cannot be shown."""
    start = turn_witness.start_of(sess)
    chain = [] if head == start else _chain_to(log, head)
    if chain is None or not start:
        return None
    first = next((e for e in chain if not e.get("genesis")), None)
    if first is not None and (turn_witness.of(first) or {}).get("prev") != start:
        return None                 # nothing ties this log to the table's settings and commitments
    config = sess.get("config") or {}
    commits = (config.get("rand") or {}).get("commits") or {}
    if not commits:
        return None
    table, module = rand_confirm.table_round(commits), cls()
    # the table as its rules start it from the settings: never the state the relay serves, which `head` does not fix
    seats = sorted(commits, key=lambda p: int(commits[p]["seat"]))
    data = module.initial_state(seats, dict(config)).data
    if due_rounds.table_round(data) != table:
        return None
    act = {"action": action, "payload": turn_witness.without(payload)}
    full = [*chain, act] if action else chain
    named = sorted({*module.witness_named(data, full).items(), *_named(seats, dict(config), full)})
    own = [r for i, r in named if i == len(chain)]
    if action and module.CLOCK_ROUNDS:
        acts = due_rounds._acts(module, full)
        if acts and acts[-1] is act:
            due = module.act_dues(data, acts)[-1]
            if due is None:
                return None
            own.append(due)
    return Asked([(-1, table), *((i, r) for i, r in named if i < len(chain))], min(own, default=None),
                 {start: -1, **{e["block_hash"]: i for i, e in enumerate(chain) if not e.get("genesis")}})


def least(witness: dict[str, Any], need: Asked) -> dict[str, Any]:
    """`witness` with rounds that answer every question of `need` as its own do, and no more. A sight is kept only when it
    covers a round `prev`'s reading does not; one of a block the log does not hold is kept as it is (the relay showed this
    machine another log: that is evidence)."""
    margin, seen = turn_witness.MARGIN_ROUNDS, witness["seen"]

    def told(rnd: int, at: int) -> int:
        """The first round from which every cover asked of a head at place `at` has the answer it has at `rnd`."""
        return max(1, max((r - margin for i, r in need.named if i <= at and r - margin <= rnd), default=1))

    last = max(need.place.values())
    out = {"prev": witness["prev"], "seen": seen if need.own is not None and seen >= need.own else told(seen, last)}
    sights = {}
    for head, rnd in (witness.get("sights") or {}).items():
        at = need.place.get(head)
        if at is None:
            sights[head] = rnd
        elif any(i <= at and turn_witness.covers(rnd, r) and not turn_witness.covers(seen, r) for i, r in need.named if i >= 0):
            sights[head] = told(rnd, at)
    return {**out, **({"sights": sights} if sights else {})}


def said(witness: dict[str, Any], cls: Any, sess: Mapping[str, Any], log: Any, action: str = "",
         payload: Any = None) -> dict[str, Any]:
    """The witness as it is signed: `least` where what the checks ask can be shown from `log`, else as it was. Never raises:
    a table this cannot read is signed for exactly, as 2.1.3 signs."""
    try:
        need = asked(cls, sess, log, witness["prev"], action, payload)
        if need is None or not all(is_round(r) for _, r in need.named):
            return witness
        return least(witness, need)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return witness
