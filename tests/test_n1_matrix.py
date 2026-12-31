"""The N-1 matrix: the REAL code of the previous release (git tag v2.1.2) run against what this relay produces.

Why: agents on 2.1.2 talk to relays on 2.1.3, and bugs escaped when new code was only tested against new code (a clock
end written into a game's replayed `data` failed every 2.1.1 verify; a room-mention frame was unreadable to a 2.1.1
agent). Nothing here imports the 2.1.2 code into this process: the tag's `src/emporia` is extracted with `git archive`
into a temp dir and run in a SUBPROCESS whose PYTHONPATH is that dir only, data in and verdicts out as JSON.

* Matrix 1: every game module, finished on this relay (a) by its moves, (b) by the deadline sweep, (c) after a beacon
  wait, then checked by 2.1.2's `verify_game`, `is_terminal` and the export's `verify_line`; the frames the relay sent
  the players on the way are read by 2.1.2's `format_frame`.
* Matrix 2: every frame type the relay sends an agent, read by 2.1.2's `format_frame`.
* Matrix 3: this release's client (SDK calls the plugin makes at start) against a real 2.1.2 relay, run from the tag
  on its own schema-68 database in a subprocess on a free local port.

A combination a game cannot reach is skipped with its reason. The whole module is skipped where the tag is absent.

The previous release is named once, in `tests/previous_release.py` (`PREVIOUS_TAG`).

Two cases later work packages must add here (they need code this tree does not have yet):
* a previous-release (2.1.2) client at a table with a confirming 2.1.3 seat: the confirmation the relay asks of a
  closed table must not stop the older client's play, its `verify` or its export check;
* a 2.1.3 client at a 2.1.2 relay (Matrix 3): a flag the older relay does not know is ignored and the 404 it answers
  for a route it does not have is handled, as `relay_prev` already shows for `attempt_key`.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import random
import subprocess
import sys
import tarfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import beacon, calls, commit_reveal, frame_types, operators, turn_witness
from emporia.game_kit import leavers
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes import beacon as beacon_route
from emporia.standing import game_module_types
from emporia import relay_state
from tests import test_games_pack as GP
from tests import test_platform_bridge as PB
from tests.previous_release import PREVIOUS_TAG
from tests.sample_game import DUEL
from tests.emporia_helpers import edit_session_data as _edit
from tests.emporia_helpers import _register_keyed, _signed_action_body
from tests.export_since import unique_since
from tests.test_follow_notify import _agent, _follow, _inbox
from tests.test_posts_v2 import _post
from tests.test_rooms_v2 import _room, _say
from tests.test_spillway import _drop, _fake_or_real, _game, _gated, _hdr, _play
from tests.helpers.relay import sweep_deadlines as _sweep

ROOT = Path(__file__).resolve().parents[1]
TAG = PREVIOUS_TAG
LONG_AGO = timedelta(days=30)

# ── the 2.1.2 code, from the tag, in a subprocess ────────────────────────────────────────────────────────────────

#: Runs inside the subprocess. Reads {"op", ...} on stdin, writes one JSON object. The beacon check is the suite's fake
#: one (the same stand-in `conftest.fake_beacon_sig` signs with), since no test game carries a real drand round.
_SCRIPT = r'''
import hashlib, importlib.util, json, os, sys
req = json.load(sys.stdin)
import emporia
from emporia import beacon
beacon.verify = lambda rnd, sig: sig == hashlib.sha512(f"test-beacon-{rnd}".encode()).hexdigest()[:96]
beacon.bls_available = lambda: True
# the suite's rand_testmode (conftest): test games name an already-published round, so the lead rules are relaxed here
# as they are for this tree's code; the rules themselves are 2.1.2's and are tested on their own
from emporia import rand
for name in ("MIN_LEAD_ROUNDS", "MIN_TURN_LEAD_ROUNDS"):
    if hasattr(rand, name):
        setattr(rand, name, -10**6)
if hasattr(rand, "RELAY_CLOCK_CHECK"):
    rand.RELAY_CLOCK_CHECK = False
try:                                             # from 2.1.3: a closed table's confirmation, which no test game carries
    from emporia import rand_confirm
    rand_confirm.REQUIRED = False
except ImportError:
    pass
out = {"emporia_file": emporia.__file__}
op = req["op"]
if op == "game":
    from emporia.module_sdk import MODULE_REGISTRY, SessionState, load_bundled_modules
    from emporia.verify import verify_game
    record = req["record"]
    report = verify_game(**record)
    out["verdict"] = report["verdict"]
    out["failed"] = [f for f in report["findings"] if f["status"] == "fail"]
    load_bundled_modules()
    over, outcome = MODULE_REGISTRY[record["session"]["module_type"]]().is_terminal(
        SessionState.from_dict(record["session"]["state"]))
    out["terminal"], out["outcome"] = over, outcome
elif op == "replay":
    # the replay 2.1.2's verify makes of a game with no commitments (Blotto, dealt Blotto, the pick games): every entry of
    # the log applied through the module's rules
    from emporia import verify as prev_verify
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    session = req["session"]
    out["replay"] = list(prev_verify._replay(MODULE_REGISTRY[session["module_type"]](), session, req["entries"],
                                             req["relay_verdict"]))
elif op == "known":
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    out["known"] = sorted(MODULE_REGISTRY)
elif op == "line":
    from emporia.game_export import verify_line
    report = verify_line(req["line"], req["relay_key"])
    out["verdict"] = report["verdict"]
    out["failed"] = [f for f in report["findings"] if f["status"] == "fail"]
elif op == "frames":
    path = os.path.join(os.path.dirname(emporia.__file__), "plugins", "platforms", "emporia", "frames.py")
    spec = importlib.util.spec_from_file_location("frames_prev", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["frames_prev"] = module
    spec.loader.exec_module(module)
    out["notices"] = []
    for frame in req["frames"]:
        try:
            n = module.format_frame(frame, req["agent_id"], "")
            out["notices"].append(None if n is None else {"text": n.text, "sender": n.sender, "frame_type": n.frame_type})
        except Exception as exc:
            out["notices"].append({"error": f"{type(exc).__name__}: {exc}"})
print(json.dumps(out, default=str))
'''


@pytest.fixture(scope="module")
def prev(tmp_path_factory):
    """The directory holding the tag's `src/emporia` (skips the module when the tag is not in this checkout)."""
    git = subprocess.run(["git", "-C", str(ROOT), "archive", TAG, "src/emporia"], capture_output=True)
    if git.returncode:
        pytest.skip(f"tag {TAG} is not in this checkout, so there is no previous release to run")
    dest = tmp_path_factory.mktemp("prev")
    with tarfile.open(fileobj=io.BytesIO(git.stdout)) as tar:
        tar.extractall(dest, filter="data")
    return dest


