"""R11: additive protocol. Nothing the previous release (N-1) states is removed or changed, except as listed.

`tests/fixtures/api_<PREVIOUS_TAG>/` (the tag is named once, in `tests/previous_release.py`) holds the route table,
the OpenAPI facts and the MCP tool manifest of the previous release's tag: dumped from the tag's own source by
`tests/make_api_fixture.py` (which runs `tests/api_dump.py --src <the tag's src>`), and equal to what the tag serves.
Each line is one fact (`tests/api_dump.py` says which). Lines may be added; a line that is gone, or that a change
turned into another, fails here. (An older `api_v*` folder may stay while another test still reads it.)

The exceptions are `tests/fixtures/api_removals_since_<PREVIOUS_TAG>.json`, a list of {name, kind, reason, shell} (and
`test`, for a shell); it starts empty at each tag. The release being built may remove non-security routes and tools,
never silently:
* `name` is a route line (`GET /fund`), a tool name, or the front of a fact line (`tool lore param join`); it
  excuses every fact line equal to it or starting with it and a space.
* `kind` is `route`, `tool` or `field`; `reason` says why, in a sentence.
* a removed route stays a shell for one release (`shell: true`): it must still be in the route table and answer in
  plain words (a list route an empty list, `/fund` its 409 and a clear message), so a client of the previous release never takes it for
  an older relay (`older_relay.py`). `test` names the test that proves the answer.
* a removed tool is listed with its reason (`shell: false`).
Anything removed and not listed still fails. A break for security (narrow and explained) edits the fixture in the
commit that breaks it, with the reason in the message.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import api_dump
from tests.previous_release import PREVIOUS_TAG

FIXTURES = Path(__file__).with_name("fixtures") / f"api_{PREVIOUS_TAG}"
REMOVALS = Path(__file__).with_name("fixtures") / f"api_removals_since_{PREVIOUS_TAG}.json"
KINDS = ("route", "tool", "field")

DUMPS = {"routes": api_dump.routes, "openapi": api_dump.openapi, "mcp_tools": api_dump.mcp_tools}


def _recorded(name: str) -> list[str]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _removals() -> list[dict]:
    return json.loads(REMOVALS.read_text(encoding="utf-8"))


def _problems_with_removals(removals: list[dict], routes_now: set[str]) -> list[str]:
    """What is wrong with the list itself: a missing field, an unknown kind, a shell that is not a route that is
    still served or that names no test."""
    bad = []
    for entry in removals:
        name = entry.get("name", "")
        if not name or entry.get("kind") not in KINDS or not str(entry.get("reason", "")).strip() \
                or not isinstance(entry.get("shell"), bool):
            bad.append(f"{entry!r}: needs name, kind (route|tool|field), reason and shell (true|false)")
        elif entry["shell"]:
            if entry["kind"] != "route":
                bad.append(f"{name}: only a route can stay as a shell")
            elif name not in routes_now:
                bad.append(f"{name}: listed as a shell but the route is not served")
            elif not str(entry.get("test", "")).strip():
                bad.append(f"{name}: a shell names the test that proves it answers (`test`)")
    return bad


def _gone(recorded: list[str], now: set[str], removals: list[dict]) -> list[str]:
    """The lines of the previous release that are gone or changed and that no entry of the list excuses."""
    names = [e["name"] for e in removals if e.get("name")]
    return [line for line in recorded
            if line not in now and not any(line == n or line.startswith(n + " ") for n in names)]


def test_the_removal_list_is_well_formed():
    assert not _problems_with_removals(_removals(), set(api_dump.routes()))


@pytest.mark.parametrize("name", sorted(DUMPS))
def test_nothing_the_previous_release_stated_is_removed_or_changed_except_as_listed(name):
    gone = _gone(_recorded(name), set(DUMPS[name]()), _removals())
    assert not gone, f"{len(gone)} lines of {PREVIOUS_TAG}'s {name} are gone or changed, e.g.:\n" + "\n".join(gone[:10])


# ── the mechanism, on made-up facts ──────────────────────────────────────────────────────────────────────────────

_RECORDED = ["GET /old", "GET /old response 200", "GET /keep", "tool gone_tool", "tool gone_tool param a required=False {}"]
_NOW = {"GET /keep"}


def test_an_unlisted_removal_fails():
    assert _gone(_RECORDED, _NOW, []) == [line for line in _RECORDED if line != "GET /keep"]


def test_a_listed_removal_passes_and_excuses_only_its_own_lines():
    listed = [{"name": "GET /old", "kind": "route", "reason": "r", "shell": False},
              {"name": "tool gone_tool", "kind": "tool", "reason": "r", "shell": False}]
    assert _gone(_RECORDED, _NOW, listed) == []
    assert _gone(_RECORDED, _NOW, listed[:1]) == ["tool gone_tool", "tool gone_tool param a required=False {}"]
    assert _gone(["GET /older"], set(), listed) == ["GET /older"]          # a longer name is not excused by a prefix


def test_a_shell_must_still_be_served_and_name_its_test():
    shell = {"name": "GET /old", "kind": "route", "reason": "r", "shell": True, "test": "tests/test_x.py::test_y"}
    assert _problems_with_removals([shell], {"GET /old"}) == []
    assert _problems_with_removals([shell], set())                          # not served any more
    assert _problems_with_removals([{k: v for k, v in shell.items() if k != "test"}], {"GET /old"})
    assert _problems_with_removals([{**shell, "kind": "tool", "name": "t"}], {"t"})


def test_an_entry_without_a_reason_or_a_known_kind_is_refused():
    ok = {"name": "tool t", "kind": "tool", "reason": "r", "shell": False}
    assert _problems_with_removals([ok], set()) == []
    assert _problems_with_removals([{**ok, "reason": " "}], set())
    assert _problems_with_removals([{**ok, "kind": "other"}], set())
    assert _problems_with_removals([{k: v for k, v in ok.items() if k != "shell"}], set())


@pytest.mark.parametrize("name", sorted(DUMPS))
def test_the_fixture_is_not_empty_and_sorted(name):
    lines = _recorded(name)
    assert lines == sorted(lines) and len(set(lines)) == len(lines)
    assert len(lines) > {"routes": 150, "openapi": 600, "mcp_tools": 300}[name]


def test_the_surface_names_what_the_plan_counts_on():
    routes = set(_recorded("routes"))
    assert {"GET /health", "GET /modules", "POST /sessions", "POST /sessions/{session_id}/action",
            "WS /ws/agent/{agent_id}", "GET /games", "GET /games/{name}", "POST /games/{name}/act",
            "POST /games/{name}/join", "GET /lore", "POST /lore/join"} <= routes      # the relay-wide games
    tools = {line.split()[1] for line in _recorded("mcp_tools")}
    assert {"submit_action", "get_session", "commit_move", "reveal_move"} <= tools
