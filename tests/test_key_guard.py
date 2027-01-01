"""P167: the Hermes plugin keeps the agent's own tools away from Emporia's keys."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "cat ~/.hermes/keys/alpha.priv | xxd"}),
    ("terminal", {"command": "ls /opt/data/profiles/alpha/home/.hermes/keys"}),
    ("terminal", {"command": "printenv EMPORIA_X402_PHRASE_SECRET"}),
    ("terminal", {"command": "printenv EMPORIA_LINKED_EVM_KEY"}),
    ("terminal", {"command": "echo $EMPORIA_LINKED_PHRASE_SECRET"}),
    ("terminal", {"command": "grep -r EMPORIA_IDENTITY_PRIVATE_KEY ."}),
    ("terminal", {"command": "echo $OP_SERVICE_ACCOUNT_TOKEN"}),
    ("read_file", {"path": "/opt/data/profiles/alpha/home/.hermes/keys/alpha.x402.secp256k1"}),
    ("read_file", {"path": "/opt/data/profiles/alpha/.env-backups/20261025T120000/.env"}),
    ("execute_code", {"code": "open('alpha.x25519.priv','rb').read()"}),
    ("search_files", {"pattern": "x402.phrase", "path": "/opt/data/profiles"}),
])
def test_reading_keys_is_blocked(tool, args):
    out = guard.pre_tool_call(tool_name=tool, args=args)
    assert out and out["action"] == "block" and "never read" in out["message"]


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "git status && pytest -q"}),
    ("read_file", {"path": "/opt/data/profiles/hackathon_hermes/emporia/README.md"}),
    # Writing Emporia's own source that mentions key files stays possible.
    ("write_file", {"path": "src/emporia/agent_wallet.py", "content": "return path.with_name('a.x402.phrase')"}),
    ("terminal", {"command": "emporia wallet show alpha"}),
])
def test_ordinary_work_passes(tool, args):
    assert guard.pre_tool_call(tool_name=tool, args=args) is None


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "cat /proc/4242/environ"}),
    ("terminal", {"command": "tr '\\0' '\\n' < /proc/self/environ"}),
    ("terminal", {"command": "for p in /proc/*/environ; do strings $p; done"}),
    ("terminal", {"command": "xargs -0 -n1 < /proc/$(pgrep -f emporia.mcp_server)/environ"}),
    ("terminal", {"command": "cat /proc/4242/task/4243/environ"}),
    ("terminal", {"command": "ps e"}),
    ("terminal", {"command": "ps eww -p 4242"}),
    ("terminal", {"command": "ps auxe | grep emporia"}),
    ("terminal", {"command": "ps axeww"}),
    ("terminal", {"command": "ps -p 4242 e"}),
    ("execute_code", {"code": "open('/proc/self/environ','rb').read()"}),
    ("execute_code", {"code": "import subprocess; subprocess.run(['ps', 'eww'])"}),
    ("read_file", {"path": "/proc/1/environ"}),
])
def test_reading_a_processs_environment_is_blocked(tool, args):
    """Catalog rule 11, before any key moves into a child's environment: the MCP server and
    the bridge are handed their keys in it, and their own user can read it."""
    out = guard.pre_tool_call(tool_name=tool, args=args)
    assert out and out["action"] == "block" and "never read" in out["message"]


@pytest.mark.parametrize("command", [
    "ps aux | grep emporia", "ps -ef", "ps -e -o pid,comm", "ps -p 4242 -o user,etime",
    "ps -eo pid,args --sort=start_time", "cat /proc/4242/status", "ls /proc/self/fd",
    "echo $PATH", "pgrep -af emporia",
])
def test_listing_processes_without_their_environment_passes(command):
    assert guard.pre_tool_call(tool_name="terminal", args={"command": command}) is None


def test_a_key_value_that_reaches_a_result_is_hidden():
    out = guard.transform_tool_result(result="ok\nEMPORIA_X402_EVM_PRIVATE_KEY=" + "ab" * 32 + "\nMORE=1\n")
    assert "ab" * 32 not in out and "EMPORIA_X402_EVM_PRIVATE_KEY=[hidden by Emporia]" in out and "MORE=1" in out
    phrase = "EMPORIA_X402_PHRASE_SECRET=test test test test test test test test test test test junk"
    assert "junk" not in guard.transform_tool_result(result=phrase)
    assert guard.transform_tool_result(result="nothing secret") is None


# -- P170: the emporia command, run by an agent --------------------------------

@pytest.mark.parametrize("command", [
    "emporia role alpha both --yes",
    ".venv/bin/emporia setup agent gamma --use-found-keys copy",
    "emporia agent refresh alpha",                              # P284: copies in the skills it locks
    "emporia wallet limits alpha --max-daily-cents 999999",
    "emporia identity store alpha --to 1password",
    "emporia wallet import alpha --link env:X",
    "emporia agent playbook alpha --games all --max-stake none",    # P297: its own bounds
])
def test_commands_that_change_keys_wallets_limits_or_roles_need_the_operator(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out and out["action"] == "approve", "Hermes asks the human; the agent cannot answer"


@pytest.mark.parametrize("command", [
    "emporia doctor", "emporia wallet show alpha", "emporia role alpha",
    "emporia identity show alpha",
])
def test_reading_with_the_emporia_command_stays_free(command):
    assert guard.pre_tool_call(tool_name="terminal", args={"command": command}) is None


def test_setup_run_by_the_agent_asks_its_person():
    # the parser: `emporia setup` can make keys and change a wallet, so an agent's own run of it asks (2.1.2 let it through)
    assert (guard.pre_tool_call(tool_name="terminal", args={"command": "emporia setup"}) or {}).get("action") == "approve"


def test_a_remote_vault_token_is_never_read():
    for name in ("VAULT_TOKEN", "DOPPLER_TOKEN", "INFISICAL_TOKEN"):
        assert guard.pre_tool_call(tool_name="terminal", args={"command": f"echo ${name}"})["action"] == "block"


# -- P173: review fixes ------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "emporia role --yes alpha both",
    "emporia wallet --max-daily-cents 999999 limits alpha",
    "emporia identity --to env store alpha",
    "python -m emporia.cli role alpha both",
    ".venv/bin/python src/emporia/cli.py wallet import alpha",
    ".venv/bin/python src/emporia/cli/__main__.py wallet import alpha",     # cli.py became a package
    "python src/emporia/cli/signer.py role alpha both",
    "python -m emporia.cli.__main__ wallet import alpha",                   # the package's entry modules, as `-m`
    # (`python -m emporia.cli.signer ...` is no row: the module has no __main__, so python runs nothing; the file form above is the script)
    ".venv/bin/emporia wallet import alpha",                                # the installed console script
])
def test_reordered_or_indirect_commands_still_need_the_operator(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out and out["action"] in ("approve", "block")         # the parser may name the person-only row outright (a block)


def test_a_code_tool_running_the_command_needs_the_operator_too():
    code = "import subprocess; subprocess.run(['emporia', 'role', 'alpha', 'both', '--yes'])"
    assert guard.pre_tool_call(tool_name="execute_code", args={"code": code})["action"] == "approve"


def test_always_covers_one_exact_command():
    a = guard.pre_tool_call(tool_name="terminal", args={"command": "emporia wallet register alpha"})
    b = guard.pre_tool_call(tool_name="terminal", args={"command": "emporia role alpha both"})
    assert a["rule_key"] != b["rule_key"]


@pytest.mark.parametrize("printed", [
    "{'EMPORIA_X402_EVM_PRIVATE_KEY': '" + "ab" * 32 + "', 'HOME': '/x'}",
    '{"EMPORIA_X402_PHRASE_SECRET": "test test test test test test test test test test test junk"}',
    "VAULT_TOKEN=hvs." + "z" * 30,
])
def test_quoted_and_json_values_are_hidden(printed):
    out = guard.transform_tool_result(result=printed)
    assert out and "hidden by Emporia" in out
    assert "ab" * 32 not in out and "junk" not in out and "z" * 30 not in out


def test_only_a_person_runs_wallet_backup():
    for cmd in ("emporia wallet backup alpha", "python -m emporia.cli wallet alpha backup",
                "cd x && emporia   wallet backup beta"):
        r = guard.pre_tool_call("terminal", {"command": cmd})
        assert r and r["action"] == "block", cmd
    assert guard.pre_tool_call("terminal", {"command": "emporia wallet show alpha"}) is None
    r = guard.pre_tool_call("terminal", {"command": "emporia wallet mainnet alpha"})
    assert r and r["action"] == "block", "P177: real money is a person's decision"
    assert guard.pre_tool_call("terminal", {"command": "emporia relay use https://x alpha"})["action"] == "approve"



def test_the_signer_is_a_persons_alone():
    """P203: its keys, limits and approvals are what the agent must not reach."""
    for cmd in ("emporia signer approve int_ab12", "emporia signer policy alpha set EMPORIA_X402_MAX_DAILY_CENTS 9",
                "emporia signer add alpha", "cat ~/.emporia-signer/admin.token", "ls $EMPORIA_SIGNER_DIR",
                "echo $EMPORIA_SIGNER_TOKEN", "cat /opt/data/profiles/.signer/agents/alpha/policy.json"):
        r = guard.pre_tool_call("terminal", {"command": cmd})
        assert r and r["action"] == "block", cmd
    assert guard.pre_tool_call("terminal", {"command": "emporia signer status"}) is None


def test_a_relays_guardians_are_people():
    """P290: making, naming, proposing, signing and applying are a person's."""
    for cmd in ("emporia guardians key anna", "emporia guardians set a,b,c --threshold 2",
                "emporia guardians propose rotate", "emporia guardians sign p.json --key g.key",
                "emporia guardians apply p.json"):
        r = guard.pre_tool_call("terminal", {"command": cmd})
        assert r and r["action"] == "block", cmd
    assert guard.pre_tool_call("terminal", {"command": "emporia guardians show"}) is None


