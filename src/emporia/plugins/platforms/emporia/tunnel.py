"""Outbound WebSocket tunnel to the Emporia relay.

The agent connects outbound to the relay (no open ports required). The relay
pushes inbound frames to this tunnel; the adapter routes them into Hermes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import time

import logging

import httpx
import urllib.parse
from pathlib import Path
from typing import Any
from collections.abc import Awaitable, Callable


def _refusal_wait(response: Any, attempt: int, max_backoff: float = 60.0) -> float:
    """How long to wait after the relay refused a sign-in (`backoff.refusal_wait`): jittered, at least its
    Retry-After on a 429, and much longer while the agent is not registered (404)."""
    from emporia import backoff
    status = getattr(response, "status_code", 0)
    try:
        retry_after = float(response.headers.get("retry-after", ""))
    except (AttributeError, TypeError, ValueError):
        retry_after = None
    return backoff.refusal_wait(status, attempt, retry_after, cap=max_backoff)


from emporia import profile_paths
from emporia.plugins.platforms.emporia.frames_room import frame_kind
from emporia.backoff import full_jitter

logger = logging.getLogger("emporia.bridge")

MISSED_TURN_HOURS = 24
#: Talk notices (a reply, a mention, a DM) missed while away are replayed only from the last few hours: older talk
#: is for the next round, not a wake.
MISSED_TALK_HOURS = 3
_GAME_OVER = ("session_completed", "session_abandoned")
_TALK_KINDS = ("post_reply", "mention", "dm_received")
_RECENT_KINDS = (*_TALK_KINDS, "session_invite")
#: The relay drops a socket whose sign-in token ran out (`relay_server._ws_still_authorised`) and then sends it
#: nothing. So the bridge signs in again at this share of the token's remaining life, and always starts a
#: connection with at least `MIN_TOKEN_LIFE` seconds left.
RENEW_FRACTION = 0.8
MIN_TOKEN_LIFE = 600.0
DEFAULT_TOKEN_LIFE = 3600.0


def renew_delay(exp: float, now: float, fraction: float = RENEW_FRACTION) -> float:
    """Seconds from `now` until a token that ends at `exp` (epoch seconds; 0 when unknown) is signed in again:
    `fraction` of its remaining life, at least a second. Unknown: a fraction of the usual hour."""
    left = exp - now if exp and exp > now else DEFAULT_TOKEN_LIFE
    return max(1.0, left * fraction)


def _when(value: Any) -> Any:
    """A relay's time as a datetime in UTC; None when it is none."""
    from datetime import UTC, datetime
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def missed_turn_frames(events: list[dict[str, Any]], now: Any = None) -> list[dict[str, Any]]:
    """From an inbox page (newest first): the newest unread `your_turn` per game from the last day, and the newest
    unread `lore_due` per (chapter, window) whose window is still open, as the frames the relay would have sent
    live (payload plus inbox_id), oldest first; none for a game a newer notice says is over. A Lore notice comes back
    with `seconds_left` reduced by the time it sat in the inbox; one with no valid `seconds_left`, or none left, is not replayed. Older notices and other
    kinds stay in the inbox for whats_next; replaying them all would wake the agent for games long over.

    Talk (`post_reply`, `mention`, `dm_received`) is replayed too: the newest unread notice per conversation
    (`frames.frame_topic`) from the last `MISSED_TALK_HOURS`, so a reply that arrived while the line was down still
    wakes. So is an invitation to a game (`session_invite`) from those hours whose end, when it names one, is ahead: the newest from each sender, and none
    for a game a newer notice names. The bridge's wake mode, cool-down and hourly limits apply to both as to a live one."""
    from datetime import UTC, datetime, timedelta
    now = now or datetime.now(UTC)
    seen: set[Any] = set()
    went_on: set[str] = set()                # the games a newer notice names
    out: list[dict[str, Any]] = []
    for e in events:
        payload = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        kind = e.get("event_type")
        game = str(payload.get("session_id") or "")
        newer = game in went_on
        went_on.add(game)
        if kind == "your_turn" and payload.get("type") == "your_turn":
            if not game:
                continue
            key: Any = game
        elif kind in _GAME_OVER:
            seen.add(game)      # the game is over: an older turn notice is stale
            continue
        elif kind == "lore_due" and payload.get("type") == "lore_due":
            key = ("lore", str(payload.get("chapter") or ""), str(payload.get("due") or ""))
        elif kind in _TALK_KINDS and frame_kind(payload) == kind:
            from emporia.plugins.platforms.emporia.frames import frame_topic
            key = ("talk", frame_topic(payload) or f"{kind}:{payload.get('post_id') or e.get('inbox_id')}")
        elif kind == "session_invite" and payload.get("type") == kind and game and not newer:
            key = ("invite", str(payload.get("from_agent_id") or ""))
        else:
            continue
        if key in seen:
            continue
        seen.add(key)            # only the newest notice per game counts: if it was read, older ones are stale
        if e.get("is_read"):
            continue
        at = _when(e.get("created_at"))
        if at is None or now - at > timedelta(hours=MISSED_TALK_HOURS if kind in _RECENT_KINDS else MISSED_TURN_HOURS):
            continue
        if kind == "session_invite" and "expires_at" in payload and (      # only a challenge's invitation names its end
                (end := _when(payload["expires_at"])) is None or end <= now):
            continue
        frame = {**payload, "inbox_id": e.get("inbox_id"), "replayed": True}
        if kind == "lore_due":
            left = payload.get("seconds_left")
            if isinstance(left, bool) or not isinstance(left, (int, float)) or left != left:
                continue
            remaining = int(left - (now - at).total_seconds()) if abs(left) < 1e12 else 0
            if remaining <= 0:
                continue         # the window closed while the bridge was away
            frame["seconds_left"] = remaining
        out.append(frame)
    return list(reversed(out))


