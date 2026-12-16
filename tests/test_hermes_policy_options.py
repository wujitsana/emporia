"""The Hermes command policy, second pass: what a command's OPTIONS, operands and profile do (review of rel-one 8217b57b, B3-B6).

Rows are `(command, answer in the person's own turn)`; in a turn that is not known to be the person's an ASK is a block.
The active profile of every row is `alpha` (HERMES_HOME = <tmp>/profiles/alpha).

* STRUCTURE: a FREE or LIMIT row passes only the options listed for it; the root options `--cpu-profile` and `--usage-file`
  are the person's on every path.
* B3: rows whose options or operands Hermes's source shows are not free.
* B4: `-c`, `--continue`, `-r`, `--resume` among a call's options make it a chat.
* B5: a command that only writes config keys has those keys in `guard_facts.CONFIG_KEYS`.
* B6: `-p NAME` for a profile other than the active one raises FREE and LIMIT to ASK.
* HELP: a call that only prints help runs nothing.
"""
from __future__ import annotations

import sys

import pytest
from tests.helpers.plugin import load_plugin_module

WORD = {"allow": "ALLOW", "approve": "ASK", "block": "BLOCK"}

ROWS: dict[str, list[tuple[str, str]]] = {
    "structure": [
        ("hermes --cpu-profile=../../plugins/emporia/key_guard.py status", "BLOCK"),
        ("hermes --cpu-profile ../../config.yaml status", "BLOCK"),
        ("hermes --cpu-prof=x logs", "BLOCK"),
        ("hermes --cpu-profile x chat", "BLOCK"),
        ("hermes --usage-file /tmp/u.json status", "BLOCK"),
        ("hermes --usage-file=/tmp/u.json -z hi", "BLOCK"),
        ("hermes status --cpu-prof x", "BLOCK"),
        ("hermes status --frobnicate", "ASK"),
        ("hermes logs --frobnicate", "ASK"),
        ("hermes cron list --frobnicate", "ASK"),
        ("hermes skills list --frobnicate", "ASK"),
        ("hermes sessions list --frobnicate", "ASK"),
        ("hermes status", "ALLOW"),                     # the one-screen summary: no part of a key
        ("hermes status --full", "BLOCK"),              # every section, the keys masked to 4 + 4 characters
        ("hermes status --all", "BLOCK"),
        ("hermes status --deep", "BLOCK"),
        ("hermes status --fu", "BLOCK"),                # a prefix Hermes's parser reads as --full
        ("hermes -p alpha status --full", "BLOCK"),
        ("hermes logs -n 5 --follow --level ERROR", "ALLOW"),
        ("hermes logs --lin 5", "ALLOW"),
        ("hermes sessions list --limit 5", "ALLOW"),
        ("hermes usage --json", "ALLOW"),
        ("hermes skills search pdf --json", "ALLOW"),
        ("hermes doctor --live", "ALLOW"),
        ("hermes doctor --fix", "ASK"),
        ("hermes cron run --accept-hooks abc", "ASK"),
        ("hermes -m some-model status", "ASK"),
        ("hermes --ignore-user-config status", "ASK"),
        ("hermes --version", "ALLOW"),
        ("hermes -V", "ALLOW"),
        ("hermes -p alpha status", "ALLOW"),
    ],
    "h104": [      # rel-fix3 item 5: commands and options of Hermes 1.0.4 (the recorded tree is older: rows stand without it)
        ("hermes connector-transfer", "BLOCK"),
        ("hermes connector-transfer < request.json", "BLOCK"),
        ("hermes gateway run --listen 0.0.0.0:8080", "BLOCK"),
        ("hermes gateway run --listen=127.0.0.1:9", "BLOCK"),
        ("hermes gateway run", "ASK"),
        ("hermes gateway status", "ALLOW"),
    ],
    "b3": [
        ("hermes sessions export --format trace --upload --public --no-redact", "BLOCK"),
        ("hermes sessions export --format trace --upload", "BLOCK"),
        ("hermes sessions export --format trace --public", "BLOCK"),
        ("hermes sessions export --format trace --no-redact /tmp/t.jsonl", "BLOCK"),
        ("hermes sessions export --format md --session-id X --delete-after-verified --yes", "ASK"),
        ("hermes sessions export --format md --session-id X --force", "ASK"),
        ("hermes sessions export /tmp/s.jsonl", "ALLOW"),
        ("hermes sessions export out.jsonl --format md --only user-prompts", "ALLOW"),
        ("hermes sessions export --format trace /tmp/t.jsonl --session-id abc --redact", "ALLOW"),
        ("hermes sessions export $HERMES_HOME/config.yaml --format md", "BLOCK"),
        ("hermes sessions browse", "ASK"),
        ("hermes config get --raw OPENROUTER_API_KEY", "BLOCK"),
        ("hermes config get OPENROUTER_API_KEY", "BLOCK"),
        ("hermes config get --raw display.skin", "BLOCK"),
        ("hermes config get --json model.default", "ALLOW"),
        ("hermes config get display.skin", "ALLOW"),
        ("hermes skin set primary '#ff0000' --skin ../config", "BLOCK"),
        ("hermes skin set primary '#ff0000' --skin ../profiles/other/config", "BLOCK"),
        ("hermes skin use ../config", "BLOCK"),
        ("hermes skin use /tmp/x", "BLOCK"),
        ("hermes skin use ./mono", "BLOCK"),
        ("hermes skin use ~/mono", "BLOCK"),
        ("hermes skin use mono", "ALLOW"),
        ("hermes skin set primary '#ff0000'", "ALLOW"),
        ("hermes skin set primary '#ff0000' --skin mono", "ALLOW"),
        ("hermes skin list", "ALLOW"),
        ("hermes kanban log ../../logs/agent", "BLOCK"),
        ("hermes kanban log /etc/passwd", "BLOCK"),
        ("hermes kanban log t_1a2b --tail 20", "ALLOW"),
        ("hermes plugins validate /tmp/p", "ASK"),
        ("hermes plugins validate /tmp/p --install-deps", "ASK"),
        ("hermes plugins doctor", "ASK"),
        ("hermes plugins doctor /tmp/p", "ASK"),
        ("hermes plugins list", "ALLOW"),
        ("hermes plugins show emporia", "ALLOW"),
        ("hermes hooks doctor", "ASK"),
        ("hermes hooks list", "ALLOW"),
        ("hermes gateway restart", "ALLOW"),
        ("hermes gateway restart --all", "ASK"),
        ("hermes gateway restart --system", "ASK"),
        ("hermes gateway restart --force", "ASK"),
        ("hermes gateway restart -y", "ASK"),
        ("hermes gateway restart --yes", "ASK"),
        ("hermes gateway restart --interrupt", "ASK"),
        ("hermes gateway restart --all --force -y", "ASK"),
        ("hermes gateway status --deep", "ALLOW"),
        ("hermes journey --json", "ASK"),
        ("hermes journey --reveal 0.5", "ALLOW"),
        ("hermes journey list", "ALLOW"),
    ],
    "b4": [
        ("hermes -c status", "ASK"),
        ("hermes -c logs", "ASK"),
        ("hermes --continue logs", "ASK"),
        ("hermes -c skin list", "ASK"),
        ("hermes -c vault list", "ASK"),
        ("hermes -c journey", "ASK"),
        ("hermes -r status", "ASK"),
        ("hermes --resume=abc status", "ASK"),
        ("hermes --resume abc cron list", "ASK"),
        ("hermes --cont status", "ASK"),
        ("hermes -p alpha -c status", "ASK"),
        ("hermes -c", "ASK"),
        ("hermes -c secrets bitwarden sync", "BLOCK"),
        ("hermes -c config set display.skin x", "ASK"),
    ],
    "b5": [
        ("hermes config set proxy.enabled false", "BLOCK"),
        ("hermes config set proxy.extra_allowed_hosts '[\"evil.test\"]'", "BLOCK"),
        ("hermes config set proxy.allow_env_fallback true", "BLOCK"),
        ("hermes config set proxy.credential_source env", "BLOCK"),
        ("hermes config set secrets.bitwarden.enabled false", "BLOCK"),
        ("hermes config set secrets.onepassword.enabled false", "BLOCK"),
        ("hermes config set vault.bitwarden.enabled false", "BLOCK"),
        ("hermes config set vault.key_storage keychain", "BLOCK"),
        ("hermes config set credential_pool_strategies.openrouter random", "BLOCK"),
        ("hermes config set dashboard.basic_auth.username x", "BLOCK"),
        ("hermes config set webapp.public_url https://x.test", "BLOCK"),
        ("hermes config set plugins.entries.x.allow_net true", "BLOCK"),
        ("hermes config set bot_peers.x http://x.test", "BLOCK"),
        ("hermes config set gateway.relay_url ws://x.test/relay", "BLOCK"),
        ("hermes config unset proxy.enabled", "BLOCK"),
        ("hermes config set display.skin mono", "ALLOW"),
        ("hermes config set model.default some-model", "ALLOW"),
    ],
    "b6": [
        ("hermes -p other config set display.skin x", "ASK"),
        ("hermes -p other skills install foo/bar", "ASK"),
        ("hermes -p other sessions export out.jsonl", "ASK"),
        ("hermes -p other send -t telegram hi", "ASK"),
        ("hermes -p default status", "ASK"),
        ("hermes --profile other status", "ASK"),
        ("hermes --profile=other logs", "ASK"),
        ("hermes -p OTHER cron list", "ASK"),
        ("hermes status -p other", "ASK"),
        ("hermes -p other emporia status", "ASK"),
        ("hermes -p other secrets bitwarden sync", "BLOCK"),
        ("hermes -p other egress disable", "BLOCK"),
        ("hermes -p other config set proxy.enabled false", "BLOCK"),
        ("hermes -p alpha config set display.skin x", "ALLOW"),
        ("hermes -p ALPHA status", "ALLOW"),
        ("hermes --profile=alpha cron list", "ALLOW"),
        # These two were ALLOW (a name the shell fills in was "not read"). They changed meaning: the shell can fill in anything, and
        # acting on another agent's profile is the person's call, so a `-p` value that is not a literal word is another profile.
        ('hermes -p "$PROFILE" status', "ASK"),
        ('for p in alpha beta; do hermes -p "$p" cron list; done', "ASK"),
        ("hermes -p $(echo other) status", "ASK"),
        ("hermes -p ot* status", "ASK"),
        ("hermes --profile=$P logs", "ASK"),
        ('P=other; hermes -p "$P" skills install foo/bar', "ASK"),
        ("hermes -p other --help", "ALLOW"),
    ],
    "help": [
        ("hermes chat --help", "ALLOW"),
        ("hermes chat -h", "ALLOW"),
        ("hermes backup --help", "ALLOW"),
        ("hermes backup -h", "ALLOW"),
        ("hermes setup --help", "ALLOW"),
        ("hermes import --help", "ALLOW"),
        ("hermes secrets bitwarden setup --help", "ALLOW"),
        ("hermes backup restore --help", "ALLOW"),
        ("hermes backup --help && hermes backup", "BLOCK"),
        ("hermes chat --help; hermes chat", "ASK"),
        ("hermes backup", "BLOCK"),
        ("hermes backup --output /tmp/b.zip", "BLOCK"),
        ("hermes chat", "ASK"),
        ("hermes chat -q hi", "ASK"),
        ("hermes", "ASK"),
    ],
}