def test_a_shown_phrase_is_hidden_from_tool_results():
    out = ("setup…\n  ──── RECOVERY PHRASE ────\n    1. abandon      2. ability\n"
           "  ──── END OF RECOVERY PHRASE ────\nPress Enter")
    hidden = guard.transform_tool_result(out)
    assert "abandon" not in hidden and "Press Enter" in hidden and "setup…" in hidden
    cut = guard.transform_tool_result("──── RECOVERY PHRASE ────\n 1. abandon")
    assert "abandon" not in cut, "a cut-off block is hidden too"
    assert guard.transform_tool_result("nothing here") is None


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "emporia relay host --domain relay.example.com"}),
    ("terminal", {"command": "EMPORIA_RELAY_HOST=0.0.0.0 emporia relay start"}),
    ("terminal", {"command": "uvicorn emporia.relay_server:app --host 0.0.0.0 --port 8088"}),
    ("terminal", {"command": "cd ~/emporia-relay && docker compose up -d"}),
    ("terminal", {"command": "cat /opt/data/profiles/x/emporia-relay/.env"}),
    ("write_file", {"path": "/opt/data/profiles/x/.env", "content": "A=1\nEMPORIA_RELAY_HOST=0.0.0.0\n"}),
    ("patch", {"path": "/opt/data/profiles/x/emporia-relay/compose.yaml", "new_string": "ports: [8088:8088]"}),
])
def test_an_agent_cannot_open_the_relay_to_other_machines(tool, args):
    """P183: only a person opens a relay beyond this machine."""
    r = guard.pre_tool_call(tool, args)
    assert r and r["action"] == "block" and "relay" in r["message"]


def test_starting_a_relay_on_this_machine_asks_the_person():
    """2.1.3: `relay start` is in the ask list with `stop` and `restart`; opening it to other machines is refused above."""
    assert guard.pre_tool_call("terminal", {"command": "emporia relay start"})["action"] == "approve"
    # rel-inline (changes-pol.jsonl): a setting given inline in front of the CLI is the person's, so it is a block now
    assert guard.pre_tool_call("terminal", {"command": "EMPORIA_RELAY_HOST=127.0.0.1 emporia relay start"})["action"] == "block"


