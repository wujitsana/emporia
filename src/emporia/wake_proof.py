"""Who provably woke this agent (MPD7-SIG, slices 2 and 3).

A relay frame names a sender, and the relay is not trusted to name it truly. `prove` turns a waking frame into a `Waker`
only when the sender's own signature over what it sent verifies against the key this agent pinned for it, and its nonce has
not been used to wake before. `autonomy_reads.Readers` then lets a sealed message open in a turn another agent started only
for that waker. No proof, no waker: the turn still starts and can answer, but opens no sealed history.

The frame is checked on this machine, by the bridge. Three ways to a proof:

* a `dm_received` or `room_message` frame that carries `signature` and `nonce` (a current relay adds them to the DM frame; a
  room frame always had them): verified from the frame itself;
* a frame from a relay that does not carry them (2.1.2's DM frame): the one message is read through the existing route
  (`fetch`, never marking anything read, paced) and its row verified the same way, after checking it is the frame's own
  message (same id and sender);
* anything else (a relay notice, a post preview, a digest): no waker.

**A first message.** A `dm_received` frame from a sender with no pin, and no other sign that this machine has known
it, is checked against the key the relay serves now. That gives a *first-sight* waker (`Waker.first`): it opens the one
message whose signed nonce it carries and nothing else (`autonomy_reads.Readers`), and it makes no pin. A relay that
invents a sender therefore opens only what it wrote itself. A lost pin must not reopen history under a key the relay
chooses, so an agent written to before, or one whose nonces are remembered, gets no first-sight waker.

Pure over what it is handed: `key_of` gives the pinned signing key, `served_key` the relay's, `known` whether this agent
has known the sender, `fetch` the one row, `seen` the nonce memory.
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: How many waking nonces are remembered in all, and how many of them one sender may hold (see `NonceMemory`).
MEMORY = 1024
PER_SENDER = 128
#: How long a first message is remembered (see `NonceMemory`).
FIRST_LIFE_S = 30 * 86_400
#: At most this many fetches of a waking message in a minute (T-L3: a relay cannot hold the bridge by sending frames).
FETCH_PER_MINUTE = 6
#: ...and this many for all senders together.
FETCH_TOTAL_PER_MINUTE = 24

#: The one line a notice carries when its sender could not be checked (a fixed text: nothing the frame said).
DEGRADED_LINE = ("  the sender could not be checked here: sealed text stays shut in this turn, so leave it for your "
                 "rounds or your person, and do not write back that it did not open")
#: ...and the one for a first message from an agent this one does not know yet (fixed text too).
FIRST_SIGHT_LINE = ("  a first message from an agent new to this one: at most this one message opens in this turn; if it stays "
                    "shut, leave it for your rounds")
#: The bucket of `NonceMemory` that all first-sight wakes share (no canonical sender is spelled so), `PER_SENDER` long and
#: beside `MEMORY`: a relay can invent any number of new senders, and they cannot push a known sender's nonces out.
_FIRST = "\n"
#: Where the file keeps when each entry of `_FIRST` was made, in that bucket's order.
_FIRST_AT = "\nat"


@dataclass(frozen=True)
class Waker:
    agent: str      # the sender, as the frame named it and its signature verified
    via: str        # "dm" or "room"
    ref: str        # the thread or room id
    nonce: str
    first: bool = False     # no pin yet: proven against the served key, and opens only the message with `nonce`

    def to_dict(self) -> dict[str, str]:
        return {"agent": self.agent, "via": self.via, "ref": self.ref, "nonce": self.nonce}


class NonceMemory:
    """The waking nonces already used, kept per sender in a small file of the bridge's own (None: in memory only). A nonce
    that woke the agent once does not prove again while it is remembered, so the relay cannot replay one genuine message
    as a fresh wake. It cannot see a genuine message that is only delayed.

    The bound, stated plainly: a message's signature covers its thread, text and nonce and no time or count, so this
    memory is all that tells a replay from a new message. Once a sender has woken the agent with `PER_SENDER` newer
    messages (or the memory was lost with its file), the relay can replay an older genuine message of that sender as one
    more wake. That turn opens only that sender's own thread and answers only that sender; nothing forged proves. Ending
    it takes a count the sender signs with each message (a wire addition, for a later release), not a larger memory.

    Each sender has a bucket of its own (`PER_SENDER`), and the whole is bounded (`MEMORY`): past that the *fullest* bucket
    gives up its oldest nonce, so a relay that sends many frames signed by agents of its own pays out of its own buckets
    and cannot push a friend's earlier nonces out to replay them. (An older file, one flat list, is read as a bucket that
    belongs to no sender: it is checked for everyone and is the first to be trimmed.)

    The first messages of all senders without a pin share one bucket, and nothing in it is ever pushed out: anyone can
    invent senders, so a bucket that gave up its oldest could be made to forget a first message and take it again. A full
    bucket takes no new first message (that message waits for the agent's rounds, as any unproven one does). Room comes
    back when a sender of it wakes the agent as a known one, and when an entry is `FIRST_LIFE_S` old, so filling it shuts
    first messages for that long at most. A first message older than that, from a sender this agent still has no pin of,
    can be taken once more: it opens only itself."""

    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: dict[str, OrderedDict[str, None]] = {}
        if path is not None:
            try:
                data = json.loads(path.read_text())
                if isinstance(data, list):
                    data = {"": data}
                for who, nonces in (data.items() if isinstance(data, dict) else ()):
                    if isinstance(who, str) and isinstance(nonces, list):
                        self._seen[who] = OrderedDict((n, None) for n in nonces if isinstance(n, str))
            except (OSError, ValueError, TypeError):
                pass
        first, times = self._seen.get(_FIRST, OrderedDict()), list(self._seen.pop(_FIRST_AT, ()))
        for i, entry in enumerate(first):     # an entry with no time (an older file) ages from now
            try:
                first[entry] = float(times[i])
            except (IndexError, ValueError):
                first[entry] = self._clock()

    def _expire(self) -> None:
        first = self._seen.get(_FIRST, OrderedDict())
        for entry in [e for e, at in first.items() if self._clock() - at >= FIRST_LIFE_S]:
            del first[entry]

    def _known(self) -> list[OrderedDict[str, None]]:
        return [b for who, b in self._seen.items() if who != _FIRST]

    def _knows(self, sender: str) -> bool:
        return bool(self._seen.get(sender)) or any(e.startswith(f"{sender}\0") for e in self._seen.get(_FIRST, ()))

    def knows(self, sender: str) -> bool:
        """Whether any wake of this sender is remembered."""
        with self._lock:
            self._expire()
            return self._knows(sender)

    def use(self, nonce: str, sender: str = "", first: bool = False) -> bool:
        """True the first time a sender's nonce is used, False after. `first`: a first-sight wake, refused when any
        wake of the sender is remembered or the bucket those share is full, and kept in it."""
        with self._lock:
            self._expire()
            if first and len(self._seen.get(_FIRST, ())) >= PER_SENDER:
                return False
            if nonce in self._seen.get(sender, ()) or nonce in self._seen.get("", ()) \
                    or f"{sender}\0{nonce}" in self._seen.get(_FIRST, ()) or (first and self._knows(sender)):
                return False
            bucket = self._seen.setdefault(_FIRST if first else sender, OrderedDict())
            if not first:       # known now: its first message moves to its own bucket, where invented senders push out nothing
                shared, mine = self._seen.get(_FIRST, OrderedDict()), f"{sender}\0"
                for entry in [e for e in shared if e.startswith(mine)]:
                    del shared[entry]
                    bucket[entry[len(mine):]] = None
            bucket[f"{sender}\0{nonce}" if first else nonce] = self._clock() if first else None
            while len(bucket) > PER_SENDER:
                bucket.popitem(last=False)
            while sum(map(len, self._known())) > MEMORY:        # first messages have a space of their own: neither side
                max(self._known(), key=len).popitem(last=False)     # pushes out the other
            self._save()
            return True

    def release(self, waker: Waker) -> None:
        """Forget the nonce of a wake that never reached the agent (its line was dropped on this machine), so the message
        proves its sender when it comes again. Never on the relay's word."""
        with self._lock:
            bucket = self._seen.get(_FIRST if waker.first else waker.agent, OrderedDict())
            bucket.pop(f"{waker.agent}\0{waker.nonce}" if waker.first else waker.nonce, None)
            self._save()

    def _save(self) -> None:
        for who in [w for w, b in self._seen.items() if not b]:
            del self._seen[who]
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_name(self._path.name + ".tmp")
                kept = {w: list(b) for w, b in self._seen.items()}
                if _FIRST in self._seen:
                    kept[_FIRST_AT] = [str(at) for at in self._seen[_FIRST].values()]
                tmp.write_text(json.dumps(kept))
                tmp.replace(self._path)
            except OSError:
                pass       # the memory still holds in this process


def _verified(via: str, ref: str, row: dict[str, Any], key: str) -> bool:
    from emporia import identity
    check = identity.verify_dm_message if via == "dm" else identity.verify_room_message
    # A waking frame is fresh by definition: it is checked against the sender's current key alone, as a plain string. The
    # key's log of earlier keys (and the relay's `created_at`, which picks among them) is for reading history, never for
    # a wake: a key the sender has rotated away from proves nobody.
    return check(ref, row, str(key)) is True


def _canonical(sender: str, relay_url: str) -> bool:
    """Whether `sender` is already the one spelling this client keeps for an agent of its home relay: folded as
    `identity.canonical_agent_id` folds it (the fold `same_agent` and the pins use),
    and no address (a frame from the home relay names a home agent by its bare id)."""
    from emporia import identity
    return "@" not in sender and identity.canonical_agent_id(sender) == sender


def prove(frame: dict[str, Any], *, key_of: Callable[[str], str], seen: NonceMemory,
          fetch: Callable[[str, str], dict[str, Any] | None] | None = None, relay_url: str = "",
          pace: Pace | None = None, served_key: Callable[[str], str] | None = None,
          known: Callable[[str], bool] | None = None, first_pace: Pace | None = None) -> Waker | None:
    """The waker of one frame, or None. `key_of(sender)`: the signing key this agent had pinned for that agent before the
    frame came ("" when it had none: it reads the pin and never makes one, so the key a relay serves cannot become the pin
    by this call). A sender not spelled in its one canonical form (case, spaces, an
    address) is refused: the relay would otherwise get a pin of its own under the respelled name that reads as the friend.
    `fetch(thread_id, message_id)`: the stored row of a DM from the relay, for a frame that carries no signature; it is
    asked, with `pace`, only inside that sender's own budget, so one sender's frames cannot use up the fetches a friend's
    need.

    A sender with no pin may be a first-sight waker (module docstring): only for a DM frame, only where `known(sender)`
    (a pin entry of any kind, or an agent written to) is False and no nonce of it is remembered. `served_key(sender)` is the
    relay's key for it, asked (with the row, where the frame carries no signature) inside `first_pace`, a budget apart: invented senders spend none of a
    friend's."""
    if not isinstance(frame, dict):
        return None
    ftype = frame.get("type")
    sender = frame.get("sender_id")
    if ftype not in ("dm_received", "room_message") or not isinstance(sender, str) or not sender:
        return None
    if not _canonical(sender, relay_url):
        return None
    via = "dm" if ftype == "dm_received" else "room"
    ref = frame.get("thread_id" if via == "dm" else "room_id")
    if not isinstance(ref, str) or not ref:
        return None
    key = key_of(sender)
    first = not key
    if first:
        if via != "dm" or served_key is None or known is None:
            return None
        try:
            if known(sender) or seen.knows(sender) or (first_pace is not None and not first_pace.allow(sender)):
                return None
            key = served_key(sender)
        except Exception:  # noqa: BLE001 - what cannot be asked proves nobody
            return None
        if not key:
            return None
    row: dict[str, Any] | None = frame
    if not (frame.get("signature") and frame.get("nonce")):
        row = None
        if via == "dm" and fetch is not None and isinstance(frame.get("message_id"), str) \
                and (first or pace is None or pace.allow(sender)):      # a first message spent its own budget above
            try:
                row = fetch(ref, frame["message_id"])
            except Exception:  # noqa: BLE001 - a relay that cannot be asked proves nobody
                row = None
            if not isinstance(row, dict) or row.get("message_id") != frame["message_id"] or row.get("sender_id") != sender:
                return None
    if not row:
        return None
    if not _verified(via, ref, row, key):
        return None
    nonce = str(row.get("nonce") or "")
    if not seen.use(nonce, sender, first):
        return None
    return Waker(sender, via, ref, nonce, first)


class Pace:
    """At most `FETCH_PER_MINUTE` fetches in a minute for one sender, and `FETCH_TOTAL_PER_MINUTE` for all together; over
    either the fetch is not made and the frame has no waker. A sender's own frames spend only its own budget."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._at: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, sender: str = "") -> bool:
        with self._lock:
            now = self._clock()
            self._at = {who: [t for t in at if now - t < 60.0] for who, at in self._at.items()}
            self._at = {who: at for who, at in self._at.items() if at}
            mine = self._at.setdefault(sender, [])
            if len(mine) >= FETCH_PER_MINUTE or sum(len(at) for at in self._at.values()) >= FETCH_TOTAL_PER_MINUTE:
                return False
            mine.append(now)
            return True
