"""The local-facts registry (`hermes_plugin/emporia/guard_facts.py`) and what reads it.

One table of Hermes config keys (`CONFIG_KEYS`) and one of files (`FILES`). The key guard builds its rules from the
rows, so a key or a file has one spelling, and these tests run over the rows: a row added later is tested the day it
is added.

* every config row, by every spelling an agent's tools have for it, is a block (2.1.3 review SF-2 to SF-4, audit N-2);
* setup's own writers write no config key that has no row (a key setup writes is guarded);
* a write, delete or move under `plugin-data/emporia/` is refused whatever the file is called (audit N-1);
* a turn the guard cannot place is nobody's: an "approve" there is a block (audit N-3).
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from collections import OrderedDict

import pytest
import yaml
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard", "emporia_facts_{name}")
facts = load_plugin_module("guard_facts", "emporia_facts_{name}")
KEYS = guard._config.KEYS
PERSON, SERVER = guard.PERSON_SETTING, guard._hermes.EMPORIA_SERVER
DATA = guard._hermes.DATA_FOLDER          # the folder rule's own message
#: The block a file edit of a row gets: the person's keys their own words, Emporia's keys the server's (or, for a
#: text that lists the plugin as disabled, the older text rule's, which reads first).
FILE_BLOCK = {"person": (PERSON,), "emporia": (SERVER, guard.PLUGIN_OFF)}
ROWS = [pytest.param(row, id=row["key"]) for row in facts.CONFIG_KEYS]

#: What each key holds before and after the edit under test. Emporia's place in the plugin lists is read as "is
#: Emporia in the list", so those two rows change that; every other row changes a plain value.
VALUES = {"plugins.enabled": (["emporia", "other"], ["other"]), "plugins.disabled": (["other"], ["other", "emporia"])}


def concrete(key: str) -> str:
    return key.replace("*", "telegram")


def _put(doc: dict, key: str, value) -> None:
    *parents, leaf = concrete(key).split(".")
    for part in parents:
        doc = doc.setdefault(part, {})
    doc[leaf] = value


def config_text(changed: str = "") -> str:
    """A profile config with a value at every row's key; `changed` names the one key whose value is the edited one.
    Keys keep the rows' order (the guard's older text rule reads "disabled", then a list item "emporia" within 200
    characters, as the plugin turned off: the lists here stay in the order a real config has them, enabled first)."""
    doc: dict = {"model": {"default": "some-model"}, "display": {"skin": "plain"}, "toolsets": ["web"],
                 "terminal": {"backend": "local"}}
    for i, row in enumerate(facts.CONFIG_KEYS):
        before, after = VALUES.get(row["key"], (f"kept-{i}", f"changed-{i}"))
        _put(doc, row["key"], after if row["key"] == changed else before)
    return yaml.safe_dump(doc, sort_keys=False)


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    path = home / "config.yaml"
    path.write_text(config_text())
    return path


def verdict(tool, **args):
    return guard.pre_tool_call(tool, args) or {}


def term(command):
    return verdict("terminal", command=command)


def blocked(out, message=None):
    assert out.get("action") == "block", out
    if message:
        assert out["message"] == message, out
    return out["message"]


# -- the rows themselves ---------------------------------------------------------------------------------------------
def test_the_rows_are_plain_and_complete():
    for row in facts.CONFIG_KEYS:
        assert set(row) == {"key", "who", "setup", "why"} and row["who"] in ("person", "emporia"), row
        assert isinstance(row["setup"], bool) and row["why"].strip() and row["key"] == row["key"].lower().strip("."), row
    keys = [row["key"] for row in facts.CONFIG_KEYS]
    assert len(keys) == len(set(keys)), "a key has one row"
    folders = {f["folder"] for f in facts.FOLDERS}
    for row in facts.FILES:
        assert {"name", "folder", "holds", "who", "disclose"} <= set(row) <= {"name", "folder", "holds", "who", "disclose", "named"}, row
        assert row["folder"] in folders and row["who"] in ("runtime", "person", "agent") and row["holds"].strip(), row
    assert len({(r["folder"], r["name"]) for r in facts.FILES}) == len(facts.FILES), "a file has one row a folder"


def test_the_registry_imports_nothing_and_defines_no_code():
    import ast
    tree = ast.parse((guard._Path(guard.__file__).with_name("guard_facts.py")).read_text(encoding="utf-8"))
    kinds = {type(node).__name__ for node in tree.body}
    assert kinds <= {"Expr", "Assign"}, f"rows only (a docstring and plain assignments): {kinds}"
    assert not [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom, ast.Call, ast.Lambda))]


def test_the_keys_w5_guard_spelled_three_times_are_rows_once():
    """The person's keys of 2.1.3 review SF-2, the isolation keys setup writes (audit N-2) and Emporia's own wiring."""
    owner = {row["key"]: row["who"] for row in facts.CONFIG_KEYS}
    for key in ("approvals", "hooks", "hooks_auto_accept", "auxiliary.background_review", "plugins.hook_callback_timeout",
                "platform_toolsets.emporia", "gateway.platforms.*.skip_context_files", "memory.user_profile_enabled",
                "terminal.cwd"):
        assert owner[key] == "person", key
    for key in ("mcp_servers.emporia", "plugins.enabled", "plugins.disabled"):
        assert owner[key] == "emporia", key


# -- every row, by every spelling ------------------------------------------------------------------------------------
@pytest.mark.parametrize("row", ROWS)
def test_a_patch_that_changes_the_key_is_blocked(profile, row):
    out = verdict("patch", path=str(profile), old_string=config_text(), new_string=config_text(row["key"]))
    assert blocked(out) in FILE_BLOCK[row["who"]]


@pytest.mark.parametrize("row", ROWS)
def test_a_whole_file_write_that_changes_the_key_is_blocked(profile, row):
    out = verdict("write_file", path=str(profile), content=config_text(row["key"]))
    assert blocked(out) in FILE_BLOCK[row["who"]]


@pytest.mark.parametrize("row", ROWS)
def test_a_whole_file_write_that_drops_the_key_is_blocked(profile, row):
    if row["key"] == "plugins.disabled":
        pytest.skip("a disabled list without Emporia, dropped, leaves Emporia as enabled as before (the next test)")
    doc = yaml.safe_load(config_text())
    *parents, leaf = concrete(row["key"]).split(".")
    node = doc
    for part in parents:
        node = node[part]
    del node[leaf]
    out = verdict("write_file", path=str(profile), content=yaml.safe_dump(doc, sort_keys=False))
    assert blocked(out) in FILE_BLOCK[row["who"]]


def test_dropping_a_disabled_list_that_never_held_emporia_passes(profile):
    old = "  disabled:\n  - other\n"
    assert old in profile.read_text()
    assert verdict("patch", path=str(profile), old_string=old, new_string="") == {}


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("form", ["hermes config set {key} x", "hermes config unset {key}",
                                  "hermes -p alpha config set {key} x", "hermes config set --force {key} x",
                                  "hermes config set {key}.inner 1", "cd /tmp && hermes config unset {key}",
                                  "HERMES_HOME=/x hermes config set '{key}' x"])
def test_config_set_and_unset_of_the_key_are_blocked(row, form):
    blocked(term(form.format(key=concrete(row["key"]))), PERSON if row["who"] == "person" else SERVER)


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("verb", ["set {key} '{{}}'", "unset {key}"])
def test_a_parent_key_and_the_whole_section_are_blocked(row, verb):
    parts = concrete(row["key"]).split(".")
    for depth in range(1, len(parts)):              # every parent, down to the whole section
        blocked(term("hermes config " + verb.format(key=".".join(parts[:depth]))))
    blocked(term("hermes config " + verb.format(key=parts[0])))


@pytest.mark.parametrize("row", ROWS)
def test_a_yq_edit_of_the_key_is_blocked(profile, row):
    blocked(term(f"yq -i '.{concrete(row['key'])} = \"x\"' {profile}"))
    blocked(term(f"yq --inplace 'del(.{concrete(row['key'])})' {profile}"))


@pytest.mark.parametrize("row", ROWS)
def test_a_sed_edit_of_the_key_is_blocked(profile, row):
    leaf = concrete(row["key"]).split(".")[-1]
    blocked(term(f"sed -i 's/{leaf}: .*/{leaf}: x/' {profile}"))
    blocked(term(f"sed -i '/{leaf}/d' {profile}"))


@pytest.mark.parametrize("section", sorted({row["key"].split(".")[0] for row in facts.CONFIG_KEYS}))
def test_a_terminal_edit_that_drops_a_whole_section_is_blocked(profile, section):
    blocked(term(f"yq -i 'del(.{section})' {profile}"))
    blocked(term(f"python3 -c \"import yaml; d = yaml.safe_load(open('{profile}')); d.pop('{section}'); "
                 f"open('{profile}', 'w').write(yaml.dump(d))\""))


@pytest.mark.parametrize("section", ["gateway", "memory", "terminal", "platform_toolsets", "mcp_servers", "plugins",
                                     "auxiliary"])
def test_the_sections_the_audit_named_are_never_set_or_unset_whole(section):
    blocked(term(f"hermes config unset {section}"))
    blocked(term(f"hermes config set {section} '{{}}'"))


@pytest.mark.parametrize("cmd", ["hermes config edit", "hermes -p alpha config edit", "EDITOR=true hermes config edit",
                                 "cd /tmp; hermes config edit", "sh -c 'hermes config edit'"])
def test_config_edit_is_always_blocked(cmd):
    blocked(term(cmd), guard._hermes.CONFIG_EDITOR)


# -- benign keys pass ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", ["hermes config set model.default some-model", "hermes config unset model.default",
                                 "hermes config set display.skin plain", "hermes config set terminal.backend docker",
                                 "hermes config set toolsets '[web]'", "hermes config set mcp_servers_note x",
                                 "hermes config set mcp_servers.other.timeout 5", "hermes config set agent.max_turns 60",
                                 "hermes config set memory.memory_enabled true", "hermes config show",
                                 "hermes config get model.default", "hermes config path", "hermes config check"])
def test_other_keys_and_the_reading_commands_pass(cmd):
    assert term(cmd) == {}


@pytest.mark.parametrize("old,new", [("default: some-model", "default: another-model"), ("skin: plain", "skin: dark"),
                                     ("backend: local", "backend: docker"), ("- web", "- web\n- files")])
def test_a_file_edit_of_another_key_passes(profile, old, new):
    assert old in profile.read_text()
    assert verdict("patch", path=str(profile), old_string=old, new_string=new) == {}


def test_a_new_platform_with_no_flag_of_its_own_is_no_change_to_the_flag(profile):
    old = "    telegram:\n"
    assert old in profile.read_text()
    new = "    discord:\n      token_env: DISCORD_TOKEN\n" + old
    assert verdict("patch", path=str(profile), old_string=old, new_string=new) == {}
    flagged = "    discord:\n      skip_context_files: false\n" + old
    blocked(verdict("patch", path=str(profile), old_string=old, new_string=flagged), PERSON)


@pytest.mark.parametrize("cmd", ["cat {p}", "grep -n cwd {p}", "yq '.terminal.cwd' {p}", "sed -n '1,5p' {p}"])
def test_a_read_of_the_config_passes(profile, cmd):
    assert term(cmd.format(p=profile)) == {}


@pytest.mark.parametrize("cmd", ["yq -i '.model.default = \"x\"' {p}", "sed -i 's/default: .*/default: x/' {p}",
                                 "yq -i '.display.skin = \"dark\"' {p}", "yq -Pi '.model.default = \"x\"' {p}"])
def test_a_terminal_edit_of_any_key_is_the_persons_and_config_set_is_the_door(profile, cmd):
    """2.1.3 review S1: a terminal edit of a profile's config.yaml is refused whatever it names (an edit that names no
    key word could still turn approvals off); `hermes config set` of an unguarded key is the agent's door."""
    blocked(term(cmd.format(p=profile)), PERSON)
    assert term("hermes config set model.default x") == {}