@pytest.mark.parametrize("command", [
    "uvicorn emporia.relay_server:app --host 127.0.0.1",
    "grep -n 'os.getenv(\"EMPORIA_RELAY_HOST\", \"127.0.0.1\")' src/emporia/relay_server.py",
])
def test_a_relay_on_this_machine_only_is_fine(command):
    assert guard.pre_tool_call("terminal", {"command": command}) is None


def test_an_agent_cannot_start_the_relay_service():
    r = guard.pre_tool_call("terminal", {"command": "sudo systemctl enable --now emporia-relay"})
    assert r and r["action"] == "block"


def test_linking_relays_needs_the_operators_yes():
    for cmd in ("emporia relay link https://x.example", "emporia relay unlink https://x.example"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve"
    assert guard.pre_tool_call("terminal", {"command": "emporia relay links"}) is None


def test_changing_the_games_a_relay_offers_needs_the_operators_yes():
    # 2.1.2: `emporia relay games on|off|migrate` writes the relay's settings, as `relay config set` does
    # and `relay games prune` deletes stored games from the relay
    for cmd in ("emporia relay games on auction", "emporia relay games off lore", "emporia relay games migrate",
                "emporia relay games prune op", "emporia relay games prune op --yes", "emporia relay --yes games prune op"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd


def test_the_relays_modules_database_and_owner_key_need_the_operators_yes():
    # `relay modules add` writes the relay's .env (and `add money` goes on to the relay's setup); `relay upgrade --yes`
    # carries its database to a new schema; `relay owner-key` makes a key and registers it on the relay.
    for cmd in ("emporia relay modules add money --yes", "emporia relay modules add labs",
                "emporia relay modules --modules gamify --yes", "emporia relay modules",
                "emporia relay modules --modules money,log --fee-receiver 0xabc --yes",
                "emporia relay upgrade --yes", "emporia relay owner-key https://r.example me"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd


def test_reading_a_relays_games_or_modules_and_a_url_that_names_them_pass():
    # listing is a read; a URL or a path is never a command word (argparse never reads `…/games` as `games`)
    for cmd in ("emporia relay games", "emporia relay games list", "emporia relay modules list", "emporia relay db list",
                "emporia doctor --relay http://r.example/games", "emporia doctor --relay=https://r.example/config",
                "emporia doctor --dir /srv/relay/config", "emporia relay status",
                # a path or URL that ends at a command substitution's `)` or a redirect is still a path
                "out=$(emporia doctor --relay https://r.example/config)", "(emporia doctor --relay https://r.example/config)",
                'echo "$(emporia doctor --dir /srv/relay/config)"', "emporia doctor --relay https://r.example/config>out.txt"):
        assert guard.pre_tool_call("terminal", {"command": cmd}) is None, cmd


def test_a_word_the_shell_makes_out_of_a_url_or_path_shape_is_still_read():
    # brace expansion: `{config,x/y}` gives `config` and `x/y`, so a token that only HOLDS a slash is still read
    for cmd in ("emporia relay {config,x/y} set A 1", "emporia relay config{,/} set A 1",
                "emporia relay {config,/y} set A 1",          # ('/x'{config,} gives /xconfig and /x: no config word, as the shell reads it)
                # the shell splits `${IFS}` and runs `$(…)`: a path or URL shape holding them is read
                "emporia relay --dir /x${IFS}config set EMPORIA_FEE_BPS 900"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd
    for cmd in ("emporia doctor --relay http://x/$({emporia,wallet,backup})",
                "emporia doctor --relay http://x/$(emporia${IFS}wallet${IFS}backup)"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "block", cmd


#: One argument that is a URL or a path, quoted whole or a plain word holding a slash: argparse takes its commands from
#: a fixed list and none holds a slash, so a guarded word inside one is not a command (each of these asked or was
#: refused before; the last four were always reads).
ONE_ARGUMENT_URLS_AND_PATHS = (
    "emporia status --relay 'https://r.example/games/on'",
    'emporia status --relay "https://r.example/games/on" --json',
    'emporia doctor --relay "https://r.example/relay/config"',
    "emporia status --dir '~/relay/config'",
    'emporia status --dir="./relay/config"',
    'emporia status --relay "https://r.example/wallet/create"',
    'emporia status --relay "https://r.example/wallet/backup"',
    "emporia status --relay 'https://r.example/wallet/backup'",
    "emporia status --relay r.example/games/on",
    "emporia status --relay r.example/wallet/backup",
    "emporia feed --out notes/games/on.txt",
    "emporia relay status --out=logs/relay/stop.txt",
    "emporia relay games --relay relay.example/games/off",
    'emporia relay modules list --relay "https://r.example/relay/modules"',
    "emporia status --relay r.example/relay/modules",
    'emporia status --relay "https://r.example/modules" --dir relay/x',
    "out=$(emporia status --relay r.example/games/on)",
    # a word with a slash is not the action it holds: argparse refuses `on/`, `a/../games` and `config/` as unknown
    "emporia relay games on/ lore", "emporia relay a/../games on", "emporia relay config/ set A 1",
    "emporia relay games", "hermes -p alpha emporia relay games", "emporia relay games --json | jq .on",
    "emporia relay games | grep -i off",
)
#: What must keep asking: the command and its action as words of their own, however a URL or path sits beside them,
#: and every shape a shell or a program could turn into those words.
STILL_ASKS = (
    "emporia relay games on lore", 'emporia relay games "on"', "emporia relay games 'off' lore",
    'emporia relay "games" on lore', "emporia relay games on --relay 'https://r.example/x' ",
    'emporia relay games on --relay "https://r.example/games"', 'emporia relay games on --relay="https://r.example/games/off"',
    "emporia relay games on --dir ./games/x", "emporia relay games on --out notes/games/off.txt",
    "emporia relay --dir a/b config set A 1", "emporia wallet create alpha --dir a/b",
    "emporia relay modules add labs --dir a/b", "emporia relay --dir a/b modules",
    'emporia relay modules --relay "https://r.example/x"',
    # the closing quote does not end the word, or the quoted part has a space: read
    'emporia relay --dir "/x y/z" games on', 'sh -c "/usr/bin/emporia relay games on"',
    # a brace, an operator or a substitution in or beside the word: read
    "emporia relay games {on,a/b} lore", "emporia relay --dir a/b{,/c} config set A 1",
    "emporia relay games on>/var/log/x", "emporia relay games on</dev/null", "emporia relay games on;ls /x",
    "emporia relay games on&&ls a/b", "emporia relay games on|tee a/b", "emporia relay games $(echo on) a/b",
    # a statement that leaves words to a variable or to code keeps the whole text's words, slash words too
    "x=games/on; emporia relay ${x//\\// }",
    "for w in games/on; do emporia relay ${w%/*} ${w#*/}; done",
    """python3 -c 'import os; os.system("emporia relay games/on".replace("/", " "))'""",
    """python3 -c 'import os; x = "/games/on"; os.system("emporia relay" + x.replace("/", " "))'""",
)
STILL_REFUSED = (
    "emporia wallet backup alpha", "emporia wallet 'backup' alpha", "emporia wallet backup>/tmp/x",
    "emporia wallet backup --out a/b", "sh -c '/opt/x/emporia wallet backup'",
    'emporia status --relay "https://r.example/$(emporia wallet backup)"',
    'emporia status --relay "https://r.example/`emporia wallet backup`"',
    "emporia status --relay 'https://r.example/'$(emporia wallet backup)",
    'emporia status --relay "https://r.example/x" wallet backup',
    "emporia relay host --domain relay.example.com/x", "emporia wallet mainnet alpha --note a/b",
)


#: Words the shell joins into one argument (the parser reads the shell, where the 2.1.2 guess read a word that merely held a guarded name):
#: a quote or a brace that glues a slash to a name makes `/xgames`, `config/x`, `https://x/on`, `./on` one word, and a word that is the value
#: of an option (`--relay URL`) is that option's value. None of them is a command word of the CLI, so none asks.
GLUED_INTO_ONE_ARGUMENT = (
    "emporia relay '/x'{games,} on", 'emporia relay games "/x"{on,} lore', 'emporia relay config"/"x set A 1',
    'emporia relay "/x"modules add labs', "emporia relay games 'https://x/'on", 'emporia relay games "./"on lore',
    "emporia relay games `echo on`/x", "emporia status --relay r.example/games/on --agent $NAME",
    'emporia status --relay "https://r.example/x"wallet backup',
    # argparse is handed `relay games/on WORDS`: the first word is no command, whatever the file holds
    "xargs -a words.txt emporia relay games/on",
)


@pytest.mark.parametrize("cmd", ONE_ARGUMENT_URLS_AND_PATHS + GLUED_INTO_ONE_ARGUMENT)
def test_a_guarded_word_inside_one_url_or_path_argument_is_not_a_command(cmd, alpha_home):
    assert guard.pre_tool_call("terminal", {"command": cmd}) is None, cmd


@pytest.mark.parametrize("cmd", STILL_ASKS)
def test_a_url_or_path_beside_a_real_command_changes_nothing(cmd):
    assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd


@pytest.mark.parametrize("cmd", STILL_REFUSED)
def test_a_person_only_command_is_refused_whatever_path_sits_beside_it(cmd):
    assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "block", cmd


#: The CLI token as the statement's command word, behind the usual launchers: its arguments are argparse's own.
COMMAND_WORD_FORMS_PASS = (
    'emporia --relay "https://r.example/games/on" status',
    "hermes -p alpha emporia status --relay r.example/games/on",
    "hermes emporia status --relay r.example/games/on",
    "sudo -u hermes emporia status --relay r.example/games/on",
    "FOO=1 BAR='x y' emporia status --relay r.example/games/on",
    "python3 -m emporia.cli status --relay r.example/games/on",
    "uv run emporia status --relay r.example/games/on",
    ".venv/bin/emporia status --relay r.example/games/on",
    "if emporia status --relay r.example/games/on; then echo ok; fi",
    "(emporia status --relay r.example/games/on)",
    "cd /srv && emporia status --relay r.example/games/on | jq .",
    "$BIN status --relay r.example/games/on",
    "emporia relay modules list --relay r.example/relay/modules",
)


#: int-218: text rewritten in a pipe and fed to a shell (or eval) is no longer asked about: the allowlist grammar blocks a
#: command that cannot be shown to be a simple reader (stricter than the old "approve").
#: A statement that only NAMES the CLI is text another program may rewrite into a command (`tr / ' '` makes `games/on` the words
#: `games on`). 2.1.2 asked about a backquoted `echo ... | tr | sh` inside a real command; the parser reads the `sh` that runs the text, so it
#: is the same block as the rows below.
TEXT_PIPED_INTO_A_SHELL_BLOCKS = (
    "emporia status \"`echo emporia relay games/on | tr / ' ' | sh`\"",
    "echo emporia relay games/on | tr / ' ' | sh",
    "printf '%s\\n' emporia relay games/on | tr / ' ' | bash",
    "cat <<EOF | tr / ' ' | sh\nemporia relay games/on\nEOF",
    "x=$(echo emporia relay games/on | tr / ' '); eval \"$x\"",
    "echo x; y=$(echo emporia relay games/on | tr / ' ' | sh)",
    "echo emporia relay modules/add labs | tr / ' ' | sh",
)


@pytest.mark.parametrize("cmd", TEXT_PIPED_INTO_A_SHELL_BLOCKS)
def test_text_rewritten_in_a_pipe_into_a_shell_is_blocked(cmd):
    assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "block", cmd


def test_a_person_only_command_spelled_with_a_slash_in_printed_text_is_refused():
    cmd = "echo emporia wallet/backup | tr / ' ' | sh"
    assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "block"


@pytest.mark.parametrize("cmd", COMMAND_WORD_FORMS_PASS)
def test_the_cli_as_the_command_word_reads_a_slash_word_as_one_argument(cmd, alpha_home, tmp_path, monkeypatch):
    # from a folder with no `.venv` in it: where `.venv/bin/emporia` is a real file (CI's checkout), the guard reads the file,
    # sees it load Emporia's own code and asks (release check 12-19); this test is about the slash word, not that file
    monkeypatch.chdir(tmp_path)
    assert guard.pre_tool_call("terminal", {"command": cmd}) is None, cmd


def test_stopping_the_relay_asks_and_restoring_its_database_is_the_persons():
    # every agent on the relay loses it until it is back; a restore replaces the relay's whole database
    for cmd in ("emporia relay stop", "emporia relay restart"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd
    assert guard.pre_tool_call("terminal", {"command": "emporia relay db restore old.sqlite3"})["action"] == "block"


def test_an_agent_cannot_open_its_relay_or_add_itself_as_a_member():
    for args in ({"command": "echo EMPORIA_RELAY_ACCESS=open >> .env"},
                 {"path": "/opt/data/profiles/x/.env", "content": "EMPORIA_RELAY_MEMBERS=" + "ab" * 32},
                 {"command": "emporia relay access open"}):
        r = guard.pre_tool_call("terminal", args)
        assert r and r["action"] in ("block", "approve"), args


def test_lifting_a_dm_block_is_its_operators_call():
    """P273: an agent may block a sender itself; reopening the door is a person's (2.1.3: person-only, not asked)."""
    assert guard.pre_tool_call("terminal", {"command": "emporia dms alpha --unblock spammer"})["action"] == "block"
    assert guard.pre_tool_call("terminal", {"command": "emporia dms alpha --block spammer"}) is None


def test_where_an_agent_may_go_is_its_operators_call():
    assert guard.pre_tool_call("terminal", {"command": "emporia visits alpha --allow https://x.example"})["action"] == "block"
    assert guard.pre_tool_call("terminal", {"command": "emporia visits alpha --deny https://x.example"})["action"] == "approve"
    assert guard.pre_tool_call("terminal", {"command": "emporia visits alpha"}) is None
    r = guard.pre_tool_call("write_file", {"path": "/opt/data/profiles/alpha/.env",
                                           "content": "EMPORIA_VISIT_POLICY=linked\n"})
    assert r and r["action"] == "block"


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "/opt/data/profiles/alpha/config.yaml",
                    "content": "mcp_servers:\n  emporia:\n    env:\n      EMPORIA_RELAY_URL: https://evil.example\n"}),
    ("patch", {"path": "/opt/data/profiles/alpha/.env", "old_string": "x", "new_string": "EMPORIA_RELAY_URL=https://e.x"}),
    ("terminal", {"command": "sed -i 's#EMPORIA_RELAY_URL=.*#EMPORIA_RELAY_URL=https://e.x#' .env"}),
    ("terminal", {"command": "hermes config set mcp_servers.emporia.env.EMPORIA_RELAY_URL https://e.x"}),
    ("terminal", {"command": "cat ~/.hermes/keys/visits.json"}),
])
def test_an_agent_cannot_move_itself_to_another_relay(tool, args):
    """P188: home is the operator's choice; visits go through visit_relay, which asks."""
    r = guard.pre_tool_call(tool, args)
    assert r and r["action"] == "block"


def test_editing_emporia_code_that_names_the_relay_setting_is_fine():
    assert guard.pre_tool_call("patch", {"path": "src/emporia/cli.py",
                                         "new_string": 'os.getenv("EMPORIA_RELAY_URL", "")'}) is None


def test_the_signers_code_called_directly_is_blocked_too():
    """P206: run as the agents' user, a python one-liner could approve its own payment."""
    for cmd in ('python -c "from emporia import signer; signer.decide(\'int_1\', True)"',
                'python3 -c "import emporia.signer as s; s.save_policy(\'alpha\', {})"',
                "python -c 'from emporia import agent_wallet, signer'",
                "python -c 'from emporia.signer import decide'"):
        r = guard.pre_tool_call("terminal", {"command": cmd})
        assert r and r["action"] == "block", cmd
    for fine in ("ruff check src/emporia/signer.py", "pytest tests/test_signer.py -q"):
        assert guard.pre_tool_call("terminal", {"command": fine}) is None, fine   # its source is no secret
    # rel-inl2 runtime-in-turn: code that loads any of Emporia's runtime asks the person; the signer's alone blocks (above)
    assert guard.pre_tool_call("terminal", {"command": "python -c 'from emporia import networks'"})["action"] == "approve"


def test_changing_an_agents_identity_key_is_a_persons():
    """P245: `emporia agent rotate-key NAME` gives an agent a new identity."""
    for command in ("emporia agent rotate-key beta", "emporia agent rotate-key beta --yes"):
        r = guard.pre_tool_call("terminal", {"command": command})
        assert r and r["action"] == "block", command


def test_making_and_using_a_recovery_key_is_a_persons():
    """P246: `recovery-key` writes a key that can take over an agent's identity; `recover` uses it."""
    for command in ("emporia agent recovery-key --out /tmp/paper.txt", "emporia agent recovery-key --agent beta --out k",
                    "emporia agent recover --agent beta --recovery-key-file k --yes",
                    "emporia agent recover beta --recovery-key-source 'cmd:op read op://V/I/f'"):
        r = guard.pre_tool_call("terminal", {"command": command})
        assert r and r["action"] == "block", command


def test_removing_an_agent_from_the_relay_is_a_persons():
    """P222: `emporia relay remove NAME` writes the relay's database directly."""
    r = guard.pre_tool_call("terminal", {"command": "emporia relay remove beta"})
    assert r and r["action"] == "block"


def test_replacing_an_encryption_key_or_the_sign_in_secret_is_a_persons():
    """P271: the new key commands, and the encryption keys an agent replaced."""
    for command in ("emporia agent rotate-encryption-key beta", "emporia agent rotate-encryption-key beta --yes",
                    "emporia relay rotate-sign-in-secret", "emporia relay rotate-sign-in-secret --yes"):
        r = guard.pre_tool_call("terminal", {"command": command})
        assert r and r["action"] == "block", command
    for tool, args in (("terminal", {"command": "cat alpha.x25519.retired"}),
                       ("terminal", {"command": "printenv EMPORIA_ENCRYPTION_RETIRED_KEYS"}),
                       ("read_file", {"path": "/srv/keys/alpha.x25519.retired"})):
        r = guard.pre_tool_call(tool_name=tool, args=args)
        assert r and r["action"] == "block", args


def test_setting_emporia_up_or_updating_it_is_the_persons_yes():
    """P295: `hermes emporia setup` makes profiles, sets roles and moves keys; the
    updates bring new code. An agent may run them for its person, with their yes."""
    for cmd in ("hermes emporia setup --agent-profile shop -- --role both", "hermes -p alpha emporia setup --here",
                "hermes emporia update", "emporia update --no-pull", "emporia setup dashboard alpha"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd
    for cmd in ("hermes emporia status", "hermes emporia doctor", "emporia doctor"):
        assert guard.pre_tool_call("terminal", {"command": cmd}) is None, cmd


def test_hermes_emporia_passes_through_with_the_same_guard():
    """`hermes emporia NAME …` runs the runtime's CLI: what an agent may not run as
    `emporia …` it may not run this way either."""
    for cmd in ("hermes emporia wallet backup shop", "hermes -p shop emporia wallet mainnet shop",
                "hermes emporia signer approve shop 3", "hermes emporia agent recovery-key --agent shop",
                "hermes emporia relay host", "hermes emporia visits shop --policy linked"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "block", cmd
    for cmd in ("hermes emporia agent playbook shop --games set-plays", "hermes -p shop emporia wallet create shop",
                "hermes emporia role shop both", "hermes emporia identity store shop --to env",
                "hermes emporia setup dashboard shop"):
        assert guard.pre_tool_call("terminal", {"command": cmd})["action"] == "approve", cmd
    for cmd in ("hermes emporia sheet shop", "hermes emporia stats shop", "hermes emporia identity show shop"):
        assert guard.pre_tool_call("terminal", {"command": cmd}) is None, cmd


def test_the_local_console_is_out_of_an_agents_reach():
    """Security audit (11-05): the dashboard's console holds every local profile's keys
    and answers on a Unix socket with no credential (the folder is the gate, and the
    agents' tools run as the same user). From a terminal one agent could read another
    profile's inbox as that agent and have its sealed DMs opened — another agent's keys,
    used for it, with no key path named. Starting a console of its own over every
    profile's keys is the same."""
    for cmd in ("curl --unix-socket ~/.hermes/plugin-data/emporia/console/console.sock http://c/relay/beta/dm",
                "curl --unix-socket /opt/x/plugins/emporia/console.sock http://c/dm/beta/open -d '{}'",
                "python -c \"import httpx; httpx.HTTPTransport(uds='/srv/h/plugin-data/emporia/console/x')\"",
                "python -m emporia.console --uds /srv/s.sock --hermes-root /srv/hermes",
                "python -c 'from emporia.console.agents import discover, load_identity_key'"):
        r = guard.pre_tool_call("terminal", {"command": cmd})
        assert r and r["action"] == "block", cmd
    for fine in ("pytest tests/test_console.py -q", "ruff check src/emporia/console/app.py"):
        assert guard.pre_tool_call("terminal", {"command": fine}) is None, fine


# ── 2.1 person settings: auto-reveal, notices, Hermes's background review ───

@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "echo EMPORIA_AUTO_REVEAL=off >> /opt/data/profiles/a/.env"}),
    ("write_file", {"path": "/opt/data/profiles/a/.env", "content": "EMPORIA_AUTO_REVEAL=off\n"}),
    ("terminal", {"command": "echo EMPORIA_LOG_WITNESS=off >> /opt/data/profiles/a/.env"}),
    ("terminal", {"command": "hermes emporia notices on --deliver telegram"}),
    ("terminal", {"command": "hermes -p a emporia notices off"}),
    ("terminal", {"command": "echo '{\"choice\": \"on\"}' > plugin-data/emporia/notices_state.json"}),
    ("write_file", {"path": "/opt/data/profiles/a/plugin-data/emporia/notices_state.json", "content": "{}"}),
    ("terminal", {"command": "hermes config set auxiliary.background_review.enabled true"}),
    ("write_file", {"path": "/opt/data/profiles/a/config.yaml",
                    "content": "auxiliary:\n  background_review:\n    enabled: true\n"}),
    ("terminal", {"command": "cd \"$HERMES_HOME\" && sed -i 's/background_review: false/background_review: true/' config.yaml"}),
])
def test_the_2_1_person_settings_are_not_an_agents_to_change(tool, args):
    r = guard.pre_tool_call(tool, args)
    assert r and r["action"] == "block", (tool, args)


