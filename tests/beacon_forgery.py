"""The tools of the beacon test package (2.1.3): a consistent forger, three readers, and the walkers of a record.

Used by `tests/test_beacon_forger.py`, `tests/test_beacon_metamorphic.py` and `tests/test_beacon_properties.py`. Every
game they play runs under the real round rules on the test beacon (`tests/beacon_chain.py`).

The three readers of a finished game, as a relay's client has them:

* `verify_game` (`emporia.verify`), on the record `verify_session` fetches (the session, its signed log, the players'
  keys, the relay's verdict);
* `verify_line` (`emporia.game_export`), on the exported line of the same game;
* `scripts/verify_beacon.py`, run offline on the same session and log.

Each answers one of `ok`, `unverified`, `fail`; a reader that raised answers `raised` and the script that could not
read the game `unreadable`.

The consistent forger (`forge`) is the strongest a relay can be without a player's key. It changes one field the red
team lists (docs/beacon-spec.md, B-ZERO-1) in the record AND in the exported line, then recomputes everything a relay
can recompute from it: the published result (the game's own `is_terminal` on the forged state), the hands, the
published rounds of a Tesseract table, the board of a Spillway game, the field weights of dealt Blotto; it copies the
commitments to every place the record keeps them, re-chains the signed log and signs the referee result with the relay's
own key. What it cannot do is what only a player can: sign a commitment, a seat, a join or a move.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import _stable_of

from emporia import game_export, identity, rand, rand_confirm, turn_witness, wire
from emporia.game_kit import leavers
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, SessionState, load_bundled_modules
from emporia.verify import _without_times, verify_game
from tests import beacon_chain as BC
from tests import test_beacon_contract as C
from tests import test_n1_matrix as n1
from tests.helpers.records import rechain, resign_move

ROOT = Path(__file__).resolve().parents[1]
BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
SPILLWAY, TESSERACT, BLOTTO = "emporia:spillway:v1", "emporia:tesseract:v1", "emporia:blotto:v2"
SPILLWAY2 = "emporia:spillway:v2"
SPILLWAYS = (SPILLWAY, SPILLWAY2)
#: Tesseract v2: seals and opens name no round, the rules fix every deadline and draw (`tesseract.round_deadlines`)
TESSERACT2 = "emporia:tesseract:v2"
TESS = (TESSERACT, TESSERACT2)
MEASURE = "emporia:measure:v1"
GAMES = tuple(BC.GAMES)
HANDS = (DICE, BARGAIN, AUCTION)

OK, UNVERIFIED, FAIL = "ok", "unverified", "fail"
RAISED, UNREADABLE = "raised", "unreadable"
READERS = ("game", "line", "script")


def jn(value: Any) -> Any:
    """`value` as JSON gives it back: no tuples, string keys (what a stored state holds)."""
    return json.loads(json.dumps(value))


def module_of(module_type: str):
    load_bundled_modules()
    return MODULE_REGISTRY[module_type]()


# ── one memory of true answers across tests ─────────────────────────────────────────────────────────────────

#: (round, signature) -> whether it is the test chain's. One pairing check costs 0.2 s; every chain of every test signs
#: with the same key, so what one test learned another may keep.
_MEMO: dict[Any, bool] = {}


@pytest.fixture
def warm(beacon_chain):
    """The test beacon, with the pairing answers earlier tests of this process already learned."""
    beacon_chain._memo.update(_MEMO)
    yield beacon_chain
    _MEMO.update(beacon_chain._memo)


@pytest.fixture
def relay(warm):
    return C.Relay(warm)


# ── a game played once, honestly ────────────────────────────────────────────────────────────────────────────


@dataclass
class Played:
    """One honest finished game, as the three readers are given it."""

    module_type: str
    sid: str
    agents: list[str]
    record: dict[str, Any]            # verify_game(**record)
    line: dict[str, Any] | None       # the exported line (None: the relay did not export it)
    docs: dict[str, dict[str, Any]]   # GET /agents/<name>, for the script's keys

    def fresh(self) -> Played:
        return copy.deepcopy(self)


def played_from(relay: C.Relay, t: BC.Table) -> Played:
    """The record, the exported line and the players' public documents of a table that is over."""
    hdr = {"x-emporia-agent-id": t.agents[0]}
    return Played(t.game.module_type, t.sid, list(t.agents), n1._record(relay.client, t.sid, t.agents),
                  n1._exported_line(relay.client, t.game.module_type, t.sid),
                  {a: relay.client.get(f"/agents/{a}", headers=hdr).json() for a in t.agents})


_CACHE: dict[str, Played] = {}


def honest(relay: C.Relay, module_type: str) -> Played:
    """An honest table of `module_type` played to its end (once per process), as a copy the caller may change."""
    if module_type not in _CACHE:
        t = relay.table(BC.GAMES[module_type]).open().deal()
        assert t.play()["status"] == "completed", f"{module_type}: the honest table did not finish"
        _CACHE[module_type] = played_from(relay, t)
        assert _CACHE[module_type].line is not None, f"{module_type}: the finished public game is not exported"
    return _CACHE[module_type].fresh()


# ── the three readers ───────────────────────────────────────────────────────────────────────────────────────

_SCRIPT = None


def script_module():
    global _SCRIPT
    if _SCRIPT is None:
        spec = importlib.util.spec_from_file_location("emporia_verify_beacon_forger", ROOT / "scripts" / "verify_beacon.py")
        _SCRIPT = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_SCRIPT)
    return _SCRIPT


@dataclass
class Reading:
    verdict: str
    why: str = ""


def _why(report: dict[str, Any]) -> str:
    return "; ".join(f"{f['check']}: {f['detail']}" for f in report["findings"] if f["status"] != "ok")[:1800]


def read_game(record: dict[str, Any]) -> Reading:
    try:
        report = verify_game(**record)
    except Exception as exc:  # noqa: BLE001 - a record the checker cannot read is a finding of this suite
        return Reading(RAISED, f"{type(exc).__name__}: {exc}")
    return Reading(report["verdict"], _why(report))


def read_line(line: dict[str, Any] | None) -> Reading:
    if line is None:
        return Reading(UNREADABLE, "no exported line")
    key = (line.get("referee") or {}).get("relay_public_key") if isinstance(line, dict) else None
    try:
        report = game_export.verify_line(line, key)
    except Exception as exc:  # noqa: BLE001
        return Reading(RAISED, f"{type(exc).__name__}: {exc}")
    return Reading(report["verdict"], _why(report))


_EXIT = {0: OK, 1: FAIL, 3: UNVERIFIED, 2: UNREADABLE}


def read_script(sid: str, session: dict[str, Any], log: list[dict[str, Any]], docs: dict[str, dict[str, Any]],
                monkeypatch, capsys, tail: int = 600, extra: tuple[str, ...] = (), offline: bool = True) -> Reading:
    """`scripts/verify_beacon.py --offline` on `session` and its signed `log`, with the players' documents `docs`.
    `extra`: more arguments for the script (`--receipts FILE`). `offline` False: the script asks drand itself too."""
    mod = script_module()

    def get_json(url: str) -> dict[str, Any]:
        if url.endswith("/audit"):
            return {"chain": copy.deepcopy(log)}
        if "/agents/" in url:
            name = url.rsplit("/", 1)[1]
            if name not in docs:
                raise OSError("not served")
            return copy.deepcopy(docs[name])
        return copy.deepcopy(session)

    monkeypatch.setattr(mod, "get_json", get_json)
    capsys.readouterr()
    try:
        code = mod.main([sid, "--relay", "http://relay.invalid", *(("--offline",) if offline else ()), *extra])
    except Exception as exc:  # noqa: BLE001
        capsys.readouterr()
        return Reading(RAISED, f"{type(exc).__name__}: {exc}")
    out = capsys.readouterr()
    return Reading(_EXIT.get(code, f"exit {code}"), (out.out + out.err)[-tail:])


