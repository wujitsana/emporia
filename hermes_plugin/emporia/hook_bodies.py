"""What both entries register that is not a guard module's own hook: the composed hook bodies, the skills and the
redaction patterns.

Imports nothing of the host's.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILLS = ("emporia", "emporia-setup")
#: What Hermes scrubs from logs and transcripts: an agent recovery key (`emporia.key_recovery.RECOVERY_KEY_PREFIX`
#: and 32 bytes as base64url, held equal by a test). Identity and wallet keys have no prefix, so none is added.
REDACTION_PATTERNS = ("emporia-recovery-v1:[A-Za-z0-9_-]{40,}",)


def description(skill_md: Path) -> str:
    """The skill's own one-line description, from its frontmatter."""
    for line in skill_md.read_text(encoding="utf-8").splitlines()[1:]:
        if line.strip() == "---":
            break
        if line.startswith("description:"):
            value = line.split(":", 1)[1].strip()
            return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value
    return ""


def relay_result(result=None, **kwargs):
    """`relay_turn`'s half of the result rewrite, after the hint held notices take from an Emporia tool's answer."""
    from . import _common, relay_turn, turn_flight
    name = str(kwargs.get("tool_name") or "")
    if name.startswith(_common.TOOL_PREFIX):
        with contextlib.suppress(Exception):         # only a hint: never in the way of the redaction
            turn_flight.note_move(relay_turn.data_dir(), name.removeprefix(_common.TOOL_PREFIX), kwargs.get("args"), result)
    return relay_turn.transform_tool_result(result=result, **kwargs)


def subagent_start(parent_session_id: str = "", child_session_id: str = "", **kw) -> None:
    """One handler for the hook: the desktop mark follows the child, and the child takes its parent's standing in
    the turn table (`relay_turn.inherit`; no bypass: Hermes still asks the question). A parent the table does not know
    (after a reload, or evicted) leaves the child in a small bounded set of unknown children (`relay_turn.unknown_child`;
    the child's own `pre_llm_call` adds it too): it is never asked a question, and `relay_turn`'s verdict holds it to
    Emporia's tools only, as a relay-started turn, until it ends (`subagent_stop`). Never for a top-level session. Each
    step in its own try: a failed one leaves the child unknown (no question; the child's own first turn registers it)."""
    from . import desktop_guard, relay_turn
    for step in (lambda: desktop_guard.subagent_start(parent_session_id=parent_session_id,
                                                      child_session_id=child_session_id, **kw),
                 lambda: relay_turn.inherit(parent_session_id, child_session_id)):
        try:
            step()
        except Exception:  # noqa: BLE001
            pass
    return None


def subagent_stop(parent_session_id: str = "", child_session_id: str = "", **kw) -> None:
    from . import desktop_guard, relay_turn
    for step in (lambda: desktop_guard.subagent_stop(parent_session_id=parent_session_id,
                                                     child_session_id=child_session_id, **kw),
                 lambda: relay_turn.forget(child_session_id)):
        try:
            step()
        except Exception:  # noqa: BLE001
            pass
    return None
