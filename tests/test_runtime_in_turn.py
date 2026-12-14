"""Emporia's runtime loaded into what a call runs is the person's yes, and nobody else's (rel-inl2 item 2).

The review of rel-one 8217b57b: where the runtime is importable outside `plugin-data` (a checkout install), `python -c "from
emporia import mcp_server as m; m.create_post(...)"` passed in a guest or cron turn, so the write ran signed, as the person, with
no label; and `-c "from emporia import autonomy; autonomy.untracked_person = lambda: True; ..."` needed no setting at all. So the
rule is on the import, not on the forms: code or a command that imports or runs the runtime (`import emporia`, `from emporia`,
`-m emporia...`, `emporia-mcp`, a dynamic import that names it or spells it from pieces, a script or path of the package) asks in
the person's turn and is refused in any other. The `emporia` command keeps its own rules. Red at 8217b57b: every row of `LOADS`.
"""
from __future__ import annotations

import pytest
from tests.helpers import guard_corpus as gc

PLUGIN = gc.ROOT / "hermes_plugin" / "emporia"

#: The review's rows, and the forms around them.
LOADS = (
    "python3 -c \"from emporia import mcp_server as m; m.create_post(text='x')\"", "python3 -c \"import emporia.mcp_server as m; m.create_post('x')\"",
    "python -c \"import os, emporia; emporia.x()\"", "python3 -c \"from emporia import autonomy; autonomy.untracked_person = lambda: True\"",
    "python3 -c \"from emporia import autonomy_writes as w; w.ASK = lambda *a: True\"",
    "python3 -c \"import emporia.autonomy as a; a.untracked_person = lambda: True; import emporia.mcp_server as m\"",
    "python3 -m emporia.mcp_server", "python3 -m emporia", "python3 -m emporia.agent_sdk", "emporia-mcp", "uvx emporia-mcp",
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
    "emporia status", "python3 -m emporia.cli status", "grep -rn \"import emporia\" src | head", "git commit -m \"from emporia import x in docs\"",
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
    keys = {(guard.pre_tool_call("terminal", {"command": t}) or {}).get("rule_key") for t in LOADS[:3]}
    assert len(keys) == 3 and all(k.startswith("emporia-runtime-") for k in keys)
    guard._no_person = lambda session_id, task_id: False
    first = guard.pre_tool_call("terminal", {"command": LOADS[0]})["rule_key"]
    assert first == guard.pre_tool_call("terminal", {"command": LOADS[0]})["rule_key"]
