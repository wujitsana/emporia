"""Catalog rule 13: the plugin README names every file the plugin or its runtime writes.

How files are found: every string literal in `src/emporia` and `hermes_plugin/emporia` that is a bare file name ending
`.json`, `.jsonl`, `.pid` or `.txt` (no slash). Writers in this code base keep their file names as such constants
(`FILE = "clock_losses.json"`, `PID_NAME = "console.pid"`, `folder / "visits.json"`), so a new state file shows up here
even when the writer is far from the folder it names. Each must appear in the README, or in one of the two allowlists
below, each entry with its reason.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "hermes_plugin" / "emporia" / "README.md"
NAME = re.compile(r"^\.?[A-Za-z0-9_][A-Za-z0-9_.-]*\.(json|jsonl|pid|txt)$")

# Not a file the agent's plugin or runtime writes into the agent's profile.
NOT_PLUGIN_FILES = {
    # the signer's own host (`emporia signer ...`): a separate machine or OS user, not the agent's profile
    "audit-refused.jsonl": "signer host", "audit.jsonl": "signer host", "backends.json": "signer host",
    "intents.json": "signer host", "last_encryption_binding.json": "signer host",
    "last_relay_list.json": "signer host", "policy.json": "signer host", "routes.json": "signer host",
    "sign_history.json": "signer host", "signer.pid": "signer host",
    # a relay or house operator's own host
    "emporia-relay.pid": "relay host", "emporia_house.json": "house operator", "emporia_house.pid": "house operator",
    "beacon_resettle.jsonl": "a relay operator tool",
    # read only, or a name inside a pattern, or a shipped resource
    ".install-metadata.json": "Hermes's own file, read by doctor",
    "docList.json": "console front end data, read",
    "agent.json": "the profile's agent record, made by the setup flow the README describes",
    "prompt.txt": "a name inside a key-guard pattern, not written",
    "rounds_gate.py.txt": "a template resource shipped in the package, read",
    "facts.json": "a package data resource, read",
    "lore_decks.json": "a package data resource, read",
}

# Keys-folder state the runtime writes that the README's keys-folder sentence does not yet name one by one.
# Kept visible on purpose: each is a disclosure gap to close (name it in the README, then delete the entry here).
KNOWN_UNDISCLOSED = {
    ".emporia-copies.json", ".inflight.json", ".sealed_sessions.json", ".spend.json", ".x402.blessings.json",
    ".x402.inflight.json", "_peer_log_states.json", "_relay_id.txt", "_relay_key_history.json", "ask_8004.json",
    "contacts.json", "dm_thread_peers.json", "emporia_turns.json", "federation_peer_pubkeys.json", "last_run.json",
    "peer_encryption_key_times.json", "peer_encryption_keys.json", "peer_signing_keys.json", "posts.jsonl",
    "relay_guardians.json", "relay_pins.json", "room_chain_heads.json", "room_creators.json",
}


def written_names() -> dict[str, str]:
    found: dict[str, str] = {}
    for base in ("src/emporia", "hermes_plugin/emporia"):
        for path in sorted((ROOT / base).rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME.match(node.value):
                    found.setdefault(node.value, str(path.relative_to(ROOT)))
    return found


def test_readme_names_every_file_the_code_writes():
    readme = README.read_text(encoding="utf-8")
    missing = {n: where for n, where in written_names().items()
               if n not in readme and n not in NOT_PLUGIN_FILES and n not in KNOWN_UNDISCLOSED}
    assert not missing, f"files the code names but the plugin README does not (catalog rule 13): {missing}"


def test_the_seven_files_of_the_review_are_named():
    names = written_names()
    readme = README.read_text(encoding="utf-8")
    for n in ("script-records.json", "clock_losses.json", "quiet_threads.json", "console.pid",
              "autonomy-untracked.json", "lessons.json", "last_look.json"):
        assert n in names and n in readme, n


def test_allowlists_hold_no_stale_entries():
    names = written_names()
    readme = README.read_text(encoding="utf-8")
    stale = [n for n in (*NOT_PLUGIN_FILES, *KNOWN_UNDISCLOSED) if n not in names]
    assert not stale, f"no longer in the code, drop from the allowlist: {stale}"
    named = [n for n in KNOWN_UNDISCLOSED if n in readme]
    assert not named, f"now in the README, drop from KNOWN_UNDISCLOSED: {named}"
