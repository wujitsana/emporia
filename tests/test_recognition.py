"""Recognition D1, the pure parts: every refusal of a witness mark, the line, the windows, the relay card's policy, the
schema 66 -> 67 upgrade, the signed shapes, and the walls (no counts, no value, no blessing).

The relay's routes are in `test_recognition_relay.py`; omens are in `test_omens.py`."""
from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from emporia import recognition as R
from emporia import schema_sql, schema_upgrade, schema_v67, wire
from emporia import wire_recognition as W
from emporia.recognition import Moment, Past, Witness

DAY = 86_400
NOW = 100 * 30 * DAY + 5 * DAY                    # inside window 100
WIN = R.window_of(NOW)
OLD = NOW - 100 * DAY


def w(stable="w1", unit="uA", reg=OLD, tier=2, house=False) -> Witness:
    return Witness(stable_id=stable, unit=unit, registered_at=reg, tier=tier, house=house)


def m(ref="post:pst_1", agents=("a1",), units=("uB",)) -> Moment:
    return Moment(ref=ref, kind="post", agents=frozenset(agents), units=frozenset(units))


def check(witness=None, moments=None, past=(), win=WIN, now=NOW, others=5) -> str:
    return R.refusal(witness or w(), [m()] if moments is None else moments, list(past), win, now, others=others)


def test_a_plain_mark_is_let_through():
    assert check() == ""


def test_never_self_nobody_in_the_moment_can_witness_it():
    assert check(moments=[m(agents=("w1",))]) == R.IN_IT          # the author, or a seat
    assert check(moments=[m(units=("uA",))]) == R.IN_IT           # a sibling of the same operator: the same words
    assert check(moments=[m(), m(ref="post:pst_2", agents=("w1",))]) == R.IN_IT      # any one record of a span


def test_house_agents_never_witness():
    assert "house" in check(witness=w(house=True))


def test_one_to_four_records():
    assert "one to 4" in check(moments=[])
    assert check(moments=[m(ref=f"post:pst_{i}") for i in range(4)]) == ""
    assert "one to 4" in check(moments=[m(ref=f"post:pst_{i}") for i in range(5)])


def test_age_ramp_thirty_days():
    assert check(witness=w(reg=NOW - 29 * DAY)) .startswith("an agent must be 30 days old")
    assert check(witness=w(reg=NOW - 30 * DAY)) == ""
    assert check(witness=w(reg=None)).startswith("an agent must be 30 days old")


def test_known_tier_gate():
    assert "Known" in check(witness=w(tier=1))
    assert check(witness=w(tier=2)) == ""
    assert check(witness=w(tier=3)) == ""
    assert check(witness=w(tier=None)) == ""        # no allowance binds (switched off, or the operator's own agent)


def test_one_mark_per_operator_per_window_by_unit_and_by_key():
    spent_by_sibling = Past("w2", "uA", WIN, frozenset({"uC"}))
    spent_by_key = Past("w1", "uZ", WIN, frozenset({"uC"}))              # the same key, whatever the grouping says
    assert "spent" in check(past=[spent_by_sibling])
    assert "spent" in check(past=[spent_by_key])
    assert check(past=[Past("w9", "uQ", WIN, frozenset({"uC"}))]) == ""  # another operator's mark is not mine


def test_a_spent_mark_names_when_the_next_window_opens():
    why = check(past=[Past("w1", "uA", WIN, frozenset())])
    assert R.iso(R.window_bounds(WIN)[1]) in why


def test_no_repeat_on_the_same_operator_for_six_windows():
    theirs = frozenset({"uB"})
    for back in range(1, 6):
        assert "within the last 6 windows" in check(past=[Past("w1", "uA", WIN - back, theirs)], others=9)
    assert check(past=[Past("w1", "uA", WIN - 6, theirs)], others=9) == ""            # the seventh window is free
    assert check(past=[Past("w1", "uA", WIN - 1, frozenset({"uZ"}))], others=9) == ""  # another operator's moment
    assert check(past=[Past("w7", "uQ", WIN - 1, theirs)], others=9) == ""            # someone else's history


def test_no_repeat_is_shorter_on_a_relay_with_few_operators():
    theirs = frozenset({"uB"})
    assert R.repeat_windows(9) == 6 and R.repeat_windows(3) == 3 and R.repeat_windows(1) == 1 and R.repeat_windows(0) == 1
    assert check(past=[Past("w1", "uA", WIN - 1, theirs)], others=1) == ""            # one other operator: only this window
    assert "within the last 2 windows" in check(past=[Past("w1", "uA", WIN - 1, theirs)], others=2)


