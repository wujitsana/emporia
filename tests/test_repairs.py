"""U4: the one list of once-per-version repairs, its record, and the rule that nothing of the person's runs unattended."""
import json
import pytest


from emporia import repairs
from emporia.repairs import PERSON_ONLY, ROWS, Repair

PERSON_SETTINGS = ("EMPORIA_X402_MAX_PAYMENT_CENTS", "EMPORIA_X402_MAX_DAILY_CENTS", "EMPORIA_X402_PAY_NETWORKS",
                   "EMPORIA_PAYOUT_ADDRESSES", "EMPORIA_PAYMENT_APPROVAL_CENTS", "EMPORIA_X402_MAINNET",
                   "EMPORIA_IDENTITY_KEY_SOURCE", "EMPORIA_X402_EVM_KEY_SOURCE", "EMPORIA_WAKE", "wake", "wallet.limits",
                   "EMPORIA_SIGNER_URL", "EMPORIA_BLESSINGS", "EMPORIA_X402_PHRASE_SOURCE")


def test_the_person_only_set_names_every_setting_that_is_the_persons():
    missed = [k for k in PERSON_SETTINGS if not PERSON_ONLY.search(k)]
    assert missed == []
    assert PERSON_ONLY.search("EMPORIA_DAILY_TURNS_CAP") and PERSON_ONLY.search("EMPORIA_RELAY_DM_LIMIT")


def test_no_row_marked_safe_names_a_setting_of_the_persons():
    """Decision D11: an unattended repair only tightens, and sits outside the person-only set. A row that touches a key
    in it must be marked as the person's own to run."""
    for row in ROWS:
        if row.unattended_safe:
            assert not [k for k in row.touches if PERSON_ONLY.search(k)], (row.id, row.touches)


def test_the_only_row_that_may_run_with_nobody_present_is_the_strict_media_repair():
    assert [r.id for r in ROWS if r.unattended_safe] == ["gateway-strict"]


def test_row_ids_are_unique_and_each_names_when_it_began():
    assert len({r.id for r in ROWS}) == len(ROWS) and all(r.since and r.words for r in ROWS)


def _rows(monkeypatch, needed: dict):
    """Replace the list with rows whose work is a dict entry: find says what is left, apply clears it."""
    log = []

    def make(id, safe):
        return Repair(id, "2.1.4", id, (), safe, lambda p: needed.get((id, p.name), ""),
                      lambda p: log.append((id, p.name)) or needed.pop((id, p.name)) and f"did {id}")
    rows = (make("tighten", True), make("tidy", False))
    monkeypatch.setattr(repairs, "ROWS", rows)
    return log


def test_a_row_that_finds_nothing_is_skipped_and_a_second_run_changes_nothing(tmp_path, monkeypatch):
    needed = {("tighten", "a"): "gateway.strict off", ("tidy", "a"): "old skills"}
    log = _rows(monkeypatch, needed)
    p = tmp_path / "a"
    p.mkdir()
    first = repairs.run([p], say=lambda m: None, record=tmp_path)
    assert [x["id"] for x in first["ran"]] == ["tighten", "tidy"] and first["pending"] == []
    assert repairs.run([p], say=lambda m: None, record=tmp_path) == {"ran": [], "pending": []}
    assert log == [("tighten", "a"), ("tidy", "a")]


def test_unattended_runs_only_the_safe_rows_and_leaves_the_rest_as_the_one_step(tmp_path, monkeypatch):
    needed = {("tighten", "a"): "gateway.strict off", ("tidy", "a"): "old skills"}
    log = _rows(monkeypatch, needed)
    p = tmp_path / "a"
    p.mkdir()
    out = repairs.run([p], unattended=True, say=lambda m: None, record=tmp_path)
    assert log == [("tighten", "a")] and [x["id"] for x in out["ran"]] == ["tighten"]
    assert out["pending"] == ["`emporia agent refresh a` (tidy: old skills)"]


def test_a_dry_run_writes_nothing_and_records_nothing(tmp_path, monkeypatch):
    needed = {("tighten", "a"): "x"}
    log = _rows(monkeypatch, needed)
    p = tmp_path / "a"
    p.mkdir()
    out = repairs.run([p], dry_run=True, say=lambda m: None, record=tmp_path)
    assert out == {"ran": [], "pending": []} and log == [] and not (tmp_path / "repairs.json").exists()


def test_what_ran_is_recorded_by_id_and_profile(tmp_path, monkeypatch):
    needed = {("tighten", "a"): "x"}
    _rows(monkeypatch, needed)
    p = tmp_path / "a"
    p.mkdir()
    repairs.run([p], say=lambda m: None, record=tmp_path)
    rec = json.loads((tmp_path / "repairs.json").read_text())
    assert list(rec) == ["tighten@a"] and rec["tighten@a"]["result"] == "ran" and rec["tighten@a"]["to"]


