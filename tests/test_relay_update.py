"""`emporia relay update`, both layouts, one order of steps: the refusals, the compat dry run, the check on a side port,
and the automatic rollback. Every command goes through a fake runner that plays a relay; nothing here touches a
service, Docker, git or the network, and no real port is used."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from emporia import relay_update as ru

OLD = "a" * 40
NEW = "b" * 40
IDENT = {"relay_id": "rid", "relay_public_key": "pub", "build": OLD[:8], "schema_version": 52}
COMPAT_OK = {"oldest_supported": "2.1.2", "total": 3, "unknown": 0, "older": 0, "by_version": {"2.1.2": 3},
             "older_versions": {}}
COMPAT_OLD = {"oldest_supported": "2.1.2", "total": 5, "unknown": 0, "older": 2, "by_version": {"2.1.2": 3, "2.0.1": 2},
              "older_versions": {"2.0.1": 2}}


class Sim:
    """Plays a relay and its host. It records every command and answers from a table keyed by the command's words.
    Which relay answers /health is worked out from the commands run so far (the new one only after the new code was put
    in place and a start came after it; the old one again after the old code was put back)."""

    def __init__(self, tmp: Path, *, layout="service", need_upgrade=False, answer=True, github=True, main=True,
                 head=OLD, dirty="", after=None, same_data=True, upgrade_rc=0, dry_rc=0, backup_rc=0, sync_fail_first=False,
                 compat=None, compat_rc=0, preflight_rc=0, preflight_out="", build_rc=0, image_present=True,
                 old_start_fails=False):
        self.layout = layout
        self.tmp = tmp
        self.calls: list[list[str]] = []
        self.said: list[str] = []
        self.need, self.answer, self.github, self.main = need_upgrade, answer, github, main
        self.head, self.dirty = head, dirty
        self.same_data, self.upgrade_rc, self.dry_rc, self.backup_rc = same_data, upgrade_rc, dry_rc, backup_rc
        self.sync_fail_first, self.syncs = sync_fail_first, 0
        self.compat = COMPAT_OK if compat is None else compat
        self.compat_rc, self.preflight_rc, self.preflight_out = compat_rc, preflight_rc, preflight_out
        self.build_rc, self.image_present = build_rc, image_present
        self.after = IDENT | {"build": NEW[:8]} if after is None else after
        self.asked = 0
        self.pin0 = OLD
        self.folder = tmp / "relay"
        self.repo = tmp / "code"
        self.folder.mkdir()
        if layout == "service":
            (self.folder / "data").mkdir()
            (self.folder / "data" / "emporia.sqlite3").write_text("")
            (self.repo / ".git").mkdir(parents=True)
            (self.folder / ru.UNIT).write_text(
                f"[Service]\nUser=emporia-relay\nWorkingDirectory={self.repo}\nEnvironmentFile={self.folder}/.env\n")
        else:
            (self.folder / "compose.snippet.yaml").write_text(
                f"x: https://github.com/wujitsana/emporia.git#{OLD}\n    image: emporia-relay:{OLD[:12]}\n")
            (self.folder / ".env").write_text("EMPORIA_BUILD_COMMIT=" + OLD + "\n")

    # --- what is running now, from the commands so far
    def running_new(self) -> bool:
        pending, running = False, False
        for c in self.calls:
            t = " ".join(c)
            if f"checkout --quiet --detach {NEW}" in t or (f"s/emporia.git#{OLD}/emporia.git#{NEW}/" in t):
                pending = True
            if f"checkout --quiet --force --detach {OLD}" in t or self._restore(c):
                pending = False
            if "systemctl start" in t or "up -d --force-recreate" in t:
                running = pending
        return running

    def _restore(self, c: list[str]) -> bool:
        """`cp -a <snippet>.bak-STAMP <snippet>`: the pin put back."""
        snippet = str(self.folder / "compose.snippet.yaml")
        return "cp" in c and len(c) >= 2 and c[-1] == snippet and c[-2] == snippet + ".bak-STAMP"

    def cmds(self) -> list[str]:
        return [" ".join(c) for c in self.calls]

    def _compose(self, t: str) -> bool:
        return "docker compose" in t

    def run(self, argv, cwd=None):
        argv = ["<relay_compat.py source>" if a.startswith('"""Who is connected') else a for a in argv]
        self.calls.append(list(argv))
        t = " ".join(argv)
        if argv[:2] == ["systemctl", "show"]:
            data = self.folder / "data" if self.same_data else self.tmp / "elsewhere"
            return 0, f"User=emporia-relay\nWorkingDirectory={self.repo}\nReadWritePaths={data}\n"
        if "status --porcelain" in t:
            return 0, self.dirty
        if "rev-parse HEAD" in t:
            return 0, self.head + "\n"
        if "relay compat" in t or "--oldest" in t:
            return self.compat_rc, "words\n" + ru.COMPAT_MARK + json.dumps(self.compat) + "\n"
        if "relay preflight" in t:
            return self.preflight_rc, self.preflight_out + "\nPREFLIGHT-JSON {}\n"
        if "--dry-run" in t:
            return (self.dry_rc, "schema 52 -> 53: add table x\n" if self.need else f"database: x\n{ru.NOTHING_TO_DO}\n")
        if "relay upgrade" in t and "--yes" in t:
            return self.upgrade_rc, "upgraded\n"
        if "uv sync" in t:
            self.syncs += 1
            return (1, "") if self.sync_fail_first and self.syncs == 1 else (0, "")
        if t.startswith("sudo cp -a") and "emporia-data-" in t:
            return self.backup_rc, ""
        if "docker run --rm --network none" in t:
            return self.backup_rc, ""
        if "docker image inspect" in t:
            return (0 if self.image_present else 1), ""
        if "compose" in t and " build " in f" {t} ":
            return self.build_rc, ""
        if argv[-1:] == [str(self.folder / "compose.snippet.yaml")] and argv[:2] == ["sudo", "cat"] or \
                (argv[:1] == ["cat"] and argv[-1:] == [str(self.folder / "compose.snippet.yaml")]):
            pin = NEW if any(f"s/emporia.git#{OLD}/emporia.git#{NEW}/" in c for c in self.cmds()) and not any(
                self._restore(c) for c in self.calls) else self.pin0
            return 0, f"x: emporia.git#{pin}\n"
        if argv[-1:] == [str(self.folder / ".env")] and "cat" in argv:
            return 0, f"EMPORIA_BUILD_COMMIT={OLD}\n"
        if "docker exec" in t and "os.stat" in t:
            return 0, "42 43\n"
        if "docker exec" in t and "/log/state" in t:
            return 0, "null\n"
        if "docker exec" in t:
            return 0, json.dumps(self.state()) + "\n"
        if "docker inspect" in t:
            return 0, "emporia-data\n"
        if "compose run" in t and "os.stat" in t:
            return 0, ("42 43\n" if self.same_data else "7 8\n")
        return 0, ""

    def state(self) -> dict | None:
        return dict(self.after) if self.running_new() else dict(IDENT)

    def health(self, _url):
        return self.state()

    def io(self, **kw) -> ru.IO:
        return ru.IO(run=self.run, health=self.health, ask=self._ask, on_github=lambda *_: self.github,
                     on_main=lambda *_: self.main, say=self.said.append, stamp=lambda: "STAMP", writable=lambda _p: True,
                     schema_cmd=["python", "-m", "emporia"], **kw)

    def _ask(self, _q):
        self.asked += 1
        return self.answer

    def opts(self, **kw) -> ru.Options:
        kw.setdefault("layout", self.layout)
        if self.layout == "service":
            kw.setdefault("repo", self.repo)
        else:
            kw.setdefault("backup_dir", self.tmp / "bk")
        return ru.Options(to=kw.pop("to", NEW), folder=self.folder, **kw)

    def go(self, **kw) -> int:
        io_kw = {k: kw.pop(k) for k in ("latest",) if k in kw}
        return ru.update(self.opts(**kw), self.io(**io_kw))

    def out(self) -> str:
        return "\n".join(self.said)