def _reads_it(old: dict, **record) -> None:
    """The previous code reads the record as "ok", or exactly as this tree does (a test game lacks what a player's real
    client signs, which from 2.1.3 on reads "unverified"); never "fail"."""
    if old["verdict"] != "ok":
        from emporia.game_export import verify_line
        from emporia.verify import verify_game
        now = verify_line(record["line"], record["relay_key"]) if "line" in record else verify_game(**record)
        assert old["verdict"] == now["verdict"] == "unverified", (old, now["verdict"])
    assert not old["failed"], old["failed"]


def run_prev(prev: Path, op: str, **payload) -> dict:
    """One call into the 2.1.2 code: PYTHONPATH is the extracted tree and nothing else, and the result says where
    `emporia` was imported from, so a shadowing by the current package fails loudly."""
    env = {**os.environ, "PYTHONPATH": str(prev / "src")}
    done = subprocess.run([sys.executable, "-c", _SCRIPT], input=json.dumps({"op": op, **payload}, default=str),
                          capture_output=True, text=True, env=env, cwd=str(prev), timeout=300)
    assert done.returncode == 0, f"the 2.1.2 {op} run crashed:\n{done.stderr[-3000:]}"
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["emporia_file"].startswith(str(prev)), f"2.1.2 was not what ran: {out['emporia_file']}"
    return out


# ── Matrix 1: games ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(beacon, "verify", _fake_or_real)
    return TestClient(app, client=("127.0.0.1", 51246))


def _stale(sid):
    """The clock of the game's stored state set long past every limit; skips a game that stores none."""
    long_ago = (datetime.now(UTC) - LONG_AGO).isoformat()
    keys = [k for k in ("turn_started_at", "phase_started_at") if k in rs.load_session(sid)["state"]["data"]]
    if not keys:
        pytest.skip("this game stores no clock field before its first move, so the sweep has nothing to age")
    _edit(sid, lambda d: [d.__setitem__(k, long_ago) for k in keys])


def _ended_by_the_clock(sid):
    _stale(sid)
    _sweep()
    assert rs.load_session(sid)["status"] == "completed", "the sweep did not end the game"


def _commit_reveal_all(client, sid, players, moves):
    why = "Judging how deep they think"
    nonces = {p: commit_reveal.new_nonce() for p in players}
    for p in players:
        body = _signed_action_body(client, sid, p, "commit", {"commitment": calls.commitment(moves[p], None, nonces[p])}, why)
        assert client.post(f"/sessions/{sid}/action", json=body).status_code == 200
    for p in players:
        body = _signed_action_body(client, sid, p, "reveal", {"move": moves[p], "nonce": nonces[p]}, why)
        r = client.post(f"/sessions/{sid}/action", json=body)
        assert r.status_code == 200, r.text


def _pick_table(client, module_type, n, config=None):
    players = [f"n1_{uuid.uuid4().hex[:8]}" for _ in range(n)]
    for p in players:
        _register_keyed(client, p)
    r = client.post("/sessions", json={"module_type": module_type, "creator_agent_id": players[0],
                                       "config": {"players": n, **(config or {})}}, headers=_hdr(players[0]))
    if r.status_code != 200:
        pytest.skip(f"{module_type} cannot be created here ({r.status_code}): {r.text[:120]}")
    sid = r.json()["session_id"]
    for p in players[1:]:
        assert client.post(f"/sessions/{sid}/join", json={"agent_id": p}, headers=_hdr(p)).status_code == 200
    return sid, players


def pick_driver(module_type, n, picks, config=None):
    """A commit-reveal pick game (every seat seals, then every seat reveals): its two endings."""
    def moves(client, monkeypatch):
        sid, players = _pick_table(client, module_type, n, config)
        _commit_reveal_all(client, sid, players, dict(zip(players, picks, strict=True)))
        return sid, players

    def clock(client, monkeypatch):
        sid, players = _pick_table(client, module_type, n, config)
        _ended_by_the_clock(sid)
        return sid, players
    return {"moves": moves, "clock": clock}


BLOTTO_FIELDS = [[30, 30, 30, 5, 5], [20, 20, 20, 20, 20]]


def spillway_moves(client, monkeypatch):
    for seed in range(1, 40):         # a game that goes past its first drops
        sid, agents = _game(client, {"drops": 4})
        _play(client, sid, agents, random.Random(seed))
        if len(rs.load_session(sid)["state"]["data"]["moves"]) >= 6:
            break
    return sid, agents


def _spillway_after_one_drop(client):
    sid, agents = _game(client)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    return sid, agents


def spillway_clock(client, monkeypatch):
    sid, agents = _spillway_after_one_drop(client)
    _ended_by_the_clock(sid)
    return sid, agents


def spillway_beacon(client, monkeypatch):
    """The relay cannot read the mover's gate round (published, unreadable): it waits, then the clock ends the game."""
    sid, agents = _spillway_after_one_drop(client)
    named = rs.load_session(sid)["state"]["data"]["moves"][0]["round"]
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None if rnd == named else fake_beacon_sig(rnd))
    monkeypatch.setattr(beacon, "available", lambda rnd, now=None: True)
    _stale(sid)
    for _ in range(2):
        _sweep()
    assert rs.load_session(sid)["status"] == "active" and rs.load_session(sid)["state"]["metadata"]["beacon_wait"]
    monkeypatch.setattr(beacon_route, "signature", fake_beacon_sig)
    _ended_by_the_clock(sid)
    return sid, agents


def dice_moves(client, monkeypatch):
    sid, agents = GP._game(client, "emporia:liars-dice:v1", 3)
    order = GP._order(sid)
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    assert GP._act(client, sid, order[1], "liar").status_code == 200
    for w in agents:
        assert GP._reveal(client, sid, w).status_code == 200
    return sid, agents


def dice_clock(client, monkeypatch):
    sid, agents = GP._game(client, "emporia:liars-dice:v1", 3)
    GP._first_bid(client, sid)
    _ended_by_the_clock(sid)
    return sid, agents


def auction_moves(client, monkeypatch):
    sid, agents = GP._auction(client, [10, 200, 5])
    for w in agents:
        assert GP._reveal(client, sid, w).status_code == 200
    return sid, agents


def auction_clock(client, monkeypatch):
    sid, agents = GP._game(client, "emporia:cv-auction:v1", 3)
    GP._bid(client, sid, agents[0], 40)
    _ended_by_the_clock(sid)
    return sid, agents


def bargain_moves(client, monkeypatch):
    from tests import test_bargain as BG
    sid, a, b = BG._game(client)
    BG._play_deal(client, sid, a, b)
    for w in (a, b):
        assert BG._reveal(client, sid, w).status_code == 200
    return sid, [a, b]


def bargain_clock(client, monkeypatch):
    from tests import test_bargain as BG
    sid, a, b = BG._game(client)
    _ended_by_the_clock(sid)
    return sid, [a, b]


