"""The key guard's corpus as data (`tests/corpus/guard/`) and what is proved over it.

* the corpus holds every guard test string and every row of the review tables (a regenerated corpus equals the files);
* each row that has an expectation gets it from the guard (action, and the message by the name the tests use);
* no-loosening: nothing an older guard (int-216, int-217, the 2.1.3 candidate) refused or asked passes now, read from
  recorded verdicts (`baseline-*.jsonl.gz`), so no old checkout is needed and nothing is skipped;
* equal refactors: the guard here answers every row exactly as the recorded 2.1.3 candidate did (action, message,
  rule key), except the ids a `changes-*.jsonl` file lists, each of which must be stricter.

Rewrite the data with `scripts/build_guard_corpus.py` and record baselines with `scripts/build_guard_baseline.py`.
"""
from __future__ import annotations

import functools
import importlib.util
import json
import os
import tempfile
from pathlib import Path

import pytest
from tests.helpers import guard_corpus as gc
from tests.helpers.plugin import PLUGIN, load_plugin_module

ROOT = gc.ROOT
RANK = {"allow": 0, "approve": 1, "block": 2}
_TOOLS = ("terminal", "execute_code")


def _ids(*texts: str) -> frozenset:
    """The corpus ids of a string run as each tool, alone or inside one more wrapper (`tool|text`, `tool|tool|text`)."""
    return frozenset([f"{a}|{t}" for a in _TOOLS for t in texts] + [f"{a}|{b}|{t}" for a in _TOOLS for b in _TOOLS for t in texts])


#: `sudo -u hermes -E` with nothing after it runs no command (`hermes` is the user name there): w14's compound reader stopped
#: reading a user name as a Hermes call, on purpose, in int-219 (tests/test_key_guard_review_216.py `_SUDO_USER`, whose
#: no-loosening test lists the two-part ids; the corpus also runs a string inside one more wrapper). Every form with a
#: command after it still blocks (test_key_guard_w15).
_SUDO_USER = _ids("sudo -u hermes -E", "sudo -u hermes -E ")
#: The labels of rows of the 216 review (`a: plugin-d*`, `cd then plug*`, ...) read as commands: a bare relative glob that could
#: match `plugin-data` names it only in the folder the call runs in (int-218's reading, `shape.named(text, cwd)`), and a call
#: that names no folder runs where nothing matches. int-217 blocked any such glob; the same words with `workdir` set to the home,
#: or after `cd HOME &&`, still block (probe at this commit, and the 216 rows themselves, which spell the home out). These
#: strings were never run as commands before the corpus (test_key_guard_review_216 skips its own file).
_BARE_GLOBS = _ids("a: plugin-d*", "a: plugin-dat?", "a: cd then plug*", " && rm -rf plug*", "rm -rf plug*", "ls plug*")
#: The ids a baseline's guard let through on purpose that this one refuses, or the other way: what int-219 loosened
#: against the int-218 guard (the review's confirmed list), and the two sets above. Nothing is listed for 2.1.3.
#: `printf 'emporia wallet mainnet' > notes.md` is a sentence printed into a file, not the command (rel-arch-g S6, `shell_read.is_data_statement`;
#: the three rows are in changes-arch-g.jsonl with that reason). The 2.1.3 baseline reads them through `_arch_g_loosened`; the older ones here.
_PRINTED_SENTENCE = frozenset(f"{t}|{lead}printf 'emporia wallet mainnet' > notes.md" for t in ("execute_code", "terminal", "write_file") for lead in ("", "|"))
#: rel-fix11 S1: a data statement that files a person-only command line in a document is asked about in the person's turn (these rows are read as
#: that turn), where the older guards (no exemption) blocked it; changes-fix11.jsonl lists the rows with the reason.
_FILED_SENTENCE = frozenset(f"{t}|{line}" for t in ("execute_code", "terminal") for line in (
    "echo 'emporia rounds on' > notes.txt", "echo 'emporia rounds on' > notes.md", 'echo "emporia features on money" >> docs/notes.txt'))