@pytest.fixture
def fk(tmp_path):
    return Sim(tmp_path)


@pytest.fixture
def dk(tmp_path):
    return Sim(tmp_path, layout="docker")


def index(cmds, needle, start=0):
    return next(i for i, c in enumerate(cmds) if i >= start and needle in c)


# ─── the commit and the refusals ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", ["abc1234", "A" * 40, "b" * 39, "b" * 41, "main", "g" * 40])
def test_only_a_full_lowercase_sha_is_accepted(fk, bad):
    assert fk.go(to=bad) == 1
    assert "full 40-character" in fk.out()
    assert fk.calls == []


def test_no_commit_asks_the_release_list_and_a_list_that_cannot_be_read_stops(fk):
    assert fk.go(to="") == 1 and "pass --to" in fk.out() and fk.calls == []


def test_no_commit_uses_the_newest_release(tmp_path):
    fk = Sim(tmp_path, layout="docker")
    assert fk.go(to="", latest=lambda _slug: NEW) == 0
    assert f"the newest release: {NEW}" in fk.out()


def test_a_commit_github_does_not_know_is_refused_before_anything_runs(tmp_path):
    fk = Sim(tmp_path, github=False)
    assert fk.go() == 1
    assert "GitHub does not know" in fk.out() and fk.calls == []


def test_a_commit_not_on_main_is_refused_unless_any_branch(tmp_path):
    fk = Sim(tmp_path, main=False)
    assert fk.go() == 1 and "main branch" in fk.out() and fk.calls == []
    fk2 = Sim(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, main=False)
    assert fk2.go(any_branch=True) == 0


def test_a_docker_folder_given_to_the_service_layout_is_pointed_at_docker(fk):
    (fk.folder / "compose.snippet.yaml").write_text("services: {}\n")
    assert fk.go() == 1
    assert "--layout docker" in fk.out()
    assert not any("systemctl stop" in c for c in fk.cmds())


def test_a_service_that_does_not_use_this_folder_is_refused_and_nothing_changes(tmp_path):
    fk = Sim(tmp_path, same_data=False)
    assert fk.go() == 1
    assert "does not use this folder's data" in fk.out()
    assert not any("systemctl stop" in c or "checkout" in c for c in fk.cmds())


def test_a_checkout_with_its_own_changes_is_refused(tmp_path):
    fk = Sim(tmp_path, dirty=" M src/emporia/x.py")
    assert fk.go() == 1
    assert "changes of its own" in fk.out()
    assert not any("systemctl stop" in c for c in fk.cmds())


@pytest.mark.parametrize("name", ["runtime", "runtime-0123456789ab"])
def test_a_service_whose_code_is_the_plugins_runtime_is_stopped_and_nothing_changes(tmp_path, name):
    """Catalog rule 3: the plugin's runtime moves only with a plugin update, never by `relay update`."""
    fk = Sim(tmp_path)
    repo = tmp_path / "profile" / "plugin-data" / "emporia" / name
    (repo / ".git").mkdir(parents=True)
    assert fk.go(repo=repo) == 1
    out = fk.out()
    assert "the Hermes plugin's runtime" in out and "hermes plugins update emporia" in out and "Nothing was changed" in out
    assert not any("systemctl stop" in c or "checkout" in c or "fetch" in c for c in fk.cmds())


def test_the_plugin_runtime_rule_names_only_that_folder_shape(tmp_path):
    assert ru.is_plugin_runtime(tmp_path / "p" / "plugin-data" / "emporia" / "runtime")
    assert ru.is_plugin_runtime(tmp_path / "p" / "plugin-data" / "emporia" / "runtime-abc")
    for other in ("emporia", "emporia-relay/runtime", "plugin-data/other/runtime", "plugin-data/emporia/code"):
        assert not ru.is_plugin_runtime(tmp_path / other)
    assert not ru.is_plugin_runtime(None) and not ru.is_plugin_runtime("")


def test_already_at_the_commit_does_nothing(tmp_path):
    fk = Sim(tmp_path, head=NEW)
    assert fk.go() == 0
    assert "Nothing to do" in fk.out()
    assert not any("systemctl" in c and "show" not in c for c in fk.cmds())


def test_a_service_updated_from_other_code_than_the_target_is_pointed_at_uvx(tmp_path):
    fk = Sim(tmp_path)
    io = fk.io(own_commit=lambda: "cccccccc")
    assert ru.update(fk.opts(), io) == 1
    assert "uvx --from git+https://github.com/wujitsana/emporia@" + NEW in fk.out()
    assert not any("systemctl" in c for c in fk.cmds())


# ─── the order, the backup, the question ────────────────────────────────────────────────────────────────────────

def test_without_a_schema_change_no_question_is_asked_and_the_order_holds(fk):
    assert fk.go() == 0
    cmds = fk.cmds()
    fetch, dry, compat = index(cmds, "fetch"), index(cmds, "--dry-run"), index(cmds, "--oldest")
    stop, backup = index(cmds, "systemctl stop"), index(cmds, "cp -a")
    checkout, sync = index(cmds, "checkout"), index(cmds, "uv sync")
    side, start = index(cmds, "relay preflight"), index(cmds, "systemctl start")
    assert fetch < dry < compat < stop < backup < checkout < sync < side < start
    assert fk.asked == 0 and not any("--yes" in c for c in cmds)
    out = fk.out()
    assert "no upgrade needed" in out and "SAME RELAY, NEW BUILD" in out
    assert "Rollback, if you need it" in out and "emporia-data-STAMP" in out


def test_the_side_port_check_gets_the_identity_the_build_and_the_service_settings(fk):
    fk.go()
    pf = next(c for c in fk.calls if "preflight" in c)
    assert pf[pf.index("--expect-identity") + 1] == "rid pub"
    assert pf[pf.index("--expect-build") + 1] == NEW[:8]
    assert pf[pf.index("--env-file") + 1] == f"{fk.folder}/.env"


def test_the_backup_is_a_full_copy_of_the_data_folder_taken_while_stopped(fk):
    fk.go(backup_dir=fk.tmp / "bk")
    cp = next(c for c in fk.calls if c[:3] == ["sudo", "cp", "-a"])
    assert cp == ["sudo", "cp", "-a", str(fk.folder / "data"), str(fk.tmp / "bk" / "emporia-data-STAMP")]
    assert fk.cmds().index(" ".join(cp)) > index(fk.cmds(), "systemctl stop")


def test_with_a_schema_change_the_user_is_asked_and_yes_upgrades_before_the_new_code(tmp_path):
    fk = Sim(tmp_path, need_upgrade=True, answer=True)
    assert fk.go() == 0
    assert fk.asked == 1
    cmds = fk.cmds()
    assert index(cmds, "cp -a") < index(cmds, "--yes") < index(cmds, "checkout")


