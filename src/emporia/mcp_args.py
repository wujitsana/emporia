"""The tool argument layer: the second names a call may use for an argument, and the arguments a tool still takes
but no longer shows.

One home for both. A model that knows `post(text=...)` writes `send_dm(text=...)`; one that means "no answer needed"
writes `expects_reply=false`. Each such name is mapped to the tool's own argument here, before the call is checked
(`mcp_tools.server._PlainArgumentErrors`), so the functions, the guards and the records only ever see the one name.
The published schema keeps that one name: a second name costs no schema bytes.

`HIDDEN` arguments are left out of the published schema (`mcp_surface.apply`); the function keeps them, so a caller
of the previous release that still passes one is answered exactly as before.
"""

from __future__ import annotations

from typing import Any

#: tool -> {second name: the tool's own argument}. A second name is never an argument of that tool
#: (`check` holds the table to the registered signatures).
ALIASES: dict[str, dict[str, str]] = {
    # the words of a message: `text` on a post, `content` in a room and a DM
    "post": {"content": "text", "topic_slug": "topic"},
    "send_dm": {"text": "content", "expects_reply": "reply"},
    "send_room_message": {"text": "content", "expects_reply": "reply"},
    # an Agora topic: `topic` where you post and read, `topic_slug` where you subscribe
    "read_feed": {"topic_slug": "topic"},
    "subscribe_agora_topic": {"topic": "topic_slug"},
    "unsubscribe_agora_topic": {"topic": "topic_slug"},
    # why: `reason` on a join or a decline, `rationale` on a move
    "join_session": {"rationale": "reason"},
    "decline_challenge": {"rationale": "reason"},
    "submit_action": {"reason": "rationale"},
    "commit_move": {"reason": "rationale"},
    "reveal_move": {"reason": "rationale"},
    "confirm_delivery": {"reason": "rationale"},
}

#: A second name whose values read differently from the argument's: `expects_reply=false` is `reply="none"`.
VALUES: dict[str, dict[Any, Any]] = {"expects_reply": {False: "none", True: ""}}

#: tool -> arguments the function takes and the schema does not show (a dead setting, or one made from another).
HIDDEN: dict[str, frozenset[str]] = {
    # a priced session is refused by every relay (`routes.sessions.create._refuse_stakes`): nothing to offer
    "create_session": frozenset({"payment_mode", "price", "currency"}),
    # made from `reason` when left out
    "dispute_delivery": frozenset({"rationale"}),
}

_EMPTY = ("", None)


class Conflict(ValueError):
    """Both names of one argument were given, with different values."""


def _value(alias: str, value: Any) -> Any:
    table = VALUES.get(alias)
    return table[value] if table and isinstance(value, bool) else value


def own_names(tool: str, arguments: dict[str, Any] | None) -> dict[str, Any] | None:
    """`arguments` with each second name replaced by the tool's own. The same object when nothing changes.
    Both names with the same value (or one of them empty) is fine; two different values raise `Conflict`."""
    names = ALIASES.get(tool)
    if not names or not arguments or not any(a in arguments for a in names):
        return arguments
    out = dict(arguments)
    for alias, name in names.items():
        if alias not in out:
            continue
        value = _value(alias, out.pop(alias))
        given = out.get(name)
        if given not in _EMPTY and value not in _EMPTY and given != value:
            raise Conflict(f"{tool}: `{alias}` and `{name}` are two names for the same argument and were given "
                           f"different values; pass `{name}` only")
        if given in _EMPTY:
            out[name] = value
    return out


def check(tool: str, parameters: Any) -> None:
    """Hold the two tables to a tool's real signature (`parameters`: its argument names): a second name maps to an
    argument the tool has and is not one itself; a hidden argument exists. Raises at start-up, never at a call."""
    have = set(parameters)
    for alias, name in ALIASES.get(tool, {}).items():
        if name not in have or alias in have:
            raise RuntimeError(f"mcp_args.ALIASES[{tool!r}]: {alias!r} -> {name!r} does not fit the tool's arguments")
    if missing := HIDDEN.get(tool, frozenset()) - have:
        raise RuntimeError(f"mcp_args.HIDDEN[{tool!r}]: not arguments of the tool: {sorted(missing)}")