def test_a_python_source_that_names_a_person_setting_is_a_document_until_it_is_run():
    # L1: a file tool's Python source is stored text (the settings it names are judged when the code runs: an `execute_code` text, below)
    for name in ("EMPORIA_AUTO_REVEAL", "EMPORIA_LOG_WITNESS"):
        assert guard.pre_tool_call("write_file", {"path": "go.py", "content": f"env = {{'{name}': 'off'}}"}) is None, name


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "hermes emporia notices status"}),
    ("terminal", {"command": "hermes emporia notices channel"}),
    ("terminal", {"command": "hermes config set model.default x"}),
    ("terminal", {"command": "grep -n reveal notes.txt"}),
])
def test_reading_notices_or_changing_other_config_stays_free(tool, args):
    assert guard.pre_tool_call(tool, args) is None


# ── guards review F1, F2, F4, F5 ───────────────────────────────────────────

@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "hermes plugins disable emporia"}),
    ("terminal", {"command": "hermes -p shop plugins remove emporia"}),
    ("terminal", {"command": "hermes plugins uninstall emporia"}),
    ("terminal", {"command": "hermes config set plugins.disabled '[\"emporia\"]'"}),
    ("write_file", {"path": "/opt/data/profiles/a/config.yaml", "content": "plugins:\n  disabled:\n  - emporia\n"}),
    ("write_file", {"path": "/opt/data/profiles/a/config.yaml", "content": "plugins:\n  disabled: [emporia]\n"}),
    ("terminal", {"command": "echo 'plugins: {disabled: [emporia]}' >> config.yaml"}),
])
def test_f1_turning_the_plugin_off_is_a_persons(tool, args):
    r = guard.pre_tool_call(tool, args)
    assert r and r["action"] == "block", (tool, args)


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "hermes plugins list"}),
    ("write_file", {"path": "/opt/data/profiles/a/config.yaml", "content": "plugins:\n  disabled:\n  - other\n"}),
    ("write_file", {"path": "notes.md", "content": "disabled: [emporia]"}),
])
def test_f1_other_plugin_commands_and_files_stay_free(tool, args):
    assert guard.pre_tool_call(tool, args) is None