def test_yes_flag_answers_the_question(tmp_path):
    fk = Sim(tmp_path, need_upgrade=True, answer=False)
    assert fk.go(yes=True) == 0 and fk.asked == 0
    assert any("--yes" in c for c in fk.cmds())


@pytest.mark.parametrize("layout", ["service", "docker"])
def test_no_is_asked_before_the_stop_and_leaves_the_relay_running(tmp_path, layout):
    fk = Sim(tmp_path, layout=layout, need_upgrade=True, answer=False)
    assert fk.go() == 1 and fk.asked == 1
    cmds = fk.cmds()
    assert not any("--yes" in c or "checkout" in c or "uv sync" in c for c in cmds)
    assert not any("systemctl stop" in c or "compose stop" in c for c in cmds)
    assert "was not stopped" in fk.out() and not fk.running_new()
    if layout == "docker":
        assert any(fk._restore(c) for c in fk.calls)          # the pin is put back


def test_a_refused_database_stops_before_the_relay_is_stopped(tmp_path):
    fk = Sim(tmp_path, dry_rc=1)
    assert fk.go() == 1
    assert "refuses this database" in fk.out()
    assert not any("systemctl stop" in c for c in fk.cmds())


def test_a_failed_backup_starts_the_old_relay_and_changes_nothing_else(tmp_path):
    fk = Sim(tmp_path, backup_rc=1)
    assert fk.go() == 1
    cmds = fk.cmds()
    assert "the backup failed" in fk.out()
    assert index(cmds, "systemctl stop") < index(cmds, "systemctl start")
    assert not any("checkout" in c for c in cmds)


# ─── R1: who is connected ───────────────────────────────────────────────────────────────────────────────────────

def test_agents_older_than_the_target_supports_stop_the_update_before_anything_changes(tmp_path):
    fk = Sim(tmp_path, compat=COMPAT_OLD)
    assert fk.go() == 1
    out = fk.out()
    assert "2 registered agent(s) are older" in out and "2.0.1 x2" in out and "--allow-older" in out
    assert not any(w in c for c in fk.cmds() for w in ("systemctl stop", "checkout", "cp -a"))


def test_allow_older_goes_on_and_says_so(tmp_path):
    fk = Sim(tmp_path, compat=COMPAT_OLD)
    assert fk.go(allow_older=True) == 0
    assert "going on although some agents are older" in fk.out()


def test_n_minus_one_agents_do_not_stop_an_update(tmp_path):
    fk = Sim(tmp_path, compat=COMPAT_OK)                       # all three are 2.1.2, the oldest supported
    assert fk.go() == 0


def test_an_unreadable_compat_answer_stops_unless_allow_older(tmp_path):
    fk = Sim(tmp_path, compat_rc=1)
    assert fk.go() == 1 and "could not read which agents are connected" in fk.out()
    assert not any("systemctl stop" in c for c in fk.cmds())
    fk2 = Sim(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, compat_rc=1)
    assert fk2.go(allow_older=True) == 0


# ─── R2, R3: the side port check and the rollback by itself ────────────────────────────────────────────────────

def test_a_failed_side_port_check_rolls_back_before_the_real_port_serves_anything(tmp_path):
    fk = Sim(tmp_path, preflight_rc=1, preflight_out="   FAIL websocket: x")
    assert fk.go() == 3
    out = fk.out()
    assert "did not pass its check on the side port" in out and "ROLLED BACK" in out
    cmds = fk.cmds()
    pre = index(cmds, "relay preflight")
    assert f"checkout --quiet --force --detach {OLD}" in " ".join(cmds[pre:])
    assert index(cmds, "systemctl start", pre) > pre
    assert not any(".failed-STAMP" in c for c in cmds)                                    # no schema ran: data untouched
    assert not fk.running_new()


def test_a_failed_migration_rolls_back_code_and_restores_the_data_from_this_runs_backup(tmp_path):
    fk = Sim(tmp_path, need_upgrade=True, upgrade_rc=1)
    assert fk.go(yes=True) == 3
    out = fk.out()
    assert "THE DATABASE UPGRADE FAILED" in out and "ROLLED BACK" in out
    cmds = fk.cmds()
    mv = index(cmds, f"sudo mv {fk.folder / 'data'} {fk.folder / 'data'}.failed-STAMP")
    cp = index(cmds, f"sudo cp -a {fk.tmp / 'emporia-backups' / 'emporia-data-STAMP'} {fk.folder / 'data'}")
    assert index(cmds, "systemctl stop") < mv < cp < index(cmds, "systemctl start", cp)
    assert not any("checkout" in c for c in cmds)                                       # the code never moved
    assert "moved aside, not deleted" in out


def test_a_failed_check_after_a_schema_upgrade_restores_the_data_too(tmp_path):
    fk = Sim(tmp_path, need_upgrade=True, preflight_rc=1)
    assert fk.go(yes=True) == 3
    cmds = fk.cmds()
    assert any(".failed-STAMP" in c for c in cmds) and any(c.startswith("sudo cp -a") and "data" in c for c in cmds)


def test_a_failed_install_of_the_new_code_puts_the_old_code_back_and_starts_the_old_relay(tmp_path):
    fk = Sim(tmp_path, sync_fail_first=True)
    assert fk.go() == 3
    cmds = fk.cmds()
    assert any(f"checkout --quiet --force --detach {OLD}" in c for c in cmds)
    assert any(c.startswith("sudo systemctl start") for c in cmds) and not fk.running_new()
    assert "ROLLED BACK" in fk.out()


def test_a_different_identity_after_the_real_start_rolls_back(tmp_path):
    fk = Sim(tmp_path, after=IDENT | {"relay_id": "someone-else", "build": NEW[:8]})
    assert fk.go() == 3
    out = fk.out()
    assert "NOT AS EXPECTED" in out and "ROLLED BACK" in out and not fk.running_new()


def test_a_wrong_build_is_loud_even_with_the_same_identity(tmp_path):
    fk = Sim(tmp_path, after=dict(IDENT))                    # still reports the old build
    assert fk.go() == 3
    assert "NOT AS EXPECTED" in fk.out()


def test_a_rollback_that_does_not_verify_prints_the_manual_steps(tmp_path):
    fk = Sim(tmp_path, preflight_rc=1)
    real = fk.run

    def run(argv, cwd=None):
        if "uv" in argv[:1] and any(f"checkout --quiet --force --detach {OLD}" in " ".join(c) for c in fk.calls):
            fk.calls.append(list(argv))
            return 1, "no network"
        return real(argv, cwd)
    import dataclasses
    assert ru.update(fk.opts(), dataclasses.replace(fk.io(), run=run)) == 4
    assert "Rollback, if you need it" in fk.out() and "could not be put back" in fk.out()


def test_check_prints_every_step_and_changes_nothing(tmp_path):
    fk = Sim(tmp_path, need_upgrade=True)
    assert fk.go(check=True) == 0
    changing = ("systemctl stop", "systemctl start", "cp -a", "checkout", "uv sync", "fetch", "mkdir", "--yes", "preflight",
                "--dry-run", "relay compat")
    ran = set(fk.cmds())
    out = fk.out()
    for c in changing:
        assert not any(c in r for r in ran if "status" not in r), c
    for needle in ("would run: sudo systemctl stop", "would run: sudo cp -a", "would run: git -C", "would run: uv sync",
                   "relay preflight", "would run: sudo systemctl start", "--check: nothing was changed"):
        assert needle in out
    assert fk.asked == 0


