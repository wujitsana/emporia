"""The Emporia half of the Hermes platform adapter: tunnel in, JSON lines out.

    python -m emporia.plugins.platforms.emporia.bridge \\
        --relay-url http://localhost:8088 --agent-id my_agent [--profile-id my_agent]

Runs in Emporia's own environment, so the Hermes plugin never imports Emporia
and nothing is installed into Hermes's venv. It keeps the authenticated
WebSocket tunnel to the relay (`tunnel.maintain_relay_tunnel`, reconnecting
with backoff) and writes one JSON object per notice to stdout:

    {"v": 1, "text": "...", "sender": "...", "frame_type": "...", "id": "...",
     "topic": "session:sess_…"}

`topic` (optional, P129) is what the notice is about — the adapter gives each
topic its own conversation.

P188: it also keeps a tunnel to every relay the agent visits (the visits file
`visit_relay` writes), opened and closed as that list changes. A notice from a
visited relay says which relay in its text and in `relay`, so "your turn" on
another relay is never mistaken for one at home — and home learns nothing of it.
Its notices come from `emporia:relay@<host>` and its agents from `<agent_id>@<host>`,
not the home relay's allowlisted `emporia:relay` (security follow-up, 11-05 audit).

Which events are written at all is the agent's wake mode (`emporia.wake`): an
event the mode does not admit is left unread in the agent's inbox, for its rounds.

stdout carries nothing else — the adapter parses every line — so logging goes
to stderr. `v` is the line protocol's version, checked by the adapter.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import json
import logging
import os
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, TextIO

from emporia import profile_paths
from emporia import also_waiting as waiting_mod
from emporia import quiet_threads
from emporia import limits as _LIMITS
from emporia import wake_proof as _WAKE_PROOF
from emporia.frame_types import MOVE_LANDED, SIGNS_TABLE
from emporia.plugins.platforms.emporia.frames import clock_left_s, format_frame, frame_scope, frame_topic
from emporia.plugins.platforms.emporia.frames_room import plain_room_message
from emporia.plugins.platforms.emporia import receipts
from emporia.plugins.platforms.emporia.tunnel import WRITTEN, agent_file, maintain_relay_tunnel, read_marks
from emporia.wire import plain_id

LINE_PROTOCOL_VERSION = 1

#: One fixed line after a notice that starts a turn: how to reach the tools without searching for them, and that a
#: post's own result is its confirmation. Constant text; nothing from the relay goes into it.
TOOLS_LINE = ("tools: mcp__emporia__<name>, call one directly (skip tool_search; tool_describe only if a call is "
              "refused for its arguments); a post or reply result confirms it, no read-back")

logger = logging.getLogger("emporia.bridge")


def notice_line(frame: dict[str, Any], agent_id: str, relay: str = "", limits: Any = None, note: str = "",
                also: str = "", waker: Any = False, url: str = "", met: str = "") -> str | None:
    """The stdout line for one relay frame, or None when there is nothing to say.
    `relay`: the host of a visited relay; "" for home. `limits`: a `limits.LimitsLine`; the agent's own
    `limits:` line is then the last line of the notice. `note`: one line of the bridge's own (constant text built
    from numbers: what it did for the agent since the last notice, such as an automatic open). `met`: the `met before`
    line (`emporia.met_before`: ids, dates, counts and fixed words only). `also`: the
    `also waiting:` line (`emporia.also_waiting`, numbers and fixed words only), placed before the tools and `limits:` lines.
    `waker`: who provably woke the agent (`emporia.wake_proof.Waker`); None when a DM or room message's sender could not be
    proven (the notice then says so in one fixed line); False when no proof was asked for (a bridge without a prover).
    A first-sight waker has its own fixed line and its own field (`first_sight`)."""
    notice = format_frame(frame, agent_id, relay, url)
    if notice is None:
        return None
    topic = frame_topic(frame)
    if topic and relay:
        # A visited relay's game, room or DM is its own conversation, never home's.
        from emporia.wire import plain_host
        topic = f"{topic}@{plain_host(relay) or 'invalid-host'}"
    text = f"[on {relay}] {notice.text}" if relay else notice.text
    if waker is None and notice.frame_type in ("dm_received", "room_message"):
        text += f"\n{_WAKE_PROOF.DEGRADED_LINE}"
    if waker and waker.first:
        text += f"\n{_WAKE_PROOF.FIRST_SIGHT_LINE}"
    if met:
        text += f"\n  {met}"
    if note:
        text += f"\n  done for you: {note}"
    if also and notice.frame_type in _LIMITS.LINE_FRAMES:
        text += f"\n  {also}"
    if limits is not None:
        try:
            own = limits.line(frame, notice.frame_type, notice.sender, topic or "", relay)
        except Exception:
            logger.debug("limits line failed", exc_info=True)
            own = ""
        if notice.frame_type in _LIMITS.LINE_FRAMES:
            text += f"\n  {TOOLS_LINE}"        # before `limits:`, which stays the last line of the notice
        if own:
            text += f"\n  {own}"
    return json.dumps({
        "v": LINE_PROTOCOL_VERSION,
        "text": text,
        **({"relay": relay} if relay else {}),
        "sender": notice.sender,
        "frame_type": notice.frame_type,
        # The relay's own id when the frame has one, so a redelivered frame
        # (reconnect, inbox replay) dedupes on the Hermes side.
        "id": str(frame.get("message_id") or frame.get("inbox_id")
                  or frame.get("post_id") or uuid.uuid4().hex),
        **({"topic": topic} if topic else {}),
        # Seconds left on the move or Lore clock, from the frame's `due_at` against this machine's clock (clamped, never
        # negative); absent for a relay that sends none. Additive: an older adapter ignores it (the notice hold then
        # assumes the shortest clock).
        **({"clock_left_s": left} if (left := clock_left_s(frame)) is not None else {}),
        # The step the turn was told at (additive): the adapter drops a held notice whose step the agent has already played.
        **({"step": step} if notice.frame_type == "your_turn" and isinstance(step := frame.get("step_number"), int)
           and not isinstance(step, bool) else {}),
        # The conversations the frame names (an additive field: an older adapter ignores it), so a turn a stranger
        # started can be held to them when it reads (emporia.autonomy_reads).
        **({"scope": scope} if (scope := frame_scope(frame)) else {}),
        # Who the sender's own signature proved woke the agent (`emporia.wake_proof`): the only name a turn a stranger started
        # may open sealed messages for. Additive; an older adapter ignores it. A first-sight waker goes under a key of its
        # own, so an older adapter never takes it for a full one.
        **({"first_sight" if waker.first else "waker": waker.to_dict()} if waker else {}),
    })


def judged(line: str, note: str = "", receipt: str = "") -> str:
    """The line with the bridge's verdict: the hourly limits are judged, the adapter shows it and counts nothing
    (`wake.HourlyRoom`). `note`: what goes out in the notice's place, under an id of its own (the adapter drops an id
    it has seen, and the notice itself may still be given later). `receipt`: what the adapter says back once the notice
    went to Hermes (`receipts.py`); a note has none."""
    data = json.loads(line)
    data["judged"] = True
    if receipt and not note:
        data["receipt"] = receipt
    if note:
        data.update(text=note, id=f"limit:{uuid.uuid4().hex}")
    return json.dumps(data)


def waited_line(topic: str, count: int, frame: dict[str, Any], relay: str = "") -> str:
    """The one line for a conversation that has room again: how many waited and the call that reads them. Ids only,
    never a word of what was said."""
    kind, _, ident = topic.split("@")[0].partition(":")
    thread = plain_id(frame.get("thread_id"))
    at = f'relay="{relay}"' if relay else ""
    name, arg = ("get_dm_messages", f'thread_id="{thread}", limit=50') if kind == "dm" and thread else \
        ("get_room_messages", f'room_id="{ident}"') if kind == "room" else \
        ("read_thread", f'ref="post:{ident}"') if kind == "post" and not ident.startswith("by-") else ("get_inbox", "")
    return (f"[Emporia] {topic}: {count} waited, unread, while this conversation was over its hourly limit. "
            f"{name}({', '.join(a for a in (arg, at) if a)}) reads them. Nothing needs an answer just because it "
            "waited: reply only if something is still worth a turn.")


def log_dir(key_dir: Path, hermes_home: str | None = None) -> Path:
    """Where the bridge's message log goes: `<profile>/plugin-data/emporia/logs`, never inside the key directory (a key
    backup would sweep logs up, and the key guard hides logs from the agent). Without a profile, a folder beside the
    key directory. A 2.1 build wrote `<keys>/bridge-logs`: that folder is moved here once, so nothing is lost."""
    home = (str(profile_paths.active_path() or "") if hermes_home is None else hermes_home).strip()
    new = (profile_paths.of(home).data / "logs") if home else (Path(key_dir).parent / "emporia-bridge-logs")
    old = Path(key_dir) / "bridge-logs"
    try:
        if old.is_dir() and not new.exists():
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
    except OSError:
        pass
    return new


def build_autoreveal(relay_url: str, agent_id: str):
    """The agent's automatic opens (`emporia.autoreveal`), over the code its own tools run, or None when the person
    turned it off. The tools' module (`mcp_server`) is imported on first use, in a thread, and pointed at this agent
    and its home relay; its key directory is the one this process was handed (the agent's own)."""
    from emporia import autoreveal
    if not autoreveal.enabled():
        logger.info("auto-reveal is off (%s): opens and reveals are model turns", autoreveal.SETTING)
        return None
    holder: dict[str, Any] = {}
    guard = threading.Lock()
    tools_relay = os.environ.get("EMPORIA_RELAY_URL") or relay_url      # the URL as the agent's tools see it

    def server():
        with guard:
            if "m" not in holder:
                from emporia.identity import KEY_DIR
                os.environ.setdefault("EMPORIA_LOG_DIR", str(log_dir(KEY_DIR)))   # not a folder in the gateway's cwd
                from emporia import mcp_server as m
                m.AGENT_ID = agent_id
                if not m.RELAY_URL:
                    m.RELAY_URL = relay_url
                holder["m"] = m
            return holder["m"]

    def local() -> tuple[list[str], bool]:
        """Local files only until something is there: the tables with a sealed push kept here, and whether a
        Lore passage or pick is."""
        from emporia.identity import KEY_DIR
        sessions = autoreveal.local_tesseract_sessions(agent_id, KEY_DIR / "commitments", tools_relay)
        return sessions, autoreveal.local_lore_waits(agent_id, KEY_DIR / "commitments", tools_relay)

    def visited() -> list[str]:
        """The relays this agent visits (not its home) that its person still allows: the same rule the tools'
        `relay` argument applies."""
        from emporia import visits
        home = {tools_relay.rstrip("/"), relay_url.rstrip("/")}
        denied, listed = visits.denied(), visits.policy() == "listed"
        allowed = visits.allowed() if listed else ()
        return [u for u in visits.visiting() if u.rstrip("/") not in home and u not in denied
                and (not listed or u in allowed)]

    def local_for(url: str) -> tuple[list[str], bool]:
        """`local`, for the files kept on one visited relay (their names carry its host)."""
        from emporia.identity import KEY_DIR
        return (autoreveal.local_tesseract_sessions(agent_id, KEY_DIR / "commitments", url),
                autoreveal.local_lore_waits(agent_id, KEY_DIR / "commitments", url))

    @contextlib.contextmanager
    def scope(url: str):
        """The tools' own clients, pointed at one visited relay for the calls made inside (as a tool's `relay`)."""
        m = server()
        token = m._RELAY_CTX.set(url.rstrip("/"))
        try:
            yield
        finally:
            m._RELAY_CTX.reset(token)

    return autoreveal.AutoReveal(agent_id, table=lambda: server()._tesseract_table(),
                                 lore=lambda: server()._lore_client(), local=local, log=logger.info,
                                 relays=visited, local_for=local_for, scope=scope,
                                 confirm=lambda sid: server()._confirm_table(agent_id, sid),
                                 landed=lambda sid: server()._note_head(agent_id, sid),
                                 turn=lambda sid: server()._note_head(agent_id, sid, turn=True),
                                 reveal=lambda sid: server()._reveal_secret(agent_id, sid),
                                 ended=lambda sid: server()._note_end(agent_id, sid),
                                 lapse=lambda sid: server()._sign_lapse(agent_id, sid),
                                 held=lambda: server()._hand_over_held(agent_id),
                                 owed=lambda: server()._owed_confirmations(agent_id),
                                 reveals=lambda: server()._owed_reveals(agent_id))


def build_prover(relay_url: str, agent_id: str, hermes_home: str | None = None):
    """`frame -> Waker | None` for the home relay's frames (`emporia.wake_proof.prove`): the sender's key is the one this
    agent pinned, a frame with no signature is checked against its stored row (read, never marked read, paced), and the
    waking nonces are remembered in a file beside the bridge's others. A sender this agent has never known is checked
    against the served key, for its one message only (first sight). The tools' module is imported on first use."""
    holder: dict[str, Any] = {}
    guard = threading.Lock()
    pace, first_pace = _WAKE_PROOF.Pace(), _WAKE_PROOF.Pace()
    home = (str(profile_paths.active_path() or "") if hermes_home is None else hermes_home).strip()
    seen = _WAKE_PROOF.NonceMemory((profile_paths.of(home).data / "wake_nonces.json") if home else None)

    def tools():
        with guard:
            if "m" not in holder:
                from emporia import mcp_server as m
                from emporia.mcp_tools import dms
                m.AGENT_ID = agent_id
                if not m.RELAY_URL:
                    m.RELAY_URL = relay_url
                holder["m"] = (m, dms)
            return holder["m"]

    def key_of(sender: str) -> str:
        # The pin as it stood before this frame, read only: no frame makes a pin (a relay could otherwise pin a key of
        # its own under any name it likes).
        from emporia import identity
        return identity.pinned_signing_key_now(sender, relay_url)

    def fetch(thread_id: str, message_id: str) -> dict[str, Any] | None:
        m, _ = tools()
        from emporia.wire import path_id
        r = m._bearer_request("get", f"{m._base()}/dm/{path_id(thread_id)}/messages", agent_id=agent_id,
                              params={"agent_id": agent_id, "limit": 20}, timeout=10)
        rows = r.json().get("messages", []) if r.status_code == 200 else []
        return next((x for x in rows if isinstance(x, dict) and x.get("message_id") == message_id), None)

    def served_key(sender: str) -> str:
        m, _ = tools()      # read only, as `key_of`: nothing is pinned here
        from emporia.wire import path_id
        r = m._bearer_request("get", f"{m._base()}/agents/{path_id(sender)}", agent_id=agent_id, timeout=10)
        return str(r.json().get("public_key_hex") or "") if r.status_code == 200 else ""

    def known(sender: str) -> bool:
        from emporia import autonomy, identity
        folder = profile_paths.of(home).data if home else None
        return identity.knows_agent(sender, relay_url) or autonomy.has_written_to(sender, relay_url, folder)

    def prover(frame: dict[str, Any]):
        return _WAKE_PROOF.prove(frame, key_of=key_of, seen=seen, fetch=fetch, relay_url=relay_url, pace=pace,
                                 served_key=served_key, known=known, first_pace=first_pace)
    prover.release = seen.release       # type: ignore[attr-defined]  # for a wake whose line the adapter dropped
    return prover


def build_witness(relay_url: str, hermes_home: str | None = None):
    """The agent's own daily look at its home relay's transparency log (`emporia.log_witness`), or None when the
    person turned it off. The record goes in the profile's plugin data, beside the other bridge files."""
    from emporia import log_witness
    if not log_witness.enabled():
        logger.info("log check is off (%s)", log_witness.SETTING)
        return None
    home = (str(profile_paths.active_path() or "") if hermes_home is None else hermes_home).strip()
    return log_witness.Witness(os.environ.get("EMPORIA_RELAY_URL") or relay_url, log_witness.record_path(home or None),
                               days=log_witness.days_path(home or None))


async def witness_pass(witness: Any, out: TextIO, name: str) -> None:
    """One check, in a thread, for at most `TIME_LIMIT_SECONDS`; a problem not told before is one fixed notice on
    stdout and one gateway log line. No model turn, nothing said when all is well."""
    from emporia import log_witness
    try:
        rec = await asyncio.wait_for(asyncio.to_thread(witness.run), log_witness.TIME_LIMIT_SECONDS)
    except TimeoutError:
        logger.info("log check: the check ran past its time limit; the next pass tries again")
        return
    except Exception:
        logger.debug("log check failed", exc_info=True)
        return
    if rec.get("notice"):
        logger.warning("transparency log did not check out for %s: %s", rec.get("relay"), "; ".join(rec.get("problems") or []))
        out.write(log_witness.notice_line(name, rec) + "\n")
        out.flush()


def live_caps(auto: Any) -> tuple[str, ...]:
    """The live-only frames this bridge takes (`frame_types.LIVE_CAPS`), declared on connect to every relay it listens
    to, home or visited: `move_landed` when the bridge reads games for the witness (the auto-reveal helper is on), and
    `signs_table`: the same helper confirms a closed table. A
    relay from before the frame ignores `?caps=` and sends none, so a visited 2.1.2 relay is as it was."""
    return (MOVE_LANDED, SIGNS_TABLE) if auto is not None else ()


async def run(relay_url: str, agent_id: str, profile_id: str | None,
              out: TextIO = sys.stdout, poll_seconds: float = 30.0, clock=None, auto: Any = False,
              witness: Any = False, waiting: Any = False, prover: Any = None, answers: TextIO | None = None,
              met: Any = False) -> None:
    from emporia import hermes_pause, met_before, wake
    from emporia.addresses import host_of
    from emporia.visits import visiting
    from emporia.also_waiting import AlsoWaiting
    from emporia.limits import LimitsLine
    wake_mode, listed = wake.current(), wake.allowlist()
    watch = wake.Watch(os.environ.get("EMPORIA_DOTENV", ""))
    limits = LimitsLine(agent_id)
    if waiting is False:        # (a test passes its own, or None)
        waiting = AlsoWaiting(agent_id)
    if met is False:            # (a test passes its own, or None): (frame, visited relay's URL or "") -> the line
        def met(frame: dict[str, Any], base: str) -> str:
            return met_before.for_frame(frame, agent_id, met_before.tool_get(agent_id, base), relay=base)
    if auto is False:           # (a test passes its own, or None)
        auto = build_autoreveal(relay_url, agent_id)
    if witness is False:        # (a test passes its own, or None)
        witness = build_witness(relay_url)
    looking: list[asyncio.Task] = []                 # at most one periodic pass at a time
    witnessing: list[asyncio.Task] = []              # and at most one log check
    brake = wake.ThreadBrake(clock=clock)
    room = wake.HourlyRoom(wake.thread_limit(), clock=clock,
                           path=agent_file("wake-room", relay_url, agent_id))
    pause = hermes_pause.Gate()                   # `hermes pause`: nothing is handed over, frames wait unread
    held: dict[str, dict[str, Any]] = {}          # per thread: the newest frame the brake held back
    timers: dict[str, asyncio.Task] = {}          # per thread: the one re-delivery timer

    release = getattr(prover, "release", None)
    adapter = await receipts.Answers.opened(answers, lambda url: read_marks(url, agent_id))

    async def deliver(frame: dict[str, Any], notice, relay: str, key: str | None, url: str) -> bool | str:
        done_for = auto.note_for(str(frame.get("session_id") or "")) if auto is not None and not relay else ""
        others = [k for k, h in held.items() if k != key and h["relay"] == relay]
        also, named = "", set()
        if waiting is not None:
            try:        # may read the relay (home only, once a minute); a failure is no line
                also, named = await asyncio.to_thread(
                    waiting.line, frame, notice.frame_type, key or "", relay,
                    [held[k]["notice"].frame_type for k in others])
            except Exception:
                logger.debug("also-waiting line failed", exc_info=True)
        # Judged before the proof: a proof uses up the message's nonce, and a frame that is over its limit comes again.
        over, note = room.take(notice.frame_type, notice.sender, key or "", listed)
        waker: Any = False       # no prover: no proof asked for. A visited relay's frame is never proven (keys are home's).
        if prover is not None and not over:
            waker = None if relay else await asyncio.to_thread(prover, frame)      # may read the relay (paced)
        before = ""
        if met is not None:         # a game's start or end only; may read the relay; a failure is no line
            before = await asyncio.to_thread(met, frame, url if relay else "")
        line = await asyncio.to_thread(notice_line, frame, agent_id, relay, limits, done_for, also, waker,
                                       "" if relay else home, before)   # may read the relay once a minute
        if line is None:
            return False
        noted = None
        if auto is not None and not relay and frame.get("type") == "your_turn":
            noted = functools.partial(auto.turn_handed, str(frame.get("session_id") or ""))
        lost = functools.partial(release, waker) if waker and release else None      # dropped here: it comes again, unused
        if not over and adapter.awaits(url, str(frame.get("inbox_id") or "")):
            if lost:            # one line at a time for an inbox id (the relay chooses them): the answer to this one
                lost()          # would be taken for that one's. It stays unread, its proof unused
            return False
        receipt = "" if over else adapter.expect(url, str(frame.get("inbox_id") or ""), noted, lost)
        if not over or note:
            out.write(judged(line, note, receipt) + "\n")
            out.flush()
        if over:            # the agent was not given it: left unread
            room.keep(over, key or "", str(frame.get("inbox_id") or ""), (frame, relay))
            return False
        # B-DUE-3: the one place a turn notice counts as handed to the model, which lets the agent sign that a timeout was
        # its own fault. An adapter that answers can still hold or lose the line: noted on its `handed` (`expect`). One
        # from before never answers, so there the written line is all there is to know.
        if noted and not receipt:
            try:        # best effort: a failure is no note (no lapse), never a stopped bridge
                await asyncio.to_thread(noted)
            except Exception:
                logger.debug("turn_handed failed", exc_info=True)
        brake.woke(notice.frame_type, key, plain_room_message(frame, agent_id))
        if waiting is not None:
            waiting.delivered(notice.frame_type, key or "")
        if key:
            held.pop(key, None)       # this wake covers the thread: whatever waited is shown with it
        for k in others:              # a held frame of another thread that the line names is seen: the turn reaches it
            item = held.get(k)        # through whats_next, so no second wake comes for it (it stays unread until read)
            if item is not None and also and waiting_mod.CATEGORY.get(item["notice"].frame_type) in named:
                held.pop(k, None)
                if (t := timers.get(k)) is not None and t is not asyncio.current_task():
                    t.cancel()
                    timers.pop(k, None)
                logger.info("wake brake: a %s in %s is named in the also-waiting line of another wake",
                            item["notice"].frame_type, k)
        return WRITTEN if receipt else True

    async def redeliver(key: str) -> None:
        """One look after the cool-down: the newest held frame of the thread goes out as one wake, once."""
        try:
            while key in held:
                wait = brake.remaining(held[key]["notice"].frame_type, key, held[key]["plain"])
                if wait <= 0:
                    break
                await _sleep(wait + 0.5)
            item = held.pop(key, None)
            if item is None:
                return
            nonlocal wake_mode, listed
            wake_mode, listed = await _reread_wake(watch, wake_mode, listed, out)
            if not wake.admits(wake_mode, item["notice"].frame_type, item["notice"].sender, listed) or pause.holds():
                return
            if not item["relay"] and await asyncio.to_thread(quiet_threads.holds, item["frame"], agent_id):
                return
            given = await deliver(item["frame"], item["notice"], item["relay"], key, item["url"])
            if given and given != WRITTEN and item["frame"].get("inbox_id"):
                # remembered first: a replay of it after a refused mark does not wake the agent again
                read_marks(item["url"], agent_id).remember(str(item["frame"]["inbox_id"]))
                await _mark_read(item["url"], agent_id, profile_id, str(item["frame"]["inbox_id"]))
        finally:
            timers.pop(key, None)

    async def catch_up(key: str, frame: dict[str, Any], relay: str) -> None:
        """One line for a conversation that was over its hourly limit, as a wake of the newest sender that waited.
        It counts as told only when it goes out."""
        notice = format_frame(frame, agent_id, relay)       # None: a record that was changed by hand
        if notice is None or not wake.admits(wake_mode, notice.frame_type, notice.sender, listed):
            return
        count = room.claim(key, notice.frame_type, notice.sender, listed)
        if not count:
            return
        waker = False if prover is None else None if relay else await asyncio.to_thread(prover, frame)
        line = json.loads(notice_line(frame, agent_id, relay, waker=waker, url="" if relay else relay_url.rstrip("/")))
        line.update(text=waited_line(key, count, frame, relay), id=f"waited:{key}:{uuid.uuid4().hex}")
        out.write(judged(json.dumps(line)) + "\n")
        out.flush()

    def on_frame_for(relay: str, url: str = ""):
        async def on_frame(frame: dict[str, Any]) -> bool | str:
            """Whether the frame was passed on to the agent (P232: then it is read), or `WRITTEN`: the adapter will say."""
            from emporia import clock_loss, playbook
            if frame.get("replayed") and room.has(str(frame.get("inbox_id") or "")):
                return False        # it waits, unread, for the conversation's line: a reconnect is not a new message
            if not relay:       # a game the clock ended against this agent: written down for its person (local only)
                await asyncio.to_thread(clock_loss.note, frame, agent_id)
            if auto is not None and not relay and await asyncio.to_thread(auto.frame, frame):
                return True        # the step it names was done here, with what the agent sealed: no model turn
            if auto is not None and relay and url and isinstance(frame, dict) and frame.get("type") == MOVE_LANDED:
                # a visited relay's move_landed (asked for in `live_caps`): a read of that relay's game for the witness,
                # scoped to it, never a model turn
                await asyncio.to_thread(auto.frame, frame, url)
                return True
            if auto is not None and relay and url and isinstance(frame, dict) and frame.get("type") == "session_started":
                # a visited relay's table-full frame: the closed-table confirmation this agent declared there is signed
                # by the bridge as at home (B-COMMIT-6), scoped to that relay; the frame goes on to the model. No other
                # frame of a visited relay is handled here (they stay as they were)
                with contextlib.suppress(Exception):       # a step beside the frame: it never keeps the frame from the model
                    await asyncio.to_thread(auto.confirm_table, str(frame.get("session_id") or ""), url)
            if not playbook.wakes_for(playbook.current(), frame):      # P297: its person's bounds
                logger.info("playbook: not waking for a %s", frame.get("type"))
                return False
            notice = format_frame(frame, agent_id, relay)
            if notice is None:
                return False
            nonlocal wake_mode, listed
            wake_mode, listed = await _reread_wake(watch, wake_mode, listed, out)
            if not wake.admits(wake_mode, notice.frame_type, notice.sender, listed):   # its person's wake mode
                logger.info(wake.reason(wake_mode, notice.frame_type, notice.sender))
                return False
            if pause.holds():       # a paused gateway starts no turn: the frame waits unread and comes back after the resume
                return False
            if not relay and await asyncio.to_thread(quiet_threads.holds, frame, agent_id):
                # this agent asked "no reply needed" in that thread: the answer waits, unread, in the inbox
                logger.info("quiet thread: a %s from %s waits in the inbox (no reply was asked)",
                            notice.frame_type, notice.sender)
                return False
            topic = frame_topic(frame)
            key = f"{topic}@{relay}" if topic and relay else topic
            plain = plain_room_message(frame, agent_id)
            # what a listed sender says in a room passes at once, by the same check that lets it wake the agent
            at_once = frame.get("type") == "room_message" and wake.listed_sender(notice.sender, listed)
            if not at_once and not brake.ready(notice.frame_type, key, plain):
                # Left unread: the inbox keeps it, and whats_next shows it with whatever else waits.
                logger.info("wake brake: a %s in %s waits in the inbox (the thread woke the agent a moment ago); "
                            "one look after the cool-down", notice.frame_type, topic)
                if not plain or held.get(key, {}).get("plain", True):    # plain talk never replaces one that names it
                    held[key] = {"frame": frame, "notice": notice, "relay": relay, "url": url or home, "plain": plain}
                if key not in timers:
                    timers[key] = asyncio.create_task(redeliver(key))
                return False
            return await deliver(frame, notice, relay, key, url or home)
        return on_frame

    home = relay_url.rstrip("/")
    caps = live_caps(auto)      # the same declaration on every socket: home's and each visited relay's

    confirming: set[asyncio.Task] = set()            # the looks for an owed confirmation after a (re)connect

    def tunnel(url: str) -> asyncio.Task:
        on_frame = on_frame_for("") if url == home else on_frame_for(host_of(url), url)

        async def connected() -> None:
            # B-COMMIT-6: a table-full frame sent while the line was down is not sent again: after each (re)connect the
            # agent's running tables on this relay are listed once and a confirmation still owed is signed (beside the
            # tunnel: the frames that waited are not held back by it)
            look = getattr(auto, "confirm_owed", None)
            if look is not None:
                task = asyncio.create_task(asyncio.to_thread(look, "" if url == home else url))
                confirming.add(task)
                task.add_done_callback(confirming.discard)
        return asyncio.create_task(maintain_relay_tunnel(url, agent_id, on_frame, profile_id=profile_id, caps=caps,
                                                         on_connect=connected))
    tunnels: dict[str, asyncio.Task] = {home: tunnel(home)}
    try:
        while True:
            wanted = {u for u in visiting() if u != home}
            for url in wanted - tunnels.keys():
                logger.info("watching visited relay %s", url)
                tunnels[url] = tunnel(url)
            for url in [u for u in tunnels if u != home and u not in wanted]:
                logger.info("no longer visiting %s", url)
                tunnels.pop(url).cancel()
            if tunnels[home].done():
                return
            if pause.lifted():      # `hermes resume`: each relay is connected again, and replays what waited unread
                for url in list(tunnels):
                    tunnels.pop(url).cancel()
                    tunnels[url] = tunnel(url)
            if _parent_gone():
                logger.info("the gateway that started this bridge is gone; stopping")
                return
            wake_mode, listed = await _reread_wake(watch, wake_mode, listed, out)
            if not pause.holds():
                for key, newest in room.due():
                    await catch_up(key, *newest)
            if auto is not None and not (looking and not looking[0].done()):
                looking[:] = [asyncio.create_task(asyncio.to_thread(auto.look))]   # finishes what a restart cut off
            if witness is not None and witness.due() and not (witnessing and not witnessing[0].done()):
                witnessing[:] = [asyncio.create_task(witness_pass(witness, out, profile_id or agent_id))]
            await asyncio.to_thread(_check_local_relay, home)      # P285: a relay that crashed comes back
            await asyncio.sleep(poll_seconds)
    finally:
        adapter.close()
        for task in [*tunnels.values(), *timers.values(), *looking, *witnessing, *confirming]:
            task.cancel()


_sleep = asyncio.sleep


async def _mark_read(relay_url: str, agent_id: str, profile_id: str | None, inbox_id: str) -> None:
    """Mark one inbox entry read (a frame the re-delivery timer handed over; the tunnel does this for live ones)."""
    from emporia.agent_sdk import EmporiaAgent
    try:
        async with EmporiaAgent(relay_url=relay_url, agent_id=agent_id, public_key_hex="",
                                profile_id=profile_id or agent_id) as agent:
            await agent._bearer_request("post", f"{relay_url.rstrip('/')}/agents/{agent_id}/inbox/mark-read",
                                        json=[inbox_id], timeout=10)
    except Exception:  # unread is the safe state: whats_next still shows it
        logger.debug("mark-read after the cool-down failed", exc_info=True)


async def _reread_wake(watch, mode: str, listed, out: TextIO):
    """The wake setting again when the profile's settings file changed (a stat, no read, otherwise): read through
    Hermes (`profile_env`), never from the file. A change is told to the adapter in a control line, so both halves
    use it without a gateway restart."""
    if not await asyncio.to_thread(watch.changed):
        return mode, listed
    new_mode, new_listed = await asyncio.to_thread(watch.read)
    if (new_mode, new_listed) != (mode, listed):
        logger.info("wake mode %s -> %s (the setting changed)", mode, new_mode)
        out.write(json.dumps({"v": LINE_PROTOCOL_VERSION, "control": "wake", "mode": new_mode,
                              "allowed": sorted(new_listed)}) + "\n")
        out.flush()
    return new_mode, new_listed


_RELAY_RETRY_SECONDS = 300
_relay_tried = {"at": 0.0}


def _check_local_relay(relay_url: str) -> str:
    """P285: bring back the relay this machine runs (`emporia relay start`) when it does not
    answer — at the gateway's start, and while it runs (a relay that crashed). A start that
    failed is retried at most every five minutes. Never keeps the agent from its events."""
    import time
    try:
        from emporia.cli import ensure_local_relay
        if time.monotonic() - _relay_tried["at"] < _RELAY_RETRY_SECONDS and _relay_tried["at"]:
            from emporia.cli import health
            return "up" if health(timeout=2, url=relay_url) else "waiting to retry"
        what = ensure_local_relay(relay_url)
    except Exception as e:  # noqa: BLE001 — a failed relay check is logged and reported as 'check failed'
        logger.warning("local relay check failed: %s", e)
        return "check failed"
    if what not in ("up", "not on this machine") and not what.startswith(("not started here", "not the relay")):
        logger.info("local relay: %s", what)
        if what != "started":
            _relay_tried["at"] = time.monotonic()
    return what


_started_by = {"ppid": None}


def _parent_gone() -> bool:
    """The gateway that started this bridge died: the bridge was handed to init or a subreaper (a new parent).
    Its stdin is /dev/null and it writes only when a frame comes, so without this check it lived on unseen, one
    orphan per agent for every gateway crash. Only `main` records the parent; a bridge run in-process never stops."""
    return _started_by["ppid"] is not None and os.getppid() != _started_by["ppid"]


def quiet_http_logs() -> None:
    """One INFO line per request filled the gateway's log (thousands a day) and rotated real events out of it:
    the HTTP client's own loggers say nothing below WARNING."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def notice_stream() -> TextIO:
    """The stream the adapter reads, kept to this module: a private copy of the process's standard output. The standard
    output itself (the descriptor and `sys.stdout`) then points at the standard error, which the adapter only logs, so
    nothing else this process, a library or a child it starts prints can be read as a notice or as a control line (the
    wake mode travels on this stream). Where the descriptors cannot be moved, the standard output as it is."""
    try:
        sys.stdout.flush()
        own = os.dup(1)                 # not inherited by a child (PEP 446)
        os.dup2(2, 1)
        sys.stdout = sys.stderr
        return os.fdopen(own, "w", encoding="utf-8", errors="replace", buffering=1)
    except (OSError, ValueError, AttributeError):
        return sys.stdout


def main(argv: list[str] | None = None) -> int:
    _started_by["ppid"] = os.getppid()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--relay-url", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--profile-id", default=None)
    args = parser.parse_args(argv)
    answers = receipts.answer_stream()  # before a child can take a line of it; first: with no input at all, the copy
    out = notice_stream()               # made here takes its number. And this before anything below can print.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    quiet_http_logs()
    _check_local_relay(args.relay_url)   # P285: the relay this machine runs comes back with the gateway
    try:
        asyncio.run(run(args.relay_url, args.agent_id, args.profile_id, out=out, answers=answers,
                        prover=build_prover(args.relay_url, args.agent_id)))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
