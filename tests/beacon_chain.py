"""A test beacon with real signatures and one clock, so a test plays a beacon game under the real rules.

The suite's legacy mode (`conftest.rand_testmode`) turns the round rules off and stands a made-up signature in for
the relay's lookup. `BeaconChain` is the other way to test: a BLS key of its own (built here with `py_ecc`), true
signatures under it (`sig`), and one clock that moves only when a test moves it (`advance`, `to_round`). The rules
keep their real values (`rand.MIN_LEAD_ROUNDS`, `rand.MIN_TURN_LEAD_ROUNDS`, `rand.RELAY_CLOCK_CHECK`,
`beacon_clock.ANCHOR`) and every check runs as it does on a relay and on a player's machine. A test asks for it
with the `beacon_chain` fixture or `@pytest.mark.real_beacon` (tests/conftest.py).

Everything `install()` replaces, and nothing else:

  the key and the signatures
    * `emporia.rand.PUBLIC_KEY`: the test key, so `emporia.beacon.verify` (kept: the real pairing check) takes this
      chain's signatures and refuses drand's and made-up ones.
    * `emporia.beacon.verify`: the same function behind a memo of (round, signature) answers, because one pairing
      check costs 0.2 s and a game asks for the same round many times. A remembered true answer still tells the
      beacon clock (`beacon_clock.note`), as the real function does.
  the fetches
    * `httpx.get` (the function `emporia.beacon.http_get` calls, so `emporia.routes.beacon._FETCH`, the default
      fetch of `emporia.rand_client.get_beacon`, `emporia.beacon_clock.refresh` and `ahead_s` all read through
      it): a drand host answers `/public/<round>` and `/public/latest` from this chain, and only for rounds
      published by this chain's clock and not withheld (`withhold`); a URL on `relay_base` goes to `client` (an
      in-process relay); any other URL goes to the real function. `emporia.routes.beacon.signature` is left as it
      is: its cache, its remembered misses and its signature check run for real.
  the clocks
    * `time.time`: this machine's wall clock (`wall`), for every reader in the process.
    * `datetime.datetime` (the module attribute, for imports made inside functions) and the `datetime` name in
      every loaded `emporia`, `tests` and `conftest` module: a stand-in whose `now`, `utcnow` and `today` read
      `wall`; every other use (construction, `fromisoformat`, `isinstance`) is the real class.
    * `emporia.beacon_clock._local` (`wall`) and `emporia.beacon_clock._mono` (`mono`).
    * `emporia.rand_game.now` (which `emporia.game_kit.clock.now` reads).
    * the `time` name in `emporia.routes.beacon`: `time.time` and `time.monotonic` there read `wall` and `mono`
      (how long a failed lookup is remembered).
    * `emporia.mcp_server._clock` (`wall`) and `emporia.mcp_server._sleep` (`advance`: a tool that waits for a
      round moves the clock, it does not stop the test).
    * `emporia.intents._now` (`wall`): the time an act is signed with and the window a repeat is held to.
  Not replaced: `time.monotonic` for the rest of the process (the event loop lives on it), `time.sleep`, and the
  database's own `CURRENT_TIMESTAMP` defaults (row order only). `asyncio.sleep` is replaced only while
  `Wakes.run` runs a wake.

The clock stands still between moves: every read is one microsecond later than the last, so two stored times
never tie. `lag` makes this machine's wall clock run that many seconds behind the true time the chain keeps (the
drand stand-in answers by the true time), which is how a test shows the beacon correcting a slow relay.

The second half is a small driver (`Table`, `GAMES`): players that enter and play each beacon game through the
agent's own tool functions (`emporia.mcp_server`), so a test that uses it does not depend on a module's internals.
This file imports no pytest, no conftest and nothing from `tests`, so a subprocess on another release's code can
load it by path and play the same game (`play_as_client`).
"""

from __future__ import annotations

import datetime as _datetime_module
import hashlib
import os
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_REAL_DATETIME = getattr(_datetime_module.datetime, "_real", _datetime_module.datetime)
_REAL_TIME = getattr(time.time, "_real", time.time)
UTC = _datetime_module.UTC

#: The chain whose clock the stand-ins read; None: the real clock (a stand-in that outlives its chain is harmless).
_ACTIVE: BeaconChain | None = None

#: The modules that check, name or wait on a drand round, relative to `src/emporia`. The source test of the contract
#: (`tests/test_beacon_contract.py`) reads each for a clock the chain does not replace.
BEACON_MODULES = ("rand.py", "round_gate.py", "beacon_clock.py", "beacon.py", "rand_client.py", "rand_game.py",
                  "game_kit/clock.py", "routes/beacon.py", "routes/sessions/rand_commits.py",
                  "routes/sessions/sweeps.py", "routes/sessions/reminders.py", "routes/sessions/clocks.py")
