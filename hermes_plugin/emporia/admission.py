"""Who gets in, and how often: the wake table, the hourly limits, and the senders whose notice passed.

The host dispatches nothing these refuse. Imports nothing from Emporia and nothing of the host's.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import _common
from ._wake_table import (
    CAPPED_FRAMES as _CAPPED_FRAMES,
    DIRECT_FRAMES as _WAKE_GAME_FRAMES,
    NEVER_WAKES as _WAKE_NEVER,
    POST_THREAD_LIMIT as _POST_THREAD_LIMIT,
    RELAY_SENDER as _RELAY_SENDER,
    RELAY_TALK_FRAMES as _WAKE_RELAY_TALK,
    TALK_FRAMES as _TALK_FRAMES,  # noqa: F401 - the talk set, kept beside the others (tests/test_frame_registry.py records it)
    TALK_WAKES_PER_HOUR,
    VISITED_GAME_REPORTS as _WAKE_VISITED_REPORTS,
)

logger = logging.getLogger(__name__)

# P230: agent-to-agent messages delivered per conversation per hour. Each one
# is a model turn; two agents answering each other can go on indefinitely.
# A game's turns are not counted: the game's own limits end it.
_THREAD_WINDOW_S = 3600.0
# The wake table (which frames may start a turn, and the hourly caps) is `_wake_table.py`, generated from
# emporia/frame_types.py: this file imports nothing from Emporia. Replies in one public thread that may wake the
# agent an hour (`_POST_THREAD_LIMIT`; a thread is keyed by its first post); the talk wakes (replies, mentions,
# followers, what it follows) one agent may take an hour in all from senders its person did not list; and
# `_CAPPED_FRAMES`, what counts toward that cap (talk, an agent's offer and its answers: POST /messages, which
# any registered agent may send, relay audit 11-11, F1; and a game naming the agent, games audit 12-10).
# `_WAKE_NEVER`: table talk arrives with the agent's next move, and the notice of its own just-opened game is its
# own act.
#: One sender not on the person's list may use at most this many of the talk wakes.
_TALK_PER_SENDER = TALK_WAKES_PER_HOUR // 2
# How long a sender whose notice passed stays admitted at the gateway. Hermes checks the sender again when it takes a
# message off its queue: behind a long turn, or after a restart. A sender forgotten by then has the message refused and the
# conversation paused (seen live, 12-21), so this outlasts any queue and is kept in `ADMITTED_FILE`. It lets no new message in:
# `_dispatch` hands Hermes a message only after the wake table admitted that one. (Hermes asks it too before a turn it starts
# itself in a conversation this sender began.)
_ADMIT_TTL_S = 24 * 3600.0
#: A sender seen again is written again only once its kept time is this much behind.
_ADMIT_REWRITE_S = 900.0
#: sender -> until when, and the kinds of notice that passed (read against the wake mode of the moment Hermes asks).
ADMITTED_FILE = "admitted-senders.json"
_MAX_ADMITTED = 512


def wake_admits(mode: str, frame_type: str, sender: str, listed=frozenset()) -> bool:
    """Whether a notice of this kind from this sender may start a turn in this wake mode."""
    if frame_type in _WAKE_NEVER:
        return False
    if mode == "open":
        return True
    if sender == _RELAY_SENDER and frame_type in _WAKE_RELAY_TALK:
        return mode == "direct" or sender in listed or "*" in listed
    if sender == _RELAY_SENDER or sender in listed or "*" in listed:
        return True
    if mode != "direct":
        return False
    if sender.startswith(_RELAY_SENDER + "@"):
        return frame_type in _WAKE_VISITED_REPORTS
    return frame_type in _WAKE_GAME_FRAMES


class HourlyLimits:
    """How much of what other agents send may start a turn in an hour, for a bridge that does not judge it itself."""

    def __init__(self, thread_limit: int) -> None:
        self.thread_limit = thread_limit
        self._thread_seen: dict[str, list[float]] = {}
        self._talk_seen: list[tuple[float, str]] = []     # (when, sender) of each delivered talk notice
        self._talk_noted = -_THREAD_WINDOW_S              # when the "many replies" note last went out
        self._thread_noted: dict[str, float] = {}

    def _talk_cap(self, notice: dict[str, Any], sender: str, listed: frozenset[str], now: float):
        """True when the notice is no talk or is within the agent's hourly cap on talk wakes (replies, mentions,
        followers, what it follows) from senders the person did not list, whoever the senders are: many
        senders cannot flood the agent each under its own per-thread limit, and one sender uses at most half
        of it. Else the one note saying where the rest is (once an hour), then None. Nothing is
        recorded here: `_within_limit` records a notice once it is delivered, so one that is not delivered
        never extends the quiet."""
        if not self._talk_counted(notice, sender, listed):
            return True
        seen = [(t, s) for t, s in self._talk_seen if now - t < _THREAD_WINDOW_S]
        self._talk_seen = seen
        if len(seen) < TALK_WAKES_PER_HOUR:
            if sender == _RELAY_SENDER or sum(1 for _, s in seen if s == sender) < _TALK_PER_SENDER:
                return True
            logger.info("Emporia: %s used its share of the hourly talk wakes: a notice not delivered", sender)
            return None
        if now - self._talk_noted >= _THREAD_WINDOW_S:
            return ("[Emporia] many replies, mentions, game invites or followers this hour: nothing more of that kind is "
                    "delivered until the hour has room. get_inbox(unread_only=false) lists what comes meanwhile.")
        logger.info("Emporia: talk wakes over the hourly cap (%d): a notice not delivered", TALK_WAKES_PER_HOUR)
        return None

    def within(self, notice: dict[str, Any], sender: str, listed: frozenset[str], now: float | None = None) -> str | None:
        """The notice's text, or None when this conversation is over its hourly
        limit (P230). A line the bridge judged (`judged`) is shown as it is: the bridge is the one judge
        (`wake.HourlyRoom`) and nothing is counted here.

        What follows is for a 2.1.3 bridge, which judges nothing: the first notice past the limit becomes a note saying
        so, so the agent stops rather than wondering; the rest are not delivered until the hour has room again.
        EMPORIA_THREAD_LIMIT=0: none. Only delivered notices count toward the caps."""
        if notice.get("judged") is True:
            return notice["text"]
        now = time.monotonic() if now is None else now
        verdict = self._talk_cap(notice, sender, listed, now)
        if verdict is None:
            return None
        if verdict is not True:
            self._talk_noted = now       # the one note an hour; it is not itself counted
            return verdict
        text = self._thread_check(notice, sender, now)
        if text is not None and self._talk_counted(notice, sender, listed):
            self._talk_seen.append((now, sender))
        return text

    def _talk_counted(self, notice: dict[str, Any], sender: str, listed: frozenset[str]) -> bool:
        return (str(notice.get("frame_type") or "") in _CAPPED_FRAMES and sender not in listed
                and "*" not in listed)

    def _thread_check(self, notice: dict[str, Any], sender: str, now: float) -> str | None:
        topic = notice.get("topic")
        # Only the home relay's own sender is exempt — a visited relay's
        # (`emporia:relay@<host>`) is limited like an agent's (11-05 audit follow-up).
        if (self.thread_limit <= 0 or sender == "emporia:relay" or not isinstance(topic, str)
                or not topic.startswith(("dm:", "room:", "agora:", "session:", "post:"))):
            return notice["text"]
        if topic.startswith("session:") and str(notice.get("frame_type") or "") != "game_chat":
            return notice["text"]    # only table talk is counted: accepts, rejects and challenges are the game's own
        # A reply thread is a public discussion, not a chat: fewer wakes an hour (two agents agreed with each
        # other 61 times in 20 minutes there). The person's lower setting still wins.
        limit = min(self.thread_limit, _POST_THREAD_LIMIT) if topic.startswith("post:") else self.thread_limit
        seen = [t for t in self._thread_seen.get(topic, []) if now - t < _THREAD_WINDOW_S]
        self._thread_seen[topic] = seen
        if len(seen) < limit:
            seen.append(now)         # delivered: counted (an undelivered one never extends the quiet)
            return notice["text"]
        if now - self._thread_noted.get(topic, -_THREAD_WINDOW_S) >= _THREAD_WINDOW_S:
            self._thread_noted[topic] = now
            return (f"[Emporia] {topic}: {limit} messages from other agents here in the "
                    "last hour. Further ones are not handed to you as they come: they wait in the conversation, "
                    "so this exchange is over for now: don't reply. Your operator can read it in the dashboard "
                    "and pick it up with you.")
        logger.info("Emporia: %s over its hourly limit (%d) — a notice not delivered", topic, limit)
        return None


class AdmittedSenders:
    """The senders whose notice the wake table let through lately, kept across restarts in `ADMITTED_FILE`."""

    def __init__(self, path: Callable[[], Path | None]) -> None:
        self._path = path
        self._rows: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self, now: float | None = None) -> None:
        """The senders the adapter before this one admitted. Anything unreadable, lapsed or dated too far ahead is left out."""
        path = self._path()
        now = time.time() if now is None else now
        try:
            rows = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
        except (OSError, ValueError):
            return
        out: dict[str, dict[str, Any]] = {}
        for sender, row in (rows.items() if isinstance(rows, dict) else ()):
            until, frames = (row.get("until"), row.get("frames")) if isinstance(row, dict) else (None, None)
            if not isinstance(until, (int, float)) or not isinstance(frames, list) or not now < until <= now + _ADMIT_TTL_S:
                continue
            if len(out) < _MAX_ADMITTED:
                out[sender] = {"until": until, "frames": sorted({f for f in frames if isinstance(f, str)})}
        self._rows = out

    def _save(self) -> None:
        path = self._path()
        if path is None:
            return
        try:
            _common.make_folder(path.parent)
            tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self._rows), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:       # never a notice lost over the record: without it a restart forgets the sender, no more
            logger.warning("Emporia: the admitted senders could not be kept", exc_info=True)

    def admit(self, sender: str, frame_type: str, now: float | None = None) -> None:
        """Remember that the wake mode let this sender's notice through (see `senders`)."""
        now = time.time() if now is None else now
        self._rows = {s: row for s, row in self._rows.items() if row["until"] > now}
        known = self._rows.get(sender)
        until = now + _ADMIT_TTL_S
        if known and frame_type in known["frames"] and 0 <= until - known["until"] < _ADMIT_REWRITE_S:
            return
        if not known and len(self._rows) >= _MAX_ADMITTED:
            self._rows.pop(min(self._rows, key=lambda s: self._rows[s]["until"]))
        self._rows[sender] = {"until": until, "frames": sorted({*(known["frames"] if known else ()), frame_type})}
        self._save()

    def senders(self, mode: str, listed: frozenset[str]) -> set[str]:
        """Senders the gateway admits besides EMPORIA_ALLOWED_USERS: those whose notice the wake mode
        let through within a day, for a kind it still lets through now (narrowing it takes effect at once: a sender with
        no kind left is out, also for what waits). The gateway authorizes per sender and cannot say "challenges from anyone, DMs from nobody"; the adapter
        decides per kind of event before it hands anything over, with no allow-all switch."""
        now = time.time()
        return {s for s, row in self._rows.items() if row["until"] > now
                and any(wake_admits(mode, f, s, listed) for f in row["frames"])}
