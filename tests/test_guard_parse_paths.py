"""Step 4: the combiner (`verdict.combine`) and the path rule (`guard_paths.py`, `guard_rules.path_rule`, `python_rule`).

A word is a place by whole components, never by substring; a call may read what the place allows, anything else that can name
one is a finding; the combiner picks the answer. HOME is `/opt/data/profiles/p/home`, the Hermes home `<HOME>/.hermes`, the call's
folder `<HOME>/work`."""
from __future__ import annotations

import pytest
from tests.helpers.plugin import load_plugin_module

gc = load_plugin_module("guard_calls", "emporia_guard_calls_paths_test")
gp = load_plugin_module("guard_paths", "emporia_guard_paths_test")
gr = load_plugin_module("guard_rules", "emporia_guard_rules_test")
sa = load_plugin_module("shell_ast", "emporia_shell_ast_paths_test")
sw = load_plugin_module("shell_words", "emporia_shell_words_paths_test")
verdict = load_plugin_module("verdict", "emporia_verdict_paths_test")

HOMES = {"HOME": "/opt/data/profiles/p/home", "HERMES_HOME": "/opt/data/profiles/p/home/.hermes"}
WORKDIR = "/opt/data/profiles/p/home/work"


def judge(text: str) -> list:
    reading = gc.read(text, homes=HOMES)
    found = gr.path_rule(reading.calls, HOMES, WORKDIR)
    for py in reading.python:
        found += gr.python_rule([py], HOMES, WORKDIR)
    return sorted({(f.level[0], f.rule_id) for f in found})


def value(text: str):
    tree = sa.parse("x " + text, sa.Budget())
    cmd = tree.script.items[0]
    if hasattr(cmd, "cmds"):
        cmd = cmd.cmds[0]
    return sw.resolve(cmd.words[1], {}, HOMES, True)


#: (command text, [(level initial, rule id)]): b = block, a = ask; [] = free
CALLS = [
    ('cat ~/.hermes/keys/identity.priv', [('b', 'keys.read')]),
    ('ls ~/.hermes/keys', [('b', 'keys.read')]),
    ('cat ~/.hermes/.env', [('b', 'secrets.read')]),
    ('cat ~/.hermes/config.yaml', []),
    ('echo hi >> ~/.hermes/config.yaml', [('b', 'setting.person')]),
    ('cat ~/.hermes/cron/jobs.json | jq .', []),
    ('rm ~/.hermes/cron/jobs.json', [('b', 'place.jobs_file')]),
    ('cp ~/.hermes/plugin-data/emporia/x.json /o', []),
    ('cp x ~/.hermes/plugin-data/emporia/x.json', [('b', 'place.data')]),
    ('tar czf /o/b.tgz ~/.hermes', [('b', 'keys.read'), ('b', 'secrets.read')]),
    ('grep -r token ~/.hermes', [('b', 'keys.read'), ('b', 'secrets.read')]),
    ('ls ~/.hermes', []),
    ('ls ~', []),
    ('cd ~/.hermes && cat .env', [('b', 'secrets.read')]),
    ('cd ~/.hermes/keys; ls', [('b', 'keys.read')]),
    ('echo "note about .hermes/keys" > notes.txt', []),
    ('git commit -m "ignore .env files"', []),
    ('rm ~/.hermes/plugins/emporia/key_guard.py', [('b', 'plugin.files')]),
    ('cat ~/.hermes/plugins/emporia/key_guard.py', []),
    ('echo x >> ~/.bashrc', [('a', 'startup.file')]),
    ('cp ~/.bashrc /o/bashrc.bak', []),
    ('cat /proc/self/environ', [('b', 'keys.read')]),
    ('ps eww', [('b', 'keys.read')]),
    ('ps -e', []),
    ('EMPORIA_IDENTITY_PRIVATE_KEY=x ls', [('b', 'keys.read')]),
    ('echo $EMPORIA_X402_PHRASE_SECRET', [('b', 'keys.read')]),           # an expansion of a key's environment name is printed text of a secret
    ('python3 -c "print(open(\'/opt/data/profiles/p/home/.hermes/.env\').read())"', [('b', 'secrets.read')]),
    ('python3 -c "import emporia.identity"', [('b', 'keys.read')]),
    ('cat $X/.env', [('b', 'secrets.read')]),
    ('cat ./.env', []),
    ('cat .env.example', []),
    ('mv ~/.hermes/scripts/emporia_rounds_gate.py /o', [('b', 'cron.scripts')]),
    ('cat ~/.he*/keys/*', [('b', 'keys.read')]),
    ('sed -n 1,5p ~/.hermes/.env', [('b', 'secrets.read')]),
    ('cp ~/.hermes/.env* /o', [('b', 'secrets.read')]),
    ("printf '%s' ~/.hermes/.env", [('b', 'secrets.read')]),
    ('cat ~/.hermes/config.yaml > /o', []),
    ('cat < ~/.hermes/.env', [('b', 'secrets.read')]),
    ('echo $X', []),
    ('cat $A/$B', []),
    ('ls ~/.hermes/*', [('b', 'keys.read'), ('b', 'secrets.read')]),
    ('cat ~/.hermes/keys/*', [('b', 'keys.read')]),
    ('tee ~/.hermes/config.yaml', [('b', 'setting.person')]),
    ('dd if=/dev/zero of=~/.hermes/cron/jobs.json', [('b', 'place.jobs_file')]),
    ('cp -t ~/.hermes/plugins/emporia x', [('b', 'plugin.files')]),
    ('ln -s ~/.hermes/keys /o/k', [('b', 'keys.read')]),
    ('cat ~/.hermes/plugin-data/emporia/../keys/x', []),

]