#: Where `time.monotonic` is read and replaced: the beacon clock's own seam, and the beacon route's `time` name.
MONOTONIC_SEAMS = ("beacon_clock.py", "routes/beacon.py")


def active() -> BeaconChain:
    """The installed chain (the `beacon_chain` fixture's), for a helper that has no fixture to ask."""
    if _ACTIVE is None:
        raise RuntimeError("no beacon chain is installed: ask for the `beacon_chain` fixture")
    return _ACTIVE


def available() -> bool:
    """Whether this machine can make and check the chain's signatures (`py_ecc`)."""
    try:
        import py_ecc.bls.hash_to_curve
        import py_ecc.optimized_bls12_381  # noqa: F401
    except ImportError:
        return False
    return True


# ── the clock stand-ins ─────────────────────────────────────────────────────────────────────────────────────


class _DatetimeMeta(type):
    """Makes the stand-in read as the real class everywhere but `now`, `utcnow` and `today`."""

    def __call__(cls, *args: Any, **kwargs: Any):
        return _REAL_DATETIME(*args, **kwargs)

    def __getattr__(cls, name: str) -> Any:
        return getattr(_REAL_DATETIME, name)

    def __instancecheck__(cls, obj: Any) -> bool:
        return isinstance(obj, _REAL_DATETIME)

    def __subclasscheck__(cls, sub: Any) -> bool:
        return issubclass(sub, _REAL_DATETIME)


class ChainDatetime(metaclass=_DatetimeMeta):
    """`datetime.datetime` while a chain is installed: the three reads of the clock answer by the chain."""

    _real = _REAL_DATETIME

    @staticmethod
    def now(tz: Any = None):
        chain = _ACTIVE
        return _REAL_DATETIME.now(tz) if chain is None else _REAL_DATETIME.fromtimestamp(chain.wall(), tz)

    @staticmethod
    def utcnow():
        return ChainDatetime.now(UTC).replace(tzinfo=None)

    @staticmethod
    def today():
        return ChainDatetime.now()


class _TimeProxy:
    """The `time` module as `emporia.routes.beacon` reads it: `time` and `monotonic` by the chain, the rest real."""

    def __init__(self, chain: BeaconChain) -> None:
        self._chain = chain

    def time(self) -> float:
        return self._chain.wall()

    def monotonic(self) -> float:
        return self._chain.mono()

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class _Answer:
    """What the drand stand-in answers `httpx.get` with."""

    def __init__(self, body: dict | None) -> None:
        self.status_code = 200 if body is not None else 404
        self._body = body if body is not None else {"error": "no such round"}
        self.headers: dict[str, str] = {}

    def json(self) -> dict:
        return self._body

    @property
    def text(self) -> str:
        import json
        return json.dumps(self._body)

    @property
    def content(self) -> bytes:
        return self.text.encode()

    def raise_for_status(self) -> None:
        if self.status_code != 200:
            raise RuntimeError(f"the test beacon answered {self.status_code}")


# ── the chain ───────────────────────────────────────────────────────────────────────────────────────────────


def _secret() -> int:
    """The test chain's signing key: a number worked out from a phrase, never a real key."""
    from py_ecc.optimized_bls12_381 import curve_order
    return int.from_bytes(hashlib.sha256(b"emporia" + b" test " + b"beacon chain").digest(), "big") % curve_order


