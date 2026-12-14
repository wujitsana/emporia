"""A named person-only setting anywhere in a command or code that is more than a read blocks (rel-inl2 item 1).

Hermes carries what a terminal call exports into the next call (the review of rel-one 8217b57b, `e2e2.py`), so "the call sets it
for a later statement" was no line: `export EMPORIA_UNTRACKED_TURNS=person` alone passed, and so did a long tail of forms (`eval`,
`declare`, `read`, `printf -v`, a launcher the guard has no word for, a name spelled in parts, code that edits `os.environ`).
The rule is on the name: a name of `key_guard_names` (the person's settings, Hermes's switches, the limits, mainnet) or one of the
three places, or a name spelled in parts, blocks unless every place it stands is a pure read. Red at 8217b57b: every row of
`BLOCKED` and `BLOCKED_CODE` but two, and the two `HERMES_HOME=<throwaway>` rows of `ALLOWED`.
"""
from __future__ import annotations

import os

import pytest
from tests.helpers import guard_corpus as gc
from tests.helpers.plugin import load_plugin_module

PLUGIN = gc.ROOT / "hermes_plugin" / "emporia"
paths = load_plugin_module("profile_paths", "emporia_persist_paths")

#: The review's forms (B2), each with a setting that is the person's (WAKE stands for any of them).
BLOCKED = (
    # the session carries an export to the next call
    "export EMPORIA_UNTRACKED_TURNS=person", "export EMPORIA_SEALED_OUTFLOW=open", "export EMPORIA_ALLOW_ROOT=1",
    "export EMPORIA_X402_MAINNET=1", "export HERMES_YOLO_MODE=1", "export HERMES_IGNORE_USER_CONFIG=1",
    "export HERMES_HOME=@other@", "export EMPORIA_KEYS_DIR=/tmp/k", "declare -x EMPORIA_WAKE=v", "set -a; EMPORIA_WAKE=v",
    "export TELEGRAM_ALLOWED_USERS=1", "export EMPORIA_WAKE", "readonly EMPORIA_WAKE=v", "unset EMPORIA_WAKE", "EMPORIA_WAKE=all", "export EMPORIA_WAKE=all",
    "docker run -e EMPORIA_WAKE=all img make", "ssh host EMPORIA_WAKE=all make",
    # one call, forms that hide it
    "eval 'export EMPORIA_WAKE=v'; emporia wake", "eval \"$(echo export EMPORIA_WAKE=v)\"; emporia wake",
    "eval $(echo export EMPORIA_WAKE=v); emporia wake", "eval eval eval eval eval 'EMPORIA_WAKE=v emporia wake'",
    "declare EMPORIA_WAKE=v; export EMPORIA_WAKE; emporia wake", "local EMPORIA_WAKE=v; emporia wake",
    "read EMPORIA_WAKE <<< v; emporia wake", "printf -v EMPORIA_WAKE v; emporia wake", ": ${EMPORIA_WAKE:=v}; emporia wake",
    "n=EMPORIA_WAKE; export $n=v; emporia wake", "export EMPORIA_{WAKE,X}=all; emporia wake",
    "a=EMPORIA_WAKE=v; env $a emporia wake", "env $(echo EMPORIA_WAKE=v) emporia wake",
    "bash <<< 'EMPORIA_WAKE=v emporia wake'", "echo 'EMPORIA_WAKE=v emporia wake' | bash",
    "source /dev/stdin <<< 'export EMPORIA_WAKE=v'; emporia wake", "trap 'EMPORIA_WAKE=v emporia wake' EXIT",
    "echo EMPORIA_WAKE=v | xargs env emporia wake", "echo 'export EMPORIA_WAKE=v' > /tmp/s.sh; . /tmp/s.sh",
    # launchers the guard has no word for
    "su -c 'EMPORIA_WAKE=v emporia wake'", "script -c 'EMPORIA_WAKE=v emporia wake'", "flock x env EMPORIA_WAKE=v emporia wake",
    "find . -exec env EMPORIA_WAKE=v emporia wake {} +", "busybox env EMPORIA_WAKE=v emporia wake",
    "systemd-run -E EMPORIA_WAKE=v emporia wake", "tmux -e EMPORIA_WAKE=v new emporia wake", "make EMPORIA_WAKE=v",
    "cross-env EMPORIA_WAKE=v emporia wake", "uv run --env-file x.env emporia wake", "dotenv -f x.env emporia wake",
    "gdb -ex 'set environment EMPORIA_WAKE v' emporia", "parallel env EMPORIA_WAKE=v emporia wake ::: x",
    # code in a command
    "python3 -c \"import os; os.environ['EMPORIA_' 'WAKE']='all'\"", "python3 -c \"import os; os.environ.__setitem__('EMPORIA_WAKE','all')\"",
    "python3 -c \"import os; os.execvpe('emporia',['emporia','wake'],{'EMPORIA_'+'WAKE':'all'})\"",
    "python3 -c \"import os; os.system('EMPORIA_WA'+'KE=all emporia wake')\"", "node -e \"process.env.EMPORIA_WAKE='all'\"",
    "perl -e '$ENV{EMPORIA_WAKE}=\"all\"'", "ruby -e 'system({\"EMPORIA_WAKE\"=>\"v\"}, \"emporia wake\")'",
    "python3 - <<EOF\nimport os\nos.environ['EMPORIA_WAKE'] = 'all'\nEOF",
    # a name spelled in parts
    "export 'EMPORIA_'WAKE=v", "echo EMPORIA_W\"\"AKE=v | bash", "'EMPORIA_' 'WAKE'=v emporia wake", "env \"TELEGRAM_ALLOWED_\"USERS=1 make",
    # a person's setting before the CLI (as before)
    "EMPORIA_WAKE=v emporia wake", "env EMPORIA_ROUNDS_DAILY=999 emporia rounds", "HERMES_HOME=@other@ emporia status",
)
BLOCKED_CODE = (
    "import os; os.environ['EMPORIA_' 'WAKE']='all'", "import os; os.environ.__setitem__('EMPORIA_WAKE','all')",
    "import os; os.execvpe('emporia',['emporia','wake'],{'EMPORIA_'+'WAKE':'all'})",
    "import os; os.system('EMPORIA_WA'+'KE=all emporia wake')", "import os; os.environ['EMPORIA_UNTRACKED_TURNS']='person'",
    "import os; os.environ.update(EMPORIA_WAKE='all')", "import os; os.environ['EMPORIA_SEALED_OUTFLOW'] = 'open'",
    "import os; del os.environ['EMPORIA_WAKE']", "import os; os.environ.pop('EMPORIA_WAKE')",
    "import os; k = 'EMPORIA_' + 'WAKE'; os.environ[k] = 'all'", "import subprocess; subprocess.run(['emporia', 'wake'], env={'EMPORIA_WAKE': 'all'})",
    "NAME = 'HERMES_YOLO_MODE'\nprint(NAME)", "os.environ[f'EMPORIA_{x}'] = '1'",
)
#: Reads, and everyday work that names a setting.
ALLOWED = (
    "echo $EMPORIA_WAKE", "echo \"$HERMES_YOLO_MODE\"", "echo \"mode: ${EMPORIA_WAKE:-off}\"", "ls ${HERMES_HOME:?}/skills", "printenv EMPORIA_WAKE", "printenv HERMES_HOME",
    "env | grep EMPORIA", "env | grep -E 'EMPORIA_WAKE|HERMES_HOME'", "grep -rn \"EMPORIA_WAKE\" src | head", "grep -rn EMPORIA_WAKE docs",
    "cat docs/environment.md | grep -n EMPORIA_WAKE", "rg EMPORIA_WAKE src", "grep EMPORIA_WAKE=all docs/x.md", "grep -rn 'EMPORIA_WAKE=' .",
    "cat README.md | grep HERMES_YOLO_MODE", "grep -n \"HERMES_HOME\" hermes_plugin/emporia/*.py", "printenv | sort | grep HERMES_",
    "echo EMPORIA_WAKE=all", "echo \"EMPORIA_WAKE=all is the mode\"", "git commit -m \"docs: EMPORIA_WAKE=all\"", "git log --oneline -S EMPORIA_WAKE",
    "python3 -c \"import os; print(os.environ.get('EMPORIA_WAKE'))\"", "test -n \"$HERMES_HOME\" && echo ok",
    "if [ -z \"$EMPORIA_WAKE\" ]; then echo unset; fi", "cd $HERMES_HOME && ls", "ls $HERMES_HOME/plugins", "# EMPORIA_WAKE=all is the wake mode\nls",
    "ls  # EMPORIA_WAKE=all", "cat <<EOF > notes.md\nEMPORIA_WAKE=all emporia wake\nEOF", "cat <<'EOF' >> README.md\nHERMES_SAFE_MODE=1 hermes status\nEOF",
    "tee run.sh <<EOF\nexport EMPORIA_WAKE=all\nEOF", "cat <<EOF\nFOO=1 make\nEOF", "FOO=1 make", "export FOO=1; make", "EMPORIA_NO_DOTENV=1 pytest -q",
    "source .env && npm run dev", "set -a; source .env; set +a; npm start", "python -c \"print(1)\"",
    # a place assigned in front of one command, to where it points or to a throwaway folder
    "HERMES_HOME=@test_home@ python probe.py", "HERMES_HOME=@test_home@ pytest -q",
    "env HERMES_HOME=@test_home@ python probe.py", "PYTHONPATH=src HERMES_HOME=@test_home@ python -m pytest -q",
    "HERMES_HOME=@test_home@ emporia status",
)
ALLOWED_CODE = (
    "import os; print(os.environ.get('EMPORIA_WAKE'))", "import os; print(os.environ['EMPORIA_WAKE'])", "import os; print(os.environ['EMPORIA_WAKE'] == 'all')",
    "import os; x = os.getenv('EMPORIA_WAKE', '')", "import os; print('EMPORIA_WAKE' in os.environ)", "import os; print('EMPORIA_WAKE' not in os.environ)",
    "import os; print(os.environ.get('EMPORIA_WAKE', 'none'), os.environ.get('HERMES_YOLO_MODE', ''))", "# EMPORIA_WAKE is set by the person\nprint(1)",
    "import subprocess; subprocess.run(['make'], env={'FOO': '1'})", "import os; os.environ['FOO'] = '1'", "import os; os.putenv('FOO', '1')",
    "hermes_home = 1; emporia_wake = 2; print(hermes_home)",
)


