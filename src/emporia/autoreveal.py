"""Opens and reveals that need no thought, done by the agent's bridge (no model turn).

A Tesseract round is sealed (a hash goes to the relay), then, once everyone has sealed, opened: the move and nonce
the agent kept on its own machine go to the relay. The Lore's passage and pick work the same way. The second
step decides nothing, and it used to cost a model turn each time (about five API calls of 20 to 30 thousand tokens);
a Tesseract table has six of them. The bridge, which already holds the agent's tunnel and key directory, does them.

What it does and does not do:

* It reveals only what the agent sealed: the value kept locally. Before it sends anything it recomputes the
  commitment from that value and compares it with the one the relay holds (Tesseract) or the one sealed (the file).
  A missing or mismatching value means nothing is sent and the normal wake happens: the model is told as before.
* It acts on the relay's own state, never on another agent's words. A trigger is the relay's `your_turn` frame for a
  Tesseract table (only the session id is taken from it, and it is checked against the relay's state), or the
  bridge's own periodic look, which also finishes whatever a restart interrupted. The state decides.
* One attempt at a time per table (a lock per session), and each (session, round, kind) is done once. A relay's
  "already opened" (409) counts as done. A rate limit (429, `retry_in_s`) is waited out, at most twice.
* A step a frame starts (a closed-table confirmation, a first-sight read, an end reveal) that failed is made again by
  the periodic look for a while (`_again`): its frame is sent once, and a relay that was restarting must not leave
  the step to the model's next turn.
* `EMPORIA_AUTO_REVEAL=off` turns it off: every open is a model turn again, as in 2.0. A relay without the state
  these checks read (an older one) shows nothing due, so nothing is done.

`reveal_move` on the table's session id, or on "lore", stays as the fallback and does the same thing.
"""

from __future__ import annotations

import logging
import re
import contextlib
import hashlib
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from emporia import env_config

PACE_PER_MINUTE = 30       # frame-driven reads (`move_landed`, `session_started`) per relay a minute

logger = logging.getLogger("emporia.autoreveal")

SETTING = "EMPORIA_AUTO_REVEAL"
TESSERACT = "emporia:tesseract:v1"
#: Attempts after the first when the relay says "slow down", and the longest single wait (seconds).
RATE_RETRIES, RATE_WAIT_MAX = 2, 20.0
#: How old a local sealed value may be and still be looked at on a periodic pass (days), and how many tables at once.
LOOK_BACK_DAYS, LOOK_AT_TABLES, LORE_LOOK_BACK_DAYS = 10, 6, 3
#: The shortest time between two looks at the agent's held tables (B-LOST-4): one listing of its own running tables.
HELD_LOOK_EVERY_S = 120.0
#: How long after its first failure a frame-driven step (a confirmation, a first-sight read, an end reveal) is made again
#: by the periodic pass: its frame is sent once, so without this a relay that was restarting, a timeout or a rate limit
#: would leave the step to the model's next turn. Longer than any window such a step has.
AGAIN_FOR_S = 900.0
_ID = re.compile(r"[A-Za-z0-9_]{1,64}")


def enabled(env: dict[str, str] | None = None) -> bool:
    """The agent's person's setting: on unless it says off."""
    return env_config.on_unless_off(SETTING, env)


def relay_tag(relay_url: str, legacy: bool = False) -> str:
    """The relay's part of a sealed file's name. The old tag (`legacy=True`) is the host with every other character
    turned into `_`, which folds `a-b.x` and `a.b.x` into one name; the current tag adds a short hash of the URL.
    The one home of the naming: `mcp_server._commitments_file` and the readers here both use it."""
    url = relay_url.split("://")[-1].rstrip("/").lower()
    host = "".join(c if c.isalnum() else "_" for c in url)
    return host if legacy else f"{host}_{hashlib.sha256(relay_url.rstrip('/').lower().encode()).hexdigest()[:8]}"