class BeaconChain:
    """The test beacon: `sig(round)`, one clock, and `install()` / `uninstall()`. See the module docstring."""

    def __init__(self, *, shared: str | os.PathLike | None = None) -> None:
        from py_ecc.bls.point_compression import compress_G2
        from py_ecc.optimized_bls12_381 import G2, multiply

        from emporia import rand
        self.rand = rand
        self._sk = _secret()
        z1, z2 = compress_G2(multiply(G2, self._sk))
        self.public_key_hex = z1.to_bytes(48, "big").hex() + z2.to_bytes(48, "big").hex()
        # one second into a round, near the real time (keys, tokens and files made before the test stay plausible)
        self._true = float(rand.round_time(rand.round_at(_REAL_TIME()) + 1) + 1.0)
        self._tick = 0
        self.lag = 0.0                    # seconds this machine's wall clock runs behind the true time
        self._shared = Path(shared) if shared else None
        if self._shared is not None and self._shared.exists():
            self._true = float(self._shared.read_text())      # the clock another process already keeps
        elif self._shared is not None:
            self._write_shared()
        self._held: tuple[int, float | None] | None = None
        self._sigs: dict[int, str] = {}
        self._memo: dict[tuple[int, str], bool] = {}
        self.client: Any = None           # an in-process relay (`TestClient`) that answers `relay_base` URLs
        self.relay_base = ""
        self._undo: list[tuple[Any, str, Any]] = []
        self._real_verify: Callable[[int, str], bool] | None = None
        self._real_httpx_get: Callable[..., Any] | None = None

    # the clock ------------------------------------------------------------------------------------------------

    def _write_shared(self) -> None:
        tmp = self._shared.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(repr(self._true))
        os.replace(tmp, self._shared)

    def true(self) -> float:
        """The true time: what drand's rounds follow. Two processes that share a clock file read the same one."""
        if self._shared is not None:
            for _ in range(50):
                try:
                    self._true = max(self._true, float(self._shared.read_text()))
                    break
                except (OSError, ValueError):
                    time.sleep(0.01)
        return self._true

    def now(self) -> float:
        """The true time, one microsecond later on every read."""
        self._tick += 1
        return self.true() + self._tick * 1e-6

    def wall(self) -> float:
        """This machine's wall clock: the true time less `lag`."""
        return self.now() - self.lag

    def mono(self) -> float:
        """This machine's monotonic clock: it follows the true time whatever the wall clock reads."""
        return self.now()

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("the chain's clock only moves forward")
        self._true = self.true() + float(seconds)
        if self._shared is not None:
            self._write_shared()

    def share(self, path: str | os.PathLike) -> None:
        """Keep the true time in `path` from now on, for a second process that plays on the same clock."""
        self._shared = Path(path)
        self._write_shared()

    def round(self) -> int:
        """The newest round by the true time (published or withheld)."""
        return self.rand.round_at(self.true())

    def to_round(self, round_no: int, after: float = 0.5) -> None:
        """Move the clock to `after` seconds past the publication of `round_no` (never back)."""
        target = self.rand.round_time(int(round_no)) + after
        if target > self.true():
            self.advance(target - self.true())

    # the signatures -------------------------------------------------------------------------------------------

    def sig(self, round_no: int) -> str:
        """This chain's true signature of `round_no` (any round: publication is the clock's matter, not the key's)."""
        if round_no not in self._sigs:
            from py_ecc.bls.hash_to_curve import hash_to_G1
            from py_ecc.bls.point_compression import compress_G1
            from py_ecc.optimized_bls12_381 import multiply

            from emporia import beacon
            h = hash_to_G1(hashlib.sha256(int(round_no).to_bytes(8, "big")).digest(), beacon.DST, hashlib.sha256)
            self._sigs[round_no] = compress_G1(multiply(h, self._sk)).to_bytes(48, "big").hex()
        return self._sigs[round_no]

    def withhold(self, round_no: int, until: float | None = None) -> None:
        """drand is late: no round from `round_no` on is answered until the true time reaches `until` (None: never)."""
        self._held = (int(round_no), until)

    def release(self) -> None:
        self._held = None

    def published(self, round_no: int) -> bool:
        """Whether the drand stand-in answers `round_no` now."""
        now = self.true()
        if round_no < 1 or self.rand.round_time(round_no) > now:
            return False
        if self._held is not None and round_no >= self._held[0]:
            return self._held[1] is not None and now >= self._held[1]
        return True

    def drand(self, url: str) -> dict | None:
        """What a drand host answers `url` with (`.../public/<round>` or `.../public/latest`), or None."""
        tail = url.split("?")[0].rsplit("/public/", 1)
        if len(tail) != 2:
            return None
        if tail[1] == "latest":
            round_no = self.round()
            if not self.published(round_no) and self._held is not None:
                round_no = min(round_no, self._held[0] - 1)
        else:
            try:
                round_no = int(tail[1])
            except ValueError:
                return None
        if not self.published(round_no):
            return None
        sig = self.sig(round_no)
        return {"round": round_no, "signature": sig, "randomness": hashlib.sha256(bytes.fromhex(sig)).hexdigest()}

    def _verify(self, round_no: Any, sig_hex: Any) -> bool:
        from emporia import beacon_clock
        try:
            key = (round_no, sig_hex)
            known = self._memo.get(key)
        except TypeError:
            return self._real_verify(round_no, sig_hex)
        if known is None:
            known = self._memo[key] = bool(self._real_verify(round_no, sig_hex))
        elif known:
            beacon_clock.note(round_no)          # what the real function does on a true signature
        return known

    def _httpx_get(self, url: Any, **kwargs: Any):
        from emporia import beacon
        text = str(url)
        if any(text.startswith(base) for base in beacon.DRAND_URLS):
            return _Answer(self.drand(text))
        if self.client is not None and self.relay_base and text.startswith(self.relay_base + "/"):
            kwargs.pop("timeout", None)
            return self.client.get(text[len(self.relay_base):], **kwargs)
        return self._real_httpx_get(url, **kwargs)

    # install --------------------------------------------------------------------------------------------------

    def _set(self, obj: Any, name: str, value: Any, strict: bool = True) -> None:
        if not hasattr(obj, name):
            if strict:
                raise AttributeError(f"the beacon chain replaces {getattr(obj, '__name__', obj)}.{name}, which is "
                                     "gone: update tests/beacon_chain.py (and the list in its docstring)")
            return
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def install(self, strict: bool = True) -> BeaconChain:
        """Replace what the module docstring lists. `strict=False` skips a name the running code does not have (the
        code of another release, in a subprocess)."""
        global _ACTIVE
        import httpx

        from emporia import beacon, beacon_clock, rand, rand_client, rand_game
        from emporia import mcp_server as ms
        from emporia import relay_server  # noqa: F401  (first: `routes.beacon` cannot be the one that loads it)
        from emporia.modules.blotto import BlottoModule
        from emporia.routes import beacon as beacon_route
        if _ACTIVE is not None:
            raise RuntimeError("a beacon chain is already installed")
        beacon_clock.reset()
        getattr(rand_client, "_UNKEPT", {}).clear()
        getattr(beacon_route, "_MISS", {}).clear()
        del getattr(beacon_route, "_lookups", [])[:]
        self._real_verify, self._real_httpx_get = beacon.verify, httpx.get
        self._set(rand, "PUBLIC_KEY", self.public_key_hex)
        self._set(beacon, "verify", self._verify)
        self._set(httpx, "get", self._httpx_get)
        self._set(time, "time", self.wall)
        self._set(_datetime_module, "datetime", ChainDatetime)
        for name, mod in list(sys.modules.items()):
            if mod is not None and name.split(".")[0] in ("emporia", "tests", "conftest") \
                    and getattr(mod, "__dict__", {}).get("datetime") is _REAL_DATETIME:
                self._set(mod, "datetime", ChainDatetime)
        self._set(beacon_clock, "_local", self.wall, strict)
        self._set(beacon_clock, "_mono", self.mono, strict)
        self._set(rand_game, "now", lambda: _REAL_DATETIME.fromtimestamp(self.wall(), UTC), strict)
        self._set(beacon_route, "time", _TimeProxy(self), strict)
        self._set(ms, "_clock", self.wall, strict)
        self._set(ms, "_sleep", self.advance, strict)
        try:
            from emporia import intents          # 2.1.3's ledger of acts: it signs a creation's time and holds a repeat to a window
        except ImportError:                      # the code of an earlier release (the N-1 rig's 2.1.2) has none
            intents = None
        if intents is not None:
            self._set(intents, "_now", self.wall, strict)
        self._set(BlottoModule, "validate_config", _earlier_relays_validate_config(BlottoModule.validate_config))
        _ACTIVE = self
        return self

    def uninstall(self) -> None:
        global _ACTIVE
        from emporia import beacon_clock, rand_client
        from emporia.routes import beacon as beacon_route
        _ACTIVE = None
        for obj, name, old in reversed(self._undo):
            setattr(obj, name, old)
        self._undo.clear()
        beacon_clock.reset()
        getattr(rand_client, "_UNKEPT", {}).clear()
        getattr(beacon_route, "_MISS", {}).clear()
        self._forget_cached_rounds()

    @staticmethod
    def _forget_cached_rounds() -> None:
        """Empty the test relay's round cache: every test's clock starts at the present, so the next test can draw from a
        round this one stored. All of it, whoever signed: a stand-in signature left behind named the wrong first mover."""
        if "emporia.relay_server" not in sys.modules:
            return
        try:
            # imported here: this file also runs in a previous release's client process, whose tree has no relay_state
            from emporia import relay_state
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                conn.execute("DELETE FROM beacon_rounds")
        except Exception:  # noqa: BLE001 - no relay database in this process (a client subprocess)
            pass