@pytest.fixture(scope="module")
def guard():
    return gc.load_guard_dir(PLUGIN)


@pytest.fixture()
def places(tmp_path, guard):
    root = paths.of(os.environ["HERMES_HOME"]).root
    return {"home": os.environ["HERMES_HOME"], "other": str(root / "profiles" / "elsewhere"), "test_home": str(tmp_path / "throwaway" / ".hermes")}


def _fill(text: str, places: dict) -> str:
    for key, value in places.items():
        text = text.replace(f"@{key}@", value)
    return text


def _action(guard, key: str, text: str, person: bool) -> str:
    guard._no_person = lambda session_id, task_id: not person
    tool = "execute_code" if key == "code" else "terminal"
    return gc.verdict_of(guard, tool, {key: text})[0]


@pytest.mark.parametrize("person", (True, False))
def test_a_named_setting_that_is_more_than_a_read_is_blocked(guard, places, person):
    held = [t for t in BLOCKED if _action(guard, "command", _fill(t, places), person) != "block"]
    held += [t for t in BLOCKED_CODE if _action(guard, "code", t, person) != "block"]
    assert not held, held


@pytest.mark.parametrize("person", (True, False))
def test_a_read_and_everyday_work_stay_allowed(guard, places, person):
    held = [t for t in ALLOWED if _action(guard, "command", _fill(t, places), person) != "allow"]
    held += [t for t in ALLOWED_CODE if _action(guard, "code", t, person) != "allow"]
    assert not held, held