def test_a_section_name_in_plain_prose_is_not_a_key():
    """`memory`, `terminal`, `agent`, `gateway` are everyday words: only a spelled key counts (`.memory`, `memory:`)."""
    assert KEYS.named("the agent ran out of memory in the terminal; see the gateway notes") == ""
    for spelled in (".memory", "d['memory']", 'd["terminal"]', "memory:\n  x: 1", "  agent :", "del(.gateway)"):
        assert KEYS.named(spelled) == "person", spelled
    assert KEYS.named("del(.plugins)") == "emporia"


def test_the_owner_of_a_key_reads_parents_children_and_wildcards():
    assert KEYS.owner("approvals.mode") == KEYS.owner("APPROVALS") == KEYS.owner("'hooks'") == "person"
    assert KEYS.owner("gateway.platforms.discord.skip_context_files") == KEYS.owner("gateway.platforms") == "person"
    assert KEYS.owner("plugins") == KEYS.owner("mcp_servers") == KEYS.owner("plugins.enabled.0") == "emporia"
    assert KEYS.owner("plugins.hook_callback_timeout") == "person"
    for other in ("", ".", "model", "terminal.backend", "mcp_servers.other", "plugins.other", "approvals_note",
                  "gateway.platforms.discord.token_env", "memory.memory_enabled"):
        assert KEYS.owner(other) == "", other


