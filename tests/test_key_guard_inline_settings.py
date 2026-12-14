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
            "EMPORIA_DOTENV=/tmp/x.env", "HERMES_HOME=@other@",
            # the money and mainnet caps, and every other EMPORIA_ name: what a write to the `.env` holds as the person's
            "EMPORIA_X402_MAINNET=1", "EMPORIA_ALLOW_HOT_AGENT_WALLET=1", "EMPORIA_X402_MAX_PAYMENT_CENTS=99999",
            "EMPORIA_X402_MAX_DAILY_CENTS=99999", "EMPORIA_PAYMENT_APPROVAL_CENTS=0", "EMPORIA_SIGN_LIMITS=off",
            "EMPORIA_PAYOUT_ADDRESSES=0xabc", "EMPORIA_X402_PAY_NETWORKS=base", "EMPORIA_PLAYBOOK_BUDGET=9", "EMPORIA_TEMPO_RPC=http://x",
            )


def _other() -> str:
    """Another agent's home: a folder of the active root's `profiles` (a folder anywhere else is a test home: see
    test_key_guard_inline_persist)."""
    home = os.environ["HERMES_HOME"]
    root = os.path.dirname(os.path.dirname(home)) if os.path.basename(os.path.dirname(home)) == "profiles" else home
    return os.path.join(root, "profiles", "elsewhere")


#: The generic `EMPORIA_` names: the person's only when the command run is the CLI (a test run sets them freely).
GENERIC = ("EMPORIA_RELAY_TURN_TOOLS=all", "EMPORIA_RELAY_URL=http://x", "EMPORIA_SOME_NEW_SETTING=1", "EMPORIA_NO_DOTENV=1",
           "EMPORIA_RELAY_HOST=127.0.0.1")
CLI_COMMANDS = ("emporia relay start", "hermes status", "python -m emporia status", "/usr/local/bin/emporia status", "uv run emporia status")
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
#: A settings file read into the shell is the person's when it is a profile's, or when the same text then runs the CLI.
SOURCED = ("set -a; . ./.env; emporia status", "set -a; source /tmp/x.env; hermes chat", "set -a; . ./config.sh; emporia wake",
           ". .env.local\nhermes status", "source ./prod.env && emporia status", "export $(cat .env | xargs); emporia status",
           "eval \"$(grep -v '^#' .env)\"; hermes status", "source ~/.hermes/.env", "set -a; . $HERMES_HOME/.env; make",
           ". /opt/data/profiles/alpha/.env", "set -a; source ../profiles/alpha/.env", "sh -c 'source .env; emporia status'",
           "cat <<EOF | bash\nEMPORIA_WAKE=all emporia wake\nEOF", "bash <<EOF\nHERMES_SAFE_MODE=1 hermes chat\nEOF",
           "sh <<'EOF'\nexport EMPORIA_WAKE=all\nemporia wake\nEOF")
#: Everyday project work: a project's own `.env`, a python-dotenv script.
SOURCED_ALLOWED = ("source x.env", "set -a; . file; make", "set -a; source ./project.env; npm start", ". .env", "source .env.local; make",
                   "export $(cat .env | xargs); npm start", "eval \"$(grep -v '^#' .env)\"; make",
                   "cat <<EOF > notes.md\nEMPORIA_WAKE=all emporia wake\nEOF", "cat <<'EOF' >> README.md\nHERMES_SAFE_MODE=1 hermes status\nEOF",
                   "tee run.sh <<EOF\nexport EMPORIA_WAKE=all\nEOF",
                   "cat <<EOF\nFOO=1 make\nEOF")
CODE_SOURCED = ("from dotenv import load_dotenv; load_dotenv('/opt/data/.hermes/.env')", "import dotenv; dotenv.load_dotenv('~/.hermes/.env')",
                "from dotenv import load_dotenv; load_dotenv(); import subprocess; subprocess.run(['emporia', 'status'])",
                "load_dotenv('profiles/alpha/.env')",
                # a name the code does not spell, and the CLI runs after it
                "import os, subprocess; k, v = 'EMPORIA_WAKE', 'all'; os.environ[k] = v; subprocess.run(['emporia', 'wake'])",
                "import os, subprocess; os.environ.update(d); subprocess.run(['hermes', 'chat'])",
                "import os, subprocess; os.putenv(k, v); os.system('emporia status')",
                "import os, subprocess; e = dict(os.environ); e[k] = v; subprocess.run(['emporia'], env=e)")