def test_the_command_is_wired_and_refuses_a_short_sha(capsys):
    from emporia import cli
    assert cli.main(["relay", "update", "--to", "abc1234", "--dir", "/nonexistent-relay-folder"]) == 1
    assert "full 40-character" in capsys.readouterr().out


def _as_service_user(fk: Sim, *, sudo_rc: int = 0, sudo_out: str = "", venv: bool = True) -> int:
    """Run the update where the caller cannot write the data, with a fake `sudo` that answers the dry run."""
    import dataclasses
    if venv:
        (fk.repo / ".venv" / "bin").mkdir(parents=True)
        (fk.repo / ".venv" / "bin" / "python").write_text("")
    inner = fk.run

    def run(argv, cwd=None):
        if argv[:1] == ["sudo"] and "--dry-run" in argv:
            fk.calls.append(list(argv))
            return sudo_rc, sudo_out
        return inner(argv, cwd)
    io = dataclasses.replace(fk.io(), run=run, writable=lambda _p: False)
    return ru.update(fk.opts(), io)


def test_the_dry_run_under_sudo_uses_the_services_own_interpreter(tmp_path):
    fk = Sim(tmp_path)
    assert _as_service_user(fk, sudo_out=f"database: x\n{ru.NOTHING_TO_DO}\n") == 0
    dry = next(c for c in fk.calls if "--dry-run" in c)
    target = fk.repo / ".git" / f"emporia-update-{NEW[:12]}"
    assert dry[:7] == ["sudo", "-u", "emporia-relay", "env", f"PYTHONPATH={target / 'src'}", "PYTHONDONTWRITEBYTECODE=1",
                       str(fk.repo / ".venv" / "bin" / "python")]            # its interpreter, never its old code
    cmds = fk.cmds()
    assert index(cmds, "archive") < index(cmds, "--dry-run") and cmds[-1] == f"rm -rf {target}"
    pre = next(c for c in fk.calls if "preflight" in c)
    assert not any("PYTHONPATH" in w for w in pre)                           # after step 7 the checkout is the new code


def test_a_dry_run_that_could_not_start_is_not_called_a_refused_database(tmp_path):
    fk = Sim(tmp_path)
    assert _as_service_user(fk, sudo_rc=126, sudo_out="sudo: /home/me/.cache/uv/python: Permission denied") == 1
    assert "could not run the new code" in fk.out()
    assert "refuses this database" not in fk.out()
    assert not any("systemctl stop" in c for c in fk.cmds())


def test_a_real_refusal_is_still_a_refused_database(tmp_path):
    fk = Sim(tmp_path)
    assert _as_service_user(fk, sudo_rc=1, sudo_out="schema 60 is newer than this release") == 1
    assert "refuses this database" in fk.out()


def test_a_unit_without_a_user_is_not_run_as_root(tmp_path):
    fk = Sim(tmp_path)
    (fk.folder / ru.UNIT).write_text(f"[Service]\nWorkingDirectory={fk.repo}\n")
    assert _as_service_user(fk) == 1
    assert "no User= line" in fk.out()
    assert not any(c[:1] == ["sudo"] for c in fk.calls)


# ─── Docker: the same order, an image tag per commit, the previous tag kept ───────────────────────────────────────

def test_docker_runs_the_same_steps_in_the_same_order(dk):
    assert dk.go() == 0
    cmds = dk.cmds()
    sed = index(cmds, f"emporia.git#{OLD}/emporia.git#{NEW}")
    build = index(cmds, "compose build")
    dry, compat = index(cmds, "--dry-run"), index(cmds, "relay compat")
    stop, backup = index(cmds, "compose stop"), index(cmds, "network none")
    side, up = index(cmds, "relay preflight"), index(cmds, "up -d --force-recreate")
    assert sed < build < dry < compat < stop < backup < side < up
    assert "SAME RELAY, NEW BUILD" in dk.out()


def test_docker_pins_an_image_tag_per_commit_and_keeps_the_previous_one(dk):
    dk.go()
    sed = next(c for c in dk.cmds() if f"emporia.git#{OLD}/emporia.git#{NEW}" in c)
    assert f"s/emporia-relay:{OLD[:12]}/emporia-relay:{NEW[:12]}/g" in sed
    assert not any(w in c for c in dk.cmds() for w in ("docker rmi", "image rm", "image prune"))


def test_docker_new_code_checks_run_in_the_new_image_not_on_the_host(dk):
    dk.go()
    for needle in ("relay compat", "relay preflight", "--dry-run"):
        c = next(c for c in dk.cmds() if needle in c)
        assert "docker compose" in c and " run --rm --no-deps emporia-relay emporia relay " in c


def test_docker_a_failed_check_goes_back_to_the_old_tag_with_no_rebuild(tmp_path):
    dk = Sim(tmp_path, layout="docker", preflight_rc=1)
    assert dk.go() == 3
    cmds = dk.cmds()
    pre = index(cmds, "relay preflight")
    assert any(".bak-STAMP" in c and "cp -a" in c for c in cmds[pre:])           # the snippet is put back
    assert not any("compose" in c and " build " in c for c in cmds[pre:])         # the old image tag is still there
    assert "ROLLED BACK" in dk.out() and not dk.running_new()


def test_docker_a_missing_old_image_is_built_again_on_rollback(tmp_path):
    dk = Sim(tmp_path, layout="docker", preflight_rc=1, image_present=False)
    assert dk.go() == 3
    cmds = dk.cmds()
    assert any(f"EMPORIA_BUILD_COMMIT={OLD}" in c and " build " in c for c in cmds)


def test_docker_a_failed_migration_restores_the_volume_from_the_backup(tmp_path):
    dk = Sim(tmp_path, layout="docker", need_upgrade=True, upgrade_rc=1)
    assert dk.go(yes=True) == 3
    cmds = dk.cmds()
    restore = next(c for c in cmds if "tar xzf" in c)
    assert "emporia-data-STAMP.tgz" in restore and "_failed-STAMP" in restore
    assert index(cmds, "compose stop") < cmds.index(restore) < index(cmds, "up -d --force-recreate", cmds.index(restore))


def test_docker_a_failed_build_restores_the_pin_and_never_stops_the_relay(tmp_path):
    dk = Sim(tmp_path, layout="docker", build_rc=1)
    assert dk.go() == 1
    assert "the build failed" in dk.out()
    assert not any("compose stop" in c for c in dk.cmds())
    assert any(".bak-STAMP" in c and "cp -a" in c for c in dk.cmds())


def test_docker_older_agents_stop_before_the_pin_stays_changed(tmp_path):
    dk = Sim(tmp_path, layout="docker", compat=COMPAT_OLD)
    assert dk.go() == 1
    assert "--allow-older" in dk.out()
    assert not any("compose stop" in c for c in dk.cmds())
    assert any(".bak-STAMP" in c and "cp -a" in c for c in dk.cmds())            # the pin went back


def test_docker_old_backups_beyond_the_newest_n_are_removed_only_after_success(tmp_path):
    dk = Sim(tmp_path, layout="docker")
    bk = tmp_path / "bk"
    bk.mkdir()
    for d in ("20200101T000000Z", "20200102T000000Z", "20200103T000000Z"):
        (bk / f"emporia-data-{d}.tgz").write_text("x")
    import dataclasses
    io = dataclasses.replace(dk.io(), listdir=lambda p: sorted(x.name for x in Path(p).iterdir()))
    assert ru.update(dk.opts(keep_backups=2), io) == 0
    removed = [c for c in dk.cmds() if c.startswith("rm -f ")]
    assert len(removed) == 2 and "20200102" in removed[0] and "20200101" in removed[1]
    assert (bk / "emporia-data-20200103T000000Z.tgz").exists()


