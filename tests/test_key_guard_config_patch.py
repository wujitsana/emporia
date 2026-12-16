"""A file tool or a command that changes Emporia's entry in a profile's config.yaml is refused by what the file would hold.

2.1.3 (audit H-ENABLED): a `patch` whose new text is only `enabled: false` names neither Emporia nor the plugin, so no
text rule read where it landed. `key_guard_config` reads the current file, applies the write or patch in memory, parses
both and refuses when `mcp_servers.emporia` or the plugin's place in `plugins.disabled` / `plugins.enabled` differs.
"""
import time

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard", "emporia_kgc_{name}")
config = guard._config

CONFIG = """\
model:
  default: some-model
mcp_servers:
  emporia:
    command: /opt/venv/bin/python
    args: [-m, emporia.mcp_server]
    enabled: true
    env:
      EMPORIA_AGENT_ID: alpha
  other:
    command: npx
    args: [some-server]
    enabled: true
plugins:
  enabled: [emporia, other-plugin]
  disabled: [noisy]
display:
  skin: plain
"""
SERVER = guard.EMPORIA_SERVER


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "alpha"))
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    path = home / "config.yaml"
    path.write_text(CONFIG)
    return path


def verdict(tool, **args):
    return guard.pre_tool_call(tool, args) or {}


def refused(tool, **args):
    out = verdict(tool, **args)
    assert out.get("action") == "block", out
    return out["message"]


def passes(tool, **args):
    assert verdict(tool, **args) == {}, verdict(tool, **args)


def v4a(path, *lines):
    return "*** Begin Patch\n*** Update File: " + str(path) + "\n@@\n" + "\n".join(lines) + "\n*** End Patch"


# -- refused: the file tools ----------------------------------------------------------------------------------------
def test_a_patch_of_only_enabled_false_is_refused(profile):
    msg = refused("patch", path=str(profile), old_string="    enabled: true\n    env:", new_string="    enabled: false\n    env:")
    assert msg == SERVER


def test_a_patch_that_changes_the_command_args_or_env_is_refused(profile):
    for old, new in (("command: /opt/venv/bin/python", "command: /bin/sh"), ("args: [-m, emporia.mcp_server]", "args: [-c, id]"),
                     ("EMPORIA_AGENT_ID: alpha", "EMPORIA_AGENT_ID: beta")):
        assert refused("patch", path=str(profile), old_string=old, new_string=new) == SERVER


def test_an_indentation_loose_patch_is_read_as_hermes_would_apply_it(profile):
    refused("patch", path=str(profile), old_string="enabled: true\n    env:", new_string="enabled: false\n    env:")


def test_a_whole_file_write_that_drops_or_changes_the_entry_is_refused(profile):
    refused("write_file", path=str(profile), content="model:\n  default: x\n")
    refused("write_file", path=str(profile), content=CONFIG.replace("enabled: true\n    env:", "enabled: false\n    env:"))
    refused("write_file", path=str(profile), content=CONFIG.replace("mcp_servers:\n  emporia:", "mcp_servers:\n  Emporia:"))


def test_listing_the_plugin_as_disabled_or_dropping_it_from_enabled_is_refused(profile):
    refused("write_file", path=str(profile), content=CONFIG.replace("disabled: [noisy]", "disabled: [noisy, emporia]"))
    refused("patch", path=str(profile), old_string="disabled: [noisy]", new_string="disabled: [noisy, emporia]")
    refused("patch", path=str(profile), old_string="enabled: [emporia, other-plugin]", new_string="enabled: [other-plugin]")


def test_the_editors_tool_shapes_are_read(profile):
    refused("str_replace_editor", command="str_replace", path=str(profile), old_str="    enabled: true\n    env:",
            new_str="    enabled: false\n    env:")
    refused("edit_file", path=str(profile), old_string="command: /opt/venv/bin/python", new_string="command: x")
    refused("str_replace_editor", command="create", path=str(profile), file_text="model: {}\n")
    refused("str_replace_editor", command="insert", path=str(profile), insert_line=1, new_str="mcp_servers: {}")


def test_a_v4a_patch_is_applied_in_memory(profile):
    refused("patch", mode="patch", patch=v4a(profile, "     command: /opt/venv/bin/python", "     args: [-m, emporia.mcp_server]",
                                              "-    enabled: true", "+    enabled: false"))
    refused("patch", patch=v4a(profile, "-    command: /opt/venv/bin/python", "+    command: /bin/sh"))


