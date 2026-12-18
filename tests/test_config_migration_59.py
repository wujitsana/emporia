"""Hermes 1.0.4 moves a profile's config.yaml from version 57 to 59 once (`hermes_cli/config_migrations.py`, `_migrate_to_58` and
`_migrate_to_59`): both touch `voice.*` only. Emporia reads `display.busy_input_mode`, `plugins.enabled|disabled`,
`mcp_servers.emporia`, `gateway.*` and `approvals`; none of them is a voice key, and the rewrite (a YAML dump) keeps the rest.
The two steps are written here as they read in 1.0.4 (no Hermes code runs); the readers are the plugin's own."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from tests.helpers.plugin import load_plugin_module

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
SRC = Path(__file__).resolve().parents[1] / "src" / "emporia"

PROFILE = """\
_config_version: 57
display:
  busy_input_mode: queue
plugins:
  enabled: [emporia]
  disabled: []
gateway:
  strict: true
approvals:
  mode: manual
voice:
  gpt_live:
    model: gpt-live-1
mcp_servers:
  emporia:
    command: /x/python
    args: [-m, emporia.mcp_server]
    env: {EMPORIA_AGENT_ID: alpha}
"""


def migrate_to_59(config: dict) -> dict:
    """57 -> 58: `voice.voice_chat_mode` is pinned to "chained" when unset. 58 -> 59: `voice.gpt_live.model` "gpt-live-1" is dropped."""
    voice = config.get("voice") if isinstance(config.get("voice"), dict) else {}
    if not str(voice.get("voice_chat_mode") or "").strip():
        voice["voice_chat_mode"] = "chained"
        config["voice"] = voice
    live = voice.get("gpt_live") if isinstance(voice.get("gpt_live"), dict) else {}
    if live.get("model") == "gpt-live-1":
        del live["model"]
    config["_config_version"] = 59
    return config


def _readers(home: Path):
    relay = load_plugin_module("relay_turn", "emporia_relay_turn_cm")
    relay._home = lambda: home
    relay._setting = lambda name: ""
    relay.profile_config.__globals__["_CONFIG_CACHE"].clear()
    doc = relay.profile_config(home / "config.yaml")
    plugins = doc.get("plugins") if isinstance(doc.get("plugins"), dict) else {}
    return {"queue_only": relay.queue_only(), "doc": doc,
            "plugin_lists": (plugins.get("enabled"), plugins.get("disabled"))}


@pytest.fixture()
def homes(tmp_path):
    before, after = tmp_path / "before", tmp_path / "after"
    for home in (before, after):
        home.mkdir()
    (before / "config.yaml").write_text(PROFILE)
    (after / "config.yaml").write_text(yaml.safe_dump(migrate_to_59(yaml.safe_load(PROFILE)), sort_keys=False))
    return before, after


def test_the_migration_changes_voice_keys_and_the_version_only():
    old, new = yaml.safe_load(PROFILE), migrate_to_59(yaml.safe_load(PROFILE))
    changed = {k for k in set(old) | set(new) if old.get(k) != new.get(k)}
    assert changed == {"_config_version", "voice"}
    assert new["voice"] == {"voice_chat_mode": "chained", "gpt_live": {}}


def test_what_the_plugin_reads_of_a_profile_is_the_same_after_the_migration(homes):
    before, after = (_readers(h) for h in homes)
    assert before["queue_only"] is True and after["queue_only"] is True
    assert before["plugin_lists"] == after["plugin_lists"]
    for key in ("display", "plugins", "gateway", "approvals", "mcp_servers"):
        assert before["doc"][key] == after["doc"][key], key


def test_nothing_of_emporia_reads_a_voice_setting():
    """The plugin names no `voice` key at all, and neither plugin nor runtime names the two settings the migration touches
    (the games' own `voice` is a field of a card, not a setting of Hermes)."""
    hits = []
    for path in [*PLUGIN.rglob("*.py"), *SRC.rglob("*.py")]:
        if "node_modules" in path.parts:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            plugin_voice = PLUGIN in path.parents and re.search(r"""["']voice["']""", line)
            if plugin_voice or re.search(r"voice_chat_mode|gpt_live", line):
                hits.append(f"{path.name}:{n}")
    assert hits == []