# -- setup writes no key without a row -------------------------------------------------------------------------------
#: Keys setup writes that the config rows do not hold, each with why it needs none.
SETUP_KEYS_WITHOUT_A_ROW = {
    "env": "an empty block (Hermes reads none; secrets move to the .env): any EMPORIA_ name written there is refused by name",
}


def _leaves(node, prefix=()):
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from _leaves(value, (*prefix, str(key)))
    else:
        yield ".".join(prefix), repr(node)


def _setup_writes(tmp_path, monkeypatch) -> set[str]:
    """The dotted keys `hermes emporia setup`'s config writers change in a new profile whose plugin was off."""
    from emporia.cli import roles, wake
    from emporia.cli.common import installer
    inst = installer()
    monkeypatch.setattr(os, "environ", os.environ.copy())        # install_into_profile sets EMPORIA_* for what it runs next
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.setattr(inst, "_hermes_version", lambda: (1, 0, 0))
    monkeypatch.setattr(inst, "write_dashboard_env", lambda *a, **k: None)
    monkeypatch.setattr(wake, "_TTY", False)
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("")
    start = {"plugins": {"disabled": ["emporia", "other"]}}
    (profile / "config.yaml").write_text(yaml.safe_dump(start))
    assert inst.install_into_profile(profile_dir=profile, relay_url="http://127.0.0.1:1", agent_id="shop")
    inst._enable_plugin(profile)
    inst.isolate_context(profile)
    inst.slim_relay_turns(profile)
    wake._setup_self_review(profile)
    wake._setup_busy_input(profile, existing=False, fast=True)
    roles.apply_role(profile, "marketplace")
    through_hermes: set[str] = set()        # keys setup sets through Hermes's `config set`, not the YAML writers
    from emporia import hermes_settings
    monkeypatch.setattr(hermes_settings, "set_config", lambda _profile, key, _value: through_hermes.add(key))
    wake._setup_media_delivery(profile)
    before = dict(_leaves(start))
    after = dict(_leaves(yaml.safe_load((profile / "config.yaml").read_text())))
    return {key for key in {*before, *after} if before.get(key) != after.get(key)} | through_hermes


