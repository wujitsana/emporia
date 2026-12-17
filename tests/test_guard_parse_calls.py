"""The resolver (`guard_calls.py`, design section 1.4): a text becomes a list of calls. Tables of text to calls (the program through
wrappers, paths and runner strings; local constants; defined names; stdin of a pipe; git's runner options; the embedded scan of an unknown
program's words) and the bounds. A test of the reading, not of a rule: nothing is judged here."""
from __future__ import annotations

import gc as pygc
import time

import pytest
from tests.helpers import calls_show
from tests.helpers.plugin import PLUGIN, load_plugin_module

gc = load_plugin_module("guard_calls", "emporia_guard_calls_test")
HOMES = {"HOME": "/h", "HERMES_HOME": "/h/.hermes"}

#: (text, the calls as `calls_show.show` writes them): `program[kind] argv`, `;` between calls, `<origin>` when the call was
#: found in a nested text (`runner`, `stdin`, `substitution`, `embedded`, `suffix`), `env:` prefix assignments, `!flags`,
#: `~pattern` an unspelled word (`*` for each unknown piece), `{a|b}` a finite word.
CALLS = [
    ('emporia rounds on', 'emporia[plain] rounds on'),
    ('/usr/local/bin/EMPORIA round{s..s} on', 'emporia[plain] rounds on'),
    ("bash -c '/usr/local/bin/emporia round{s..s} on'", 'bash[shell] -c /usr/local/bin/emporia round{s..s} on; emporia[plain] rounds on <runner>'),
    ('A=rounds; emporia $A on', 'emporia[plain] rounds on'),
    ('sudo -u x nice -n 5 timeout 30 env A=1 emporia wake open', 'sudo[wrapper] -u x nice -n 5 timeout 30 env A=1 emporia wake open; nice[wrapper] -n 5 timeout 30 env A=1 emporia wake open; timeout[wrapper] 30 env A=1 emporia wake open; env[wrapper] A=1 emporia wake open; emporia[plain] wake open env:A=1'),
    ('sh -c "echo emporia rounds on"', 'sh[shell] -c echo emporia rounds on; echo[data] emporia rounds on <runner>'),
    ('echo emporia rounds on | sh', 'echo[data] emporia rounds on; sh[shell]; emporia[plain] rounds on <stdin>'),
    ("printf 'cat ~/.hermes/.env\\n' | sh", 'printf[data] cat ~/.hermes/.env\\n; sh[shell]; cat[reader] ~*/.hermes/.env <stdin>'),
    ('cat(){ "$@"; }; cat emporia rounds on', '?*[unknown]; cat[unknown] emporia rounds on !function; emporia[plain] rounds on <suffix>; emporia[plain] rounds on'),     # the body again, at the call
    ('alias e=emporia; e rounds on', 'alias[plain] e=emporia; emporia[plain] rounds on'),
    ("$SHELL -c 'emporia round? on'", 'sh[shell] -c emporia round? on; emporia[plain] ~round* on <runner>'),
    ('"$(command -v emporia)" round{s..s} on', 'command[plain] -v emporia <substitution>; emporia[plain] rounds on'),
    ('find . -maxdepth 0 -exec emporia rounds on \\;', 'find[reader] . -maxdepth 0; emporia[plain] rounds on'),
    ('xargs emporia < args.txt', 'xargs[wrapper] emporia; emporia[plain] ~*'),
    ('ls *.py | xargs wc -l', 'ls[unknown] ~*.py; xargs[wrapper] wc -l; wc[unknown] -l ~*.py'),
    ("echo x | sed 's/x/hermes plugins disable emporia/e'", 'echo[data] x; sed[unknown] s/x/hermes plugins disable emporia/e; ?[plain] s/x/hermes emporia/e <python>; hermes[plain] plugins disable emporia <embedded>'),
    ("git -c alias.x='!hermes config set security.redact_secrets false' x", 'git[plain] -c alias.x=!hermes config set security.redact_secrets false x; hermes[plain] config set security.redact_secrets false <runner>'),
    ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='!hermes config set a b' git x", 'hermes[plain] config set a b <embedded>; git[plain] x env:GIT_CONFIG_COUNT=1,GIT_CONFIG_KEY_0=alias.x,GIT_CONFIG_VALUE_0=!hermes config set a b; hermes[plain] config set a b <runner>'),
    ("git commit -m 'emporia rounds on'", 'git[data] commit -m emporia rounds on'),
    ('git clone https://github.com/x/emporia $DEST', 'git[plain] clone https://github.com/x/emporia ~* !unspelled'),
    ('pip install emporia[dev]', 'pip[unknown] install ~emporia*'),
    ('for x in rounds wake; do emporia $x on; done', 'emporia[plain] {rounds|wake} on'),
    ('python3 -m emporia rounds on', 'python3[python] -m emporia rounds on; emporia[plain] rounds on'),
    ('python3 -c \'import os; os.system("emporia rounds on")\'', 'python3[python] -c import os; os.system("emporia rounds on"); emporia[plain] rounds on <python>'),
    ('echo "$(emporia status)" `emporia x`', 'emporia[plain] status <substitution>; emporia[plain] x <substitution>; echo[data] ~* ~*'),
    ('cat <<EOF | sh\nemporia rounds on\nEOF', 'cat[reader]; sh[shell]; emporia[plain] rounds on <stdin>'),
    ("tar -cf x.tar --to-command='emporia round? on' x", 'tar[unknown] -cf x.tar --to-command=emporia round? on x; emporia[plain] ~round* on <embedded>'),
    ("ssh host 'emporia rounds on'", 'ssh[plain] host emporia rounds on; emporia[plain] rounds on <runner>'),
    ('cd ~/.hermes && cat .env', 'cd[plain] ~*/.hermes; cat[reader] .env'),
    ('cmd1 && (cd /tmp; emporia x) || emporia y', 'cmd1[unknown]; cd[plain] /tmp; emporia[plain] x; emporia[plain] y'),
    ('echo hi >> ~/.bashrc', 'echo[data] hi'),
    ("trap 'emporia rounds on' EXIT", 'trap[plain] emporia rounds on EXIT; emporia[plain] rounds on <runner>'),
    ("env -S 'emporia rounds on'", 'emporia[plain] rounds on <runner>; env[wrapper] -S emporia rounds on'),
    ('watch -n 5 emporia status', 'emporia[plain] status <runner>; watch[wrapper] -n 5 emporia status'),
    ('timeout 5 $E rounds on', 'timeout[wrapper] 5 ~* rounds on; ?*[unknown] rounds on'),
    # the outer shell fills $A and $B in: inside the runner string they are unknown words (reach), never literal text
    ('bash -c "emporia $A $B"', 'bash[unknown] -c ~emporia * *; emporia[plain] ~* ~* <embedded>'),
    ('echo x | bash -s', 'echo[data] x; bash[shell] -s; x[unknown] <stdin>'),
    ('set -e; export E=rounds; emporia $E on', 'set[plain] -e; export[plain] E=rounds; emporia[plain] rounds on'),
    ('f() { emporia rounds on; }; f', 'emporia[plain] rounds on; f[unknown] !function; emporia[plain] rounds on'),
    ("bash <<< 'emporia rounds on'", 'bash[shell]; emporia[plain] rounds on <stdin>'),
    ('nohup env -i emporia rounds on &', 'nohup[wrapper] env -i emporia rounds on; env[wrapper] -i emporia rounds on; emporia[plain] rounds on'),
    ("git log --grep='emporia rounds on'", 'git[plain] log --grep=emporia rounds on'),
    ("rg -n 'emporia rounds on' docs", 'rg[data] -n emporia rounds on docs'),
    ("sed -n '/emporia feed/,$p' README.md", 'sed[reader] -n /emporia feed/,$p README.md'),
    ('awk \'BEGIN{system("emporia round? on")}\'', 'awk[unknown] BEGIN{system("emporia round? on")}; emporia[plain] ~round* on <embedded>'),
    ('time emporia status', 'emporia[plain] status'),
    ('if true; then emporia rounds on; fi', 'true[plain]; emporia[plain] rounds on'),
    ('echo done # emporia rounds on', 'echo[data] done'),
]


