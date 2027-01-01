"""Every environment name the plugin reads is listed in the manifest's `optional_env`, and nothing is listed that nothing
reads. A row with a description is a setting a person is shown; the others are there so that the plugin may read the name,
and are exactly `env_names`'s lists. The plugin's source is read (`tests/helpers/env_reads`)."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import yaml

from emporia import agent_env
from tests.helpers import env_reads

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
_spec = importlib.util.spec_from_file_location("emporia_test_env_names", PLUGIN / "env_names.py")
later = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(later)

#: Reads whose name the source does not spell, each for a reason: the reader itself; a variable a guarded command names;
#: the walk over every Emporia name a profile holds (`HANDED_ON`); and a platform's `<PLATFORM>_ALLOWED_USERS`.
UNSPELLED = {"_common.py:setting", "guard_settings.py:place_kept", "setup_cli.py:take", "turn_kinds.py:classify",
             "turn_kinds.py:describe", "turn_kinds.py:person_senders"}


def _tree(name: str) -> ast.Module:
    return ast.parse((PLUGIN / name).read_text(encoding="utf-8"))


def _assigned_set(module: str, name: str) -> set[str]:
    return next(set(ast.literal_eval(node.value.args[0])) for node in _tree(module).body
                if isinstance(node, ast.Assign) and node.targets[0].id == name)


def _rows() -> list[dict]:
    return yaml.safe_load((PLUGIN / "plugin.yaml").read_text(encoding="utf-8"))["optional_env"]


def _today() -> set[str]:
    """The settings a person is shown."""
    return {row["name"] for row in _rows() if row.get("description")}


def _reads():
    return env_reads.reads(PLUGIN, skip=("env_names.py",))


def _handed() -> set[str]:
    """What the bridge is given of what the runtime reads."""
    bridge = _assigned_set("bridge_env.py", "_NOT_THE_BRIDGES")
    return {n for n in agent_env.known() | set(agent_env.GATEWAY_ONLY)
            if n.startswith("EMPORIA_") and not agent_env.is_retired(n) and n not in bridge}


#: The vault tokens `plugin.yaml` names for a linked key's CLI: handed on with the key, read by no name of the plugin's.
def _vault() -> set[str]:
    return set(agent_env.VAULT_NAMES) & _today()


def test_every_read_name_is_listed():
    assert sorted(set(_reads()[0]) - _today() - set(later.READ) - set(later.PROCESS)) == []


def test_every_listed_name_is_read_or_handed_on():
    read = set(_reads()[0])
    assert sorted({*later.READ, *later.PROCESS} - read) == [], "listed in env_names and read nowhere"
    assert sorted(_today() - read - _handed() - _vault()) == [], "in plugin.yaml, read nowhere and handed on to nothing"


def test_handed_on_is_what_the_runtime_reads_and_no_other_list_has():
    assert set(later.HANDED_ON) == _handed() - _today() - set(later.READ)


def test_each_name_is_listed_once_and_no_process_name_is_emporias():
    lists = [*_today(), *later.READ, *later.HANDED_ON, *later.VAULT, *later.PROCESS]
    assert len(lists) == len(set(lists))
    assert not [n for n in later.PROCESS if n.startswith("EMPORIA_")]
    listed_only = [row for row in _rows() if not row.get("description")]
    assert [row["name"] for row in listed_only] == [*later.READ, *later.HANDED_ON, *later.VAULT]
    assert all(row == {"name": row["name"], "password": False} for row in listed_only)
    assert len({row["name"] for row in _rows()}) == len(_rows())


def test_no_new_read_hides_its_name():
    assert _reads()[1] == UNSPELLED
