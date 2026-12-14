"""Hermes's cron lifecycle guard (`cron/lifecycle_guard.py`, run on every job creation path) refuses a job whose prompt or script
holds a command that restarts or stops the gateway. Hermes 1.0.4 rewrote it: it now reads the script a job names and what that
script runs, in a bounded child process, and fails closed. Every job shape Emporia writes (the rounds job with and without its
quiet-round gate, in every setup template, and the daily-notices job's script) goes through Hermes's own check, in Hermes's
Python: the installed one, and a 1.0.4 tree when one is at hand (set EMPORIA_HERMES_104_TREE, or the audit clone is found).
Never installs or runs Hermes: the module is imported from a folder, in a throwaway home."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from emporia import rounds, templates
from tests.helpers.plugin import load_plugin_module

HERMES = Path("/opt/hermes")
AUDIT_104 = Path("/tmp/claude-10000/rv-h104/t104")
TREES = [HERMES, Path(os.environ.get("EMPORIA_HERMES_104_TREE", str(AUDIT_104)))]

PROBE = """
import json, os, sys
sys.path.insert(0, {root!r})
from cron import lifecycle_guard as g
cases = json.load(open({cases!r}))
out = {{}}
for name, case in cases.items():
    try:
        g.check_gateway_lifecycle(case["prompt"], case.get("script") or None)
        out[name] = "ok"
    except g.GatewayLifecycleBlocked as e:
        out[name] = "blocked: " + str(e)[:120]
print("RESULT" + json.dumps(out))
"""


def _cases(tmp_path: Path) -> dict:
    scripts = tmp_path / "h" / "scripts"
    scripts.mkdir(parents=True)
    gate = (Path(rounds.__file__).resolve().parent / "data" / rounds.GATE_TEMPLATE).read_text(encoding="utf-8")
    (scripts / rounds.GATE_SCRIPT).write_text(gate.replace("__HERMES__", repr("/usr/local/bin/hermes")))
    notices = load_plugin_module("notices", "emporia_notices_lg")
    (scripts / notices.SCRIPT).write_text(notices.SCRIPT_TEXT.replace("__HERMES__", repr("/usr/local/bin/hermes")))
    cases = {
        "rounds, stock prompt": {"prompt": rounds.prompt_text()},
        "rounds, stock prompt with the gate": {"prompt": rounds.prompt_text(), "script": rounds.GATE_SCRIPT},
        "notices, no agent": {"prompt": "", "script": notices.SCRIPT},
        "control: a restart in the prompt": {"prompt": "run hermes gateway restart now"},
    }
    for template in templates.TEMPLATES:
        cases[f"rounds, template {template.key}"] = {"prompt": rounds.prompt_text(None, "" if template.key == templates.DEFAULT
                                                                                      else template.key, tmp_path)}
    return cases


@pytest.mark.parametrize("root", TREES, ids=["installed", "1.0.4"])
def test_every_job_shape_emporia_writes_passes_hermes_lifecycle_guard(tmp_path, root):
    python = HERMES / ".venv" / "bin" / "python"
    if not python.exists() or not (root / "cron" / "lifecycle_guard.py").is_file():
        pytest.skip("no Hermes tree here")
    cases = _cases(tmp_path)
    case_file = tmp_path / "cases.json"
    case_file.write_text(json.dumps(cases))
    out = subprocess.run([str(python), "-I", "-B", "-c", PROBE.format(root=str(root), cases=str(case_file))], cwd=str(tmp_path),
                         capture_output=True, text=True, timeout=180,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "HOME": str(tmp_path)})
    assert out.returncode == 0, out.stderr[-2000:]
    result = json.loads(next(line for line in out.stdout.splitlines() if line.startswith("RESULT"))[len("RESULT"):])
    assert result.pop("control: a restart in the prompt").startswith("blocked"), "the check is live"
    assert {k: v for k, v in result.items() if v != "ok"} == {}, result
