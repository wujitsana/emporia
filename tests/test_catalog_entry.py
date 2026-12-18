"""The draft catalog entry (docs/catalog/emporia.yaml) agrees with the plugin it lists:
catalog rules 6 (capabilities), 13 (known issues disclosed) and 14 (requires_hermes, version)."""
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
ENTRY = yaml.safe_load((REPO / "docs" / "catalog" / "emporia.yaml").read_text())
PLUGIN = REPO / "hermes_plugin" / "emporia"
MANIFEST = yaml.safe_load((PLUGIN / "plugin.yaml").read_text())


def test_the_entry_names_the_plugin_dir_and_a_quoted_full_sha():
    assert ENTRY["subdir"] == "hermes_plugin/emporia" and ENTRY["tier"] == "community"
    assert isinstance(ENTRY["sha"], str) and len(ENTRY["sha"]) == 40      # quoted: zeros are not 0


def test_compatibility_metadata_matches_the_manifest():
    assert ENTRY["requires_hermes"] == MANIFEST["requires_hermes"]
    assert ENTRY["version"] == str(MANIFEST["version"])


def test_declared_capabilities_match_what_register_registers():
    caps = ENTRY["capabilities"]
    assert sorted(caps["provides_hooks"]) == sorted(MANIFEST["provides_hooks"])
    init = (PLUGIN / "__init__.py").read_text()
    for hook in caps["provides_hooks"]:
        assert f'ctx.register_hook("{hook}"' in init
    assert caps["provides_tools"] == [] and "register_tool" not in init
    assert caps["provides_middleware"] == [] and "register_middleware" not in init
    adapter = (PLUGIN / "adapter.py").read_text()
    assert f"required_env={caps['requires_env']!r}".replace("'", '"') in adapter


def test_vault_linked_keys_are_a_known_issue_in_the_entry_and_the_readme():
    assert any("cmd:" in issue and "password manager" in issue for issue in ENTRY["known_issues"])
    readme = (PLUGIN / "README.md").read_text()
    known = readme.split("## Known issues", 1)[1].split("\n## ", 1)[0]
    assert "cmd:" in known and "password manager" in known


def test_screenshots_are_raw_github_urls_pinned_to_the_entrys_sha():
    """The submission guide: up to 6, on a GitHub host, pinned to the entry's commit; the PR
    description shows the same pictures."""
    shots = ENTRY["screenshots"]
    assert 1 <= len(shots) <= 6
    prefix = f"https://raw.githubusercontent.com/wujitsana/emporia/{ENTRY['sha']}/docs/catalog/screenshots/"
    assert all(s.startswith(prefix) and s.endswith(".png") for s in shots), shots
    pr = (REPO / "docs" / "catalog" / "PR.md").read_text()
    assert "## Screenshots" in pr
    for s in shots:
        assert s.rsplit("/", 1)[1] in pr


def test_the_pr_explains_rule_3_and_names_every_private_import_the_plugin_makes():
    """The plugin makes private Hermes imports (not on `plugin_api.json`) and the PR says so, each by name: the one
    from `hermes_cli.plugins`, the five from `tools.terminal_tool` and `PluginManager`. The command-tree builder
    (`hermes_cli.main._build_cli_parser`) is no longer one: no plugin file names it.
    Each name must also be a real import in the plugin, so the list cannot drift from the code."""
    pr = (REPO / "docs" / "catalog" / "PR.md").read_text()
    assert "## Why the runtime is not a self-updater" in pr
    private = {"hermes_cli.plugins": ("get_portable_mcp_server_names_nowait", "PluginManager"),
               "tools.terminal_tool": ("_get_env_config", "get_session_cwd", "resolve_task_overrides", "task_env_type",
                                       "tool_session_cwd")}
    code = "\n".join(p.read_text() for p in sorted(PLUGIN.glob("*.py")))
    assert "seven private imports" in pr and sum(len(v) for v in private.values()) == 7
    for module, names in private.items():
        assert module in pr, module
        for name in names:
            assert name in pr, f"PR.md does not name the private import {name}"
            assert name in code, f"PR.md names {name}, which the plugin no longer imports"
    assert "_ws_auth_ok" not in pr and "imports nothing private" not in pr
    assert "_build_cli_parser" not in code and "_build_cli_parser" not in pr
    assert "runtime-from" not in pr


def test_the_entry_and_pr_say_testnet_and_keep_to_the_repos_wording():
    pr = (REPO / "docs" / "catalog" / "PR.md").read_text()
    # The catalog maintainer's "Disclosure —" paragraph states the facts, the mainnet opt-in included; our own words
    # are the opener before it.
    opener = ENTRY["description"].split("Disclosure —", 1)[0]
    assert "Disclosure —" in ENTRY["description"] and "emporia wallet mainnet" in ENTRY["description"]
    for text in (opener, pr):
        assert "testnet" in text.lower()
        assert "mainnet" not in text.lower() and "real money" not in text.lower()
