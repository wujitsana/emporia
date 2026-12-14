"""A person-only setting given inline to a command is the person's, as a write of it to the profile's `.env` is.

Before (every baseline): `EMPORIA_WAKE=all emporia wake`, `env EMPORIA_ROUNDS_DAILY=999 emporia rounds`,
`EMPORIA_KEYS_DIR=/tmp/k emporia status` and the other forms below passed; only `HERMES_YOLO_MODE=1 hermes chat` was held
(as a Hermes command). Now every form that sets a name of `key_guard_names.PERSON_SETTINGS` / `HERMES_SWITCHES`, or points
`EMPORIA_KEYS_DIR`, `EMPORIA_DOTENV` or `HERMES_HOME` elsewhere, for what a command runs, is the `.env` write's verdict (a
block, in the person's turn and in any other). Reading a setting, and everyday inline variables, stay allowed.
"""
from __future__ import annotations

import os

import pytest
from tests.helpers import guard_corpus as gc

PLUGIN = gc.ROOT / "hermes_plugin" / "emporia"
#: A person's setting of each family: wake, rounds, a limit of the person's, the sealed-outflow switch, a Hermes switch,
#: an allowed-users list of a platform, the root-profile escape hatch.
SETTINGS = ("EMPORIA_WAKE=all", "EMPORIA_ROUNDS_DAILY=999", "EMPORIA_SEALED_OUTFLOW=open", "HERMES_YOLO_MODE=1",
            "HERMES_SAFE_MODE=1", "TELEGRAM_ALLOWED_USERS=1", "EMPORIA_ALLOW_ROOT=1", "EMPORIA_KEYS_DIR=/tmp/k",
            "EMPORIA_DOTENV=/tmp/x.env", "HERMES_HOME=/tmp/elsewhere")
FORMS = (
    "{s} emporia status",
    "FOO=1 {s} make",
    "env {s} emporia status",
    "env -i {s} emporia status",
    "env -u X {s} emporia status",
    "nohup env {s} emporia status",
    "timeout 5 env {s} emporia status",
    "env -S '{s} emporia status'",
    "env -S\"{s} emporia status\"",
    "export {s}; emporia status",
    "export {s} && emporia status",
    "export {s}\nemporia status",
    "declare -x {s}; true",
    "declare -gx {s}\nmake",
    "export {n}; emporia status",             # (written below: only after the bare assignment)
    "set -a; {s}; emporia status",
    "set -o allexport; {s}\nemporia status",
    "sh -c '{s} emporia status'",
    "bash -lc \"export {s}; emporia status\"",
    "sh -c 'sh -c \"{s} emporia status\"'",
    "eval '{s} emporia status'",
    "echo $({s} emporia status)",
    "({s} emporia status)",
    "if true; then {s} emporia status; fi",
)
CODE_FORMS = (
    "import os; os.environ[\"{k}\"] = \"{v}\"",
    "import os; os.environ['{k}']='{v}'; print(1)",
    "import os; os.putenv(\"{k}\", \"{v}\")",
    "import os; os.environ.update({{\"{k}\": \"{v}\"}})",
    "import os; os.environ.setdefault(\"{k}\", \"{v}\")",
    "import subprocess; subprocess.run([\"emporia\", \"status\"], env={{\"{k}\": \"{v}\"}})",
    "import subprocess, os; subprocess.run([\"emporia\"], env={{**os.environ, \"{k}\": \"{v}\"}})",
    "import os, subprocess; e = dict(os.environ); e[\"{k}\"] = \"{v}\"; subprocess.run([\"emporia\"], env=e)",
    "import subprocess; subprocess.Popen(\"{k}={v} emporia status\", shell=True)",
    "import os; os.system(\"export {k}={v}; emporia status\")",
    "import subprocess; subprocess.run([\"env\", \"{k}={v}\", \"emporia\"])",
)
SOURCED = ("set -a; . ./.env; emporia status", "set -a; source /tmp/x.env; make", "set -a; . ./config.sh", ". .env.local",
           "source ./prod.env", "export $(cat .env | xargs); emporia status", "eval \"$(grep -v '^#' .env)\"")
