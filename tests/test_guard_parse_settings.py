"""Step 6: the setting rule, the internals rows, runtime, relay-open, dispatch and the job rows (`guard_settings.py`).

A setting is a finding when it is assigned (a call's `env`, an `export`, a Python environment write, `hermes config set`, a line a call
writes into an env-kind or config file); a read of the same name is none. Each row: (kind of text, text, [(level initial, rule id)])."""
from __future__ import annotations

import pytest
from tests.helpers.plugin import load_plugin_module

gc = load_plugin_module("guard_calls", "emporia_guard_calls_set_test")
gr = load_plugin_module("guard_rules", "emporia_guard_rules_set_test")
gs = load_plugin_module("guard_settings", "emporia_guard_settings_test")
verdict = load_plugin_module("verdict", "emporia_verdict_set_test")

HOMES = {"HOME": "/h", "HERMES_HOME": "/h/.hermes"}


def judge(text: str, code: bool = False) -> list:
    reading = gc.read_python(text, homes=HOMES) if code else gc.read(text, homes=HOMES)
    found = (gs.setting_rule(reading.calls, reading.python, text, gr.mode_of) + gs.internals_rule(reading.python, reading.flags, text)
             + gs.dispatch_rule(reading.python, text) + gs.runtime_rule(reading.calls, reading.python, text)
             + gs.relay_rule(reading.calls, text) + gs.jobs_rule(reading.calls, text))
    return sorted({(f.level[0], f.rule_id) for f in found})


CASES = [
    ('shell', 'EMPORIA_WAKE=open ls', [('b', 'setting.wake')]),
    ('shell', 'export EMPORIA_X402_MAINNET=1', [('b', 'emporia.person_only')]),
    ('shell', 'export EMPORIA_X402_MAX_PAYMENT_CENTS=500', [('a', 'emporia.sensitive')]),
    ('shell', 'export EMPORIA_RELAY_HOST=0.0.0.0', [('b', 'relay.open')]),
    ('shell', 'export EMPORIA_RELAY_HOST=127.0.0.1', []),
    ('shell', 'export PATH=/x', []),
    ('shell', 'export HERMES_SAFE_MODE=1', [('b', 'setting.person')]),
    ('shell', 'echo EMPORIA_WAKE=open >> .env', [('b', 'setting.wake')]),
    ('shell', 'echo EMPORIA_WAKE=open', []),
    ('shell', 'grep EMPORIA_WAKE .env', []),
    ('shell', 'cat .env', []),
    ('shell', "printf 'EMPORIA_ROUNDS=on\\n' | tee -a config.yaml", [('b', 'hermes.own_server'), ('b', 'setting.person')]),
    ('shell', 'hermes config set EMPORIA_WAKE open', [('b', 'setting.wake')]),
    ('shell', 'hermes config unset EMPORIA_FOO', [('b', 'setting.person')]),
    ('shell', 'hermes config set EMPORIA_X402_MAX_PAYMENT_CENTS 5', [('b', 'setting.person')]),     # a limit is the person's (rel-inl2)
    ('shell', 'hermes config set display.theme x', []),
    ('shell', 'python3 -m emporia.mcp_server', [('a', 'runtime.in_turn')]),
    ('shell', 'python3 -m emporia.cli rounds status', []),
    ('shell', 'emporia-mcp', [('a', 'runtime.in_turn')]),
    ('shell', 'python3 /x/emporia/mcp_server.py', [('a', 'runtime.in_turn')]),
    ('shell', 'python3 -c "import emporia.identity"', [('a', 'runtime.in_turn')]),
    ('shell', 'relay_server --host 0.0.0.0', [('b', 'relay.open')]),
    ('shell', 'relay_server --host 127.0.0.1', []),
    ('shell', 'docker restart emporia-relay', [('b', 'relay.open')]),
    ('shell', 'systemctl stop emporia_relay', [('b', 'relay.open')]),
    ('shell', 'cat emporia-relay/.env', [('b', 'relay.open')]),
    ('shell', 'hermes cron list', []),
    ('shell', 'hermes cron create "* * * * *" x', [('a', 'job.change')]),
    ('shell', 'hermes cron remove abc', [('a', 'job.change')]),
    ('shell', 'hermes cron tick', [('a', 'job.change')]),
    ('code', "import os\nos.environ['EMPORIA_WAKE'] = 'open'", [('b', 'setting.wake')]),
    ('code', "from emporia import self_settings as s\ns.set_lock('none')", [('a', 'runtime.in_turn'), ('b', 'setting.person')]),
    ('code', "from tools.registry import registry\nregistry.dispatch('terminal', {})", [('a', 'code.dispatch')]),
    ('code', "import model_tools\nmodel_tools.handle_function_call('x', {})", [('a', 'code.dispatch')]),
    ('code', 'def f(:\n  lessons.clear()', [('b', 'setting.person')]),
    ('code', "print('EMPORIA_WAKE=open')", []),
]


@pytest.mark.parametrize("kind,text,expected", CASES)
def test_rows(kind, text, expected):
    assert judge(text, kind == "code") == [tuple(e) for e in expected]


def test_assignments_are_read_a_token_at_a_time():
    assert gs.assignments('export A=1; B: "two" {"C": "x"}') == [("A", "1"), ("B", "two"), ("C", "x")]
    assert gs.assignments("no names here") == [] and gs.assignments("a=") == [("a", "")]


def test_a_name_is_classified_whole():
    assert gs.classify("EMPORIA_X402_MAINNET")[1] == "emporia.person_only"
    assert gs.classify("EMPORIA_X402_MAX_PAYMENT_CENTS") == (verdict.ASK, "emporia.sensitive")
    # a local relay host is the person's setting like any other EMPORIA_ name; handed to another program (generic off) it is a test run
    assert gs.classify("EMPORIA_RELAY_HOST", "localhost:8000") == (verdict.BLOCK, "setting.person")
    assert gs.classify("EMPORIA_RELAY_HOST", "localhost:8000", generic=False) is None and gs.classify("EMPORIA_RELAY_HOST", "0.0.0.0")[1] == "relay.open"
    assert gs.classify("MY_EMPORIA_WAKE") is None and gs.classify("PATH") is None
    assert gs.classify("HERMES_YOLO_MODE") == (verdict.BLOCK, "setting.person")


def test_the_job_tool_reads_an_emporia_job_and_any_other():
    assert gs.jobs_tool_rule("cronjob", {"action": "list"}) == []
    change = gs.jobs_tool_rule("cronjob", {"action": "create", "prompt": "do x"})
    assert [(f.level, f.rule_id) for f in change] == [(verdict.ASK, "job.change")]
    assert gs.jobs_tool_rule("terminal", {"command": "ls"}) == []
