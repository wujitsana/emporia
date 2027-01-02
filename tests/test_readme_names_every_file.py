"""Catalog rule 13: the plugin README names every file the plugin or its runtime writes.

The README's list is generated. Every file has a row in `FILES` (`hermes_plugin/emporia/guard_facts.py`: its name,
its folder, what it holds), `scripts/build_readme_files.py` writes the rows between two markers in the README, and
this file holds the two ends together:

* the committed block is exactly what the script writes from the rows;
* every file name the code spells has a row, or stands in `NOT_PLUGIN_FILES` with the reason it is not one of the
  plugin's files.

How names are found: every string literal in `src/emporia` and `hermes_plugin/emporia` that is a bare file name ending
`.json`, `.jsonl`, `.pid`, `.txt`, `.log`, `.lock`, `.sock` or `.db` (no slash). Writers in this code base keep their
file names as such constants (`FILE = "clock_losses.json"`, `PID_NAME = "console.pid"`, `folder / "visits.json"`), so
a new state file shows up here even when the writer is far from the folder it names.
"""
from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "hermes_plugin" / "emporia" / "README.md"
NAME = re.compile(r"^\.?[A-Za-z0-9_][A-Za-z0-9_.-]*\.(json|jsonl|pid|txt|log|lock|sock|db)$")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = _load("emporia_build_readme_files", ROOT / "scripts" / "build_readme_files.py")
facts = build.facts()

# Not a file the agent's plugin or runtime writes into the agent's profile.
NOT_PLUGIN_FILES = {
    "gateway_state.json": "Hermes's own record of its gateway: read by the doctor, never written",
    # the plugin's own shipped dashboard manifest (code, read-only: `/emporia web` reads the tab's path from it)
    "manifest.json": "plugin code (dashboard/manifest.json)",
    # `emporia relay start` from an installed package, which has no Hermes; from a checkout it is the checkout's .relay.log
    "emporia-relay.log": "installed package without Hermes",
    # the signer's own host (`emporia signer ...`): a separate machine or OS user, not the agent's profile
    "audit-refused.jsonl": "signer host", "audit.jsonl": "signer host", "backends.json": "signer host",
    "intents.json": "signer host", "last_encryption_binding.json": "signer host",
    "last_relay_list.json": "signer host", "policy.json": "signer host", "routes.json": "signer host",
    "sign_history.json": "signer host", "signer.pid": "signer host",
    # a relay or house operator's own host
    "house.json": "house operator (its state since rel-profile R10: the data folder; 2.1.2 kept emporia_house.json at the top)",
    "emporia_house.json": "house operator", "emporia_house.pid": "house operator", "emporia_house.log": "house operator",
    "beacon_resettle.jsonl": "a relay operator tool",
    ".relay.log": "relay host: `emporia relay start` writes the relay's output beside the relay's own data",
    "relay.log": "the quickstart's throwaway relay, in a temporary folder it removes",
    "signer.log": "signer host", "fee_addresses.json": "signer host",
    # read only, or a name inside a pattern, or a shipped resource
    ".install-metadata.json": "Hermes's own file, read by doctor",
    "docList.json": "console front end data, read",
    "agent.json": "the profile's agent record, made by the setup flow the README describes",
    "prompt.txt": "a name inside a key-guard pattern, not written",
    "rounds_gate.py.txt": "a template resource shipped in the package, read",
    "facts.json": "a package data resource, read",
    "lore_decks.json": "a package data resource, read", "card_looks.json": "a package data resource, read (the dashboard's looks)",
    "emporia_source.json": "a file the plugin ships (where its runtime comes from), read",
    "hermes_tree.json": "a file the plugin ships (Hermes's command tree as recorded, for the key guard), read",
    "emporia_tree.json": "a file the plugin ships (Emporia's command tree as recorded, for the key guard), read",
    "package.json": "a project's own file, named by the key guard as a config file it reads writes to; never written by Emporia",
    "cmakelists.txt": "a project's own build file, named by the key guard as a startup-like file; never written by Emporia",
    "runtime-requirements.txt": "a file the plugin ships (the runtime's pinned requirements), read",
    "state.db": "Hermes's own session database, read for the person's local analytics",
    "uv.lock": "the checkout's lock file, read by `emporia update`",
    ".claude.json": "the coding host's own settings file (Claude Code), named by the neutral guard as a place the person alone changes; never written by Emporia",
    ".mcp.json": "a project's own MCP list of the coding host, named by the neutral guard as a place it asks about; never written by Emporia",
    "direct_url.json": "pip's own file in a virtualenv's dist-info, read to tell a checkout install from a release one",
    "auth.json": "Hermes's own file: a name inside a key-guard pattern, never opened",
    "gateway-connections.json": "Hermes's own file (1.0.6, saved machines): a protected place the key guard names, never opened",
    "tokens.json": "the tail of Hermes's gateway-connection-tokens.json (1.0.6), spelled from parts in a key-guard name; never opened",
}