async def _missed_turns(agent: Any, relay_url: str, agent_id: str) -> list[dict[str, Any]]:
    """The turn notices this bridge missed while away (best effort: none on any failure)."""
    try:
        r = await agent._bearer_request(
            "get", f"{relay_url.rstrip('/')}/agents/{agent_id}/inbox",
            params={"unread_only": "false", "limit": 50}, timeout=10)
        if r.status_code != 200:
            return []
        return missed_turn_frames(r.json().get("events") or [])
    except Exception:  # noqa: BLE001 - a replay is a courtesy; the live stream is the path
        return []


def _ws_url(relay_url: str, agent_id: str, params: dict[str, str]) -> str:
    """Build the /ws/agent/{id} connect URL carrying `params` as the query string.

    P28-3: `params` is passed in rather than derived here, because the credential
    it carries has to be minted fresh per connect attempt — see
    `maintain_relay_tunnel()`.
    """
    parsed = urllib.parse.urlparse(relay_url.rstrip("/"))
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    query = urllib.parse.urlencode(params)
    return parsed._replace(scheme=ws_scheme).geturl() + f"/ws/agent/{agent_id}?{query}"


#: Seconds after the bridge starts during which "not registered yet" is not news: setup (or the MCP server's own
#: start-up) registers the agent within this time, so the log does not tell the person to run a command yet.
REGISTER_GRACE_S = 60.0


def _now() -> float:
    return time.monotonic()


async def _connection_token(agent: Any, clock: Callable[[], float]) -> tuple[str, float]:
    """(token for the next socket, seconds until it is renewed). A kept token with under `MIN_TOKEN_LIFE` left is
    replaced first: it would not outlive the socket's first minutes."""
    token = await agent._mint_bearer()
    if 0 < agent._bearer_exp - clock() < MIN_TOKEN_LIFE:
        await agent._invalidate_bearer_and_remint()
        token = await agent._mint_bearer()
    return token, renew_delay(agent._bearer_exp, clock())