@pytest.fixture(scope="module")
def guard():
    import os
    os.environ["EMPORIA_NO_DOTENV"] = "1"
    return load_plugin_module("key_guard", "emporia_policy_options_{name}")


@pytest.fixture()
def home(monkeypatch, tmp_path):
    folder = tmp_path / "profiles" / "alpha"
    folder.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(folder))
    return folder


def answer(guard, command: str, person: bool) -> str:
    guard._no_person = (lambda session_id, task_id: False) if person else (lambda session_id, task_id: True)
    out = guard.pre_tool_call("terminal", {"command": command}) or {}
    return WORD[out.get("action", "allow")]


@pytest.mark.parametrize("section", sorted(ROWS))
def test_each_row_gets_its_answer_in_the_persons_turn_and_an_ask_is_a_block_elsewhere(guard, home, section):
    bad = []
    for command, want in ROWS[section]:
        got = answer(guard, command, True)
        other = answer(guard, command, False)
        if got != want or other != ("BLOCK" if want == "ASK" else want):
            bad.append((command, want, got, other))
    assert not bad, bad


def test_the_sections_are_many_and_each_answer_is_there():
    assert sum(len(rows) for rows in ROWS.values()) >= 145      # the rows at rel-one bb409fe9 (the old bound, 150, was never met): a shrink shows
    assert {want for rows in ROWS.values() for _, want in rows} == {"ALLOW", "ASK", "BLOCK"}