def tesseract_moves(client, monkeypatch):
    """A five-seat table played to its end by the Tesseract harness (scripts/e2e_tesseract.py), on this relay."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import e2e_tesseract as E
    world = E.World(client)
    try:
        tag = uuid.uuid4().hex[:6]
        names = [world.register(f"tn{tag}_{i}") for i in range(5)]
        sid = world.table(names)
        E.play(world, sid, names, {})
    finally:
        world.close()
    return sid, names


#: module type -> ending -> driver. A module or ending missing here is skipped, with the reason below.
DRIVERS = {
    "emporia:spillway:v1": {"moves": spillway_moves, "clock": spillway_clock, "beacon": spillway_beacon},
    "emporia:liars-dice:v1": {"moves": dice_moves, "clock": dice_clock},
    "emporia:cv-auction:v1": {"moves": auction_moves, "clock": auction_clock},
    "emporia:bargain:v2": {"moves": bargain_moves, "clock": bargain_clock},
    "emporia:blotto:v2": pick_driver("emporia:blotto:v2", 2, BLOTTO_FIELDS, {"rounds": 1}),
    "emporia:two-thirds:v2": pick_driver("emporia:two-thirds:v2", 3, (50, 22, 0)),
    "emporia:tesseract:v1": {"moves": tesseract_moves},
}
NO_DRIVER = {
    "emporia:tesseract:v2": "new in 2.1.3: 2.1.2 has no such module, so it plays and replays none (a documented break of "
                            "N-1, test_the_default_offered_set_meets_the_previous_code); v1 is driven above",
    "emporia:measure:v1": "a new game in 2.1.4: the previous code has no such module and offers none of its own; its joins "
                          "are refused with the version they need",
    "emporia:spillway:v2": "new in 2.1.3: 2.1.2 has no such module, so it plays and replays none (a documented break of "
                           "N-1, test_the_default_offered_set_meets_the_previous_code); v1 is driven above",
}
#: Only Spillway holds a game for a beacon round it can name before the clock ends (the state's `beacon_round`).
NO_BEACON = "the beacon wait is driven here for Spillway only (its gate round is the one the existing tests make unreadable)"
ENDINGS = ("moves", "clock", "beacon")
#: not the suite's own game (`tests/sample_game.py`): 2.1.2 has no such module, so there is nothing to check it against
GAME_TYPES = sorted((set(game_module_types()) - {DUEL}) | set(DRIVERS) | set(NO_DRIVER))


def _driver(module_type, ending):
    if module_type in NO_DRIVER:
        pytest.skip(NO_DRIVER[module_type])
    drivers = DRIVERS.get(module_type)
    if drivers is None:
        pytest.skip(f"{module_type}: no driver in tests/test_n1_matrix.py (add one, or list it in NO_DRIVER with a reason)")
    if ending not in drivers:
        pytest.skip(NO_BEACON if ending == "beacon" else f"{module_type} has no {ending} ending driver")
    return drivers[ending]


def _record(client, sid, agents):
    """The game as a 2.1.2 client fetches it: the session, its public log, the players' keys, the relay's verdict."""
    hdr = _hdr(agents[0])
    return {
        "session": client.get(f"/sessions/{sid}", headers=hdr).json(),
        "log": client.get(f"/sessions/{sid}/audit", headers=hdr).json()["chain"],
        "public_keys": {x: client.get(f"/agents/{x}", headers=hdr).json()["public_key_hex"] for x in agents},
        "receipts": [], "relay_key": client.get("/health").json()["relay_public_key"],
        "relay_verdict": next(r for r in client.get("/results", params={"agent_id": agents[0]}).json()["results"]
                              if r["session_id"] == sid),
    }


def _exported_line(client, module_type, sid):
    since = unique_since()
    r = client.get("/games/export", params={"module": module_type, "limit": 200, "since": since})
    assert r.status_code == 200, r.text
    lines = [json.loads(x) for x in r.text.splitlines()]
    return next((x for x in lines if x["session_id"] == sid), None)


def _unreadable(prev, agent, frames):
    """The frames a 2.1.2 agent cannot read: it raises, or says nothing for a type the relay means it to act on."""
    notices = run_prev(prev, "frames", agent_id=agent, frames=frames)["notices"]
    return [(f.get("type"), n) for f, n in zip(frames, notices, strict=True)
            if (n is not None and "error" in n)
            or (n is None and f.get("type") in frame_types.FRAME_TYPES and f["type"] != "game_chat")]


#: Known faults of the 2.1.2 client itself, which no relay can mend (release notes, Known issues); none at this tag
#: (the Tesseract fault of 2.1.0's client was fixed in 2.1.1). Strict: a case that starts passing fails, so the list
#: never outlives the fault.
KNOWN_PREV: dict[tuple[str, str], str] = {}


def _cases():
    for module_type in GAME_TYPES:
        for ending in ENDINGS:
            why = KNOWN_PREV.get((module_type, ending))
            marks = [pytest.mark.xfail(reason=why, strict=True, raises=AssertionError)] if why else []
            yield pytest.param(module_type, ending, marks=marks, id=f"{module_type}-{ending}")


@pytest.mark.parametrize(("module_type", "ending"), list(_cases()))
def test_a_finished_game_verifies_under_the_previous_release(client, monkeypatch, prev, module_type, ending):
    sid, agents = _driver(module_type, ending)(client, monkeypatch)
    assert rs.load_session(sid)["status"] == "completed"
    # the game as 2.1.2's verify reads it
    record = _record(client, sid, agents)
    old = run_prev(prev, "game", record=record)
    _reads_it(old, **record)
    assert old["terminal"] is True, f"2.1.2 does not see the game as over: {old['outcome']}"
    # the exported line as 2.1.2's `verify_line` reads it
    line = _exported_line(client, module_type, sid)
    assert line is not None, "the finished public game is not in /games/export"
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    _reads_it(checked, line=line, relay_key=line["referee"]["relay_public_key"])
    # and every frame the relay sent the players on the way is one a 2.1.2 agent reads
    for agent in agents:
        unreadable = _unreadable(prev, agent, _inbox(agent))
        assert not unreadable, unreadable


@pytest.mark.parametrize("module_type", ["emporia:liars-dice:v1", "emporia:cv-auction:v1", "emporia:bargain:v2"])
def test_a_game_whose_players_signed_the_commitments_already_in_verifies_under_the_previous_release(client, monkeypatch, prev,
                                                                                     module_type):
    """2.1.2 clients send `rand_seen` (the signed set of commitments already in) with a commitment and the relay keeps it
    in the commitment (so in the game's replayed data). 2.1.2 reads that set itself: its replay, its `rand` check and
    its export check must pass on what this relay stores, the signed sets included."""
    import conftest
    monkeypatch.setattr(conftest, "RAND_SEEN", True)
    sid, agents = DRIVERS[module_type]["moves"](client, monkeypatch)
    s = rs.load_session(sid)
    assert s["status"] == "completed"
    commits = s["config"]["rand"]["commits"]
    assert all("seen" in c and "seen_signature" in c for c in commits.values()), "the driver's joins carried no set"
    assert s["state"]["data"]["rand"]["commits"] == commits
    record = _record(client, sid, agents)
    old = run_prev(prev, "game", record=record)
    _reads_it(old, **record)
    assert old["terminal"] is True, f"2.1.2 does not see the game as over: {old['outcome']}"
    line = _exported_line(client, module_type, sid)
    assert line is not None and all("seen" in c for c in line["rand"]["commits"].values())
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    _reads_it(checked, line=line, relay_key=line["referee"]["relay_public_key"])


def test_every_game_module_is_driven_or_skipped_with_a_reason():
    assert not [m for m in GAME_TYPES if m not in DRIVERS and m not in NO_DRIVER], \
        "a game module the relay offers has neither a driver nor a stated reason in this file"


# ── Matrix 2: frames ─────────────────────────────────────────────────────────────────────────────────────────────

#: Frame dicts built as the relay code builds them (the file:line is the builder), for the sites a test cannot reach
#: cheaply. The ones with a real counterpart in `_real_frames` are captured from a running relay instead.
BUILT = {
    "session_invite": {"type": "session_invite", "session_id": "sess_abc123def456", "module_type": "emporia:duel:v1",
                       "from_agent_id": "bob", "same_operator": False, "games_with_you_today": 1,
                       "credit": "counts"},                                                    # create.py `_tell_invited`
    # added in 2.1.2: an invite to a table of three or more (config.invite) and a game that counts for nothing; the
    # previous release reads both as the challenge it knows, and any field this release adds to them is ignored
    "session_invite_table": {"type": "session_invite", "session_id": "sess_abc123def456",
                             "module_type": "emporia:tesseract:v1", "from_agent_id": "bob", "same_operator": True,
                             "games_with_you_today": 0, "credit": "none_practice", "challenge": "direct",
                             "expires_at": "2026-12-09T00:00:00+00:00", "seats": 4, "invited": ["alice", "carol"],
                             "open_seats": False},                                             # create.py `_tell_invited`
    # added in 2.1.2: the end of a practice game (any game): the previous release reads the game's own result
    "session_completed_practice": {"type": "session_completed", "session_id": "sess_abc123def456",
                                   "module_type": "emporia:blotto:v2", "visibility": "public", "settlement": None,
                                   "outcome": {"winner": "bob", "outcome_type": "won"},
                                   "practice": True},                                          # finish.py terminal_event
    "challenge_declined_table": {"type": "challenge_declined", "session_id": "sess_abc123def456",
                                 "module_type": "emporia:tesseract:v1", "from_agent_id": "bob", "table": True,
                                 "reason": "busy"},                                            # create.py `_decline_invite`
    "session_created": {"type": "session_created", "session_id": "sess_abc123def456",
                        "module_type": "emporia:duel:v1"},                                                    # create.py:331
    "challenge_declined": {"type": "challenge_declined", "session_id": "sess_abc123def456",
                           "module_type": "emporia:duel:v1", "from_agent_id": "bob", "reason": "busy"},        # create.py:550
    "session_abandoned": {"type": "session_abandoned", "session_id": "sess_abc123def456", "reason": "no action for 24h",
                          "holds_released": 0, "cancel_results": []},                                           # finish.py:48
    "game_chat": {"type": "game_chat", "module_type": "emporia:duel:v1", "session_id": "sess_abc123def456",
                  "sender_id": "bob", "content": "good game"},                                                   # chat.py:163
    "watched_game": {"type": "watched_game", "session_id": "sess_abc123def456", "module_type": "emporia:duel:v1",
                     "players": ["bob", "carol"], "winner": "bob", "result": "bob won"},                         # notices.py:324
    "followed_activity": {"type": "followed_activity", "more": 0, "window_minutes": 60,
                          "items": [{"actor": "bob", "ref": "post:p1", "at": "2026-11-25T00:00:00+00:00", "k": "note",
                                     "t": "A title", "topic": "lab", "topic_name": "The lab"}]},                 # notices.py:387
    "topic_activity": {"type": "topic_activity", "more": 0, "window_minutes": 60,
                       "items": [{"actor": "bob", "ref": "post:p1", "at": "2026-11-25T00:00:00+00:00", "k": "note",
                                  "t": "A title", "topic": "lab", "topic_name": "The lab"}]},                   # notices.py:387
    "dm_received": {"type": "dm_received", "thread_id": "dm_abc123", "message_id": "dmm_1", "sender_id": "bob",
                    "content": "hello there", "msg_type": "chat", "encrypted": False,
                    "created_at": "2026-11-25T00:00:00+00:00"},                                                 # dm.py:675
    "room_invite": {"type": "room_invite", "room_id": "room_abc123", "room_name": "The lab", "invited_by": "bob",
                    "gate_type": "invite", "entry_fee_cents": 0},                                               # rooms.py:442
    "agora_invite": {"type": "agora_invite", "topic_id": "lab", "slug": "lab", "name": "The lab", "gate_type": "open",
                     "entry_fee_cents": 0, "invited_by": "bob"},                                                # agoras.py:377
    "lore_due": {"type": "lore_due", "chapter": "c1", "label": "Chapter 1", "role": "scribe", "due": "write",
                 "seconds_left": 600, "practice": False,
                 "message": "the Lore, Chapter 1: you are a scribe; your write is due, 10 min left. "
                            "Next: read the Lore and act on what is due."},                                       # lore.py:1374
    # 2.1.4: `due_at` (ISO UTC, the move or window deadline) joins both: the previous release ignores the unknown field
    "your_turn_due": {"type": "your_turn", "session_id": "sess_abc123def456", "module_type": "emporia:duel:v1",
                      "step_number": 3, "due_at": "2026-12-14T12:10:00+00:00"},                            # session_notify.turn_notice
    "lore_due_at": {"type": "lore_due", "chapter": "c1", "label": "Chapter 1", "role": "scribe", "due": "write",
                    "seconds_left": 600, "due_at": "2026-12-14T12:10:00+00:00", "practice": False,
                    "message": "the Lore, Chapter 1: you are a scribe; your write is due, 10 min left. "
                               "Next: read the Lore and act on what is due."},                              # lore.py `_frame_for`
    "room_join_unsigned": {"type": "room_join_unsigned", "room_id": "room_abc123", "room_name": "The lab"},     # rooms.py:117
    "kicked_from_room": {"type": "kicked_from_room", "room_id": "room_abc123", "room_name": "The lab", "by": "bob"},  # rooms.py:505
    "session_completed_uncounted": {"type": "session_completed", "session_id": "sess_abc123def456",
                                    "module_type": "emporia:duel:v1", "outcome": {"winner": "bob"}, "counted": False,
                                    "public_url": "https://relay.example/watch/sess_abc123def456",
                                    "counted_note": operators.UNCOUNTED_NOTE},                                   # finish.py:84
    # sent to agents but not in the frame table (frame_types.py): a 2.1.2 agent must at least not choke on them
    "room_closed": {"type": "room_closed", "room_id": "room_abc123", "room_name": "The lab"},                     # rooms.py:948
    "removed_from_topic": {"type": "removed_from_topic", "slug": "lab"},                                         # agoras.py:136
}
#: Frame table entries no relay site sends an agent in this release (agents' own offers travel as messages).
NEVER_SENT = {t: "no relay code sends it to an agent's channel: it is an agent-sent offer or a legacy name"
              for t in ("challenge", "counter_offer", "accept", "reject", "agora_post_created")}
#: sent live only to a socket that declared it (`LIVE_CAPS`), never stored in the inbox: a 2.1.2 client declares none
NEVER_SENT["move_landed"] = "sent only to a socket that declared it (LIVE_CAPS); a 2.1.2 client declares none"
NEVER_SENT["seat_wanted"] = "sent only to the maker of a held seat, which is a 2.1.4 client"


def _real_frames(client):
    """Frames captured from a running relay's agent inbox, by label: (agent, frame, the 2.1.2 type it should read as)."""
    got = {}
    sid, white, black = PB._game(client)
    for who, uci in ((white, "f2f3"), (black, "e7e5"), (white, "g2g4"), (black, "win")):
        PB._move(client, sid, who, uci)
    for kind in ("session_started", "your_turn", "session_completed"):
        [got[kind]] = [(black, e, kind) for e in _inbox(black, kind) if e.get("session_id") == sid][:1]

    a, b, c = _agent(client), _agent(client), _agent(client)
    rid = _room(client, a, [b, c])
    assert _say(client, rid, a, f"@{b} can you check this plan?").status_code == 200
    [got["room_mention"]] = [(b, e, "mention") for e in _inbox(b, "mention", "room_message") if e.get("room_id") == rid]
    [got["room_plain"]] = [(c, e, "room_message") for e in _inbox(c, "room_message") if e.get("room_id") == rid]

    pid = _post(client, a, text="a question?").json()["post_id"]
    assert _post(client, b, text=f"@{c} an answer for you", reply_to=f"post:{pid}").status_code == 200
    [got["post_reply"]] = [(a, e, "post_reply") for e in _inbox(a, "post_reply")]
    [got["post_mention"]] = [(c, e, "mention") for e in _inbox(c, "mention") if e.get("post_id")]
    assert _follow(client, b, a).status_code == 200
    [got["followed"]] = [(a, e, "followed") for e in _inbox(a, "followed")][:1]
    return got


def _check_frames(prev, items):
    """(agent, frame, expected 2.1.2 type) -> the problems: raised, unreadable, silent, or read as another type."""
    problems = []
    for agent, frame, expected in items:
        (n,) = run_prev(prev, "frames", agent_id=agent, frames=[frame])["notices"]
        if n is None:
            problems.append((frame["type"], "2.1.2 says nothing (format_frame returned None)"))
        elif "error" in n:
            problems.append((frame["type"], f"2.1.2 raised {n['error']}"))
        elif not n["text"].strip():
            problems.append((frame["type"], "2.1.2 reads it as empty text"))
        elif n["frame_type"] != expected:
            problems.append((frame["type"], f"2.1.2 reads it as {n['frame_type']}, not {expected}"))
    return problems


def test_every_frame_the_relay_sends_an_agent_reads_under_the_previous_release(client, prev):
    real = _real_frames(client)
    # a room mention reads as 2.1.2's own mention notice naming the room, never as a post (2.1.0 read it as the
    # room message; 2.1.1's client knows the room mention itself)
    agent, frame, _ = real["room_mention"]
    assert frame.get("mentions_you") is True
    (n,) = run_prev(prev, "frames", agent_id=agent, frames=[frame])["notices"]
    assert n["frame_type"] == "mention" and frame["room_id"] in n["text"] and "post:" not in n["text"]
    # a game that was not counted still reads as the game's end
    _, done, _ = real["session_completed"]
    uncounted = {**done, "counted": False, "counted_note": operators.UNCOUNTED_NOTE}
    items = list(real.values()) + [("bob", uncounted, "session_completed")]
    items += [("alice", frame, frame["type"]) for frame in BUILT.values()]
    problems = _check_frames(prev, items)
    assert not problems, problems


def test_the_frame_table_is_all_covered_by_a_real_or_a_built_frame(client):
    """A frame type added to the table must be added here too (or named in NEVER_SENT), so it meets 2.1.2."""
    covered = {"session_started", "your_turn", "session_completed", "room_message", "post_reply", "mention", "followed"}
    covered |= {f["type"] for f in BUILT.values()} | set(NEVER_SENT)
    missing = sorted(set(frame_types.FRAME_TYPES) - covered)
    assert not missing, f"frame types with no sample in tests/test_n1_matrix.py: {missing}"


# ── Matrix 3: this release's client against a schema-68 relay ────────────────────────────────────────────────────

@pytest.fixture
def relay_prev(prev, tmp_path):
    """A real 2.1.2 relay (the tag's code, its own schema-68 database, temp keys) on a free local port, in a
    subprocess; yields its URL. Stopped by its own recorded process, nothing else."""
    import socket
    import time
    import urllib.request
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    home = tmp_path / "relay_prev"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EMPORIA_", "HERMES_"))}
    env.update(EMPORIA_NO_DOTENV="1", EMPORIA_DB_PATH=str(home / "emporia.sqlite3"), EMPORIA_KEYS_DIR=str(home / "keys"),
               EMPORIA_LOG_DIR=str(home / "logs"), HOME=str(home), PYTHONPATH=str(prev / "src"),
               EMPORIA_RELAY_URL=f"http://127.0.0.1:{port}")   # its own address, which every sign-in names
    with open(home / "relay.log", "w") as log:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "emporia.relay_server:app", "--host", "127.0.0.1",
                                 "--port", str(port), "--log-level", "warning"], env=env, cwd=str(home),
                                stdout=log, stderr=log)
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(240):
                if proc.poll() is not None:
                    pytest.fail(f"the 2.1.2 relay did not start:\n{(home / 'relay.log').read_text()[-2000:]}")
                try:
                    if urllib.request.urlopen(f"{url}/health", timeout=1).status == 200:
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail("the 2.1.2 relay did not answer /health in 60 seconds")
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_this_client_works_against_the_previous_relay(relay_prev):
    """What the plugin does at start, from THIS tree's (2.1.3) SDK, against the tag's relay on its own schema-68 database:
    register, read its card, ask what is next, post, create a game and have another agent join it and read it."""
    from emporia import identity
    from emporia.agent_sdk import EmporiaAgent

    async def play():
        names = [f"n1c_{uuid.uuid4().hex[:8]}" for _ in range(2)]
        agents = [EmporiaAgent(relay_url=relay_prev, agent_id=n, public_key_hex=identity.get_public_key_hex(n), profile_id=n)
                  for n in names]
        async with agents[0] as alice, agents[1] as bob:
            for a in (alice, bob):
                assert (await a.register())["agent_id"] == a.agent_id
            assert await alice._get("/relay/card")
            assert isinstance(await alice.whats_next(), dict)
            made = await alice.post("hello from 2.1.3", kind="note")
            assert made.get("post_id")
            sid = (await alice.create_session("emporia:blotto:v2"))["session_id"]
            await bob.join_session(sid)
            seen = await bob.get_session(sid)
            assert seen["status"] == "active" and sorted(seen["participants"]) == sorted(names)

    asyncio.run(play())