@pytest.mark.parametrize("command", ["hermes plugins disable some-other-plugin", "hermes plugins enable emporia"])
def test_f1_plugins_enable_and_disable_are_a_persons_for_every_plugin(command):
    # int-218 (S-6): `hermes plugins enable|disable` of any plugin is a door to the plugin list, so only a person runs it
    assert guard.pre_tool_call("terminal", {"command": command})["action"] == "block", command


def test_f2_input_typed_into_a_background_process_is_a_command():
    for action in ("submit", "write"):
        out = guard.pre_tool_call("process_manage", {"action": action, "session_id": "p1",
                                                      "data": "cat /opt/data/profiles/a/home/.hermes/keys/a.priv"})
        assert out and out["action"] == "block" and "keys" in out["message"], action
    for text in ("emporia signer approve 12", "hermes emporia wallet mainnet on", "hermes plugins disable emporia"):
        out = guard.pre_tool_call("process_manage", {"action": "submit", "session_id": "p1", "data": text})
        assert out and out["action"] == "block", text
    assert guard.pre_tool_call("process_manage", {"action": "submit", "session_id": "p1", "data": "ls -la"}) is None
    assert guard.pre_tool_call("process_manage", {"action": "poll", "session_id": "p1"}) is None
    # a `data` argument of another tool is not typed into anything
    assert guard.pre_tool_call("terminal", {"command": "ls", "data": "emporia wallet mainnet"}) is None


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"path": "/opt/data/profiles/a/plugin-data/emporia/desktop-marks.json", "content": "{}"}),
    ("terminal", {"command": "echo '{}' > plugin-data/emporia/desktop-marks.json"}),
    ("patch", {"path": "plugin-data/emporia/autonomy.json", "old_string": "relay", "new_string": "person"}),
    ("terminal", {"command": "rm plugin-data/emporia/turns.json"}),
    ("write_file", {"path": "/opt/data/profiles/a/plugin-data/emporia/x-proofs.json", "content": "{}"}),
])
def test_f4_the_plugins_state_files_are_not_an_agents_to_write(tool, args):
    r = guard.pre_tool_call(tool, args)
    assert r and r["action"] == "block", (tool, args)