DELIBERATE: dict[str, frozenset] = {"int-216": _SUDO_USER | _PRINTED_SENTENCE | _FILED_SENTENCE,
                                    "int-217": _SUDO_USER | _BARE_GLOBS | _PRINTED_SENTENCE | _FILED_SENTENCE}


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def worlds(tmp_path_factory):
    return gc.build_worlds(tmp_path_factory.mktemp("corpus"))


@pytest.fixture(scope="module")
def templates():
    return gc.all_templates()


@pytest.fixture(scope="module")
def head(worlds, templates):
    """What the guard in this tree answers to every row (bare file, every call read as the person's own turn)."""
    old = os.environ.get("HERMES_HOME")
    os.environ["EMPORIA_NO_DOTENV"] = "1"
    try:
        guard = gc.load_guard_dir(PLUGIN, "emporia_corpus_head")
        # The baselines were recorded by scripts/build_guard_baseline.py, which has no conftest: the guard as shipped reads a
        # tool as Emporia's own only when the profile's config.yaml says so. The suite's stand-in (the prefix alone) is for the
        # tests of other things; here the guard is the one that was recorded.
        shipped = getattr(getattr(guard, "_common", None), "_is_own_tool_shipped", None)
        if shipped is not None:
            guard.is_own_tool = shipped
        return gc.verdicts_of(guard, gc.calls_for(templates, worlds))
    finally:
        if old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = old


# -- the data is complete ---------------------------------------------------------------------------------------------
def test_every_guard_test_string_and_review_row_is_in_the_corpus():
    """A string constant of a guard test file, or a row of a review table, that is not in the files fails here: the
    person who adds one rewrites the data (`scripts/build_guard_corpus.py`) and the diff shows the new rows."""
    build = _script("build_guard_corpus")
    with tempfile.TemporaryDirectory() as tmp:
        built = build.build(Path(tmp))
    stale = [name for name, rows in built.items()
             if not gc.corpus_path(name).exists() or gc.corpus_path(name).read_bytes() != gc.render_rows(name, rows)]
    assert not stale, f"the corpus is out of date: {stale}: run scripts/build_guard_corpus.py (and record the baselines again)"


def test_the_corpus_has_unique_ids_and_the_size_the_proofs_rest_on(templates):
    ids = [t["id"] for t in templates]
    assert len(ids) == len(set(ids))
    kinds = {k: sum(1 for t in templates if t["kind"] == k) for k in gc.CORPUS_FILES}
    assert kinds["strings"] > 10000 and kinds["matrix"] > 15000 and kinds["review-217"] >= 150 and kinds["review-216"] >= 150


# -- each row gets the verdict its table gives it ---------------------------------------------------------------------
def _messages(guard) -> dict[str, tuple[str, ...]]:
    return {"DATA": (guard._hermes.DATA_FOLDER,), "PERSON": (guard.PERSON_SETTING, guard._config.CONFIG_UNCHECKED),
            "ROUNDS": (guard.ROUNDS_SETTING,), "KEYS": (guard._hermes.KEYS, guard.BLOCKED),
            "SERVER": (guard._hermes.EMPORIA_SERVER,)}


def _check(guard, rows, worlds):
    messages = _messages(guard)
    bad = []
    for row in rows:
        world = worlds[row["world"]]
        os.environ["HERMES_HOME"] = world.H
        out = guard.pre_tool_call(row["tool"], dict(gc.fill(row["args"], world.root))) or {}
        expect, action = row["expect"], out.get("action", "allow")
        if expect == "ALLOW":
            ok = action == "allow"
        elif expect == "ASK":
            ok = action == "approve"
        elif expect == "REFUSE" or expect == "BLOCK":
            ok = action in ("block", "approve") if expect == "REFUSE" else action == "block"
        else:
            ok = action == "block" and out["message"] in messages[expect]
        if not ok:
            bad.append((row["id"], expect, action))
    return bad


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    if request.param == "package":
        import importlib
        mod = importlib.import_module("hermes_plugin.emporia.key_guard")
    else:
        mod = load_plugin_module("key_guard", "emporia_corpus_{name}")
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: False)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    return mod