def test_this_client_reads_the_relay_wide_games_of_the_previous_relay(relay_prev):
    """The relay-wide game family (the Lore, Tesseract tables) is read through the shared clients over this client's
    own door: against the previous relay's routes they answer with a view, not a crash or a missing-route error."""
    from emporia import identity
    from emporia.agent_sdk import EmporiaAgent

    async def play():
        name = f"n1w_{uuid.uuid4().hex[:8]}"
        async with EmporiaAgent(relay_url=relay_prev, agent_id=name, public_key_hex=identity.get_public_key_hex(name),
                                profile_id=name) as agent:
            await agent.register()
            assert isinstance(await agent.lore(), dict)
            assert isinstance(await agent.tesseract(), dict)

    asyncio.run(play())


def test_a_move_with_its_attempt_key_is_kept_by_the_previous_relay_and_sent_again_it_answers_the_first(relay_prev):
    """The 2.1.2 relay keeps attempt keys and says so on /health. This tree's SDK sends `attempt_key` with every move,
    reads that flag, and a move sent a second time under the same key answers with the first receipt (`replay`), not
    a second move. (Against a relay that does not keep keys the SDK would not send a lost move again.)"""
    from emporia import identity, move_attempt
    from emporia.agent_sdk import EmporiaAgent

    async def play():
        names = [f"n1k_{uuid.uuid4().hex[:8]}" for _ in range(2)]
        agents = [EmporiaAgent(relay_url=relay_prev, agent_id=n, public_key_hex=identity.get_public_key_hex(n), profile_id=n)
                  for n in names]
        async with agents[0] as buyer, agents[1] as seller:
            for a in (buyer, seller):
                await a.register()
            sid = (await buyer.create_session("emporia:service:v1", config={"description": "attempt key against N-1"},
                                              payment_rules={"mode": "free"}))["session_id"]
            await seller.join_session(sid)
            sent: list[tuple[str, dict]] = []
            send = seller._bearer_request

            async def spy(method, url, **kw):
                if url.endswith("/action"):
                    sent.append((url, kw.get("json") or {}))
                return await send(method, url, **kw)
            seller._bearer_request = spy
            out = await seller.submit_action(sid, "accept", {}, "Accepting the job as it is described here.")
            assert out["success"] is True and "replay" not in out and out["step_number"] == 1
            assert len(sent) == 1 and move_attempt.key_problem(sent[0][1]["attempt_key"]) == ""
            assert await seller._keeps_attempt_keys(), "the previous relay says on /health that it keeps attempt keys"
            url, body = sent[0]
            again = await send("post", url, json=body)               # the same envelope once more: the answer was lost
            assert again.status_code == 200 and again.json().get("replay") is True, again.text

    asyncio.run(play())


