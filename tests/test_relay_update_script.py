"""installer/relay-update.sh is a thin caller: it checks the commit's shape, fetches src/emporia/relay_update.py at that
commit and runs it with python3 (the steps live there, tested in test_relay_update.py). Run here with a fake `curl` that
serves a stub module, so no Docker and no network are involved. The script must stay POSIX sh."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "installer" / "relay-update.sh"
NEW = "b" * 40

FAKE_CURL = r"""#!/bin/sh
out=""; prev=""
for a in "$@"; do
  [ "$prev" = "-o" ] && out="$a"
  prev="$a"
  case "$a" in http*) url="$a" ;; esac
done
echo "$url" >> "$FAKE_LOG"
[ -z "${FAKE_CURL_FAIL:-}" ] || exit 22
case "$url" in */releases.json) printf '%s' "${FAKE_RELEASES:-}" > "$out"; exit 0 ;; esac
cat > "$out" <<'PY'
import sys
print("STUB", *sys.argv[1:])
sys.exit(int(__import__("os").environ.get("FAKE_RC", "0")))
PY
"""


@pytest.fixture
def env(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text(FAKE_CURL)
    (bin_ / "curl").chmod(0o755)
    log = tmp_path / "log"
    log.write_text("")
    e = dict(os.environ, PATH=f"{bin_}:/usr/bin:/bin", FAKE_LOG=str(log), TMPDIR=str(tmp_path))
    return e, log


def run(env, *args):
    e, _ = env
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, env=e, timeout=60)


def test_a_short_or_odd_sha_is_refused_before_anything_is_fetched(env):
    for bad in ("abc1234", "B" * 40, "b" * 41):
        p = run(env, bad)
        assert p.returncode == 1 and "full 40-character" in p.stderr
    assert env[1].read_text() == ""


def test_the_steps_are_fetched_at_the_commit_and_run_with_every_option_passed_on(env):
    p = run(env, "--check", "--sudo", "--dir", "/x/y", "-f", "a.yml", NEW)
    assert p.returncode == 0, p.stderr
    assert f"raw.githubusercontent.com/wujitsana/emporia/{NEW}/src/emporia/relay_update.py" in env[1].read_text()
    assert p.stdout.strip() == f"STUB --layout docker --check --sudo --dir /x/y -f a.yml {NEW}"


def test_no_commit_fetches_the_steps_at_the_newest_release_never_at_main(env):
    # 12-20 review (relay L3): the steps that stop, back up and upgrade came from main's tip, not from the release
    e, log = env
    e["FAKE_RELEASES"] = '{"latest": {"version": "9.9.9", "sha": "%s"}, "releases": []}' % NEW
    p = run(env, "--yes")
    assert p.returncode == 0, p.stderr
    fetched = log.read_text().split()
    assert fetched[0].endswith("/wujitsana/emporia/main/releases.json")
    assert fetched[1].endswith(f"/wujitsana/emporia/{NEW}/src/emporia/relay_update.py")
    assert "/main/src/" not in log.read_text()
    assert p.stdout.strip() == f"STUB --layout docker --yes {NEW}"


@pytest.mark.parametrize("releases", ["", "not json", '{"latest": {"sha": "main"}}', '{"latest": {"sha": "abc"}}',
                                      '{"releases": []}'])
def test_no_commit_and_no_release_commit_stops_before_fetching_the_steps(env, releases):
    e, log = env
    e["FAKE_RELEASES"] = releases
    p = run(env, "--yes")
    assert p.returncode == 1 and "names no release commit" in p.stderr
    assert "relay_update.py" not in log.read_text()


def test_the_exit_code_of_the_steps_is_the_scripts_exit_code(env):
    e, _ = env
    e["FAKE_RC"] = "3"
    assert run(env, NEW).returncode == 3


def test_a_failed_fetch_stops_with_a_plain_line(env):
    e, _ = env
    e["FAKE_CURL_FAIL"] = "1"
    p = run(env, NEW)
    assert p.returncode == 1 and "could not fetch" in p.stderr


def test_it_leaves_no_temporary_folder_behind(env, tmp_path):
    run(env, NEW)
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("emporia-update.")]


def test_the_script_stays_posix_sh_and_holds_no_step_list():
    text = SCRIPT.read_text()
    assert text.startswith("#!/bin/sh")
    assert "docker compose" not in text and "docker exec" not in text      # the one step order is relay_update.py
    assert "[[" not in text and "local " not in text


FAKE_UVX = '#!/bin/sh\necho "UVX $*"\nexit "${FAKE_RC:-0}"\n'


def test_a_system_service_runs_the_releases_own_updater_at_the_release_commit(env, tmp_path):
    e, log = env
    (tmp_path / "bin" / "uvx").write_text(FAKE_UVX)
    (tmp_path / "bin" / "uvx").chmod(0o755)
    e["FAKE_RELEASES"] = '{"latest": {"sha": "%s"}}' % NEW
    want = f"UVX --from git+https://github.com/wujitsana/emporia@{NEW} emporia relay update --to {NEW}"
    p = run(env, "--layout", "service", "--check", "--dir", "/x y")
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == f"{want} --layout service --check --dir /x y"
    assert "relay_update.py" not in log.read_text()                 # the package brings its own
    p = run(env, "--layout=service", NEW, "--repo", "/r")            # a commit given: it goes as --to, never as a word
    assert p.stdout.strip() == f"{want} --layout=service --repo /r"
    e["FAKE_RC"] = "3"
    assert run(env, "--layout", "service").returncode == 3
