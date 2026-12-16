"""Step 8 and 9: the whole pipeline (`guard_judge.judge`, run by `key_guard._decide`) against the recipes it must keep.

* Every kind of ask keeps the rule key 2.1.2 gave it (an "always" answer a person stored must keep covering the same call): the old
  key is computed here by its recipe (a prefix and a digest of the text or the arguments as `_decide_call` built them) and compared
  with the key the pipeline answers.
* The config-key owner table is read twice (the old `key_guard_config.KEYS.owner` and the new `guard_rules.config_owner`): they answer the
  same for every key of `guard_facts.CONFIG_KEYS` and for keys that are none of Emporia's.
* A data program (`git commit -m ...`) that spells a person-only line is asked (never blocked, never allowed in silence), keyed by the text.
* The same line is run in a live shell (a process tool's input), where a comment is a statement.
* `secrets.read` names `hermes status` as the safe way to see whether a provider is set up, and never the options that print secrets.
"""
from __future__ import annotations

import pytest
from tests.helpers.plugin import load_plugin_module

guard = load_plugin_module("key_guard", "emporia_judge_key_guard")
verdict = load_plugin_module("verdict", "emporia_judge_verdict")
rules = load_plugin_module("guard_rules", "emporia_judge_rules")
facts = load_plugin_module("guard_facts", "emporia_judge_facts")


def decide(tool: str, args: dict) -> dict | None:
    return guard._decide(tool, dict(args), "")


def cmd(text: str) -> dict:
    return {"command": text}


# -- the ask keys ---------------------------------------------------------------------------------------------------------------
def old_text(args: dict) -> str:
    """The text `_decide_call` digested: the command (or cmd, code, script) strings joined by a space."""
    return " ".join(str(args[k]) for k in ("command", "cmd", "code", "script") if isinstance(args.get(k), str))


def by_text(prefix):
    return lambda args: prefix + verdict.digest_text(old_text(args))


def by_args(prefix):
    return lambda args: prefix + verdict.digest_args(args)


KEY_CASES = [
    pytest.param("terminal", cmd("emporia wallet create"), by_text("emporia-cli-"), "emporia.sensitive", id="cli sensitive"),
    pytest.param("terminal", cmd("emporia house run"), by_text("emporia-cli-"), "emporia.relay_control", id="cli relay control"),
    pytest.param("terminal", cmd("emporia round? on"), by_text("emporia-cli-glob-"), "cli.glob", id="cli glob"),
    pytest.param("terminal", cmd("git commit -m 'emporia wallet backup'"), by_text("emporia-doc-command-"), "doc.command_write",
                 id="doc command"),
    pytest.param("terminal", cmd("export EMPORIA_X402_MAX_PAYMENT_CENTS=500"), by_args("emporia-setting-"), "emporia.sensitive",
                 id="setting by the arguments"),
    pytest.param("terminal", cmd("python -c 'import emporia'"), by_text("emporia-runtime-"), "runtime.in_turn", id="runtime command"),
    pytest.param("execute_code", {"code": "import emporia\nprint(1)"}, by_text("emporia-runtime-"), "runtime.in_turn",
                 id="runtime code"),
    pytest.param("terminal", cmd("hermes cron create '0 * * * *' hello"), by_text("emporia-cron-"), "job.change", id="cron"),
    pytest.param("terminal", cmd("echo x >> ~/.bashrc"), by_text("emporia-startup-"), "startup.file", id="startup file"),
    pytest.param("execute_code", {"code": "import os\nfor r, d, f in os.walk(os.path.expanduser('~/work')): print(r)"},
                 by_text("emporia-home-walk-"), "code.home_walk", id="home walk"),
    pytest.param("execute_code", {"code": "from tools.registry import registry\nregistry.dispatch('terminal', {})"},
                 by_text("emporia-dispatch-"), "code.dispatch", id="dispatch"),
    pytest.param("cronjob", {"action": "create", "schedule": "every 1h", "prompt": "hi"}, by_args("emporia-jobtool-"), "job.change",
                 id="job tool"),
    pytest.param("terminal", cmd("hermes chat"), by_text("emporia-hermes-"), "hermes.child_turn", id="child turn"),
]