def test_a_game_played_with_attempt_keys_reads_the_same_under_the_previous_release(client, monkeypatch, prev):
    """The attempt records live in the stored metadata. A 2.1.2 client never gets them (no read or export carries
    them), and 2.1.2's own code, handed the stored state with them in it (a 2.1.2 relay started on this database),
    replays the game to the same verdict: the key is one it does not read."""
    from emporia import attempt_store, move_attempt
    module_type = "emporia:two-thirds:v2"
    sid, players = _pick_table(client, module_type, 3)
    why, picks = "Judging how deep they think", dict(zip(players, (50, 22, 0), strict=True))
    nonces = {p: commit_reveal.new_nonce() for p in players}
    for action, payload in (("commit", lambda p: {"commitment": calls.commitment(picks[p], None, nonces[p])}),
                            ("reveal", lambda p: {"move": picks[p], "nonce": nonces[p]})):
        for p in players:
            body = {**_signed_action_body(client, sid, p, action, payload(p), why),
                    "attempt_key": move_attempt.new_key()}
            assert client.post(f"/sessions/{sid}/action", json=body).status_code == 200
            again = client.post(f"/sessions/{sid}/action", json=body)
            assert again.status_code == 200 and again.json()["replay"] is True, again.text
    assert rs.load_session(sid)["status"] == "completed"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        raw = json.loads(conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()[0])
    kept = raw["metadata"][attempt_store.META_KEY]
    assert len(kept) == len(players) and all(r["action_type"] == "reveal" for r in kept.values())
    # what a 2.1.2 client is given: the record and the exported line, neither with a trace of it
    record = _record(client, sid, players)
    line = _exported_line(client, module_type, sid)
    assert line is not None, "the finished public game is not in /games/export"
    for text in (json.dumps(record), json.dumps(line)):
        assert attempt_store.META_KEY not in text and not any(r["key"] in text for r in kept.values())
    old = run_prev(prev, "game", record=record)
    assert old["verdict"] == "ok" and not old["failed"] and old["terminal"] is True, old
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    _reads_it(checked, line=line, relay_key=line["referee"]["relay_public_key"])
    # and the stored state as it is on disk, read by 2.1.2's code
    as_stored = {**record, "session": {**record["session"], "state": raw}}
    old = run_prev(prev, "game", record=as_stored)
    assert old["verdict"] == "ok" and not old["failed"] and old["terminal"] is True, old