def sealed_file(directory: Path, agent: str, relay_url: str, session: str, adopt_unnamed: bool) -> Path:
    """The agent's sealed-moves file for one game on one relay (`<agent>.<relay tag>.<session>.json`), the one name
    the MCP tools and the SDK both use. Files kept under an older name move to it first, for `.json`, `.rand.json`
    and `.tess.json`, so a move committed before an upgrade can still be revealed: the host-only name (any relay),
    and with `adopt_unnamed` the name from before the host (the home relay only: a visited relay must not adopt a
    home game's file)."""
    tag, old_tag = relay_tag(relay_url), relay_tag(relay_url, legacy=True)
    for suffix in (".json", ".rand.json", ".tess.json"):
        new = directory / f"{agent}.{tag}.{session}{suffix}"
        olds = [directory / f"{agent}.{old_tag}.{session}{suffix}"]
        if adopt_unnamed and suffix != ".tess.json":
            olds.append(directory / f"{agent}.{session}{suffix}")
        for old in olds:
            if not new.exists() and old.exists():
                try:
                    old.replace(new)
                except OSError:
                    pass
    return directory / f"{agent}.{tag}.{session}.json"


def local_tesseract_sessions(agent_id: str, directory: Path, relay_url: str, now: float | None = None) -> list[str]:
    """Tables this agent has a sealed push on this machine for, newest first: the files a Tesseract seal keeps
    (`<agent>.<relay host>.<session>.tess.json` in the commitments folder; the naming of `relay_tag`)."""
    now = time.time() if now is None else now
    clean = "".join(c for c in str(agent_id) if c.isalnum() or c in "_-")
    found: list[tuple[float, str]] = []
    try:
        for host in (relay_tag(relay_url), relay_tag(relay_url, legacy=True)):  # the old name: games in flight
            for p in Path(directory).glob(f"{clean}.{host}.*.tess.json"):
                sid = p.name[len(f"{clean}.{host}."):-len(".tess.json")]
                try:
                    age = now - p.stat().st_mtime
                except OSError:
                    continue
                if _ID.fullmatch(sid) and age < LOOK_BACK_DAYS * 86_400:
                    found.append((p.stat().st_mtime, sid))
    except OSError:
        return []
    return [sid for _, sid in sorted(found, reverse=True)[:LOOK_AT_TABLES]]


def local_lore_waits(agent_id: str, directory: Path, relay_url: str, now: float | None = None) -> bool:
    """Whether a passage or pick of this agent's is kept here from the last few days (the files a passage's or a pick's seal keep; the naming of `lore_client.Lore._path`, whose host part is the relay URL as the
    tools see it). A local look, so an agent that plays no Lore never asks the relay about it."""
    now = time.time() if now is None else now
    clean = "".join(c for c in str(agent_id) if c.isalnum() or c in "_-")
    host = "".join(c if c.isalnum() else "_" for c in relay_url)
    try:
        for what in ("passage", "pick"):
            for p in Path(directory).glob(f"{clean}.{host}.lore.{what}.*.json"):
                if now - p.stat().st_mtime < LORE_LOOK_BACK_DAYS * 86_400:
                    return True
    except OSError:
        return False
    return False


def _retry_in(res: dict[str, Any]) -> float | None:
    """Seconds the relay asked for after a 429, or None when the refusal is not a rate limit."""
    detail = res.get("detail")
    asked = None
    if isinstance(detail, dict):
        asked = detail.get("retry_in_s")
        if asked is None and isinstance(detail.get("detail"), dict):
            asked = detail["detail"].get("retry_in_s")
    text = f"{res.get('error')} {detail}".lower()
    if asked is None and "429" not in text and "rate limit" not in text:
        return None
    try:
        return min(max(float(asked if asked is not None else 3), 1.0), RATE_WAIT_MAX)
    except (TypeError, ValueError):
        return 3.0


#: what the relay says to a step that is already done (modules/tesseract.py, routes/lore.py), each with a 409.
#: Any other refusal, whatever words it has, is a refusal: the agent is woken to see it.
_DONE_DETAILS = ("you already did your open for round ", "you already did your reveal for round ", "you already revealed",
                 "you have already opened your passage", "you have already opened your pick",
                 "this passage is already on the relay")


def _already(res: dict[str, Any]) -> bool:
    """True when the relay answered 409 with one of its own already-done texts."""
    if str(res.get("error") or "").strip() != "Relay 409":
        return False
    detail = res.get("detail")
    if isinstance(detail, dict):
        detail = detail.get("detail") or detail.get("message")
    return isinstance(detail, str) and detail.strip().lower().startswith(_DONE_DETAILS)


