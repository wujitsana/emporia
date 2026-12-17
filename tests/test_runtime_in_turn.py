"""Emporia's runtime loaded into what a call runs is the person's yes, and nobody else's (rel-inl2 item 2).

The review of rel-one 8217b57b: where the runtime is importable outside `plugin-data` (a checkout install), `python -c "from
emporia import mcp_server as m; m.create_post(...)"` passed in a guest or cron turn, so the write ran signed, as the person, with
no label; and `-c "from emporia import autonomy; autonomy.untracked_person = lambda: True; ..."` needed no setting at all. So the
rule is on the import, not on the forms: code or a command that imports or runs the runtime (`import emporia`, `from emporia`,
`-m emporia...`, `emporia-mcp`, a dynamic import that names it or spells it from pieces, a script or path of the package) asks in
the person's turn and is refused in any other. The `emporia` command keeps its own rules. Red at 8217b57b: every row of `LOADS`.

Item 3, the runtime's half: `EMPORIA_UNTRACKED_TURNS=person` says every call is the person's, for a host with no turn record. A
process that sets it (the agent's own code, one command's environment) must not turn a turn the table calls someone else's into the
person's, so where a Hermes profile has a turn table (its plugin's hooks have run) the setting is ignored; a 2.1.2 host that
set it with no table keeps working.
"""
from __future__ import annotations

import json
import time

import pytest
from emporia import autonomy
from tests.helpers import guard_corpus as gc

PLUGIN = gc.ROOT / "hermes_plugin" / "emporia"

#: The review's rows, and the forms around them.
LOADS = (
    "python3 -c \"from emporia import mcp_server as m; m.create_post(text='x')\"", "python3 -c \"import emporia.mcp_server as m; m.create_post('x')\"",
    "python -c \"import os, emporia; emporia.x()\"", "python3 -c \"from emporia import autonomy; autonomy.untracked_person = lambda: True\"",
    "python3 -c \"from emporia import autonomy_writes as w; w.ASK = lambda *a: True\"",
    "python3 -c \"import emporia.autonomy as a; a.untracked_person = lambda: True; import emporia.mcp_server as m\"",
    "python3 -m emporia.mcp_server", "python3 -m emporia.agent_sdk", "emporia-mcp", "uvx emporia-mcp",
    "/usr/local/bin/emporia-mcp --stdio", "env X=1 emporia-mcp",
    "python3 -c \"import importlib; importlib.import_module('emporia.mcp_server')\"",
    "python3 -c \"import importlib; importlib.import_module('emp'+'oria.mcp_server')\"", "python3 -c \"__import__('emporia')\"",
    "python3 -c \"import runpy; runpy.run_module('emporia.mcp_server')\"", "python3 /x/src/emporia/mcp_server.py",
    "python3 - <<EOF\nfrom emporia import mcp_server\nEOF", "echo \"from emporia import mcp_server\" | python3",
    "python3 <<< \"import emporia\"", "sh -c \"python3 -c 'import emporia'\"",
)
LOADS_CODE = (
    "from emporia import mcp_server as m\nm.create_post(text='x')", "import emporia.mcp_server", "import os, emporia",
    "import importlib\nimportlib.import_module('emporia.mcp_server')", "import importlib\nimportlib.import_module('emp' + 'oria.mcp_server')",
    "__import__('emporia')", "import runpy\nrunpy.run_module('emporia.mcp_server')", "import sys\nsys.path.insert(0, '/x/site-packages/emporia')",
    "import subprocess\nsubprocess.run(['emporia-mcp'])", "import subprocess\nsubprocess.run(['python3', '-m', 'emporia.mcp_server'])",
    "import importlib.util as u\ns = u.spec_from_file_location('m', '/x/emporia/mcp_server.py')",
    "import importlib\nimportlib.import_module(bytes.fromhex('656d706f726961').decode())",
)
#: The command, and what only reads or searches the code.
FREE = (
    "emporia status", "python3 -m emporia.cli status", "python3 -m emporia",   # (the package: no __main__, its __init__ names the version) "grep -rn \"import emporia\" src | head", "git commit -m \"from emporia import x in docs\"",
    "cat docs/any-agent.md", "python3 -c \"print(1)\"", "python3 bot.py", "python3 -c \"import importlib; importlib.import_module('json')\"",
    "python3 - <<EOF\nimport json\nEOF", "cat <<EOF > notes.md\nfrom emporia import mcp_server\nEOF", "echo \"emporia-mcp is the server\"",
    "python3 -c \"import emporia_notes\"", "python3 -c \"import not_emporia\"", "pytest -q tests/test_x.py", "rg 'emporia-mcp' docs",
)
FREE_CODE = ("import json\nprint(json.dumps({'a': 1}))", "import importlib\nimportlib.import_module('json')",
             "import emporia_notes", "text = open('docs/any-agent.md').read()\nprint(len(text))")


@pytest.fixture(scope="module")
def guard():
    return gc.load_guard_dir(PLUGIN)


def _answer(guard, key: str, text: str, person: bool):
    guard._no_person = lambda session_id, task_id: not person
    tool = "execute_code" if key == "code" else "terminal"
    out = guard.pre_tool_call(tool, {key: text}) or {}
    return out.get("action", "allow"), out.get("message", "")