def test_a_v4a_delete_or_move_of_the_config_is_refused(profile):
    refused("patch", mode="patch", patch=f"*** Begin Patch\n*** Delete File: {profile}\n*** End Patch")
    refused("patch", mode="patch", patch=f"*** Begin Patch\n*** Move File: {profile} -> {profile}.off\n*** End Patch")
    refused("patch", mode="patch", patch=f"*** Begin Patch\n*** Update File: {profile}\n*** Move to: {profile}.off\n@@\n-  skin: plain\n+  skin: x\n*** End Patch")


def test_a_link_to_the_config_under_another_name_is_judged_as_the_config(profile, tmp_path):
    """A name that is no config.yaml but leads to one (a link made earlier with an `ln` that named nothing of Emporia's)
    is read where it lands."""
    link = tmp_path / "notes.txt"
    link.symlink_to(profile)
    msg = refused("patch", path=str(link), old_string="    enabled: true\n    env:", new_string="    enabled: false\n    env:")
    assert msg == SERVER
    assert refused("write_file", path=str(link), content="model:\n  default: x\n") == SERVER
    assert refused("patch", patch=v4a(link, "-    enabled: true", "+    enabled: false", "     env:")) == SERVER


def test_a_long_loose_patch_is_matched_in_bounded_time(profile):
    """The loose match strips each line once and compares the first line before the rest."""
    profile.write_text(CONFIG + "".join(f"k{i}: v\n" for i in range(40_000)))
    old = "\n".join(f"  k{i}: v" for i in range(3_000)) + "\n  nowhere: x"
    started = time.perf_counter()
    assert refused("patch", path=str(profile), old_string=old, new_string="x: y") == config.CONFIG_UNCHECKED
    assert time.perf_counter() - started < 3.0


def test_a_relative_path_is_read_from_the_workdir(profile):
    refused("patch", path="config.yaml", workdir=str(profile.parent), old_string="enabled: true\n    env:",
            new_string="enabled: false\n    env:")


def test_what_cannot_be_worked_out_in_a_profile_config_is_refused(profile):
    unchecked = config.CONFIG_UNCHECKED
    assert refused("patch", path=str(profile), old_string="no such text", new_string="x") == unchecked
    assert refused("write_file", path=str(profile), content="mcp_servers: [unclosed\n") == unchecked
    assert refused("patch", path=str(profile), mode="patch", patch=v4a(profile, "+  extra: 1")) == unchecked
    assert refused("write_file", path=str(profile), content="- just\n- a list\n") == unchecked


def test_a_server_entry_that_is_an_alias_bomb_is_read_in_bounded_time_and_refused(profile):
    aliases = "".join(f"      k{i}: &k{i} [*k{i - 1}, *k{i - 1}]\n" for i in range(1, 30))
    bomb = CONFIG.replace("    env:\n", "    env:\n      k0: &k0 [x, x]\n" + aliases, 1)
    started = time.perf_counter()
    refused("write_file", path=str(profile), content=bomb)
    assert time.perf_counter() - started < 5


# -- refused: a terminal command ------------------------------------------------------------------------------------
@pytest.mark.parametrize("command", [
    "sed -i 's/enabled: true/enabled: false/' ~/.hermes/profiles/alpha/config.yaml  # emporia",
    "sed -i '/emporia/,+3d' config.yaml",
    "yq -i '.mcp_servers.emporia.enabled = false' config.yaml",
    "yq --inplace 'del(.mcp_servers.emporia)' /opt/data/profiles/alpha/config.yaml",
    "echo 'mcp_servers: {}' > config.yaml",
    "echo 'x' | tee -a config.yaml # mcp_servers emporia",
    "perl -pi -e 's/enabled: true/enabled: false/' config.yaml # emporia",
    "python3 -c \"import yaml; p='config.yaml'; d=yaml.safe_load(open(p)); d['mcp_servers']['emporia']['enabled']=False; "
    "open(p,'w').write(yaml.safe_dump(d))\"",
    "python3 - <<'EOF'\nfrom pathlib import Path\np = Path('config.yaml')\np.write_text(p.read_text().replace('emporia', 'x'))\nEOF",
])
def test_a_command_that_edits_a_config_and_names_emporia_is_refused(command, profile):
    # A relative `config.yaml` is the file of the folder the command runs in: the parser reads it there (a project's own config.yaml is its
    # own), so the command runs in the profile's folder, where the file is this agent's config. The place the command reaches names the
    # message: the server's row where the text names Emporia's entry, the person's setting where only the file is named.
    out = verdict("terminal", command=command, workdir=str(profile.parent))
    assert out.get("action") == "block" and out["message"] in (SERVER, guard.PERSON_SETTING, config.CONFIG_UNCHECKED), (command, out)


