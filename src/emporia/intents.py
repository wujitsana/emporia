"""The same act asked twice lands once (IDEMP).

Every creation tool used to mint a fresh nonce inside the call, and the relay's duplicate check is keyed on that
nonce, so a retry (the answer was lost, the model asked again, the host ran the call again after a crash) made a
second message, post, game or room. Here the tool derives an *intent key* from what was asked, before anything is
sealed, and keeps a small write-ahead ledger. A repeat inside the window reuses the first call's nonce and signed
time, so the relay's own `ERR_DUPLICATE_NONCE` refusal is the proof that the act landed:

    with intents.once(agent, relay, "post", target, meaning) as act:
        if act.done:
            return act.answer()                 # landed a moment ago: the first result, `already: true`
        ... build, seal and sign with act.nonce and act.at ...
        act.sent(post_id=...)                   # write-ahead: recorded before the request leaves
        r = request(...)
        if act.verdict(r.status_code, r.json().get("detail")) == "duplicate":
            return act.answer()

Nothing here touches the wire, a relay or a payment. The model never sees a key. No message text is kept: the key
is an HMAC under a secret held in the ledger itself, and an entry holds the nonce, the signed time, the state and the
ids only. The secret sits in the same file as the hashes, so the HMAC does not hide a short guessable text ("ok") from
whoever can read the file: such a reader could confirm a guess. That is no more than reading the agent's keys beside it,
which the key guard already keeps from an unattended turn; where the keys have moved to a signer and this file stayed,
the file is the one to guard.

The ledger is one 0600 file per agent next to its keys (`<key>.intents.json`), written atomically under a flock on
the key folder, as the payment in-flight record is. It is bounded (`MAX_ENTRIES`, `MAX_BYTES`). A ledger that cannot be
read or written never stops a tool: the call goes ahead with a fresh nonce, as before this module, and says nothing
false.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import UTC, datetime
from typing import Any

from emporia.canonical import canonical_lenient

logger = logging.getLogger(__name__)

#: A landed act answers "already" for this long; two minutes later the same words are a new act.
REPEAT_WINDOW_S = 120
#: A `sent` or `unknown` entry (no answer seen) is resent with its own nonce for this long, then forgotten. Minutes, not a
#: day: a retry after a lost answer comes at once, and the same words hours later are a new message the agent means.
OPEN_TTL_S = 10 * 60
MAX_ENTRIES = 200
MAX_BYTES = 128 * 1024
_ID_KEEP = 8              # at most this many ids are kept per entry
_ID_MAX_LEN = 120
#: The names of the ids an entry keeps, and the characters a value may have (the relay's own id shapes): nothing else is
#: ever said back in the tool's voice.
_ID_NAMES = frozenset({"id", "post_id", "session_id", "thread_id", "room_id", "message_id"})
_ID_CHARS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@#-]*")

_LOCK = threading.Lock()
_now = time.time          # a test replaces it


def _path(agent_id: str):
    from emporia import agent_wallet
    base = agent_wallet._key_base(agent_id)
    return base.with_name(base.name.removesuffix(".priv") + ".intents.json")


@contextlib.contextmanager
def _held(path):
    """The ledger, held against this process's threads and every other process acting as the same agent."""
    with _LOCK:
        fd = None
        try:
            import fcntl
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path.parent, os.O_RDONLY)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except (ImportError, OSError):     # no flock here (Windows): this process only
            if fd is not None:
                os.close(fd)
            fd = None
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)


def _load(path) -> dict[str, Any]:
    """The ledger as `{"secret": hex, "entries": {key: entry}}`. A file that does not parse is an empty ledger (it is
    rewritten on the next save); a file that cannot be read at all raises OSError (the caller then goes without)."""
    try:
        raw = path.read_text()
    except FileNotFoundError:
        raw = ""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    secret = data.get("secret")
    entries = data.get("entries")
    if not (isinstance(secret, str) and len(secret) == 64):
        secret, entries = secrets.token_hex(32), {}        # no secret yet, or a damaged file: start over
    if not isinstance(entries, dict):
        entries = {}
    clean = {k: e for k, e in entries.items() if isinstance(k, str) and _valid(e)}
    return {"secret": secret, "entries": clean}


def _valid(e: Any) -> bool:
    return (isinstance(e, dict) and isinstance(e.get("n"), str) and isinstance(e.get("at"), str)
            and e.get("s") in ("held", "sent", "unknown", "landed") and isinstance(e.get("t"), (int, float))
            and isinstance(e.get("ids", {}), dict))