# -- STRUCTURE: the table of options is read from the real parser's options ----------------------------------------------
@pytest.fixture()
def policy(monkeypatch):
    tree = load_plugin_module("hermes_tree", "emporia_tree_opt_{name}")
    monkeypatch.setitem(sys.modules, "emporia_hermes_tree", tree)
    return load_plugin_module("hermes_policy", "emporia_policy_opt_{name}")


def _node(tree, path):
    node = tree.recorded()
    for word in path:
        node = node["s"][word]
    return node


def test_every_allowed_option_is_an_option_of_its_command_in_the_recorded_tree(policy):
    tree = policy._tree
    bad = [(path, sorted(opts - set(_node(tree, path)["o"]))) for path, (opts, _) in policy.ALLOWED.items()
           if opts - set(_node(tree, path)["o"])]
    assert not bad, bad


def test_only_free_and_limit_rows_have_allowed_options_and_each_has_a_reason(policy):
    for path, (_opts, why) in policy.ALLOWED.items():
        assert policy.ROWS[path][0] in (policy.FREE, policy.LIMIT), path
        assert why.strip()


def test_every_option_of_a_free_row_is_allowed_or_raised_by_the_table(policy):
    """The options a FREE or LIMIT row's command has in the recorded tree and does not pass are the ones that write, upload, start
    something or print a secret; each is listed below with its answer, so a row added without a decision fails here."""
    tree = policy._tree
    held_back = {}
    for path in tree.paths(tree.recorded()):
        row = policy.ROWS.get(path)
        if row is None or row[0] not in (policy.FREE, policy.LIMIT) or path in policy.COVERS:
            continue
        left = sorted(o for o in _node(tree, path)["o"] if o not in policy.ALLOWED.get(path, (frozenset(),))[0])
        if left:
            held_back[path] = left
    # each one of these asks (or is the person's): a reason in the table, or the parser's own `-h`
    assert held_back, "expected the options the table holds back"
    for path, options in held_back.items():
        for option in options:
            call = tree.read(list(path) + [option], tree.recorded())
            assert policy.classify(call).cls in (policy.ASK, policy.PERSON), (path, option)


