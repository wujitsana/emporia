"""One unattended turn at a time: is a relay-started or rounds turn of this profile live, and the queue that waits for it.

The answer comes from the record that already exists, the `turns` entries of `plugin-data/emporia/autonomy.json`
(`relay_turn` writes one at a turn's start, stamps it again while the turn calls tools, removes it at the end). No new
state and no lock: a turn that dies holding nothing stops nothing, and every wait here has a bound. Stdlib only; it
imports nothing from Emporia, so the hook, the adapter and a test load it the same way.

`LIVE_S` is a liveness bound, not a safety bound: an entry not stamped for this long is read as ended (a model that
thinks longer than that with no tool call looks ended; the overlap that follows is what a profile had before this file).
"""

from __future__ import annotations

import json
import sys
import time
from collections import OrderedDict
from pathlib import Path
from collections.abc import Callable

STATE_FILE = "autonomy.json"
#: The origins the record keeps for an unattended turn (a person's and a stranger's guest turn hold nothing and are never held).
UNATTENDED = ("relay", "rounds")
#: A live entry is one stamped within this many seconds: two `RESTAMP_S` of `relay_turn` (a test keeps the two equal),
#: never its 20-minute TURN_TTL, so one entry that never ended costs one bounded delay.
LIVE_S = 120
#: How long a held notice waits behind a live turn before it is delivered anyway (agents need time to respond: the
#: model keeps its full turn on every default clock; a test holds this under a third of `DEFAULT_MOVE_S`). The shortest
#: clock a table may set is 30 s (`MOVE_BOUNDS`), which no hold fits inside: such a table's notice carries its own wait.
HOLD_MAX_S = 180
#: How many notices the hold keeps; the relay's inbox keeps anything it drops, unread (`Receipts`).
QUEUE_MAX = 32
#: After a notice is released its turn has this long to show in the record before the next one is let through.
START_GRACE_S = 20
#: How long the rounds gate waits for a live relay turn, in steps. To confirm against the time Hermes gives a pre-run script
#: (open question 3 of the live observation): 60 s is the conservative figure.
GATE_WAIT_S = 60
GATE_STEP_S = 5
#: Frames that carry a move clock or a window: they go first, and a held one never costs its game the clock: it waits at
#: most a third of the time left on it. The bridge reads that from the frame's `due_at` (2.1.3 relays) and says it as
#: `clock_left_s` (seconds left when it arrived); a relay that sends none (2.1.2) gets the shortest clock a table may set:
#: `MOVE_BOUNDS[0]` = 30 s, a third of it 10 s.
CLOCK_FRAMES = ("your_turn", "lore_due")
SHORTEST_CLOCK_S = 30
CLOCK_HOLD_S = SHORTEST_CLOCK_S / 3
#: The end of a game: a turn notice held for the same table is answered by it.
END_FRAMES = ("session_completed", "session_abandoned")
#: The tools that make a move; each answers with the game's step after it.
MOVE_TOOLS = ("submit_action", "commit_move", "reveal_move")
MOVES_KEPT = 256


