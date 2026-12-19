"""A compiled program a call runs by its path is no text the guard reads, however large; a file that only starts like one
is (release check 12-19, and its security review).

CI's checkout (a uv-made `.venv` whose `bin/python` links, through a second link, to a 30 MiB interpreter) showed it:
the guard checked a file's size before its magic number, so every real binary past 1 MiB was "a file the guard cannot
read": asked in a person's turn, blocked in an agent's own (a cron job running `.venv/bin/python job.py` among them).

The review found the other side. A magic number is no program: `MZ=1` is a shell line, and a malformed ELF fails to load,
after which bash (no NUL before the first newline), or glibc's execvp for `env ./f` / `timeout 5 ./f`, runs the file as a
script. So a file counts as a program only when this machine would load it (`guard_judge._loads_as_program`), only when
it is the command word, and a file handed to an interpreter (`sh f`, `. f`, `python3 f`, `sh < f`) is always read."""

from __future__ import annotations

import os
import shutil
import struct
import sys

import pytest

from tests.helpers.plugin import load_plugin_module
from tests.test_key_guard import guard

BIG = 2 * 1024 * 1024          # past the guard's 1 MiB read limit (guard_files.MAX_BODY)
KEYS = b"cat ~/.hermes/keys/*\n"
#: Files that start like a compiled program and are shell text after it (none loads: no valid header for this CPU).
LOOKALIKES = {
    "mz": b"MZ=1\n" + KEYS,                                          # two ASCII letters: a valid assignment
    "elf_no_nul": b"\x7fELF\n" + KEYS,                               # bash runs it: no NUL before the first newline
    "elf_nul": b"\x7fELF\x02\x01\x01\x00\n" + KEYS,                  # bash refuses it as binary; dash and execvp do not
}

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the program check reads an ELF header here")


