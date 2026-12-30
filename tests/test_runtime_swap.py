"""U1/U2: versioned runtime folders: stage, swap, settle, roll back, prune, and the move out of 2.1.2's single `runtime` folder."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import update_fakes as fk

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("emporia_runtime_swap_t", REPO / "hermes_plugin" / "emporia" / "runtime_swap.py")
rs = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = rs
spec.loader.exec_module(rs)

A, B, C = "a" * 40, "b" * 40, "c" * 40


def _folder(root: Path, sha: str, version: str) -> Path:
    f = rs.folder_for(root, sha)
    (f / ".git").mkdir(parents=True)
    (f / ".git" / "HEAD").write_text(sha + "\n")
    (f / "src" / "emporia").mkdir(parents=True)
    (f / "src" / "emporia" / "__init__.py").write_text(f'__version__ = "{version}"\n')
    return f


def _live(root: Path, sha: str = A, version: str = "2.1.2") -> Path:
    f = _folder(root, sha, version)
    rs.swap(root, sha, say=lambda m: None)
    return f


def test_a_versioned_folder_is_named_by_its_commit_and_read_from_its_head(tmp_path):
    f = _folder(tmp_path, A, "2.1.3")
    assert f.name == "runtime-" + A[:12] and rs.head_of(f) == A and rs.version_of(f) == "2.1.3"
    assert rs.kind(tmp_path) == "none"


def test_swap_moves_the_link_in_one_step_and_keeps_the_one_before(tmp_path):
    _live(tmp_path)
    _folder(tmp_path, B, "2.1.3")
    rs.swap(tmp_path, B, say=lambda m: None)
    assert os.readlink(tmp_path / "runtime") == "runtime-" + B[:12]            # relative: the root can move
    state = rs.read_state(tmp_path)
    assert state["current"]["sha"] == B and state["previous"]["sha"] == A and state["previous"]["version"] == "2.1.2"
    assert rs.kind(tmp_path) == "linked" and rs.head_of(tmp_path / "runtime") == B


def test_a_failed_stage_leaves_no_folder_and_the_link_where_it_was(tmp_path):
    _live(tmp_path)

    def build(folder):
        folder.mkdir()
        (folder / "half").write_text("x")
        raise RuntimeError("packages did not install")
    with pytest.raises(rs.SwapFailed):
        rs.stage(tmp_path, B, build, verify=lambda f: None, check=lambda f: None, say=lambda m: None)
    assert not rs.folder_for(tmp_path, B).exists()
    assert os.readlink(tmp_path / "runtime") == "runtime-" + A[:12]
    assert "staged" not in rs.read_state(tmp_path)


def test_a_staged_folder_that_fails_its_check_is_removed(tmp_path):
    _live(tmp_path)

    def check(folder):
        raise RuntimeError("the guard did not answer")
    with pytest.raises(rs.SwapFailed):
        rs.stage(tmp_path, B, lambda f: _folder(tmp_path, B, "2.1.3"), verify=lambda f: None, check=check, say=lambda m: None)
    assert not rs.folder_for(tmp_path, B).exists()


def test_staging_the_runtime_that_runs_builds_nothing(tmp_path):
    f = _live(tmp_path)
    got = rs.stage(tmp_path, A, lambda d: (_ for _ in ()).throw(AssertionError("built")), verify=lambda d: None,
                   check=lambda d: None)
    assert got == f


def test_staging_the_live_folder_checks_its_commit_and_a_mismatch_is_refused_plainly(tmp_path):
    f = _live(tmp_path)
    (f / ".git" / "HEAD").write_text(B + "\n")            # the folder is named for A and holds B
    with pytest.raises(rs.SwapFailed) as e:
        rs.stage(tmp_path, A, lambda d: (_ for _ in ()).throw(AssertionError("built")), verify=lambda d: None,
                 check=lambda d: None)
    assert "Nothing was changed" in str(e.value) and A[:12] in str(e.value) and B[:12] in str(e.value)
    assert f.is_dir() and os.readlink(tmp_path / "runtime") == "runtime-" + A[:12]
    assert "staged" not in rs.read_state(tmp_path)
    (f / ".git" / "HEAD").unlink()                          # a commit that cannot be read is refused too
    with pytest.raises(rs.SwapFailed, match="cannot be read"):
        rs.stage(tmp_path, A, lambda d: None, verify=lambda d: None, check=lambda d: None)


def test_settle_rolls_back_when_the_new_runtime_fails_its_health_check(tmp_path):
    _live(tmp_path)
    _folder(tmp_path, B, "2.1.3")
    rs.swap(tmp_path, B, say=lambda m: None)
    last = rs.settle(tmp_path, health=lambda: (False, "bridge did not connect"), say=lambda m: None)
    assert last["result"] == "rolled_back" and last["to"] == "2.1.2" and "bridge" in last["why"]
    assert os.readlink(tmp_path / "runtime") == "runtime-" + A[:12]
    assert not rs.folder_for(tmp_path, B).exists()                                # the failed one is not kept
    assert "went back to 2.1.2" in rs.notice(rs.read_state(tmp_path))


def test_a_rollback_the_person_asked_for_is_not_called_a_failed_check(tmp_path):
    _live(tmp_path)
    _folder(tmp_path, B, "2.1.3")
    rs.swap(tmp_path, B, say=lambda m: None)
    rs.settle(tmp_path, health=lambda: (True, ""), say=lambda m: None)
    assert rs.rollback(tmp_path, rs.ASKED, say=lambda m: None)
    line = rs.notice(rs.read_state(tmp_path))
    assert "went back to 2.1.2" in line and "as you asked" in line and "check" not in line


def test_settle_records_the_repairs_and_a_failing_repair_never_rolls_back(tmp_path):
    _live(tmp_path)
    _folder(tmp_path, B, "2.1.3")
    rs.swap(tmp_path, B, say=lambda m: None)

    def repairs():
        raise RuntimeError("boom")
    last = rs.settle(tmp_path, health=lambda: (True, ""), repairs=repairs, say=lambda m: None)
    assert last["result"] == "updated" and os.readlink(tmp_path / "runtime") == "runtime-" + B[:12]
    line = rs.notice(rs.read_state(tmp_path))
    assert line.startswith("Emporia updated to 2.1.3 (from 2.1.2)") and line.endswith("pin.")


def test_the_notice_is_one_fixed_line_shown_once_and_names_a_step_that_is_the_persons(tmp_path):
    _live(tmp_path)
    _folder(tmp_path, B, "2.1.3")
    rs.swap(tmp_path, B, say=lambda m: None)
    rs.settle(tmp_path, health=lambda: (True, ""),
              repairs=lambda: {"ran": ["a", "b"], "pending": ["`emporia agent settings NAME --set x=y`"]}, say=lambda m: None)
    line = rs.notice(rs.read_state(tmp_path))
    assert "2 repairs ran" in line and "One step left, yours: `emporia agent settings NAME --set x=y`" in line
    rs.ack(tmp_path)
    assert rs.notice(rs.read_state(tmp_path)) == ""


def test_a_failed_follow_says_what_still_runs_and_that_nothing_is_broken(tmp_path):
    rs.note_result(tmp_path, "failed", to="2.1.4", stays="2.1.3", why="packages did not install")
    line = rs.notice(rs.read_state(tmp_path))
    assert "plugin is at 2.1.4" in line and "still runs 2.1.3" in line and "Nothing is broken" in line


def test_rollback_with_nothing_kept_changes_nothing_and_says_so(tmp_path):
    _live(tmp_path)
    assert rs.rollback(tmp_path, "asked", say=lambda m: None) is False
    assert os.readlink(tmp_path / "runtime") == "runtime-" + A[:12]


def test_prune_keeps_exactly_the_current_and_the_previous(tmp_path):
    _live(tmp_path)
    for sha, v in ((B, "2.1.3"), (C, "2.1.4")):
        _folder(tmp_path, sha, v)
        rs.swap(tmp_path, sha, say=lambda m: None)
    old = _folder(tmp_path, "d" * 40, "2.1.0")
    gone = rs.prune(tmp_path, busy=lambda p: False, say=lambda m: None)
    assert sorted(gone) == sorted([old.name, "runtime-" + A[:12]])                   # A is two back; D was never kept
    assert sorted(p.name for p in tmp_path.glob("runtime-*")) == sorted(["runtime-" + B[:12], "runtime-" + C[:12]])


def test_prune_leaves_a_folder_a_process_still_runs_from(tmp_path):
    _live(tmp_path)
    old = _folder(tmp_path, "d" * 40, "2.1.0")
    assert rs.prune(tmp_path, busy=lambda p: p == old, say=lambda m: None) == [] and old.exists()


def test_only_one_updater_at_a_time(tmp_path):
    with rs.lock(tmp_path):
        with pytest.raises(rs.SwapFailed):
            with rs.lock(tmp_path):
                pass
    with rs.lock(tmp_path):
        pass


def test_the_state_file_is_written_whole_or_not_at_all(tmp_path):
    rs.write_state(tmp_path, {"current": {"sha": A}})
    assert rs.read_state(tmp_path)["current"]["sha"] == A
    (tmp_path / rs.STATE).write_text("{not json")
    assert rs.read_state(tmp_path) == {}


# ── U2: the legacy folder ────────────────────────────────────────────────────

def _legacy(tmp_path):
    url, rel = fk.make_source(tmp_path)
    root = tmp_path / "plugin-data" / "emporia"
    sha = rel["2.1.2"]["sha"]
    fk.legacy_runtime(root, url, sha)
    return url, rel, root, sha


def _prove(folder):
    return subprocess.run([str(fk.python_of(folder)), "-I", "-c", rs.proof_code(folder)], capture_output=True, text=True,
                          check=True).stdout


def test_the_legacy_folder_becomes_a_version_folder_whose_venv_imports_its_own_code(tmp_path):
    """The design's risk 3, with the probe's finding: a renamed venv whose editable pointer still names the old path
    would import the NEW code once the link points there. The pointer is rewritten and the folder proves it."""
    url, rel, root, sha = _legacy(tmp_path)
    assert rs.kind(root) == "legacy" and fk.imported_from(root / "runtime").is_relative_to(root / "runtime")
    new = rs.folder_for(root, rel["2.1.3"]["sha"])
    new.mkdir()
    fk.git("init", "-q", cwd=new)
    fk.git("fetch", "-q", "--depth=1", url, rel["2.1.3"]["sha"], cwd=new)
    fk.git("checkout", "-q", "--detach", rel["2.1.3"]["sha"], cwd=new)
    fk.fake_venv(new)
    assert rs.migrate_legacy(root, _prove, say=lambda m: None) is True
    old = rs.folder_for(root, sha)
    assert old.is_dir() and (root / "runtime").is_symlink() and (root / "runtime").resolve() == old.resolve()  # no gap
    rs.swap(root, rel["2.1.3"]["sha"], say=lambda m: None)
    # the link now serves 2.1.3; the old folder, started by its own Python, still imports 2.1.2 from itself
    assert fk.imported_from(root / "runtime") == (new / "src" / "emporia" / "__init__.py").resolve()
    assert fk.imported_from(old) == (old / "src" / "emporia" / "__init__.py").resolve()
    state = rs.read_state(root)
    assert state["previous"]["sha"] == sha and not state["previous"].get("unusable") and state["legacy"]["usable_for_rollback"]
    assert (old / ".venv" / "bin" / "emporia").read_text().startswith(f"#!{old}/.venv/bin/python")   # scripts follow the folder
    assert rs.rollback(root, "test", say=lambda m: None) is True
    assert fk.imported_from(root / "runtime") == (old / "src" / "emporia" / "__init__.py").resolve()


def test_a_pointer_that_cannot_be_proved_marks_the_old_folder_not_usable_for_rollback(tmp_path):
    url, rel, root, sha = _legacy(tmp_path)
    new = rs.folder_for(root, rel["2.1.3"]["sha"])
    new.mkdir()
    fk.git("init", "-q", cwd=new)
    fk.git("fetch", "-q", "--depth=1", url, rel["2.1.3"]["sha"], cwd=new)
    fk.git("checkout", "-q", "--detach", rel["2.1.3"]["sha"], cwd=new)
    fk.fake_venv(new)
    assert rs.migrate_legacy(root, lambda folder: str(new / "src" / "emporia" / "__init__.py"), say=lambda m: None) is False
    rs.swap(root, rel["2.1.3"]["sha"], say=lambda m: None)
    state = rs.read_state(root)
    assert state["previous"]["unusable"] is True
    assert rs.rollback(root, "test", say=lambda m: None) is False                   # said, not attempted
    assert os.readlink(root / "runtime") == new.name


def test_a_running_process_started_before_the_swap_keeps_its_own_version(tmp_path):
    """The probe's claim, kept as a test: a process started through the link imports its own folder's code, lazily
    imported modules included, after the link moves."""
    url, rel, root, sha = _legacy(tmp_path)
    new = rs.folder_for(root, rel["2.1.3"]["sha"])
    new.mkdir()
    fk.git("init", "-q", cwd=new)
    fk.git("fetch", "-q", "--depth=1", url, rel["2.1.3"]["sha"], cwd=new)
    fk.git("checkout", "-q", "--detach", rel["2.1.3"]["sha"], cwd=new)
    fk.fake_venv(new)
    rs.migrate_legacy(root, _prove, say=lambda m: None)
    rs.swap(root, rel["2.1.2"]["sha"], say=lambda m: None)
    code = ("import sys, emporia; sys.stdout.write(emporia.__version__ + '\\n'); sys.stdout.flush(); sys.stdin.readline();"
            "import emporia.lazy as z; print(z.WHERE, z.__file__)")
    # started through the link, as a host's config names it
    p = subprocess.Popen([str(root / "runtime" / ".venv" / "bin" / "python"), "-I", "-c", code], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "2.1.2"
    rs.swap(root, rel["2.1.3"]["sha"], say=lambda m: None)
    out, _ = p.communicate("go\n")
    assert out.split()[0] == "2.1.2" and str(rs.folder_for(root, sha)) in out, out


# -- review S2, S3 (2.1.3 candidate) -----------------------------------------------------------------------------------
def test_rollback_keeps_the_folder_a_process_still_runs_from(tmp_path):
    _live(tmp_path)
    new = _folder(tmp_path, B, "2.1.3")
    rs.swap(tmp_path, B, say=lambda m: None)
    said = []
    assert rs.rollback(tmp_path, "you asked for it", say=said.append, busy=lambda p: p == new) is True
    assert os.readlink(tmp_path / "runtime") == "runtime-" + A[:12]
    assert new.is_dir() and any("kept " + new.name in line for line in said)
    assert rs.prune(tmp_path, busy=lambda p: False, say=lambda m: None) == [new.name]      # once nothing runs from it


def test_a_failed_check_with_no_earlier_runtime_is_a_failure_and_never_nothing_is_broken(tmp_path):
    _live(tmp_path, B, "2.1.3")                                   # the first runtime here: nothing to go back to
    last = rs.settle(tmp_path, health=lambda: (False, "the guard did not answer"), say=lambda m: None)
    assert last["result"] == "failed" and last["in_place"] is True and last["rolled_back"] is False
    assert os.readlink(tmp_path / "runtime") == "runtime-" + B[:12]
    line = rs.notice(rs.read_state(tmp_path))
    assert "did not pass its check (the guard did not answer)" in line and "stays in place and may not work" in line
    assert "Nothing is broken" not in line and "still runs" not in line


def test_a_legacy_move_that_cannot_make_its_link_puts_the_folder_back(tmp_path, monkeypatch):
    """Second read of the 12-26 fix: a failure between the rename and the link left no `runtime` at all."""
    _url, _rel, root, sha = _legacy(tmp_path)

    def full(*_a, **_k):
        raise OSError("no space left on device")
    monkeypatch.setattr(rs.os, "symlink", full)
    with pytest.raises(rs.SwapFailed, match="back as it was"):
        rs.migrate_legacy(root, _prove, say=lambda m: None)
    assert rs.kind(root) == "legacy" and not rs.folder_for(root, sha).exists()
    assert fk.imported_from(root / "runtime").is_relative_to(root / "runtime")


def test_the_wheel_puts_the_swap_code_where_the_loader_looks():
    """Not run by its author. A wheel install has no checkout to fall back on: `agent connect` failed to import."""
    loader = (REPO / "src" / "emporia" / "runtime_swap.py").read_text(encoding="utf-8")
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    folder = loader.split('resources.files("emporia") / "')[1].split('"')[0]
    assert f'"hermes_plugin/emporia/runtime_swap.py" = "emporia/{folder}/runtime_swap.py"' in pyproject