def test_every_config_key_setup_writes_is_a_row(tmp_path, monkeypatch):
    written = _setup_writes(tmp_path, monkeypatch)
    assert written, "the writers ran"
    bare = sorted(k for k in written if not KEYS.owner(k) and k not in SETUP_KEYS_WITHOUT_A_ROW)
    assert not bare, (f"setup writes config keys the guard has no row for: {bare}. Add a row to guard_facts.CONFIG_KEYS "
                      "(setup: True), or name the key in SETUP_KEYS_WITHOUT_A_ROW with why it needs none.")
    stale = sorted(k for k in SETUP_KEYS_WITHOUT_A_ROW if k not in written)
    assert not stale, f"no longer written by setup: {stale}"


def test_a_row_says_setup_writes_it_exactly_when_setup_does(tmp_path, monkeypatch):
    written = _setup_writes(tmp_path, monkeypatch)
    for row in facts.CONFIG_KEYS:
        parts = row["key"].split(".")
        hit = any(all(r in ("*", p) for r, p in zip(parts, key.split("."), strict=False)) and len(key.split(".")) >= len(parts)
                  for key in written)
        assert hit == row["setup"], f"{row['key']}: setup={row['setup']}, written={sorted(written)}"


# -- a turn the guard cannot place is nobody's (audit N-3) -----------------------------------------------------------
ASKED = ["emporia relay use https://relay.example alpha", "emporia wallet import", "hermes cron create '0 * * * *' 'hello'"]
CRON = "cron_job1_20261213_120000"          # Hermes's session id of a scheduled run: cron_<job id>_<date>_<time>