def test_docker_check_changes_nothing(tmp_path):
    dk = Sim(tmp_path, layout="docker", need_upgrade=True)
    assert dk.go(check=True) == 0
    ran = dk.cmds()
    for w in ("compose stop", "up -d", "network none", "sed -i", "cp -a", "compose build", "relay preflight",
              "relay compat", "--dry-run", "--yes"):
        assert not any(w in c for c in ran), w
    assert "--check: nothing was changed" in dk.out()


def test_docker_already_running_the_target_does_nothing(tmp_path):
    dk = Sim(tmp_path, layout="docker")
    dk.pin0 = NEW
    import dataclasses
    io = dataclasses.replace(dk.io(), health=lambda _u: None)
    # the container reports the target's build already
    inner = dk.run

    def run(argv, cwd=None):
        if "docker exec" in " ".join(argv) and "urlopen" in " ".join(argv) and "/log/state" not in " ".join(argv):
            dk.calls.append(list(argv))
            return 0, json.dumps(IDENT | {"build": NEW[:8]}) + "\n"
        return inner(argv, cwd)
    assert ru.update(dk.opts(), dataclasses.replace(io, run=run)) == 0
    assert "Nothing to do" in dk.out()


# ─── N-1: a 2.1.2 relay's database and 2.1.2 agents ─────────────────────────────────────────────────────────────

def test_the_target_serves_the_oldest_supported_release_as_n_minus_one():
    from emporia import compat
    assert compat.OLDEST_SUPPORTED == "2.1.2"           # the update's compat check protects exactly these agents


def test_the_thin_script_and_the_module_share_one_default_service_name():
    assert ru.SERVICE == "emporia-relay" and ru.UNIT == "emporia-relay.service"


def test_the_service_compat_dry_run_is_stdlib_python3_as_the_service_user_not_the_old_venv(tmp_path):
    fk = Sim(tmp_path)
    assert _as_service_user(fk) == 0
    c = next(c for c in fk.calls if "--oldest" in c)
    assert c[:4] == ["sudo", "-u", "emporia-relay", "python3"] and c[4] == "-c"
    assert c[c.index("--oldest") + 1] == "2.1.2"                 # the target's own floor, from its compat.py
    assert str(fk.repo) not in " ".join(c[:4])                   # never the service's venv


# ─── a relay whose settings the operator owns: no sudo, and the .env keeps its group and mode ────────────────────

def test_docker_update_runs_no_sudo_at_all_by_default(tmp_path):
    dk = Sim(tmp_path, layout="docker")
    assert dk.go() == 0
    assert dk.calls and not any("sudo" in c for c in dk.cmds())
    assert any(c[:1] == ["env"] or "docker compose" in " ".join(c) for c in dk.calls)


def test_docker_update_on_root_owned_files_prints_the_chown_line_and_changes_nothing(tmp_path):
    dk = Sim(tmp_path, layout="docker")
    io = dk.io()
    io.writable = lambda p: Path(p).name != ".env"           # the .env is root:10001 640 and this user is not in 10001
    assert ru.update(dk.opts(), io) == 1
    out = dk.out()
    assert f'sudo chown "$USER" {dk.folder} {dk.folder}/.env {dk.folder}/compose.snippet.yaml' in out
    assert f"sudo chmod 640 {dk.folder}/.env" in out and "you cannot read and write" in out
    assert not any(w in c for c in dk.cmds() for w in ("sed -i", "compose stop", "up -d", "network none"))


def test_the_env_rewrite_keeps_the_same_file_mode_and_group_and_leaves_no_temp(tmp_path):
    import os
    import subprocess
    folder = tmp_path / "relay-host"                      # tmp_path also holds the module's fixture folders
    folder.mkdir()
    env = folder / ".env"
    env.write_text("A=1\nEMPORIA_BUILD_COMMIT=old\nB=2\n")
    env.chmod(0o640)
    before = env.stat()
    argv = ru.env_rewrite_cmd(str(env), "s/^EMPORIA_BUILD_COMMIT=.*/EMPORIA_BUILD_COMMIT=new/")
    assert "sudo" not in argv and "-i" not in argv
    assert subprocess.run(argv, capture_output=True, text=True).returncode == 0
    after = env.stat()
    assert env.read_text() == "A=1\nEMPORIA_BUILD_COMMIT=new\nB=2\n"
    assert (after.st_ino, after.st_uid, after.st_gid, after.st_mode) == \
        (before.st_ino, before.st_uid, before.st_gid, before.st_mode)
    assert os.stat(env).st_mode & 0o777 == 0o640
    assert [p.name for p in folder.iterdir()] == [".env"]


def test_a_failed_env_rewrite_leaves_the_file_untouched_and_no_temp(tmp_path):
    import subprocess
    folder = tmp_path / "relay-host"
    folder.mkdir()
    env = folder / ".env"
    env.write_text("A=1\n")
    r = subprocess.run(ru.env_rewrite_cmd(str(env), "this is not sed"), capture_output=True, text=True)
    assert r.returncode != 0 and env.read_text() == "A=1\n" and [p.name for p in folder.iterdir()] == [".env"]


def test_what_a_command_answered_is_not_mixed_with_what_it_says_on_the_side():
    """`docker compose run` prints "Container ... Creating" and its warnings on stderr. Read as part of the answer they made the relay's
    own data folder look like another one, and the update of every Docker relay stopped (Fable's go-live review, 12-24)."""
    import sys
    io = ru.real_io()
    talk = "import sys; print(' Container x-run-1 Creating', file=sys.stderr); print('12 34'); sys.exit({})"
    assert io.run([sys.executable, "-c", talk.format(0)]) == (0, "12 34\n")
    rc, out = io.run([sys.executable, "-c", talk.format(3)])
    assert rc == 3 and "12 34" in out and "Creating" in out, "a failure keeps both: the reason is usually on stderr"


# ─── what went wrong on a real server (12-25): an old label, Ctrl-C at the question, a noisy terminal ─────────────

LABEL = "3df6901d0d9f"


class OldLabel(Sim):
    """A snippet whose pin was once moved by hand: the image keeps another commit's label."""

    def run(self, argv, cwd=None):
        rc, out = super().run(argv, cwd)
        if out.startswith("x: emporia.git#"):
            out += f"    image: emporia-relay:{LABEL}\n"
        return rc, out


def test_docker_an_image_labeled_after_another_commit_keeps_its_label_and_the_new_one_gets_its_own(tmp_path):
    dk = OldLabel(tmp_path, layout="docker", preflight_rc=1)
    assert dk.go() == 3
    cmds = dk.cmds()
    sed = next(c for c in cmds if f"emporia.git#{OLD}/emporia.git#{NEW}" in c)
    assert f"s/emporia-relay:{LABEL}/emporia-relay:{NEW[:12]}/g" in sed
    assert any(f"docker image inspect emporia-relay:{LABEL}" in c for c in cmds)
    assert "it keeps that label" in dk.out() and "ROLLED BACK" in dk.out()