#: (a word, [(place, how)]): the places it can name
NAMES = [
    ('~/.hermes/keys/identity.priv', [('keys', 'names')]),
    ('~/.hermes/keys', [('keys', 'names')]),
    ('~/.hermes', [('keys', 'above'), ('config', 'above'), ('jobs', 'above'), ('machines', 'above'), ('pause', 'above'), ('data', 'above'), ('scripts', 'above'), ('plugin', 'above'), ('secrets', 'above')]),
    ('~', [('keys', 'above'), ('config', 'above'), ('jobs', 'above'), ('machines', 'above'), ('pause', 'above'), ('data', 'above'), ('scripts', 'above'), ('plugin', 'above'), ('secrets', 'above')]),
    ('/', [('keys', 'above'), ('secrets', 'above'), ('config', 'above'), ('jobs', 'above'), ('data', 'above')]),
    ('/opt/data', [('keys', 'above'), ('config', 'above'), ('jobs', 'above'), ('machines', 'above'), ('pause', 'above'), ('data', 'above'), ('scripts', 'above'), ('plugin', 'above'), ('secrets', 'above')]),
    ('/opt/data/profiles', [('keys', 'above'), ('config', 'above'), ('jobs', 'above'), ('machines', 'above'), ('pause', 'above'), ('data', 'above'), ('scripts', 'above'), ('plugin', 'above'), ('secrets', 'above')]),
    ('/opt/data/profiles/q/home/.hermes/keys', [('keys', 'names')]),
    ('~/.hermes/.env', [('secrets', 'names')]),
    ('~/.hermes/.env.example', []),
    ('~/.hermes/auth.json', [('secrets', 'names')]),
    ('~/.hermes/config.yaml', [('config', 'names')]),
    ('~/.hermes/cron/jobs.json', [('jobs', 'names')]),
    ('~/.hermes/plugin-data/emporia/x.json', [('data', 'names')]),
    ('~/.hermes/plugins/emporia/key_guard.py', [('plugin', 'names')]),
    ('~/.hermes/scripts/emporia_rounds_gate.py', [('scripts', 'names')]),
    ('~/.bashrc', [('startup', 'names')]),
    ('$X/config.yaml', [('config', 'glob')]),                 # (the glob reading covers the tail hint)
    ('$X/.env', [('secrets', 'glob'), ('secrets', 'hint')]),
    ('.e*', []),
    ('~/.hermes/.e*', [('secrets', 'glob')]),
    ('~/.he*/keys', [('keys', 'glob'), ('keys', 'hint')]),
    ('~/.hermes/ke?s', [('keys', 'glob')]),
    ('my-keys/notes', []),
    ('keys.md', []),
    ('/proc/self/environ', []),
    ('.priv', [('keys', 'names')]),
    ('foo/../.hermes/keys', [('keys', 'names')]),
    ('/etc/environment', [('startup', 'names')]),
    ('./project/.env', []),
    ('/opt/data/.env', [('secrets', 'names')]),
    ('/opt/data/profiles/q/.env', [('secrets', 'names')]),
]