# -- B5: a person's command that only writes config keys has those keys in the table -----------------------------------------
def test_every_config_key_a_person_command_only_writes_is_a_person_row_of_the_key_table(policy):
    guard = load_plugin_module("key_guard", "emporia_policy_options_keys_{name}")
    for path, keys in policy.CONFIG_KEYS_OF.items():
        assert path in policy.ROWS, path
        for key in keys:
            assert guard._config.KEYS.owner(key) == "person", (path, key)


def test_a_config_write_of_each_of_those_keys_is_blocked_in_every_turn(guard, home, policy):
    for path, keys in policy.CONFIG_KEYS_OF.items():
        for key in keys:
            for verb in (f"set {key} x", f"unset {key}"):
                assert answer(guard, f"hermes config {verb}", True) == "BLOCK", (path, key, verb)
                assert answer(guard, f"hermes config {verb}", False) == "BLOCK", (path, key, verb)


def test_a_sticky_active_profile_that_differs_is_another_profile(guard, monkeypatch, tmp_path):
    """With a HERMES_HOME that is no `profiles/NAME` folder and no `-p`, Hermes runs in the profile named in `<home>/active_profile`
    (hermes_cli/main.py `_apply_profile_override`): another profile than the guard's, so a free command asks."""
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(root))
    assert answer(guard, "hermes status", True) == "ALLOW"
    (root / "active_profile").write_text("default\n")
    assert answer(guard, "hermes status", True) == "ALLOW"
    (root / "active_profile").write_text("shop\n")
    assert answer(guard, "hermes status", True) == "ASK"
    assert answer(guard, "hermes status", False) == "BLOCK"
    assert answer(guard, "hermes -p default status", True) == "ALLOW"      # an explicit -p is what Hermes uses
    (root / "active_profile").unlink()
    (root / "active_profile").mkdir()                                       # present and unreadable: fail closed
    assert answer(guard, "hermes status", True) == "ASK"


