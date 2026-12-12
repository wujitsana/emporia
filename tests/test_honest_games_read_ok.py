"""B-VERIFY-12: an honest game, played to its normal end by 2.1.3 clients that all move in time and reveal, reads "ok" in
EVERY reader, for EVERY game the relay offers, with nothing left unchecked.

So that no later feature can quietly add a step that rests on the relay's word: a new game (it must name a row here, or
`test_every_game_the_relay_offers_has_an_honest_row_here` fails), a new check, a new field of the record. The only
endings that may read "unverified" are the ones listed in `ALLOWED_UNVERIFIED`, each tied to its spec rule and to the test
that shows it.

The games are the ones `emporia relay games` lists (`game_kit.offered.session_names`): every registered game module that
a table can take, the opt-in ones too (`tesseract-v1` and `spillway-v1` are listed, off by default, and read like the
rest). The Lore is a relay-wide game, not a table: it has no session record and its own checker
(`scripts/verify_lore.py`), so it is outside this file.

What is played, through the harness the contract suite uses (`tests/beacon_chain.py`: the test beacon and the driver
that enters and plays every move through the agent's own tools, a witness on every act, the closed-table confirmation
declared):

* each game that draws from the beacon (`beacon_chain.GAMES`: Bargain, Liar's Dice, the common-value auction, both
  Spillways, both Tesseracts, dealt Blotto) at its driver row's seats, and again at three or more seats where the game
  allows them (`MANY`); every act through the client path, the game ended by its own moves (never the clock, never a
  leave: `_normal_end`);
* each game that draws nothing (two-thirds, Blotto not dealt) by the signed commit-reveal the N-1
  matrix drives (`tests/test_n1_matrix.py: pick_driver`).

Then every reader of the finished game must say ok, with no unchecked finding:

* `game`: `verify_game` (`emporia.verify`) on the record `verify_session` fetches;
* `line`: `verify_line` (`emporia.game_export`) on the exported line;
* `record`: `beacon_game.check_record`, the one record check the others call (the draws, the commitments, the rounds);
* `witness`: the witness reader (`beacon_game.witness_finding`, which is `turn_witness.read` on the signed log) and a
  witness on every move;
* `script`: `scripts/verify_beacon.py --offline` (its verdict, which folds `verify_game`'s in);
* `tool`: the agent's `verify` tool (`mcp_tools/audit.py`), on a relay that serves the record, its keys and its result.

A failure names the game, the reader and each finding that was not ok. A game that draws nothing has no `record`,
`witness` or `script` reading (nothing to read); the file says so and checks the record check answers none.

Already proved for some games by the suites this reuses: `tests/test_turn_witness.py::
test_an_honest_game_of_each_drawing_game_reads_ok_in_all_three_readers` (every drawing game, two or three seats,
`verify_game`, `verify_line` and the script), `tests/test_beacon_properties.py::
test_an_honest_schedule_reads_ok_in_every_reader_and_serves_nothing_before_its_round` (random schedules),
`tests/test_game_settings.py::test_an_honest_game_of_clients_that_sign_their_settings_carries_every_claim_and_reads_ok`
(B-VERIFY-11). This file adds what they do not: the registry check (every game offered has a row), the pick games, three
or more seats of the games that allow them, `check_record` and the witness reader on their own, the `verify` tool, zero
unchecked findings (not only a verdict), and the list of endings that may read "unverified".
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

import pytest

from emporia import beacon_game, game_export, turn_witness, verify
from emporia.game_kit import leavers, offered
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests import test_n1_matrix as n1
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.sample_game import DUEL

pytestmark = pytest.mark.real_beacon

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "beacon-spec.md"
BLOTTO = F.BLOTTO

READERS = ("game", "line", "record", "witness", "script", "tool")

# ── the rows: every game the relay offers, at its seats ─────────────────────────────────────────────────────

#: Three or more seats of the games that allow them: (the driver row's game, seats, the setting that names them).
#: Bargain, Spillway and dealt Blotto are games of two seats; the auction and Tesseract start at three.
MANY: dict[str, tuple[str, int, dict[str, Any]]] = {
    f"{F.DICE}@3": (F.DICE, 3, {"players": 3}),
    f"{F.AUCTION}@5": (F.AUCTION, 5, {"players": 5}),
    f"{F.TESSERACT}@4": (F.TESSERACT, 4, {"players": 4}),
    f"{F.TESSERACT2}@4": (F.TESSERACT2, 4, {"players": 4}),
}

#: Games that draw nothing, played by commit and reveal: row -> (module type, seats, picks, config). Dealt Blotto is a
#: beacon game above; Blotto played without a deal draws nothing.
PICKS: dict[str, tuple[str, int, tuple[Any, ...], dict[str, Any] | None]] = {
    "emporia:two-thirds:v2": ("emporia:two-thirds:v2", 3, (50, 22, 0), None),
    "emporia:blotto:v2 (not dealt)": (BLOTTO, 2, tuple(n1.BLOTTO_FIELDS), {"rounds": 1}),
}


def _rows() -> dict[str, BC.Game]:
    rows = dict(BC.GAMES)
    for row, (module_type, seats, config) in MANY.items():
        rows[row] = dataclasses.replace(BC.GAMES[module_type], seats=seats, config=config)
    return rows


ROWS = _rows()

#: (row, reader) -> a finding of this file's own, reported to the beacon gate: honest play reads not-ok there today. The
#: reader must still say not-ok (strict: a gap that closes is taken out of this table, so it never outlives the fault).
KNOWN_GAPS: dict[tuple[str, str], str] = {
    (BLOTTO, "script"): (
        "dealt Blotto: no player commits, so `signed_commitments` has nothing to tie a key to and "
        "`pinned_keys` returns None (scripts/verify_beacon.py:63), and the script says UNVERIFIED \"commitment "
        "signatures: not checked\" (scripts/verify_beacon.py:216) for a game with nothing to check. Exit 3 for an honest "
        "game; `verify_game` and the export check read it ok. Also: tests/test_beacon_properties.py:166 accepts "
        "unverified here while tests/test_turn_witness.py::test_an_honest_game_of_each_drawing_game_reads_ok_in_all_three_readers "
        "wants ok."),
}


# ── the endings that may read "unverified" ──────────────────────────────────────────────────────────────────

#: Ending -> (the spec rule that says it reads "unverified", the test that shows it). Honest play to the normal end is none
#: of these. Every other ending, and every normal end, reads ok. `test_the_unverified_endings_are_tied_to_their_rule_and_test`
#: checks each rule is a heading of docs/beacon-spec.md and each test exists.
ALLOWED_UNVERIFIED: dict[str, tuple[str, str]] = {
    "the clock ended the game (a move or a reveal never came: the relay's clock is the relay's word, honest timeouts "
    "read unverified)":
        ("B-VERIFY-9", "tests/test_beacon_review_verifier.py::"
                       "test_a_clock_end_naming_another_winner_on_a_game_the_rules_cannot_decide_never_reads_ok"),
    "a clock end is stored once and adds nothing to the replayed data":
        ("B-LOST-6", "tests/test_verify_safe_ends.py::test_the_clock_end_changes_nothing_in_the_stored_data"),
    "a silent seat (a Tesseract seat that sealed or opened nothing: the relay may have refused it)":
        ("B-TURN-5", "tests/test_tesseract_v2.py::test_the_relays_times_never_move_a_v2_draw"),
    "a lost round (the relay ended the game as a void because it could not read a drand round)":
        ("B-LOST-2", "tests/test_record_integrity.py::test_a_beacon_lost_void_reads_unverified_for_hidden_draws_and_dealt_blotto"),
    "an act with no witness (an older client's: its place in the log rests on the relay; Tesseract v2 fails it instead)":
        ("B-WITNESS-7", "tests/test_turn_witness.py::test_a_2_1_2_style_record_reads_unverified_and_never_ok_or_fail"),
    "an act of a newer version this release cannot read (no honest 2.1.3 game holds one; a future lapse or box reads unverified here)":
        ("B-ZERO-2", "tests/test_unknown_acts.py::"
                     "test_an_act_of_a_newer_version_reads_unverified_in_every_reader_of_every_game"),
    "a move whose named round no other seat's witness covers (a seat that first read it after the round was public)":
        ("B-WITNESS-3", "tests/test_turn_witness.py::test_the_margin_is_one_round_and_defined_once"),
    "a game whose players signed no set of earlier commitments and no settings (a 2.1.2 client's)":
        ("B-N1-4", "tests/test_game_settings.py::test_a_game_of_2_1_2_clients_reads_unverified_never_ok_and_never_fail"),
    "a game with no declared result, or a record with no signed log (nothing to compare the result with)":
        ("B-VERIFY-9", "tests/test_beacon_review_verifier.py::test_a_game_with_no_declared_result_is_unchecked_never_a_silent_pass"),
}


def _spec_rules() -> set[str]:
    return set(re.findall(r"^### (B-[A-Z0-9]+-\d+)\s*$", SPEC.read_text(encoding="utf-8"), re.M))


def test_the_unverified_endings_are_tied_to_their_rule_and_test():
    """B-VERIFY-12: the endings that may read "unverified" are a closed list; each names a rule of the spec and a test that
    exists, so the boundary of this file is stated and checked."""
    rules, bad = _spec_rules(), []
    for ending, (rule, named) in ALLOWED_UNVERIFIED.items():
        path, _, name = named.partition("::")
        source = (ROOT / path).read_text(encoding="utf-8") if (ROOT / path).exists() else ""
        if rule not in rules:
            bad.append(f"{ending}: {rule} is not a rule of docs/beacon-spec.md")
        if not re.search(rf"^\s*def {re.escape(name)}\(", source, re.M):
            bad.append(f"{ending}: {named} does not exist")
    assert not bad, "\n".join(bad)


# ── every game the relay offers has a row ───────────────────────────────────────────────────────────────────


def _offered_types() -> dict[str, str]:
    """{short name: module type} of every game a table can take, as `emporia relay games` lists them (the suite's own
    sample game left out)."""
    load_bundled_modules()
    found = {n: offered.module_of(n) for n in offered.session_names()}
    return {n: t for n, t in found.items()
            if t and t != DUEL and MODULE_REGISTRY[t].__module__.startswith("emporia.modules.")}


def test_every_game_the_relay_offers_has_an_honest_row_here():
    """B-VERIFY-12: a game that a relay can list has a row here (a beacon driver row, or a pick game), so a new game
    cannot join the registry without its honest play being read by every reader."""
    names = _offered_types()
    assert names, "the offered-games registry lists no game"
    covered = set(BC.GAMES) | {m for m, *_ in PICKS.values()}
    missing = {n: t for n, t in names.items() if t not in covered}
    assert not missing, f"offered games with no honest-play row in tests/test_honest_games_read_ok.py: {missing}"
    stale = covered - set(names.values())
    assert not stale, f"rows for games the relay no longer lists: {sorted(stale)}"
    for name in ("tesseract-v1", "spillway-v1"):       # the opt-in v1 games: listed, off by default, read like the rest
        if name in names:
            assert offered.universe()[name] is False, f"{name} is on by default now: say so in the module docstring"
            assert names[name] in BC.GAMES, f"{name} is listed and has no honest row"


# ── the readers ─────────────────────────────────────────────────────────────────────────────────────────────


def _not_ok(report: dict[str, Any]) -> list[str]:
    """Every finding of a `verify_game` or `verify_line` report that is not ok, and the verdict when it says so alone."""
    out = [f"{f['check']} {f['status']}: {f['detail']}" for f in report["findings"] if f["status"] != "ok"]
    if report["verdict"] != "ok" and not out:
        out.append(f"verdict {report['verdict']} with every finding ok")
    if report.get("unchecked"):
        out.append(f"{report['unchecked']} finding(s) unchecked")
    return out


def _stated(got: tuple[str, str] | None, what: str) -> list[str]:
    if got is None:
        return [f"{what} read nothing for a game that draws"]
    return [] if got[0] == beacon_game.OK else [f"{what} {got[0]}: {got[1]}"]


def _read_game(p: F.Played) -> list[str]:
    try:
        return _not_ok(verify.verify_game(**p.record))
    except Exception as exc:  # noqa: BLE001 - a record the reader cannot read is a finding of this suite
        return [f"verify_game raised {type(exc).__name__}: {exc}"]


def _read_line(p: F.Played) -> list[str]:
    if p.line is None:
        return ["the finished public game is not in /games/export"]
    key = (p.line.get("referee") or {}).get("relay_public_key")
    try:
        return _not_ok(game_export.verify_line(p.line, key))
    except Exception as exc:  # noqa: BLE001
        return [f"verify_line raised {type(exc).__name__}: {exc}"]


def _read_record(p: F.Played) -> list[str]:
    session, log = p.record["session"], p.record["log"]
    try:
        return _stated(beacon_game.check_record(F.module_of(p.module_type), session, dict(p.record["public_keys"]),
                                                p.record["relay_verdict"], log), "check_record")
    except Exception as exc:  # noqa: BLE001
        return [f"check_record raised {type(exc).__name__}: {exc}"]


def _read_witness(p: F.Played) -> list[str]:
    session, log = p.record["session"], p.record["log"]
    bare = [f"entry {i} ({e.get('sender')} {e.get('action')}) carries no witness"
            for i, e in enumerate(log) if isinstance(e, dict) and "step_number" in e and turn_witness.of(e) is None]
    try:
        got = beacon_game.witness_finding(F.module_of(p.module_type), session, leavers.with_side_acts(session, log))
    except Exception as exc:  # noqa: BLE001
        return [*bare, f"the witness reader raised {type(exc).__name__}: {exc}"]
    return [*bare, *_stated(got, "the witness reader")]


def _read_script(p: F.Played, monkeypatch, capsys) -> list[str]:
    got = F.read_script(p.sid, p.record["session"], p.record["log"], p.docs, monkeypatch, capsys, tail=200_000)
    if got.verdict == F.OK:
        return []
    lines = [ln.strip() for ln in got.why.splitlines() if ln.strip().startswith(("UNVERIFIED", "FAIL"))]
    return lines or [f"scripts/verify_beacon.py read {got.verdict}: {got.why[-300:]}"]


def _read_tool(tool, agent: str, sid: str) -> list[str]:
    """The agent's `verify` tool on the game, through the client path (`mcp_tools/audit.verify_session`)."""
    try:
        got = tool(agent, "verify", "session", sid)
    except Exception as exc:  # noqa: BLE001
        return [f"the verify tool raised {type(exc).__name__}: {exc}"]
    if got.get("success") is True and got.get("verdict") == "ok" and not got.get("unchecked") and not got.get("problems"):
        left = [n for n in got.get("not_checked", []) if n != verify.ARRIVAL]
        return [f"not checked: {n}" for n in left]
    return [f"the verify tool read {got.get('verdict', got)}",
            *[f"problem: {x}" for x in got.get("problems") or []],
            *[f"not checked: {n}" for n in got.get("not_checked") or [] if n != verify.ARRIVAL]]