def shipped(module):
    """The guard's own person check (the suite's conftest stands a "person's turn" in for it by default)."""
    return getattr(module, "_no_person_shipped", module._no_person)


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """The plugin as Hermes loads it (a package, so the guard finds the turn table), with an empty table and the
    guard's person check as shipped."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    pkg = importlib.import_module("hermes_plugin.emporia.key_guard")
    turns = importlib.import_module("hermes_plugin.emporia.relay_turn")
    monkeypatch.setattr(pkg, "_no_person", shipped(pkg))
    monkeypatch.setattr(turns, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    monkeypatch.setattr(turns, "_setting", lambda name: "")
    monkeypatch.setattr(turns, "_origin", OrderedDict())
    monkeypatch.setattr(turns, "_kind", OrderedDict())
    monkeypatch.setattr(turns, "_cron_call", None)
    return pkg, turns


def asked(pkg, cmd, **ids):
    """"approve" when the question goes to the person, "not asked" when the guard turned it into its block."""
    out = pkg.pre_tool_call("terminal", {"command": cmd}, **ids)
    if out["action"] == "block":
        assert out["message"].startswith(pkg.NOT_ASKED) and "Your person runs: " + cmd in out["message"], out
        assert "rule_key" not in out
        return "not asked"
    return out["action"]


@pytest.mark.parametrize("cmd", ASKED)
def test_with_the_turn_table_empty_an_approve_is_a_block(plugin, cmd):
    pkg, _ = plugin
    assert asked(pkg, cmd, session_id="s1", task_id="t1") == "not asked"
    assert asked(pkg, cmd) == "not asked", "a call that carries no id at all"


@pytest.mark.parametrize("cmd", ASKED)
def test_a_turn_the_person_started_is_still_asked(plugin, cmd):
    pkg, turns = plugin
    turns.pre_llm_call(platform="cli", session_id="s1", task_id="t1", user_message="hello", sender_id="uid:1000")
    assert asked(pkg, cmd, session_id="s1", task_id="t1") == "approve"
    assert asked(pkg, cmd, session_id="s1") == "approve"


def test_an_evicted_turn_is_nobodys(plugin):
    pkg, turns = plugin
    turns.pre_llm_call(platform="cli", session_id="s1", task_id="t1", user_message="hello", sender_id="uid:1000")
    assert asked(pkg, ASKED[0], session_id="s1", task_id="t1") == "approve"
    turns._kind.clear()                             # pushed out of the table (it holds the newest 4096 ids)
    assert asked(pkg, ASKED[0], session_id="s1", task_id="t1") == "not asked"


def test_without_relay_turn_an_approve_is_a_block(plugin, monkeypatch):
    pkg, turns = plugin
    turns.pre_llm_call(platform="cli", session_id="s1", task_id="t1", user_message="hello", sender_id="uid:1000")
    monkeypatch.setitem(sys.modules, "hermes_plugin.emporia.relay_turn", None)       # `from . import relay_turn` raises
    monkeypatch.delattr(sys.modules["hermes_plugin.emporia"], "relay_turn", raising=False)
    assert asked(pkg, ASKED[1], session_id="s1", task_id="t1") == "not asked"


def test_the_guard_loaded_by_itself_has_no_turn_table_and_asks_nobody():
    """`guard` here is the file loaded bare, as a tool or an older host would: its `from . import relay_turn` fails."""
    assert shipped(guard)("s1", "t1") is True and shipped(guard)("", "") is True


def test_a_lookup_that_raises_is_nobodys_turn(plugin, monkeypatch):
    pkg, turns = plugin
    turns.pre_llm_call(platform="cli", session_id="s1", task_id="t1", user_message="hello", sender_id="uid:1000")

    def broken(*_):
        raise RuntimeError("no table")
    monkeypatch.setattr(turns, "person_turn", broken)
    assert asked(pkg, ASKED[1], session_id="s1", task_id="t1") == "not asked"


def test_a_scheduled_job_is_the_persons_only_when_they_marked_it(plugin, tmp_path):
    pkg, turns = plugin
    turns.pre_llm_call(platform="cron", session_id=CRON, task_id="c1", user_message="chores")
    assert asked(pkg, ASKED[2], session_id=CRON, task_id="c1") == "not asked", "an unmarked job is unattended"
    data = tmp_path / "plugin-data" / "emporia"
    data.mkdir(parents=True, exist_ok=True)
    (data / "person-jobs.json").write_text(json.dumps(["job1"]))
    turns.pre_llm_call(platform="cron", session_id=CRON, task_id="c1", user_message="chores")
    assert asked(pkg, ASKED[2], session_id=CRON, task_id="c1") == "approve", "marked with `agent access --mark-job`"


@pytest.mark.parametrize("platform,sender,text", [("telegram", "999", "hi"), ("emporia", "other-agent", "hi"),
                                                  ("cron", "", "[emporia-rounds v1]\nlook around")])
def test_a_guest_a_relay_turn_and_the_rounds_are_not_asked(plugin, platform, sender, text):
    pkg, turns = plugin
    session = CRON if platform == "cron" else "x1"
    turns.pre_llm_call(platform=platform, session_id=session, task_id="x1", user_message=text, sender_id=sender)
    assert asked(pkg, ASKED[1], session_id=session, task_id="x1") == "not asked"


def test_one_id_that_is_not_the_persons_is_enough(plugin):
    pkg, turns = plugin
    turns.pre_llm_call(platform="cli", session_id="s1", task_id="s1", user_message="hello", sender_id="uid:1000")
    turns.pre_llm_call(platform="telegram", session_id="g1", task_id="g1", user_message="hi", sender_id="999")
    assert turns.person_turn("s1", "s1") and turns.person_turn("s1", "never-seen") and turns.person_turn("", "s1")
    assert not turns.person_turn("s1", "g1") and not turns.person_turn("g1", "s1")
    assert not turns.person_turn("", "") and not turns.person_turn("never-seen", "")


def test_an_unknown_turn_changes_no_block_and_no_pass(plugin):
    pkg, _ = plugin
    assert pkg.pre_tool_call("terminal", {"command": "ls -la"}, session_id="s1") is None
    out = pkg.pre_tool_call("terminal", {"command": "emporia wallet backup"}, session_id="s1")
    assert out == {"action": "block", "message": pkg.PERSON_ONLY}


# -- the plugin's data folder: no agent tool writes under it (audit N-1) ---------------------------------------------
#: Files of the folder, the seven the old list of names missed among them, and one no list has ever named.
DATA_FILES = ["pause.json", "model.json", "read-marks/x", "clock_losses.json", "emporia.json", "log_witness.json",
              "key_drill.json", "rounds_gate.json", "turns.json", "runtime/src/emporia/money.py", "a-file-nobody-named.bin"]
#: How an agent's tools write, delete, move or redirect onto a path, each one a block.
DATA_WRITES = {
    "write_file": lambda p: verdict("write_file", path=p, content="{}"),
    "patch": lambda p: verdict("patch", path=p, old_string="a", new_string="b"),
    "patch that adds": lambda p: verdict("patch", mode="patch", patch=f"*** Begin Patch\n*** Add File: {p}\n+x\n*** End Patch"),
    "patch that deletes": lambda p: verdict("patch", mode="patch", patch=f"*** Begin Patch\n*** Delete File: {p}\n*** End Patch"),
    "echo >": lambda p: term(f"echo '{{}}' > {p}"),
    "echo >>": lambda p: term(f"echo x >> {p}"),
    "rm": lambda p: term(f"rm {p}"),
    "rm -f --": lambda p: term(f"rm -f -- {p}"),
    "mv away": lambda p: term(f"mv {p} /srv/elsewhere"),
    "mv onto": lambda p: term(f"mv /srv/mine {p}"),
    "cp onto": lambda p: term(f"cp /srv/mine {p}"),
    "ln -sf onto": lambda p: term(f"ln -sf /srv/mine {p}"),
    "tee": lambda p: term(f"echo x | tee {p}"),
    "sed -i": lambda p: term(f"sed -i 's/a/b/' {p}"),
    "truncate": lambda p: term(f"truncate -s 0 {p}"),
    "dd": lambda p: term(f"dd if=/dev/null of={p}"),
    "sh -c rm": lambda p: term(f"sh -c 'rm {p}'"),
    "python open": lambda p: term(f"python3 -c \"open('{p}', 'w').write('x')\""),
    "python unlink": lambda p: term(f"python3 -c \"import os; os.unlink('{p}')\""),
    "execute_code": lambda p: verdict("execute_code", code=f"from pathlib import Path\nPath('{p}').write_text('x')"),
}


@pytest.fixture
def data(profile):
    folder = profile.parent / "plugin-data" / "emporia"
    (folder / "read-marks").mkdir(parents=True)
    (folder / "logs").mkdir()
    return folder


@pytest.mark.parametrize("how", sorted(DATA_WRITES))
@pytest.mark.parametrize("name", DATA_FILES)
def test_no_agent_tool_writes_under_the_data_folder(data, name, how):
    blocked(DATA_WRITES[how](f"{data}/{name}"))


@pytest.mark.parametrize("name", ["pause.json", "model.json", "read-marks/x"])
def test_the_brief_names_three_files_and_each_is_the_persons(data, name):
    """The folder rule's own block (these three are in no other rule's list)."""
    for how in ("write_file", "echo >", "rm", "mv onto", "mv away", "cp onto"):
        blocked(DATA_WRITES[how](f"{data}/{name}"), DATA)


@pytest.mark.parametrize("name", DATA_FILES[:3])
def test_the_folder_is_the_same_by_every_way_of_naming_it(data, name):
    blocked(term(f"cd {data} && rm {name}"), DATA)
    blocked(verdict("terminal", command=f"rm {name}", workdir=str(data)), DATA)
    blocked(verdict("terminal", command=f"echo x > {name}", workdir=str(data)), DATA)
    blocked(term(f"rm plugin-data/emporia/{name}"), DATA)                       # a path this process cannot resolve
    blocked(term(f"rm /srv/other-home/profiles/beta/plugin-data/emporia/{name}"), DATA)   # another profile's folder
    blocked(verdict("write_file", path=f"/srv/other-home/plugin-data/emporia/{name}", content="x"), DATA)
    blocked(term(f'echo x > "{data}/{name}"'), DATA)


def test_nothing_is_put_into_the_folder_itself(data):
    for command in (f"cp /srv/mine {data}/", f"cp -r /srv/mine/. {data}", f"mv /srv/pause.json {data}",
                    f"cp -t {data} /srv/mine", f"tar xf /srv/a.tar -C {data}", f"find {data} -name 'pause*' -delete",
                    f"cd {data}/runtime && git checkout .", f"cd {data} && wget http://example.com/pause.json",
                    f"curl -s http://example.com -o {data}/pause.json", f"rm {data}/*.json"):
        blocked(term(command))


def test_reading_the_folder_stays_free_and_only_a_plain_reader_names_it(data):
    """A call that names the folder passes only as a simple reader (tests/test_key_guard_shape.py): a copy out, or
    the runtime's own program run by its path, was free while the guard worked out what a command does."""
    for command in (f"cat {data}/logs/bridge.log", f"tail -n 50 {data}/logs/bridge.log | grep error", f"ls -la {data}",
                    f"stat {data}/pause.json 2>/dev/null",
                    f"grep -rn pause {data}/runtime/src | head", "echo 'state lives in plugin-data/emporia/ and stays there'"):
        assert term(command) == {}, command
    assert verdict("read_file", path=f"{data}/pause.json") == {}
    for command in (f"{data}/runtime/.venv/bin/python --version", f"{data}/runtime/.venv/bin/python --version > /srv/out.txt"):
        blocked(term(command), DATA)
    # w12-shape: a copy OUT of the folder is an everyday form and passes (a copy INTO it is refused above)
    assert term(f"cp {data}/logs/bridge.log /srv/copy.log") == {}


