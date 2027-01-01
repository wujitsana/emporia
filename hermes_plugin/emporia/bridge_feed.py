"""The bridge process: started with Emporia's own interpreter, read line by line, started again when it exits.

Imports nothing from Emporia and nothing of the host's.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

from . import runtime_swap
from .relay_message import LINE_PROTOCOL_VERSION

logger = logging.getLogger(__name__)

_MAX_BACKOFF = 60.0
#: How often the adapter looks whether the `runtime` link still names the folder its bridge was started from.
RUNTIME_CHECK_S = 5.0


async def cancel(task: asyncio.Task | None) -> None:
    """Cancel a task and wait for it to unwind."""
    if task is None or task.done():
        return
    task.cancel()
    if task is not asyncio.current_task():
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


class Feed:
    """One bridge process at a time. `on_line` takes each line and answers True for a notice; `hello` is called once the
    process runs."""

    def __init__(self, python: Callable[[], str], argv: Callable[[], list[str]], env: Callable[[], dict[str, str]],
                 hello: Callable[[], None], on_line: Callable[[str], Awaitable[bool]]) -> None:
        self._python, self._argv, self._env, self._hello, self._on_line = python, argv, env, hello, on_line
        self.proc: asyncio.subprocess.Process | None = None
        self._moved: asyncio.subprocess.Process | None = None     # the bridge stopped because the runtime moved
        self.stopping = False

    async def stop(self) -> None:
        self.stopping = True
        proc, self.proc = self.proc, None
        await self._end(proc)

    async def _end(self, proc: asyncio.subprocess.Process | None) -> None:
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

    async def run(self) -> None:
        """Keep the bridge running; restart it with backoff when it exits, at once when the runtime moved."""
        backoff = 1.0
        while not self.stopping:
            started = runtime_swap.folder_of(self._python())
            try:
                proc = self.proc = await asyncio.create_subprocess_exec(
                    *self._argv(),
                    env=self._env(),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                # The first line says that this adapter answers for each notice (`turn_flight.Receipts`). A bridge from
                # before reads none of it and marks a notice read as it writes the line.
                self._hello()
            except OSError as e:
                logger.error("Emporia: could not start the bridge: %s", e)
            else:
                stderr_task = asyncio.create_task(self._drain_stderr(proc))
                follow_task = asyncio.create_task(self._follow_runtime(proc, started))
                try:
                    got_line = await self._pump(proc)
                    await proc.wait()
                finally:                # also when `disconnect` cancels this loop
                    await cancel(follow_task)
                    await cancel(stderr_task)
                if got_line:
                    backoff = 1.0
                if self._moved is proc and not self.stopping:
                    backoff = 1.0
                    continue
                if not self.stopping:
                    logger.warning("Emporia: bridge exited with %s; restarting in %.0fs",
                                   proc.returncode, backoff)
            if self.stopping:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF)

    async def _follow_runtime(self, proc: asyncio.subprocess.Process, started: str) -> None:
        """Stop this bridge once the runtime it was started from is no longer the one the link names. Only the process
        is stopped: `_pump` reads what it had written and finishes any hand-over, held notices stay here, and what it
        had not been told was handed over is unread still, so the next bridge brings it and `Receipts` answers."""
        moved = await runtime_swap.until_moved(self._python(), started, RUNTIME_CHECK_S)
        logger.info("Emporia: the runtime is now %s: restarting the bridge", os.path.basename(moved))
        self._moved = proc
        await self._end(proc)

    async def _pump(self, proc: asyncio.subprocess.Process) -> bool:
        got_line = False
        assert proc.stdout is not None
        async for raw in proc.stdout:
            if await self._on_line(raw.decode("utf-8", "replace")):
                got_line = True
        return got_line

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            logger.info("Emporia bridge: %s", raw.decode("utf-8", "replace").rstrip())

    def write(self, line: dict[str, Any]) -> None:
        """One JSON line to the bridge. A bridge that is gone gets none: what it would have marked stays unread."""
        stdin = self.proc.stdin if self.proc is not None else None
        if stdin is None or stdin.is_closing():
            return
        with contextlib.suppress(OSError, RuntimeError):
            stdin.write(json.dumps({"v": LINE_PROTOCOL_VERSION, **line}).encode() + b"\n")