def _normal_end(session: dict[str, Any]) -> str:
    """Why the game did not end by its own moves ("" when it did): a clock end, a void, a forfeit or a leave. A stored
    end (`clock_end`) whose result is the rules' own is normal: the last draw's round is published after the last act
    (the turn lead), so the relay ends the table when it lands and stores the end it read then."""
    abnormal = verify.CLOCK_TERMINATIONS | {"void", "left", "abandoned"}
    outcome = session.get("outcome") or {}
    meta = (session.get("state") or {}).get("metadata") or {}
    if outcome.get("termination") in abnormal:
        return f"ended by {outcome.get('termination')}"
    if (meta.get("clock_end") or {}).get("termination") in abnormal or meta.get("left") or meta.get("beacon_lost"):
        return f"the relay marked the end ({sorted(k for k in ('clock_end', 'left', 'beacon_lost') if meta.get(k))})"
    return ""


def _judge(row: str, module_type: str, found: dict[str, list[str]]) -> None:
    """Every reader read ok, except the known gaps, which must still read not ok."""
    wrong, closed = [], []
    for reader, findings in found.items():
        if (module_type, reader) in KNOWN_GAPS:
            if not findings:
                closed.append(f"[{reader}] reads ok now: take ({module_type!r}, {reader!r}) out of KNOWN_GAPS")
            continue
        if findings:
            wrong.append(f"[{reader}] " + " | ".join(findings))
    assert not closed, f"{row}: " + "; ".join(closed)
    assert not wrong, (f"{row}: honest play to its normal end must read ok, with nothing unchecked, in every reader; "
                       "not ok: " + "; ".join(wrong))


