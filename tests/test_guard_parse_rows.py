"""Step 5: Emporia's CLI rows against the recorded tree (`emporia_tree.json`, `guard_emporia_rows.py`, `guard_rules.emporia_rule`), the reach
rule for unspelled words, an unknown program that spells a row, and Hermes's own CLI rows on the resolved argv (`hermes_rules`).

Whole words only: `emporia post 'rounds are on tonight'` hits nothing. An unspelled word is an ask where a row could still hit
(`emporia $A $B`, `agent access x $A`) and free where none could (`agent show $NAME`, `post "$MSG"`)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from tests.helpers.plugin import PLUGIN, load_plugin_module

ROOT = Path(__file__).resolve().parents[1]
gc = load_plugin_module("guard_calls", "emporia_guard_calls_rows_test")
gr = load_plugin_module("guard_rules", "emporia_guard_rules_rows_test")

HOMES = {"HOME": "/h", "HERMES_HOME": "/h/.hermes"}


def judge(text: str) -> list:
    reading = gc.read(text, homes=HOMES)
    found = gr.hermes_rules(reading.calls, text=text) + gr.emporia_rule(reading.calls, text) + gr.unknown_program_rule(reading.calls, text)
    return sorted({(f.level[0], f.rule_id) for f in found})


#: (text, [(level initial, rule id)]): b = block, a = ask; [] = free
CALLS = [
    ('emporia rounds on', [('b', 'emporia.person_only')]),
    ('emporia rounds status', []),
    ('emporia wallet backup', [('b', 'emporia.person_only')]),
    ('emporia wallet show', []),
    ('emporia wallet limits --max-payment-cents 5', [('a', 'emporia.sensitive')]),
    ("emporia post 'rounds are on tonight'", []),
    ('emporia feed --dir notes/games/on', []),
    ('emporia $A $B', [('a', 'cli.glob')]),
    ('emporia round? on', [('a', 'cli.glob')]),
    ('emporia lab submit --title "$TITLE"', []),
    ('emporia agent show $NAME', []),
    ('emporia wallet balance --network $NET', []),
    ('emporia post "$MSG"', []),
    ('emporia agent access x $A', [('a', 'cli.glob')]),
    ('emporia agent access x --members a', [('b', 'emporia.person_only')]),
    ('emporia agent leave relay', [('a', 'emporia.sensitive')]),
    ('emporia dms x --other-relays on', [('b', 'emporia.person_only')]),
    ('emporia dms x --other-relays off', [('a', 'emporia.sensitive')]),
    ('emporia dms x --other-relays $V', [('a', 'cli.glob')]),
    ('emporia visits x --policy ask', [('b', 'emporia.person_only')]),
    ('emporia visits x --deny a', [('a', 'emporia.sensitive')]),
    ('emporia relay games on', [('a', 'emporia.sensitive')]),
    ('emporia relay modules list', []),
    ('emporia relay modules add x', [('a', 'emporia.sensitive')]),
    ('emporia template list', []),
    ('emporia template lab_reviewer', [('b', 'emporia.person_only')]),
    ('emporia template foo', [('b', 'emporia.person_only')]),
    ('emporia template $X', [('a', 'cli.glob')]),
    ('emporia relay start', [('a', 'emporia.sensitive')]),
    ('emporia relay status', []),
    ('emporia house run x', [('a', 'emporia.relay_control')]),
    ('emporia operator x snapshot', [('a', 'emporia.relay_control')]),
    ('emporia quickstart', [('a', 'emporia.sensitive')]),
    ('emporia setup agent', [('a', 'emporia.sensitive')]),
    ('emporia setup log on', [('a', 'emporia.sensitive')]),
    ('emporia guard turn x', [('b', 'emporia.person_only')]),
    ('emporia guard check x', []),
    ('emporia wake open', [('b', 'emporia.person_only')]),
    ('emporia wake $M', [('a', 'cli.glob')]),
    ('emporia role x marketplace', [('a', 'emporia.sensitive')]),
    ('emporia newcmd wallet backup', [('b', 'emporia.person_only')]),
    ('emporia relay $X', [('a', 'cli.glob')]),
    ('emporia signer approve x', [('b', 'emporia.person_only')]),
    ('python3 -m emporia rounds on', [('b', 'emporia.person_only')]),
    ('$E rounds on', [('a', 'cli.glob')]),
    ('emporia {rounds,wake} on', [('b', 'emporia.person_only')]),
    ('emporia agent rotate-key', [('b', 'emporia.person_only')]),
    ('emporia agent recovery-key', [('b', 'emporia.person_only')]),
    ('emporia wallet --solana-address x', [('b', 'emporia.person_only')]),
    ('$E wake open', [('a', 'cli.glob')]),
    ('"$BIN" wallet mainnet', [('a', 'cli.glob')]),
    ('foo rounds on', []),
    ('hermes status', []),
    ('hermes config set security.redact_secrets false', [('b', 'setting.person')]),
    ('hermes config set display.theme x', []),
    ('hermes config set mcp_servers.emporia.command x', [('b', 'hermes.own_server')]),
    ('hermes config set mcp_servers.other.command x', [('b', 'setting.person')]),
    ('hermes config edit', [('b', 'hermes.config_editor'), ('b', 'hermes.person_command')]),
    ('hermes mcp add emporia --url https://x', [('b', 'hermes.own_server')]),
    ('hermes mcp add foo --command bash', [('b', 'setting.person')]),
    ('hermes mcp add foo --url https://x --auth oauth', []),
    ('hermes plugins disable emporia', [('b', 'hermes.person_command'), ('b', 'plugin.off')]),
    ('hermes plugins list', []),
    ('hermes --yolo status', [('a', 'hermes.ask_command'), ('b', 'hermes.yolo')]),
    ('HERMES_YOLO_MODE=1 hermes status', [('b', 'hermes.yolo')]),
    ('hermes', [('a', 'hermes.ask_command'), ('a', 'hermes.child_turn')]),
    ('hermes chat', [('a', 'hermes.ask_command'), ('a', 'hermes.child_turn')]),
    ('hermes -z hi', [('a', 'hermes.ask_command'), ('a', 'hermes.child_turn')]),
    ('hermes cron create x', []),
    ('hermes cron list', []),
    ('hermes auth list', []),
    ('hermes auth add x', [('b', 'hermes.person_command')]),
    ('hermes secrets bitwarden status', []),
    ('claude -p hi', [('a', 'host.child_turn')]),
    ('claude --dangerously-skip-permissions', [('b', 'host.person_command')]),
    ('claude mcp add x', [('b', 'host.person_command')]),
    ('claude mcp list', []),
    ('claude --version', []),
    ('$H config set security.redact_secrets false', [('a', 'cli.glob')]),
    ('sudo -u x hermes config set approvals.mode off', [('b', 'setting.person')]),
    ('hermes tools disable terminal', [('b', 'setting.person')]),
    ('hermes $A $B', [('a', 'hermes.child_turn'), ('a', 'hermes.unclassified_command')]),
    ('hermes -p other status', [('a', 'hermes.ask_command')]),
]


@pytest.mark.parametrize("text,expected", CALLS)
def test_cli_rows(text, expected):
    assert judge(text) == [tuple(e) for e in expected]


def test_the_recorded_tree_is_what_the_parser_and_the_rows_give():
    """The twin: the file the guard reads is the runtime's own parser, recorded (`scripts/record_emporia_tree.py`)."""
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "record_emporia_tree.py"), "--check"], capture_output=True, text=True,
                          env={**__import__("os").environ, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT / 'hermes_plugin'}"}, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def test_every_row_has_a_derived_how_and_a_known_one():
    data = json.loads((PLUGIN / "emporia_tree.json").read_text(encoding="utf-8"))
    table = gr._rows()
    assert table
    for command, action, rule_id, how in table:
        assert rule_id in gr.LEVEL_OF
        kinds = {part.partition("@")[0] for part in how.split("+")}
        assert kinds <= {"path", "option", "operand", "value", "self", "bag"}, (command, action, how)
    assert data["tree"]["s"]


def test_the_plugin_still_imports_nothing_from_the_runtime():
    source = "".join((PLUGIN / n).read_text(encoding="utf-8") for n in ("guard_rules.py", "guard_emporia_rows.py"))
    assert "import emporia" not in source.replace("from . import", "") and "from emporia" not in source


def test_a_newer_runtime_word_falls_back_to_the_bag():
    assert judge("emporia futurecmd wallet backup") == [("b", "emporia.person_only")]
    assert judge("emporia peek wallet backup") == []