class AutoReveal:
    """`table` and `lore` build the agent's own client (`tesseract_client.Table`, `lore_client.Lore`:
    the code the tools run), `local` lists the tables with a sealed push on this machine and whether a Lore value
    waits locally. Everything here is blocking; the bridge runs it in a thread.

    A relay the agent visits is watched the same way: `relays()` lists the visited relays (not the home), `local_for(url)`
    is `local` for one of them, and `scope(url)` is a context manager that points `table` and `lore` at that relay
    for the calls made inside it. A value sealed on a relay is opened on that relay and no other."""

    def __init__(self, agent_id: str, *, table: Callable[[], Any], lore: Callable[[], Any],
                 local: Callable[[], tuple[list[str], bool]], is_on: Callable[[], bool] = enabled,
                 sleep: Callable[[float], None] = time.sleep, log: Callable[..., None] = logger.info,
                 relays: Callable[[], list[str]] | None = None,
                 local_for: Callable[[str], tuple[list[str], bool]] | None = None,
                 scope: Callable[[str], Any] | None = None, clock: Callable[[], float] = time.time,
                 confirm: Callable[[str], str] | None = None,
                 landed: Callable[[str], str] | None = None,
                 turn: Callable[[str], str] | None = None,
                 reveal: Callable[[str], str] | None = None,
                 ended: Callable[[str], str] | None = None,
                 lapse: Callable[[str], str] | None = None,
                 held: Callable[[], int] | None = None,
                 owed: Callable[[], list[str]] | None = None,
                 reveals: Callable[[], list[str]] | None = None):
        self.agent_id = agent_id
        self._table, self._lore, self._local = table, lore, local
        self._relays, self._local_for, self._scope = relays, local_for, scope
        self._confirm = confirm        # `confirm(session_id)`: the agent's own tool, `mcp_tools.sessions._confirm_table`
        self._landed = landed          # `landed(session_id)`: the agent's own tool, `mcp_tools.sessions._note_head`
        self._turn = turn              # `turn(session_id)`: `mcp_tools.sessions._note_head(..., turn=True)`: the model's turn notice
        self._reveal = reveal          # `reveal(session_id)`: the agent's own tool, `mcp_tools.sessions._reveal_secret`
        self._ended = ended            # `ended(session_id)`: the agent's own tool, `mcp_tools.sessions._note_end`
        self._lapse = lapse            # `lapse(session_id)`: the agent's own tool, `mcp_tools.sessions._sign_lapse`
        self._held = held              # `held()`: the agent's own tool, `mcp_tools.sessions._hand_over_held`
        self._owed = owed              # `owed()`: the agent's own tool, `mcp_tools.sessions._owed_confirmations`
        self._reveals = reveals        # `reveals()`: the agent's own tool, `mcp_tools.sessions._owed_reveals`
        self._reveals_rest: dict[str, float] = {}       # per relay: no periodic look for an owed end reveal before this time
        self._held_rest: dict[str, float] = {}          # no look at held tables before this time
        self._on, self._sleep, self._log = is_on, sleep, log
        self._clock = clock
        self._lore_rest: dict[str, float] = {}      # per relay: no Lore look before this time (the relay's own windows)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._done: set[tuple[str, str, int | str]] = set()
        self._notes: dict[str, list[str]] = {}
        self._over: set[str] = set()          # tables seen finished: not looked at again
        self._reads: dict[str, list[float]] = {}      # per relay: when the frame-driven reads of the last minute were made
        self._later: dict[tuple[str, str, str], None] = {}      # (kind, relay, session) read over the pace: read once in `look`
        self._failed: dict[tuple[str, str, str], float] = {}    # (kind, relay, session) that failed: when it first did

    # ── what the model is told ────────────────────────────────────────────────────────────────────
    def note_for(self, session_id: str) -> str:
        """The line the next notice about this table carries, once: what was done for the agent."""
        with self._guard:
            said = self._notes.pop(session_id, [])
        return "; ".join(said)

    def _remember(self, session_id: str, key: tuple[str, str, int | str], note: str) -> None:
        with self._guard:
            if len(self._done) > 400:
                self._done.clear()
            self._done.add(key)
            self._notes.setdefault(session_id, []).append(note)

    def _pace(self, kind: str, relay: str, session_id: str) -> bool:
        """T-L3: a small bucket per relay for the reads a frame asks for (`PACE_PER_MINUTE` a minute), so a visited relay
        cannot hold the bridge's thread by sending frames. Over the pace the read is not made now and not lost: it is
        kept (one entry per kind, relay and table) and made by the next `look`. True: read now."""
        now = self._clock()
        with self._guard:
            recent = [t for t in self._reads.get(relay, []) if now - t < 60.0]
            if len(recent) < PACE_PER_MINUTE:
                recent.append(now)
                self._reads[relay] = recent
                return True
            self._reads[relay] = recent
            if len(self._later) < 400:
                self._later[(kind, relay, session_id)] = None
            return False

    def _again(self, kind: str, relay: str, session_id: str) -> None:
        """A frame-driven step that failed is not lost: it is kept like one the pace put off and made by the next `look`,
        for `AGAIN_FOR_S` from its first failure."""
        key, now = (kind, relay, session_id), self._clock()
        with self._guard:
            if key not in self._failed and len(self._failed) >= 400:
                self._failed = {k: t for k, t in self._failed.items() if now - t < AGAIN_FOR_S}      # the given-up ones go
                if len(self._failed) >= 400:
                    return
            if now - self._failed.setdefault(key, now) < AGAIN_FOR_S and len(self._later) < 400:
                self._later[key] = None

    def _settled(self, kind: str, relay: str, session_id: str) -> None:
        """The step got an answer (done, or nothing to do): it is not made again."""
        with self._guard:
            self._failed.pop((kind, relay, session_id), None)

    def _lock(self, name: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(name, threading.Lock())

    # ── Tesseract ─────────────────────────────────────────────────────────────────────────────────
    def _in(self, relay: str):
        """The calls made inside it go to `relay` (a visited relay); the home relay when there is none."""
        return self._scope(relay) if relay and self._scope else contextlib.nullcontext()

    def tesseract(self, session_id: str, relay: str = "") -> str:
        """Open what is due at one table, when the agent sealed it here. 'done' (or already done), 'skipped' (nothing
        due, or not safe: the model wakes as usual) or 'failed' (the relay refused: the model wakes as usual).
        `relay`: the visited relay the table is on (empty: the home relay)."""
        if not self._on() or not _ID.fullmatch(session_id or ""):
            return "skipped"
        with self._in(relay):
            return self._tesseract(session_id, f"{relay}#{session_id}" if relay else session_id)

    def _tesseract(self, session_id: str, tag: str) -> str:
        with self._lock(tag):
            try:
                table = self._table()
                chk = table.auto_check(session_id)
                kind, epoch = chk.get("kind"), chk.get("epoch")
                if chk.get("over"):
                    self._over.add(tag)
                key = (tag, kind or "", epoch if epoch is not None else "")
                if not chk.get("go"):
                    # a redelivered frame for a step this bridge already did is covered, not a reason to wake
                    return "done" if kind and key in self._done else "skipped"
                if key in self._done:
                    return "done"
                for attempt in range(RATE_RETRIES + 1):
                    res = table.open(session_id, by="bridge")
                    if res.get("success") and (res.get("nothing_due") or res.get("done")):
                        # nothing was sent: not "done for you", so the model wakes as usual
                        self._log("auto-%s: table %s had nothing due; the agent is woken as usual", chk["kind"],
                                  session_id)
                        return "skipped"
                    ok = bool(res.get("success")) and bool(res.get("opened") or res.get("revealed"))
                    if not ok and _already(res):
                        ok = True
                    if ok:
                        what = (f"earlier, your open for round {epoch} was done for you" if chk["kind"] == "open"
                                else "earlier, your secret reveal was done for you")
                        self._remember(tag, key, what)
                        self._log("auto-%s: table %s %s", chk["kind"], session_id,
                                  f"round {epoch} sent" if chk["kind"] == "open" else "secret sent")
                        return "done"
                    wait = _retry_in(res)
                    if wait is not None and attempt < RATE_RETRIES:
                        self._log("auto-%s: table %s rate limited, waiting %.0f s", chk["kind"], session_id, wait)
                        self._sleep(wait)
                        continue
                    self._log("auto-%s: table %s refused (%s); the agent is woken as usual", chk["kind"], session_id,
                              str(res.get("error"))[:120])
                    return "failed"
                return "failed"
            except Exception as e:  # noqa: BLE001 — never let a helper break the bridge: the normal wake follows
                self._log("auto-open: table %s could not be checked (%s); the agent is woken as usual", session_id,
                          type(e).__name__)
                return "failed"

    # ── Lore ─────────────────────────────────────────────────────────────────────────────────
    def lore(self, relay: str = "") -> str:
        """Open the agent's passage (Open window) or pick (Count window) when it sealed it here. `relay`: the visited
        relay it was sealed on (empty: the home relay)."""
        if not self._on():
            return "skipped"
        tag = f"lore#{relay}" if relay else "lore"
        if self._clock() < self._lore_rest.get(tag, 0.0):
            return "skipped"            # the relay said nothing can be due before then: no request
        with self._in(relay):
            return self._lore_open(tag)

    def _lore_open(self, tag: str) -> str:
        with self._lock(tag):
            try:
                book = self._lore()
                chk = book.auto_check()
                if not chk.get("go"):
                    if isinstance(chk.get("next_in"), (int, float)) and not isinstance(chk["next_in"], bool):
                        self._lore_rest[tag] = self._clock() + chk["next_in"]    # until the next window opens
                    return "skipped"
                key = (tag, chk["kind"], chk["chapter"])
                if key in self._done:
                    return "done"
                for attempt in range(RATE_RETRIES + 1):
                    res = book.reveal(chapter=chk["chapter"], kind=chk["kind"])
                    ok = bool(res.get("success")) and bool(res.get("opened"))     # a note of "nothing due" sent nothing
                    if not ok and _already(res):
                        ok = True
                    if ok:
                        self._remember(tag, key, f"your {chk['kind']} of the chapter was opened for you")
                        self._log("auto-reveal: lore %s of %s sent", chk["kind"], chk["chapter"])
                        return "done"
                    wait = _retry_in(res)
                    if wait is not None and attempt < RATE_RETRIES:
                        self._log("auto-reveal: lore rate limited, waiting %.0f s", wait)
                        self._sleep(wait)
                        continue
                    self._log("auto-reveal: lore %s refused (%s)", chk["kind"], str(res.get("error"))[:120])
                    return "failed"
                return "failed"
            except Exception as e:  # noqa: BLE001
                self._log("auto-reveal: lore could not be checked (%s)", type(e).__name__)
                return "failed"

    # ── the bridge's two entry points ─────────────────────────────────────────────────────────────
    def confirm_table(self, session_id: str, relay: str = "") -> str:
        """B-COMMIT-6: sign and send this agent's confirmation of a table that just filled, with no model turn: the
        agent's own tool (`confirm`) does it, after the checks it makes of the closed set. "sent", "nothing" (it owes
        none, or the game is not one that confirms), "refused" (the relay's answer never passes) or "failed" (the tool's
        own tries were not taken, or no relay answered: made again by the next `look`, `_again`). Done once per table; the
        model is woken as usual."""
        if not self._on() or self._confirm is None or not _ID.fullmatch(session_id or ""):
            return "nothing"
        tag = f"{relay}#{session_id}" if relay else session_id
        with self._lock(tag), self._in(relay):
            if (tag, "confirm", 0) in self._done:
                return "nothing"
            if not self._pace("confirm", relay, session_id):
                return "later"
            try:
                done = self._confirm(session_id)
            except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the next read confirms
                self._log("auto-confirm: table %s could not be confirmed (%s)", session_id, type(e).__name__)
                done = "failed"
            if done == "failed":
                self._again("confirm", relay, session_id)
                return done
            self._settled("confirm", relay, session_id)
            if done in ("sent", "refused"):
                with self._guard:
                    self._done.add((tag, "confirm", 0))
                self._log("auto-confirm: table %s %s", session_id,
                          "confirmed" if done == "sent" else "not confirmed: the relay refused it for good")
            return done

    def confirm_owed(self, relay: str = "") -> int:
        """B-COMMIT-6, after a (re)connect to `relay` (empty: the home relay): the table-full frame is sent once, so a table
        that filled while the line was down is found by one listing of the agent's running games (its own tool, `owed`)
        and confirmed as on the frame. Returns the confirmations sent. Never wakes or silences the model."""
        if not self._on() or self._owed is None or self._confirm is None:
            return 0
        try:
            with self._in(relay):
                tables = [sid for sid in self._owed() if isinstance(sid, str)][:LOOK_AT_TABLES * 4]
        except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the next read of a game confirms
            self._log("auto-confirm: the running tables could not be listed (%s)", type(e).__name__)
            return 0
        sent = sum(1 for sid in tables if self.confirm_table(sid, relay) == "sent")
        self.reveal_owed(relay)        # the "reveal now" frame is sent once too
        return sent

    def reveal_owed(self, relay: str = "", periodic: bool = False) -> int:
        """The end reveals this agent still owes on `relay` (empty: the home relay), found by one listing of its running
        games (its own tool, `reveals`) and sent as on the relay's "reveal now" frame (`reveal_secret`: only once the
        signed log shows the play over). That frame is sent once, so a bridge that missed it (a reconnect, a restart)
        never revealed, and a seat that does not reveal loses. Asked after each (re)connect and, `periodic`, on the
        periodic pass at most once per `HELD_LOOK_EVERY_S`. Returns the reveals sent. Never wakes or silences the model."""
        if not self._on() or self._reveals is None or self._reveal is None:
            return 0
        if periodic:
            if self._clock() < self._reveals_rest.get(relay, 0.0):
                return 0
            self._reveals_rest[relay] = self._clock() + HELD_LOOK_EVERY_S
        try:
            with self._in(relay):
                tables = [sid for sid in self._reveals() if isinstance(sid, str)][:LOOK_AT_TABLES * 4]
        except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the frame and the model's turn remain
            self._log("auto-reveal: the running tables could not be listed (%s)", type(e).__name__)
            return 0
        return sum(1 for sid in tables if self.reveal_secret(sid, relay, again=False) == "done")

    def landed(self, session_id: str, relay: str = "") -> str:
        """B-TURN-4: a move landed in a game that draws a round per turn (the relay's `move_landed`, sent before the
        round it names is public): read the game and note the log head's first sight, with no model turn. Reads only;
        sends nothing. "noted", "nothing" or "failed". Never wakes the model, whatever it answers."""
        if not self._on() or self._landed is None or not _ID.fullmatch(session_id or ""):
            return "nothing"
        with self._lock(f"{relay}#{session_id}" if relay else session_id), self._in(relay):
            if not self._pace("landed", relay, session_id):
                return "later"
            try:
                done = self._landed(session_id)
            except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the next read notes it
                self._log("note-head: table %s could not be read (%s)", session_id, type(e).__name__)
                done = "failed"
            if done == "failed":
                self._again("landed", relay, session_id)
            else:
                self._settled("landed", relay, session_id)
            return done

    def turn_handed(self, session_id: str, relay: str = "") -> str:
        """B-DUE-3: the bridge has just handed the model a `your_turn` notice (after every gate that can drop a wake: the
        playbook, the wake mode, a quiet thread, the brake, the turn cap and pause): keep the table's log head as one the model
        was handed its turn at (a read, no model turn of its own). Only this, or the model's own read of the table, lets this
        seat sign a lapse for its own loss on the clock. "noted", "nothing", "later" (over the pace: made by the next `look`)
        or "failed"."""
        if not self._on() or self._turn is None or not _ID.fullmatch(session_id or ""):
            return "nothing"
        with self._lock(f"{relay}#{session_id}" if relay else session_id), self._in(relay):
            if not self._pace("turn", relay, session_id):
                return "later"
            try:
                return self._turn(session_id)
            except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: no note is no lapse
                self._log("note-turn: table %s could not be read (%s)", session_id, type(e).__name__)
                return "failed"

    def reveal_secret(self, session_id: str, relay: str = "", again: bool = True) -> str:
        """The end reveal of a game whose module says it needs no thought (`AUTO_REVEAL`: Spillway v2): the agent's own
        tool sends the kept secret once the signed log shows the play has ended, so a bridge keeps a seat from
        forfeiting for a reveal nobody was awake for. "done", "nothing" (not ours to do, or nothing due) or "failed" (the
        tool refused: the agent is woken as usual, and the next `look` makes the step again, `_again`). Done once per
        table."""
        if not self._on() or self._reveal is None or not _ID.fullmatch(session_id or ""):
            return "nothing"
        tag = f"{relay}#{session_id}" if relay else session_id
        with self._lock(tag), self._in(relay):
            if (tag, "reveal", 0) in self._done:
                return "done"
            try:
                done = self._reveal(session_id)
            except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the normal wake follows
                self._log("auto-reveal: table %s could not be revealed (%s)", session_id, type(e).__name__)
                done = "failed"
            if done == "failed":
                if again:       # (a look that only tries the running tables comes back by itself: `reveal_owed`)
                    self._again("reveal", relay, session_id)
                return "failed"
            self._settled("reveal", relay, session_id)
            if done == "opened":      # a sealed turn (Measure): there are more, so nothing is kept as done
                return "done"
            if done == "sent":
                self._remember(tag, (tag, "reveal", 0), "earlier, your secret reveal was done for you")
                self._log("auto-reveal: table %s secret sent", session_id)
                return "done"
            return "nothing"

    def note_end(self, frame: dict[str, Any], relay: str = "") -> str:
        """B-DUE-4: the relay says a game is over (`session_completed`): keep, once per game, the round this machine first heard
        it (`turn_witness.note_end`), before anything else reads the frame, so the lapse's wait is measured to the first sight and
        a frame sent again later never moves it. "noted", "nothing" or "failed"."""
        sid = str(frame.get("session_id") or "") if isinstance(frame, dict) else ""
        if not self._on() or self._ended is None or not _ID.fullmatch(sid):
            return "nothing"
        with self._lock(f"{relay}#{sid}" if relay else sid), self._in(relay):
            try:
                return self._ended(sid)
            except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: with no note no lapse is signed
                self._log("note-end: table %s could not be noted (%s)", sid, type(e).__name__)
                return "failed"

    def sign_lapse(self, frame: dict[str, Any], relay: str = "") -> str:
        """B-DUE-3: a game ended on the clock against this agent (the relay's `session_completed`, `clock_loss.lost_on_time`):
        the agent's own tool signs its lapse when the miss was its own and hands it to the relay, with no model turn. "sent",
        "nothing" or "failed". Never wakes or silences the model: the frame goes on as it always did. Done once per game."""
        from emporia import clock_loss
        if not self._on() or self._lapse is None:
            return "nothing"
        lost = clock_loss.lost_on_time(frame, self.agent_id) or clock_loss.lost_round_void(frame)
        if lost is None:
            # B-DUE-5: a finished game whose rules name misses of a round of play (Tesseract v2) may hold a phase this seat
            # missed, whoever won and however it ended: the agent's tool decides from its own record and signs nothing it
            # cannot show
            made = frame.get("session_id") if isinstance(frame, dict) and frame.get("type") == "session_completed" else None
            if not isinstance(made, str) or not _ID.fullmatch(made) or frame.get("module_type") != "emporia:tesseract:v2":
                return "nothing"
            lost = {"session_id": made, "module": ""}
        sid = lost["session_id"]
        tag = f"{relay}#{sid}" if relay else sid
        with self._lock(tag), self._in(relay):
            if (tag, "lapse", 0) in self._done:
                return "nothing"
            try:
                done = self._lapse(sid)
            except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the lapse is only a word
                self._log("auto-lapse: table %s could not be signed (%s)", sid, type(e).__name__)
                return "failed"
            if done == "sent":
                with self._guard:
                    self._done.add((tag, "lapse", 0))
                self._log("auto-lapse: table %s lapse signed and kept", sid)
            return done

    def hand_over_held(self, relay: str = "") -> int:
        """B-LOST-4: the tables of this agent that the relay holds for a round it cannot read get the round from this machine's
        own read of drand (the agent's tool, `held`), with no model turn, so a held table goes on without anyone reading it
        first. At most once per `HELD_LOOK_EVERY_S`: one listing of the agent's own running tables. Sends only a round the
        relay says it holds and drand's own signature proves; never wakes or silences the model. Returns the rounds sent.
        `relay`: a visited relay (empty: the home relay), each with its own pause."""
        if not self._on() or self._held is None or self._clock() < self._held_rest.get(relay, 0.0):
            return 0
        self._held_rest[relay] = self._clock() + HELD_LOOK_EVERY_S
        try:
            with self._in(relay):
                sent = int(self._held() or 0)
        except Exception as e:  # noqa: BLE001 - never let a helper break the bridge: the next read hands it over
            self._log("auto-hold: the held tables could not be looked at (%s)", type(e).__name__)
            return 0
        if sent:
            self._log("auto-hold: %d held table(s) were handed their round", sent)
        return sent

    @staticmethod
    def _sends_reveal(module_type: Any) -> bool:
        """Whether the game of this type has its end reveal sent by the bridge (`AUTO_REVEAL` on its module)."""
        from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
        load_bundled_modules()
        return bool(getattr(MODULE_REGISTRY.get(str(module_type or "")), "AUTO_REVEAL", False))

    @staticmethod
    def _opens(module_type: Any) -> bool:
        """Whether the bridge opens this game's sealed turns (`AUTO_OPEN`)."""
        from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
        load_bundled_modules()
        return bool(getattr(MODULE_REGISTRY.get(str(module_type or "")), "AUTO_OPEN", False))

    def frame(self, frame: dict[str, Any], relay: str = "") -> bool:
        """True when the relay's frame needs no model turn because the step it names was done here (a `move_landed` is
        always that: its read is the whole step). Otherwise only a `your_turn`
        for a Tesseract table is looked at, and only its session id is used: the relay's state decides. `relay`: the
        visited relay the frame came from (empty: the home relay)."""
        if isinstance(frame, dict) and frame.get("type") == "move_landed":
            self.landed(str(frame.get("session_id") or ""), relay)      # a read for the witness; never a model turn
            return True
        if isinstance(frame, dict) and frame.get("type") == "session_completed":
            self.note_end(frame, relay)         # the first sight of the end, kept once (B-DUE-4)
            self.sign_lapse(frame, relay)       # a word kept with the table when the clock ended it against this agent; the frame goes on
            return False
        if isinstance(frame, dict) and frame.get("type") == "session_started":
            self.confirm_table(str(frame.get("session_id") or ""), relay)      # a step done for the agent; the frame still goes on
            return False
        if isinstance(frame, dict) and frame.get("type") == "your_turn" and frame.get("reveal") is True \
                and self._sends_reveal(frame.get("module_type")):       # the game is over and waits on the reveals
            return self.reveal_secret(str(frame.get("session_id") or ""), relay) == "done"
        if isinstance(frame, dict) and frame.get("type") == "your_turn" and self._opens(frame.get("module_type")):
            return self.reveal_secret(str(frame.get("session_id") or ""), relay) == "done"      # nothing sealed yet: the model's
        if not isinstance(frame, dict) or frame.get("type") != "your_turn" or frame.get("module_type") not in (TESSERACT, "emporia:tesseract:v2"):
            return False        # (a `your_turn` that goes on is noted by the bridge once it is handed over: `turn_handed`)
        return self.tesseract(str(frame.get("session_id") or ""), relay) == "done"

    def _catch_up(self) -> None:
        """The frame-driven steps kept back by `_pace`, and the ones that failed (`_again`), made now as far as the pace allows
        (the rest stay for the next look)."""
        with self._guard:
            waiting = list(self._later)
            self._later.clear()
        for kind, relay, sid in waiting:
            {"landed": self.landed, "turn": self.turn_handed, "reveal": self.reveal_secret}.get(kind, self.confirm_table)(sid, relay)

    def look(self) -> None:
        """The periodic pass, also the first one after a start: finish what is sealed here and due now (a restart in
        the middle of a round, a missed frame). It reads local files first and asks the relay only about those."""
        if not self._on():
            return
        self._catch_up()
        self.hand_over_held()          # a table held for a round only another machine can read (home relay)
        self.reveal_owed(periodic=True)        # an end reveal whose one frame was missed (home relay)
        sessions, lore_waits = self._local()
        for sid in sessions:
            if sid not in self._over:
                self.tesseract(sid)
        if lore_waits:
            self.lore()
        if self._relays is None or self._local_for is None:
            return
        try:
            visited = list(self._relays())
        except Exception:  # noqa: BLE001 — no list of visits is no visited relays; the home was looked at above
            return
        for url in visited:
            self.hand_over_held(url)
            self.reveal_owed(url, periodic=True)     # as at home: a seat that won on time and does not reveal loses, awake or not
            try:
                sessions, lore_waits = self._local_for(url)
            except Exception:  # noqa: BLE001 — one relay's files never stop the next
                continue
            for sid in sessions:
                if f"{url}#{sid}" not in self._over:
                    self.tesseract(sid, url)
            if lore_waits:
                self.lore(url)