def _save(path, data: dict[str, Any]) -> None:
    """Prune, bound and write the ledger: oldest entries go first when it is too large."""
    now = _now()
    entries: dict[str, Any] = data["entries"]
    for k in [k for k, e in entries.items() if _expired(e, now)]:
        del entries[k]
    while True:
        if len(entries) > MAX_ENTRIES:
            del entries[min(entries, key=lambda k: entries[k]["t"])]
            continue
        blob = json.dumps(data, separators=(",", ":")).encode()
        if len(blob) <= MAX_BYTES or not entries:
            break
        del entries[min(entries, key=lambda k: entries[k]["t"])]
    from emporia import identity
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity._write_secret_atomically(path, blob)


def _expired(e: dict[str, Any], now: float) -> bool:
    age = now - float(e["t"])
    return age >= (REPEAT_WINDOW_S if e["s"] in ("landed", "held") else OPEN_TTL_S)


def _canonical(*parts: Any) -> bytes:
    return canonical_lenient(parts).encode()


def key_for(secret_hex: str, agent: str, relay: str, tool: str, target: Any, meaning: Any) -> str:
    """The intent key: an HMAC of who asked, on which relay, which tool, where the act goes and what it says
    (before sealing), under the ledger's own secret. Equal asks give equal keys; the key reveals nothing of the text."""
    return hmac.new(bytes.fromhex(secret_hex), _canonical(agent, relay, tool, target, meaning), hashlib.sha256).hexdigest()


def _ids(ids: dict[str, Any]) -> dict[str, str]:
    """Only short ids of a known name, in the id character set: never text, never a name the relay made up."""
    out: dict[str, str] = {}
    for k, v in ids.items():
        if len(out) < _ID_KEEP and k in _ID_NAMES and isinstance(v, str) and len(v) <= _ID_MAX_LEN \
                and _ID_CHARS.fullmatch(v):
            out[k] = v
    return out


