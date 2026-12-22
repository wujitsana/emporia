"""One clock for the tests that hold a reading to linear time."""
from __future__ import annotations

import gc
import time


def best(fn, times: int = 3) -> float:
    """The best of a few runs in CPU time of this thread, so other work on the machine is not counted (the wall clock failed
    these tests whenever a suite ran beside another job, 12-21), with the collector paused (a long suite's heap made a gen-2
    pass land in one size)."""
    took = []
    was = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        for _ in range(times):
            start = time.thread_time()
            fn()
            took.append(time.thread_time() - start)
    finally:
        if was:
            gc.enable()
    return min(took)