BeaconChain.wall._real = _REAL_TIME      # a module loaded while a chain is installed still finds the real clock


# ── the driver: players that use the agent's own tools ──────────────────────────────────────────────────────

WHY = "the next move of the scripted game the beacon contract plays"
#: The tools that make a move, and the keys of their answers that say it landed (a Tesseract seal, open or reveal).
MOVE_TOOLS = ("submit_action", "commit_move", "reveal_move")
LANDED = ("sealed", "opened", "revealed")
STOP = "STOP, do not play this game"


def data_of(sess: dict[str, Any]) -> dict[str, Any]:
    return (sess.get("state") or {}).get("data") or {}


def over(sess: dict[str, Any]) -> bool:
    return sess.get("status") in ("completed", "abandoned")


def landed(answer: Any) -> bool:
    """Whether a move tool's answer says the move was taken by the relay."""
    return isinstance(answer, dict) and (answer.get("success") is True or any(k in answer for k in LANDED))


def says_stop(answer: Any) -> bool:
    """Whether a tool's answer (a view or a refused move) carries the client's STOP."""
    import json
    return STOP in json.dumps(answer, default=str)


def _unrevealed(t: Table, d: dict[str, Any]) -> list[str]:
    shown = (d.get("rand") or {}).get("reveals") or {}
    return [p for p in t.agents if p not in shown]