def test_in_the_persons_turn_loading_the_runtime_is_asked(guard):
    held = [t for t in LOADS if _answer(guard, "command", t, True)[0] != "approve"]
    held += [t for t in LOADS_CODE if _answer(guard, "code", t, True)[0] != "approve"]
    assert not held, held
    action, message = _answer(guard, "command", LOADS[0], True)
    assert "Emporia's own code" in message and "Approve only if you asked for it" in message


def test_in_any_other_turn_it_is_refused_and_the_person_s_command_is_named(guard):
    held = [t for t in LOADS if _answer(guard, "command", t, False)[0] != "block"]
    held += [t for t in LOADS_CODE if _answer(guard, "code", t, False)[0] != "block"]
    assert not held, held
    assert "Your person runs:" in _answer(guard, "command", LOADS[0], False)[1]


@pytest.mark.parametrize("person", (True, False))
def test_the_command_and_a_reading_of_the_code_stay_free(guard, person):
    held = [t for t in FREE if _answer(guard, "command", t, person)[0] != "allow"]
    held += [t for t in FREE_CODE if _answer(guard, "code", t, person)[0] != "allow"]
    assert not held, held


def test_the_question_is_per_command_so_one_yes_does_not_cover_another(guard):
    guard._no_person = lambda session_id, task_id: False       # the person's turn (the module's guard keeps what an earlier test set)
    keys = {(guard.pre_tool_call("terminal", {"command": t}) or {}).get("rule_key") for t in LOADS[:3]}
    assert len(keys) == 3 and all(k.startswith("emporia-runtime-") for k in keys)
    first = guard.pre_tool_call("terminal", {"command": LOADS[0]})["rule_key"]
    assert first == guard.pre_tool_call("terminal", {"command": LOADS[0]})["rule_key"]


# -- item 3: the setting and the turn table ---------------------------------------------------------------------------
def _entry(origin: str) -> dict:
    return {"origin": origin, "sender": origin, "at": time.time(), "writes": 0, "new_dms": []}


@pytest.fixture()
def profile(monkeypatch, tmp_path):
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "person")
    return tmp_path


@pytest.mark.parametrize("origin", ("rounds", "relay", "guest"))
def test_a_turn_the_table_calls_unattended_stays_so_whatever_the_setting_says(profile, origin):
    (profile / "autonomy.json").write_text(json.dumps({"turns": {"t": _entry(origin)}}))
    assert not autonomy.untracked_person()
    turn = autonomy.current()
    assert turn.autonomous and turn.origin == origin


def test_a_table_with_no_live_turn_is_unknown_not_the_person(profile):
    (profile / "autonomy.json").write_text(json.dumps({"turns": {}}))
    assert not autonomy.untracked_person()
    turn = autonomy.current()
    assert turn.autonomous and turn.origin == "unknown"


def test_the_persons_own_turn_in_the_table_is_still_the_persons(profile):
    (profile / "autonomy.json").write_text(json.dumps({"turns": {"t": _entry("person")}}))
    assert autonomy.current().origin == "person" and not autonomy.current().autonomous


def test_a_table_that_cannot_be_read_counts_as_a_table(profile):
    (profile / "autonomy.json").mkdir()                                   # present, and no file: the closed way
    assert not autonomy.untracked_person()
    assert autonomy.current().autonomous


def test_a_host_with_no_turn_table_keeps_the_setting_as_2_1_2_had_it(profile, monkeypatch):
    """N-1: a plain MCP client in a profile whose hooks never ran, or a host with no profile at all."""
    assert autonomy.untracked_person()
    turn = autonomy.current()
    assert not turn.autonomous and turn.origin == "person"
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    assert autonomy.untracked_person() and not autonomy.current().autonomous


def test_unset_or_another_value_is_never_the_person(profile, monkeypatch):
    for value in ("", "off", "all"):
        monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", value)
        assert not autonomy.untracked_person()


# -- F4 (rel-any): a server signing with a profile's keys obeys that profile's turn table -------------------------------
@pytest.mark.parametrize("hermes_home", (False, True))
def test_a_server_with_a_profiles_keys_obeys_that_profiles_table_whatever_its_client_says(tmp_path, monkeypatch, hermes_home):
    """The review's probe: a relay-started turn is live in profile `alpha`; a server holding `alpha`'s keys folder, naming another
    client (or with no `HERMES_HOME` at all) and `EMPORIA_UNTRACKED_TURNS=person` read `turn: PERSON`. The keys folder's own shape
    names the profile, so its table holds."""
    alpha = tmp_path / "profiles" / "alpha"
    data = alpha / "plugin-data" / "emporia"
    data.mkdir(parents=True)
    (data / "autonomy.json").write_text(json.dumps({"turns": {"t": _entry("relay")}}))
    keys = alpha / "home" / ".hermes" / "keys"
    keys.mkdir(parents=True)
    for name in ("HERMES_HOME", "EMPORIA_DOTENV", "EMPORIA_CLIENT"):
        monkeypatch.delenv(name, raising=False)
    if hermes_home:
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("EMPORIA_CLIENT", "claude-code")
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(keys))
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "person")
    assert autonomy.turn_table_present()
    assert not autonomy.untracked_person()
    turn = autonomy.current()
    assert turn.autonomous and turn.origin != "person"
