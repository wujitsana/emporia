"""What the adapter says back about each notice the bridge wrote, so a message is marked read when Hermes has it.

The adapter (`hermes_plugin/emporia/turn_flight.Receipts`) may hold a notice for the turn that is running, and may let it
go. Written is therefore not handed over. An adapter that answers says so in its first line on the bridge's standard
input, `{"v": 1, "receipts": true}`; from then on a line with a `receipt` is answered with `{"v": 1, "handed": [...]}` or
`{"v": 1, "dropped": [...]}`. An adapter from before 2.1.4 gives the bridge no input: nothing is asked, and a frame is
read once its line is written, as before."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import stat
import sys
from collections.abc import Callable
from typing import Any, TextIO

logger = logging.getLogger("emporia.bridge")

VERSION = 1
#: The adapter writes its first line as it starts the bridge, so it is there long before this runs out.
FIRST_LINE_S = 2.0


def answer_stream() -> TextIO | None:
    """The process's standard input, kept to the bridge: a private copy, and nothing in its place, so a child the
    bridge starts can take no line of it. Only a pipe or a socket is an adapter that may answer; anything else (/dev/null
    from an adapter before 2.1.4, a terminal, no input at all) is left as it is, and nothing waits for a first line."""
    try:
        kind = os.fstat(0).st_mode
        if not (stat.S_ISFIFO(kind) or stat.S_ISSOCK(kind)):
            return None
        own = os.dup(0)                 # not inherited by a child (PEP 446)
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
        sys.stdin = open(0, encoding="utf-8", closefd=False)
        return os.fdopen(own, encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def _parsed(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) and data.get("v") == VERSION else {}


class Answers:
    """The adapter's answers, given to the read marks of the relay each frame came from (`marks_of(url)`)."""

    def __init__(self, marks_of: Callable[[str], Any]) -> None:
        self._marks_of = marks_of
        self._then: dict[str, dict[str, Callable[[], Any] | None]] = {}     # receipt -> the step for each answer
        self._reading: asyncio.Task | None = None
        self._pipe: asyncio.BaseTransport | None = None

    @classmethod
    async def opened(cls, stream: TextIO | None, marks_of: Callable[[str], Any]) -> Answers:
        """Listening when the adapter's first line says it answers; asking for nothing otherwise."""
        self = cls(marks_of)
        if stream is None:
            return self
        reader = asyncio.StreamReader()
        try:
            self._pipe, _ = await asyncio.get_running_loop().connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(reader), stream)
            first = _parsed(await asyncio.wait_for(reader.readline(), FIRST_LINE_S))
        except (OSError, ValueError, TimeoutError):      # no pipe (an adapter from before gives /dev/null), or a silent one
            first = {}
        if first.get("receipts") is True:
            self._reading = asyncio.create_task(self._read(reader))
        else:
            self.close()
        return self

    def awaits(self, url: str, inbox_id: str) -> bool:
        """Whether a line of this inbox id is with the adapter and not answered yet (the relay chooses the ids)."""
        return self._reading is not None and bool(inbox_id) and (
            inbox_id in self._marks_of(url).written or json.dumps([url, inbox_id]) in self._then)

    def expect(self, url: str, inbox_id: str, then: Callable[[], Any] | None = None,
               lost: Callable[[], Any] | None = None) -> str:
        """The receipt a frame's line asks for; "" when this adapter gives none, or the frame has no inbox id. `then`
        runs once the adapter says `handed`, `lost` once it says `dropped`."""
        if self._reading is None or not inbox_id:
            return ""
        self._marks_of(url).write(inbox_id)
        receipt = json.dumps([url, inbox_id])
        if then is not None or lost is not None:
            self._then[receipt] = {"handed": then, "dropped": lost}
        return receipt

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while True:
            try:
                raw = await reader.readline()
            except ValueError:                           # a line past the reader's limit: left out
                continue
            if not raw:
                return
            line = _parsed(raw)
            for word in ("handed", "dropped"):
                for receipt in line.get(word) or ():
                    with contextlib.suppress(ValueError, TypeError):
                        url, inbox_id = json.loads(receipt)
                        self._marks_of(str(url)).answered(str(inbox_id), handed=word == "handed")
                        if step := (self._then.pop(receipt, None) or {}).get(word):
                            try:
                                await asyncio.to_thread(step)
                            except Exception:           # best effort: never an end to the answers
                                logger.debug("the step after an answer failed", exc_info=True)

    def close(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
        if self._pipe is not None:
            self._pipe.close()