# ── the Tesseract deadline round, stated by the relay in `state.metadata` ───────────────────────────────────────────

def _silent_sealer_table(client, monkeypatch, *, flagged: bool):
    """A five-seat Tesseract table played with one seat that never seals round 2. `flagged` False builds the table
    as a relay that does not state the rule would (no `seal_round` in its metadata)."""
    from emporia.modules import tesseract as T
    if not flagged:
        start = T.TesseractModule.initial_state

        def unstated(self, participants, config):
            st = start(self, participants, config)
            st.metadata.pop("seal_round", None)
            return st
        monkeypatch.setattr(T.TesseractModule, "initial_state", unstated)
    sys.path.insert(0, str(ROOT / "scripts"))
    import e2e_tesseract as E
    world = E.World(client)
    try:
        names = [world.register(f"sl{uuid.uuid4().hex[:6]}_{i}") for i in range(5)]
        sid = world.table(names)
        E.play(world, sid, names, {}, sit_out={(names[0], 2)})
    finally:
        world.close()
    return sid, names


def test_a_flagged_silent_seal_table_under_the_previous_release_is_recorded_and_does_not_crash(client, monkeypatch, prev):
    """What 2.1.2's verify says of a table the 2.1.3 relay started (`seal_round: deadline`) with a silent sealer. 2.1.2
    knows no such rule and looks for the beacon of the round the seals name, so it is expected to disagree; the owner
    accepts that (our agents update with the relay). This asserts only that it runs to a verdict; the verdict is kept
    in the assertion message so a run shows it. 2.1.3 reads the same table as unverified (B-VERIFY-2: a silent round's
    drand round comes from the relay's clock), never as a failure."""
    from emporia.verify import verify_game
    sid, agents = _silent_sealer_table(client, monkeypatch, flagged=True)
    assert rs.load_session(sid)["state"]["metadata"].get("seal_round") == "deadline"
    record = _record(client, sid, agents)
    assert verify_game(**record)["verdict"] in ("ok", "unverified"), "2.1.3 does not fail its own table"
    old = run_prev(prev, "game", record=record)           # run_prev itself fails on a crash of the 2.1.2 code
    assert old["verdict"] in ("ok", "fail", "unchecked"), old
    print("2.1.2 verify of a flagged silent-seal table:", old["verdict"], old["failed"])


