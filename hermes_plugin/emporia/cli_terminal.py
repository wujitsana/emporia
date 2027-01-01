"""The person's terminal for one `hermes emporia` command: Ctrl-C, and output that has to be passed on.

Under `register(ctx)` the command runs on Hermes's main thread: Ctrl-C is a KeyboardInterrupt in it, nothing is bound
here, and `ask`, `run` and `call` are `input`, `subprocess.run` and `subprocess.call`. Under `hermes_sdk` the command
runs on a worker thread, which no signal reaches: `bound` gives the fact that Ctrl-C was pressed, and a prompt or a
child then ends with the same KeyboardInterrupt. In a plugin host the command has no output of its own either, so
`bound` also takes where each line goes.

Standard library only.
"""

from __future__ import annotations

import contextlib
import contextvars
import io
import os
import select
import subprocess
import sys
import time
from collections.abc import Callable, Iterator

_POLL_S = 0.1
_GRACE_S = 0.25                                       # what `subprocess.run` gives a child after Ctrl-C
_interrupted: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar("emporia_interrupted", default=None)
_echo: contextvars.ContextVar[Callable[[str], object] | None] = contextvars.ContextVar("emporia_echo", default=None)


class _Lines(io.TextIOBase):
    """A text stream that hands each whole line on; `close_line` hands on what is left."""

    def __init__(self, echo: Callable[[str], object]) -> None:
        self._echo, self._part = echo, ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        *lines, self._part = (self._part + text).split("\n")
        for line in lines:
            self._echo(line)
        return len(text)

    def close_line(self) -> None:
        if self._part:
            self._echo(self._part)
            self._part = ""


@contextlib.contextmanager
def bound(interrupted: Callable[[], bool], echo: Callable[[str], object] | None = None) -> Iterator[None]:
    """Run a command with `interrupted()` saying whether Ctrl-C was pressed and, when `echo` is given, with everything
    printed and every child's output going to it line by line."""
    first, second = _interrupted.set(interrupted), _echo.set(echo)
    lines = _Lines(echo) if echo else None
    try:
        with contextlib.redirect_stdout(lines) if lines else contextlib.nullcontext():
            yield
    finally:
        if lines:
            lines.close_line()
        _interrupted.reset(first)
        _echo.reset(second)


def _check() -> None:
    pressed = _interrupted.get()
    if pressed and pressed():
        raise KeyboardInterrupt


def ask(prompt: str = "") -> str:
    """`input`, which Ctrl-C also ends when a signal cannot reach this thread."""
    if _interrupted.get() is None or not sys.stdin.isatty():
        return input(prompt)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    while True:
        _check()
        try:
            if select.select([sys.stdin], [], [], _POLL_S)[0]:
                break
        except (OSError, ValueError):                 # no select on this stream (Windows)
            break
    _check()
    return input()


def _stop(child: subprocess.Popen) -> None:
    try:
        child.wait(_GRACE_S)
    except subprocess.TimeoutExpired:
        child.kill()


def _wait(child: subprocess.Popen, timeout: float | None) -> tuple:
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        try:
            got = child.communicate(timeout=_POLL_S)
            _check()
            return got
        except subprocess.TimeoutExpired:
            pressed = _interrupted.get()
            if pressed and pressed():
                _stop(child)
                raise KeyboardInterrupt from None
            if end is not None and time.monotonic() >= end:
                child.kill()
                child.communicate()
                raise subprocess.TimeoutExpired(child.args, timeout) from None


def run(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    """`subprocess.run`."""
    if _interrupted.get() is None:
        return subprocess.run(argv, **kwargs)
    timeout = kwargs.pop("timeout", None)
    if kwargs.pop("capture_output", False):
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(argv, **kwargs) as child:
        out, err = _wait(child, timeout)
    return subprocess.CompletedProcess(argv, child.returncode, out, err)


def call(argv: list[str], **kwargs) -> int:
    """`subprocess.call`: a child attached to this command's terminal, or, where there is none, with its output passed
    on line by line."""
    if _interrupted.get() is None:
        return subprocess.call(argv, **kwargs)
    if _echo.get() is None:
        with subprocess.Popen(argv, **kwargs) as child:
            _wait(child, None)
        return child.returncode
    lines = _Lines(_echo.get())
    with subprocess.Popen(argv, **{**kwargs, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}) as child:
        while True:
            if select.select([child.stdout], [], [], _POLL_S)[0]:
                chunk = os.read(child.stdout.fileno(), 65536)
                if not chunk:
                    break
                lines.write(chunk.decode("utf-8", "replace"))
            pressed = _interrupted.get()
            if pressed and pressed():
                _stop(child)
                raise KeyboardInterrupt
    lines.close_line()
    return child.returncode