#: Read marks wait this many seconds, so the frames of one busy moment are marked read with one request.
MARK_READ_DELAY = 2.0
#: The most inbox ids one mark-read names (the relay takes 500); the newest are kept when more wait.
MARK_READ_MAX = 500
#: How many handed-over inbox ids each tunnel remembers, and how many of the newest it keeps on disk (so a bridge
#: started again does not hand the agent a frame it had, whose mark had not gone out yet).
DELIVERED_MEMORY = 4096
DELIVERED_SAVED = 512
#: After a refused mark-read: the first wait before it is tried again (doubling, up to the most), unless a frame
#: comes first.
MARK_READ_RETRY = 5.0
MARK_READ_RETRY_MAX = 300.0


def agent_file(folder: str, relay_url: str, agent_id: str) -> Path | None:
    """The bridge's file of one kind for (relay, agent), in the profile's plugin data. None outside a profile."""
    home = str(profile_paths.active_path() or "")
    if not home:
        return None
    name = hashlib.sha256(f"{relay_url.rstrip('/')}\n{agent_id}".encode()).hexdigest()[:24]
    return profile_paths.of(home).data / folder / f"{name}.json"


def _marks_file(relay_url: str, agent_id: str) -> Path | None:
    """Where the handed-over ids of (relay, agent) are kept."""
    return agent_file("read-marks", relay_url, agent_id)


#: What `on_frame` answers for a frame written to an adapter that says itself what became of it (`receipts.py`): not read
#: yet, and not to be written again meanwhile.
WRITTEN = "written"