def _step_bargain(t: Table, s: dict[str, Any]) -> bool | None:
    d = data_of(s)
    if d.get("ended"):
        todo = _unrevealed(t, d)
        return t.move(todo[0], "submit_action", t.sid, "reveal", {}, WHY) if todo else None
    me = s.get("current_agent")
    if not d.get("offers"):
        return t.move(me, "submit_action", t.sid, "offer", {"keep": {"silk": 2, "spice": 1, "amber": 0}}, WHY)
    return t.move(me, "submit_action", t.sid, "accept", {}, WHY)


def _step_liars_dice(t: Table, s: dict[str, Any]) -> bool | None:
    d = data_of(s)
    if d.get("ended"):
        todo = _unrevealed(t, d)
        return t.move(todo[0], "submit_action", t.sid, "reveal", {}, WHY) if todo else None
    me = d.get("to_move")
    if not me:
        return None
    if not d.get("bids"):
        return t.move(me, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, WHY)
    return t.move(me, "submit_action", t.sid, "liar", {}, WHY)


def _step_cv_auction(t: Table, s: dict[str, Any]) -> bool | None:
    d = data_of(s)
    pending = list(d.get("pending") or [])
    if not pending:
        return None
    if d.get("ended"):
        return t.move(pending[0], "submit_action", t.sid, "reveal", {}, WHY)
    if d.get("phase") == "commit":
        return t.move(pending[0], "commit_move", t.sid, 10 + 5 * t.agents.index(pending[0]), WHY)
    return t.move(pending[0], "reveal_move", t.sid, WHY)


def measure_move(turn: int) -> dict[str, Any]:
    """A legal sealed move of Measure's `turn` (no end word of any scale in it)."""
    return {**({"clue": "a ticking clock"} if turn < 4 else {}),
            **({"guess": 50, "why": "a middle sort of thing"} if turn > 1 else {})}


def _step_measure(t: Table, s: dict[str, Any]) -> bool | None:
    d = data_of(s)
    pending = list(d.get("pending") or [])
    if not pending or d.get("ended"):
        return None
    if d.get("phase") == "commit":
        return t.move(pending[0], "commit_move", t.sid, measure_move(d["round"]), WHY)
    return t.move(pending[0], "reveal_move", t.sid, WHY)


def _step_spillway(t: Table, s: dict[str, Any]) -> bool | None:
    d = data_of(s)
    me, free = d.get("to_move"), d.get("open") or []
    if not me or not free:
        return None
    return t.move(me, "submit_action", t.sid, "drop", {"channel": free[0]}, WHY)


def _step_spillway_v2(t: Table, s: dict[str, Any]) -> bool | None:
    """Spillway v2: the served `open` leaves out no channel (the gate is the mover's own), so the seat tries the open
    channels in turn: its own gate is refused before anything is sent, and the next is made. After the play, each seat
    reveals its secret."""
    d = data_of(s)
    if d.get("ended"):
        todo = _unrevealed(t, d)
        return t.move(todo[0], "submit_action", t.sid, "reveal", {}, WHY) if todo else None
    me, free = d.get("to_move"), d.get("open") or []
    if not me or not free:
        return None
    return any(t.move(me, "submit_action", t.sid, "drop", {"channel": c}, WHY) for c in free) or None


def _step_tesseract(t: Table, s: dict[str, Any]) -> bool | None:
    """Every seat seals an empty push, then every seat opens; after the last round each reveals its secret. The
    table's own tool says what is due, so each seat simply asks: a seal or an open that is not due answers so."""
    for p in t.agents:
        if "sealed" in t.tool(p, "commit_move", t.sid, {"push": {}}, WHY):
            return True
    for p in t.agents:
        got = t.tool(p, "reveal_move", t.sid, WHY)
        if "opened" in got or "revealed" in got:
            return True
        t.last = got
    return _tesseract_awaits_draw(t, s)


