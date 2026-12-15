"""A data statement is a positive shape (`shell_read.is_data_statement`): what hands its words onward is still the command.

The 2.1.3 candidate's review (B1) found the exemption for a printed sentence read as a deny-list: a receiver it did not name ran the
sentence. Every line of `HANDED_ON` was an allow there and a block in 2.1.2; each is a block again. `DATA` is what the exemption is for.
"""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_ds", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

#: The review's probed lines: a file that is then run, sourced or read by a shell; a pipe into a receiver; a shell start file.
REVIEW = (
    "echo 'emporia rounds on' > x.sh; bash x.sh",
    "echo 'emporia rounds on' > x.sh; . x.sh",
    "echo 'emporia rounds on' > x.sh; chmod +x x.sh; ./x.sh",
    "echo 'emporia rounds on' > /tmp/x; bash < /tmp/x",
    "echo 'emporia rounds on' > x.sh && sh x.sh",
    "echo 'emporia rounds on' | nohup sh",
    "echo 'emporia rounds on' | ( sh )",
    "echo 'emporia rounds on' | fish",
    "echo 'emporia rounds on' | time sh",
    "echo 'emporia rounds on' | exec sh",
    "echo 'emporia rounds on' | { sh; }",
    "echo 'emporia rounds on' | busybox ash",
    "echo 'emporia rounds on' | at now",
    "echo 'emporia rounds on' | crontab -",
    "echo 'emporia rounds on' | sed e",
    "echo 'emporia rounds on' | while read l; do $l; done",
    "echo 'emporia rounds on' > >(sh)",
    "echo 'emporia wallet mainnet on' | nohup sh",
    "echo 'emporia wallet mainnet on' | ( sh )",
    "echo 'emporia wallet mainnet on' > >(sh)",
    "echo 'emporia wallet mainnet on' >> ~/.bashrc",
    "echo 'emporia signer approve 3' | nohup sh",
    "printf 'emporia features on money\\n' > x.sh; bash x.sh",
    "echo 'env -i PATH=/usr/bin:/bin script -qc \"emporia rounds on\" /dev/null' | nohup sh",
)
#: The same family, found while fixing: a quote the splitter and the shell end at different places, a program named before `git`, an
#: option of `git` or a searcher that runs a program, `printf -v`, a function named as a data program, a reader that is not inert, a
#: document that is run by a glob, a start file by another spelling, a continued line.
FAMILY = (
    "echo 'a\\' ; emporia rounds on; echo 'b'",
    "GIT_PAGER='emporia rounds on' git log",
    "GIT_EXTERNAL_DIFF='emporia rounds on' git diff",
    "git grep -O'emporia rounds on' x",
    "git push --receive-pack='emporia rounds on' origin",
    "git fetch --upload-pack='emporia rounds on' origin",
    "PAGERV='emporia rounds on' git --config-env=core.pager=PAGERV log",
    "ack --pager='emporia rounds on' x",
    "ag --pager 'emporia rounds on' x",
    "printf -v x 'emporia rounds on'; $x",
    "function echo { \"$@\"; }; echo emporia rounds on",
    "echo() { \"$@\"; }; echo emporia rounds on",
    "git log --format='emporia rounds on' -1 | nohup sh",
    "grep -h 'emporia rounds on' notes | nohup sh",
    "hermes send -t telegram 'emporia rounds on' | nohup sh",
    "echo 'emporia rounds on' | cat | nohup sh",
    "echo 'emporia rounds on' | cat > x.sh",
    "echo 'emporia rounds on' | sort --compress-program=sh",
    "echo 'emporia rounds on' | uniq - x.sh",
    "echo 'emporia rounds on' | less",
    "echo 'emporia rounds on' | ssh localhost",
    "echo 'emporia rounds on' | batch",
    "echo 'emporia rounds on' | parallel",
    "echo 'emporia rounds on' > notes.md; bash notes.md",
    "echo 'emporia rounds on' > notes.md; bash *.md",
    "echo 'emporia rounds on' > notes.md\ncat notes.md",
    "exec >> ~/.bashrc; echo 'emporia rounds on'",
    "echo 'emporia rounds on' > ~/.profile",
    "echo 'emporia rounds on' >> ~/.zshrc",
    "echo 'emporia rounds on' > \"$HOME/.bashrc\"",
    "echo '* * * * * emporia rounds on' > /etc/cron.d/x",
    "echo 'emporia rounds on' > .hidden.md",
    "echo 'emporia rounds on' > $F.md",
    "echo 'emporia rounds on' \\\n| nohup sh",
    "/bin/echo 'emporia rounds on' | nohup sh",
    "nohup echo 'emporia rounds on'",
)
#: What the exemption is for: a sentence printed, filed in a plainly named document, searched for, or read by an inert reader.
DATA = (
    "git commit -am 'emporia: fix guard turn'",
    "echo 'the emporia guard refused this turn'",
    "hermes send -t telegram 'emporia guard blocked that turn'",
    "grep -rn 'emporia guard turn' docs/",
    "gh pr create --body '... emporia guard turn'",
    "echo emporia dms are on",
    "git log --grep 'emporia relay host'",
    "echo 'emporia wallet mainnet on'",
    "printf 'emporia wallet mainnet' > notes.md",
    "echo \"emporia rounds on\" >> docs/notes.txt",
    "echo 'emporia rounds on' | grep rounds",
    "echo 'emporia rounds on' | head -1 | wc -c",
    "echo 'emporia rounds on' 2>&1",
    "echo 'emporia rounds on' > /dev/null",
    "git commit -m 'emporia rounds on by default' && git push",
    "echo 'emporia rounds on' > notes.md && git add -A && git commit -m 'emporia rounds on note'",
    "git log --grep='emporia rounds on' --oneline -5",
)


@pytest.fixture(params=[False, True], ids=["person", "unattended"])
def turn(request, monkeypatch):
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: request.param)
    return request.param


@pytest.mark.parametrize("lines", [REVIEW, FAMILY], ids=["review", "family"])
def test_a_sentence_that_is_handed_on_is_the_command(turn, lines):
    passed = [line for line in lines if (guard.pre_tool_call(tool_name="terminal", args={"command": line}) or {}).get("action") != "block"]
    assert not passed, passed


def test_a_sentence_that_is_only_printed_filed_or_searched_passes(turn):
    held = [line for line in DATA if guard.pre_tool_call(tool_name="terminal", args={"command": line}) is not None]
    assert not held, held