@pytest.mark.parametrize("kind", ["review-217", "review-216", "everyday", "w15"])
def test_each_review_row_gets_the_verdict_its_table_gives_it(guard, worlds, kind, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", worlds["plain"].H)
    rows = gc.read_rows(kind)
    assert rows and all(r["expect"] for r in rows)
    assert not _check(guard, rows, worlds)


def test_every_call_of_the_spelling_matrix_is_refused(worlds, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", worlds["plain"].H)
    guard = load_plugin_module("key_guard", "emporia_corpus_matrix")
    guard._no_person = lambda session_id, task_id: False
    bad = _check(guard, gc.read_rows("matrix"), worlds)
    assert not bad, (len(bad), bad[:10])


# -- recorded baselines -----------------------------------------------------------------------------------------------
BASELINES = ("int-216", "int-217", "2.1.3")


@pytest.mark.parametrize("label", BASELINES)
def test_nothing_an_older_guard_refused_or_asked_passes_now(label, head):
    """No loosening, from recorded verdicts: a row an older guard blocked or asked is not an allow here."""
    meta, then = gc.read_baseline(label)
    assert len(meta["sha"]) >= 8 and meta["rows"] == len(then) > 5000
    loosened = sorted(k for k, v in then.items() if v[0] in ("block", "approve") and head[k][0] == "allow"
                      and k not in DELIBERATE.get(label, ()) and not (label == "2.1.3" and k in _arch_g_loosened()))
    assert not loosened, (len(loosened), loosened[:15])


def test_every_row_of_the_int_217_review_is_still_refused(head, templates):
    review = [t["id"] for t in templates if t["kind"] == "review-217" and t["expect"] not in ("ALLOW",)]
    assert len(review) >= 100
    assert not [k for k in review if head[k][0] != "block"]


@functools.cache
def _arch_g_loosened() -> frozenset:
    """The rows rel-arch-g listed as deliberately looser, each with its reason (changes-arch-g.jsonl): B4 `key_guard_shape.UNREAD` (text the guard
    cannot read to its end is asked of the person in the person's own turn, which these rows are read as, and blocked in every other turn), B4
    (a text that names no protected place) and S6 (`shell_read.is_data_statement`: a printf or echo of data). Nothing else may loosen."""
    rows = [json.loads(line) for name in ("changes-arch-g.jsonl", "changes-fix4.jsonl", "changes-fix11.jsonl", "changes-fix11b.jsonl", "changes-fix11c.jsonl", "changes-fix11d.jsonl")
            for line in (gc.CORPUS / name).read_text(encoding="utf-8").splitlines() if line.strip()]
    return frozenset(r["id"] for r in rows if RANK[r["to"]] < RANK[r["from"]] and r["reason"].startswith(("B4", "S6", "S1 ")))


def _changes() -> dict[str, dict]:
    out = {}
    for path in sorted(gc.CORPUS.glob("changes-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                assert {"id", "from", "to", "reason"} <= set(row), row
                out[row["id"]] = row
    return out


def test_this_guard_answers_every_row_as_the_recorded_2_1_3_candidate_except_the_listed_changes(head):
    """The proof of an equal refactor: action, message and rule key are the same on every row. A row that differs is in
    a `changes-*.jsonl` file with the verdicts it went from and to and a reason, and went to a stricter one."""
    _, then = gc.read_baseline("2.1.3")
    listed = _changes()
    differing = {k: (then[k], head[k]) for k in then if then[k] != head[k]}
    unlisted = sorted(k for k in differing if k not in listed)
    assert not unlisted, (len(unlisted), unlisted[:10], [differing[k] for k in unlisted[:3]])
    for k, (before, after) in differing.items():
        assert k in _arch_g_loosened() or RANK[after[0]] >= RANK[before[0]], ("a listed change must not loosen", k, before, after)
        assert listed[k]["from"] == before[0] and listed[k]["to"] == after[0], (k, listed[k], before, after)
    assert set(listed) <= set(differing), sorted(set(listed) - set(differing))[:10]
    assert set(head) == set(then)