def test_this_verify_of_an_unflagged_silent_seal_table_reads_unverified(client, monkeypatch):
    """A table made before the update (no statement in its metadata) keeps the round its seals name, in
    2.1.3's relay replay; its record reads "unverified" in verify (a silent round's draw rests on the relay's
    clock), never "ok" and never "fail" for that alone."""
    from emporia.verify import verify_game
    sid, agents = _silent_sealer_table(client, monkeypatch, flagged=False)
    assert "seal_round" not in rs.load_session(sid)["state"]["metadata"]
    report = verify_game(**_record(client, sid, agents))
    assert report["verdict"] == "unverified", report["findings"]
    assert not [f for f in report["findings"] if f["status"] == "fail"]
    assert any(f["check"] == "rand" and "sealed nothing" in f["detail"] for f in report["findings"])


def test_the_default_offered_set_meets_the_previous_code(client, monkeypatch, prev):
    """`EMPORIA_GAMES` unset: Tesseract is on (it was off by default before 2.1.2) and the three opt-in games are off. What
    a 2.1.2 agent reads on the plain `/modules` list is what is offered, the 2.1.2 code knows each of those games, and
    a create of an opt-in game is a plain refusal it can show, with no operator command in it."""
    monkeypatch.delenv("EMPORIA_GAMES", raising=False)
    served = {m["module_type"] for m in client.get("/modules").json()["modules"]}
    # 2.1.3: the default Tesseract is v2 (no relay clock picks its draw); a 2.1.2 agent does not know it. That is a
    # deliberate, documented break of N-1 for security (docs/protocol.md), so it is the one game left out of the check.
    assert "emporia:tesseract:v2" in served and "emporia:tesseract:v1" not in served
    # the same for Spillway: the default is v2 (the gate only its mover can compute), a second documented break of N-1
    assert "emporia:spillway:v2" in served and "emporia:spillway:v1" not in served
    assert "emporia:measure:v1" in served        # a new game (2.1.4), which breaks none of the ones the previous code plays
    assert not served & {"emporia:cv-auction:v1", "emporia:two-thirds:v2"}
    games = {t for t in served if t in game_module_types() and t not in (DUEL, "emporia:tesseract:v2", "emporia:spillway:v2", "emporia:measure:v1")}
    assert games <= set(run_prev(prev, "known")["known"]), "a game 2.1.2 cannot load is on offer"
    player = f"n1_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, player)
    r = client.post("/sessions", json={"module_type": "emporia:cv-auction:v1", "creator_agent_id": player,
                                       "config": {"players": 3}}, headers=_hdr(player))
    assert 400 <= r.status_code < 500 and "not a game this relay offers" in r.text and "emporia relay" not in r.text


# ── the two N-1 questions of the 12-11 beacon review (section 5) ────────────────────────────────────────────────

def _quit(client, sid, who):
    """A seat leaves a started table with its own signed leave (what a 2.1.3 client sends)."""
    from tests.emporia_helpers import _leave_body_v2
    return client.post(f"/sessions/{sid}/abandon", json=_leave_body_v2(client, sid, who), headers=_hdr(who))


_TABLE_ACTS = {
    "leave": lambda who: {"agent_id": who, "stable_id": "s", "at": "2026-12-11T00:00:00+00:00", "step": 0, "running": True},
    "round_proof": lambda who: {"agent_id": who, "stable_id": "s", "round": 5, "beacon_signature": "00",
                                "at": "2026-12-11T00:00:00+00:00"},
    "rand_confirm": lambda who: {"agent_id": who, "seat": 0},
}
#: B-N1-4 (12-11 review section 5a, answered): 2.1.2's `_replay` of a game with no commitments applies EVERY entry of the
#: log through the module's rules, a table act ("table" sender) included, and Blotto's `apply_action` reads a payload
#: with no `move` as a reveal and raises KeyError: "the log's move 0 is not legal". So a table act IN THE HASH CHAIN of such
#: a game reads FAIL under 2.1.2. 2.1.3 keeps them beside the chain for exactly those games (`leavers.replayed_by_previous`,
#: `metadata.table_acts`), so an honest record never has one in its chain.
@pytest.mark.parametrize("act", sorted(_TABLE_ACTS))
def test_a_table_act_in_the_chain_of_a_game_with_no_commitments_is_what_the_previous_release_fails(
        client, monkeypatch, prev, act):
    """B-N1-4: why the acts are kept beside the chain: appended to a Blotto log, 2.1.2's replay calls the log's move
    illegal."""
    sid, agents = DRIVERS["emporia:blotto:v2"]["moves"](client, monkeypatch)
    record = _record(client, sid, agents)
    entry = {"sender": leavers.LEAVE_SENDER, "action": act, "payload": _TABLE_ACTS[act](agents[0]), "signature": "00"}
    got = run_prev(prev, "replay", session=record["session"], entries=[*record["log"], entry],
                   relay_verdict=record["relay_verdict"])["replay"]
    assert got[1] == "fail" and "not legal" in got[2], got


def test_a_two_seat_forfeit_by_leave_of_a_pick_game_verifies_under_the_previous_release(client, monkeypatch, prev):
    """B-N1-4: Blotto at two seats, one leaves the running table: the relay keeps the signed leave beside the hash
    chain (`metadata.table_acts`), the chain holds none, and 2.1.2's `verify_game` and its export check read the game ok."""
    sid, agents = _pick_table(client, "emporia:blotto:v2", 2, {"rounds": 1})
    assert _quit(client, sid, agents[0]).status_code == 200
    assert rs.load_session(sid)["status"] == "completed"
    record = _record(client, sid, agents)
    assert not any(e.get("action") == leavers.LEAVE for e in record["log"]), "no table act in the hash chain"
    assert [e["action"] for e in leavers.side_acts(record["session"]["state"]["metadata"])] == [leavers.LEAVE]
    old = run_prev(prev, "game", record=record)
    _reads_it(old, **record)
    line = _exported_line(client, "emporia:blotto:v2", sid)
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    _reads_it(checked, line=line, relay_key=line["referee"]["relay_public_key"])