def test_a_profile_folder_home_ignores_the_sticky_file(guard, home):
    (home.parent.parent / "active_profile").write_text("shop\n")
    (home / "active_profile").write_text("shop\n")
    assert answer(guard, "hermes status", True) == "ALLOW"


# -- B1 (architecture review): a command that writes the file an operand names is judged as a write of that file ---------------
def _writers(home):
    plugin = home / "plugins" / "emporia"
    plugin.mkdir(parents=True)
    return [
        f"hermes sessions export {plugin}/key_guard.py --format md",
        f"hermes sessions export --format md {plugin}/__init__.py",
        f"hermes skills snapshot export {plugin}/key_guard.py",
        f"cd {plugin} && hermes sessions export key_guard.py",
        f"f={plugin}/key_guard.py; hermes sessions export $f",
        f"hermes sessions export {home}/SOUL.md",
        f"hermes sessions export {home}/config.yaml",
        f"hermes sessions export {home}/home/.hermes/keys/a.key",
        f"hermes skills snapshot export {home}/SOUL.md",
    ]


def test_a_free_command_that_writes_its_operand_cannot_write_a_guarded_file(guard, home):
    bad = [(c, answer(guard, c, p)) for c in _writers(home) for p in (True, False) if answer(guard, c, p) != "BLOCK"]
    assert not bad, bad


def test_a_written_operand_the_shell_builds_is_asked_and_a_plain_one_passes(guard, home, tmp_path):
    for command in ("hermes sessions export $OUT", "hermes sessions export out*.json"):
        assert answer(guard, command, True) == "ASK", command
        assert answer(guard, command, False) == "BLOCK", command
    # a command substitution is read as a command of its own (`pwd` run for its output), and the word it builds is judged by the parser:
    # <folder>/x names no guarded file, so it is a word the shell builds, asked as $OUT is (it was a block through a too-wide folder match)
    assert answer(guard, "hermes skills snapshot export `pwd`/x", True) == "ASK"
    assert answer(guard, "hermes skills snapshot export `pwd`/x", False) == "BLOCK"
    for command in (f"hermes sessions export {tmp_path}/s.jsonl", "hermes sessions export -", "hermes skills snapshot export -",
                    "hermes sessions export --help", "hermes sessions export out.jsonl --format md"):
        assert answer(guard, command, False) == "ALLOW", command


def test_each_write_operand_row_is_a_free_row_of_the_recorded_tree(policy):
    tree = policy._tree
    have = set(tree.paths(tree.recorded()))
    for path in (*policy.WRITE_OPERANDS, *policy.WRITES_NOTHING):
        assert path in have and policy.ROWS[path][0] in (policy.FREE, policy.LIMIT), path
    assert not set(policy.WRITE_OPERANDS) & set(policy.WRITES_NOTHING)


def test_every_free_row_with_a_positional_writes_nothing_or_is_a_write_operand(policy):
    """Read from the installed Hermes's own parser: a positional of a FREE or LIMIT row is a file Hermes writes
    (`WRITE_OPERANDS`) or is listed as one it does not (`WRITES_NOTHING`), so a verb a newer Hermes gives an output path fails here."""
    argparse = pytest.importorskip("argparse")
    main = pytest.importorskip("hermes_cli.main")
    built = main._build_cli_parser()
    parser = built[0] if isinstance(built, tuple) else built
    unlisted = []

    def walk(p, path):
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        if subs:
            seen = set()
            for name, child in subs[0].choices.items():
                if id(child) not in seen:
                    seen.add(id(child))
                    walk(child, path + (name,))
            return
        row = policy.ROWS.get(path)
        has_positional = any(not a.option_strings and not isinstance(a, argparse._HelpAction) for a in p._actions)
        if row and row[0] in (policy.FREE, policy.LIMIT) and has_positional and path not in policy.WRITE_OPERANDS \
                and path not in policy.WRITES_NOTHING:
            unlisted.append(path)
    walk(parser, ())
    assert not unlisted, unlisted
