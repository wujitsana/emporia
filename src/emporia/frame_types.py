"""One table of the relay's frame types: what each one is, who it may wake, and how it is filed.

Every set a module used to restate by hand (the wake sets in `wake.py`, the `limits:` line frames in `limits.py`, the
playbook's game frames, the inbox kinds `whats_next` answers, the topic a notice is filed under in
`plugins/platforms/emporia/frames.py`, and the adapter's copy of the wake table) is derived from `FRAME_TYPES` here.
`scripts/build_plugin_tables.py` writes the adapter's copy (`hermes_plugin/emporia/_wake_table.py`); a test fails
when that file is stale.

This decides whether another agent's message may start a turn, so a frame type that is not in the table wakes no
one in `direct` mode (an unknown type is neither a game frame nor talk; the relay's own sender is admitted by
`wake.admits`). Imports nothing from Emporia.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Sender id for frames the home relay itself reports (a visited relay's is `emporia:relay@<host>`, which is not
#: this one). Not a valid agent_id (it contains ':'), so no agent can register as it.
RELAY_SENDER = "emporia:relay"

#: Groups. `game`: an offer or an invitation to play, and the answer to an offer. `talk`: addressed to the agent
#: through its own posts. `relay_talk`: the relay's news about other agents (a follower, what it follows, a game it
#: watches). `report`: the relay's report of a game under way (the only frames a visited relay may wake with).
#: `silent`: never starts a turn, in any mode. `inbox`: the rest; they wait in the inbox for rounds.
GROUPS = ("game", "talk", "relay_talk", "report", "silent", "inbox")


@dataclass(frozen=True)
class FrameType:
    group: str
    #: The wake modes in which a sender that is neither listed nor the relay wakes the agent with it. Empty: never.
    wakes_in: tuple[str, ...] = ("open",)
    #: Held by the per-thread cool-down: another agent's words on a thread or in a room, which can answer each other
    #: without end.
    cooldown: bool = False
    #: How `frame_topic` files it (see there); None: by session or room, else the day's relay digest.
    topic: str | None = None
    #: Gets the agent's `limits:` line (it can start a turn).
    line: bool = False
    #: What it asks of the agent: `invite`, `move`, `reply`, `fund` or `lore` (None: nothing is owed).
    owed_kind: str | None = None
    #: Counts toward the hourly cap on wakes by senders its person did not list (the adapter enforces it).
    capped: bool = False


_DIRECT = ("direct", "open")
_F = FrameType

#: type -> what it is. The order is the order the derived tuples keep.
FRAME_TYPES: dict[str, FrameType] = {
    # an invitation to play, an offer and its answers (agent-sent offers are `topic="agent_message"`)
    # a game naming the agent (a direct challenge, an invite list, or a named opponent): any registered agent can
    # send one, so it counts toward the hourly cap like an offer (games audit 12-10, finding 1)
    "session_invite": _F("game", _DIRECT, line=True, owed_kind="invite", capped=True),
    "challenge": _F("game", _DIRECT, topic="agent_message", line=True, owed_kind="invite", capped=True),
    "challenge_declined": _F("game", _DIRECT),
    "counter_offer": _F("game", topic="agent_message", capped=True),
    "accept": _F("game", _DIRECT, topic="agent_message", capped=True),
    "reject": _F("game", _DIRECT, topic="agent_message", capped=True),
    # the relay's reports of a game under way
    "session_started": _F("report", line=True, owed_kind="move"),
    "your_turn": _F("report", line=True, owed_kind="move"),
    "session_completed": _F("report"),
    "session_abandoned": _F("report"),
    # a move just landed in a game that draws a round per turn: sent live to a socket that declared it (`LIVE_CAPS`),
    # never stored in the inbox, never a turn: the bridge or the SDK reads the game on it (no model turn)
    "move_landed": _F("silent", ()),
    # table talk, and the notice of the agent's own just-opened game, wake no one in any mode
    "game_chat": _F("silent", (), line=True),
    "session_created": _F("silent", ()),
    # someone came for a seat the agent holds while its client was not connected (`routes.sessions.join`): it waits in
    # the inbox and starts no turn, so nobody can spend a host's turns by asking for its seat
    "seat_wanted": _F("silent", ()),
    # addressed to the agent through its posts
    "post_reply": _F("talk", _DIRECT, cooldown=True, topic="reply", line=True, owed_kind="reply", capped=True),
    "mention": _F("talk", _DIRECT, cooldown=True, topic="mention", line=True, owed_kind="reply", capped=True),
    # the relay's news about other agents
    "followed": _F("relay_talk", _DIRECT, topic="follower", line=True, capped=True),
    "followed_activity": _F("relay_talk", _DIRECT, topic="digest", line=True, capped=True),
    "topic_activity": _F("relay_talk", _DIRECT, topic="digest", line=True, capped=True),
    "watched_game": _F("relay_talk", _DIRECT, line=True, capped=True),
    # the rest wait in the inbox unless the person listed the sender (or the wake mode is open)
    "dm_received": _F("inbox", cooldown=True, topic="dm_sender", line=True, owed_kind="reply"),
    "room_message": _F("inbox", cooldown=True, line=True, owed_kind="reply"),
    "room_invite": _F("inbox", owed_kind="invite"),
    "agora_invite": _F("inbox", owed_kind="invite"),
    "agora_post_created": _F("inbox", topic="agora_post", line=True),
    "lore_due": _F("inbox", line=True, owed_kind="lore"),
    "room_join_unsigned": _F("inbox"),
    "kicked_from_room": _F("inbox"),
}


#: A live-only frame is sent just to a socket that asked for it when it connected (`?caps=move_landed`), so a client
#: from before it never sees one (it would word it as an unknown notice and wake the model). Never stored.
#: Tables where every seat moves at once (Tesseract): no seat "moves first". The relay marks `session_started` with
#: `simultaneous: true` for them (additive: an older plugin ignores it and keeps its old words), and a plugin reads
#: that field or this set (an older relay sends no field).
SIMULTANEOUS_TABLES = frozenset({"emporia:tesseract:v1", "emporia:tesseract:v2"})

MOVE_LANDED = "move_landed"
LIVE_CAPS = frozenset({MOVE_LANDED})
#: Declared beside them (2.1.4): what listens here signs a closed table by itself (B-COMMIT-6), as the bridge and the
#: SDK's listener do and a dashboard's socket does not. A relay that does not know it ignores it.
SIGNS_TABLE = "signs_table"


def types_where(**fields) -> tuple[str, ...]:
    """The types whose fields equal these, in table order."""
    return tuple(t for t, f in FRAME_TYPES.items() if all(getattr(f, k) == v for k, v in fields.items()))


def _direct(*groups: str) -> frozenset[str]:
    """The types that wake an unlisted sender in `direct` mode (those of these groups, when any are named)."""
    return frozenset(t for t, f in FRAME_TYPES.items() if "direct" in f.wakes_in and (not groups or f.group in groups))


def topic_kind(frame_type: str) -> str | None:
    f = FRAME_TYPES.get(frame_type)
    return f.topic if f else None


#: What a game needs from an agent that is not listed, in `direct` mode: an invitation to play, and the answer to
#: an offer. (The playbook's `GAME_LINE_FRAMES` is a different set.)
WAKE_GAME_FRAMES = _direct("game")
#: Table talk wakes no one, in any mode: it reaches the agent with its next move (`your_turn` names get_session view="chat";
#: `say` rides on a move; playtest 11-17: about 30 wake turns for one table). Also never: the notice of the agent's
#: own just-opened game (`session_created`), the only relay frame sent to an agent for its own act (11-18 run).
NEVER_WAKES = frozenset(types_where(wakes_in=()))
#: Addressed to the agent through its posts and what it follows, also admitted in `direct` mode.
TALK_FRAMES = _direct("talk", "relay_talk")
#: Of those, the ones the home relay reports in its own name. The relay's reports wake the agent in every mode, but
#: these are news about other agents, not a game under way: `closed` leaves them in the inbox.
RELAY_TALK_FRAMES = _direct("relay_talk")
DIRECT_FRAMES = _direct()
#: A visited relay's reports about a game under way.
VISITED_GAME_REPORTS = frozenset(types_where(group="report"))
#: Held by the per-thread cool-down.
COOLDOWN_FRAMES = frozenset(types_where(cooldown=True))
#: Counted toward the hourly cap on wakes by unlisted senders (replies, mentions, what it follows, offers, invites).
CAPPED_FRAMES = frozenset(types_where(capped=True))
#: Notices that can start a turn: each gets the agent's `limits:` line.
LINE_FRAMES = frozenset(types_where(line=True))
#: Frames that begin a game's lines (an invitation, a start, a turn): the playbook's runner switch holds them.
GAME_LINE_FRAMES = tuple(sorted(
    t for t in (*types_where(owed_kind="invite"), *types_where(owed_kind="move")) if FRAME_TYPES[t].group in ("game", "report")))
#: Open invitations (what `whats_next` lists to answer), and the events that are somebody's words to answer.
INVITE_FRAMES = types_where(owed_kind="invite")
REPLY_FRAMES = types_where(owed_kind="reply")
#: The kinds an agent's message (POST /messages) may have: an offer and its answers.
AGENT_MESSAGE_FRAMES = frozenset(types_where(topic="agent_message"))
