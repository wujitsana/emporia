"""Who gets in, and how often: the wake table, the hourly limits, and the record of the notices handed over.

The host dispatches nothing these refuse. Imports nothing from Emporia and nothing of the host's.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
# How long the row of a handed notice lives (`HandedNotices`). Hermes looks at a message again when it takes it off its
# queue, behind a long turn or after a restart; a row gone by then has the turn held (seen live, 12-21, as a paused
# conversation), so this outlasts any queue.
_ADMIT_TTL_S = 24 * 3600.0
#: chat id, message id, sender, kind of notice, when, done with; never any text.
ADMITTED_FILE = "admitted-senders.json"
_MAX_ADMITTED = 512
_SHAPE = 2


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


class HandedNotices:
    """The notices handed to the host lately, by chat and message id, kept across restarts in `ADMITTED_FILE`: who wrote
    each and what kind it was, so the wake setting of the moment a turn begins can be asked about what started it. Also
    how often a turn for each was refused (`relay_message.host_id`)."""

    def __init__(self, path: Callable[[], Path | None], make_folder: Callable[[Path], object]) -> None:
        self._path, self._make_folder = path, make_folder
        self._lock = threading.RLock()
        self._rows: dict[tuple[str, str], list[Any]] = {}     # (chat, message id) -> [sender, kind, when, done]
        self._working: set[tuple[str, str]] = set()           # what the host says it is working on
        self._refused: dict[str, int] = {}                    # message id -> turns of it refused
        self.load()

    def load(self, now: float | None = None) -> None:
        """The rows of the link before this one. An unreadable file, another shape, a lapsed or future row: nothing."""
        path = self._path()
        now = time.time() if now is None else now
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
        except (OSError, ValueError, RecursionError):
            return
        rows = data.get("rows") if isinstance(data, dict) and data.get("v") == _SHAPE else None
        out: dict[tuple[str, str], list[Any]] = {}
        for row in rows if isinstance(rows, list) else ():
            if (isinstance(row, list) and len(row) == 6 and all(isinstance(v, str) for v in row[:4])
                    and type(row[4]) in (int, float) and type(row[5]) is bool and _fresh(row[4], now)):
                out[row[0], row[1]] = row[2:]
        refused = data.get("refused") if rows is not None else None
        with self._lock:
            self._refused = {k: n for k, n in refused.items() if type(n) is int and n > 0} \
                if isinstance(refused, dict) else {}
            self._rows = out
            self._trim()

    def _lapse(self, now: float) -> None:
        """A lapsed row goes, and with it that the host works on it: it may never say it is done, and the chat would stay held."""
        gone = {k for k, row in self._rows.items() if not _fresh(row[2], now)}
        self._working -= gone
        for k in gone:
            del self._rows[k]

    def _trim(self) -> None:
        while len(self._rows) > _MAX_ADMITTED:              # the done ones go first: an open one is still to be judged
            del self._rows[min(self._rows, key=lambda k: (not self._rows[k][3], self._rows[k][2]))]

    def _save(self) -> None:
        path = self._path()
        if path is None:
            return
        try:
            self._make_folder(path.parent)
            tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
            rows = [[*key, *row] for key, row in self._rows.items()]
            tmp.write_text(json.dumps({"v": _SHAPE, "rows": rows, "refused": self._refused}), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:       # never a notice lost over the record: the rows in memory still count while this process lives
            logger.warning("Emporia: the record of handed notices could not be kept", exc_info=True)

    def put(self, chat_id: str, message_id: str, sender: str, frame_type: str, now: float | None = None) -> None:
        """A notice is leaving for the host. One with no id gets no row (two could not be told apart)."""
        if not message_id:
            return
        now = time.time() if now is None else now
        with self._lock:
            self._lapse(now)
            self._rows[chat_id, message_id] = [sender, frame_type, now, False]
            self._trim()
            self._save()

    def refused(self, message_id: str) -> None:
        """The host ran a turn for this notice and it was refused. Kept while there is room, longer than its row: the host
        keeps its own record of a finished id far longer."""
        with self._lock:
            self._refused[message_id] = self._refused.pop(message_id, 0) + 1
            while len(self._refused) > _MAX_ADMITTED:
                del self._refused[next(iter(self._refused))]
            self._save()

    def times_refused(self, message_id: str) -> int:
        with self._lock:
            return self._refused.get(message_id, 0)

    def open_in(self, chat_id: str) -> set[str]:
        """The notices of this chat the host has not said it is done with."""
        with self._lock:
            return {mid for (chat, mid), row in self._rows.items() if chat == chat_id and not row[3]}

    def sender_of(self, chat_id: str, now: float | None = None) -> str:
        """Who wrote the notices of this chat the host has not said it is done with, for a turn it replays after a restart,
        when nothing in memory says. "" for none, or for more than one sender."""
        with self._lock:
            self._lapse(time.time() if now is None else now)
            found = {row[0] for (chat, _mid), row in self._rows.items() if chat == chat_id and not row[3]}
        return found.pop() if len(found) == 1 else ""

    def drop(self, chat_id: str, message_id: str) -> None:
        """The host did not take it."""
        with self._lock:
            if self._rows.pop((chat_id, message_id), None) is not None:
                self._save()

    def started(self, chat_id: str, message_id: str) -> None:
        with self._lock:
            self._working.add((chat_id, message_id))

    def finished(self, chat_id: str, message_id: str) -> None:
        with self._lock:
            self._working.discard((chat_id, message_id))
            row = self._rows.get((chat_id, message_id))
            if row and not row[3]:
                row[3] = True
                self._save()

    def may_run(self, chat_id: str, wakes: Callable[[str, str], bool], now: float | None = None) -> bool:
        """Whether every notice the turn beginning in this chat may stand for still `wakes(kind, sender)`: each message the
        host is working on (which must have a row), and each not yet done with (the host names one id for a merged turn,
        and none for one it replays after a restart). With none being worked on (also a turn the host starts by itself),
        the newest row too. No row: no."""
        now = time.time() if now is None else now
        with self._lock:
            self._lapse(now)
            rows = {mid: row for (chat, mid), row in self._rows.items() if chat == chat_id}
            working = {mid for chat, mid in self._working if chat == chat_id}
        if not rows or not working <= rows.keys():
            return False
        judged = working | {mid for mid, row in rows.items() if not row[3]}
        if not working:
            judged.add(max(rows, key=lambda mid: rows[mid][2]))
        return all(wakes(rows[mid][1], rows[mid][0]) for mid in judged)

def _fresh(at: float, now: float) -> bool:
    return now - _ADMIT_TTL_S < at <= now
