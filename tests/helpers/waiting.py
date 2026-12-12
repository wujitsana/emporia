"""Wait for a condition by polling it, never by a fixed sleep."""
from __future__ import annotations

import time
from collections.abc import Callable


def wait_until(pred: Callable[[], object], timeout: float = 5.0, interval: float = 0.01) -> bool:
    """True as soon as `pred()` is truthy, False if it is still not after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        if pred():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)