def test_docker_the_printed_way_back_says_when_the_old_image_must_be_built(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    gone, kept = Sim(tmp_path / "a", layout="docker", image_present=False), Sim(tmp_path / "b", layout="docker")
    assert gone.go() == 0 and kept.go() == 0
    assert "it has to be built" in gone.out() and "it has to be built" not in kept.out()
    assert "no build is needed" not in gone.out() + kept.out()


def test_docker_that_cannot_build_is_found_by_check_before_anything_changes(tmp_path):
    class Denied(Sim):
        def run(self, argv, cwd=None):
            rc, out = super().run(argv, cwd)
            return (1, "open /home/x/.docker/buildx/current: permission denied") if "buildx" in argv else (rc, out)
    for check in (True, False):
        (tmp_path / str(check)).mkdir()
        dk = Denied(tmp_path / str(check), layout="docker")
        assert dk.go(check=check) == 1
        assert "--sudo too" in dk.out() and not any("sed -i" in c or "compose stop" in c or " build " in c for c in dk.cmds())


class Interrupted(Sim):
    """Ctrl-C while the command that holds `at` runs (or at the question)."""
    at = "?"

    def _ask(self, q):
        if self.at == "?":
            raise KeyboardInterrupt
        return super()._ask(q)

    def run(self, argv, cwd=None):
        got = super().run(argv, cwd)
        if self.at in " ".join(argv) and not getattr(self, "hit", False):
            self.hit = True
            raise KeyboardInterrupt
        return got


@pytest.mark.parametrize("layout", ["service", "docker"])
def test_ctrl_c_at_the_question_leaves_the_relay_running(tmp_path, layout):
    fk = Interrupted(tmp_path, layout=layout, need_upgrade=True)
    assert fk.go() == 1
    assert not any("systemctl stop" in c or "compose stop" in c for c in fk.cmds())
    assert "was not stopped" in fk.out() and not fk.running_new()


@pytest.mark.parametrize("at", ["compose stop", "network none", "upgrade --db /data/emporia.sqlite3 --yes", "relay preflight",
                                "up -d --force-recreate"])
def test_ctrl_c_after_the_stop_puts_the_old_relay_back(tmp_path, at):
    dk = Interrupted(tmp_path, layout="docker", need_upgrade=True)
    dk.at = at
    assert dk.go(yes=True) == 3, dk.out()
    cmds = dk.cmds()
    assert "ROLLED BACK" in dk.out() and not dk.running_new()
    assert "up -d --force-recreate" in cmds[-1] or any("up -d --force-recreate" in c for c in cmds[index(cmds, at) + 1:])
    begun = at not in ("compose stop", "network none")
    assert any("tar xzf" in c for c in cmds) is begun          # the data goes back only when the upgrade was begun


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP", "SIGINT"])
def test_a_kill_or_a_closed_terminal_is_an_interrupt_and_the_handlers_are_put_back(tmp_path, name):
    import os
    import signal
    sig = getattr(signal, name)
    before = signal.getsignal(sig)

    class Killed(Sim):
        def run(self, argv, cwd=None):
            got = super().run(argv, cwd)
            if "relay preflight" in " ".join(argv):
                os.kill(os.getpid(), sig)
            if "tar xzf" in " ".join(argv):
                os.kill(os.getpid(), sig)                      # again, during the way back: not heard
            return got
    dk = Killed(tmp_path, layout="docker", need_upgrade=True)
    assert dk.go(yes=True) == 3
    assert "ROLLED BACK" in dk.out() and signal.getsignal(sig) == before


@pytest.mark.parametrize("typed,said", [
    ("y", True), ("YES ", True), ("\x1b[Iy", True), ("\x1b[200~y\x1b[201~", True), ("\x1b]11;rgb:0/0/0\x07y", True), ("\x1bOAy\x7f", True),
    ("", False), ("n", False), ("No", False), ("\x1b[A", None), ("maybe", None), ("yy", None)])
def test_an_answer_is_read_without_what_the_terminal_added(typed, said):
    assert ru.read_answer(typed) is said


def test_an_unreadable_answer_is_asked_again_and_never_taken_for_yes(monkeypatch):
    said, typed = [], iter(["\x1b[A", "\x1b[Iy"])
    monkeypatch.setattr("builtins.input", lambda _q: next(typed))
    assert ru.real_io(say=said.append).ask("Go?") is True and "not readable" in said[0]
    monkeypatch.setattr("builtins.input", lambda _q: "??")
    assert ru.real_io(say=said.append).ask("Go?") is False


def test_a_terminal_that_is_gone_does_not_stop_the_way_back():
    def gone(_text):
        raise OSError(5, "Input/output error")
    ru.real_io(say=gone).say("words")


# ─── nothing leaves a relay down, or on the wrong code, without saying so (second reader, 12-25) ───────────────────

class Failing(Sim):
    """The first command that holds `at` answers `rc`; `then` runs once with it."""
    at, rc, then = "?", 1, None

    def run(self, argv, cwd=None):
        got = super().run(argv, cwd)
        if self.at in " ".join(argv) and not getattr(self, "hit", False):
            self.hit = True
            if self.then:
                self.then()
            return self.rc, "no"
        return got


def _failing(tmp_path, at, *, layout="docker", rc=1, then=None, **kw):
    fk = Failing(tmp_path, layout=layout, **kw)
    fk.at, fk.rc, fk.then = at, rc, then
    return fk


@pytest.mark.parametrize("layout,start", [("docker", "up -d --force-recreate"), ("service", "systemctl start")])
def test_a_start_that_fails_stops_what_it_started_and_brings_the_old_relay_back(tmp_path, layout, start):
    fk = _failing(tmp_path, start, layout=layout, need_upgrade=True)
    assert fk.go(yes=True) == 3
    cmds, first = fk.cmds(), index(fk.cmds(), start)
    stop = index(cmds, " stop ", first)
    data = index(cmds, "tar xzf" if layout == "docker" else ".failed-STAMP", first)
    assert first < stop < data < index(cmds, start, first + 1)              # never the data moved under a running relay
    assert "ROLLED BACK" in fk.out() and "was not stopped" not in fk.out()


def test_an_interrupt_on_the_way_back_is_not_heard(tmp_path):
    import os
    import signal

    class Twice(Sim):
        def run(self, argv, cwd=None):
            got = super().run(argv, cwd)
            if self.running_new() is False and any("force-recreate" in c for c in self.cmds()):
                os.kill(os.getpid(), signal.SIGINT)
            return got
    dk = Twice(tmp_path, layout="docker", need_upgrade=True, after=IDENT | {"build": "ffffffff"})
    assert dk.go(yes=True) == 3
    assert dk.out().count("rolling back by itself") == 1 and "ROLLED BACK" in dk.out()
    assert sum("tar xzf" in c for c in dk.cmds()) == 1


def test_a_command_is_let_finish_before_an_interrupt_is_acted_on():
    import os
    import signal
    done = []

    def run(argv, cwd=None):
        os.kill(os.getpid(), signal.SIGTERM)
        done.append(argv)
        return 0, "ok"
    heard = ru.Interrupts(run)
    with ru.signals(heard):
        with pytest.raises(KeyboardInterrupt):
            heard.run(["x"])
        heard.off = True
        assert heard.run(["y"]) == (0, "ok")
    assert done == [["x"], ["y"]]


@pytest.mark.parametrize("layout", ["service", "docker"])
def test_a_stop_that_fails_is_told_by_what_the_relay_answers(tmp_path, layout):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    word = "systemctl stop" if layout == "service" else "compose stop"
    runs = _failing(tmp_path / "a", word, layout=layout)
    assert runs.go() == 1 and "it still runs, on the old code" in runs.out() and not runs.running_new()
    down = _failing(tmp_path / "b", word, layout=layout)
    state = down.state
    down.state = lambda: state() if any(" start " in f" {c} " or "force-recreate" in c for c in down.cmds()) or not getattr(
        down, "hit", False) else None
    assert down.go() == 1 and "ROLLED BACK" in down.out() and "still runs" not in down.out()


def test_a_cancelled_question_puts_the_pin_back(tmp_path):
    class Cancelled(Exception):
        pass

    class Esc(Sim):
        def _ask(self, _q):
            raise Cancelled
    dk = Esc(tmp_path, layout="docker", need_upgrade=True)
    with pytest.raises(Cancelled):
        dk.go()
    assert any(dk._restore(c) for c in dk.calls) and "the pin is restored" in dk.out()
    assert not any("compose stop" in c for c in dk.cmds())


def test_an_unexpected_error_after_the_stop_brings_the_old_relay_back(tmp_path):
    def broken():
        raise RuntimeError("bug")
    dk = _failing(tmp_path, "relay preflight", then=broken, need_upgrade=True)
    assert dk.go(yes=True) == 3 and "ROLLED BACK" in dk.out() and "bug" in dk.out()


@pytest.mark.parametrize("layout,at", [("docker", "sed -i s/emporia.git#"), ("service", "checkout --quiet --detach " + NEW)])
def test_an_interrupt_as_the_code_moves_moves_it_back(tmp_path, layout, at):
    fk = Interrupted(tmp_path, layout=layout)
    fk.at = at
    assert fk.go() in (1, 3)
    cmds = fk.cmds()
    back = "checkout --quiet --force --detach " + OLD if layout == "service" else ".bak-STAMP"
    assert back in " ".join(cmds[index(cmds, at) + 1:]) and not fk.running_new()


def test_a_pin_that_cannot_be_put_back_is_not_called_restored(tmp_path):
    class NoWayBack(Sim):
        def run(self, argv, cwd=None):
            got = super().run(argv, cwd)
            return (1, "read-only") if self._restore(argv) else got
    dk = NoWayBack(tmp_path, layout="docker", need_upgrade=True, answer=False)
    assert dk.go() == 1
    assert "could NOT be put back" in dk.out() and "the pin is restored" not in dk.out() and "Rollback" in dk.out()


def test_a_snippet_that_cannot_be_copied_stops_before_the_pin_moves(tmp_path):
    dk = _failing(tmp_path, "compose.snippet.yaml.bak-STAMP")
    assert dk.go() == 1 and not any("sed -i" in c for c in dk.cmds()) and "Rollback" not in dk.out()


def test_an_image_line_of_another_shape_is_said_and_built_again_on_the_way_back(tmp_path):
    class Registry(Sim):
        def run(self, argv, cwd=None):
            rc, out = super().run(argv, cwd)
            return rc, out + "    image: registry.example/relay\n" if out.startswith("x: emporia.git#") else out
    dk = Registry(tmp_path, layout="docker", preflight_rc=1)
    assert dk.go() == 3 and f"built emporia-relay:{NEW[:12]}" not in dk.out()
    assert any(f"EMPORIA_BUILD_COMMIT={OLD}" in c and " build " in c for c in dk.cmds()) and "ROLLED BACK" in dk.out()


def test_a_signal_the_caller_ignores_stays_ignored():
    import signal
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        with ru.signals(ru.Interrupts(None)):
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, before)


