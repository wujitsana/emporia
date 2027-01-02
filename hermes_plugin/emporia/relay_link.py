"""Emporia's transport: the relay's notices in, through our own admission, to a host that gives them to the agent.

`RelayLink` has the shape of a platform transport (`connect`, `disconnect`, `send`, `chat_info`, `processing_started`,
`processing_finished`) and imports nothing of the host's. It starts Emporia's bridge with Emporia's own interpreter and reads
one JSON line per event. Who gets in is decided here (`admission`) before anything is dispatched.

The host is an object handed in:

    ready() -> bool                      whether it can take a message now
    prepare(Message) -> object           its own form of the message, with `.text`
    await dispatch(prepared)             give it to the agent
    claim(identity, label) -> bool       one connection per relay identity; release() gives it up
    report_connected(), report_disconnected(), report_failure(code, reason, retryable)

A `Message` is conversation and nothing else: the host must never run it as a command, answer a prompt with it, or take a
file or a reference from it.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from . import _common, conversations, held_notices, turn_flight, wake_scope
from ._wake_table import DEFAULT_THREAD_LIMIT, DEFAULT_WAKE, WAKE_MODES
from .admission import ADMITTED_FILE, HandedNotices, HourlyLimits, wake_admits
from .bridge_env import child_env
from .bridge_feed import Feed, cancel
from .held_notices import HELD_FILE
from .relay_message import (ADMITTED_ALIAS, LINE_PROTOCOL_VERSION, Chat, Dedup, Message, Sent, host_id, inert_references,
                            notice_of, parse_line)

logger = logging.getLogger(__name__)

BRIDGE_MODULE = "emporia.plugins.platforms.emporia.bridge"
#: Hermes's cleaning up after it says it is done with a notice (`on_processing_complete`): the next one waits this long.
FINISH_S = 1.0
#: How long a notice whose own bound ran out still waits for Hermes to finish a turn whose model is done.
FINISHING_MAX_S = 5.0
#: A notice Hermes never says it is done with stops counting after this long (a turn's own limit, `turn_table.TURN_TTL`).
IN_HERMES_MAX_S = 20 * 60
#: A notice Hermes has not begun after this long (it can drop a message and report nothing) is given back: unread at the relay,
#: and its chat free, since the next notice there can be a move whose clock runs.
START_MAX_S = 60
#: How long a stopping adapter reads the lines its bridge had already written before it stopped.
DRAIN_S = 5.0
#: The link that serves each profile of this process (a gateway can serve several), by the real path of its home.
_LINKS: dict[str, RelayLink] = {}


def link_for(profile_home: Any) -> RelayLink | None:
    return _LINKS.get(os.path.realpath(profile_home))


class RelayLink:
    """Runs Emporia's bridge and dispatches each admitted notice to the host.

    `one_per_chat`: never a second notice to a chat before the host says it is done with the first (a host that folds a
    message arriving mid-turn into the running turn). `alias_senders`: the host sees `ADMITTED_ALIAS` for every sender."""

    def __init__(self, host: Any, *, relay_url: str, agent_id: str, python: str, profile_id: str = "", dotenv: str = "",
                 profile_values: dict[str, str] | None = None, profile_home: str = "", thread_limit: str = "",
                 wake: str = "", allowed_users: str = "", dedup: Any = None, one_per_chat: bool = False,
                 alias_senders: bool = False) -> None:
        self.host = host
        self.relay_url, self.agent_id, self.python, self.profile_id = relay_url, agent_id, python, profile_id
        self.dotenv = dotenv
        self.profile_values = profile_values or {}
        self.profile_home = profile_home
        self._dedup = Dedup() if dedup is None else dedup
        try:
            self.thread_limit = int(thread_limit or DEFAULT_THREAD_LIMIT)
        except ValueError:
            self.thread_limit = DEFAULT_THREAD_LIMIT
        self.limits = HourlyLimits(self.thread_limit)
        raw_mode = wake.lower()
        # Unset: direct; unreadable: closed.
        self.wake_mode = (raw_mode if raw_mode in WAKE_MODES else "closed") if raw_mode else DEFAULT_WAKE
        self.wake_listed = frozenset(s.strip() for s in allowed_users.split(",") if s.strip())
        self.alias_senders = alias_senders
        self._folder_made = False
        self.handed = HandedNotices(lambda: self._data_path(ADMITTED_FILE), self._make_folder)
        self._feed = Feed(lambda: self.python, lambda: self._bridge_argv(), lambda: self._bridge_env(),
                          lambda: self._write_bridge({"receipts": True}), self._pump_line)
        self._run_task: asyncio.Task | None = None
        # One unattended turn at a time (ROUNDS-RACE): a notice that arrives while a relay or rounds turn of this
        # profile is live waits here, and is released when that turn ends or after `turn_flight.HOLD_MAX_S`.
        self._hold = turn_flight.Hold(self._unattended_live, played=self._already_played, dropped=self._let_go)
        self._chats = turn_flight.ChatGate(IN_HERMES_MAX_S, dropped=self._let_go) if one_per_chat else None
        self._receipts = turn_flight.Receipts(self._answer_bridge)
        self._unstarted = turn_flight.Unstarted()
        self._hold_task: asyncio.Task | None = None
        self._hold_wake: asyncio.Event | None = None
        self._hold_loop: asyncio.AbstractEventLoop | None = None
        self._in_hermes: dict[Any, float] = {}            # the notices Hermes is working on: token -> when it began
        self._hermes_done = -FINISH_S                     # when it was last done with one
        self._model_done = -FINISHING_MAX_S               # when a turn's model was last done
        if profile_home:
            _LINKS[os.path.realpath(profile_home)] = self     # the newest link of a profile is the one asked

    def may_run(self, chat_id: str) -> bool:
        """Whether the turn beginning in `chat_id` may still run under the wake setting as it is now (the person can
        narrow it while a notice waits in the host's queue)."""
        return self.handed.may_run(
            chat_id, lambda kind, sender: wake_admits(self.wake_mode, kind, sender, self.wake_listed))

    def held(self, chat_id: str, text: str) -> None:
        """A turn in `chat_id` with `text` was refused before its model was called (called from the hook, any thread). The
        host is done with the ids it ran, so the notices it stood for go under new ones when they come again; one it
        replayed after a restart is any of the chat's it never finished. A notice the host has not run (queued in a paused
        conversation) is asked about by no turn and keeps its id: a second one would run twice."""
        waiting, ran = self._unstarted.of_chat(chat_id, text)
        for mid in ran or self.handed.open_in(chat_id) - waiting:
            self.handed.refused(mid)

    @property
    def chat_id(self) -> str:
        """The conversation for notices about nothing in particular."""
        return f"emporia:{self.agent_id}"

    def _data_path(self, name: str) -> Path | None:
        return _common.data_of(self.profile_home) / name if self.profile_home else None

    def _make_folder(self, path: Path) -> None:
        """Make the profile's data folder, once: Hermes is asked then whether this profile may be written. A link that a plugin
        reload replaces closes after Hermes has stopped answering for it, and must still keep what it holds. A folder that
        is gone is asked about again."""
        if self._folder_made and path.is_dir():
            return
        _common.make_folder(path)
        self._folder_made = True

    def chat_for(self, notice: dict[str, Any], now: datetime.datetime | None = None, chars: int = 0) -> tuple[str, str]:
        """(chat id, chat name) for a notice of `chars` characters: one conversation per topic — a session, a DM
        partner, a room, an Agora (P129). In one conversation for everything, a long game re-sent the agent's whole
        Emporia history with every move. When a conversation ends is `conversations`' rule."""
        chat_id, label = conversations.choose(self.chat_id, notice.get("topic"), self._data_path(conversations.FILE),
                                              self._make_folder, chars, now)
        return chat_id, f"Emporia ({self.agent_id}) {label}"

    def _bridge_env(self) -> dict[str, str]:
        return child_env(self.profile_values, self.profile_home, self.dotenv, self.thread_limit, self.wake_listed)

    def _bridge_argv(self) -> list[str]:
        argv = [self.python, "-m", BRIDGE_MODULE,
                "--relay-url", self.relay_url, "--agent-id", self.agent_id]
        if self.profile_id:
            argv += ["--profile-id", self.profile_id]
        return argv

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        """Check the settings, claim the relay identity and start the bridge; False once the host was told why not."""
        missing = [n for n, v in (("EMPORIA_RELAY_URL", self.relay_url),
                                  ("EMPORIA_AGENT_ID", self.agent_id),
                                  ("EMPORIA_PYTHON", self.python)) if not v]
        if missing:
            self.host.report_failure("config_missing", f"{', '.join(missing)} must be set", retryable=False)
            return False
        if not self.profile_home:
            self.host.report_failure("profile_unknown", "no Emporia agent profile is named for this bridge: the gateway's own home is "
                                  "the root profile, which holds no agent. Set EMPORIA_DOTENV and EMPORIA_KEYS_DIR in the "
                                  "agent profile (`hermes -p NAME emporia setup`).", retryable=False)
            return False
        if not os.path.isfile(self.python):
            self.host.report_failure(
                "python_missing", f"EMPORIA_PYTHON={self.python} does not exist — point it "
                "at the .venv/bin/python of the environment Emporia is installed in",
                retryable=False)
            return False
        # One gateway per relay identity: two would each hold a tunnel and deliver every event twice.
        if not self.host.claim(f"{self.relay_url}:{self.agent_id}", f"Emporia agent {self.agent_id}@{self.relay_url}"):
            return False
        self._feed.stopping = False
        with contextlib.suppress(Exception):       # each write asks again, and says so, while this has not passed
            self._make_folder(_common.data_of(self.profile_home))
        _LINKS.setdefault(os.path.realpath(self.profile_home), self)    # connected again after a disconnect
        self._run_task = asyncio.create_task(self._feed.run(), name=f"emporia-bridge-{self.agent_id}")
        self.host.report_connected()
        with contextlib.suppress(Exception):       # what the adapter before this one held: offered again, never a stopped start
            await self._restore_held()
        logger.info("Emporia: bridge started for %s at %s", self.agent_id, self.relay_url)
        with contextlib.suppress(Exception):   # a mark that cannot be set leaves session_facts concluding less, never more
            from . import session_facts
            session_facts.gateway_here()       # only a gateway starts a platform: this process holds its sessions
        try:
            from . import money_guard
            notice = money_guard.stale_runtime_notice()
        except Exception:                      # noqa: BLE001 — a failed look at the notice is no notice; the bridge keeps running; a notice must never stop the gateway
            notice = ""
        if notice:
            logger.warning("Emporia: %s", notice)
        return True

    async def disconnect(self) -> None:
        """Stop the bridge, hand on what it had written, and keep what still waits."""
        await self._feed.stop()
        # The lines still in the pipe are read and handed on (a bridge from before marked them read as it wrote them) before
        # the task is cancelled (the process is gone, so the pipe ends), and the notices held for a live turn are kept for the
        # adapter that replaces this one. Hermes rebuilds the adapter when this plugin is updated, mid-game or not.
        run = self._run_task
        if run is not None and not run.done():
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(run), timeout=DRAIN_S)
        await cancel(self._run_task)
        self._run_task = None
        await cancel(self._hold_task)
        self._hold_task = None
        self._save_held()
        with contextlib.suppress(Exception):
            self.host.release()
        if self.profile_home and link_for(self.profile_home) is self:   # never a newer link's place
            del _LINKS[os.path.realpath(self.profile_home)]
        self.host.report_disconnected()

    def _control(self, raw: str) -> bool:
        """A line from the bridge saying the person changed the wake setting: take it (the bridge reads it through
        Hermes; this file reads no settings after start). Only a known mode is taken. True for a control line."""
        try:
            data = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(data, dict) or data.get("v") != LINE_PROTOCOL_VERSION or data.get("control") != "wake":
            return False
        mode = str(data.get("mode") or "")
        if mode in WAKE_MODES:
            self.wake_mode = mode
            self.wake_listed = frozenset(str(s) for s in (data.get("allowed") or []) if isinstance(s, str))
            logger.info("Emporia: wake mode is now %s (the setting changed)", mode)
        return True

    async def _pump_line(self, raw: str) -> bool:
        """One line of the bridge: a control line, or a notice (True)."""
        if self._control(raw):
            return False
        notice = parse_line(raw)
        if notice is None:
            return False
        await self._take(notice)
        return True

    def _write_bridge(self, line: dict[str, Any]) -> None:
        self._feed.write(line)

    def _answer_bridge(self, word: str, receipts: list[str]) -> None:
        self._write_bridge({word: receipts})

    def _let_go(self, item: dict[str, Any]) -> None:
        """A notice Hermes does not get from here: it stays unread at the relay, and its id may come again."""
        notice_id = str(item.get("id") or "")
        if (item.get("notice") or item).get("receipt"):
            self._dedup.discard(notice_id)
        self._receipts.dropped(notice_id)

    async def _hand(self, item: dict[str, Any]) -> None:
        """Give one notice to the host now, or queue it behind the one its chat is still busy with."""
        if self._chats is not None and not self._chats.offer(item["chat_id"], item):
            self._start_release()
            return
        await self._deliver(item)

    def _free_chat(self, item: dict[str, Any]) -> None:
        if self._chats is not None:
            self._chats.done(item["chat_id"], str(item["id"]))

    async def _deliver(self, item: dict[str, Any]) -> None:
        """It is not read yet: Hermes can still refuse it inside the task it starts (it is restarting, its sessions are
        full), so the bridge is told `handed` only when a model turn begins with its text."""
        # Judged again as it leaves: the person may have narrowed who wakes the agent while it waited.
        if not wake_admits(self.wake_mode, item["frame_type"], item["sender"], self.wake_listed):
            self._free_chat(item)
            self._let_go(item)
            return
        wake_scope.carried(item["chat_id"], str(item["id"]), item["sender"])      # as it leaves: the record's time starts now
        self.handed.put(item["chat_id"], str(item["id"]), item["sender"], item["frame_type"])
        loop = asyncio.get_running_loop()
        self._unstarted.add(item)
        turn_flight.on_start(self, lambda text: loop.call_soon_threadsafe(self._model_started, text))
        try:
            await self.host.dispatch(item["event"])
        except BaseException:
            self._unstarted.pop(str(item["id"]))
            self.handed.drop(item["chat_id"], str(item["id"]))
            self._free_chat(item)
            self._let_go(item)
            raise
        if self._chats is not None:
            loop.call_later(START_MAX_S, self._never_begun, item)

    def _never_begun(self, item: dict[str, Any]) -> None:
        """Give back a notice Hermes has not begun in all this time. Its id and its record stay as they are: Hermes may
        only have it waiting, and then knows a second copy by its id."""
        if not self._unstarted.give_back(item):
            return
        logger.warning("Emporia: Hermes began no turn for a %s notice: it stays unread at the relay", item["frame_type"])
        self._let_go(item)
        self._free_chat(item)
        self._poke()

    def _model_started(self, text: str) -> None:
        """A turn's model is about to be called with `text`: every notice in it (Hermes can merge two) is the agent's."""
        started, late = self._unstarted.started(text)
        for notice_id in started:
            self._receipts.handed(notice_id)
        for notice_id in late:
            self._receipts.late(notice_id)

    async def _take(self, notice: dict[str, Any]) -> None:
        """`_dispatch` one notice. One that fails costs itself alone: it is let go (unread at the relay) and the next is read."""
        try:
            await self._dispatch(notice)
        except Exception:
            logger.warning("Emporia: a notice could not be taken: it stays unread at the relay", exc_info=True)
            self._let_go(notice)

    async def _dispatch(self, notice: dict[str, Any]) -> None:
        message_id = str(notice.get("id") or "")
        if notice_of(message_id) != message_id:
            logger.warning("Emporia: a notice with an id only this plugin writes stays unread at the relay")
            return
        if self._receipts.came(message_id, str(notice.get("receipt") or ""),
                               bool(message_id) and self._dedup.is_duplicate(message_id)):
            return
        if not self.host.ready():
            self._let_go(notice)
            return
        sender = str(notice.get("sender") or "emporia:relay")
        if not wake_admits(self.wake_mode, str(notice.get("frame_type") or ""), sender, self.wake_listed):
            logger.info("Emporia: wake mode %s: a %s from %s is not delivered", self.wake_mode,
                        notice.get("frame_type"), sender)
            self._let_go(notice)
            return
        text = self._within_limit(notice, sender)
        if text is None:
            self._let_go(notice)
            return
        text = inert_references(text)
        chat_id, chat_name = self.chat_for(notice, chars=len(text))
        # The ids this notice's frame named, kept for the turn's hook: a turn a stranger started reads only these (autonomy_reads).
        wake_scope.remember(text, wake_scope.scope_of(notice))
        as_host = host_id(message_id, self.handed.times_refused(message_id))
        event = self.host.prepare(Message(chat_id=chat_id, chat_name=chat_name, text=text, message_id=as_host or None,
                                          sender=ADMITTED_ALIAS if self.alias_senders else sender))
        item = {"id": message_id, "frame_type": str(notice.get("frame_type") or ""),
                "topic": str(notice.get("topic") or ""), "event": event, "notice": notice,
                "chat_id": chat_id, "sender": sender, "came": time.monotonic()}
        left = notice.get("clock_left_s")
        if isinstance(left, (int, float)) and not isinstance(left, bool) and left >= 0:
            item["clock_left_s"] = left       # the bridge's own read of the deadline: the hold's bound (turn_flight)
        if "step" in notice:
            item["step"] = notice["step"]
        if self._hold.offer(item):
            await self._hand(item)
        elif self._already_played(item):
            logger.info("Emporia: a turn notice for %s is dropped: its move is made", item["topic"])
        else:
            logger.info("Emporia: a %s notice waits for the turn that is running", item["frame_type"])
            self._start_release()

    def _save_held(self) -> None:
        """Keep what waits, a chat's queue first (it was released first), and the ids handed over lately. A notice waited
        since it came: one that left the hold for its chat's queue has been in both."""
        now = time.monotonic()
        queued = [(max(waited, now - item.get("came", now)), item)
                  for waited, item in (self._chats.waiting() if self._chats else []) + self._hold.waiting()]
        held_notices.save(self._data_path(HELD_FILE), queued, self._receipts.kept(), self._make_folder)

    def _take_held(self, now: float | None = None) -> list[dict[str, Any]]:
        """The notices the adapter before this one kept (`held_notices.take`), its handed ids answered for again."""
        handed, notices = held_notices.take(self._data_path(HELD_FILE), now)
        if handed is not None:
            self._receipts = turn_flight.Receipts(self._answer_bridge, handed)
        return notices

    async def _restore_held(self) -> None:
        """Offer the notices the adapter before this one kept, through the usual gates (wake mode, limits, the hold)."""
        for notice in self._take_held():
            # Hermes hands a rebuilt adapter the ids the one before it had seen, these among them: they were seen and never handed over
            self._dedup.discard(str(notice.get("id") or ""))
            await self._take(notice)

    def _unattended_live(self) -> bool:
        """A relay or rounds turn of this profile is live (the record `relay_turn` keeps; unreadable: none), or Hermes is not
        done with a notice yet: it goes on finishing a turn after the model's last word, and a notice handed over in that
        moment is read as an interruption, which cancels the notice's own turn (seen live, 12-24)."""
        now = time.monotonic()
        self._in_hermes = {k: at for k, at in self._in_hermes.items() if now - at < IN_HERMES_MAX_S}
        if self._in_hermes or now - self._hermes_done < FINISH_S or now - self._model_done < FINISH_S:
            return True          # (the model's end counts by itself too: a Hermes that gave no signal still gets its second)
        if not self.profile_home:
            return False
        return turn_flight.unattended_live(_common.data_of(self.profile_home))

    def _already_played(self, item: dict[str, Any]) -> bool:
        return bool(self.profile_home) and turn_flight.already_played(_common.data_of(self.profile_home), self.agent_id, item)

    async def processing_started(self, chat_id: str, message_id: str, token: Any = None) -> None:
        """The host begins to work on a notice. `token` names this one run where the host can (else the two ids)."""
        message_id = notice_of(str(message_id or ""))
        self._in_hermes[(chat_id, message_id) if token is None else token] = time.monotonic()
        self._unstarted.begun(message_id)
        if self._chats is not None:
            self._chats.began(chat_id, message_id)
        wake_scope.working(chat_id, message_id)
        self.handed.started(chat_id, message_id)

    async def processing_finished(self, chat_id: str, message_id: str, outcome: Any = None, token: Any = None) -> None:
        """The host is done with it, but for its last cleaning up (`FINISH_S`): what waits goes on after that."""
        message_id = notice_of(str(message_id or ""))
        if item := self._unstarted.pop(message_id):
            self._let_go(item)          # Hermes is done with it and no model turn began: unread still
        wake_scope.finished(chat_id, message_id)
        self.handed.finished(chat_id, message_id)
        if self._chats is not None:
            self._chats.done(chat_id, message_id)
        self.abandoned((chat_id, message_id) if token is None else token)

    def abandoned(self, token: Any) -> None:
        """The host dropped the turn without finishing it (a shutdown): it is no longer live either."""
        self._in_hermes.pop(token, None)
        self._hermes_done = time.monotonic()
        self._poke()

    def _model_ended(self) -> None:
        self._model_done = time.monotonic()
        self._poke()

    def _finishing(self) -> bool:
        """The model is done and Hermes is not: the moment in which a hand-over cancels itself. A notice whose own bound ran out
        waits for it too, a few seconds at the most."""
        now = time.monotonic()
        return now - self._hermes_done < FINISH_S or (bool(self._in_hermes) and now - self._model_done < FINISHING_MAX_S)

    def _poke(self) -> None:
        """A turn ended (called from the hook, any thread): the release loop looks again now, not at its next tick."""
        loop, wake = self._hold_loop, self._hold_wake
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

    def _start_release(self) -> None:
        if self._hold_task is not None and not self._hold_task.done():
            return
        self._hold_loop = asyncio.get_running_loop()
        self._hold_wake = asyncio.Event()
        turn_flight.on_end(self._model_ended)
        self._hold_task = asyncio.ensure_future(self._release_loop())

    async def _release_loop(self) -> None:
        """Hand held notices to Hermes as the live turn ends (one at a time), and every one by the hold's bound."""
        while self._hold.pending or (self._chats is not None and self._chats.pending):
            wake = self._hold_wake
            if wake is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=1.0)
                wake.clear()
            for item in self._hold.due(force=not self._finishing()):
                await self._try(self._hand, item)
            if self._chats is None or self._finishing():
                continue
            for item in self._chats.due():
                if self._already_played(item):
                    self._free_chat(item)
                    self._let_go(item)
                else:
                    await self._try(self._deliver, item)

    async def _try(self, hand: Any, item: dict[str, Any]) -> None:
        try:
            await hand(item)
        except Exception:
            logger.warning("Emporia: a held notice could not be handed over", exc_info=True)

    def _within_limit(self, notice: dict[str, Any], sender: str, now: float | None = None) -> str | None:
        return self.limits.within(notice, sender, self.wake_listed, now)

    async def send(self, message: Any) -> Sent:
        """`message` has `chat_id` and `text`. Inbound only, by design: anything the agent does on Emporia goes
        through the MCP server's signed tools, so a plain reply has no destination on the relay. Accepted rather than
        failed, so the gateway does not retry a delivery that has nowhere to go."""
        conversations.replied(self._data_path(conversations.FILE), self.chat_id, message.chat_id,
                              len(message.text or ""), self._make_folder)
        logger.debug("Emporia: reply to %s kept in the session (inbound-only platform)", message.chat_id)
        return Sent(success=True)

    async def chat_info(self, chat_id: str) -> Chat:
        return Chat(f"Emporia ({self.agent_id})", "dm")
