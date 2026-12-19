"""The key guard's corpus as data (`tests/corpus/guard/`) and what is proved over it.

* the corpus holds every guard test string and every row of the review tables (a regenerated corpus equals the files);
* each row that has an expectation gets it from the guard (action, and the message by the name the tests use);
* the differential: the recorded oracle of this tree (`oracle-new`) is read against the two recorded oracles (`oracle-2.1.2`, `oracle-head`) by
  `scripts/guard_oracle.py diff`, whose gates must hold: no row looser than either record outside `classes.json`, every `expect.jsonl` row met,
  no row that asks in a person's turn and not blocks unattended, no row that raised. Record again with `scripts/guard_oracle.py record HERE new`.
"""
from __future__ import annotations

import json
import importlib.util
import os
import tempfile
from pathlib import Path

import pytest
from tests.helpers import guard_corpus as gc
from tests.helpers.plugin import load_plugin_module

ROOT = gc.ROOT
RANK = {"allow": 0, "approve": 1, "block": 2}
_TOOLS = ("terminal", "execute_code")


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


# -- the data is complete ---------------------------------------------------------------------------------------------
def test_every_guard_test_string_and_review_row_is_in_the_corpus(monkeypatch):
    """A string constant of a guard test file, or a row of a review table, that is not in the files fails here: the
    person who adds one rewrites the data (`scripts/build_guard_corpus.py`) and the diff shows the new rows."""
    build = _script("build_guard_corpus")
    monkeypatch.setenv("HERMES_HOME", os.environ.get("HERMES_HOME", ""))   # build() sets it: put it back for the tests after this one
    with tempfile.TemporaryDirectory() as tmp:
        built = build.build(Path(tmp))
    stale = [name for name, rows in built.items()
             if not gc.corpus_path(name).exists() or gc.corpus_path(name).read_bytes() != gc.render_rows(name, rows)]
    assert not stale, f"the corpus is out of date: {stale}: run scripts/build_guard_corpus.py "


def test_the_corpus_has_unique_ids_and_the_size_the_proofs_rest_on(templates):
    ids = [t["id"] for t in templates]
    assert len(ids) == len(set(ids))
    kinds = {k: sum(1 for t in templates if t["kind"] == k) for k in gc.CORPUS_FILES}
    # (review-217: four reads of the review moved to the intended-free rows when the parser made them free, 153 to 149)
    assert kinds["strings"] > 10000 and kinds["matrix"] > 15000 and kinds["review-217"] >= 145 and kinds["review-216"] >= 150


# -- each row gets the verdict its table gives it ---------------------------------------------------------------------
def _messages(guard) -> dict[str, tuple[str, ...]]:
    """The message a row names (DATA, PERSON, ROUNDS, KEYS, SERVER) is the place family of a block: the 2.1.2 guard named the place the first
    matching rule reached, the parser names the place the command reads out to (a glob of the home is the keys, a jobs file its own message),
    so the action is the contract and the message is any place message."""
    family = (guard.DATA_FOLDER, guard.PERSON_SETTING, guard._config.CONFIG_UNCHECKED, guard.ROUNDS_SETTING, guard.KEYS, guard.SECRETS,
              guard.JOBS_FILE, guard.PLUGIN_FILES, guard.EMPORIA_SERVER, guard.BLOCKED)
    return {name: family for name in ("DATA", "PERSON", "ROUNDS", "KEYS", "SERVER")}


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
    # The worlds hold no `mcp_servers.emporia`, so the real `is_own_tool` answers no (fail closed) and a path given to an Emporia tool is
    # judged as any path: the rows that name Emporia's own tool mean the prefix alone (as the bare copy's loader answers it).
    from hermes_plugin.emporia import _common
    from tests.helpers.plugin import _the_prefix_names_emporias_tools
    monkeypatch.setattr(_common, "is_own_tool", _the_prefix_names_emporias_tools)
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


# -- the differential, read from the recorded oracles -------------------------------------------------------------------
def test_the_new_oracle_was_recorded_from_this_trees_guard():
    """Audit 12-17: the oracle a release compares is recorded from the guard it ships. A change to any guard source after the
    recording fails here: run `scripts/guard_oracle.py record HERE new` (see its module text) and commit the file."""
    import gzip
    from tests.helpers import guard_corpus as gcs
    with gzip.open(gcs.CORPUS / "oracle-new.jsonl.gz", "rt", encoding="utf-8") as f:
        meta = json.loads(f.readline())
    src = meta.get("sources")
    assert src and src["files"], "oracle-new carries no hash of the guard's sources: record it again"
    plugin = gcs.ROOT / "hermes_plugin" / "emporia"
    assert "key_guard.py" in src["files"] and "guard_paths.py" in src["files"]
    assert gcs.sources_digest(plugin, src["files"]) == src["sha256"], (
        "the guard changed after oracle-new was recorded: run scripts/guard_oracle.py record HERE new")


def test_the_oracle_of_this_tree_passes_the_differential_gates(tmp_path, capsys):
    oracle = _script("guard_oracle")
    assert oracle.diff("new", tmp_path) == 0, capsys.readouterr().out