def test_a_row_that_fails_is_reported_and_the_others_still_run(tmp_path, monkeypatch):
    def boom(p):
        raise RuntimeError("hermes would not answer")
    ok = Repair("ok", "2.1.4", "ok", (), False, lambda p: "x", lambda p: "did ok")
    bad = Repair("bad", "2.1.4", "bad", (), False, lambda p: "x", boom)
    monkeypatch.setattr(repairs, "ROWS", (bad, ok))
    p = tmp_path / "a"
    p.mkdir()
    out = repairs.run([p], say=lambda m: None, record=tmp_path)
    assert [x["id"] for x in out["ran"]] == ["ok"] and len(out["pending"]) == 1 and "bad failed" in out["pending"][0]
    assert json.loads((tmp_path / "repairs.json").read_text())["bad@a"]["result"] == "failed"


def test_an_update_writes_the_admitted_sender_before_the_restart(tmp_path, monkeypatch):
    import importlib
    from emporia.cli.common import installer
    from emporia.repairs import run
    from tests.helpers.plugin import bare_package
    bare_package("emporia_admitted", monkeypatch)
    alias = importlib.import_module("emporia_admitted.relay_message").ADMITTED_ALIAS
    inst = installer()
    assert {"EMPORIA_ADMITTED_ALLOWED_USERS": alias} == inst.ADMITTED
    profile = tmp_path / "shop"
    profile.mkdir()
    (profile / ".env").write_text("OTHER=1\n")
    rows = tuple(r for r in ROWS if r.id == "admitted-sender")
    assert run([profile], rows=rows, say=lambda m: None)["ran"] == []          # no plugin here: nothing to do
    (profile / "config.yaml").write_text("plugins:\n  enabled: [emporia]\n")
    (profile / "plugin-data" / "emporia").mkdir(parents=True)                  # its files come from another folder
    assert [r["id"] for r in run([profile], rows=rows, say=lambda m: None)["ran"]] == ["admitted-sender"]
    assert (profile / ".env").read_text().splitlines() == ["OTHER=1", "EMPORIA_ADMITTED_ALLOWED_USERS=emporia:admitted"]
    assert run([profile], rows=rows, say=lambda m: None)["ran"] == []


def _agents_on_two_copies(tmp_path, monkeypatch):
    """Two agents in one Hermes: `mine` runs from this environment (named through a link, as `runtime` is), `theirs`
    from another copy's. Their config.yaml files."""
    import sys
    from pathlib import Path

    from emporia.cli import common
    link = tmp_path / "runtime"
    link.mkdir()
    (link / ".venv").symlink_to(sys.prefix)
    other = tmp_path / "runtime-other" / ".venv" / "bin" / "python"
    other.parent.mkdir(parents=True)
    other.symlink_to(Path(sys.executable).resolve())          # the same Python behind it: the environment tells them apart
    root = tmp_path / "hermes" / "profiles"
    files = {}
    for name, command in (("mine", link / ".venv" / "bin" / Path(sys.executable).name), ("theirs", other)):
        files[name] = root / name / "config.yaml"
        files[name].parent.mkdir(parents=True)
        files[name].write_text(f"mcp_servers:\n  emporia:\n    command: {command}\n    args: [-m, emporia.mcp_server]\n")
    monkeypatch.setenv("HERMES_HOME", str(root.parent))
    assert common.profiles_root() == root
    return files


def test_repairs_leave_an_agent_that_another_copy_of_emporia_runs_alone(tmp_path, monkeypatch, capsys):
    """01-02: one agent's update wrote new settings into every agent's config.yaml, and the gateway reconnected them all."""
    import argparse
    files = _agents_on_two_copies(tmp_path, monkeypatch)
    before = files["theirs"].read_bytes()
    assert repairs.cmd_repairs(argparse.Namespace(url_or_name="run", json=True, unattended=False, dry_run=False)) == 0
    ran = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["ran"]
    assert any(x.startswith("mine: ") for x in ran) and not [x for x in ran if x.startswith("theirs: ")], ran
    assert files["theirs"].read_bytes() == before


def test_refresh_all_names_the_agents_it_leaves_alone(tmp_path, monkeypatch, capsys):
    from emporia.cli import agent
    files = _agents_on_two_copies(tmp_path, monkeypatch)
    before = files["theirs"].read_bytes()
    assert agent.cmd_agent_refresh("all", yes=True, dry_run=True) == 0
    assert "this copy of Emporia does not run them: theirs" in capsys.readouterr().out and files["theirs"].read_bytes() == before


@pytest.mark.parametrize("command", ["uv", "python3", "/nowhere/.venv/bin/python", "/usr/local/bin/start-emporia", "", "/"])
def test_an_agent_whose_command_says_nothing_of_this_copy_is_left_alone(command):
    from emporia.cli.doctor import _on_another_runtime
    assert _on_another_runtime({"command": command})