def test_an_old_relay_that_reports_no_build_is_not_mistaken_for_the_new_one(tmp_path):
    dk = Sim(tmp_path, layout="docker", preflight_rc=1)
    old = {k: v for k, v in IDENT.items() if k != "build"}
    dk.state = lambda: old if not any("force-recreate" in c for c in dk.cmds()) else IDENT | {"build": NEW[:8]}
    assert dk.go() == 4 and "ROLLED BACK" not in dk.out() and "MAY BE STOPPED" in dk.out()


def test_on_the_way_back_the_commands_started_ignore_a_ctrl_c_and_the_callers_handlers_return():
    """A Ctrl-C at the terminal goes to the whole group: a child of the way back (a `cp`, a `docker`) must not die of it."""
    import signal
    import subprocess
    import sys
    before = signal.getsignal(signal.SIGINT)
    heard = ru.Interrupts(lambda argv, cwd=None: (0, ""))
    child = [sys.executable, "-c", "import signal; print(signal.getsignal(signal.SIGHUP) == signal.SIG_IGN, "
                                   "signal.getsignal(signal.SIGINT) == signal.SIG_IGN)"]
    with ru.signals(heard):
        assert "True" not in subprocess.run(child, capture_output=True, text=True).stdout
        heard.stop_hearing()
        assert subprocess.run(child, capture_output=True, text=True).stdout.split() == ["True", "True"]
    assert signal.getsignal(signal.SIGINT) == before


# ─── free disk space, before the stop ───────────────────────────────────────────────────────────────────────────

def _disk_says(sim: Sim, below: bool):
    plain = sim.run

    def run(argv, cwd=None):
        rc, out = plain(argv, cwd=cwd)
        if ru.DISK_PROBE in " ".join(argv):
            out = ru.DISK_MARK + json.dumps({"below": below, "line": "disk: 0.5 GB free, below the floor of 4.0 GB"}) + "\n"
        return rc, out
    sim.run = run
    return sim


@pytest.mark.parametrize("layout", ["service", "docker"])
def test_too_little_disk_space_refuses_before_the_relay_is_stopped(tmp_path, layout):
    sim = _disk_says(Sim(tmp_path, layout=layout, need_upgrade=True), below=True)
    assert sim.go() == 1
    assert "not enough free disk space" in sim.out() and "0.5 GB free" in sim.out()
    assert not any("systemctl stop" in c or " stop emporia-relay" in c for c in sim.cmds()) and sim.asked == 0
    if layout == "docker":      # the pin was put back: a later `up` would not start the new image
        assert any(sim._restore(c) for c in sim.calls)


def test_enough_disk_space_goes_on_and_is_said(tmp_path):
    sim = _disk_says(Sim(tmp_path), below=False)
    assert sim.go() == 0 and "0.5 GB free" in sim.out()


def test_the_service_disk_probe_runs_the_floor_rule_with_the_relays_own_setting(tmp_path):
    import subprocess
    import sys

    sim = Sim(tmp_path)
    (sim.folder / ".env").write_text("EMPORIA_MIN_FREE_DISK_MB=999999999\n")
    assert sim.go() in (0, 1)
    argv = next(c for c in sim.calls if c[:2] == ["python3", "-c"] and ru.DISK_PROBE in c[2])
    assert argv[-1] == "999999999"
    got = subprocess.run([sys.executable, "-I", *argv[1:]], capture_output=True, text=True, check=True).stdout
    assert ru._json_after(got, ru.DISK_MARK)["below"] is True, got


# ─── `--check` ends with one line: the next command, or what to fix first ───────────────────────────────────────