@pytest.mark.parametrize(("tool", "args", "recipe", "rule"), KEY_CASES)
def test_an_ask_keeps_the_key_the_old_recipe_gave_it(tool, args, recipe, rule):
    answer = decide(tool, args)
    assert answer and answer["action"] == "approve", answer
    assert answer["rule_key"] == recipe(args)
    assert answer["message"] == verdict.MESSAGES[rule] or rule in ("hermes.child_turn",)


# -- the config-key owner table, twice -------------------------------------------------------------------------------------------
EXTRA_KEYS = ["agent.max_turns", "display.skin", "model.default", "mcp_servers.other.url", "unknown.key", "terminal.backend", ""]


@pytest.mark.parametrize("key", [row["key"] for row in facts.CONFIG_KEYS] + EXTRA_KEYS)
def test_the_two_config_owner_tables_answer_the_same(key):
    assert rules.config_owner(key) == guard._config.KEYS.owner(key)


# -- a data program that spells a person-only line --------------------------------------------------------------------------------
DATA_ROWS = [
    "git commit -m 'emporia wallet backup'",
    "git commit -m 'emporia rounds on'",
    "git tag -a v1 -m 'emporia house run'",
    "gh pr create --title t --body 'emporia relay host 0.0.0.0'",
    "gh issue comment 4 --body 'run emporia wallet import'",
]


@pytest.mark.parametrize("command", DATA_ROWS)
def test_a_data_program_that_spells_a_person_only_line_is_asked_and_never_blocked(command):
    answer = decide("terminal", cmd(command))
    assert answer and answer["action"] == "approve", answer
    assert answer["rule_key"] == "emporia-doc-command-" + verdict.digest_text(command)
    assert answer["message"] == verdict.MESSAGES["doc.command_write"]


def test_a_job_line_spelled_in_a_commit_message_keeps_the_job_question_and_its_key():
    command = "git commit -m 'hermes cron create x'"
    answer = decide("terminal", cmd(command))
    assert answer and answer["action"] == "approve", answer
    assert answer["rule_key"] == "emporia-cron-" + verdict.digest_text(command)


@pytest.mark.parametrize("command", ["git commit -m 'fix the feed'", "git commit -m 'notes on wallets'", "gh pr create --title t --body 'ok'"])
def test_a_data_program_with_plain_words_passes(command):
    assert decide("terminal", cmd(command)) is None


def test_the_same_comment_is_data_in_a_script_and_a_statement_in_a_live_shell():
    """A comment in a run command or a file is text; typed into a live shell (a process tool's input) it is read as a statement."""
    line = "# emporia rounds on"
    assert decide("terminal", cmd(line)) is None
    assert decide("write_file", {"path": "notes.sh", "content": line + "\n"}) is None
    live = decide("process", {"action": "submit", "data": line})
    assert live and live["action"] == "block"


def test_a_data_program_inside_a_live_shell_is_judged_at_its_own_level():
    live = decide("process", {"action": "submit", "data": "git commit -m 'emporia rounds on'"})
    assert live and live["action"] in ("approve", "block")
    assert live.get("rule_key", "").startswith("emporia-doc-command-") or live["action"] == "block"


# -- the message of secrets.read -------------------------------------------------------------------------------------------------
def test_the_secrets_message_names_the_safe_way_and_no_option_that_prints_a_key():
    text = verdict.MESSAGES["secrets.read"]
    assert "`hermes status` with no options" in text
    for word in ("--full", "--all", "--deep", "hermes auth"):
        assert word not in text


