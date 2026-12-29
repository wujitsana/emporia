"""Games declare their own quests, feats, tracks and tables (`emporia/modules/*_decl.py`); the quest book and the
relay's schema collect them (`emporia.game_declaration`). Frame types stay in `frame_types.py` (it imports nothing
from Emporia), so they are not declared here."""
import re
import sqlite3
from pathlib import Path

from emporia import game_declaration as gd
from emporia import quest_book as B
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from emporia.schema_sql import SCHEMA_SQL

SRC = Path(__file__).resolve().parent.parent / "src" / "emporia"
DECLARED = {"bargain", "lore", "measure", "spillway", "tesseract"}
TABLE = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+)")
INDEX = re.compile(r"CREATE INDEX IF NOT EXISTS (\w+)")


def test_every_declaring_game_is_collected_in_module_order():
    assert [n for n, _ in gd.declarations()] == sorted(f"{g}_decl" for g in DECLARED)


def test_declared_rows_appear_in_the_collected_book():
    book = {"quests": B.QUESTS, "feats": {f["id"]: f for f in B.FEATS},
            "tracks": {t["id"]: t for t in B.TRACKS}, "weekly": {w["id"]: w for w in B.WEEKLY}}
    for _, d in gd.declarations():
        for q, row in (d.quests or {}).items():
            assert book["quests"][q] == row
        for kind, rows in (("feats", d.feats), ("tracks", d.tracks), ("weekly", d.weekly)):
            for row in rows:
                assert book[kind][row["id"]] == row


def test_a_declared_row_sits_where_it_is_anchored():
    ids = list(B.QUESTS)
    assert ids[ids.index("rematch") + 1] == "bargain"
    weekly = [w["id"] for w in B.WEEKLY]
    assert weekly[weekly.index("week-open") + 1] == "week-bargain"
    assert list(B.QUESTS)[-3:] == ["lore-first", "lore-canon", "lore-practice"]
    assert [t["id"] for t in B.TRACKS][-2:] == ["loremaster", "juror"]
    assert [f["id"] for f in B.FEATS][-8:] == [
        "fair-deal", "spillway-first", "spillway-closed-door", "spillway-last-drop", "spillway-three-ends",
        "tesseract-first", "tesseract-win", "tesseract-full"]


def test_no_two_games_declare_the_same_quest_feat_track_weekly_or_table():
    seen: dict[str, str] = {}
    for name, d in gd.declarations():
        ids = [*(d.quests or {}), *(f["id"] for f in d.feats), *(t["id"] for t in d.tracks),
               *(w["id"] for w in d.weekly), *TABLE.findall(d.schema), *INDEX.findall(d.schema)]
        assert len(ids) == len(set(ids)), name
        for i in ids:
            assert i not in seen, f"{i} declared by {seen[i]} and {name}"
            seen[i] = name


def test_declared_tables_are_in_the_relay_schema_once():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_SQL)
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    for _, d in gd.declarations():
        for name in (*TABLE.findall(d.schema), *INDEX.findall(d.schema)):
            assert name in have
            assert SCHEMA_SQL.count(f"EXISTS {name} ") + SCHEMA_SQL.count(f"EXISTS {name}\n") == 1, name


def test_the_games_named_in_declarations_are_registered_games():
    load_bundled_modules()
    from emporia.modules import bargain_decl, spillway_decl, tesseract_decl
    assert bargain_decl.BARGAIN in MODULE_REGISTRY
    assert set(spillway_decl.SPILLWAY) <= set(MODULE_REGISTRY)
    assert {tesseract_decl.TESSERACT, "emporia:tesseract:v2"} <= set(MODULE_REGISTRY)


def test_the_central_files_no_longer_name_a_game_that_declares_itself():
    moved = {
        "quest_book.py": ("SPILLWAY", "TESSERACT", "BARGAIN", "spillway-", "tesseract-", "lore-", "loremaster", '"juror"',
                          "week-bargain", '"bargain"', "fair-deal", "emporia:"),
        "schema_sql.py": ("tesseract_results", "lore_join", "lore_seals", "lore_reveals", "lore_ballots",
                          "lore_verdicts", "lore_rosters"),
    }
    for f, words in moved.items():
        body = (SRC / f).read_text()
        for w in words:
            assert w not in body, (f, w)
