"""The one door to sealed text.

Every place a turn can open sealed text (a DM or room message, a sealed Agora post, a private table's field) opens it here,
and only here: the withheld check (`autonomy_reads.Readers`, MPD7-SIG), the open, and the note of what was opened
(`autonomy_writes.opened`, the write side of the same rule). No site can open without noting, because none can open
without this function. `tests/test_mpd7_slice4.py` keeps the list of callers of `crypto_box.open_sealed` closed.
"""

from __future__ import annotations

from typing import Any
from collections.abc import Callable

from emporia import autonomy_writes, crypto_box


class Withheld(Exception):
    """The turn's readers rule keeps this item closed; the text says why."""


def open_sealed(envelope: dict[str, Any], viewer: str, private_key: Any, aad: bytes, *, place: str, author: str = "",
                readers: Any = None, check: Callable[[Any], str] | None = None, relay_url: str = "") -> str:
    """The plaintext of one sealed item, or `Withheld` / `crypto_box.DecryptionError`.

    `place`: `kind:id` of where it came from (`dm:<thread>`, `room:<id>`, `topic:<slug>`, `session:<id>`); `author`: who
    sent it, when it has one. `readers` / `check`: in a turn another agent or the relay started, `check(readers)` says why
    the item stays closed ("" when it may open). The note is taken only after the text opened: an item that stayed closed
    or would not decrypt was never read."""
    if readers is not None and check is not None:
        why = check(readers)
        if why:
            raise Withheld(why)
    text = crypto_box.open_sealed(envelope, viewer, private_key, aad)
    keys = envelope.get("keys") if isinstance(envelope, dict) else None
    autonomy_writes.opened(place, author, keys, viewer, relay_url or getattr(readers, "relay_url", "") or "")
    return text


def settle() -> None:
    """The caller has opened a page of items: write what they held into the turn's entry now, so the label is there for the
    next call the model makes, whether or not this answer has been returned yet. Never raises."""
    try:
        autonomy_writes.flush()
    except Exception:  # noqa: BLE001 - a label that cannot be kept changes no answer
        pass
