"""Whether the person paused Hermes (`hermes pause`, Hermes 1.0.8): new work is on hold until `hermes resume`.

A paused gateway starts no turn: a notice handed to it is answered with the pause line, which nothing reads. So while Hermes
is paused the bridge hands nothing over. A frame then stays unread at the relay, no talk cap is spent, no turn is noted as
handed to the model, and after the resume the bridge connects again so the relay replays what waited (`Gate`).

The answer is Hermes's own when its pause module is loaded in this process (`agent.estop:check_paused`, a name of its
public plugin API): looked up, never imported here. The bridge runs in Emporia's interpreter, where it is not, so the
answer is read as that module reads it: the `ESTOP` file in the profile's home, or in the Hermes root, exists; a file that
cannot be checked counts as paused (Hermes takes it so, and starts no turn). A Hermes that has no pause never writes the
file, and outside Hermes no profile is named: both answer "not paused", which is how it was before.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

#: Hermes's file name (`agent/estop.py`: SENTINEL_NAME).
SENTINEL = "ESTOP"


def sentinels() -> list[Path]:
    """Where Hermes looks: the active profile's home first, then the Hermes root when that is another folder."""
    from emporia import profile_paths
    try:
        home = profile_paths.active()
    except profile_paths.WrongProfile:
        return []
    if home is None:
        return []
    return list(dict.fromkeys([home.path / SENTINEL, home.root / SENTINEL]))


def _present(path: Path) -> bool:
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True          # cannot be checked: paused, as Hermes reads it
    return True


def paused() -> bool:
    """Whether Hermes is paused for this profile. Two stats; nothing is cached."""
    estop = sys.modules.get("agent.estop")
    check = getattr(estop, "check_paused", None)
    if callable(check):
        try:
            return bool(check("emporia", logger))
        except Exception:    # Hermes's answer failed: the files are read instead
            logger.debug("Hermes's pause check failed; reading the files", exc_info=True)
    return any(_present(p) for p in sentinels())


class Gate:
    """The bridge's view of the pause: `holds()` when a frame must wait, `lifted()` once after the pause ended with frames
    waiting (the caller then connects again and the relay replays them)."""

    def __init__(self, check=paused):
        self._check = check
        self._waiting = False

    def holds(self) -> bool:
        if not self._check():
            return False
        if not self._waiting:
            logger.info("Hermes is paused (`hermes pause`): notices wait unread in the inbox until `hermes resume`")
        self._waiting = True
        return True

    def lifted(self) -> bool:
        if not self._waiting or self._check():
            return False
        self._waiting = False
        logger.info("Hermes is running again: reading what waited in the inbox")
        return True