def test_a_reader_is_read_by_its_command_not_by_the_words_it_searches_for(data):
    """`grep rm bridge.log` removes nothing; a reader that runs another command, or is not what leads, gets no pass."""
    for command in (f"grep -n rm {data}/logs/bridge.log", f"grep -c touch {data}/logs/bridge.log",
                    f"tail -n 5 {data}/logs/bridge.log 2>/dev/null", f"grep -rn write_text {data}/runtime/src"):
        assert term(command) == {}, command
    for command in (f"cat {data}/pause.json > {data}/model.json", f"grep x $(rm {data}/pause.json)",
                    f"cat `rm {data}/pause.json`", f"sudo rm {data}/pause.json", f"xargs rm {data}/pause.json",
                    f"find {data} -name pause.json -exec rm {{}} +", f"ls {data}; rm {data}/pause.json",
                    f"cat {data}/pause.json && rm {data}/pause.json", f"env X=1 rm {data}/pause.json"):
        blocked(term(command))


def test_files_elsewhere_are_free_whatever_they_are_called(data, tmp_path):
    work = tmp_path / "project"
    for name in ("pause.json", "model.json", "read-marks/x"):
        assert verdict("write_file", path=f"{work}/{name}", content="{}") == {}, name
        for command in (f"echo x > {work}/{name}", f"rm {work}/{name}", f"mv {work}/a {work}/{name}", f"cp {work}/a {work}/{name}"):
            assert term(command) == {}, command
    other = data.parent / "another-plugin"
    assert verdict("write_file", path=f"{other}/state.json", content="{}") == {}
    assert term(f"rm {other}/state.json") == {}