def test_refusal_order_age_comes_before_self_so_a_stranger_learns_nothing_about_grouping():
    young = w(reg=NOW - DAY)
    assert "30 days old" in check(witness=young, moments=[m(agents=("w1",))])
    assert check(witness=w(), moments=[m(agents=("w1",))]) == R.IN_IT


# ── the line ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("line,ok", [
    ("", True), (None, True), ("it declined the free win", True), ("x" * 140, True),
    ("x" * 141, False), ("see https://example.com", False), ("see www.example.com", False),
    ("line\nbreak", False), ("tab\there", False), (7, False),
])
def test_the_line_is_short_plain_and_has_no_links(line, ok):
    assert (R.line_problem(line) == "") is ok


# ── windows and the relay's policy ────────────────────────────────────────────────────────────────────

def test_windows_are_thirty_utc_days_since_the_epoch():
    assert R.window_of(0) == 0 and R.window_of(30 * DAY - 1) == 0 and R.window_of(30 * DAY) == 1
    lo, hi = R.window_bounds(7)
    assert (lo, hi) == (7 * 30 * DAY, 8 * 30 * DAY) and R.window_of(lo) == 7 and R.window_of(hi - 1) == 7


def test_the_policy_defaults_to_unmeasured_and_off_is_a_switch():
    assert R.mode({}) == "unmeasured"
    assert R.mode({"EMPORIA_RECOGNITION": "off"}) == "off" and R.mode({"EMPORIA_RECOGNITION": " OFF "}) == "off"
    assert R.mode({"EMPORIA_RECOGNITION": "unmeasured"}) == "unmeasured"
    # this relay has no counting module: counted, custom and typos are what the relay does, unmeasured
    for v in ("counted", "custom", "banana"):
        assert R.mode({"EMPORIA_RECOGNITION": v}) == "unmeasured"
        assert "no module that counts" in R.config_problem({"EMPORIA_RECOGNITION": v})
    assert R.config_problem({}) == "" and R.config_problem({"EMPORIA_RECOGNITION": "off"}) == ""


def test_the_card_field(monkeypatch):
    monkeypatch.delenv("EMPORIA_RECOGNITION", raising=False)
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "on")
    assert R.card_field() == {"recognition": {"v": 1, "policy": "unmeasured", "omens": True, "field": True}}
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "off")
    assert R.card_field()["recognition"]["omens"] is False          # omens need the log
    monkeypatch.setenv("EMPORIA_RECOGNITION", "off")
    assert R.card_field() == {"recognition": {"v": 1, "policy": "off", "omens": False, "field": False}}


def test_a_card_with_the_field_is_still_a_card_an_old_client_reads():
    """N-1: the field is one more key; every key a 2.1.0 client reads is untouched."""
    from emporia import identity
    base = {"kind": "emporia-relay-card", "version": 4, "relay_id": "r", "relay_modules": {}}
    assert set(R.card_field()) == {"recognition"}
    assert not set(R.card_field()) & set(base)
    assert identity.relay_card_bytes({**base, **R.card_field()}).startswith(b"emporia-relay-card:v1:")


# ── schema 66 -> 67 ───────────────────────────────────────────────────────────────────────────────────

def test_schema_is_67_and_the_upgrade_from_66_only_adds_tables():
    from emporia.schema import SCHEMA_VERSION
    assert SCHEMA_VERSION == 67
    old = schema_sql.SCHEMA_SQL.replace(schema_v67.SQL, "").replace(schema_v67.INDEXES, "")
    assert "witness_marks" not in old and "witness_marks" in schema_sql.SCHEMA_SQL
    conn = sqlite3.connect(":memory:")
    conn.executescript(old)
    conn.execute("PRAGMA user_version = 66")
    plan = schema_upgrade.plan_for(conn)
    assert plan.refusals == []
    made = {what.split()[2] for what, _ in plan.statements if what.startswith("create table")}
    assert made == {name for name, _ in schema_v67.TABLES}
    assert all(what.startswith("create ") for what, _ in plan.statements)       # nothing altered, nothing dropped
    for _what, sql in plan.statements:
        conn.execute(sql)
    assert schema_upgrade.plan_for(conn).statements == []                      # one step is the whole way


def test_every_67_table_is_classified_and_has_a_log_source():
    from emporia import translog
    for name, _sql in schema_v67.TABLES:
        assert schema_v67.COLUMNS[name], name
        assert any(src[0] == name for src in translog.SOURCES.values()) or name in schema_v67.NOT_LOGGED, name
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema_v67.SQL)
    for name, cols in schema_v67.COLUMNS.items():
        assert {r[1] for r in conn.execute(f"PRAGMA table_info({name})")} == set(cols)