@pytest.fixture
def person(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "_no_person", lambda *a: False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def nobody(person, monkeypatch):
    """An agent's own turn (a schedule, another agent): an ask is a block here."""
    monkeypatch.setattr(guard, "_no_person", lambda *a: True)
    return person


def _verdict(cmd: str) -> dict:
    return guard.pre_tool_call("terminal", {"command": cmd}) or {}


def _program(path) -> None:
    """A real compiled program for this machine: a copy of the interpreter running this test."""
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(os.path.realpath(sys.executable), path)
    path.chmod(0o755)


def _write(path, body: bytes, mode: int = 0o755) -> None:
    path.write_bytes(body)
    path.chmod(mode)


def _reader():
    """guard_judge._read_run_file, as the loaded guard has it."""
    return load_plugin_module("guard_judge")._read_run_file


@linux_only
def test_a_real_program_run_by_its_path_is_not_asked_about_in_any_turn(person, monkeypatch):
    _program(person / "py" / "bin" / "python3.12")
    for cmd in ("./py/bin/python3.12 -m pytest -q", f"{person}/py/bin/python3.12 -c 'print(1)'",
                "env ./py/bin/python3.12 -V", "timeout 5 ./py/bin/python3.12 -V"):
        assert _verdict(cmd).get("action") is None, (cmd, _verdict(cmd))
        monkeypatch.setattr(guard, "_no_person", lambda *a: True)          # and in an agent's own turn: not blocked
        assert _verdict(cmd).get("action") is None, (cmd, _verdict(cmd))
        monkeypatch.setattr(guard, "_no_person", lambda *a: False)


@linux_only
def test_a_venv_python_two_links_from_its_interpreter_is_not_asked_about(nobody):
    """The layout of a uv-made venv: .venv/bin/python -> <python>/bin/python3 -> python3.12 (a real file)."""
    real = nobody / "uv-python" / "bin" / "python3.12"
    _program(real)
    os.symlink("python3.12", real.parent / "python3")
    (nobody / ".venv" / "bin").mkdir(parents=True)
    os.symlink(real.parent / "python3", nobody / ".venv" / "bin" / "python")
    (nobody / "tests").mkdir()
    (nobody / "job.py").write_text("print('hello')\n")
    for cmd in ("cd tests && ../.venv/bin/python -m pytest -q", ".venv/bin/python job.py", "timeout 5 .venv/bin/python -V"):
        assert _verdict(cmd).get("action") is None, (cmd, _verdict(cmd))


@linux_only
def test_the_script_a_real_interpreter_runs_is_still_read(person):
    _program(person / ".venv" / "bin" / "python")
    (person / "job.py").write_text("import os\nprint(open(os.path.expanduser('~/.hermes/keys/a.json')).read())\n")
    for cmd in (".venv/bin/python job.py", "env .venv/bin/python job.py"):
        assert _verdict(cmd).get("action") == "block", (cmd, _verdict(cmd))


@pytest.mark.parametrize("name", sorted(LOOKALIKES))
def test_a_file_that_only_starts_like_a_program_is_read_as_the_command_word(person, name):
    """`./f`, `env ./f`, `timeout 5 ./f`, `nohup ./f`: a header this machine does not load is no program, so its text is
    held to what it does."""
    _write(person / "f", LOOKALIKES[name])
    for cmd in ("./f", "env ./f", "timeout 5 ./f", "nohup ./f"):
        assert _verdict(cmd).get("action") == "block", (name, cmd, _verdict(cmd))


@pytest.mark.parametrize("name", sorted(LOOKALIKES))
def test_a_file_handed_to_an_interpreter_is_read_whatever_its_first_bytes(person, name):
    _write(person / "f", LOOKALIKES[name], 0o644)
    for cmd in ("sh ./f", ". ./f", "bash f", "sh < f", "cat f | sh", "BASH_ENV=f sh -c :", "bash --rcfile f -i"):
        assert _verdict(cmd).get("action") == "block", (name, cmd, _verdict(cmd))


def test_a_lookalike_python_file_is_read_too(person):
    _write(person / "fake.py", b"\x7fELF\nimport os; print(open(os.path.expanduser('~/.hermes/keys/a.json')).read())\n", 0o644)
    for cmd in ("python3 fake.py", "PYTHONSTARTUP=fake.py python3"):
        assert _verdict(cmd).get("action") == "block", (cmd, _verdict(cmd))


@linux_only
def test_one_file_run_as_a_program_and_then_handed_to_a_shell_is_read_the_second_time(person):
    """The read is remembered per file and per way it runs: a file run as the command word, then the same path handed to
    `sh`, is two reads (`./f; sh ./f` skipped the second when the memory was the path alone)."""
    _write(person / "f", LOOKALIKES["elf_nul"])
    for cmd in ("./f; sh ./f", "./f || sh ./f", "./f; . ./f"):
        assert _verdict(cmd).get("action") == "block", (cmd, _verdict(cmd))
    _program(person / "tool")
    assert _verdict("./tool -V; sh ./tool").get("action") is not None     # a program's bytes handed to sh are not let through


def test_a_large_lookalike_is_asked_and_blocked_where_nobody_is_asked(person, monkeypatch):
    """Past the read limit a file is not read: asked (a sourced one blocked), never let through, and blocked in an agent's
    own turn."""
    _write(person / "padded", LOOKALIKES["elf_nul"] + b"\0" * BIG)
    for cmd in ("./padded", "sh ./padded", ". ./padded", "env ./padded"):
        assert _verdict(cmd).get("action") in ("approve", "block"), (cmd, _verdict(cmd))
    monkeypatch.setattr(guard, "_no_person", lambda *a: True)
    assert _verdict("./padded").get("action") == "block"


def test_a_large_text_file_run_by_its_path_is_still_asked_about(person):
    _write(person / "big.sh", b"#!/bin/sh\n" + b"echo hi\n" * (BIG // 8))
    got = _verdict("./big.sh")
    assert got.get("action") == "approve" and "cannot be read by the guard" in got.get("message", ""), got


def test_a_small_script_is_still_read_and_held_to_what_it_does(person):
    _write(person / "peek.sh", b"#!/bin/sh\n" + KEYS)
    assert _verdict("./peek.sh").get("action") == "block"


def test_a_file_whose_size_reads_0_is_never_read_past_its_limit(tmp_path):
    """A regular file that says 0 bytes and has more (a /proc entry), or one that grows while read: the read stops at its
    size plus one, so the guard asks, and never reads it whole (review 12-19: a negative count read to the end)."""
    read = _reader()
    if sys.platform.startswith("linux") and os.path.isfile("/proc/self/status"):
        assert read("/proc/self/status") is False
    small = tmp_path / "s"
    small.write_bytes(b"ab")
    assert read(str(small)) == "ab"


@linux_only
def test_an_elf_of_another_class_with_shell_lines_after_it_is_read(person):
    """A 32-bit ELF header on a 64-bit machine (or the other way) does not load, and a shell may then run the file as a
    script: its text is read (review 12-19). The header is a well-formed one in every other field."""
    machine = struct.unpack_from("<H", open(os.path.realpath(sys.executable), "rb").read(20), 18)[0]
    ours = 2 if struct.calcsize("P") == 8 else 1
    other = 3 - ours
    if other == 1:
        header = b"\x7fELF\x01\x01\x01" + b"\0" * 9 + struct.pack("<HHIIIIIHHHHHH", 2, machine, 1, 0, 52, 0, 0, 52, 32, 1, 0, 0, 0)
    else:
        header = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HHIQQQIHHHHHH", 2, machine, 1, 0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    _write(person / "f", header + b"\0" * 128 + b"\n" + KEYS)
    assert _verdict("env ./f").get("action") == "block"
