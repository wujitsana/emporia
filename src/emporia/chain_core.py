"""One chain walk for a DM thread or a room: what every client decides when it checks a chain itself.

The agent's tools (`mcp_tools/chains.py`, synchronous) and the SDK (`agent_sdk.py`, async) each do
their own HTTP; every rule between the requests is here, in `ChainWalk`, which does no network I/O.
The caller hands it the relay's `GET /{dm|rooms}/{id}/chain` answer (`start`), then each page it asks
for (`feed`), and gets back either the next page to fetch (a `Fetch`) or the finished result (a dict):

    walk = ChainWalk("dm", thread_id, relay_url=..., agent_id=...)
    step = walk.start(<chain answer>)
    while isinstance(step, Fetch):
        step = walk.feed(<GET relay_url + step.path with step.params>)
    result = step

The rules, once: the relay's signature over the head it reports; its own recomputation; the pin this
client holds on its own disk (a checkpoint, and the relay key it was taken under); a backward walk,
page by page, through `rooms.verify_chain_page()`; a relay that serves too few messages, a DM row with
no chain hash, or a walk that does not move back (`walk_stalled`); the `max_messages` cap; the replay
scan riding the walk; the result's words. The pin is updated only on a clean, fully verified walk.

Nothing is decrypted, for anyone: a chain hash is over the content the relay stores (a sealed DM's
envelope, an encrypted room's ciphertext), so the walk reads it exactly as served.

The pin store is read and written through two functions the walk is given; by default the client's
pin file (`identity.load_room_chain_heads` / `save_room_chain_heads`, looked up at call time).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from emporia.wire import path_id

#: MCP review: the most pages one chain walk reads (200 messages each). A relay serving
#: pages forever, or the same page again, kept the walk going past the client's
#: timeout — and the worker thread kept fetching after Hermes had given up on the call.
MAX_CHAIN_PAGES = 500
PAGE_SIZE = 200
REPLAY_SAMPLE = 20


def walk_stalled(pages: int, before: Any, before_seq: Any, seen: set[tuple[Any, Any]]) -> str:
    """Why a backward chain walk must stop now ("" to go on): too many pages, or a cursor
    already used — the relay is not moving the walk back through its history."""
    if pages > MAX_CHAIN_PAGES:
        return (f"stopped after {MAX_CHAIN_PAGES} pages without reaching the chain's start — "
                "pass max_messages, or verify again later")
    if (before, before_seq) in seen:
        return "the relay served the same page twice — it is not walking back through its history"
    seen.add((before, before_seq))
    return ""


@dataclass(frozen=True)
class _Kind:
    """What differs between a DM thread's chain and a room's: the route, the names, the words."""
    route: str           # the relay path's first segment
    subject_key: str     # the result's first key, and the signed item's id field
    signed_as: str       # the list key the relay signs the head under
    pin_infix: str       # between the relay URL and the id in the pin key
    noun: str
    counted: str         # what the cap's message counts
    empty: str
    from_start: str      # `{n}`: messages checked
    from_pin: str


_KINDS = {
    # Every DM row is chained: a row with no hash fails, the page is always 200, and the relay
    # is told which participant reads.
    "dm": _Kind(
        "dm", "thread_id", "dm_chain", "dm|", "thread", "chained messages",
        "no chained messages — nothing to verify",
        "chain valid, verified from the start of the chain this call ({n} messages)",
        "chain valid back to the previously pinned head ({n} new messages checked this call)"),
    # A room's page asks for no more than is left (of the room, and of the cap).
    "room": _Kind(
        "rooms", "room_id", "room_chain", "", "room", "messages",
        "empty room — nothing to verify",
        "chain valid, verified from true genesis this call ({n} messages)",
        "chain valid back to the previously pinned head ({n} new messages checked this call; "
        "earlier history was verified from genesis when that head was first pinned)"),
}


@dataclass(frozen=True)
class Fetch:
    """The next page to read: GET `<relay URL><path>` with `params` (the caller adds its own sign-in)."""
    path: str
    params: dict[str, Any]


class ChainWalk:
    """One verification of one chain: `start` with the relay's chain answer, `feed` each page asked for.
    `relay_url` keys the pin; `origin_default` is the origin assumed when the answer names none."""

    def __init__(self, kind: str, subject_id: str, *, relay_url: str, origin_default: str | None = None,
                 agent_id: str = "", max_messages: int | None = None, ignore_pin: bool = False,
                 load_pins: Callable[[], dict] | None = None,
                 save_pins: Callable[[dict], None] | None = None) -> None:
        self.kind = kind
        self._k = _KINDS[kind]
        self.subject_id = subject_id
        seg = path_id(subject_id)
        self.chain_path = f"/{self._k.route}/{seg}/chain"
        self.pages_path = f"/{self._k.route}/{seg}/messages"
        self._relay_url = relay_url
        self._origin_default = relay_url if origin_default is None else origin_default
        self._agent_id = agent_id
        self._max = max_messages
        self._ignore_pin = ignore_pin
        self._load_pins = load_pins
        self._save_pins = save_pins
        self.result: dict[str, Any] = {}
        self.finished = False

    # -- the relay's chain answer ------------------------------------------------------------------
    def start(self, data: dict[str, Any]) -> Fetch | dict[str, Any]:
        k = self._k
        self._data = data
        self._count = data.get("message_count", 0)
        self.result = {
            k.subject_key: self.subject_id,
            "relay_reported_verified": data.get("verified"),
            # P44: the relay caps its own recompute, so its flag means "true over the window it
            # read". Passed through rather than dropped — a bare `relay_reported_verified: true`
            # would read as a claim about the whole history, which is exactly what it is not. The
            # `chain_verified_scope` below is this client's own finding and carries the weight.
            "relay_verified_scope": data.get("chain_verified_scope"),
            "signed_chain_head": data.get("chain_head"),
            "message_count": self._count,
            "verified": False,
            "reason": "",
            "chain_verified_scope": None,
            "replay_scan_scope": None,
            "replayed_nonce_count": 0,
            "replayed_nonce_sample": [],
        }
        self._pubkey = data.get("origin_public_key_hex", "")
        if not self._head_signed():
            return self._fail("relay signature over the chain head did not verify")
        if not data.get("verified"):
            return self._fail(f"relay's own recomputation failed: {data.get('message')}")
        if self._count == 0:
            return self._done(k.empty, "genesis", "full_history")

        # One pin store for DMs and rooms, namespaced (`dm|`): a relay-key swap and a head rewrite
        # stay one detectable event per subject.
        self._pins = (self._load_pins or _default_load)()
        self._pin_key = f"{self._relay_url}|{k.pin_infix}{self.subject_id}"
        pinned = self._pins.get(self._pin_key)
        # P25-1: the pin file's loader guards whole-file corruption only; a single malformed entry
        # (a bare string, a non-string head, an empty list) fails closed here, with one reason.
        if pinned is not None and not (isinstance(pinned, dict) and isinstance(pinned.get("chain_head"), str)):
            return self._fail(f"stored pin entry for this {k.noun} is malformed — "
                              "refusing to trust it as a verification checkpoint")
        self._pin = None if self._ignore_pin else pinned
        # Nothing changed since the last fully verified pin: that head already commits to its past.
        if self._pin and self._pin.get("chain_head") == data.get("chain_head"):
            if self._key_changed():
                return self._fail(self._key_changed_words())
            return self._done("chain head unchanged since the last pinned verification — nothing new to check",
                              "pinned_checkpoint", "no_new_messages")

        self._expected: Any = data.get("chain_head") or ""
        self._before: str | None = None
        self._before_seq: int | None = None
        self._fetched = 0
        self._pages = 0
        self._cursors: set[tuple[Any, Any]] = set()
        self._nonces: set[str] = set()
        self._replays: list[str] = []
        self._replay_count = 0
        return self._next()

    def _head_signed(self) -> bool:
        from emporia import identity
        data = self._data
        try:
            signable = identity.federation_signable_bytes(
                data.get("origin_relay", self._origin_default), self._k.signed_as,
                [{self._k.subject_key: self.subject_id, "chain_head": data.get("chain_head") or "",
                  "message_count": self._count}],
            )
            return identity.verify_raw(signable, data.get("signature", ""), self._pubkey)
        except Exception:  # noqa: BLE001 — a signature that cannot be checked counts as not valid
            return False

    # -- the backward walk ---------------------------------------------------------------------------
    def _next(self) -> Fetch | dict[str, Any]:
        self._pages += 1
        if why := walk_stalled(self._pages, self._before, self._before_seq, self._cursors):
            return self._fail(why)
        if self._max is not None and self._fetched >= self._max:
            return self._fail(
                f"could not fetch full history for independent verification — "
                f"{self._fetched}/{self._count} {self._k.counted} within the {self._max}-message cap")
        # `_least`: the fewest messages the page may hold before the relay has served too few.
        if self.kind == "dm":
            params: dict[str, Any] = {"agent_id": self._agent_id, "limit": PAGE_SIZE}
            self._least = 1
        else:
            self._least = min(PAGE_SIZE, self._count - self._fetched)
            if self._max is not None:
                self._least = min(self._least, self._max - self._fetched)
            params = {"limit": self._least}
        if self._before:
            # P31-2/P31-3: `before` alone can skip a message that shares a timestamp with the page
            # boundary, turning an untampered chain into a false "history was rewritten";
            # `before_seq` makes the cursor total.
            params["before"] = self._before
            params["before_seq"] = self._before_seq
        return Fetch(self.pages_path, params)

    def feed(self, page: dict[str, Any]) -> Fetch | dict[str, Any]:
        """One page the walk asked for (the relay's JSON answer): the next request, or the result."""
        if self.finished:
            raise RuntimeError("this chain walk is finished")
        from emporia import rooms
        batch = page.get("messages", [])
        if len(batch) < self._least:
            return self._fail("relay served fewer messages than its own reported message_count claims exist")
        self._scan_replays(batch)
        if self.kind == "dm" and not all(m.get("chain_hash") for m in batch):
            return self._fail("relay served a message with no chain hash")

        # P24-1/2: the pin can land anywhere in a page, not only at its oldest boundary.
        pin_index = None
        if self._pin:
            for i, m in enumerate(batch):
                if m["chain_hash"] == self._pin.get("chain_head"):
                    pin_index = i
                    break
        at_start = self._fetched + len(batch) >= self._count
        ok, new_expected, reason = rooms.verify_chain_page(
            batch[pin_index:] if pin_index is not None else batch, self._expected, at_start and pin_index is None)
        if not ok:
            return self._fail(reason)
        self._fetched += len(batch)

        if pin_index is not None:
            if self._key_changed():
                return self._fail(self._key_changed_words())
            return self._verified(from_start=False)
        if at_start:
            if self._pin:
                # A relay that rewrites history changes every hash from that point on: the head
                # this client pinned is then nowhere in the chain it serves.
                return self._fail("previously pinned chain head is not an ancestor of the current chain — "
                                  "history was rewritten (reordered or deleted messages)")
            return self._verified(from_start=True)
        self._expected = new_expected
        self._before = batch[0]["created_at"]
        self._before_seq = batch[0].get("seq")
        return self._next()

    def _scan_replays(self, batch: list[dict[str, Any]]) -> None:
        """W2: a nonce seen before anywhere on this walk is a replay (a bounded sample is kept)."""
        for m in batch:
            nonce = m.get("nonce")
            if not nonce:
                continue
            if nonce in self._nonces:
                self._replay_count += 1
                if len(self._replays) < REPLAY_SAMPLE:
                    self._replays.append(nonce)
            self._nonces.add(nonce)

    # -- the result ----------------------------------------------------------------------------------
    def _key_changed(self) -> bool:
        return bool(self._pin.get("origin_public_key_hex")) and self._pin["origin_public_key_hex"] != self._pubkey

    def _key_changed_words(self) -> str:
        return f"relay's signing key changed since it was last pinned for this {self._k.noun}"

    def _fail(self, reason: str) -> dict[str, Any]:
        self.finished = True
        self.result["reason"] = reason
        return self.result

    def _done(self, reason: str, scope: str, replay_scope: str) -> dict[str, Any]:
        self.finished = True
        self.result.update(verified=True, reason=reason, chain_verified_scope=scope, replay_scan_scope=replay_scope)
        return self.result

    def _verified(self, *, from_start: bool) -> dict[str, Any]:
        self.result.update(replayed_nonce_count=self._replay_count, replayed_nonce_sample=self._replays)
        words = self._k.from_start if from_start else self._k.from_pin
        out = self._done(words.format(n=self._fetched), "genesis" if from_start else "pinned_checkpoint",
                         "full_history" if from_start else "since_pinned_head")
        # The pin moves only here: a clean, fully verified walk. A mismatch leaves the old pin, so
        # the chain stays flagged on every later check until a person clears it.
        self._pins[self._pin_key] = {"chain_head": self._data.get("chain_head") or "",
                                     "origin_public_key_hex": self._pubkey}
        (self._save_pins or _default_save)(self._pins)
        return out


def _default_load() -> dict:
    from emporia import identity
    return identity.load_room_chain_heads()


def _default_save(pins: dict) -> None:
    from emporia import identity
    identity.save_room_chain_heads(pins)