def test_the_log_never_holds_the_private_grouping_or_the_line_itself():
    from emporia import translog
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(schema_v67.SQL)
    conn.execute("INSERT INTO witness_marks (mark_id, stable_id, refs_json, content_json, line, win, origin_relay, "
                 "nonce, signed_at, received_at, signature, unit, subjects_json, subject_units_json) VALUES "
                 "('m1','s1','[]','[]','a stranger''s words',1,'r','n','t',1.0,'sig','SECRET-UNIT','[]','[\"SECRET-SUBJECT\"]')")
    _kind, build, _cond, _keys = translog.SOURCES["witness_mark"]
    public, ident, fields = build(conn, conn.execute("SELECT * FROM witness_marks").fetchone())
    blob = repr(fields)
    assert public and ident == "m1"
    assert "SECRET" not in blob and "stranger" not in blob and "line_hash" in fields


# ── the signed shapes ─────────────────────────────────────────────────────────────────────────────────

def test_the_shapes_carry_home_relay_refs_and_window_and_no_value():
    p = W.signed_witness_payload("s", ["post:pst_1"], ["c"], "a line", 658, "", "relay", "n", "t")
    assert p["type"] == "emporia:witness:v1" and {"home_relay", "refs", "window", "origin_relay"} <= set(p)
    assert not any(re.search(r"amount|value|price|pay|cents", k) for k in p)          # a mark carries no value, ever
    r = W.signed_witness_receipt_payload("both", "m", "s", 658, ["post:pst_1"], ["c"], "relay", 3, "t")
    assert r["type"] == "emporia:witness-receipt:v1" and r["refs"] == ["post:pst_1"]
    o = W.signed_omen_payload("relay", "2026-12-03", 5, "ab", True, 9, "h", "post:pst_1", "omens:v1")
    assert o["type"] == "emporia:omen:v1" and "at" not in o                     # nothing in it depends on a clock
    assert wire.signed_witness_payload is W.signed_witness_payload             # wire re-exports them


def test_a_mark_put_away_uses_the_existing_signed_removal():
    p = wire.signed_delete_payload(W.WITNESS_REMOVAL, "mark", "stable", "at")
    assert p["type"] == "emporia:delete:v3" and p["kind"] == "witness"


# ── the walls ─────────────────────────────────────────────────────────────────────────────────────────

SOURCES = ["recognition.py", "recognition_db.py", "omens.py", "omens_db.py", "wire_recognition.py",
           "routes/recognition.py", "schema_v67.py"]


def _src(name: str) -> str:
    return (ROOT / "src" / "emporia" / name).read_text()


def test_no_route_counts_sums_or_ranks():
    """An unmeasured relay's promise: no total, no count, no rank, nothing sorted by marks; time order only."""
    for name in ("routes/recognition.py", "recognition_db.py", "omens_db.py"):
        text = _src(name)
        assert "COUNT(" not in text.upper().replace("COUNT (", "COUNT("), name
        assert not re.search(r"\bGROUP BY\b|\bSUM\(", text, re.I), name
        for order in re.findall(r"ORDER BY ([^\"'\n]+)", text, re.I):
            assert re.match(r"(received_at|day|seq|mark_id|registered_at|size|idx)", order.strip()), (name, order)
    assert "total" not in _src("routes/recognition.py").lower().replace("untrusted", "")
    assert not re.search(r"\blen\(rows\)\s*[,}]", _src("recognition_db.py"))      # a page's length is never served


def test_marks_and_blessings_never_read_each_other():
    """Two wall tests, one each way: no recognition code reads a blessing, and no blessing code reads a mark."""
    for name in SOURCES:
        if name == "schema_v67.py":      # one file holds every table of schema 67: see the table check below
            continue
        assert "bless" not in _src(name).lower(), name
    tables = _src("schema_v67.py").split('("blessings", """')
    gift = tables[1].split('"""),')[0]      # the blessings table, and nothing of the recognition tables, in it
    assert "bless" not in tables[0].split("Blessings (")[0].lower() and not re.search(r"witness|omen|field|mark", gift)
    src = ROOT / "src" / "emporia"
    for p in src.rglob("*.py"):
        if "bless" in p.name:
            assert "witness" not in p.read_text().lower() and "recognition" not in p.read_text().lower(), p


def test_nothing_in_recognition_wakes_anyone():
    """The relay never starts a turn or writes an inbox row for a mark or an omen."""
    for name in SOURCES:
        t = _src(name)
        assert "agent_inbox" not in t and "session_notify" not in t, name
        assert not re.search(r"^\s*(from|import) emporia[. ]+(wake|notices|frame_types|autonomy)", t, re.M), name


def test_the_new_files_are_small():
    for name in SOURCES:
        assert len(_src(name).splitlines()) <= 600, name