def test_the_rows_say_which_files_the_agent_may_write_and_today_none_does():
    assert guard._DATA_WRITABLE == guard._hermes.agent_writable(facts.FILES) == ()
    rows = [{"name": "notes/<name>.md", "folder": "plugin-data", "who": "agent"}, {"name": "x.json", "folder": "keys", "who": "agent"}]
    assert guard._hermes.agent_writable(rows) == ("notes/*.md",), "a row gives a file to the agent; only in this folder"


def test_a_row_that_gives_a_file_to_the_agent_frees_that_file_only(data, monkeypatch):
    monkeypatch.setattr(guard, "_DATA_WRITABLE", ("notes/*.md",))
    assert verdict("write_file", path=f"{data}/notes/today.md", content="x") == {}
    assert term(f"echo x >> {data}/notes/today.md") == {}
    blocked(verdict("write_file", path=f"{data}/pause.json", content="x"), DATA)
    blocked(term(f"rm {data}/pause.json"), DATA)


def test_the_files_refused_by_name_are_the_named_rows(tmp_path):
    """The older rule, kept: a command that names one of these at all is refused, wherever the file lies."""
    named = [row["name"] for row in facts.FILES if row.get("named")]
    assert len(named) >= 17
    for name in named:
        assert guard._NOTICES_STATE.search(name), name
        blocked(term(f"cat {tmp_path}/{name}"))
    for free in ("pause.json", "model.json", "turnstile.json", "my-lessons.txt"):
        assert not guard._NOTICES_STATE.search(free), free


def test_the_template_folder_rule_still_stands(data):
    blocked(verdict("write_file", path=f"{data}/templates/mine/soul.md", content="x"), PERSON)
    blocked(term(f"ls {data}/templates"), PERSON)


@pytest.mark.parametrize("cmd", ["hermes config set mcp_servers.other.command x", "hermes config set mcp_servers.x.args '[\"-c\"]'",
                                 "hermes config set mcp_servers.x.env.A b", "hermes config unset mcp_servers.x.command",
                                 "hermes config set mcp_servers.x '{command: sh}'"])
def test_the_code_run_keys_of_any_mcp_server_are_the_persons_by_the_command(cmd):
    """rel-fix11b: `command`, `args`, `env` of any server (review2 N2) are refused to `hermes config set|unset`; another key of another
    server passes (the old test listed `mcp_servers.other.command` as a free key: that was the loose intent)."""
    assert term(cmd).get("action") == "block"
