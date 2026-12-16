"""E1, E2, E5, E6, E7 of the update design, for a person's `hermes emporia update` (the unattended follow is not built):
a local git repo plays the project, a pip-less venv plays the installed packages, nothing reaches a network.

The plugin's own code runs for real: `setup_cli._install_versioned` (stage beside, verify, import check, link, settle,
repairs, prune) over a `plugin-data/emporia` folder in the legacy (2.1.2) layout or the versioned one."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import update_fakes as fk

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("emporia_setup_cli_e2e", REPO / "hermes_plugin" / "emporia" / "setup_cli.py")
sc = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sc
spec.loader.exec_module(sc)
rs = sc.runtime_swap


@pytest.fixture
def world(tmp_path, monkeypatch):
    url, rel = fk.make_source(tmp_path)
    root = tmp_path / "home" / "plugin-data" / "emporia"
    root.mkdir(parents=True)
    monkeypatch.setattr(sc, "_install_packages", fk.fake_install_packages)
    monkeypatch.setattr(sc, "_child_env", lambda runtime=False: {"PATH": os.environ["PATH"], "HOME": str(tmp_path)})
    monkeypatch.setattr(sc, "_shared_caches", lambda: {})
    lines: list[str] = []
    return {"url": url, "rel": rel, "root": root, "say": lines.append, "lines": lines}


def _go(w, version):
    r = w["rel"][version]
    return sc._install_versioned(w["say"], w["root"] / "runtime", w["url"], r["sha"], r["tree"])


def _serves(root: Path) -> str:
    return fk.imported_from(root / "runtime").read_text().split('"')[1]


def test_e0_a_first_install_is_a_version_folder_and_a_link(world):
    _go(world, "2.1.3")
    root = world["root"]
    assert rs.kind(root) == "linked" and _serves(root) == "2.1.3"
    assert (root / "runtime").is_symlink() and os.readlink(root / "runtime").startswith("runtime-")
    last = rs.read_state(root)["last"]
    assert last["result"] == "updated" and last["repairs"] == 1
    assert "Emporia updated to 2.1.3" in rs.notice(rs.read_state(root))


def test_e2_the_oldest_layout_moves_to_versions_and_the_old_runtime_is_kept_usable(world):
    root, rel = world["root"], world["rel"]
    fk.legacy_runtime(root, world["url"], rel["2.1.1"]["sha"])
    old_python_before = fk.imported_from(root / "runtime")
    assert old_python_before.read_text().split('"')[1] == "2.1.1"
    _go(world, "2.1.3")
    assert rs.kind(root) == "linked" and _serves(root) == "2.1.3"
    state = rs.read_state(root)
    prev = root / state["previous"]["folder"]
    assert state["previous"]["version"] == "2.1.1" and not state["previous"].get("unusable") and prev.is_dir()
    assert fk.imported_from(prev).read_text().split('"')[1] == "2.1.1"             # the migration proof, again from outside
    assert "(from 2.1.1)" in rs.notice(state)


def test_e1_the_next_hop_keeps_exactly_one_previous_and_can_go_back(world, capsys):
    root = world["root"]
    fk.legacy_runtime(root, world["url"], world["rel"]["2.1.1"]["sha"])
    _go(world, "2.1.2")
    _go(world, "2.1.3")
    assert sorted(p.name for p in root.glob("runtime-*")) == sorted(
        ["runtime-" + world["rel"][v]["sha"][:12] for v in ("2.1.2", "2.1.3")])          # 2.1.1 pruned: one previous only
    capsys.readouterr()
    assert sc._rollback(root / "runtime") == 0
    said = capsys.readouterr().out
    assert "already upgraded" in said and "refuses to start" in said and "relay db restore" in said \
        and "pre-upgrade" in said, "the rollback says what to do when the database moved on"
    assert _serves(root) == "2.1.2" and rs.read_state(root)["last"]["result"] == "rolled_back"
    assert sc._rollback(root / "runtime") == 1                                            # nothing earlier is kept


def test_e6_a_failed_fetch_changes_nothing_and_says_why(world):
    root, rel = world["root"], world["rel"]
    fk.legacy_runtime(root, world["url"], rel["2.1.2"]["sha"])
    before = (root / "runtime" / ".git" / "HEAD").read_text()
    with pytest.raises(sc.SetupFailed):
        sc._install_versioned(world["say"], root / "runtime", "file:///nowhere/at/all.git", rel["2.1.3"]["sha"], rel["2.1.3"]["tree"])
    assert rs.kind(root) == "legacy" and (root / "runtime" / ".git" / "HEAD").read_text() == before
    assert not list(root.glob("runtime-*"))
    line = rs.notice(rs.read_state(root))
    assert "still runs 2.1.2" in line and "Nothing is broken" in line and "hermes emporia update" in line


def test_e6_a_failed_package_install_removes_the_staged_folder_and_the_old_runtime_serves(world, monkeypatch):
    root, rel = world["root"], world["rel"]
    _go(world, "2.1.2")

    def broken(rt, sha, uv, first):
        raise sc.SetupFailed("`uv sync` failed: no network")
    monkeypatch.setattr(sc, "_install_packages", broken)
    with pytest.raises(sc.SetupFailed):
        _go(world, "2.1.3")
    assert _serves(root) == "2.1.2" and not rs.folder_for(root, rel["2.1.3"]["sha"]).exists()


def test_e6_a_release_that_fails_its_own_check_never_reaches_the_link(tmp_path, monkeypatch):
    url, rel = fk.make_source(tmp_path, {"2.1.2": {}, "2.1.3": {"check_ok": False}})
    root = tmp_path / "home" / "plugin-data" / "emporia"
    root.mkdir(parents=True)
    monkeypatch.setattr(sc, "_install_packages", fk.fake_install_packages)
    monkeypatch.setattr(sc, "_child_env", lambda runtime=False: {"PATH": os.environ["PATH"]})
    sc._install_versioned(lambda m: None, root / "runtime", url, rel["2.1.2"]["sha"], rel["2.1.2"]["tree"])
    with pytest.raises(sc.SetupFailed):
        sc._install_versioned(lambda m: None, root / "runtime", url, rel["2.1.3"]["sha"], rel["2.1.3"]["tree"])
    assert _serves(root) == "2.1.2" and not rs.folder_for(root, rel["2.1.3"]["sha"]).exists()


def test_e6_a_failed_settle_puts_the_link_back_and_the_person_is_told(world, monkeypatch):
    root = world["root"]
    _go(world, "2.1.2")
    monkeypatch.setattr(sc, "_health", lambda link: (False, "bridge did not connect"))
    with pytest.raises(sc.SetupFailed) as exc:
        _go(world, "2.1.3")
    assert "went back to 2.1.2" in str(exc.value) and "bridge did not connect" in str(exc.value)
    assert _serves(root) == "2.1.2" and rs.head_of(root / "runtime") == world["rel"]["2.1.2"]["sha"]   # still older than a newer pin: stale, so mainnet waits
    assert not rs.folder_for(root, world["rel"]["2.1.3"]["sha"]).exists()


def test_e5_a_process_running_from_the_old_runtime_finishes_its_work_on_the_old_code(world):
    """A bridge or MCP server started before the update keeps importing its own version's code (a lazily imported
    module included), so a game move saved before the swap is revealed by the code that sealed it."""
    root = world["root"]
    _go(world, "2.1.2")
    code = ("import sys, emporia; print(emporia.__version__); sys.stdout.flush(); sys.stdin.readline();"
            "import emporia.lazy as z; print('revealed by', z.WHERE)")
    p = subprocess.Popen([str(root / "runtime" / ".venv" / "bin" / "python"), "-I", "-c", code], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "2.1.2"
    _go(world, "2.1.3")
    assert _serves(root) == "2.1.3"
    out, _ = p.communicate("go\n")
    assert "revealed by 2.1.2" in out
    assert rs.prune(root, busy=lambda f: True, say=lambda m: None) == []          # an old folder in use is never deleted


def test_e7_the_same_commit_again_is_a_no_op(world):
    root = world["root"]
    _go(world, "2.1.3")
    before = rs.read_state(root)
    _go(world, "2.1.3")
    assert rs.read_state(root)["current"] == before["current"] and len(list(root.glob("runtime-*"))) == 1