# ── the tests ───────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("row", list(ROWS))
def test_an_honest_game_of_every_beacon_game_reads_ok_in_every_reader(relay, monkeypatch, capsys, row):  # noqa: F811
    """B-VERIFY-12: each game that draws from the beacon, played through the client path to its normal end by clients
    that all move in time and reveal, reads ok in `verify_game`, the export check, `check_record`, the witness reader,
    `scripts/verify_beacon.py` and the `verify` tool, with no finding unchecked."""
    game = ROWS[row]
    t = relay.table(game).open().deal()
    end = t.play()
    assert end["status"] == "completed", f"{row}: the honest table did not finish: {end.get('status')} {t.last}"
    played = F.played_from(relay, t)
    assert not (why := _normal_end(played.record["session"])), f"{row}: not played to its normal end: {why}"
    assert len(played.agents) == game.seats and len(played.record["session"]["participants"]) == game.seats
    found = {"game": _read_game(played), "line": _read_line(played), "record": _read_record(played),
             "witness": _read_witness(played), "script": _read_script(played, monkeypatch, capsys),
             "tool": _read_tool(t.tool, played.agents[0], played.sid)}
    assert set(found) == set(READERS)
    _judge(row, game.module_type, found)


@pytest.mark.parametrize("row", list(PICKS))
def test_an_honest_game_of_every_game_that_draws_nothing_reads_ok(relay, monkeypatch, row):  # noqa: F811
    """B-VERIFY-12: two-thirds and Blotto played without a deal (commit and reveal, signed) end by their
    moves and read ok in `verify_game`, the export check and the `verify` tool, with no finding unchecked. They draw
    nothing: the record check answers none, there is no witness to read and the beacon script has no round to check."""
    module_type, seats, picks, config = PICKS[row]
    sid, agents = n1.pick_driver(module_type, seats, picks, config)["moves"](relay.client, monkeypatch)
    record = n1._record(relay.client, sid, agents)
    assert record["session"]["status"] == "completed", f"{row}: the honest table did not finish"
    assert not (why := _normal_end(record["session"])), f"{row}: not played to its normal end: {why}"
    played = F.Played(module_type, sid, agents, record, n1._exported_line(relay.client, module_type, sid), {})
    table = BC.Table(relay.chain, BC.GAMES[BLOTTO], relay._post, transport=relay.wire)
    found = {"game": _read_game(played), "line": _read_line(played), "tool": _read_tool(table.tool, agents[0], sid)}
    drawn = beacon_game.check_record(F.module_of(module_type), record["session"], dict(record["public_keys"]),
                                     record["relay_verdict"], record["log"])
    found["record"] = [] if drawn is None else [f"check_record read {drawn[0]} for a game that draws nothing: {drawn[1]}"]
    _judge(row, module_type, found)