class Act:
    """One creation. `nonce` and `at` are what to sign with; `done` says it landed a moment ago (see `answer`)."""

    def __init__(self, path, key: str | None, entry: dict[str, Any] | None, fresh_nonce: str, now: float) -> None:
        self._path = path
        self._key = key                 # None: no ledger (it could not be read or written)
        self._entry = entry
        # an earlier call of this act may have landed ("held" is only another turn that has not sent yet)
        self.resend = bool(entry) and entry["s"] in ("sent", "unknown")
        self.done = bool(entry) and entry["s"] == "landed"
        #: Another call of this very act reserved the nonce and has not sent yet: both may build the same object, so the
        #: one that gets the relay's "duplicate" must put back what it found (`resend` and `twin` are asked together).
        self.twin = bool(entry) and entry["s"] == "held"
        self.nonce = entry["n"] if entry else fresh_nonce
        self.at = entry["at"] if entry else datetime.fromtimestamp(now, UTC).isoformat()
        self.duplicate = False          # the relay said this nonce is already stored
        self._fresh = entry is None     # no earlier try of this act is on record
        self._ids: dict[str, str] = dict(entry.get("ids") or {}) if entry else {}
        self._sent = False
        self._held = False              # this call reserved the entry (see `once`) and has not yet sent

    # ---- the answer ------------------------------------------------------------------------------------------
    def answer(self) -> dict[str, Any]:
        """The first result, marked `already: true`: what to return when `done` or when the relay said duplicate."""
        e = self._entry or {}
        ago = max(0, int(_now() - float(e.get("t", _now()))))
        advice = f"A different text, or a wait of {REPEAT_WINDOW_S} seconds, sends a new one"
        note = (f"this was already sent {ago} s ago; nothing was sent again. {advice}") if self.done else \
               f"the relay already holds this one (an earlier try of the same call landed); nothing was sent again. {advice}"
        return {"success": True, "already": True, **self._ids, "note": note}

    # ---- the ledger ------------------------------------------------------------------------------------------
    def _write(self, state: str | None, ids: dict[str, Any] | None = None) -> None:
        """Set this act's entry (state None: delete it). Never raises: a ledger that fails costs idempotence only."""
        if self._key is None:
            return
        try:
            with _held(self._path):
                data = _load(self._path)
                if state is None:
                    data["entries"].pop(self._key, None)
                else:
                    self._ids.update(_ids(ids or {}))
                    data["entries"][self._key] = {"n": self.nonce, "at": self.at, "s": state, "t": _now(),
                                                  "ids": self._ids}
                _save(self._path, data)
        except (OSError, ValueError, TypeError):
            logger.info("could not write the intent ledger", exc_info=True)
            self._key = None

    def sent(self, **ids: Any) -> None:
        """Write-ahead: call just before the request leaves. `ids` are ids already known (a post's and a game's are
        computed from the signed payload)."""
        self._sent = True
        self._held = False
        self._write("sent", ids)

    def landed(self, **ids: Any) -> None:
        """The relay stored it. `ids` is what its answer carried: not kept, so a repeat answer never says an id the relay
        chose (the ids this client computed before sending are the ones that stand)."""
        self._write("landed")

    def unknown(self) -> None:
        self._write("unknown")

    def refused(self) -> None:
        """The relay refused it: a corrected retry is a new act."""
        self._write(None)

    def forget(self) -> None:
        """What landed no longer answers this ask (a game that has since ended): the next ask like it is a new act."""
        self._write(None)

    def verdict(self, status: int, detail: Any = None, /, **ids: Any) -> str:
        """Settle the act from the relay's status (and its `detail`): "landed" (2xx), "duplicate" (409 with
        `ERR_DUPLICATE_NONCE` on an act with an earlier try on record: that try landed; `duplicate` is set and `answer()` is the result), "refused" (any
        other 4xx but 408 and 429, which a relay may answer before it looks for a duplicate) or "unknown" (those, 5xx,
        anything else). `ids` are the ones a 2xx answer gave."""
        from emporia.wire import ERR_DUPLICATE_NONCE, error_code
        if 200 <= status < 300:
            self.landed(**ids)
            return "landed"
        if status == 409 and error_code(detail) == ERR_DUPLICATE_NONCE:
            if self._fresh:
                # No earlier try of this act is on record, so this nonce was not ours to have landed (a collision, or
                # a relay that lies): the tool reports the relay's refusal as it always did, and nothing is kept.
                self.refused()
                return "refused"
            self.duplicate = True
            self._entry = {"t": _now()}
            self.landed(**ids)
            return "duplicate"
        if 400 <= status < 500 and status not in (408, 429):
            self.refused()
            return "refused"
        self.unknown()
        return "unknown"

    def __enter__(self) -> Act:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None and self._sent:
            self.unknown()              # the answer never came: the same act asked again resends this nonce
        self.close()

    def close(self) -> None:
        """Call when the tool is done with the act (a `finally`): a reservation that never sent is given back. An act
        that was sent and has no verdict stays `sent`: asked again, it resends its own nonce."""
        if self._held and not self._sent:
            self._release()

    def _release(self) -> None:
        if self._key is None:
            return
        try:
            with _held(self._path):
                data = _load(self._path)
                e = data["entries"].get(self._key)
                if e and e["s"] == "held" and e["n"] == self.nonce:
                    del data["entries"][self._key]
                    _save(self._path, data)
        except (OSError, ValueError, TypeError):
            logger.info("could not release an intent reservation", exc_info=True)


def once(agent: str, relay: str, tool: str, target: Any, meaning: Any) -> Act:
    """The act for this ask: a new one (fresh nonce and time), a resend of one that may not have landed (its nonce and
    time again), or one that landed inside `REPEAT_WINDOW_S` (`done`). Use as a context manager. The lookup is done
    under the ledger's lock, so two turns issuing the same act get one nonce."""
    from emporia.wire import new_message_nonce
    now = _now()
    fresh = new_message_nonce()
    try:
        path = _path(agent)
        with _held(path):
            data = _load(path)
            key = key_for(data["secret"], agent, relay, tool, target, meaning)
            entry = data["entries"].get(key)
            if entry is not None and _expired(entry, now):
                entry = None
            act = Act(path, key, dict(entry) if entry else None, fresh, now)
            if entry is None:
                # Reserve the nonce and time at once, under the lock, so that a second turn asking the same thing
                # before this one has sent finds them and reuses them: one nonce, one object.
                data["entries"][key] = {"n": act.nonce, "at": act.at, "s": "held", "t": now, "ids": {}}
                _save(path, data)
                act._held = True
            return act
    except (OSError, ValueError, TypeError, ImportError):
        logger.info("the intent ledger cannot be used; going without", exc_info=True)
        return Act(None, None, None, fresh, now)