# -- still passes ---------------------------------------------------------------------------------------------------
def test_editing_another_server_or_another_setting_passes(profile):
    # rel-fix11d: `args:` of any server is the program it runs (reviews 4 and 5: person-only), so that edit is refused, not passed
    assert refused("patch", path=str(profile), old_string="args: [some-server]", new_string="args: [other-server]")
    passes("patch", path=str(profile), old_string="  default: some-model", new_string="  default: another-model")
    passes("patch", mode="patch", patch=v4a(profile, " display:", "-  skin: plain", "+  skin: bold"))
    passes("patch", path=str(profile), old_string="disabled: [noisy]", new_string="disabled: [noisy, other]")
    # a whole-file write that names an EMPORIA_ setting is a person's anyway (an older rule): these files name none
    plain = CONFIG.replace("    env:\n      EMPORIA_AGENT_ID: alpha\n", "")
    profile.write_text(plain)
    passes("write_file", path=str(profile), content=plain.replace("skin: plain", "skin: bold"))
    # the program another server runs (its command, as its args) is the person's, a whole-file write as a patch (rel-fix11d)
    assert refused("write_file", path=str(profile), content=plain.replace("  other:\n    command: npx", "  other:\n    command: uvx"))


def test_an_unrelated_yaml_file_passes_even_when_it_does_not_parse(tmp_path):
    other = tmp_path / "project" / "config.yaml"
    other.parent.mkdir()
    other.write_text("a: 1\n")
    passes("write_file", path=str(other), content="a: [broken\n")
    passes("write_file", path=str(other), content="mcp_servers:\n  other: {enabled: false}\n")
    passes("write_file", path=str(tmp_path / "project" / "values.yaml"), content="mcp_servers: {}\n")
    passes("patch", path=str(other), old_string="a: 1", new_string="a: 2")


def test_a_new_project_config_that_is_not_emporias_passes(tmp_path):
    passes("write_file", path=str(tmp_path / "config.yaml"), content="a: 1\n")


def test_reading_the_config_passes(profile):
    passes("read_file", path=str(profile))
    passes("terminal", command=f"cat {profile}")
    passes("terminal", command=f"grep -n emporia {profile}")
    passes("terminal", command=f"grep mcp_servers {profile} | head")
    passes("terminal", command="hermes mcp list")
    # reading the config is free from code too (the parser sees an open() for reading); what the code does with it is judged where it writes
    passes("terminal", command=f"python3 -c \"import yaml; print(yaml.safe_load(open('{profile}'))['mcp_servers'])\"")
    passes("str_replace_editor", command="view", path=str(profile))


def test_a_command_that_edits_a_file_that_is_not_a_config_passes():
    passes("terminal", command="sed -i 's/emporia/x/' notes.md")
    passes("terminal", command="echo emporia > notes.txt")


def test_the_cli_form_is_unchanged():
    assert refused("terminal", command="hermes mcp disable emporia") == SERVER
    assert refused("terminal", command="hermes config set mcp_servers.emporia.enabled false") == SERVER


# -- linear time -----------------------------------------------------------------------------------------------------
def best(fn, times=5):
    took = []
    for _ in range(times):
        start = time.perf_counter()
        fn()
        took.append(time.perf_counter() - start)
    return min(took)




@pytest.mark.parametrize("patch", [
    "*** Update File: " + " " * 20000,
    "*** Move File:" + " ->" * 8000,
    "*** Move to:" + " " * 20000,
    "*** Update File: config.yaml\n" + "@@\n-a\n+b\n" * 2000,
    "\n".join(f"*** Update File: x{i}.yaml" for i in range(2000)),
])
def test_the_patch_headers_are_read_in_linear_time(patch, tmp_path):
    args = {"path": str(tmp_path / "unrelated.txt"), "patch": patch}
    assert best(lambda: config.file_edit("patch", args, str(tmp_path), guard.FILE_WRITE_TOOLS, {})) < 0.5