def _read(data_dir: Path) -> dict | None:
    try:
        data = json.loads((Path(data_dir) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    turns = data.get("turns") if isinstance(data, dict) else None
    return turns if isinstance(turns, dict) else None


def live_turns(data_dir: Path, now: float | None = None, origins: tuple[str, ...] = UNATTENDED,
               exclude: str = "") -> list[tuple[str, dict]]:
    """The live unattended turns of origin `origins`, but `exclude` (the asking turn's own session). An unreadable
    record has none."""
    now = time.time() if now is None else now
    out = []
    for sid, entry in (_read(data_dir) or {}).items():
        if sid == exclude or not isinstance(entry, dict) or entry.get("origin") not in origins:
            continue
        try:
            age = now - float(entry.get("at"))
        except (TypeError, ValueError):
            continue
        if age < LIVE_S:
            out.append((sid, entry))
    return out


#: The rounds gate's own state file (its twin `rounds_gate.py.txt` writes the same one): `last_run`, and how many rounds in a
#: row were put off because a relay turn was live.
GATE_STATE_FILE = "rounds_gate.json"
#: A round is put off at most this many firings in a row. The next one runs beside the live turn (the overlap rule of
#: `autonomy.current` covers it), so a stranger or a relay that keeps a turn live around every firing cannot starve the
#: agent's rounds for good. A test keeps the gate's twin equal.
MAX_DEFERRALS = 2


def _gate_state(data_dir: Path) -> dict:
    try:
        data = json.loads((Path(data_dir) / GATE_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_gate_state(data_dir: Path, state: dict) -> None:
    try:
        path = Path(data_dir) / GATE_STATE_FILE      # the folder is the profile's own, made by its turns: never made here
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except (OSError, TypeError):
        pass       # a count that cannot be kept only means the next firing counts from where it can


def deferrals(data_dir: Path) -> int:
    """How many rounds in a row were put off for a live relay turn (0 when unreadable)."""
    n = _gate_state(data_dir).get("deferred")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def count_deferral(data_dir: Path) -> int:
    """One more round put off; every other key of the file (the gate's `last_run`) stays as it is."""
    state = _gate_state(data_dir)
    state["deferred"] = deferrals(data_dir) + 1
    _save_gate_state(data_dir, state)
    return state["deferred"]


def clear_deferrals(data_dir: Path) -> None:
    """A round started: the run of deferrals ends."""
    state = _gate_state(data_dir)
    if state.pop("deferred", None) is not None:
        _save_gate_state(data_dir, state)


def may_defer(data_dir: Path) -> bool:
    """Whether a round may still be put off for a live relay turn (the count is under `MAX_DEFERRALS`)."""
    return deferrals(data_dir) < MAX_DEFERRALS


def relay_live(data_dir: Path, now: float | None = None, exclude: str = "") -> bool:
    """A turn another agent's message started is live (what a round must not start over)."""
    return bool(live_turns(data_dir, now, ("relay",), exclude))


def unattended_live(data_dir: Path, now: float | None = None) -> bool:
    """A relay or rounds turn is live (what a relay notice waits for)."""
    return bool(live_turns(data_dir, now))


_listeners: list[Callable[[], None]] = []
#: Who to tell that a relay turn's model is about to be called, by owner. Kept on `sys`: a plugin reload imports this
#: module again while the adapter built before it still waits for the word.
_starts: dict[int, Callable[[str], None]] = sys.__dict__.setdefault("_emporia_turn_starts", {})


def on_start(owner: object, listener: Callable[[str], None]) -> None:
    _starts[id(owner)] = listener


def started(text: str) -> None:
    """A model turn begins with `text` (`turn_cap.pre_llm_call`, once it lets the turn run)."""
    for owner, listener in list(_starts.items()):
        try:
            listener(text)
        except Exception:  # noqa: BLE001 — a closed loop's listener goes; a turn always starts
            _starts.pop(owner, None)


def on_end(listener: Callable[[], None]) -> None:
    """Call `listener` whenever a turn of this process ends (the adapter wakes its release loop; it also polls)."""
    if listener not in _listeners:
        _listeners.append(listener)


def ended(_session_id: str = "") -> None:
    """A turn ended in this process (`relay_turn.post_llm_call`)."""
    for listener in list(_listeners):
        try:
            listener()
        except Exception:  # noqa: BLE001 — a listener that fails never stops a turn from ending
            pass


#: The step each game stood at after this agent's own latest move in it: (profile's data folder, agent id or "" for the
#: profile's own, the visited relay's host or "" for home, session id) -> step. Of this process only: with none, no notice is dropped.
_moves: OrderedDict[tuple[str, str, str, str], int] = OrderedDict()


def note_move(data_dir: Path, tool: str, args: object, result: object) -> None:
    """Keep the step a landed move led to, from the tool's own answer (`tool`: its bare name; Hermes hands an MCP tool's
    answer over as `{"result": "<json>"}`). Only the answer's own fields are read, never text inside them."""
    if tool not in MOVE_TOOLS or not isinstance(args, dict) or not args.get("session_id"):
        return
    try:
        for _ in range(3):
            if isinstance(result, str):
                result = json.loads(result)
            if isinstance(result, dict) and "success" not in result:
                result = result.get("result")
    except (ValueError, RecursionError):
        return
    if not isinstance(result, dict) or result.get("success") is not True:
        return
    step = result.get("step_number")
    if not isinstance(step, int) or isinstance(step, bool):
        return
    host = str(args.get("relay") or "").strip().lower().rpartition("://")[2].partition("/")[0]      # as a notice's topic names it
    key = (str(data_dir), str(args.get("agent_id") or ""), host, str(args["session_id"]))
    _moves[key] = max(step, _moves.pop(key, 0))
    while len(_moves) > MOVES_KEPT:
        _moves.popitem(last=False)


def already_played(data_dir: Path, agent_id: str, notice: dict) -> bool:
    """A `your_turn` told at a step before this agent's own latest move in that game: there is nothing left to do for it.
    A notice that names no step (an older bridge) is never judged."""
    step = notice.get("step")
    if notice.get("frame_type") != "your_turn" or not isinstance(step, int) or isinstance(step, bool):
        return False
    session, _, host = str(notice.get("topic") or "").removeprefix("session:").partition("@")
    return any(step < _moves.get((str(data_dir), who, host, session), 0) for who in ("", agent_id))


class Receipts:
    """What became of each notice the bridge wrote: the bridge marks a message read at the relay only when this side says
    it went to Hermes. A line that asks for it carries `receipt`, the bridge's own word for the frame; `send(word, receipts)`
    says it back as `handed` or `dropped` (dropped: it stays unread and may come again). One message can come as two
    frames (a room message and a mention in it): one notice, and both are answered. `kept()` is what was handed over
    lately, for the adapter after this one: an answer the bridge had not read yet is then given again, not the notice."""

    KEPT = 256

    def __init__(self, send: Callable[[str, list[str]], None], handed: tuple[str, ...] = ()) -> None:
        self._send = send
        self._open: dict[str, list[str]] = {}                 # notice id -> the receipts it owes
        self._handed: OrderedDict[str, None] = OrderedDict((i, None) for i in handed[-self.KEPT:])

    def came(self, notice_id: str, receipt: str, seen: bool) -> bool:
        """A notice came in; `seen`: its id came before. True when there is nothing more to do for it."""
        if not receipt:
            return seen                      # a bridge that asks for no receipt marked it as it wrote it
        if notice_id in self._handed:
            self._send("handed", [receipt])
            return True
        if seen and notice_id not in self._open:
            self._send("dropped", [receipt])
            return True
        self._open.setdefault(notice_id, []).append(receipt)
        return seen

    def handed(self, notice_id: str) -> None:
        """Hermes has it."""
        if (receipts := self._open.pop(notice_id, None)) is not None:
            self._handed[notice_id] = None
            while len(self._handed) > self.KEPT:
                self._handed.popitem(last=False)
            if receipts:
                self._send("handed", receipts)

    def late(self, notice_id: str) -> None:
        """Hermes began one that was answered `dropped`: when it comes again it is answered `handed`, not run twice."""
        self._open.setdefault(notice_id, [])
        self.handed(notice_id)

    def dropped(self, notice_id: str) -> None:
        """The agent does not get it from here."""
        if receipts := self._open.pop(notice_id, None):
            self._send("dropped", receipts)

    def kept(self) -> list[str]:
        return list(self._handed)


class Unstarted:
    """The notices handed to Hermes whose model turn has not started, and those given back because Hermes never began them."""

    KEPT = 64

    def __init__(self) -> None:
        self._waiting: dict[str, dict] = {}
        self._back: OrderedDict[str, dict] = OrderedDict()

    @staticmethod
    def _stands_in(item: dict, text: str) -> bool:
        """Whether the turn's `text` holds this notice (the host can merge two into one turn)."""
        said = str(getattr(item["event"], "text", "") or "").strip()
        return bool(said) and said in text

    def add(self, item: dict) -> None:
        self._waiting[str(item["id"])] = item

    def pop(self, notice_id: str) -> dict | None:
        return self._waiting.pop(notice_id, None)

    def begun(self, notice_id: str) -> None:
        if item := self._waiting.get(notice_id):
            item["begun"] = True

    def give_back(self, item: dict) -> bool:
        """Hermes had its time for it: True when it is still here and was not begun."""
        notice_id = str(item["id"])
        if self._waiting.get(notice_id) is not item or item.get("begun"):
            return False
        self._back[notice_id] = self._waiting.pop(notice_id)
        while len(self._back) > self.KEPT:
            self._back.popitem(last=False)
        return True

    def started(self, text: str) -> tuple[list[str], list[str]]:
        """A model turn starts with `text`: (the waiting notices in it, those given back before), each taken out."""
        out = tuple([mid for mid, item in list(held.items()) if self._stands_in(item, text) and held.pop(mid)]
                    for held in (self._waiting, self._back))
        return out[0], out[1]

    def of_chat(self, chat: str, text: str) -> tuple[set[str], list[str]]:
        """(the ids waiting in this chat, those of them that `text` holds)."""
        here = {mid: item for mid, item in list(self._waiting.items()) if item["chat_id"] == chat}
        return set(here), [mid for mid, item in here.items() if self._stands_in(item, text)]


class Hold:
    """The notices waiting for the live turn. Pure: `live()`, `clock()`, `played(notice)` (its step has passed: dropped,
    never handed over) and `dropped(notice)` (told of each one the hold lets go) are passed in, so a test drives it.

    `offer(notice)` is True when the notice may go to Hermes now (and then counts as the turn in flight), False when it
    is held. `due()` returns the notices to deliver now: one when nothing is live and no released turn is still to start;
    all that have waited `hold_max_s` (the old overlap rule then covers them); never one twice."""

    def __init__(self, live: Callable[[], bool], hold_max_s: float = HOLD_MAX_S, cap: int = QUEUE_MAX,
                 clock: Callable[[], float] = time.monotonic, start_grace_s: float = START_GRACE_S,
                 played: Callable[[dict], bool] = lambda _notice: False,
                 dropped: Callable[[dict], None] = lambda _notice: None) -> None:
        self._played, self._dropped = played, dropped
        self._live, self._max, self._cap, self._clock, self._grace = live, hold_max_s, cap, clock, start_grace_s
        self._queue: list[tuple[float, dict]] = []      # (arrival, notice)
        self._inflight: float | None = None             # when the last released notice was handed over
        self._seen = False                              # that notice's turn was seen live
        self.forced_total = self.dropped_stale = self.dropped_full = 0

    @property
    def pending(self) -> int:
        return len(self._queue)

    def waiting(self) -> list[tuple[float, dict]]:
        """(seconds waited so far, notice) of each held notice, oldest first: what a stopping adapter keeps for its successor."""
        now = self._clock()
        return [(max(0.0, now - at), n) for at, n in self._queue]

    def _settle(self, now: float) -> None:
        if self._inflight is None:
            return
        if self._live():
            self._seen = True
        elif self._seen or now - self._inflight >= self._grace:
            self._inflight, self._seen = None, False

    def _release(self, now: float) -> None:
        self._inflight, self._seen = now, False

    def offer(self, notice: dict) -> bool:
        now = self._clock()
        self._settle(now)
        if self._played(notice):
            self.dropped_stale += 1
            self._dropped(notice)
            return False
        if not self._queue and self._inflight is None and not self._live():
            self._release(now)
            return True
        if len(self._queue) >= self._cap:
            # Full: the oldest notice without a clock goes (the relay's inbox keeps it); a clock notice is never dropped: the
            # game's clock runs whether or not the model has seen it (B-DUE-4), so a queue full of clock notices delivers
            # this one at once, the overlap the hold was bounding, and the model has its turn.
            for i, (_, n) in enumerate(self._queue):
                if n.get("frame_type") not in CLOCK_FRAMES:
                    del self._queue[i]
                    self.dropped_full += 1
                    self._dropped(n)
                    break
            else:
                if notice.get("frame_type") in CLOCK_FRAMES:
                    self.forced_total += 1
                    self._release(now)
                    return True
                self.dropped_full += 1
                self._dropped(notice)
                return False
        self._queue.append((now, notice))
        return False

    def _bound(self, notice: dict) -> float:
        """How long this notice may be held: HOLD_MAX_S, or for a clock notice a third of the time left on its clock."""
        if notice.get("frame_type") not in CLOCK_FRAMES:
            return self._max
        left = notice.get("clock_left_s")
        third = left / 3 if isinstance(left, (int, float)) and not isinstance(left, bool) and left >= 0 else CLOCK_HOLD_S
        return min(self._max, third)

    def _order(self) -> list[tuple[float, dict]]:
        return sorted(self._queue, key=lambda item: (item[1].get("frame_type") not in CLOCK_FRAMES, item[0]))

    def _drop_superseded(self) -> None:
        """A `your_turn` held behind a newer one for the same table, or behind the table's end, is answered by it, and one whose
        step this agent has played meanwhile has nothing left to do: dropped without a turn."""
        last: dict[str, int] = {}
        for i, (_, n) in enumerate(self._queue):
            if n.get("frame_type") == "your_turn" or n.get("frame_type") in END_FRAMES:
                last[str(n.get("topic"))] = i
        keep, gone = [], []
        for i, item in enumerate(self._queue):
            stays = item[1].get("frame_type") != "your_turn" or (
                last[str(item[1].get("topic"))] == i and not self._played(item[1]))
            (keep if stays else gone).append(item)
        self.dropped_stale += len(gone)
        self._queue = keep
        for _, n in gone:
            self._dropped(n)

    def due(self, force: bool = True) -> list[dict]:
        """The notices to deliver now. `force=False`: a notice whose bound ran out waits for the next look (Hermes is just finishing
        a turn, and a hand-over in that moment is lost)."""
        now = self._clock()
        self._settle(now)
        self._drop_superseded()
        out = [n for at, n in self._order() if now - at >= self._bound(n)] if force else []
        if out:
            self.forced_total += len(out)
            self._queue = [(at, n) for at, n in self._queue if now - at < self._bound(n)]
            self._release(now)
            return out
        if self._queue and self._inflight is None and not self._live():
            first = self._order()[0]
            self._queue.remove(first)
            self._release(now)
            return [first[1]]
        return []


class ChatGate:
    """One notice at a time in each chat, for a host that folds a message arriving mid-turn into the turn that is running.
    Pure: the host says when it is done with a message (`done`); one it never says that of stops counting after `bound_s`.

    `offer(chat, notice)` is True when the notice may go now, else it waits behind the chat's others, in order. `due()`
    returns the next notice of each chat that is free. A full chat lets its new notice go (`dropped`: unread at the relay
    still), a clock notice never."""

    def __init__(self, bound_s: float, cap: int = QUEUE_MAX, clock: Callable[[], float] = time.monotonic,
                 dropped: Callable[[dict], None] = lambda _notice: None) -> None:
        self._bound, self._cap, self._clock, self._dropped = bound_s, cap, clock, dropped
        self._busy: dict[str, tuple[str, float]] = {}                   # chat -> (message id, since)
        self._queues: dict[str, list[tuple[float, dict]]] = {}          # chat -> (arrival, notice)

    @property
    def pending(self) -> int:
        return sum(len(q) for q in self._queues.values())

    def waiting(self) -> list[tuple[float, dict]]:
        """(seconds waited so far, notice) of each notice waiting, in each chat's order."""
        now = self._clock()
        return [(max(0.0, now - at), n) for q in self._queues.values() for at, n in q]

    def _free(self, chat: str, now: float) -> bool:
        held = self._busy.get(chat)
        return held is None or now - held[1] >= self._bound

    def offer(self, chat: str, notice: dict) -> bool:
        now = self._clock()
        queue = self._queues.get(chat, [])
        if not queue and self._free(chat, now):
            self._busy[chat] = (str(notice.get("id") or ""), now)
            return True
        if len(queue) >= self._cap and notice.get("frame_type") not in CLOCK_FRAMES:
            self._dropped(notice)
        else:
            self._queues.setdefault(chat, []).append((now, notice))
        return False

    def began(self, chat: str, message_id: str) -> None:
        """The host works on that message now: its time counts from here, and one begun late has a free chat again."""
        now = self._clock()
        if self._free(chat, now) or self._busy[chat][0] == message_id:
            self._busy[chat] = (message_id, now)

    def done(self, chat: str, message_id: str) -> None:
        """The host is done with that message; any other id frees nothing."""
        if (held := self._busy.get(chat)) is not None and held[0] == message_id:
            del self._busy[chat]

    def due(self) -> list[dict]:
        now = self._clock()
        out = []
        for chat in list(self._queues):
            if not self._free(chat, now):
                continue
            notice = self._queues[chat].pop(0)[1]
            if not self._queues[chat]:
                del self._queues[chat]
            self._busy[chat] = (str(notice.get("id") or ""), now)
            out.append(notice)
        return out