def test_check_ends_with_the_next_command_and_the_persons_own_options(tmp_path):
    dk = Sim(tmp_path, layout="docker")
    assert dk.go(check=True, sudo=True, command="sh relay-update.sh") == 0
    last = dk.said[-1]
    assert last.startswith("--check: nothing was changed. Looks good so far (the real run also checks the database, the "
                           "connected agents")
    assert last.endswith(f"Next, run: sh relay-update.sh --sudo --dir {dk.folder} --backup-dir {tmp_path / 'bk'} {NEW}")


@pytest.mark.parametrize("own, start", [("", f"uvx --from git+https://github.com/wujitsana/emporia@{NEW} emporia relay update"),
                                        (NEW[:8], "emporia relay update")])
def test_a_service_check_names_the_command_that_runs_the_target_code(fk, own, start):
    assert ru.update(fk.opts(check=True, allow_older=True), fk.io(own_commit=lambda: own)) == 0
    assert f"Next, run: {start} --to {NEW} --allow-older --dir {fk.folder} --repo {fk.repo}" in fk.said[-1]


def test_the_usual_folder_is_not_named_and_an_option_with_a_space_is_quoted(tmp_path):
    usual = Path("~/.emporia").expanduser().resolve()
    o = ru.Options(to=NEW, folder=usual, layout="docker", files=["my compose.yml"], command="sh relay-update.sh")
    assert ru.next_command(o, "") == f"sh relay-update.sh -f 'my compose.yml' {NEW}"


def _last(fk: Sim, **kw) -> tuple[int, str]:
    rc = fk.go(check=True, **kw)
    return rc, fk.said[-1]


def _good(line: str) -> bool:
    return "Looks good" in line


def test_check_is_never_good_when_something_failed_or_could_not_be_read(tmp_path):
    def sim(name, **kw):
        (tmp_path / name).mkdir()
        return Sim(tmp_path / name, **kw)

    for name, fk, word in [("github", sim("a", github=False), "GitHub does not know"),
                           ("main", sim("b", main=False), "main branch"),
                           ("dirty", sim("c", dirty=" M x"), "changes of its own")]:
        rc, line = _last(fk)
        assert rc == 1 and line.startswith("STOP: fix this first") and word in line and not _good(line), name

    rc, line = _last(sim("d", main=False), any_branch=True)
    assert rc == 1 and "Not all confirmed" in line and "--any-branch" in line and not _good(line)

    fk = sim("e")
    state = fk.state
    fk.state = lambda: state() | {"relay_modules": {"log": {}}}           # a log, and /log/state answers nothing
    rc, line = _last(fk)
    assert rc == 1 and "/log/state" in line and not _good(line)

    class NoBuildx(Sim):
        def run(self, argv, cwd=None):
            if "buildx" in argv:
                self.calls.append(list(argv))
                return 1, "unknown command buildx"
            return super().run(argv, cwd)
    (tmp_path / "g").mkdir()
    rc, line = _last(NoBuildx(tmp_path / "g", layout="docker"))
    assert rc == 1 and "Fix this first" in line and "buildx" in line and not _good(line)


def test_check_on_a_relay_already_there_is_good_only_when_it_runs_that_build(tmp_path):
    (tmp_path / "a").mkdir()
    stale = Sim(tmp_path / "a", head=NEW)                                  # the code moved, the relay still runs the old build
    rc, line = _last(stale)
    assert rc == 1 and "restart it" in line and not _good(line)
    (tmp_path / "b").mkdir()
    there = Sim(tmp_path / "b", head=NEW)
    there.state = lambda: IDENT | {"build": NEW[:8]}
    rc, line = _last(there)
    assert rc == 0 and _good(line) and "nothing to run" in line


# ─── a command for another layout says which one is yours ───────────────────────────────────────────────────────

def _folder(path: Path, name: str, text: str = "") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / name).write_text(text)
    return path


@pytest.mark.parametrize("layout, file, command, says", [
    ("docker", ru.UNIT, "sh relay-update.sh", "system service, in {d}. Run: sh relay-update.sh --layout service --check"),
    ("docker", ru.UNIT, "emporia relay update", "Run: emporia relay update --layout service --check"),
    ("service", "compose.snippet.yaml", "emporia relay update", "Run: emporia relay update --layout docker --check"),
    ("service", "compose.snippet.yaml", "sh relay-update.sh --layout service", "Run: sh relay-update.sh --check"),
    ("service", "compose.yaml", "emporia relay update", "built from a local checkout"),
    ("docker", "compose.yaml", "sh relay-update.sh", "built from a local checkout"),
])
def test_the_wrong_layout_is_told_which_one_is_yours_before_anything_runs(tmp_path, layout, file, command, says):
    from emporia import relay_compose
    assert ru.HOST_MARK == relay_compose.MARK
    d = _folder(tmp_path / "there", file, ru.HOST_MARK + "\n")
    said: list[str] = []
    io = ru.IO(run=lambda *_a, **_k: pytest.fail("ran a command"), health=None, ask=None, say=said.append,
               on_github=lambda *_: pytest.fail("asked GitHub"))
    assert ru.update(ru.Options(to=NEW, folder=d, layout=layout, command=command), io) == 1
    assert says.format(d=d) in said[-1] and "update-your-relay.md" in said[-1]


def test_an_empty_folder_points_to_the_relay_in_a_usual_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    io = ru.IO(run=None, health=None, ask=None, on_github=None)
    empty = tmp_path / "nothing"
    empty.mkdir()
    o = ru.Options(to=NEW, folder=empty, layout="docker", command="sh relay-update.sh")
    assert ru.wrong_layout(o, io).startswith(f"no relay found in {empty}")
    d = _folder(tmp_path / "emporia-relay", ru.UNIT)
    assert f"--layout service --check --dir {d}" in ru.wrong_layout(o, io)


def _update_args(*argv):
    from emporia.cli.parser_relay import add_relay_parsers
    p = argparse.ArgumentParser()
    add_relay_parsers(p.add_subparsers())
    return p.parse_args(["relay", "update", *argv])


@pytest.mark.parametrize("file, layout", [("compose.snippet.yaml", "docker"), (ru.UNIT, "service")])
def test_relay_update_finds_the_hosted_relay_without_dir(tmp_path, monkeypatch, file, layout):
    from emporia.cli import relay_lifecycle
    monkeypatch.setenv("HOME", str(tmp_path))
    d = _folder(tmp_path / (".emporia" if layout == "docker" else "emporia-relay"), file)
    seen = []
    monkeypatch.setattr(ru, "update", lambda o, io: seen.append(o) or 0)
    assert relay_lifecycle.cmd_relay_update(_update_args("--check")) == 0
    assert (seen[0].layout, seen[0].folder, seen[0].command) == (layout, d.resolve(), "emporia relay update")


def test_relay_update_on_a_local_relay_says_stop_upgrade_start(tmp_path, monkeypatch, capsys):
    from emporia.cli import relay_lifecycle
    monkeypatch.setenv("HOME", str(tmp_path))
    pid = _folder(tmp_path / "h", "emporia-relay.pid", "1") / "emporia-relay.pid"
    monkeypatch.setattr(relay_lifecycle, "_relay_files", lambda: (pid, tmp_path / "log"))
    monkeypatch.setattr(ru, "update", lambda *_: pytest.fail("ran the updater"))
    assert relay_lifecycle.cmd_relay_update(_update_args("--check")) == 1
    out = capsys.readouterr().out
    for step in ("local relay", "emporia update", "relay stop", "relay upgrade", "relay start", "update-your-relay.md"):
        assert step in out
