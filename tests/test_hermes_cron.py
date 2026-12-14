"""`hermes_cron`: what it imports from Hermes (catalog rule 9) and how it removes a job (the public command, never
`cron.jobs`)."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from emporia import hermes_cron, rounds

#: What a plugin may import from Hermes for cron (`hermes_cli/data/plugin_api.json`): nothing else.
ALLOWED_HERMES_MODULES = {"cron.plugin_api", "cron.execution_identity"}
STDLIB_OR_OURS = {"json", "sys", "os", "re", "subprocess", "pathlib", "__future__", "typing", "emporia"}


def _imports(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
    return found


def _every_import_in(path: Path) -> set[str]:
    """The imports of the module, and of each string in it that is Python code run in Hermes's interpreter."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = _imports(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "import " in node.value:
            try:
                found |= _imports(ast.parse(node.value))
            except SyntaxError:
                continue
    return found


def test_hermes_cron_imports_nothing_off_hermes_published_list():
    # Red before: the removal child ran `from cron.jobs import remove_job`, which is not on the list.
    path = Path(hermes_cron.__file__)
    found = _every_import_in(path)
    off = {m for m in found if m.split(".")[0] not in STDLIB_OR_OURS and m not in ALLOWED_HERMES_MODULES}
    assert not off, off
    assert "cron.plugin_api" in found


def test_remove_runs_the_public_command_for_the_profile(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    calls = []
    monkeypatch.setattr(rounds, "run_hermes", lambda argv: calls.append(argv) or "")
    assert hermes_cron.remove(home, "abc123") is True
    assert calls == [["-p", "alpha", "cron", "remove", "abc123"]]
    assert hermes_cron.remove(home, "") is True and len(calls) == 1


def _failing(argv):
    raise rounds.RoundsError("hermes cron remove failed: not found")


def _jobs_file(home: Path, ids: list[str]) -> None:
    (home / "cron").mkdir(parents=True, exist_ok=True)
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [{"id": i, "name": "n"} for i in ids]}))


def test_a_refused_remove_says_whether_the_job_is_still_there(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    monkeypatch.setattr(rounds, "run_hermes", _failing)
    _jobs_file(home, ["other"])
    assert hermes_cron.remove(home, "abc123") is True            # already gone
    _jobs_file(home, ["abc123"])
    assert hermes_cron.remove(home, "abc123") is False           # Hermes would not, and it is there


def test_a_refused_remove_with_an_unreadable_job_list_raises_cron_unavailable_not_type_error(tmp_path, monkeypatch):
    # Red before (review should-fix 6): `job_id not in None` raised TypeError out of the tool and `--drop-job`.
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    monkeypatch.setattr(rounds, "run_hermes", _failing)
    with pytest.raises(hermes_cron.CronUnavailable):
        hermes_cron.remove(home, "abc123")
    (home / "cron").mkdir()
    (home / "cron" / "jobs.json").write_text("{not json")
    with pytest.raises(hermes_cron.CronUnavailable):
        hermes_cron.remove(home, "abc123")