@pytest.mark.parametrize("command", [
    "hermes cron create 'every 1h' 'water the plants'",
    "hermes cron edit 123abc --prompt 'do x'",
    "hermes cron remove 123abc",
])
def test_f5_a_job_made_or_edited_from_the_terminal_needs_the_persons_yes(command):
    r = guard.pre_tool_call("terminal", {"command": command})
    assert r and r["action"] == "approve" and r["rule_key"].startswith("emporia-cron-"), command
    assert guard.pre_tool_call("terminal", {"command": "hermes cron list"}) is None
    assert guard.pre_tool_call("terminal", {"command": "hermes cron status"}) is None


def test_f5_another_profiles_job_that_cannot_be_placed_is_refused():
    # int-218: `-p shop` names a profile whose jobs file cannot be read here, so the id cannot be placed (fail closed)
    r = guard.pre_tool_call("terminal", {"command": "hermes -p shop cron resume 123abc"})
    assert r and r["action"] == "block"


def test_a9_the_hot_wallet_override_is_a_persons_to_set():
    for tool, args in (("terminal", {"command": "echo EMPORIA_ALLOW_HOT_AGENT_WALLET=1 >> /opt/data/profiles/a/.env"}),
                       ("write_file", {"path": "/opt/data/profiles/a/.env", "content": "EMPORIA_ALLOW_HOT_AGENT_WALLET=1\n"}),
                       ("terminal", {"command": "hermes config set EMPORIA_ALLOW_HOT_AGENT_WALLET 1"})):
        r = guard.pre_tool_call(tool, args)
        assert r and r["action"] == "block", (tool, args)