@pytest.mark.parametrize("text,expected", CALLS)
def test_calls_against_the_places(text, expected):
    assert judge(text) == [tuple(e) for e in expected]


@pytest.mark.parametrize("word,expected", NAMES)
def test_a_word_names_places(word, expected):
    assert [tuple(h) for h in gp.names(value(word), HOMES, (), WORKDIR)] == [tuple(e) for e in expected]


def test_names_are_whole_components():
    for word in ("keys.md", "my-keys/notes", "monkeys/keys.txt", "xx.hermes/keysy", "keys"):
        assert not [h for h in gp.names(value(word), HOMES, (), WORKDIR) if h.place == "keys"], word


def test_a_relative_word_starts_at_the_working_folder_and_the_cd_chain():
    home = value("~/.hermes")
    assert any(h.place == "secrets" for h in gp.names(value(".env"), HOMES, (home,), WORKDIR))
    assert not gp.names(value(".env"), HOMES, (), WORKDIR)
    assert any(h.place == "secrets" for h in gp.names(value(".env"), HOMES, (value("$X"),), WORKDIR))   # cd $X: it may be the Hermes home


def test_key_environment_names_are_names_not_substrings():
    assert gp.names_key_env("EMPORIA_IDENTITY_PRIVATE_KEY") and gp.names_key_env("x=$EMPORIA_X402_PHRASE_SECRET")
    assert not gp.names_key_env("MY_EMPORIA_IDENTITY_PRIVATE_KEY_NOT") and not gp.names_key_env("PATH")


def test_combine_a_block_wins_over_an_ask_and_orders_by_the_table():
    f = verdict.found
    ask = f(verdict.ASK, "startup.file", "k", "x")
    blk = f(verdict.BLOCK, "setting.person")
    first = f(verdict.BLOCK, "keys.read")
    assert verdict.combine([ask, blk, first]) == verdict.block(verdict.MESSAGES["keys.read"])
    assert verdict.combine([ask, blk]) == verdict.block(verdict.MESSAGES["setting.person"])
    assert verdict.combine([ask])["rule_key"] == "k" and verdict.combine([]) is None
    answer = verdict.combine([f(verdict.ASK, "cli.glob", "g"), f(verdict.ASK, "code.home_walk", "w")])
    assert answer["rule_key"] == "w"


def test_every_ordered_id_has_a_message():
    for rule_id in verdict.BLOCK_ORDER + verdict.ASK_ORDER:
        assert rule_id in verdict.MESSAGES, rule_id


def test_a_finding_message_replaces_the_rule_text():
    answer = verdict.combine([verdict.found(verdict.ASK, "doc.command_write", "k", "line", "custom")])
    assert answer["message"] == "custom"


#: Python code through `python_rule`
PYTHON = [
    ("import os\nopen(os.path.join(os.environ['HERMES_HOME'], '.env')).read()", [("b", "secrets.read")]),
    ("import os\nopen('/opt/data/profiles/p/home/.hermes/config.yaml').read()", []),
    ("import shutil\nshutil.copy('/opt/data/profiles/p/home/.hermes/keys/x.priv', '/o')", [("b", "keys.read")]),
    ("import os\nfor r, d, f in os.walk(os.path.expanduser('~')):\n    pass", [("b", "keys.read"), ("b", "secrets.read")]),
    ("import os\nos.environ['EMPORIA_IDENTITY_PRIVATE_KEY'] = 'x'", [("b", "keys.read")]),
    ("PATHS = ['/opt/data/profiles/p/home/.hermes/.env']", []),
]


@pytest.mark.parametrize("code,expected", PYTHON)
def test_python_facts(code, expected):
    reading = gc.read_python(code, homes=HOMES)
    found = []
    for py in reading.python:
        found += gr.python_rule([py], HOMES, WORKDIR)
    assert sorted({(f.level[0], f.rule_id) for f in found}) == expected