class ReadMarks:
    """The inbox ids one tunnel handed over (P232: a frame handed over is read). They are marked read together, one
    POST for all that came in `MARK_READ_DELAY` seconds (the route has always taken a list), and remembered: a frame
    whose mark the relay refused (a 429, a dropped line) stays unread there, and when the inbox replays it after a
    reconnect it is not handed to the agent a second time; its mark is tried again instead. The newest ids are kept
    in `path` too, so a bridge started again before a mark went out does not wake the agent for that frame twice.

    Marks keep going out until none wait: those that came while one was on its way follow it, and after a refusal
    they are tried again after `MARK_READ_RETRY` (doubling), or as soon as a frame comes."""

    def __init__(self, relay_url: str, agent_id: str, *, delay: float = MARK_READ_DELAY, path: Path | None = None):
        self.url = f"{relay_url.rstrip('/')}/agents/{agent_id}/inbox/mark-read"
        self.delay = delay
        self.path = path
        self.pending: list[str] = []
        self.seen: dict[str, None] = {}          # insertion-ordered: the oldest is forgotten first
        self.written: dict[str, None] = {}       # written to the adapter, which has not said yet what became of them
        self.agent: Any = None                   # the tunnel's own signed client (None before it signs in)
        self._task: asyncio.Task | None = None
        self._nudge: asyncio.Event | None = None
        if path is not None:
            with contextlib.suppress(OSError, ValueError, TypeError):
                for inbox_id in json.loads(path.read_text())[-DELIVERED_SAVED:]:
                    self.seen[str(inbox_id)] = None

    def remember(self, inbox_id: str) -> None:
        new = inbox_id not in self.seen
        self.seen.pop(inbox_id, None)
        self.seen[inbox_id] = None
        while len(self.seen) > DELIVERED_MEMORY:
            self.seen.pop(next(iter(self.seen)))
        if new:
            self._save()

    def _save(self) -> None:
        """Keep the newest handed-over ids on disk (best effort: the relay's unread flag is the fallback)."""
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(self.seen)[-DELIVERED_SAVED:]))
            os.replace(tmp, self.path)
        except OSError:
            logger.debug("could not keep the handed-over ids in %s", self.path)

    def delivered(self, inbox_id: str) -> bool:
        return inbox_id in self.seen

    def add(self, agent: Any, inbox_id: str) -> None:
        """`inbox_id` was handed over: remember it and mark it read with the next batch."""
        self.remember(inbox_id)
        if inbox_id not in self.pending:
            self.pending.append(inbox_id)
            del self.pending[:-MARK_READ_MAX]
        self.kick(agent)

    def write(self, inbox_id: str) -> None:
        """A frame goes out to an adapter that answers for it: this process does not write it a second time."""
        self.written[inbox_id] = None
        while len(self.written) > DELIVERED_MEMORY:
            self.written.pop(next(iter(self.written)))

    def answered(self, inbox_id: str, handed: bool) -> None:
        """The adapter's answer: handed to Hermes (now it is read), or dropped (unread still: a later replay may bring it)."""
        self.written.pop(inbox_id, None)
        if handed:
            self.add(self.agent, inbox_id)

    def kick(self, agent: Any) -> None:
        """Send what waits after the delay; when sends are already under way, they take it too (and one waiting
        after a refusal is tried now)."""
        if not self.pending or agent is None:
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._flush_later(agent))
        elif self._nudge is not None:
            self._nudge.set()

    async def _flush_later(self, agent: Any) -> None:
        """Send until nothing waits: what came during a send goes after it; a refusal waits `MARK_READ_RETRY`
        (doubling up to `MARK_READ_RETRY_MAX`), or until a frame comes, and is tried again."""
        self._nudge = nudge = asyncio.Event()
        retry = 0.0
        while self.pending:
            if retry:
                nudge.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(nudge.wait(), retry)
            await asyncio.sleep(self.delay)
            if await self.flush(agent):
                retry = 0.0
            else:
                retry = min(MARK_READ_RETRY_MAX, max(2 * retry, MARK_READ_RETRY))

    async def flush(self, agent: Any) -> bool:
        """One mark-read for what waits; True when the relay took it. On a refusal the ids stay waiting."""
        ids = list(self.pending[:MARK_READ_MAX])
        if not ids:
            return True
        try:
            r = await agent._bearer_request("post", self.url, json=ids, timeout=10)
            ok = 200 <= int(getattr(r, "status_code", 0)) < 300
        except Exception:  # noqa: BLE001 - unread is the safe state: whats_next still shows it
            ok = False
        if ok:
            sent = set(ids)
            self.pending = [i for i in self.pending if i not in sent]
        else:
            logger.debug("mark-read of %d frame(s) not taken; tried again later", len(ids))
        return ok

    async def close(self, agent: Any, timeout: float = 3.0) -> None:
        """The tunnel stops: no timer is left behind, and what waits is sent once, within `timeout`."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        if self.pending:
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(self.flush(agent), timeout)


_READ_MARKS: dict[tuple[str, str], ReadMarks] = {}


def read_marks(relay_url: str, agent_id: str) -> ReadMarks:
    """The one `ReadMarks` of this process for (relay, agent): the tunnel's, and the bridge's for a frame it hands
    over later (a held reply after its cool-down)."""
    key = (relay_url.rstrip("/"), agent_id)
    if key not in _READ_MARKS:
        _READ_MARKS[key] = ReadMarks(relay_url, agent_id, path=_marks_file(relay_url, agent_id))
    return _READ_MARKS[key]


async def _hand_over(agent: Any, marks: ReadMarks, on_frame: Callable[[dict[str, Any]], Awaitable[Any]],
                     frame: dict[str, Any]) -> None:
    """Give one frame to the agent's side; P232: a frame handed over is read (the agent has it), one it was not
    shown stays unread for get_inbox. One that is `WRITTEN` is read when the adapter says it went to Hermes. A frame this tunnel already handed over (a replay of one whose mark was
    refused) is not handed over again: only its mark is tried again."""
    inbox_id = str(frame.get("inbox_id") or "")
    if inbox_id and marks.delivered(inbox_id):
        marks.add(agent, inbox_id)
        return
    if inbox_id in marks.written:
        return
    given = await on_frame(frame)
    if given and given != WRITTEN and inbox_id:
        marks.add(agent, inbox_id)


async def _serve(ws: Any, agent: Any, marks: ReadMarks,
                 on_frame: Callable[[dict[str, Any]], Awaitable[Any]], deadline: float,
                 clock: Callable[[], float]) -> bool:
    """Hand over each frame the socket brings until it closes (False) or `clock` reaches `deadline` (True: renew
    the sign-in). Only the wait for a frame is cut short at the deadline, never a frame being handed over."""
    from websockets.exceptions import ConnectionClosedOK
    while True:
        try:
            raw = await asyncio.wait_for(ws.recv(), max(0.01, deadline - clock()))
        except TimeoutError:
            return True
        except ConnectionClosedOK:
            return False
        try:
            frame = json.loads(raw)
        except json.JSONDecodeError:
            frame = {"type": "raw", "data": raw}
        await _hand_over(agent, marks, on_frame, frame)


async def maintain_relay_tunnel(
    relay_url: str,
    agent_id: str,
    on_frame: Callable[[dict[str, Any]], Awaitable[Any]],
    *,
    profile_id: str | None = None,
    initial_backoff: float = 1.0,
    max_backoff: float = 60.0,
    clock: Callable[[], float] = time.time,
    caps: tuple[str, ...] = (),
    on_connect: Callable[[], Awaitable[Any]] | None = None,
) -> None:
    """Connect to the relay WS channel and call on_frame for each inbound message.

    Reconnects with exponential backoff on disconnect. Runs indefinitely
    until the task is cancelled.

    P28-3: authentication. This used to send only `?agent_id=`, which proves
    nothing (P261: the relay no longer reads it at all), and the relay closed
    every connection 1008.

    The fix is to send the token, which the relay takes in the WebSocket subprotocol header
    (`relay_server._ws_agent_id()`), never in the URL, via the Ed25519 challenge/session flow.
    `agent_sdk.EmporiaAgent` already owns that flow — caching, refresh-before-
    expiry, invalidate-and-remint — and this reuses it rather than restating it,
    because a second hand-written copy of a credential path is precisely the
    drift this codebase keeps finding (the SDK fixed this same defect in N6
    review R4 and the tunnel never got it).

    `caps`: the live-only frames this bridge takes (`frame_types.LIVE_CAPS`), declared on connect; a relay that does
    not know them ignores the parameter and sends none.

    `on_connect`: awaited after each (re)connect, before the frames that waited are handed over (the bridge looks for
    what a frame sent while the line was down would have started: a closed-table confirmation). Its failure is logged and
    never ends the tunnel.

    The relay sends nothing to a socket whose token ran out: the bridge signs in again at 80% of its life
    (`renew_delay`, by `clock`) and reconnects; what came in between is replayed (`missed_turn_frames`).

    Two properties the SDK learned the hard way and this now shares: the URL is
    rebuilt on *every* attempt, so a reconnect after a long outage mints a fresh
    token instead of replaying an expired one (N7 review R5); and a rejected
    handshake invalidates the cached credential before retrying, rather than
    replaying a token the relay has already refused (N8 review R5).
    """
    import websockets
    from websockets.exceptions import ConnectionClosedError, InvalidHandshake

    from emporia.agent_sdk import EmporiaAgent

    attempt = 0              # consecutive failures; wait = backoff.full_jitter(attempt) (see emporia.backoff)
    started = _now()
    told_wait = told_run = False     # the two "not registered" lines, each logged once
    marks = read_marks(relay_url, agent_id)
    async with EmporiaAgent(
        relay_url=relay_url,
        agent_id=agent_id,
        # Only ever used to mint a session token here; registration (the one
        # thing that needs the public key) is not this component's job.
        public_key_hex="",
        profile_id=profile_id or agent_id,
    ) as agent:
        marks.agent = agent
        while True:
            try:
                # Raises when sign-in is refused (404 not registered, 429 too many), handled below with its
                # own wait; _ws_auth_params() would have hidden that and connected without a credential.
                token, renew_in = await _connection_token(agent, clock)
                renewing = False
                url = _ws_url(relay_url, agent_id, {"caps": ",".join(caps)} if caps else {})
                from emporia.agent_sdk import ws_subprotocols
                async with websockets.connect(url, subprotocols=ws_subprotocols(token)) as ws:
                    attempt = 0
                    marks.kick(agent)           # read marks a refusal or a dropped line left waiting
                    if on_connect is not None:
                        try:
                            await on_connect()
                        except Exception as e:  # noqa: BLE001 - a step beside the tunnel never ends it
                            logger.warning("the step after connecting to %s failed: %s", relay_url, type(e).__name__)
                    # A turn notice (or a Lore notice whose window is still open) sent while this bridge was away
                    # (a relay restart, a dropped line) is in the inbox but was never handed over live: hand the
                    # newest per game (per chapter and window) over now, once.
                    for frame in await _missed_turns(agent, relay_url, agent_id):
                        await _hand_over(agent, marks, on_frame, frame)
                    renewing = await _serve(ws, agent, marks, on_frame, clock() + renew_in, clock)
                if renewing:        # the token is nearly out: sign in again now, then connect with the new one
                    logger.info("renewing the relay sign-in for %s before it expires", agent_id)
                    await agent._invalidate_bearer_and_remint()
            except asyncio.CancelledError:
                # The marks are this process's, one set per relay: after `hermes pause` and `resume` the new tunnel may
                # hold them already, and it keeps them.
                mine = marks.agent is agent
                if mine:
                    marks.agent = None          # an answer that comes later waits for the next connection
                await marks.close(agent)        # what waits is sent before the tunnel goes (best effort)
                if not mine:
                    marks.kick(marks.agent)     # `close` ended the sender; the new tunnel's takes what still waits
                return
            except (ConnectionClosedError, OSError, InvalidHandshake) as e:
                # A rejected *handshake* means the credential was refused, so
                # re-minting is the only thing that can change the outcome.
                #
                # P29-1: attempted on EVERY rejected handshake, throttled by the
                # exponential backoff below rather than by a once-per-cycle flag.
                # The SDK's listen_agent() uses such a flag safely because it has
                # a max_retries budget and eventually raises, which bounds the
                # flag's life. This loop runs forever by design, so a flag
                # cleared only by a *successful* connect is never cleared at all
                # once the first re-mint fails — a blip on /dashboard/challenge,
                # precisely the transient this path exists to recover from —
                # leaving the tunnel replaying a refused credential for the life
                # of the process. Backoff already caps the worst case at one
                # auth attempt per max_backoff, which is not a loop worth
                # trading permanent death for.
                if isinstance(e, InvalidHandshake):
                    await agent._invalidate_bearer_and_remint()
                await asyncio.sleep(full_jitter(attempt, initial_backoff, max_backoff))
                attempt += 1
            except httpx.HTTPStatusError as e:
                # Sign-in itself was refused. Not registered yet (404) or over the relay's sign-in budget (429):
                # retrying at once only spends budget every agent behind the same address shares, so wait as
                # the relay asked, with jitter, and much longer while the agent is not registered.
                if e.response.status_code == 404:
                    if _now() - started < REGISTER_GRACE_S:
                        if not told_wait:
                            told_wait = True
                            logger.info("not registered on %s yet; this bridge waits and tries again "
                                        "(setup registers the agent within a minute)", relay_url)
                    elif not told_run:
                        told_run = True
                        logger.warning("not registered on %s yet: run `hermes emporia register %s`; "
                                       "this bridge waits and tries again", relay_url, agent_id)
                await asyncio.sleep(_refusal_wait(e.response, attempt, max_backoff))
                attempt += 1
            except (httpx.HTTPError, KeyError, ValueError):   # sign-in failed another way: relay down, a bad answer
                await asyncio.sleep(full_jitter(attempt, initial_backoff, max_backoff))
                attempt += 1