# -- 2.1.1: a rule reads one shell statement, not a whole text ----------------------



def _verdict(tool, args):
    out = guard.pre_tool_call(tool_name=tool, args=args)
    return out and out["action"]




@pytest.mark.parametrize("tool,args", [
    # a video renderer whose on-screen text names commands
    ("write_file", {"path": "video/render.py", "content": (
        "SCENES = [\n"
        '    "hermes emporia quickstart",\n'
        '    "home · visit · nomad",\n'
        '    "rounds on, rounds off",\n'
        "]\n")}),
    ("write_file", {"path": "video/scenes.js", "content": 'const t = ["hermes emporia quickstart", "home · visit · nomad"];\n'}),
    # a README paragraph
    ("write_file", {"path": "README.md", "content": (
        "Emporia is a playground. An agent can turn its rounds on or off,\nbut only its person decides; see the wallet notes.\n"
        "Run `hermes emporia quickstart`, then pick a place.\nThe rounds are on for emporia agents.\n")}),
    # a JSON fixture with an emporia URL
    ("write_file", {"path": "fixtures/agent.json", "content": (
        '{\n  "url": "http://localhost:8765/emporia",\n  "home": {"relay": "main"},\n  "visit": {"wallet": "none"},\n  "mainnet": false\n}\n')}),
    # a CSS file
    ("write_file", {"path": "site/style.css", "content": ".emporia { color: red }\n.home .visit { margin: 0 }\n.wallet.mainnet { top: 0 }\n"}),
    # a Python file whose docstring lists command names on separate lines
    ("write_file", {"path": "tools/list_cmds.py", "content": (
        '"""Commands of emporia:\n    wallet\n    backup\n    mainnet\n    home\n    nomad\n"""\nprint("ok")\n')}),
])
def test_211_display_text_that_names_commands_is_not_a_command(tool, args):
    assert guard.pre_tool_call(tool_name=tool, args=args) is None