def read_all(record: dict[str, Any], line: dict[str, Any] | None, played: Played, monkeypatch, capsys) -> dict[str, Reading]:
    return {"game": read_game(record), "line": read_line(line),
            "script": read_script(played.sid, record["session"], record["log"], played.docs, monkeypatch, capsys)}


# ── the log's hash chain and the referee, which a relay can remake ──────────────────────────────────────────


def resign_referee(line: dict[str, Any]) -> None:
    """The referee result of an exported line, signed again by the relay's own key over the line's own result."""
    body = game_export.referee_body(line["session_id"], str(line["module"]), line["result"])
    line["referee"] = {"body": body, "relay_public_key": identity.get_relay_public_key_hex(),
                       "signature": identity.sign_raw_relay(game_export.referee_bytes(body))}


def shifted(at: str, seconds: float) -> str:
    return datetime.fromtimestamp(rand.to_ts(at) + seconds, UTC).isoformat()


# ── the forger ──────────────────────────────────────────────────────────────────────────────────────────────


class Cannot(Exception):
    """The game has no such field: the case is skipped with the reason."""


class Side:
    """One copy of a finished game that a field is forged in: the fetched record, or the exported line. What each has
    is reached by the same names (`data`, `config`, `results`, `log`, `commits`, `joins`, `players`)."""

    def __init__(self, f: Forge, kind: str) -> None:
        self.f, self.kind = f, kind
        if kind == "record":
            self.session = f.rec["session"]
            self.state, self.config, self.log = self.session["state"], self.session["config"], f.rec["log"]
            self.creation = self.session.get("creation") or {}
            self.results = [(r, full) for r, full in ((self.session.get("outcome"), True), (f.rec["relay_verdict"], False))
                            if isinstance(r, dict)]
            self.commits = ((self.config.get("rand") or {}).get("commits"))
        else:
            self.session = None
            self.state, self.config, self.log = f.line["final_state"], f.line["config"], f.line["moves"]
            self.creation = f.line.get("creation") or {}
            self.results = [(f.line["result"], True)]
            self.commits = (self.state["data"].get("rand") or {}).get("commits")
        self.honest_state = copy.deepcopy(self.state)
        self.honest_log = copy.deepcopy(self.log)

    @property
    def data(self) -> dict[str, Any]:
        return self.state["data"]

    @property
    def joins(self) -> dict[str, Any]:
        return self.creation.get("joins") or {}

    def players(self) -> list[str]:
        if self.kind == "record":
            return list(self.session["participants"])
        return [s["agent_id"] for s in sorted(self.f.line["seats"], key=lambda s: s["seat"])]

    def drop_player(self, name: str) -> None:
        if self.kind == "record":
            self.session["participants"] = [p for p in self.session["participants"] if p != name]
        else:
            self.f.line["seats"] = [s for s in self.f.line["seats"] if s["agent_id"] != name]

    def session_like(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.kind == "record":
            return {**self.session, "state": state or self.state}
        line = self.f.line
        return {"session_id": line["session_id"], "module_type": line["module"], "participants": self.players(),
                "status": line.get("status", "completed"), "config": self.config, "state": state or self.state,
                "creation": line.get("creation") or {}, "payment_rules": {"signed_terms": line.get("signed_terms")}}

    def log_entry(self, action: str, who: str | None = None, pred: Callable[[dict[str, Any]], bool] | None = None):
        for e in self.log:
            if not e.get("genesis") and e.get("action") == action and (who is None or e.get("sender") == who) \
                    and (pred is None or pred(e)):
                return e
        raise Cannot(f"the signed log holds no {action} to change")

    # what a relay does once the field is changed -----------------------------------------------------------

    def sync(self) -> None:
        """The commitments in every place the record keeps them (the signed copy, the state's copy, the exported rand)."""
        r = self.data.get("rand")
        if self.commits is not None and isinstance(r, dict):
            r["commits"] = copy.deepcopy(self.commits)
            if self.kind == "line":
                cfg = self.config.get("rand")
                if isinstance(cfg, dict) and "commits" in cfg:
                    cfg["commits"] = copy.deepcopy(self.commits)
        if self.kind == "line" and self.f.line.get("rand") is not None:
            self.f.line["rand"] = copy.deepcopy(self.data.get("rand"))

    def derive(self) -> None:
        """What the game stores that is computed from what the field changed, computed again from the forged state."""
        fn = {TESSERACT: _derive_tesseract, TESSERACT2: _derive_tesseract, SPILLWAY: _derive_spillway, SPILLWAY2: _derive_spillway,
          BLOTTO: _derive_blotto, MEASURE: _derive_measure}.get(self.f.module_type)
        if fn is None:
            return
        try:
            fn(self)
        except Exception:  # noqa: BLE001 - a state the game cannot recompute stays as the forger left it (inconsistent)
            return

    def recompute_results(self) -> None:
        """The published result: the game's own `is_terminal` on the forged state, where it differs from the honest one."""
        module = self.f.module
        try:
            _, old = module.is_terminal(SessionState.from_dict(copy.deepcopy(self.honest_state)))
            over, new = module.is_terminal(SessionState.from_dict(copy.deepcopy(self.state)))
        except Exception:  # noqa: BLE001
            return
        if not over:
            return
        old, new = jn(old), jn(new)
        if old == new:
            return
        for target, full in self.results:
            for k in list(old):
                if k not in new and k in target:
                    del target[k]
            for k, v in new.items():
                if full or k in target:
                    target[k] = v


def _keep_times(new: Any, old: Any) -> Any:
    """`new` with the recorded times of `old` (a replay stamps its own clock, which is not the game's)."""
    if isinstance(new, dict) and isinstance(old, dict):
        return {k: (old[k] if (k == "at" or k.endswith("_at")) and k in old else _keep_times(v, old.get(k)))
                for k, v in new.items()}
    if isinstance(new, list) and isinstance(old, list) and len(new) == len(old):
        return [_keep_times(a, b) for a, b in zip(new, old, strict=True)]
    return new


def _replayed(module, session: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, Any]:
    state = module.replay_state(session)
    for e in log:
        if e.get("genesis") or e.get("action") not in module.REPLAY_ACTIONS:
            continue
        state = module.apply_action(state, SessionAction(agent_id=e.get("sender", ""), action_type=e["action"],
                                                         payload=e.get("payload", {}))).new_state
    return state.data


def _derive_spillway(side: Side) -> None:
    module = side.f.module
    old = _replayed(module, side.session_like(side.honest_state), side.honest_log)
    new = _replayed(module, side.session_like(), side.log)
    if jn(_without_times(new)) == jn(_without_times(old)):
        return
    merged = jn(_keep_times(jn(new), side.data))
    side.data.clear()
    side.data.update(merged)


_TESS_KEYS = ("pulses", "dark", "widths", "mix", "pushes")


def _tess_play(state: dict[str, Any]) -> dict[str, Any] | None:
    from emporia.modules import tesseract as T
    data = state["data"]
    pl = T.play(data, T.INF)
    if not pl.get("dealt"):
        return None
    return {"opening": jn(pl["opening"]),
            "epochs": {str(e["public"]["epoch"]): jn({k: e["public"][k] for k in _TESS_KEYS}) for e in pl["epochs"]},
            "targets": jn({p: list(t) for p, t in T._targets(data, pl).items()})}


def _derive_tesseract(side: Side) -> None:
    old, new = _tess_play(side.honest_state), _tess_play(side.state)
    if old is None or new is None:
        return
    published = side.data.get("published")
    if isinstance(published, dict):
        if old["opening"] != new["opening"] and "opening" in published:
            published["opening"] = new["opening"]
        for ep, rec in new["epochs"].items():
            if old["epochs"].get(ep) != rec and ep in published:
                published[ep].update({k: rec[k] for k in _TESS_KEYS if old["epochs"].get(ep, {}).get(k) != rec[k]})
    if old["targets"] != new["targets"] and "targets" in side.data:
        side.data["targets"] = new["targets"]


def _derive_blotto(side: Side) -> None:
    from emporia.modules import blotto
    data = side.data
    sig = (data.get("rand") or {}).get("beacon_sig")
    if not (data.get("dealt") and sig):
        return
    want = blotto.weights_from(data["rand"].get("scope", ""), data["battlefields"], bytes.fromhex(sig))
    if data.get("weights"):
        data["weights"] = want
    for h in data.get("history") or []:
        if isinstance(h, dict) and "weights" in h:
            h["weights"] = list(want)


def _derive_measure(side: Side) -> None:
    from emporia.modules import measure
    if "rounds" in side.data:
        side.data["rounds"] = measure.picture(side.data)


class Forge:
    """A finished honest game, changed in one field and made consistent again (see the module docstring)."""

    def __init__(self, played: Played, chain: BC.BeaconChain) -> None:
        self.chain = chain
        self.module_type = played.module_type
        self.module = module_of(played.module_type)
        self.sid = played.sid
        self.agents = list(played.agents)
        self.victim, self.first = self.agents[-1], self.agents[0]
        self.rec = copy.deepcopy(played.record)
        self.line = copy.deepcopy(played.line)
        self.sides = [Side(self, "record"), Side(self, "line")]

    def finish(self, derive: bool = True, results: bool = True) -> Forge:
        for s in self.sides:
            s.sync()
        for s in self.sides:
            if derive:
                s.derive()
            if results:
                s.recompute_results()
        rechain(self.rec["log"])
        rechain(self.line["moves"])
        resign_referee(self.line)
        return self


# ── the fields ──────────────────────────────────────────────────────────────────────────────────────────────

NO_COMMITS = "dealt Blotto's draw is public and named at creation: no player commits, so there is no commitment to forge"
NO_TURN = "no draw per turn: no move of this game names a round"
NO_REVEAL = "no secret is revealed in this game's record"


@dataclass(frozen=True)
class Field:
    """One field of the red team's list: how it is forged, what it needs, which readers must say `fail`."""

    name: str
    edit: Callable[[Forge], None]
    needs: Callable[[Forge], str] = lambda f: ""      # the reason this game cannot be forged in it, or ""
    readers: tuple[str, ...] = READERS
    derive: bool = True
    results: bool = True
    #: the verdict every reader must give a game forged in this field (`FAIL`, or `UNVERIFIED` where the field says so)
    says: Callable[[str], str] = lambda module_type: FAIL
    #: the words the witness reading (`beacon_game.witness_finding`) says it in, where the field is its rule's alone
    rule: str = ""


def _commits_needed(f: Forge) -> str:
    return "" if f.sides[0].commits else NO_COMMITS


def _commit_hash(f: Forge) -> None:
    for s in f.sides:
        c = s.commits[f.victim]
        c["hash"] = "5a" * 32 if c["hash"] != "5a" * 32 else "5b" * 32


def _commit_seat(f: Forge) -> None:
    for s in f.sides:
        s.commits[f.victim]["seat"] += 11


def _commit_round(f: Forge) -> None:
    for s in f.sides:
        commits = s.commits
        who = max(commits, key=lambda p: int(commits[p]["beacon_round"]))
        old = int(commits[who]["beacon_round"])
        new = old + 1
        commits[who]["beacon_round"] = new
        r = s.data["rand"]
        r["round"], r["beacon_sig"] = new, f.chain.sig(new)
        if isinstance(r.get("beacons"), dict):
            r["beacons"].pop(str(old), None)
            r["beacons"][str(new)] = r["beacon_sig"]


def _commit_at(f: Forge) -> None:
    for s in f.sides:
        c = s.commits[f.victim]
        c["at"] = shifted(c["at"], -600)


def _commit_seen_needed(f: Forge) -> str:
    return _commits_needed(f) or ("" if "seen" in f.sides[0].commits[f.victim] else "the commitments carry no signed set")


def _commit_seen(f: Forge) -> None:
    for s in f.sides:
        c = s.commits[f.victim]
        c["seen"] = "5a" * 32 if c["seen"] != "5a" * 32 else "5b" * 32


def _commit_stable_id(f: Forge) -> None:
    for s in f.sides:
        s.commits[f.victim]["stable_id"] = "0" * 64


def _join_needed(f: Forge) -> str:
    return "" if f.sides[0].joins.get(f.victim) else "the record carries no signed joins"


def _join_at(f: Forge) -> None:
    for s in f.sides:
        j = s.joins[f.victim]
        j["at"] = shifted(j["at"], -600)


def _reveal_needed(f: Forge) -> str:
    return "" if ((f.sides[0].data.get("rand") or {}).get("reveals") or {}).get(f.victim) else NO_REVEAL


def _measure_entry(s: Side, f: Forge, action: str, turn: int) -> dict[str, Any]:
    return s.log_entry(action, f.victim, lambda e: (e.get("payload") or {}).get("round") == turn)


def _measure_chain(f: Forge) -> None:
    """Other numbers for one player: a secret of the relay's choosing, its three links put wherever one is shown (the
    reveal, each opening), so the chain hashes through; only the player's signed commitment is to the old one."""
    from emporia.modules import measure
    links = [x.hex() for x in measure.chain(bytes.fromhex("5a" * 32))]
    for s in f.sides:
        s.data["rand"]["reveals"][f.victim]["s"] = links[0]
        for turn, link in enumerate(links, start=2):
            s.data["history"][turn - 1]["links"][f.victim] = link
            _measure_entry(s, f, "reveal", turn)["payload"]["link"] = link


def _reveal_secret(f: Forge) -> None:
    if f.module_type == MEASURE:
        return _measure_chain(f)
    for s in f.sides:
        rev = s.data["rand"]["reveals"][f.victim]
        rev["s"] = new = "5a" * 32 if rev["s"] != "5a" * 32 else "5b" * 32
        s.log_entry("reveal", f.victim, lambda e: "s" in (e.get("payload") or {}))["payload"]["s"] = new


def _reveal_dropped(f: Forge) -> None:
    for s in f.sides:
        del s.data["rand"]["reveals"][f.victim]
        if "reveal_by" in s.data:
            s.data["reveal_by"] = "2000-01-01T00:00:00+00:00"


def _sm_dice(f: Forge, s: Side) -> None:
    bid = s.data["bids"][0]
    bid["quantity"] += 1
    s.log_entry("bid")["payload"]["quantity"] = bid["quantity"]


def _sm_bargain(f: Forge, s: Side) -> None:
    from emporia.modules import bargain as B
    offer = s.data["offers"][0]
    by = offer["by"]
    other = next(a for a in offer["allocation"] if a != by)
    entry = s.log_entry("offer", by)
    keep = dict(entry["payload"]["keep"])
    good = next(g for g in sorted(keep) if keep[g] > 0)
    keep[good] -= 1
    entry["payload"]["keep"] = keep
    pool, vec = B._as_vec(s.data.get("pool") or B.POOL), B._as_vec(keep)
    offer["allocation"] = {by: B._as_dict(vec), other: B._as_dict(B.rest(pool, vec))}


def _sm_auction(f: Forge, s: Side) -> None:
    bid = s.data["revealed"][f.victim]
    s.data["revealed"][f.victim] = new = bid + 1 if bid < 300 else bid - 1
    s.log_entry("reveal", f.victim, lambda e: "s" not in (e.get("payload") or {}))["payload"]["move"] = new


def _sm_tesseract(f: Forge, s: Side) -> None:
    from emporia.modules import tesseract_core as core
    new = {"push": {core.channel_ids()[0]: 1}}
    s.data["opens"]["1"][f.victim]["move"] = new
    s.log_entry("open", f.victim, lambda e: str((e.get("payload") or {}).get("epoch")) == "1")["payload"]["move"] = new


def _sm_spillway(f: Forge, s: Side) -> None:
    m = s.data["moves"][0]
    m["channel"] = new = m["channel"] + 1 if m["channel"] < 6 else m["channel"] - 1
    s.log_entry("drop")["payload"]["channel"] = new


def _sm_blotto(f: Forge, s: Side) -> None:
    move = s.log_entry("reveal", f.victim)["payload"]["move"]
    move[0] += 1
    move[1] -= 1 if move[1] > 0 else -1


def _measure_move(s: Side, f: Forge, turn: int, change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """The victim's opened move of `turn` changed, in the state and in its logged opening alike; the logged entry."""
    move = s.data["history"][turn - 1]["moves"][f.victim]
    change(move)
    entry = _measure_entry(s, f, "reveal", turn)
    entry["payload"]["move"] = dict(move)
    return entry


def _other_guess(move: dict[str, Any]) -> None:
    move["guess"] = 1 if move["guess"] > 50 else 100       # the gap to the other's number, the one thing a round shows


def _sm_measure(f: Forge, s: Side) -> None:
    _measure_move(s, f, 4, _other_guess)


def _stored_move(f: Forge) -> None:
    fn = {DICE: _sm_dice, BARGAIN: _sm_bargain, AUCTION: _sm_auction, TESSERACT: _sm_tesseract, TESSERACT2: _sm_tesseract,
          SPILLWAY: _sm_spillway, SPILLWAY2: _sm_spillway, BLOTTO: _sm_blotto, MEASURE: _sm_measure}[f.module_type]
    for s in f.sides:
        fn(f, s)


def _measure_needed(f: Forge) -> str:
    return "" if f.module_type == MEASURE else "only Measure has a clue, a why and a chain of numbers"


def _stored_clue(f: Forge) -> None:
    """The last clue reworded: what the other player's last guess was an answer to."""
    for s in f.sides:
        _measure_move(s, f, 3, lambda m: m.update(clue="a flood over the roofs"))


def _stored_why(f: Forge) -> None:
    for s in f.sides:
        _measure_move(s, f, 4, lambda m: m.update(why="words the player never wrote"))


def _stored_link(f: Forge) -> None:
    """The number shown for the last round changed alone: a link that does not hash to the one before it."""
    for s in f.sides:
        s.data["history"][3]["links"][f.victim] = "5a" * 32
        _measure_entry(s, f, "reveal", 4)["payload"]["link"] = "5a" * 32


def _state_lists(f: Forge) -> None:
    """The lists the state says the scales and places were drawn from: other lists, other draws."""
    for s in f.sides:
        s.data["lists"] = "5a" * 32


def _opening_resigned_needed(f: Forge) -> str:
    if reason := _measure_needed(f):
        return reason
    acts = moves_of(f.sides[0])
    assert acts[-1]["sender"] == f.victim and acts[-1]["action"] == "reveal", "the victim's opening is not the last act"
    return ""


def _opening_resigned(f: Forge) -> None:
    """The relay with ONE player's key: the game's last act, that player's opening of its last guess, made another guess
    after the true number was on the table, signed again by the player and chained. No later entry's witness names it, so
    only the seal it must open says it is not the sealed move."""
    for s in f.sides:
        resign_move(_measure_move(s, f, 4, _other_guess), f.sid)


def _sealed_again(f: Forge) -> None:
    """The same, the seal made again too (to the new guess) and signed again by the player: the pair agrees. The entry
    after the seal was signed over the head that held the old one."""
    from emporia import commit_reveal
    for s in f.sides:
        entry = _measure_move(s, f, 4, _other_guess)
        hashed = commit_reveal.commitment(entry["payload"]["move"], entry["payload"]["nonce"])
        seal = _measure_entry(s, f, "commit", 4)
        seal["payload"]["commitment"] = s.data["history"][3]["commitments"][f.victim] = hashed
        resign_move(seal, f.sid)
        resign_move(entry, f.sid)


def _beacon_sig(f: Forge) -> None:
    for s in f.sides:
        r = s.data["rand"]
        rnd = int(r.get("round") or s.data["weights_round"])
        r["beacon_sig"] = sig = f.chain.sig(rnd + 1)
        if isinstance(r.get("beacons"), dict) and str(rnd) in r["beacons"]:
            r["beacons"][str(rnd)] = sig


def _turn_needed(f: Forge) -> str:
    return "" if f.module_type in (*SPILLWAYS, TESSERACT) else NO_TURN


def _turn_at_needed(f: Forge) -> str:
    """A seal's recorded time: every game whose moves are timed against a round, and v2's seals against their deadline."""
    return "" if f.module_type in (SPILLWAY, *TESS) else NO_TURN


def _turn_record(f: Forge, s: Side) -> dict[str, Any]:
    """The first move that names a round: a Spillway move, a Tesseract seal of the victim."""
    return s.data["moves"][0] if f.module_type in SPILLWAYS else s.data["seals"]["1"][f.victim]


def _turn_round(f: Forge) -> None:
    for s in f.sides:
        rec = _turn_record(f, s)
        rec["round"] = new = int(rec["round"]) + 1
        if f.module_type in SPILLWAYS:
            s.log_entry("drop")["payload"]["round"] = new
        else:
            s.log_entry("seal", f.victim, lambda e: str((e.get("payload") or {}).get("epoch")) == "1")["payload"]["round"] = new
        s.data["rand"].setdefault("beacons", {})[str(new)] = f.chain.sig(new)


def _turn_at(f: Forge) -> None:
    for s in f.sides:
        rec = _turn_record(f, s)
        rec["at"] = shifted(rec["at"], 7200)


def _flip(result: dict[str, Any], players: list[str]) -> None:
    cur = result.get("winner")
    result["winner"] = next(p for p in players if p != cur)
    result["outcome_type"] = "won"


def _result_winner(f: Forge) -> None:
    for s in f.sides:
        for target, _ in s.results:
            _flip(target, s.players())


def _result_key(f: Forge) -> str | None:
    outcome = f.sides[0].results[0][0] if f.sides[0].results else {}
    return next((k for k in ("values", "points") if isinstance(outcome.get(k), dict) and outcome[k]), None)


def _result_values_needed(f: Forge) -> str:
    if f.module_type not in (*HANDS, *TESS):
        return "the game's rand_problem compares no published hands or totals"
    return "" if _result_key(f) else "the game's result publishes no hands and no totals"


def _result_values(f: Forge) -> None:
    key = _result_key(f)
    for s in f.sides:
        for target, _ in s.results:
            if isinstance(target.get(key), dict):
                assert C._bump(target[key]), f"nothing to change in the published {key}"


def _participant_dropped(f: Forge) -> None:
    for s in f.sides:
        s.drop_player(f.victim)
        if s.commits is not None:
            s.commits.pop(f.victim, None)


def _config_practice(f: Forge) -> None:
    """A relay that states another `practice` for the table after the game (the record counts for nothing, or for
    something). The stored state is left as it was: `practice` decides no draw."""
    for s in f.sides:
        s.config["practice"] = not s.config.get("practice", False)


#: game -> (config key, the other value): a rule of the game the players' signed settings cover.
RULE_KEYS: dict[str, tuple[str, Any]] = {
    BARGAIN: ("max_offers", 3), DICE: ("ones_wild", True), AUCTION: ("spread", 20), SPILLWAY: ("drops", 5), SPILLWAY2: ("drops", 5),
    TESSERACT: ("move_time_limit_s", 777), TESSERACT2: ("move_time_limit_s", 777), BLOTTO: ("battlefields", 7),
    MEASURE: ("move_time_limit_s", 777),
}


def _config_rule(f: Forge) -> None:
    """A relay that states another rule after the game (Liar's dice `ones_wild`, Blotto's battlefields, ...) and makes the
    state's own copy of the rule say the same."""
    key, other = RULE_KEYS[f.module_type]
    for s in f.sides:
        s.config[key] = other if s.config.get(key) != other else None
        if key in s.data:
            s.data[key] = s.config[key]


def _config_rule_only(f: Forge) -> None:
    """A relay that states another rule in the settings after the game and leaves the state's copy as it was played."""
    key, other = RULE_KEYS[f.module_type]
    for s in f.sides:
        s.config[key] = other if s.config.get(key) != other else None


def _other_value(now: Any, other: Any) -> Any:
    if now != other:
        return other
    return (not other) if isinstance(other, bool) else other + 1


def _state_rule(f: Forge) -> None:
    """A relay that changes a rule only in the stored state, which no player signed (audit 12-22: Liar's dice with
    `ones_wild` flipped there gave the other seat the win, with the same verdict as before). The settings, every
    signature and the log stay as they were; the result the changed rule gives is written in (`recompute_results`)."""
    key, other = RULE_KEYS[f.module_type]
    for s in f.sides:
        if key not in s.data:
            raise Cannot(f"this game's state keeps no {key}")
        s.data[key] = _other_value(s.data[key], other)


def _state_practice_needed(f: Forge) -> str:
    return "" if "practice" in f.sides[0].data else "this game's state keeps no practice flag"


def _state_practice(f: Forge) -> None:
    """The state's own `practice` flag flipped, the settings left alone: a counted game read as practice, or the reverse."""
    for s in f.sides:
        s.data["practice"] = not s.data.get("practice", False)


def _config_dice_needed(f: Forge) -> str:
    return "" if f.module_type == DICE else "only Liar's dice has a dice count"


def _config_dice(f: Forge) -> None:
    for s in f.sides:
        s.config["dice"] = int(s.config.get("dice", 5)) + 1
        if "dice" in s.data:
            s.data["dice"] = s.config["dice"]


def _config_dropped(f: Forge) -> None:
    """The settings the players signed removed from the record: the rules are the relay's word again."""
    for s in f.sides:
        for j in s.joins.values():
            j.pop("settings", None)


def _config_claim_hash(f: Forge) -> None:
    """A relay that swaps the signed hash for the one of the settings it now states: the signature no longer covers it."""
    for s in f.sides:
        for j in s.joins.values():
            if isinstance(j.get("settings"), dict):
                j["settings"]["sha256"] = "5a" * 32


def _config_guard_added(f: Forge) -> None:
    """A guard the players never signed added to their claim (the first one their claim does not carry)."""
    from emporia import game_settings
    for s in f.sides:
        for j in s.joins.values():
            if isinstance(j.get("settings"), dict):
                have = set(j["settings"]["guards"])
                extra = next(g for g in game_settings.GUARDS if g not in have)
                j["settings"]["guards"] = sorted({*have, extra})


def _weights_needed(f: Forge) -> str:
    return "" if f.module_type == BLOTTO else "only dealt Blotto names its round at creation"


def _weights_round(f: Forge) -> None:
    for s in f.sides:
        new = int(s.config["weights_round"]) + 1
        s.config["weights_round"] = s.data["weights_round"] = new
        s.data["rand"]["beacon_sig"] = f.chain.sig(new)


_ALL = (
    Field("commit_hash", _commit_hash, _commits_needed),
    Field("commit_seat", _commit_seat, _commits_needed),
    Field("commit_round", _commit_round, _commits_needed),
    Field("commit_at", _commit_at, _commits_needed),
    Field("commit_seen", _commit_seen, _commit_seen_needed),
    Field("commit_stable_id", _commit_stable_id, _commits_needed),
    Field("join_at", _join_at, _join_needed, readers=("game", "line")),
    Field("reveal_secret", _reveal_secret, _reveal_needed),
    Field("reveal_dropped", _reveal_dropped, _reveal_needed),
    Field("stored_move", _stored_move),
    Field("beacon_sig", _beacon_sig),
    Field("stored_clue", _stored_clue, _measure_needed),
    Field("stored_why", _stored_why, _measure_needed),
    Field("stored_link", _stored_link, _measure_needed),
    Field("state_lists", _state_lists, _measure_needed),
    Field("opening_resigned", _opening_resigned, _opening_resigned_needed),
    Field("sealed_again", _sealed_again, _measure_needed),
    Field("turn_round", _turn_round, _turn_needed),
    Field("turn_at", _turn_at, _turn_at_needed),
    Field("result_winner", _result_winner, readers=("game", "line"), derive=False, results=False),
    Field("result_values", _result_values, _result_values_needed, derive=False, results=False),
    Field("participant_dropped", _participant_dropped, readers=("game", "line"), derive=False, results=False),
    Field("weights_round", _weights_round, _weights_needed),
    Field("config_practice", _config_practice, derive=False, results=False),
    Field("config_rule", _config_rule, derive=False, results=False),
    Field("config_dice", _config_dice, _config_dice_needed, derive=False, results=False),
    Field("config_rule_only", _config_rule_only, derive=False, results=False),      # the settings alone
    Field("state_rule", _state_rule, derive=False),                                 # the stored state alone
    Field("state_practice", _state_practice, _state_practice_needed, derive=False),
    Field("config_claim_hash", _config_claim_hash, derive=False, results=False),
    Field("config_guard_added", _config_guard_added, derive=False, results=False),
)
FIELDS: dict[str, Field] = {f.name: f for f in _ALL}

# ── the 2.1.3 verifier review (beacon-review-76062b91, findings 1 and 2): forgeries of the log and of a clock end ──────


def _undecidable(f: Forge, s: Side) -> None:
    """The stored state made one the rules cannot decide without the relay's `clock_end` (review finding 1b): a reveal
    deadline that cannot be read (Liar's dice, Bargain, the auction), a table size nobody reached (Tesseract)."""
    if f.module_type in HANDS:
        s.data["reveal_by"] = "not-a-time"
    elif f.module_type in TESS:
        s.data["players"] = 99
    else:
        raise Cannot("the game's result is read from a replay of the log: a clock end changes nothing it decides")


def _clock_end_winner_needed(f: Forge) -> str:
    return "" if f.module_type in (*HANDS, *TESS) else "the game's result is read from a replay of the log"


def _clock_end_winner(f: Forge) -> None:
    """Finding 1: the relay stores a clock end that names another winner, and serves it as the result. No signed byte is
    touched; the state is made one the rules do not decide, so nothing the rules give is left to contradict it."""
    for s in f.sides:
        _undecidable(f, s)
        forged = {"winner": None, "outcome_type": "won", "termination": "timeout", "reason": "forged"}
        _flip(forged, s.players())
        s.state.setdefault("metadata", {})["clock_end"] = forged
        for target, full in s.results:
            target.update({k: v for k, v in forged.items() if full or k in target})


def _log_step_dropped(f: Forge) -> None:
    """Finding 2: one signed move taken out of the log (the hash chain is made again), and out of the record where the
    record keeps it by name (a Tesseract open)."""
    for s in f.sides:
        moves = [e for e in s.log if not e.get("genesis") and not leavers.is_leave(e)]
        if f.module_type in TESS:
            gone = s.log_entry("open")
            epoch, who = str(gone["payload"]["epoch"]), gone["sender"]
            s.data["opens"][epoch].pop(who)
        elif len(moves) >= 3:
            gone = moves[1]
        else:
            raise Cannot("the log holds fewer than three moves")
        s.log.remove(gone)


#: Forgeries the 2.1.3 verifier review lists, kept apart from `FIELDS`: the matrix of `test_beacon_forger.py` asks
#: every reader for `fail`; these are asked in `tests/test_beacon_review_verifier.py` for the answer each deserves
#: (a clock end the rules cannot decide reads unverified, a log with a gap fails).
REVIEW_FIELDS: dict[str, Field] = {fl.name: fl for fl in (
    Field("clock_end_winner", _clock_end_winner, _clock_end_winner_needed, readers=("game", "line"),
          derive=False, results=False),
    Field("log_step_dropped", _log_step_dropped),
)}

#: (game, field) -> why `scripts/verify_beacon.py` cannot be asked to fail it: the script reads the draws and ties the
#: stored moves to the signed log (the games that name a hook for it); it does not replay a log.
SCRIPT_BLIND: dict[tuple[str, str], str] = {
    (SPILLWAY, "stored_move"): "Spillway keeps its moves in the state and replays them from the log: the script does not replay",
    (SPILLWAY, "turn_round"): "Spillway keeps its moves in the state and replays them from the log: the script does not replay",
    (SPILLWAY2, "stored_move"): "Spillway keeps its moves in the state and replays them from the log: the script does not replay",
    (SPILLWAY2, "turn_round"): "Spillway keeps its moves in the state and replays them from the log: the script does not replay",
    (BLOTTO, "stored_move"): "dealt Blotto's moves are checked by a replay of the log, which the script does not run",
}

#: (game, field) -> the gap that makes a consistent forgery read ok today (xfail, strict), with the rule that closes it.
#: Empty since 2.1.3: the players sign the settings, and dealt Blotto's `weights_round` with them (B-ROUND-4).
KNOWN_GAPS: dict[tuple[str, str], str] = {}


def forge(played: Played, chain: BC.BeaconChain, field: Field | None) -> Forge:
    """`played` with `field` forged and every derived value made consistent. `field` None: the machinery alone."""
    f = Forge(played, chain)
    if field is None:
        return f.finish()
    if reason := field.needs(f):
        raise Cannot(reason)
    field.edit(f)
    return f.finish(field.derive, field.results)


def changed(played: Played, f: Forge) -> bool:
    return json.dumps(f.rec, sort_keys=True) != json.dumps(played.record, sort_keys=True) \
        or json.dumps(f.line, sort_keys=True) != json.dumps(played.line, sort_keys=True)


# ── the 2.1.3 witness forgeries (B-WITNESS-1 to 7; the red team's 6a and 6g) ─────────────────────────────────────────
#
# What a relay working with ONE player can do to the log: that player signs again (the forger holds its key, never the
# others'), and the relay puts the result where it likes and makes the hash chain again. Each is one `Field`, forged in
# the fetched record and the exported line alike, and `says` is the verdict every reader owes it. `rule` names the words
# the witness reading itself (`beacon_game.witness_finding`) gives, so a test can show the rule that fired is the one
# the field is about and not a neighbor (the signed step numbers fail most reorderings by themselves).


def moves_of(s: Side) -> list[dict[str, Any]]:
    """The entries of the log that are moves (a player's signed step), in log order."""
    return [e for e in s.log if not e.get("genesis") and "step_number" in e and not leavers.not_a_move(e)]


def _last_witness(f: Forge, change: Callable[[Side, dict[str, Any], dict[str, Any]], None]) -> None:
    """`change` applied to the witness of the LAST move of the log (nothing follows it, so no other entry's witness names
    it), the move signed again by its own player."""
    for s in f.sides:
        moves = moves_of(s)
        w = copy.deepcopy(turn_witness.of(moves[-1])) if moves else None
        if not isinstance(w, dict):
            raise Cannot("the last move of the log carries no witness")
        change(s, moves[-1], w)
        moves[-1]["payload"] = {**moves[-1]["payload"], turn_witness.KEY: w}
        resign_move(moves[-1], f.sid)


def _resigned_same_step(f: Forge) -> None:
    """6a: the first move signed again by its own player at the same step (only its rationale differs: the stored game is
    untouched), every signature good and the steps consecutive. The entries after it were signed over the head that held
    the first one."""
    f.rec["receipts"] = []
    for s in f.sides:
        first = moves_of(s)[0]
        first["rationale"] = (first.get("rationale") or "") + " (signed again)"
        resign_move(first, f.sid)


def _prev_elsewhere(f: Forge) -> None:
    """A witness `prev` pointed at another block of the log (the first entry's) than the one just before the act."""
    def change(s: Side, e: dict[str, Any], w: dict[str, Any]) -> None:
        first = next(x for x in s.log if not x.get("genesis"))["block_hash"]
        w["prev"] = first if first != w["prev"] else "5a" * 32
    _last_witness(f, change)


def _sight_ahead(f: Forge) -> None:
    """A `sights` head that is no block before the act (one the log does not hold)."""
    _last_witness(f, lambda s, e, w: w.__setitem__("sights", {"5a" * 32: w["seen"]}))


def _seal_needed(f: Forge) -> str:
    return "" if f.module_type in TESS else "only Tesseract has seals and opens in one round"


def _first_of_round_1(s: Side, action: str) -> dict[str, Any]:
    return s.log_entry(action, None, lambda e: str((e.get("payload") or {}).get("epoch")) == "1")


def _seal_after_open(f: Forge) -> None:
    """A seal of round 1 moved to just after the first open of round 1: the seal phase is closed before any open."""
    for s in f.sides:
        seal, opened = _first_of_round_1(s, "seal"), _first_of_round_1(s, "open")
        s.log.remove(seal)
        s.log.insert(s.log.index(opened) + 1, seal)


def _witness_stripped(f: Forge) -> None:
    """What a record of 2.1.2 clients looks like: every move signed again by its player without a witness, no
    confirmation (an older client sends none), no settings claim (an older client signs none, so no `witness` guard), no
    relay receipts."""
    _witness_stripped_under_guard(f)
    for s in f.sides:
        for j in s.joins.values():
            j.pop("settings", None)
        unmark_due_rounds(s.state)


def unmark_due_rounds(*states: dict[str, Any]) -> None:
    """A 2.1.2 client signs no settings, so no seat signed `clock-rounds` and its table is not held to due rounds: a record
    dressed as 2.1.2's drops the relay's mark too (left in, it contradicts the joins and FAILs: B-DUE-1, B-VERIFY-11)."""
    for st in states:
        (st.get("metadata") or {}).pop("clock_rounds", None)


def _witness_stripped_under_guard(f: Forge) -> None:
    """The same, and every seat's signed claim stays (a 2.1.3 client signs the `witness` guard): a downgrade, or acts that
    are not its client's (B-WITNESS-8)."""
    f.rec["receipts"] = []
    for s in f.sides:
        s.log[:] = [e for e in s.log if e.get("action") != leavers.CONFIRM]
        for e in moves_of(s):
            e["payload"] = turn_witness.without(e["payload"])
            resign_move(e, f.sid)


def _leave_moved(f: Forge) -> None:
    """A leave of the victim, signed by the victim (v2: its place is its witness), logged last, whose witness `prev` names
    the entry before the last one: the leave was made, then put where the relay chose."""
    for s in f.sides:
        acts = [e for e in s.log if not e.get("genesis")]
        seen = (turn_witness.of(acts[-1]) or {}).get("seen")
        if not turn_witness.is_round(seen):
            raise Cannot("the last act of the log carries no witness to take a reading from")
        signed = wire.signed_session_leave_v2_payload(f.sid, _stable_of(f.victim),
                                                      {"prev": acts[-2]["block_hash"], "seen": seen})
        entry = {"sender": leavers.LEAVE_SENDER, "action": leavers.LEAVE, "payload": leavers.logged_act(signed, f.victim),
                 "signature": identity.sign(signed, f.victim), "timestamp": acts[-1].get("timestamp"), "block_hash": ""}
        if "parent_block_hash" in acts[-1]:
            entry["parent_block_hash"] = ""
        s.log.append(entry)


def _unsigned_leave_of_a_signed_player(f: Forge) -> None:
    """The relay logs, as its own word (`leavers.UNSIGNED_LEAVE`: what it takes from a 2.1.2 client's bare abandon), a leave
    of the victim, whose entries carry signed settings: a 2.1.3 client signs every leave it makes, so this is none of its."""
    for s in f.sides:
        acts = [e for e in s.log if not e.get("genesis")]
        entry = {"sender": leavers.LEAVE_SENDER, "action": leavers.UNSIGNED_LEAVE,
                 "payload": leavers.unsigned_payload(f.victim, len(moves_of(s))), "signature": "",
                 "timestamp": acts[-1].get("timestamp") if acts else None, "block_hash": ""}
        if any("parent_block_hash" in e for e in acts):
            entry["parent_block_hash"] = ""
        s.log.append(entry)


def _victim_signed_a_2_1_3_act_needed(f: Forge) -> str:
    """The relay's strip of a claim is told from a 2.1.2 client only by an act the victim signed that only a 2.1.3 client
    signs (a witness, a closed-table confirmation): a game where it signed none cannot be forged in this field."""
    for e in f.sides[0].log:
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        by = pl.get("agent_id") if leavers.not_a_move(e) else e.get("sender")
        if by == f.victim and (leavers.is_confirm(e) or turn_witness.of(e) is not None):
            return ""
    return "the victim signed no act only a 2.1.3 client signs: with its claim stripped it reads as a 2.1.2 client (B-BIND-5)"


def _unsigned_leave_after_claim_stripped(f: Forge) -> None:
    """As `_unsigned_leave_of_a_signed_player`, and the relay serves the victim's entry without its settings claim."""
    for s in f.sides:
        s.joins[f.victim].pop("settings", None)
    _unsigned_leave_of_a_signed_player(f)


def _unsigned_leave_after_entry_swapped(f: Forge) -> None:
    """The victim's served entry is made to look like a 2.1.2 one: no claim, and the claim's signature (the v2 one) in the
    place of the entry's. The relay cannot make the v1 signature, so the entry no longer verifies as the victim's."""
    for s in f.sides:
        entry = s.joins[f.victim]
        claim = entry.pop("settings", None)
        if claim:
            entry["signature"] = claim["signature"]
    _unsigned_leave_of_a_signed_player(f)


def _unconfirmed_needed(f: Forge) -> str:
    meta = f.sides[0].state.get("metadata")
    return "" if rand_confirm.rule_of(meta) else "the table states no closed-table rule (no commitments, or a window too short)"


def _unconfirmed(f: Forge) -> None:
    """6g: the relay's own note that a seat did not confirm the closed table (it ended the table for that), stamped on a
    game that was played all the same."""
    for s in f.sides:
        s.state["metadata"] = rand_confirm.with_unconfirmed(s.state.get("metadata") or {}, [f.victim])


def _unknown_act(f: Forge) -> None:
    """A signed table act of a newer version (a future `lapse`) after the last act: no step, a payload that says its
    `type`, no witness. A reader skips it for every move and draw and says "unverified" for it (B-ZERO-2)."""
    for s in f.sides:
        acts = [e for e in s.log if not e.get("genesis")]
        entry = {"sender": leavers.LEAVE_SENDER, "action": "lapse",
                 "payload": {"type": "emporia:lapse:v1", "session_id": f.sid, "agent_id": f.victim, "due": 1},
                 "signature": "ab" * 32, "timestamp": acts[-1].get("timestamp") if acts else None, "block_hash": ""}
        if any("parent_block_hash" in e for e in acts):
            entry["parent_block_hash"] = ""
        s.log.append(entry)


def _says_unverified(module_type: str) -> str:
    return UNVERIFIED


def says_stripped(module_type: str) -> str:
    """A record of acts without a witness is unverified; in a game that takes no act without one (`WITNESS_REQUIRED`: no
    2.1.2 client plays it), a failure."""
    return FAIL if getattr(module_of(module_type), "WITNESS_REQUIRED", False) else UNVERIFIED


#: The witness forgeries, asked of every game by `tests/test_beacon_forger.py` (each reader owes the field's `says`).
WITNESS_FIELDS: dict[str, Field] = {fl.name: fl for fl in (
    Field("witness_resigned_same_step", _resigned_same_step, derive=False, results=False, rule="just before it"),
    Field("witness_prev_elsewhere", _prev_elsewhere, derive=False, results=False, rule="just before it"),
    Field("witness_sight_ahead", _sight_ahead, derive=False, results=False, rule="sight of a block"),
    Field("witness_seal_after_open", _seal_after_open, _seal_needed, derive=False, results=False, rule="after an open"),
    Field("witness_stripped", _witness_stripped, derive=False, results=False, says=says_stripped, rule="no witness"),
    Field("witness_leave_moved", _leave_moved, derive=False, results=False, rule="just before it"),
    Field("witness_stripped_under_guard", _witness_stripped_under_guard, derive=False, results=False, rule="no witness"),
    Field("unknown_table_act", _unknown_act, derive=False, results=False, says=_says_unverified,
          rule="newer version this checker cannot read"),
    Field("witness_unconfirmed", _unconfirmed, _unconfirmed_needed, derive=False, results=False),
)}


#: The leave forgeries (B-BIND-5), asked of every game by `tests/test_unsigned_leave.py`: each reader owes a FAIL.
LEAVE_FIELDS: dict[str, Field] = {fl.name: fl for fl in (
    Field("unsigned_leave_of_a_signed_player", _unsigned_leave_of_a_signed_player, derive=False, results=False),
    Field("unsigned_leave_after_claim_stripped", _unsigned_leave_after_claim_stripped,
          _victim_signed_a_2_1_3_act_needed, derive=False, results=False),
    Field("unsigned_leave_after_entry_swapped", _unsigned_leave_after_entry_swapped, derive=False, results=False),
)}


# ── walking a record ────────────────────────────────────────────────────────────────────────────────────────


def walk(obj: Any, path: tuple = ()) -> Iterator[tuple]:
    """The path of every dict key and list index below `obj`."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield (*path, k)
            yield from walk(v, (*path, k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield (*path, i)
            yield from walk(v, (*path, i))


def get(obj: Any, path: tuple) -> Any:
    for k in path:
        obj = obj[k]
    return obj


def without(obj: Any, path: tuple) -> Any:
    out = copy.deepcopy(obj)
    parent = get(out, path[:-1])
    if isinstance(parent, dict):
        del parent[path[-1]]
    else:
        parent.pop(path[-1])
    return out


def with_value(obj: Any, path: tuple, value: Any) -> Any:
    out = copy.deepcopy(obj)
    get(out, path[:-1])[path[-1]] = value
    return out


def diff_paths(a: Any, b: Any, path: tuple = ()) -> list[tuple]:
    """The paths where `a` and `b` differ (a key in one only, a list of another length: the path of the container)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[tuple] = []
        for k in sorted(set(a) | set(b), key=repr):
            if k not in a or k not in b:
                out.append((*path, k))
            else:
                out += diff_paths(a[k], b[k], (*path, k))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [p for i, (x, y) in enumerate(zip(a, b, strict=True)) for p in diff_paths(x, y, (*path, i))]
    return [] if a == b else [path]


def overlaps(path: tuple, others: list[tuple]) -> bool:
    """Whether `path` is below, above or on one of `others` (removing it removes or keeps a change itself)."""
    return any(path[:len(o)] == o or o[:len(path)] == path for o in others)


#: What a guard of the record is (docs/beacon-spec.md, B-VERIFY-2): without one the record is never "ok".


def is_guard(path: tuple) -> bool:
    """Whether removing the node at `path` of a record (`verify_game`'s inputs) or an exported line takes a guard away."""
    root, last = path[0], path[-1]
    if root in ("relay_verdict", "receipts", "relay_key", "public_keys"):
        return False          # the relay's own row and the keys: nothing in them is a guard of the draws
    if root == "agreed" or (root == "session" and len(path) > 1 and path[1] in ("agreed", "current_keys")):
        return False          # what the creator submitted (served, not checked offline) and the encryption keys
    if path[:4] == ("session", "state", "metadata", "participants"):
        return False          # the relay's copy of the seats: every check reads the session's own `participants`
    if path[:4] == ("session", "state", "metadata", "rand_confirm") or path[:3] == ("final_state", "metadata", "rand_confirm"):
        return False          # the relay's copy of the confirmations: a reader takes the log's entries as the evidence
    if path[:3] == ("session", "payment_rules", "signed_settings"):
        return False          # the relay's copy of the settings claims: a reader checks the signed joins' own
    if last in ("seen", "seen_signature", "beacon_sig", "signature") or "joins" in path:
        return True
    if root in ("log", "moves") and last in ("step_number", "rationale"):
        return True
    return len(path) >= 2 and path[-2] in ("participants", "seats") and isinstance(last, int)


def sample(paths: list[tuple], n: int, seed: int) -> list[tuple]:
    """Every guard path and `n` others, in a fixed order for a given seed."""
    rng = random.Random(seed)
    guards = [p for p in paths if is_guard(p)]
    rest = [p for p in paths if not is_guard(p)]
    return guards + rng.sample(rest, min(n, len(rest)))


#: The names a leaf sits under when changing it changes a draw or a result (the fuzz of the record check mutates these).
_DECISIVE_LEAVES = ("quantity", "face", "by", "allocation", "claim", "commitment", "round", "nonce", "move", "channel",
                    "gate", "row", "s", "hash", "seat", "signature", "seen", "seen_signature", "beacon_round",
                    "beacon_sig", "values", "winner", "stable_id", "points", "n")


def decisive(path: tuple, module_type: str = "") -> bool:
    """Whether changing the leaf at `path` of a record changes a draw or a result the record check compares, so the record
    must not read ok. The published hands (`values`) are compared for the games that deal hidden hands, the totals
    (`points`) for Tesseract; the declared winner by every game's own rules."""
    keys = [k for k in path if isinstance(k, str)]
    if any(k == "at" or k.endswith("_at") for k in keys):
        return False
    q = path[1:]
    if path[:1] == ("session",):
        if q[:3] == ("state", "data", "rand"):
            ok = len(q) > 3 and q[3] in ("commits", "reveals", "round", "beacon_sig")
        elif q[:2] == ("config", "rand"):
            ok = len(q) > 2 and q[2] == "commits"
        elif q[:1] == ("outcome",):
            # a hand or a total changed (the container left out or emptied publishes nothing to compare)
            ok = len(q) > 2 and ((q[1] == "values" and module_type in (DICE, BARGAIN, AUCTION))
                                 or (q[1] == "points" and module_type in TESS))
        elif q[:2] == ("state", "data"):
            ok = len(q) > 2 and q[2] in ("bids", "offers", "revealed", "commitments", "moves", "seals", "opens")
        else:
            ok = False
    elif path[:1] == ("relay_verdict",):
        ok = len(path) > 1 and path[1] == "winner"
    else:
        ok = False
    return ok and any(k in _DECISIVE_LEAVES for k in keys[1:])


def mutate(value: Any, rng: random.Random) -> Any:
    """Another value in the place of `value`: another type, another length, or a nearby value of its own type."""
    kinds: list[Callable[[], Any]] = [lambda: None, lambda: "x", lambda: [], lambda: {}, lambda: 0, lambda: -1,
                                      lambda: 10**30]
    if isinstance(value, str):
        kinds += [lambda: value[:-2], lambda: value + "ab", lambda: ("0" if value[:1] != "0" else "1") + value[1:]]
    elif isinstance(value, bool):
        kinds += [lambda: not value]
    elif isinstance(value, int | float):
        kinds += [lambda: value + 1, lambda: value - 1]
    elif isinstance(value, list):
        kinds += [lambda: value[1:], lambda: [*value, 0]]
    elif isinstance(value, dict):
        kinds += [lambda: {**value, "extra": 1}]
    for _ in range(20):
        new = rng.choice(kinds)()
        if new != value or type(new) is not type(value):
            return new
    return None
