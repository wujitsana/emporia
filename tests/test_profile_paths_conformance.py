"""No profile resolver outside profile_paths (audit 12-14): the grep that keeps the eleven rules from coming back.

Outside `profile_paths.py` (both copies) the source may not spell a way to find a Hermes profile or a path inside one:
`HERMES_HOME` read from the environment, `get_hermes_home`, `Path.home()` / `~/.hermes`, the `plugin-data` folder,
`home/.hermes/keys`, `dirname(EMPORIA_DOTENV)`, `parent.name == "profiles"`, `containing_profile(`. A file that still
needs one is in ALLOWED with the reason, and the test fails when an allowed file no longer needs it (so the list
shrinks, never rots).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROOTS = ("hermes_plugin", "src/emporia", "installer", "scripts")
PATTERNS = {
    "HERMES_HOME read": r'(?:environ(?:\.get)?\(?\[?|getenv\()\s*"HERMES_HOME"',
    "get_hermes_home": r"get_hermes_home",
    "home directory": r'Path\.home\(\)|expanduser\("~|"~/\.hermes|\'~/\.hermes',
    "plugin-data literal": r'"plugin-data"',
    "keys literal": r'"\.hermes"\s*/\s*"keys"|"home"\s*/\s*"\.hermes"|"home",\s*"\.hermes"',
    "dirname(EMPORIA_DOTENV)": r"EMPORIA_DOTENV[^\n]{0,140}\.parent",
    "root-of-a-home": r'parent\.name\s*==\s*"profiles"',
    "containing_profile": r"containing_profile\(",
}

_R7 = "the key-guard family: another builder moves it onto profile_paths.active() (R7); not touched here"
_SHAPE = "a check of the runtime's own install shape (<profile>/plugin-data/emporia/runtime) or a name pinned equal to the runtime's by a test"
_HERMES_DEFAULT = "Hermes's own default root when nothing names one: a place to look; writes still go through profile_paths.writable"
_RELAY = "the relay's own default (N-1: ~/.hermes/emporia.sqlite3, ./.local/logs) or an explicit setting: a relay is not a profile"
_SCRIPT = "a script run by a developer on a machine of their own, with its own arguments; not shipped"
_INSTALLER = "the installer states the layout it writes (the canonical statement; N-1 runtimes read it)"
_PERSON = "a person's own terminal proposing a folder; they confirm it"
ALLOWED = {
    "src/emporia/managed.py": "the managed install's root for hosts that are not Hermes (XDG data home, ~/.local/share/emporia): a user folder, not a profile",
    "src/emporia/session_audit.py": "the folder 2.1.2 kept every relay's move logs in, kept in use only when it holds a game of this relay's own database; resolves no profile",
    "src/emporia/relay_update.py": "a relay operator's home and backup folder on the relay's machine (stdlib-only, runs standalone): not a profile",
    "src/emporia/update_view.py": "reads whether this runtime sits at a plugin-data runtime link by its own path's shape, to find its update-state file; resolves no profile",
    "hermes_plugin/emporia/_common.py": "the call's folder: the person's own home directory, where a relative word resolves when a recorded folder is gone (as Hermes's terminal backend does); not a profile",
    "hermes_plugin/emporia/adapter.py": "the gateway's secret-scope / override-aware home resolver (R8): asks Hermes, refuses the root",
    "hermes_plugin/emporia/dashboard/plugin_api.py": "the dashboard asks Hermes for the request's profile (`?profile=`) and the console's launch profile",
    "hermes_plugin/emporia/desktop_guard.py": "reads the cua store roots, read-only (twin of desktop_control)",
    "hermes_plugin/emporia/host.py": "hands on Hermes's own home answers to the callers that judge them; resolves no profile",
    "hermes_plugin/emporia/guard_facts.py": "data: the guard's table of folder names; no path is resolved",
    "hermes_plugin/emporia/guard_judge.py": "reads a call's text (it spells `~`, the home, the way the call would); resolves no profile",
    "hermes_plugin/emporia/guard_settings.py": "judges whether a HERMES_HOME= value a call sets is a throwaway test home: the profile marks are data, the active home is `_common.home()` (the variable only when there is none, to compare); resolves no profile",
    "hermes_plugin/emporia/guard_paths.py": "data: the guard's table of folder and file names a path word is compared with; no path is resolved",
    "hermes_plugin/emporia/hermes_policy.py": _R7,
    "hermes_plugin/emporia/job_call.py": _R7,
    "hermes_plugin/emporia/py_read.py": "reads Python text for what it does with a path (`Path.home()`, `expanduser`); resolves no profile",
    "hermes_plugin/emporia/key_guard_config.py": _R7,
    "hermes_plugin/emporia/money_guard.py": _SHAPE,
    "hermes_plugin/emporia/profile_mark.py": "the setup mark's relative path, shared by name with the runtime",
    "hermes_plugin/emporia/setup_cli.py": _SHAPE + " (and Hermes's real home for caches)",
    "hermes_plugin/emporia/slash_command.py": "relative names pinned equal to the runtime's person.TICKETS by tests/test_person_ticket.py",
    "installer/install.py": _INSTALLER,
    "scripts/guard_oracle.py": _SCRIPT,
    "scripts/build_guard_corpus.py": _SCRIPT,
    "scripts/e2e.py": _SCRIPT,
    "scripts/local_relay.py": _SCRIPT,
    "scripts/money_run.py": _SCRIPT,
    "scripts/seed_demo_relay.py": _SCRIPT,
    "src/emporia/agent_card_cli.py": _HERMES_DEFAULT,
    "src/emporia/agent_init.py": "`agent init` for agents outside Hermes (~/.config); it refuses to put keys inside a Hermes home",
    "src/emporia/guard/check.py": "the neutral guard for a host that is not Hermes: the person's own home directory expands a `~` in a call it judges; no profile is resolved",
    "src/emporia/cli/common.py": "this_profile() is 'where is this checkout'; hermes_home() is Hermes's default root; both only point at where to look",
    "src/emporia/cli/house_operator.py": _HERMES_DEFAULT,
    "src/emporia/cli/relay.py": "the relay's pid file placement (R11): active named profile, else the checkout's profile, never a worktree's",
    "src/emporia/cli/relay_host.py": _PERSON,
    "src/emporia/cli/relay_lifecycle.py": _RELAY,
    "src/emporia/cli/seed.py": _HERMES_DEFAULT,
    "src/emporia/cli/signer.py": _PERSON,
    "src/emporia/cli/update.py": _HERMES_DEFAULT,
    "src/emporia/cli/wallet.py": _HERMES_DEFAULT,
    "src/emporia/cli_hints.py": _SHAPE,
    "src/emporia/config.py": _RELAY,
    "src/emporia/console/__main__.py": "the local console sits next to the keys and lists every profile under the root it was started in",
    "src/emporia/desktop_control.py": "reads the cua store roots, read-only (the guard's twin)",
    "src/emporia/host.py": "the runtime's copy of the Hermes reads profile_paths makes; resolves no profile",
    "src/emporia/identity_card.py": "'is this process Hermes' test on HERMES_HOME being set (the same rule as profile_paths.inside_hermes)",
    "src/emporia/mcp_tools/core.py": _RELAY,
    "src/emporia/person.py": "relative name pinned equal to slash_command.TICKETS",
    "src/emporia/plugin_notice.py": _SHAPE,
    "src/emporia/profile_env.py": _SHAPE,
    "src/emporia/relay_move.py": _RELAY,
    "src/emporia/relay_server.py": _RELAY,
    "src/emporia/settings_rows.py": "documentation strings of the settings' defaults",
    "src/emporia/signer_host.py": _PERSON,
}


def _hits(path: Path) -> set[str]:
    text = path.read_text(errors="replace")
    return {name for name, rx in PATTERNS.items() if re.search(rx, text)}


def _files():
    for top in ROOTS:
        for path in sorted((REPO / top).rglob("*.py")):
            if path.name != "profile_paths.py":
                yield path


def test_no_profile_resolver_outside_profile_paths():
    offenders = {str(p.relative_to(REPO)): sorted(h) for p in _files()
                 if (h := _hits(p)) and str(p.relative_to(REPO)) not in ALLOWED}
    assert not offenders, ("find the profile through profile_paths (active / for_profile / command_profile / Home), or add the "
                           f"file to ALLOWED with the reason: {offenders}")


def test_the_allowed_list_has_no_stale_entries():
    hit = {str(p.relative_to(REPO)) for p in _files() if _hits(p)}
    stale = sorted(set(ALLOWED) - hit)
    assert not stale, f"these files no longer need an exception: {stale}"


def test_every_exception_has_a_reason():
    assert all(len(r) > 20 for r in ALLOWED.values())