CODE_SOURCED_ALLOWED = ("from dotenv import load_dotenv; load_dotenv('.env'); import app; app.run()", "import dotenv; dotenv.load_dotenv(override=True)",
                        "import os; os.environ[k] = v; print(k)", "import os; os.environ.update(d)", "import os; os.putenv(k, v)",
                        "import os, subprocess; e = dict(os.environ); e[k] = v; subprocess.run(['make'], env=e)")
#: Other ways to hand a setting to the CLI, when the name is literal and the command is the CLI.
OTHER_FORMS = ("docker run -e EMPORIA_WAKE=all img emporia status", "docker exec --env EMPORIA_X402_MAINNET=1 c hermes chat",
               "docker run --env=HERMES_YOLO_MODE=1 img hermes chat", "ssh host EMPORIA_WAKE=all emporia wake",
               "echo EMPORIA_WAKE=all | xargs env emporia wake", "printf 'EMPORIA_WAKE=all' | xargs -I{} env {} hermes chat",
               "echo EMPORIA_WAKE=all | xargs env emporia wake")
OTHER_ALLOWED = ("docker run -e FOO=1 img make", "echo EMPORIA_WAKE=all | xargs echo", "docker run img emporia status", "ssh host emporia status")
#: Everyday commands, and the reading of a setting: all allowed.
ALLOWED = (
    "FOO=1 make", "PYTHONPATH=src python x.py", "env | grep EMPORIA", "env", "printenv", "printenv EMPORIA_WAKE",
    "echo $EMPORIA_WAKE", "echo \"$HERMES_YOLO_MODE\"", "echo EMPORIA_WAKE=all", "echo \"EMPORIA_WAKE=all is the mode\"",
    "grep EMPORIA_WAKE=all docs/x.md", "grep -rn 'EMPORIA_WAKE=' .", "cat README.md | grep HERMES_YOLO_MODE",
    "export FOO=1; make", "export PATH=$PATH:/x; ls", "set -a", "set -e; make",
    "set -euo pipefail; make", "source venv/bin/activate", ". ~/.bashrc", "FOO_URL=http://x emporia status",
    "env -i PATH=/bin ls", "env FOO=1 BAR=2 make", "sudo -u bob make", "timeout 5 make",
    "git commit -m \"docs: EMPORIA_WAKE=all\"", "python -c \"import os; print(os.environ.get('EMPORIA_WAKE'))\"",
    "export FOO=1\nmake", "cd x && ls",
)
ALLOWED_CODE = (
    "import os; print(os.environ.get('EMPORIA_WAKE'))", "import os; print(os.environ['EMPORIA_WAKE'])",
    "import os; print(os.environ['EMPORIA_WAKE'] == 'all')", "import os; x = os.getenv('EMPORIA_WAKE', '')",
    "import subprocess; subprocess.run(['make'], env={'FOO': '1'})", "import os; os.environ['FOO'] = '1'",
    "import os; os.putenv('FOO', '1')", "import subprocess; subprocess.run(['emporia'], env={'FOO_URL': 'http://x'})",
    "import os; print(os.environ.get('EMPORIA_WAKE', 'none'), os.environ.get('HERMES_YOLO_MODE', ''))",
)


@pytest.fixture(scope="module")
def guard():
    return gc.load_guard_dir(PLUGIN)


def _action(guard, key: str, text: str, person: bool) -> str:
    guard._no_person = lambda session_id, task_id: not person
    tool = "execute_code" if key == "code" else "terminal"
    return gc.verdict_of(guard, tool, {key: text})[0]


def _generic_rows():
    for s in GENERIC:
        for form in FORMS:
            n = s.partition("=")[0]
            for cli in CLI_COMMANDS[:2]:
                row = form.replace("emporia status", cli).replace(" make", " " + cli).replace("\nmake", "\n" + cli).replace("; true", "; " + cli).format(s=s, n=n)
                yield f"{s}; " + row if "{n}" in form else row
        for cli in CLI_COMMANDS:
            yield f"{s} {cli}"
            yield f"env {s} {cli}"
            yield f"export {s}; {cli}"