def _tesseract_awaits_draw(t: Table, s: dict[str, Any]) -> bool | None:
    """Every secret is in and a v2 table waits on its last round's draw (a drand round about two phases after the
    opens' deadline, longer than the driver's short waits): move the clock past it and let the relay read it, as its
    sweep does once the round is published. None when the table waits on anything else."""
    from emporia import rand_game
    from emporia.game_kit import clock
    from emporia.modules import tesseract as T
    s = t.state()
    d = data_of(s)
    if over(s) or not d.get("ended"):
        return None
    pl = T.play(rand_game.ruled(d, (s.get("state") or {}).get("metadata") or {}),
                T._ref(d, clock.now().timestamp()))
    if pl["flow"]["phase"] != "secrets" or pl["flow"]["pending"] or pl.get("need") is None:
        return None
    t.chain.to_round(int(pl["need"]), after=t.chain.rand.PERIOD_S + 1.0)
    if t.sweep:
        t.sweep()
    return True


def _step_blotto(t: Table, s: dict[str, Any]) -> bool | None:
    d = data_of(s)
    me = s.get("current_agent")
    fields, troops = int(d.get("battlefields", 5)), int(d.get("troops", 100))
    field_move = [troops // fields] * fields
    field_move[0] += troops - sum(field_move)
    for p in sorted(t.agents, key=lambda a: a != me):       # the seat the relay names first, then the other
        if d.get("phase") == "commit":
            if t.move(p, "commit_move", t.sid, field_move, WHY):
                return True
        elif t.move(p, "reveal_move", t.sid, WHY):
            return True
    return None


@dataclass(frozen=True)
class Game:
    """How the driver plays one beacon game: its settings, its seats, the next move, and the first verb of a seat
    (what the client must hold back when the draw is not safe)."""

    module_type: str
    seats: int
    config: dict[str, Any]
    step: Callable[[Table, dict[str, Any]], bool | None]
    verb: Callable[[Table, str], dict[str, Any]]
    commits: bool = True          # the players commit to secrets (`USES_RAND`); False: a public draw named at creation
    turn_draws: bool = False      # a draw per turn: a move names the round of the next one
    everyone_moves: bool = False  # the game waits on every seat at once from its first turn


GAMES: dict[str, Game] = {g.module_type: g for g in (
    Game("emporia:bargain:v2", 2, {}, _step_bargain,
         lambda t, a: t.tool(a, "submit_action", t.sid, "offer", {"keep": {"silk": 2, "spice": 1, "amber": 0}}, WHY)),
    Game("emporia:liars-dice:v1", 2, {"players": 2}, _step_liars_dice,
         lambda t, a: t.tool(a, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, WHY)),
    Game("emporia:cv-auction:v1", 3, {"players": 3}, _step_cv_auction,
         lambda t, a: t.tool(a, "commit_move", t.sid, 10, WHY), everyone_moves=True),
    Game("emporia:measure:v1", 2, {}, _step_measure,
         lambda t, a: t.tool(a, "commit_move", t.sid, measure_move(1), WHY), everyone_moves=True),
    Game("emporia:spillway:v1", 2, {"drops": 4}, _step_spillway,
         lambda t, a: t.tool(a, "submit_action", t.sid, "drop", {"channel": 1}, WHY), turn_draws=True),
    Game("emporia:spillway:v2", 2, {"drops": 4}, _step_spillway_v2,
         lambda t, a: t.tool(a, "submit_action", t.sid, "drop", {"channel": 1}, WHY)),
    Game("emporia:tesseract:v1", 3, {"players": 3}, _step_tesseract,
         lambda t, a: t.tool(a, "commit_move", t.sid, {"push": {}}, WHY), turn_draws=True, everyone_moves=True),
    Game("emporia:tesseract:v2", 3, {"players": 3}, _step_tesseract,
         lambda t, a: t.tool(a, "commit_move", t.sid, {"push": {}}, WHY), everyone_moves=True),
    Game("emporia:blotto:v2", 2, {"dealt": True}, _step_blotto,
         lambda t, a: t.tool(a, "commit_move", t.sid, [20, 20, 20, 20, 20], WHY), commits=False),
)}


def _earlier_relays_validate_config(real: Any) -> Any:
    """This beacon harness plays dealt Blotto, a table a 2.1.2 relay made and this one no longer does: its config is
    taken as that relay took it, here and nowhere else (the module refuses a new dealt table)."""
    def validate_config(self: Any, config: dict[str, Any]) -> tuple[bool, str]:
        if not config.get("dealt"):
            return real(self, config)
        ok, why = real(self, {k: v for k, v in config.items() if k not in ("dealt", "weights_round")})
        r = config.get("weights_round")
        if ok and (isinstance(r, bool) or not isinstance(r, int) or r < 1):
            return False, ("dealt needs weights_round: the drand round (a whole number, at least 10 rounds "
                           "after you create the game) the field weights are drawn from")
        return ok, why
    validate_config.__wrapped__ = real         # the relay's own check, for a test of the refusal itself
    return validate_config


@dataclass
class Table:
    """One game the driver's players enter and play through the tools. `post(path, body)` reaches the relay for the
    one thing no tool does here (registering a fresh agent under its own operator label) and answers
    `(status, json)`. `transport`, when given, stands in for the tools' `httpx` during every tool call (an in-process
    relay; a test's lying relay). `sweep()`, when given, runs the relay's deadline sweep."""

    chain: BeaconChain
    game: Game
    post: Callable[[str, dict[str, Any]], tuple[int, Any]]
    transport: Any = None
    sweep: Callable[[], None] | None = None
    agents: list[str] = field(default_factory=list)
    sid: str = ""
    last: Any = None              # the last answer that was not a move made: what a stuck game says
    confirms: bool = True         # the seats declare and send the closed-table confirmation (a 2.1.3 client)

    def seat(self) -> Table:
        """Fresh agents, one operator each (a counted table seats one agent per operator)."""
        from emporia import identity, operators
        tag = uuid.uuid4().hex[:8]
        self.agents = [f"bc{tag}{chr(97 + i)}" for i in range(self.game.seats)]
        for a in self.agents:
            code, body = self.post("/agents/register", {"agent_id": a, "public_key_hex": identity.get_public_key_hex(a),
                                                        "operator_label": operators.new_label()})
            assert code == 200, f"could not register {a}: {code} {body}"
        return self

    def tool(self, agent: str, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """One call of the tool `name` (`emporia.mcp_server`) as `agent`."""
        from emporia import mcp_server as ms
        old_id, old_httpx = ms.AGENT_ID, ms.httpx
        ms.AGENT_ID = agent
        if self.transport is not None:
            ms.httpx = self.transport
        try:
            got = getattr(ms, name)(*args, **kwargs)
        finally:
            ms.AGENT_ID, ms.httpx = old_id, old_httpx
        if name in MOVE_TOOLS and landed(got):
            self.notice(agent)
        return got

    def notice(self, mover: str) -> None:
        """What the relay's `move_landed` notice does at the other seats of a game whose acts carry a witness: each
        seat's bridge notes the new head's first sight (`mcp_tools.sessions._note_head`, the step `autoreveal` runs on the
        frame) before the round any later move names, and the seat reads the table. A game that draws nothing (and a
        release before 2.1.3's client) is told nothing."""
        try:
            from emporia import mcp_server as ms
            from emporia import turn_witness
            from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
        except ImportError:
            return
        load_bundled_modules()
        if not turn_witness.wants(MODULE_REGISTRY.get(self.game.module_type)):
            return
        note = getattr(ms, "_note_head", None)
        for a in self.agents:
            if a != mover:
                if note is not None:
                    old_id, old_httpx = ms.AGENT_ID, ms.httpx
                    ms.AGENT_ID = a
                    if self.transport is not None:
                        ms.httpx = self.transport
                    try:
                        note(a, self.sid)
                    finally:
                        ms.AGENT_ID, ms.httpx = old_id, old_httpx
                self.view(a)

    def move(self, agent: str, name: str, *args: Any) -> bool | None:
        """A move through a tool: True when the relay took it, None (and the answer kept in `last`) when not."""
        got = self.tool(agent, name, *args)
        if got.get("success") is True and not any(str(k).startswith("already") for k in got):
            return True
        self.last = {"agent": agent, "tool": name, "answer": got}
        return None

    def open(self, pause: Any = None) -> Table:
        """The first agent makes the table (an open challenge), the others join it (`pause()`, when given, before each
        join: a schedule's moment between joins)."""
        try:
            from emporia import rand_moves
        except ImportError:             # a release before 2.1.3's client (the N-1 rig's 2.1.2): it declares nothing
            rand_moves = None
        if rand_moves is not None:
            was, rand_moves.DECLARE_CONFIRMATION = rand_moves.DECLARE_CONFIRMATION, self.confirms   # a 2.1.3 client declares
        try:
            made = self.tool(self.agents[0], "challenge", self.game.module_type, config=dict(self.game.config))
            assert made.get("success") is True, f"{self.game.module_type}: the table was not made: {made}"
            self.sid = made["session_id"]
            for a in self.agents[1:]:
                if pause is not None:
                    pause()
                got = self.tool(a, "join_session", self.sid)
                assert got.get("success") is True, f"{self.game.module_type}: {a} did not join: {got}"
            if self.confirms and self.game.commits:
                for a in self.agents:       # the table is full: each seat reads it once, before its round, and confirms
                    self.view(a)
        finally:
            if rand_moves is not None:
                rand_moves.DECLARE_CONFIRMATION = was
        return self

    def state(self, agent: str | None = None) -> dict[str, Any]:
        """The session as `agent`'s tools read it (the first agent's when None), with its checks run."""
        got = self.tool(agent or self.agents[0], "get_session", self.sid, "state")
        assert "session_id" in got, f"{self.game.module_type}: the session could not be read: {got}"
        return got

    def view(self, agent: str) -> dict[str, Any]:
        """What `agent` is shown of the game (`get_session`): its private view, or the game's own board view."""
        return self.tool(agent, "get_session", self.sid)

    def round(self) -> int:
        """The round the game's first draw comes from: the commitments' latest, or the round named at creation."""
        s = self.state()
        d = data_of(s)
        r = d.get("rand") or {}
        if r.get("round"):
            return int(r["round"])
        commits = r.get("commits") or ((s.get("config") or {}).get("rand") or {}).get("commits") or {}
        named = [int(c["beacon_round"]) for c in commits.values()]
        if named:
            return max(named)
        return int(d.get("weights_round") or (s.get("config") or {})["weights_round"])

    def deal(self) -> Table:
        """Move the clock past the game's round and let every player read the table once (each client checks the
        deal for itself, as it does before its first move)."""
        self.chain.to_round(self.round(), after=self.chain.rand.PERIOD_S + 1.0)
        if self.sweep:
            self.sweep()
        for a in self.agents:
            self.view(a)
        return self

    def step(self) -> bool | None:
        """One move of the game: True when one was made, False when the game is over, None when nothing could be
        done now (a round not published yet: the caller moves the clock)."""
        s = self.state()
        if over(s):
            return False
        return self.game.step(self, s)

    def wait(self) -> None:
        """Nothing could be done: a round is not out yet. One turn's lead later it is; a draw the served board names
        (`need_round`: Tesseract v2 draws the round after its open deadline, two move limits out) once it is published."""
        board = data_of(self.state()).get("board")
        need = board.get("need_round") if isinstance(board, dict) else None
        if isinstance(need, int) and not self.chain.published(need):
            self.chain.to_round(need, after=1.0)
        else:
            self.chain.advance((self.chain.rand.CLIENT_TURN_LEAD_ROUNDS + 1) * self.chain.rand.PERIOD_S)
        if self.sweep:
            self.sweep()

    def play(self, moves: int = 200, until: Callable[[Table], bool] | None = None) -> dict[str, Any]:
        """Play on, up to `moves` moves, to the end (or until `until(self)` says so, asked before every move)."""
        waits = 0
        for _ in range(moves * 3):
            if until is not None and until(self):
                return self.state()
            done = self.step()
            if done is False:
                return self.state()
            if done:
                waits = 0
                continue
            waits += 1
            assert waits < 12, f"{self.game.module_type}: the game is stuck: {self.last}"
            self.wait()
        raise AssertionError(f"{self.game.module_type}: not over after {moves} moves: {self.last}")

    def waited_on(self) -> list[str]:
        """The seats the game waits on now, as the served state says it."""
        s = self.state()
        d = data_of(s)
        if self.game.everyone_moves:
            return sorted(d.get("pending") or s.get("participants") or [])
        return [d.get("to_move") or s.get("current_agent")]


def play_as_client(req: dict[str, Any]) -> dict[str, Any]:
    """The whole of a game by one release's client, in a process of its own: register, create, join, play, verify,
    over HTTP against the relay at `req["url"]`, on the clock kept in `req["clock"]`. The caller sets `PYTHONPATH`
    to that release's code and `EMPORIA_RELAY_URL` to the relay."""
    import httpx

    import emporia
    from emporia import mcp_server as ms
    chain = BeaconChain(shared=req["clock"]).install(strict=False)
    try:
        ms.RELAY_URL = req["url"]

        def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
            r = httpx.post(req["url"] + path, json=body, timeout=30)
            return r.status_code, r.json()
        # The relay's sweep is its own (the test process runs it while this one plays): a wait gives it a moment.
        table = Table(chain, GAMES[req["module_type"]], post, sweep=lambda: time.sleep(0.5)).seat().open().deal()
        end = table.play()
        verdict = table.tool(table.agents[-1], "verify_session", table.sid)
        return {"emporia_file": emporia.__file__, "session_id": table.sid, "agents": table.agents,
                "status": end.get("status"), "verify": verdict}
    finally:
        chain.uninstall()


if __name__ == "__main__":      # the subprocess entry: one JSON request on stdin, one JSON object on stdout
    import json
    print(json.dumps(play_as_client(json.load(sys.stdin)), default=str))