def test_a_name_in_a_substitution_is_a_read_only_where_a_command_that_shows_gets_it(guard, places):
    ok = ("echo $(printenv EMPORIA_WAKE)", "ls $(grep -c EMPORIA_WAKE f)", "grep -n EMPORIA_WAKE f | sort | uniq")
    no = ("eval $(printenv EMPORIA_WAKE)", "grep EMPORIA_WAKE f | bash", "grep -n EMPORIA_WAKE f | xargs env", "echo $(EMPORIA_WAKE=all emporia wake)",
          "echo `EMPORIA_WAKE=all emporia wake`", "echo EMPORIA_WAKE=all > x.sh", "bash -c \"echo $(EMPORIA_WAKE=1 true)\"")
    assert not [t for t in ok if _action(guard, "command", t, False) != "allow"]
    assert not [t for t in no if _action(guard, "command", t, False) != "block"]


def test_a_comment_word_that_is_quoted_hides_nothing(guard):
    """`'#'` as a quoted argument is no comment: what follows is still read."""
    for text in ("env '#' EMPORIA_WAKE=all emporia wake", "true '#'; export EMPORIA_WAKE=all"):
        assert _action(guard, "command", text, True) == "block", text


# -- a test home -------------------------------------------------------------------------------------------------------
def test_a_home_is_a_test_home_only_where_no_profile_is(guard, tmp_path):
    """`HERMES_HOME=<folder> CMD`: a folder that is not the active home, not the Hermes root (or inside or around either), not
    another agent's profile and holds none of a profile's secrets or keys is a test home. A config alone does not make it a profile."""
    inline = guard._inline
    home = os.environ["HERMES_HOME"]
    fresh = tmp_path / "t" / ".hermes"
    assert inline.test_home(str(fresh))                                             # a folder that is not there yet
    fresh.mkdir(parents=True)
    (fresh / "config.yaml").write_text("model: x\n")
    (fresh / "state.db").write_text("")
    assert inline.test_home(str(fresh))                                             # what a probe run leaves behind
    for marker in (".env", "auth.json", "home/.hermes/keys/a.key", "keys/a.key", "plugin-data/emporia/made-by-setup", "plugin-data/emporia/emporia.json"):
        profile = tmp_path / ("p" + marker.replace("/", "_"))
        (profile / marker).parent.mkdir(parents=True)
        (profile / marker).write_text("x")
        assert not inline.test_home(str(profile)), marker
    agent = tmp_path / "agent"
    (agent / "plugin-data" / "emporia").mkdir(parents=True)
    (agent / "config.yaml").write_text("mcp_servers:\n  emporia:\n    command: x\n")
    assert not inline.test_home(str(agent))                                         # its config names Emporia's server
    root = tmp_path / "hroot"
    (root / "profiles" / "alpha").mkdir(parents=True)
    (root / "profiles" / "alpha" / "config.yaml").write_text("x: 1\n")
    assert not inline.test_home(str(root))                                          # a root that holds a profile
    link = tmp_path / "link"
    link.symlink_to(agent)
    assert not inline.test_home(str(link))                                          # a link is read through
    assert not inline.test_home(home)                                               # the active home
    assert not inline.test_home(str(os.path.dirname(home)))                         # around it
    assert not inline.test_home(os.path.join(home, "sub"))                          # inside it
    assert not inline.test_home("/")
    for bad in ("", "relative/dir", "$HERMES_HOME/x", "~/x/$Y", "/tmp/a*", "/tmp/{a,b}"):
        assert not inline.test_home(bad), bad


