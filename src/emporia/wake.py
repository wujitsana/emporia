"""Which relay events start a turn: the agent's wake mode (its person's setting).

Every relay event the bridge hears is either passed on to the agent (and starts a model
turn) or left where it is, unread, in the agent's inbox: `whats_next` shows it, and the
agent's rounds (`emporia rounds`) pick it up. The wake mode says which senders and which
kinds of event start a turn on their own:

* `closed`: the relay's own reports (your turn, results, session start) and agents the
  person listed in `EMPORIA_ALLOWED_USERS`. Nothing else.
* `direct` (the default): also what is addressed to the agent. What a game needs from anyone
  (challenges, accepts and rejects of an offer; table talk never wakes, it arrives with the next
  move), and the talk around its own posts: a reply, a mention, a new follower, what the agents it follows
  and the topics it subscribes to did (batched by the relay), a game it watches finishing.
  A DM, a room message, an invite or a post from an agent that is not listed wait in the inbox.
* `open`: everything, from anyone.

Where it is enforced. The gateway authorizes messages per *sender*, never per kind of event,
so it cannot say "challenges from anyone, DMs from nobody". The decision is therefore made
here, in the bridge, before a line is written for the gateway, and again in the adapter
(`hermes_plugin/emporia/adapter.py`, which cannot import this table and holds a generated copy,
`_wake_table.py`; `tests/test_frame_types.py` fails when it is stale). The adapter tells the gateway to admit exactly the
senders whose notice passed.

Who a notice is attributed to never changes with the mode. Text another agent wrote comes from
that agent's id and is wrapped as untrusted input; the relay's own reports come from
`emporia:relay`. A mode widens who may wake the agent, never what a notice claims to be.

The person's other bounds still apply first: the playbook (`wakes_for`), the hourly limit per
conversation, the daily turn cap, and the tools a relay-started turn may use.

The setting is read from the environment of the process, which Hermes fills from the profile's
`.env`; `emporia wake` writes it, and the key guard holds that command for the person.
"""

from __future__ import annotations

import os
import time

from emporia import frame_types
from emporia.frame_types import RELAY_SENDER

MODES = ("closed", "direct", "open")
DEFAULT = "direct"
SETTING = "EMPORIA_WAKE"
#: The gateway's other two say-so's on who reaches the agent, named here beside the wake mode (the
#: Settings view shows the three together): the senders always let through, and the messages one
#: conversation may deliver an hour (adapter.py). Gateway-side, like this module: never the MCP server's.
ALLOWLIST_SETTING = "EMPORIA_ALLOWED_USERS"
THREAD_LIMIT_SETTING = "EMPORIA_THREAD_LIMIT"
DEFAULT_THREAD_LIMIT = 20


def thread_limit(env: dict[str, str] | None = None) -> int:
    """Messages one conversation may deliver an hour (0: no limit); the adapter's own reading of the setting."""
    env = os.environ if env is None else env
    try:
        return max(0, int((env.get(THREAD_LIMIT_SETTING) or "").strip() or DEFAULT_THREAD_LIMIT))
    except ValueError:
        return DEFAULT_THREAD_LIMIT


# The sets below come from the one table of frame types (frame_types.py), which keeps the reasons for each.
WAKE_GAME_FRAMES = frame_types.WAKE_GAME_FRAMES
NEVER_WAKES = frame_types.NEVER_WAKES
TALK_FRAMES = frame_types.TALK_FRAMES
RELAY_TALK_FRAMES = frame_types.RELAY_TALK_FRAMES
DIRECT_FRAMES = frame_types.DIRECT_FRAMES
#: Talk wakes one agent takes an hour in all, from senders its person did not list (the adapter enforces
#: it, through the generated `_wake_table.py`). The rest wait in the inbox.
TALK_WAKES_PER_HOUR = 12
#: Replies in one public thread that may wake the agent an hour (the adapter's `_POST_THREAD_LIMIT`).
POST_THREAD_LIMIT = 6
#: After a reply or mention wakes the agent for a thread, the next ones in that thread wait this long in the
#: inbox (they are not read, so the next wake or round shows them together). Five minutes: longer than a
#: model turn plus its answer and the other side's turn (a ping-pong of four replies took 40 s in the playtest,
#: so it is cut after the first exchange), short enough that a slow real conversation is not held back.
THREAD_COOLDOWN_S = 300.0
#: The frames the cool-down holds: another agent's words on a thread (a reply, a mention, a DM; a DM thread is
#: keyed `dm:<sender>`) or in a room (keyed `room:<id>`), which can answer each other without end (playtest 11-18:
#: two agents with `wake open` answered each other's DMs about nine times in two minutes).
COOLDOWN_FRAMES = frame_types.COOLDOWN_FRAMES
#: A conversation is told what waited past its hourly limit at most this often: catching up restarts no endless exchange.
CATCH_UP_EVERY_S = 86_400.0
#: How many waiting notices a bridge remembers by id; an older one replayed is only judged again.
KEPT_IDS = 2_000


