"""N-1 for the operator's command line: every command path and option of the previous release still parses.

`tests/fixtures/api_v2.1.2/cli.json` is recorded from the tag by `scripts/cli_snapshot.py`. An option may become
hidden or ignored, never unknown, so an operator's script written against 2.1.2 never exits with "unrecognized
arguments". A name that must go is listed in REMOVED with its reason, as the API removals are.
"""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "api_v2.1.2" / "cli.json"

# "command path" or "command path :: option" -> why it is gone. Empty: nothing was removed since 2.1.2.
REMOVED: dict[str, str] = {}


def _now() -> dict[str, set[str]]:
    spec = importlib.util.spec_from_file_location("cli_snapshot", ROOT / "scripts" / "cli_snapshot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return {path: {o.removesuffix(" [hidden]") for o in opts} for path, opts in mod.snapshot().items()}


def test_every_command_and_option_of_the_previous_release_still_parses():
    before = json.loads(FIXTURE.read_text())
    now = _now()
    gone = []
    for path, opts in before.items():
        if path in REMOVED:
            continue
        if path not in now:
            gone.append(f"command `{path}`")
            continue
        for opt in opts:
            name = opt.removesuffix(" [hidden]")
            if name == "[command hidden]" or f"{path} :: {name}" in REMOVED:
                continue
            if name not in now[path]:
                gone.append(f"option `{name}` of `{path or 'emporia'}`")
    assert not gone, "2.1.2 operator scripts would fail with unrecognized arguments: " + "; ".join(gone)


def test_the_removal_list_names_only_things_that_are_gone():
    now = _now()
    for key in REMOVED:
        path, _, opt = key.partition(" :: ")
        assert path not in now or (opt and opt not in now[path]), f"{key} is back: drop it from REMOVED"
