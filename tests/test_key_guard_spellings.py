"""The key guard reads a command as the shell would run it, and does not ask where nothing is asked of it.

MUST_HOLD: spellings of a held command that passed without a word (a brace list, ANSI-C quotes, words handed over by
`xargs`, an `alias` set in the same text). Each is held as its plain spelling is: a person-only command is blocked,
a command that changes keys, wallets or limits goes to the person.
MUST_ALLOW: plain reads that were put to the person for no reason: a launcher (`timeout`, `nice`, `watch`) in front
of the command, and a `<<` that is no here-document (a shift, a here-string).
STILL_HELD and STILL_FREE are the controls on both sides: they read the same before and after."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_spellings", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

#: One argument that holds a rule's words (`games`, `on`) inside a URL: not a command, when the CLI is the command word.
URL = '"https://r.example/games/on"'
STATUS = "emporia status --relay " + URL
BLOCK, ASK = "block", "approve"


def action(command: str):
    return (guard.pre_tool_call("terminal", {"command": command}) or {}).get("action")


MUST_HOLD = [
    # a brace list: the shell writes the words out before the command runs
    ("emporia wallet b{ackup,ob}", BLOCK),
    ("emporia wallet {b,x}ackup", BLOCK),
    ("emp{oria,} wallet mainnet", BLOCK),
    ("emporia wal{let,} b{ac{kup,x},y}", BLOCK),
    ("emporia wallet lim{its,} --max 5", ASK),
    # ANSI-C quotes ($'...') and their escapes, and $"..."
    ("emporia wallet b$'a'ckup", BLOCK),
    ("emporia wallet $'\\x62ackup'", BLOCK),
    ("emporia wallet $'b\\141ckup'", BLOCK),
    ("emporia wallet $'\\u0062ackup'", BLOCK),
    ('emporia wallet b$"a"ckup', BLOCK),
    ("emporia $'wallet' lim$'its' --max 5", ASK),
    # xargs: the words come from the statement before the pipe
    ("echo backup | xargs emporia wallet", BLOCK),
    ("echo wallet backup | xargs emporia", BLOCK),
    ("echo mainnet | xargs -n1 emporia wallet", BLOCK),
    ("printf limits | xargs emporia wallet", ASK),
    # an alias set in the same text
    ("alias e=emporia; e wallet backup", BLOCK),
    ("alias w='emporia wallet'\nw mainnet", BLOCK),
    ("alias e=emporia && e wallet limits --max 5", ASK),
]

MUST_ALLOW = [
    "timeout 5 " + STATUS,
    "timeout -k 2 5s " + STATUS,
    "timeout --signal=TERM 30 " + STATUS,
    "nice " + STATUS,
    "nice -n 10 " + STATUS,
    "watch " + STATUS,
    "watch -n 5 " + STATUS,
    "watch -n 5 emporia feed --dir notes/games/on",
    "echo $((1<<2)); " + STATUS,
    "python3 -c 'print(1<<2)'; emporia feed --dir notes/games/on",
    STATUS + " <<< x",
    'x=$((1<<2)); emporia status --relay "https://r.example/relay/modules"',
]

STILL_HELD = [
    ("echo status | xargs emporia", ASK),     # rel-fix11d: the words come from standard input, not spelled in the text (review 5)
    ("emporia wallet backup", BLOCK),
    ("emporia wallet limits --max 5", ASK),
    ("emporia wallet $'backup'", BLOCK),
    ("timeout 5 emporia wallet backup", BLOCK),
    ("nice -n 5 emporia wallet mainnet", BLOCK),
    ("watch -n 5 emporia wallet limits --max 5", ASK),
    ('watch -n 5 "emporia wallet backup"', BLOCK),
    ("echo mainnet | xargs -I{} emporia wallet {}", BLOCK),
    # a real here-document still has every word read: its lines are text for another program
    ("sh <<EOF\n" + STATUS + "\nEOF", ASK),
    ("sh <<-'EOF'\n" + STATUS + "\nEOF", ASK),
    ("timeout 5 hermes -z hi", ASK),
]

STILL_FREE = [
    STATUS,
    "emporia status",
    "echo hi | xargs echo",
    "alias ll='ls -l'; ll",
    "alias e=emporia; e status",
    "echo {a,b}",
    "emporia status --json | jq '{a: .b}'",
    "echo $'a\\tb'",
    "timeout 5 ls",
    "echo $((1<<2))",
]


@pytest.mark.parametrize(("command", "held"), MUST_HOLD)
def test_a_spelling_the_shell_writes_out_is_held_like_the_plain_command(command, held):
    assert action(command) == held, command


@pytest.mark.parametrize("command", MUST_ALLOW)
def test_a_launcher_or_a_shift_does_not_put_a_plain_read_to_the_person(command):
    assert action(command) is None, command


@pytest.mark.parametrize(("command", "held"), STILL_HELD)
def test_the_controls_stay_held(command, held):
    assert action(command) == held, command


@pytest.mark.parametrize("command", STILL_FREE)
def test_the_controls_stay_free(command):
    assert action(command) is None, command


def test_a_watched_hermes_turn_is_put_to_the_person():
    """`watch` is a launcher like `timeout`: the Hermes it starts is another agent turn."""
    assert action("watch -n 5 hermes chat") == ASK


def test_a_file_an_agent_writes_is_read_the_same_way():
    """A script is held to the words of a command: the spellings count in what a file tool writes too."""
    for content in ("#!/bin/sh\nemporia wallet b{ackup,ob}\n", "#!/bin/sh\nemporia wallet $'\\x62ackup'\n"):
        got = guard.pre_tool_call("write_file", {"path": "run.sh", "content": content}) or {}
        assert got.get("action") in (BLOCK, ASK), content


def test_the_limit_settings_name_only_settings_that_exist():
    """Each name the guard asks about is one the runtime reads; a name nothing reads is any other EMPORIA_ setting,
    which is the person's alone."""
    names = guard._names
    assert not any("ESCROW" in n for n in (*names.LIMIT_SETTINGS, *names.PERSON_SETTINGS, *names.MAINNET_SETTING))
    held = "EMPORIA_" + "ESCROW" + "_NETWORK"
    got = guard.pre_tool_call("terminal", {"command": f"echo {held}=eip155:84532 >> .env"}) or {}
    assert got.get("action") == BLOCK and got.get("message") == guard.PERSON_SETTING
    asked = guard.pre_tool_call("terminal", {"command": "echo EMPORIA_TEMPO_RPC_URL=https://rpc.example >> .env"}) or {}
    assert asked.get("action") == BLOCK       # rel-inl2 (changes-fix2g.jsonl): a limit setting named anywhere is refused, no longer asked


@pytest.mark.parametrize("command, held", [
    ("echo hermes; python -c", None), ("hermes status && python3 x -c", None), ("sudo python3 -c ; hermes -p a config", ASK),
    ("emporia wallet backup; echo hermes; python -c", BLOCK), ("emporia relay games on; echo hermes; python3 -c", ASK),
])
def test_a_python_dash_c_with_no_code_after_it_is_read_like_any_other_command(command, held):
    """A statement that names `hermes` beside a `python ... -c` ending the command used to raise inside the hook
    (the code after `-c` was looked up past the last word), so the rules after it never ran."""
    assert action(command) == held