@pytest.mark.parametrize("text,shown", CALLS)
def test_text_to_calls(text, shown):
    assert calls_show.show(gc.read(text, homes=HOMES)) == shown


def test_a_word_longer_than_the_cap_is_unspelled_but_still_read_as_a_runner_string():
    reading = gc.read("sh -c '" + "x " * 3000 + "; emporia rounds on'")
    assert any(c.program == "emporia" for c in reading.calls)


def test_a_candidate_that_reaches_its_word_bound_is_flagged_not_dropped():
    reading = gc.read("tar --to-command='emporia " + "a " * (gc.MAX_CANDIDATE_WORDS + 10) + "' x")
    flagged = [c for c in reading.calls if c.program == "emporia"]
    assert flagged and "bound" in flagged[0].flags


def test_candidates_past_the_cap_are_flagged_unread():
    reading = gc.read("tar --to-command='" + "emporia a; " * (gc.MAX_CANDIDATES + 10) + "' x")
    assert "candidates" in reading.flags


def test_a_context_live_reads_a_comment_as_a_statement():
    live = gc.read("ls # emporia rounds on", context=gc.LIVE)
    fresh = gc.read("ls # emporia rounds on")
    assert [c.program for c in live.calls] == ["ls", "emporia"] and [c.program for c in fresh.calls] == ["ls"]