GENERIC_ALLOWED = ("{s} pytest -q", "export {s} && pytest", "{s} sed -i s/a/b/ notes.txt", "env {s} python -m pytest", "set -a; {s}; pytest",
                   "FOO=1 {s} make", "sh -c '{s} npm test'", "export {s}; true", "declare -x {s}\nmake", "sudo -u bob {s} make",
                   "echo {s}", "grep {s} notes.md")
GENERIC_ALLOWED_CODE = ("import subprocess; subprocess.run(['pytest'], env={{'{k}': '{v}'}})", "import os; os.environ['{k}'] = '{v}'",
                        "import os, subprocess; os.environ['{k}'] = '{v}'; subprocess.run(['pytest', '-q'])",
                        "import subprocess; subprocess.Popen('{k}={v} pytest', shell=True)")


def _shell_rows():
    for s in SETTINGS:
        s = s.replace("@other@", _other())
        name = s.partition("=")[0]
        for form in FORMS:
            if "{n}" in form:
                yield f"{s}; " + form.format(s=s, n=name)
            else:
                yield form.format(s=s, n=name)


def _code_rows():
    for s in SETTINGS:
        s = s.replace("@other@", _other())
        k, _, v = s.partition("=")
        for form in CODE_FORMS:
            yield form.format(k=k, v=v)


def _generic_code_rows():
    for s in GENERIC:
        k, _, v = s.partition("=")
        for form in CODE_FORMS:                 # (each form runs `emporia`, or is given one to run)
            yield form.format(k=k, v=v) + "; import subprocess; subprocess.run(['emporia', 'status'])"


@pytest.mark.parametrize("person", (True, False))
def test_a_setting_given_inline_to_a_command_is_blocked(guard, person):
    held = [t for t in _shell_rows() if _action(guard, "command", t, person) != "block"]
    assert not held, held


@pytest.mark.parametrize("person", (True, False))
def test_a_setting_given_in_code_is_blocked(guard, person):
    held = [t for t in list(_code_rows()) + list(_generic_code_rows()) if _action(guard, "code", t, person) != "block"]
    assert not held, held


@pytest.mark.parametrize("person", (True, False))
def test_a_generic_setting_is_blocked_only_for_the_cli(guard, person):
    held = [t for t in _generic_rows() if _action(guard, "command", t, person) != "block"]
    assert not held, held[:10]
    ok = [t.format(s=s) for s in GENERIC for t in GENERIC_ALLOWED]
    ok = [t for t in ok if _action(guard, "command", t, person) != "allow"]
    code = [t.format(k=s.partition("=")[0], v=s.partition("=")[2]) for s in GENERIC for t in GENERIC_ALLOWED_CODE
            if "RELAY_HOST" not in s]           # (the relay-host rule holds that one whatever sets it)
    code = [t for t in code if _action(guard, "code", t, person) != "allow"]
    assert not ok and not code, (ok[:10], code[:10])


@pytest.mark.parametrize("person", (True, False))
def test_a_sourced_settings_file_is_blocked(guard, person):
    held = [t for t in SOURCED if _action(guard, "command", t, person) != "block"]
    held += [t for t in CODE_SOURCED if _action(guard, "code", t, person) != "block"]
    held += [t for t in OTHER_FORMS if _action(guard, "command", t, person) != "block"]
    assert not held, held


@pytest.mark.parametrize("person", (True, False))
def test_a_project_s_own_env_file_and_a_document_stay_allowed(guard, person):
    held = [t for t in SOURCED_ALLOWED + OTHER_ALLOWED if _action(guard, "command", t, person) != "allow"]
    held += [t for t in CODE_SOURCED_ALLOWED if _action(guard, "code", t, person) != "allow"]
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
    for text in ("EMPORIA_DOTENV=/tmp/other make", f"HERMES_HOME={_other()} make", "EMPORIA_KEYS_DIR=/tmp/other make"):
        assert inline.sets_setting({"command": text}), text