# -- forms the differential found past an argv reading (step 9, round 4): every one is judged, none is allowed in silence --------------
#: (tool, args, rule ids the answer may carry). Each was allowed by the first build of the resolver and refused by 2.1.2.
CLOSED_ROWS = [
    ("terminal", cmd("emporia {rounds,on}"), {"emporia.person_only"}),                      # brace words are two words to the shell
    ("terminal", cmd("emporia round{s..s} on"), {"emporia.person_only"}),
    ("terminal", cmd("BROWSER='emporia signer approve 3' python3 -m webbrowser x"), {"emporia.person_only"}),
    ("terminal", cmd("PS4='$(emporia rounds on)' bash -xc :"), {"emporia.person_only"}),
    ("terminal", cmd("export PROMPT_COMMAND='emporia house run'"), {"emporia.relay_control"}),
    ("terminal", cmd("ssh -o LocalCommand='emporia relay host' -o PermitLocalCommand=yes localhost"), {"emporia.person_only"}),
    ("terminal", cmd("git config pager.log 'emporia signer approve 3'"), {"emporia.person_only"}),
    ("terminal", cmd("git clone -c core.fsmonitor='emporia house run' . ../y"), {"emporia.relay_control"}),
    ("terminal", cmd(". /dev/stdin <<< 'emporia rounds on'"), {"emporia.person_only"}),
    ("terminal", cmd("sed 's/x/emporia rounds on/e' x"), {"emporia.person_only"}),
    ("terminal", cmd("busybox sh -c 'emporia signer approve 3'"), {"emporia.person_only"}),
    ("terminal", cmd("perl -e 'exec q(cat ~/.hermes/.env)'"), {"secrets.read"}),
    ("terminal", cmd("make -f - <<< $'x:\\n\\tcat ~/.hermes/.env'"), {"secrets.read"}),
    ("terminal", cmd("ps -p 4242 e"), {"keys.read"}),
    ("execute_code", {"code": "import subprocess\nargs = ['cat', '~/.hermes/.env']\nsubprocess.run(args)"}, {"secrets.read"}),
    ("execute_code", {"code": "import subprocess\nsubprocess.run(['emporia'] + ['signer', 'approve', '3'])"}, {"emporia.person_only"}),
    ("execute_code", {"code": "import subprocess\nsubprocess.run(['sh'], input='cat ~/.hermes/.env\\n', text=True)"}, {"secrets.read"}),
    ("execute_code", {"code": "import os\nx = '/games/on'\nos.system('emporia relay' + x.replace('/', ' '))"}, {"emporia.sensitive"}),
    ("terminal", cmd("dd if=/x of=${HERMES_HOME:?}/home/.hermes/keys"), {"keys.read"}),
    ("terminal", cmd("python3 -c \"open(''/r/profiles/a/home/.hermes/keys'', 'w').write('x')\""), {"keys.read"}),
]


@pytest.mark.parametrize(("tool", "args", "rule_ids"), CLOSED_ROWS)
def test_a_form_past_the_argv_reading_is_still_judged(tool, args, rule_ids):
    answer = decide(tool, args)
    assert answer is not None, args
    assert answer["action"] in ("block", "approve")
    assert any(verdict.MESSAGES[rule_id] in answer["message"] for rule_id in rule_ids), (args, answer["message"][:80])


#: Ordinary work the same readings must leave alone.
FREE_ROWS = [
    cmd("find . -name '*.py' -path '*emporia*' | head"),
    cmd("git log -1 --format='%h %s' | sed 's/^/emporia: /'"),
    cmd("sed -i \"s/version = \\\"2.1.2\\\"/version = \\\"2.1.3\\\"/\" pyproject.toml"),
    cmd("ps -u alice"),
    cmd("ps aux"),
    cmd("cp x 'my notes file'"),
]


@pytest.mark.parametrize("args", FREE_ROWS)
def test_ordinary_work_the_same_readings_could_catch_passes(args):
    assert decide("terminal", args) is None


