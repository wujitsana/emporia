"""Relay-side helpers the game tests share."""
from __future__ import annotations

import asyncio


def sweep_deadlines() -> None:
    """Run the relay's service-deadline sweep once, as its background loop would."""
    from emporia.routes.sessions import sweep_service_deadlines
    asyncio.run(sweep_service_deadlines())


def true_beacon_sig(rnd: int) -> bytes:
    """The test beacon's true signature of round `rnd`."""
    from tests import beacon_chain as BC
    return BC.active().sig(rnd)