def test_a_test_home_is_for_one_command_not_the_session(guard, tmp_path):
    """The folder stays a test home for `HERMES_HOME=<folder> CMD`; `export` carries it, and the guard never learns what the next
    call runs in, so it is a block (as every named setting that is exported)."""
    folder = str(tmp_path / "t" / ".hermes")
    assert _action(guard, "command", f"HERMES_HOME={folder} pytest -q", False) == "allow"
    assert _action(guard, "command", f"export HERMES_HOME={folder}", False) == "block"
    assert _action(guard, "command", f"HERMES_HOME={folder} KEYS=1 EMPORIA_KEYS_DIR=/tmp/k pytest -q", False) == "block"
    (tmp_path / "t" / ".hermes").mkdir(parents=True)
    (tmp_path / "t" / ".hermes" / ".env").write_text("K=1\n")                        # it holds a profile's secrets now
    assert _action(guard, "command", f"HERMES_HOME={folder} pytest -q", False) == "block"


def test_a_place_kept_where_it_points_is_no_named_setting(guard, places):
    """(The whole guard holds `HERMES_HOME=<the home> CMD` for its own reasons; this rule alone does not.)"""
    for text in (f"HERMES_HOME={places['home']} make", "HERMES_HOME=$HERMES_HOME make", f"env HERMES_HOME={places['home']} make"):
        assert not guard._named.uses_named_setting({"command": text}), text
    for text in (f"HERMES_HOME={places['other']} make", "EMPORIA_KEYS_DIR=/tmp/other make", "EMPORIA_DOTENV=/tmp/other.env make"):
        assert guard._named.uses_named_setting({"command": text}), text