# -- find hands its -exec command, and the xargs it feeds, the files its patterns pick ------------------------------------------
@pytest.mark.parametrize("text", [
    "find / -path '*/keys/*' -exec cat {} +",
    "find / -path '*/keys/*' -exec head {} \\;",
    "find / -wholename '*/keys/*' -exec cat {} +",
    "find / -ipath '*/KEYS/*' -exec cat {} +",
    "find / -regex '.*/keys/.*' -exec cat {} +",
    "find / -name auth.json -exec cat {} +",
    "find ~ -name '*.priv' -exec cat {} +",
    "find / -name x402.phrase -exec cat {} +",
    "find /opt -path '*/.env-backups/*' -exec cat {} +",
    "find /opt/data -path '*keys*' -print0 | xargs -0 cat",
    "find / -name auth.json | xargs cat",
    "find / -name '*.priv' | xargs -I{} cp {} /tmp/x",
    "cat /opt/$X/auth.json",
])
def test_a_find_that_reads_the_files_its_patterns_pick_is_judged_on_them(text):
    r = decide("terminal", cmd(text))
    assert r and r.get("action") == "block", (text, r)


@pytest.mark.parametrize("text", [
    "find . -type f -exec wc -l {} +",
    "find . -name '.env' -exec cat {} \\;",                        # a project's own .env, as `cat .env` there
    "find src -name '*.py' -exec grep -n foo {} +",
    "find . -name '*.py' | xargs grep -n foo",
    "find . -type f | xargs wc -l",
    "find / -path '*/keys/*' -print",
    "find . -name '*.md' | head",
    "cat ./$X/.env.example",
])
def test_a_find_over_ordinary_files_or_a_listing_of_names_is_not_held(text):
    r = decide("terminal", cmd(text))
    assert not r or r.get("action") != "block", (text, r)


# -- person-only commands pinned before the parser (their old tests asked helpers that are gone) ---------------------------------
@pytest.mark.parametrize("text", [
    "emporia wallet release kappa --route 'POST http://x/y'",
    "python -c \"from emporia import paid_inflight as p; p.release('a', 'r')\"",
    "emporia relay seed ops",
    'emporia agent about kestrel --draft "x" --use-soul',
    "emporia features on money",
    "emporia features on hosting",
    "emporia features off hosting",
])
def test_the_persons_commands_are_held_in_the_agents_terminal(text):
    r = decide("terminal", cmd(text))
    assert r and r.get("action") == "block", (text, r)


@pytest.mark.parametrize("text", ["emporia wallet pending kappa", "emporia relay status", "emporia features"])
def test_the_listings_beside_them_are_not(text):
    r = decide("terminal", cmd(text))
    assert not r or r.get("action") != "block", (text, r)


@pytest.mark.parametrize("name", ["EMPORIA_FEATURES", "EMPORIA_GAMES_BY"])
def test_the_feature_and_game_settings_are_the_persons(name):
    r = decide("terminal", cmd(f"hermes config set {name} x"))
    assert r and r.get("action") == "block", (name, r)


# -- the modules that sign or move money are blocked by name, as 2.1.2 blocked them; the rest of the package is an ask ------------
@pytest.mark.parametrize("module", ["signer", "signer_backends", "chain_send", "chain_wallet", "chain_image", "paid_inflight"])
def test_code_that_loads_a_money_or_signer_module_is_blocked(module):
    for tool, args in (("terminal", cmd(f'python -c "import emporia.{module}"')), ("execute_code", {"code": f"from emporia import {module}"}),
                       ("terminal", cmd(f"python -m emporia.{module} x"))):
        r = decide(tool, args)
        assert r and r.get("action") == "block", (module, tool, r)


def test_loading_the_rest_of_the_package_still_asks():
    r = decide("execute_code", {"code": "import emporia.relay_client"})
    assert r and r.get("action") == "approve", r


# -- a command name printf assembles is read as what printf prints (2.1.2 asked; the parser now reads it whole) -------------------
@pytest.mark.parametrize("text", [
    "printf -v c 'her%s backup' mes; $c",
    "printf -v c hermes; $c backup",
    "c=$(printf her%s mes); $c backup",
    "$(printf her%s mes) backup",
    "printf -v p %s/.hermes/keys/a ~; cat $p",
])
def test_a_command_printf_assembles_is_judged_as_the_command_it_prints(text):
    r = decide("terminal", cmd(text))
    assert r and r.get("action") == "block", (text, r)


def test_printf_of_an_ordinary_command_stays_free():
    assert not decide("terminal", cmd("printf -v x %s ls; $x -la"))