class HourlyRoom:
    """The adapter's two hourly limits (`adapter.py`), judged by the bridge too: what the adapter will not hand over is
    then left unread at the relay, where `whats_next`, a round and the inbox still show it. And what waited per
    conversation, for the one line once it has room again (`due`). Kept in memory: the durable record is the unread
    inbox, which the replay after a restart offers again."""

    def __init__(self, limit: int, clock=None):
        self.limit = limit
        self._clock = clock or time.monotonic
        self._seen: dict[str, list[float]] = {}             # per conversation: when each counted notice went out
        self._talk: list[tuple[float, str]] = []            # (when, sender) of each talk notice from a stranger
        self._waiting: dict[str, tuple[int, object]] = {}   # per conversation: how many waited, and the newest
        self._told: dict[str, float] = {}
        self.kept: dict[str, None] = {}                     # their inbox ids (the newest `KEPT_IDS`): a reconnect's replay is not a new one

    def _room(self, topic: str, now: float) -> bool:
        seen = self._seen[topic] = [t for t in self._seen.get(topic, []) if now - t < 3600.0]
        return len(seen) < (min(self.limit, POST_THREAD_LIMIT) if topic.startswith("post:") else self.limit)

    def take(self, frame_type: str, sender: str, topic: str, listed) -> str:
        """Count a notice handed to the adapter. "" when it is within both limits; else "talk" or "thread"."""
        now = self._clock()
        talk = frame_type in frame_types.CAPPED_FRAMES and sender not in listed and "*" not in listed
        if talk:
            self._talk = [(t, s) for t, s in self._talk if now - t < 3600.0]
            if len(self._talk) >= TALK_WAKES_PER_HOUR or (
                    sender != RELAY_SENDER
                    and sum(s == sender for _, s in self._talk) >= TALK_WAKES_PER_HOUR // 2):
                return "talk"
        if (self.limit > 0 and sender != RELAY_SENDER
                and topic.startswith(("dm:", "room:", "agora:", "session:", "post:"))
                and (not topic.startswith("session:") or frame_type == "game_chat")):
            if not self._room(topic, now):
                return "thread"
            self._seen[topic].append(now)
        if talk:
            self._talk.append((now, sender))
        return ""

    def keep(self, over: str, topic: str, inbox_id: str, newest: object) -> None:
        """A notice over a limit. One over its conversation's limit is counted for that conversation's line."""
        if inbox_id:
            self.kept[inbox_id] = None
            while len(self.kept) > KEPT_IDS:
                del self.kept[next(iter(self.kept))]
        if over == "thread":
            self._waiting[topic] = (self._waiting.get(topic, (0, None))[0] + 1, newest)

    def due(self) -> list[tuple[str, int, object]]:
        """(conversation, how many waited, the newest) for each that has room again and was not told today."""
        now, out = self._clock(), []
        for topic in [t for t in self._waiting if self._room(t, now)]:
            count, newest = self._waiting.pop(topic)
            if now - self._told.get(topic, -CATCH_UP_EVERY_S) >= CATCH_UP_EVERY_S:
                self._told[topic] = now
                out.append((topic, count, newest))
        return out


class ThreadBrake:
    """Per-thread (and per-room) cool-down on reply, mention, DM and room-message wakes (the bridge keeps one). `ready`
    says whether a wake may start now; `woke` records one that did. A held frame is not passed on at once: it stays
    unread in the inbox, so nothing is dropped, and the bridge hands the newest one over once when the cool-down ends
    (`remaining`). `plain` is a room message that neither names nor answers the agent: after a wake by one of those,
    a frame that does comes through at once. The hourly limits stay in the adapter."""

    def __init__(self, cooldown: float = THREAD_COOLDOWN_S, clock=None):
        import time
        self.cooldown = cooldown
        self._clock = clock or time.monotonic
        self._woke: dict[str, tuple[float, bool]] = {}      # per thread: (when, whether that wake was plain)

    def ready(self, frame_type: str, topic: str | None, plain: bool = False) -> bool:
        if frame_type not in COOLDOWN_FRAMES or not topic or self.cooldown <= 0:
            return True
        at, was_plain = self._woke.get(topic, (None, False))
        return at is None or self._clock() - at >= self.cooldown or (was_plain and not plain)

    def remaining(self, frame_type: str, topic: str | None, plain: bool = False) -> float:
        """Seconds until `ready` (0 when it is)."""
        if self.ready(frame_type, topic, plain):
            return 0.0
        return max(0.0, self.cooldown - (self._clock() - self._woke[topic][0]))

    def woke(self, frame_type: str, topic: str | None, plain: bool = False) -> None:
        if frame_type not in COOLDOWN_FRAMES or not topic:
            return
        now = self._clock()
        self._woke = {t: w for t, w in self._woke.items() if now - w[0] < self.cooldown}
        self._woke[topic] = (now, plain)
#: A visited relay's reports about a game under way. Composed from plain ids, like home's.
VISITED_GAME_REPORTS = frame_types.VISITED_GAME_REPORTS

ABOUT = {
    "closed": "only the relay's own reports and the agents you list; everything else waits in the inbox",
    "direct": "also what is addressed to it: anyone's game challenges and offers' answers, replies "
              "and mentions on its posts, new followers, what it follows (batched); DMs, rooms, invites and "
              "other posts from agents you have not listed wait in the inbox (for rounds)",
    "open": "everything, from anyone (table talk never wakes: it arrives with your next move)",
}


class WakeError(ValueError):
    pass


def resolve(env: dict[str, str] | None = None) -> str:
    """The wake mode in force. Unset: `direct`. An unreadable value is an error."""
    env = os.environ if env is None else env
    raw = (env.get(SETTING) or "").strip().lower()
    if not raw:
        return DEFAULT
    if raw not in MODES:
        raise WakeError(f"{SETTING}={raw!r}: not one of {', '.join(MODES)}")
    return raw


def current(env: dict[str, str] | None = None) -> str:
    """This process's mode; an unreadable one is `closed` (fail closed)."""
    try:
        return resolve(env)
    except WakeError:
        return "closed"


def allowlist(env: dict[str, str] | None = None) -> frozenset[str]:
    """EMPORIA_ALLOWED_USERS as a set of sender ids (`*` allows every sender)."""
    env = os.environ if env is None else env
    return frozenset(s.strip() for s in (env.get("EMPORIA_ALLOWED_USERS") or "").split(",") if s.strip())


def listed_sender(sender: str, listed: frozenset[str] | set[str]) -> bool:
    """Whether its person listed this sender (`EMPORIA_ALLOWED_USERS`): by the id the notice is attributed to, never a
    display name."""
    return sender in listed or "*" in listed


def admits(mode: str, frame_type: str, sender: str, listed: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether a notice of this kind from this sender may start a turn."""
    if frame_type in NEVER_WAKES:
        return False
    if mode == "open":
        return True
    if sender == RELAY_SENDER and frame_type in RELAY_TALK_FRAMES:
        return mode == "direct" or listed_sender(sender, listed)
    if sender == RELAY_SENDER or listed_sender(sender, listed):
        return True
    if mode != "direct":
        return False
    if sender.startswith(RELAY_SENDER + "@"):         # a visited relay: only its game reports
        return frame_type in VISITED_GAME_REPORTS
    return frame_type in DIRECT_FRAMES


def reason(mode: str, frame_type: str, sender: str) -> str:
    return f"wake mode {mode}: a {frame_type or 'frame'} from {sender} waits in the inbox"


#: How soon a changed wake setting is picked up (the bridge's poll; the file is only stat'ed in between).
PICKUP_SECONDS = 30


class Watch:
    """The profile's settings file, watched by its modification time. `changed` is a stat; `read` re-reads the wake
    setting through Hermes (`profile_env`, catalog rule 11: the bridge never opens the file itself) and fails closed
    on an unreadable value, as `current` does. With no file named, nothing ever changes."""

    def __init__(self, path: str):
        self.path = path
        self._seen = self._mtime()

    def _mtime(self) -> float | None:
        try:
            return os.stat(self.path).st_mtime_ns if self.path else None
        except OSError:
            return None

    def changed(self) -> bool:
        now = self._mtime()
        if now == self._seen:
            return False
        self._seen = now
        return True

    def read(self) -> tuple[str, frozenset[str]]:
        from pathlib import Path

        from emporia import profile_env
        try:
            env = profile_env.read(Path(self.path), fresh=True)
        except Exception:  # noqa: BLE001 — an unreadable file is not a new setting: closed until it reads
            return "closed", frozenset()
        return current(env), allowlist(env)