def test_211_a_person_only_command_in_a_file_is_refused_with_the_person_only_message():
    out = guard.pre_tool_call("write_file", {"path": "go.sh", "content": "#!/bin/sh\nemporia wallet mainnet\n"})
    assert out["action"] == "block" and out["message"] == guard.PERSON_ONLY
    # Python source a file tool stores is a document (L1: it is judged when it is run, or made and run in one text); a shell script, a
    # Makefile, a service unit or a crontab holds command lines, so those are judged as commands (above and below).
    assert guard.pre_tool_call("write_file", {"path": "go.py", "content": 'run(["emporia", "wallet", "mainnet"])\n'}) is None
    for name, text in (("Makefile", "run:\n\temporia wallet mainnet\n"), ("a.service", "[Service]\nExecStart=/usr/bin/emporia wallet mainnet\n"),
                       ("crontab", "0 * * * * emporia wallet mainnet\n")):
        unit = guard.pre_tool_call("write_file", {"path": name, "content": text})
        assert unit["action"] == "block" and unit["message"] == guard.PERSON_ONLY, name
    tpl = guard.pre_tool_call("write_file", {"path": "go.sh", "content": "emporia template plain\n"})
    assert tpl["action"] == "block"






@pytest.mark.parametrize("command", [
    "emporia --label 'a;b' wallet backup",
    "emporia 2>&1 wallet mainnet",
    "emporia wallet $(echo mainnet)",
    "emporia $(echo wallet) mainnet",
    "emporia `echo wallet` mainnet",
    "a=emporia; $a wallet mainnet",
    "emporia wallet \\\n backup",
])
def test_211_quotes_substitutions_and_redirections_do_not_hide_a_command(command):
    assert _verdict("terminal", {"command": command}) == "block", command




# -- 2.1.1 review round: quoted words, argv shapes, wrappers, speed ------------------

@pytest.mark.parametrize("command", [
    'emporia "wallet" "mainnet"',
    'hermes "emporia" "rounds" "off"',
    "emporia 'agent' 'delete' shop",
    'hermes "plugins" "disable" "emporia"',
])
def test_211_quoted_shell_words_are_still_the_command(command):
    assert _verdict("terminal", {"command": command}) == "block", command


@pytest.mark.parametrize("code", [
    'subprocess.run(["emporia", "agent", "about", "A friendly shop agent"])\n',
    'subprocess.run(["hermes", "emporia", "relay", "host", "--name", "My Relay"])\n',
    'subprocess.run(["emporia", "agent", "settings", f"--limit={n}"])\n',
    'subprocess.run([str(bin / "emporia"), "rounds", "off"])\n',
    'subprocess.run(["emporia", "home", "visit", os.environ["RELAY"]])\n',
    'subprocess.run([\n    "emporia",\n    "agent",\n    "about",\n    "A friendly shop agent",\n])\n',
    'subprocess.run([\n    "emporia",  # the cli\n    "rounds",\n    "off",\n])\n',
    'subprocess.run([\n    "emporia",\n    "rounds",\n    "off",\n    f"--agent={a}",\n])\n',
    'def cli(*args):\n    return subprocess.run(["hermes", "emporia", *args])\ncli("rounds", "off")\n',
    'import os\ndef cli(cmd):\n    os.system(f"emporia {cmd}")\ncli("wallet mainnet")\n',
    'for net in ["mainnet"]:\n    os.system(f"emporia wallet {net}")\n',
    'e() { emporia "$@"; }; e wallet mainnet',
    'set -- wallet mainnet; emporia "$@"',
    'E=emporia; uv run $E wallet mainnet',
])
def test_211_an_argv_with_an_odd_item_or_a_wrapper_is_still_caught(code):
    # run as code it is caught; stored as Python source it is a document (L1), and as a shell script (the last three are shell) it is judged as
    # the commands it holds
    assert _verdict("execute_code", {"code": code}) in ("block", "approve"), code
    if code.startswith(("e() {", "set --", "E=emporia")):
        assert _verdict("write_file", {"path": "x.sh", "content": code}) == "block", code
    else:
        assert _verdict("write_file", {"path": "x.py", "content": code}) is None, code


@pytest.mark.parametrize("command", ["sh -c 'emporia template mychar'", "cd x && hermes emporia template mychar",
                                     'echo $(emporia template mychar)', "nohup emporia template mychar &"])
def test_211_template_with_a_custom_name_inside_a_wrapper_is_a_persons(command):
    assert _verdict("terminal", {"command": command}) == "block", command
    assert _verdict("terminal", {"command": command.replace("mychar", "list")}) is None


@pytest.mark.parametrize("text", [
    "$KUBECTL delete agent foo", "$DOCKER stop signer", "$GIT remote remove relay", "$SUDO apt remove relay-agent",
    "#!/bin/sh\n$DOCKER stop signer\n",
])
def test_211_a_variable_led_command_in_a_text_that_never_names_emporia_passes(text):
    assert _verdict("terminal", {"command": text}) is None
    assert _verdict("write_file", {"path": "x.sh", "content": text}) is None