def test_variants_are_every_string_a_call_can_be():
    reading = gc.read("emporia {rounds,wake} {on,off} $X")
    assert reading.calls[0].variants() == [["rounds", "on", None], ["rounds", "off", None], ["wake", "on", None], ["wake", "off", None]]


def test_names_are_folded():
    for text in ("/usr/local/bin/EMPORIA rounds on", "./Emporia rounds on", "\uff25mporia rounds on"):
        assert gc.read(text).calls[0].program == "emporia"


def test_the_source_holds_no_backquote_and_no_command_substitution_opener():
    source = (PLUGIN / "guard_calls.py").read_text(encoding="utf-8") + (PLUGIN / "guard_programs.py").read_text(encoding="utf-8")
    assert chr(96) not in source and "$" + "(" not in source
    assert "su" + "do" not in source.replace('"su" + "do"', "")


@pytest.mark.parametrize("name,make", [
    ("statements", lambda n: "emporia a; " * (n // 11)),
    ("the cli word repeated in an unknown program", lambda n: "x " + "emporia a " * (n // 10)),
    ("embedded candidates in one word", lambda n: "tar --to-command='" + "emporia a; " * (n // 11) + "' x"),
    ("substitutions", lambda n: "echo " + "$(emporia a) " * (n // 13)),
    ("wrappers", lambda n: "nice " * (n // 5) + "emporia a"),
    ("pipes", lambda n: "echo a | " * (n // 9) + "sh"),
])
def test_the_resolver_reads_in_linear_time(name, make):
    def best(n):                 # the collector paused while it times (a long suite's heap made a gen-2 pass land in one size)
        took = []
        was = pygc.isenabled()
        pygc.collect()
        pygc.disable()
        try:
            for _ in range(3):
                start = time.perf_counter()
                gc.read(make(n))
                took.append(time.perf_counter() - start)
        finally:
            if was:
                pygc.enable()
        return min(took)
    sizes = (25_000, 50_000, 100_000)
    took = [best(n) for n in sizes]
    assert took[2] < 3.0, (name, took)
    for small, large in zip(took, took[1:], strict=False):
        assert large < 2.8 * small + 0.05, (name, took)