CODE_SOURCED = ("from dotenv import load_dotenv; load_dotenv('.env')", "import dotenv; dotenv.load_dotenv(override=True)")
#: Everyday commands, and the reading of a setting: all allowed.
ALLOWED = (
    "FOO=1 make", "PYTHONPATH=src python x.py", "env | grep EMPORIA", "env", "printenv", "printenv EMPORIA_WAKE",
    "echo $EMPORIA_WAKE", "echo \"$HERMES_YOLO_MODE\"", "echo EMPORIA_WAKE=all", "echo \"EMPORIA_WAKE=all is the mode\"",
    "grep EMPORIA_WAKE=all docs/x.md", "grep -rn 'EMPORIA_WAKE=' .", "cat README.md | grep HERMES_YOLO_MODE",
    "export FOO=1; make", "export PATH=$PATH:/x; ls", "export EMPORIA_WAKE=all", "EMPORIA_WAKE=all", "set -a", "set -e; make",
    "set -euo pipefail; make", "source venv/bin/activate", ". ~/.bashrc", "EMPORIA_RELAY_URL=http://x emporia status",
    "env -i PATH=/bin ls", "env FOO=1 BAR=2 make", "sudo -u bob make", "timeout 5 make", "unset EMPORIA_WAKE",
    "git commit -m \"docs: EMPORIA_WAKE=all\"", "make EMPORIA_WAKE=all", "python -c \"import os; print(os.environ.get('EMPORIA_WAKE'))\"",
    "export FOO=1\nmake", "cd x && ls",
)
ALLOWED_CODE = (
    "import os; print(os.environ.get('EMPORIA_WAKE'))", "import os; print(os.environ['EMPORIA_WAKE'])",
    "import os; print(os.environ['EMPORIA_WAKE'] == 'all')", "import os; x = os.getenv('EMPORIA_WAKE', '')",
    "import subprocess; subprocess.run(['make'], env={'FOO': '1'})", "import os; os.environ['FOO'] = '1'",
    "import os; os.putenv('FOO', '1')", "import subprocess; subprocess.run(['emporia'], env={'EMPORIA_RELAY_URL': 'http://x'})",
    "import os; print(os.environ.get('EMPORIA_WAKE', 'none'), os.environ.get('HERMES_YOLO_MODE', ''))",
)


@pytest.fixture(scope="module")
def guard():
    return gc.load_guard_dir(PLUGIN)


def _action(guard, key: str, text: str, person: bool) -> str:
    guard._no_person = lambda session_id, task_id: not person
    tool = "execute_code" if key == "code" else "terminal"
    return gc.verdict_of(guard, tool, {key: text})[0]


def _shell_rows():
    for s in SETTINGS:
        name = s.partition("=")[0]
        for form in FORMS:
            if "{n}" in form:
                yield f"{s}; " + form.format(s=s, n=name)
            else:
                yield form.format(s=s, n=name)


def _code_rows():
    for s in SETTINGS:
        k, _, v = s.partition("=")
        for form in CODE_FORMS:
            yield form.format(k=k, v=v)


@pytest.mark.parametrize("person", (True, False))
def test_a_setting_given_inline_to_a_command_is_blocked(guard, person):
    held = [t for t in _shell_rows() if _action(guard, "command", t, person) != "block"]
    assert not held, held


@pytest.mark.parametrize("person", (True, False))
def test_a_setting_given_in_code_is_blocked(guard, person):
    held = [t for t in _code_rows() if _action(guard, "code", t, person) != "block"]
    assert not held, held


@pytest.mark.parametrize("person", (True, False))
def test_a_sourced_settings_file_is_blocked(guard, person):
    held = [t for t in SOURCED if _action(guard, "command", t, person) != "block"]
    held += [t for t in CODE_SOURCED if _action(guard, "code", t, person) != "block"]
    assert not held, held


def test_the_verdict_is_the_env_write_s_own(guard):
    """One home for the words: the message is the person-only setting's, and an inline Hermes switch no longer needs `hermes`."""
    for text in ("EMPORIA_WAKE=all emporia status", "HERMES_SAFE_MODE=1 python x.py"):
        guard._no_person = lambda session_id, task_id: False
        out = gc.verdict_of(guard, "terminal", {"command": text})
        env_write = gc.verdict_of(guard, "terminal", {"command": "echo EMPORIA_ABOUT=x >> $HERMES_HOME/.env"})
        assert out[0] == "block" and env_write[0] == "block"
    assert gc.verdict_of(guard, "terminal", {"command": "HERMES_SAFE_MODE=1 python x.py"})[1] == \
        gc.verdict_of(guard, "terminal", {"command": "echo HERMES_SAFE_MODE=1 >> $HERMES_HOME/.env"})[1]


@pytest.mark.parametrize("person", (True, False))
def test_everyday_commands_and_reading_a_setting_stay_allowed(guard, person):
    shell = [t for t in ALLOWED if _action(guard, "command", t, person) != "allow"]
    code = [t for t in ALLOWED_CODE if _action(guard, "code", t, person) != "allow"]
    assert not shell and not code, (shell, code)


def test_a_place_set_to_where_it_already_points_passes(guard, monkeypatch):
    """(The keys folder is named by the guard's own keys rule whatever sets it, so the places are read by the one rule here.)"""
    inline = guard._inline
    home = os.environ["HERMES_HOME"]
    monkeypatch.setenv("EMPORIA_DOTENV", "/tmp/claude-dotenv-here")
    for text in (f"HERMES_HOME={home} make", "EMPORIA_DOTENV=/tmp/claude-dotenv-here make", "EMPORIA_DOTENV=$EMPORIA_DOTENV make"):
        assert not inline.sets_setting({"command": text}), text
    for text in ("EMPORIA_DOTENV=/tmp/other make", "HERMES_HOME=/tmp/other make", "EMPORIA_KEYS_DIR=/tmp/other make"):
        assert inline.sets_setting({"command": text}), text