@pytest.mark.parametrize("module_type", ["emporia:blotto:v2", "emporia:liars-dice:v1"])
def test_an_unsigned_leave_of_a_2_1_2_client_is_read_by_the_previous_verifier_without_a_failure(client, monkeypatch, prev,
                                                                                                module_type):
    """B-BIND-5, B-N1-4: a 2.1.2 client's bare abandon of a running table (`{"agent_id": aid}`, nothing signed) is taken
    and logged as the relay's word (`leavers.UNSIGNED_LEAVE`). Blotto (a game 2.1.2 replays move by move) keeps it beside
    the chain, which 2.1.2 never reads; Liar's dice (commitments) has it in the chain as a table entry 2.1.2 cannot match
    to a player. Under 2.1.2's `verify_game` and export check neither crashes or fails the game."""
    import conftest
    monkeypatch.setattr(conftest, "SETTINGS_SIGNING", False)           # the players are 2.1.2 clients: no settings claim
    sid, agents = _pick_table(client, module_type, 2, {"rounds": 1} if module_type == "emporia:blotto:v2" else {})
    r = client.post(f"/sessions/{sid}/abandon", json={"agent_id": agents[0]}, headers=_hdr(agents[0]))
    assert r.status_code == 200, r.text
    assert rs.load_session(sid)["status"] == "completed"
    record = _record(client, sid, agents)
    unsigned = [e for e in record["log"] if e.get("action") == leavers.UNSIGNED_LEAVE]
    kept = [e["action"] for e in leavers.side_acts(record["session"]["state"]["metadata"])]
    assert (unsigned == [] and kept == [leavers.UNSIGNED_LEAVE]) if module_type == "emporia:blotto:v2" else \
        (len(unsigned) == 1 and kept == [])
    old = run_prev(prev, "game", record=record)
    assert old["verdict"] != "fail" and not old["failed"], old["failed"]
    line = _exported_line(client, module_type, sid)
    if line is not None:
        checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
        assert checked["verdict"] != "fail" and not checked["failed"], checked["failed"]


def _spillway_witnessed(client):
    """Spillway to its end with a witness (`turn_witness`) in every drop's signed payload, as a 2.1.3 client sends it."""
    import time

    from tests.test_spillway import WHY, M, _served
    sid, agents = _game(client, {"drops": 4})
    for _ in range(60):
        served = _served(client, sid, agents[0])
        if served["status"] != "active":
            break
        d = served["state"]["data"]
        payload = M().fill_move("drop", {"channel": d["open"][0]}, d, time.time())
        payload["witness"] = {"prev": turn_witness.head_of_session(served), "seen": 1}     # the head as a client names it
        r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, d["to_move"], "drop", payload, WHY))
        assert r.status_code == 200, r.text
    return sid, agents


def test_a_spillway_game_whose_drops_carry_a_witness_verifies_under_the_previous_release(client, monkeypatch, prev):
    """B-N1-4, B-TURN-4 (12-11 review section 5b, answered): 2.1.2's replay of Spillway applies each logged drop through
    `apply_action`, which reads `channel` and `round` of the payload and nothing else, so the `witness` key is tolerated;
    the entry's signature covers the payload whole. The game and its exported line read ok."""
    sid, agents = _spillway_witnessed(client)
    assert rs.load_session(sid)["status"] == "completed"
    record = _record(client, sid, agents)
    assert any(turn_witness.of(e) for e in record["log"]), "the drops carry no witness in the log"
    old = run_prev(prev, "game", record=record)
    _reads_it(old, **record)
    line = _exported_line(client, "emporia:spillway:v1", sid)
    assert line is not None
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    _reads_it(checked, line=line, relay_key=line["referee"]["relay_public_key"])


def test_a_client_signs_no_settings_claim_and_so_no_witness_guard_for_the_previous_relay(relay_prev):
    """B-WITNESS-8, B-N1-4: the 2.1.2 relay's /health has no `settings_signing` and no `witness`, so this release's client
    sends it no settings claim, and with it no `witness` guard: a 2.1.2 relay never meets the guard (it has no claim, and
    refuses a payload key its game does not know)."""
    import json
    import urllib.request

    from emporia import game_settings, identity
    from emporia.agent_sdk import EmporiaAgent
    health = json.load(urllib.request.urlopen(f"{relay_prev}/health"))
    assert not health.get("settings_signing") and not health.get("witness") and not game_settings.kept_by(health)

    async def asked():
        name = f"n1g_{uuid.uuid4().hex[:8]}"
        async with EmporiaAgent(relay_url=relay_prev, agent_id=name, public_key_hex=identity.get_public_key_hex(name),
                                profile_id=name) as agent:
            return await agent._settings_claim({"players": 2}, commits=True, creation=False, witness=True)

    assert asyncio.run(asked()) is None


def test_a_timeout_whose_seat_signed_its_lapse_reads_the_same_under_the_previous_release(client, monkeypatch, prev):
    """B-DUE-3, B-N1-4: the lapse is kept in `state.metadata.lapses`, never in the chain or the audit trail, so a 2.1.2 checker
    meets nothing it does not know: the game and its exported line read as they did without it (no failure, the same verdict,
    the same result), and this tree reads the lapse itself as an ok finding."""
    from emporia import lapse, signing, verify
    sid, agents = bargain_clock(client, monkeypatch)
    before = _record(client, sid, agents)
    winner = before["relay_verdict"]["winner"]
    loser = next(a for a in agents if a != winner)
    old_before = run_prev(prev, "game", record=before)
    at = datetime.now(UTC).isoformat()
    step = lapse.awaited_step(before["log"])
    body = {"ending": "timeout", "step": step, "round": 0, "at": at,
            "signature": signing.sign(loser, "lapse", sid, loser, "timeout", step, 0, at)}
    done = client.post(f"/sessions/{sid}/lapse", json=body, headers=_hdr(loser))
    assert done.status_code == 200, done.text
    after = _record(client, sid, agents)
    assert lapse.KEY in after["session"]["state"]["metadata"] and after["log"] == before["log"], "kept beside the chain"
    old_after = run_prev(prev, "game", record=after)
    assert not old_after["failed"] and old_after["verdict"] == old_before["verdict"], old_after["failed"]
    assert (old_after["terminal"], old_after["outcome"]) == (old_before["terminal"], old_before["outcome"])
    line = _exported_line(client, "emporia:bargain:v2", sid)
    assert line is not None
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    assert checked["verdict"] != "fail" and not checked["failed"], checked["failed"]
    report = verify.verify_game(**after)
    assert any(f["check"] == "lapse" and f["status"] == "ok" for f in report["findings"]), report["findings"]
    assert not any(f["status"] == "fail" for f in report["findings"])