def written_names() -> dict[str, str]:
    found: dict[str, str] = {}
    for base in ("src/emporia", "hermes_plugin/emporia"):
        for path in sorted((ROOT / base).rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME.match(node.value):
                    found.setdefault(node.value, str(path.relative_to(ROOT)))
    return found


def row_names() -> set[str]:
    """What a row answers for: its name, and the file part of a name that carries its folder (`read-marks/<hash>.json`)."""
    names = {row["name"] for row in facts.FILES}
    return names | {name.rsplit("/", 1)[-1] for name in names}


def test_the_readme_block_is_what_the_rows_generate():
    text = README.read_text(encoding="utf-8")
    assert text.count(build.BEGIN) == 1 and text.count(build.END) == 1, "the two markers, once each"
    assert build.block(text) == build.render(facts), (
        "guard_facts.FILES changed: run `.venv/bin/python scripts/build_readme_files.py --write`")


def test_every_disclosed_row_is_in_the_block_and_no_other():
    listed = build.block(README.read_text(encoding="utf-8"))
    for row in facts.FILES:
        line = f"  - `{row['name']}`: {row['holds']}"
        assert (line in listed) is bool(row["disclose"]), row["name"]
        assert row["holds"].strip() and not row["holds"].endswith("."), row["name"]
    folders = {f["folder"] for f in facts.FOLDERS}
    assert {row["folder"] for row in facts.FILES} <= folders


def test_every_file_name_the_code_spells_has_a_row():
    rows = row_names()
    missing = {n: where for n, where in written_names().items() if n not in rows and n not in NOT_PLUGIN_FILES}
    assert not missing, ("a file the code names has no row in guard_facts.FILES (catalog rule 13): add the row with "
                         f"what the file holds, or the name and its reason to NOT_PLUGIN_FILES: {missing}")


def test_a_name_is_a_row_or_not_the_plugins_never_both():
    both = sorted(set(NOT_PLUGIN_FILES) & row_names())
    assert not both, both
    assert all(reason.strip() for reason in NOT_PLUGIN_FILES.values())


def test_the_seven_files_of_the_review_are_named():
    names = written_names()
    readme = README.read_text(encoding="utf-8")
    for n in ("script-records.json", "clock_losses.json", "quiet_threads.json", "console.pid",
              "autonomy-untracked.json", "lessons.json", "last_look.json"):
        assert n in names and n in readme, n
    assert "`try_line.json`" in (ROOT / "docs" / "catalog-compliance.md").read_text(encoding="utf-8")


def test_the_files_once_written_and_not_named_are_named():
    """The 23 names an allowlist here once excused (2.1.3 audit N-4): each has a row now, and so a line in the README."""
    listed = build.block(README.read_text(encoding="utf-8"))
    for n in (".emporia-copies.json", ".inflight.json", ".sealed_sessions.json", ".spend.json", ".x402.blessings.json",
              ".x402.inflight.json", "_peer_log_states.json", "_relay_id.txt", "_relay_key_history.json", "ask_8004.json",
              "contacts.json", "dm_thread_peers.json", "emporia_turns.json", "federation_peer_pubkeys.json",
              "last_run.json", "peer_encryption_key_times.json", "peer_encryption_keys.json", "peer_signing_keys.json",
              "posts.jsonl", "relay_guardians.json", "relay_pins.json", "room_chain_heads.json", "room_creators.json"):
        assert f"  - `{n}`: " in listed, n


def test_the_allowlist_holds_no_stale_entries():
    names = written_names()
    stale = [n for n in NOT_PLUGIN_FILES if n not in names]
    assert not stale, f"no longer in the code, drop from the allowlist: {stale}"
