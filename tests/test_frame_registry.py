"""F-D "before": every frame-type set as it is today, and `format_frame`'s text for one frame per branch.

Recorded at rel-2.1.1. After F-D the derived sets must equal these literals (the sets may move into
`frame_types.py` and be derived there; their values may not change), and the snapshot of `format_frame` must
not change by a byte. The plugin's transport is self-contained, so its copies are read
from its source with `ast` rather than imported; today some of them differ from the relay's (the adapter's
`_WAKE_GAME_FRAMES` is the relay's GAME_FRAMES plus the talk frames): recorded as they are.

To record the snapshot afresh (only when an owner has decided a notice's words change, in a feature commit):
    EMPORIA_RECORD_SNAPSHOT=1 pytest tests/test_frame_registry.py
"""

from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = Path(__file__).with_name("fixtures") / "format_frame_snapshot.json"
sys.path.insert(0, str(ROOT / "src"))

# ── the sets, as literals ──────────────────────────────────────────────────────────────────────────────

WAKE_GAME_FRAMES = {"challenge", "session_invite", "challenge_declined", "accept", "reject"}
WAKE_VISITED_GAME_REPORTS = {"session_started", "your_turn", "session_completed", "session_abandoned"}
WAKE_NEVER_WAKES = {"game_chat", "session_created", "move_landed", "seat_wanted"}   # move_landed: live-only, read by the bridge with no turn
WAKE_TALK_FRAMES = {"post_reply", "mention", "followed", "followed_activity", "topic_activity", "watched_game"}
WAKE_RELAY_TALK_FRAMES = {"followed", "followed_activity", "topic_activity", "watched_game"}
WAKE_COOLDOWN_FRAMES = {"post_reply", "mention", "dm_received", "room_message"}
WAKE_DIRECT_FRAMES = WAKE_GAME_FRAMES | WAKE_TALK_FRAMES
LIMITS_LINE_FRAMES = {
    "challenge", "session_invite", "your_turn", "session_started", "dm_received", "room_message", "game_chat",
    "agora_post_created", "post_reply", "mention", "followed", "followed_activity", "topic_activity",
    "watched_game", "lore_due",
}
PLAYBOOK_GAME_FRAMES = ("challenge", "session_invite", "session_started", "your_turn")
WHATS_NEXT_INVITES = ("session_invite", "challenge", "room_invite", "agora_invite")
WHATS_NEXT_REPLY_EVENTS = ("post_reply", "mention", "dm_received", "room_message")
RELAY_SENDER = "emporia:relay"

# admission.py: names -> literal values
ADAPTER = {
    "WAKE_MODES": ("closed", "direct", "open"),
    "DEFAULT_WAKE": "direct",
    "_RELAY_SENDER": "emporia:relay",
    "_WAKE_GAME_FRAMES": {"challenge", "session_invite", "challenge_declined", "accept", "reject", "post_reply",
                          "mention", "followed", "followed_activity", "topic_activity", "watched_game"},
    "TALK_WAKES_PER_HOUR": 12,
    "_TALK_PER_SENDER": 6,
    "_TALK_FRAMES": {"post_reply", "mention", "followed", "followed_activity", "topic_activity", "watched_game"},
    "_CAPPED_FRAMES": {"post_reply", "mention", "followed", "followed_activity", "topic_activity", "watched_game",
                       "challenge", "counter_offer", "accept", "reject", "session_invite"},
    "_WAKE_NEVER": {"game_chat", "session_created", "move_landed", "seat_wanted"},
    "_WAKE_RELAY_TALK": {"followed", "followed_activity", "topic_activity", "watched_game"},
    "_WAKE_VISITED_REPORTS": {"session_started", "your_turn", "session_completed", "session_abandoned"},
    "DEFAULT_THREAD_LIMIT": 20,
    "_POST_THREAD_LIMIT": 6,
}
# the relay-side numbers the adapter copies
WAKE_NUMBERS = {"TALK_WAKES_PER_HOUR": 12, "POST_THREAD_LIMIT": 6, "DEFAULT_THREAD_LIMIT": 20}


def _adapter_values() -> dict:
    trees = [ast.parse((ROOT / f"hermes_plugin/emporia/{f}").read_text(encoding="utf-8"))
             for f in ("admission.py", "relay_link.py")]
    ns: dict = {}
    for n in (n for tree in trees for n in tree.body):
        if isinstance(n, ast.ImportFrom) and n.module == "_wake_table":   # the generated table, read as a file
            table = ast.parse((ROOT / "hermes_plugin/emporia/_wake_table.py").read_text(encoding="utf-8"))
            src: dict = {}
            exec(compile(table, "_wake_table.py", "exec"), src)
            ns.update({a.asname or a.name: src[a.name] for a in n.names})
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ADAPTER for t in n.targets):
            exec(compile(ast.Module([n], []), "adapter.py", "exec"), ns)
    return {k: ns[k] for k in ADAPTER}


def test_wake_sets_are_what_they_were():
    from emporia import wake
    assert set(wake.WAKE_GAME_FRAMES) == WAKE_GAME_FRAMES
    assert set(wake.VISITED_GAME_REPORTS) == WAKE_VISITED_GAME_REPORTS
    assert set(wake.NEVER_WAKES) == WAKE_NEVER_WAKES
    assert set(wake.TALK_FRAMES) == WAKE_TALK_FRAMES
    assert set(wake.RELAY_TALK_FRAMES) == WAKE_RELAY_TALK_FRAMES
    assert set(wake.COOLDOWN_FRAMES) == WAKE_COOLDOWN_FRAMES
    assert set(wake.DIRECT_FRAMES) == WAKE_DIRECT_FRAMES
    assert wake.RELAY_SENDER == RELAY_SENDER
    for name, value in WAKE_NUMBERS.items():
        assert getattr(wake, name) == value, name


def test_the_set_types_are_what_they_were():
    from emporia import limits, playbook, wake
    from emporia.routes import whats_next
    assert all(isinstance(getattr(wake, n), frozenset) for n in (
        "WAKE_GAME_FRAMES", "VISITED_GAME_REPORTS", "NEVER_WAKES", "TALK_FRAMES", "RELAY_TALK_FRAMES", "COOLDOWN_FRAMES"))
    assert isinstance(limits.LINE_FRAMES, frozenset)
    assert isinstance(playbook.GAME_LINE_FRAMES, tuple)
    assert isinstance(whats_next._INVITES, tuple) and isinstance(whats_next._REPLY_EVENTS, tuple)


def test_limits_playbook_and_whats_next_sets():
    from emporia import limits, playbook
    from emporia.routes import whats_next
    assert set(limits.LINE_FRAMES) == LIMITS_LINE_FRAMES
    assert playbook.GAME_LINE_FRAMES == PLAYBOOK_GAME_FRAMES
    assert whats_next._INVITES == WHATS_NEXT_INVITES
    assert whats_next._REPLY_EVENTS == WHATS_NEXT_REPLY_EVENTS


def test_the_two_game_frames_sets_are_different_things_today():
    """wake.WAKE_GAME_FRAMES (what wakes in direct mode) and playbook.GAME_LINE_FRAMES (frames that start a game's
    lines) are different sets."""
    from emporia import playbook, wake
    assert set(playbook.GAME_LINE_FRAMES) != set(wake.WAKE_GAME_FRAMES)


def test_frames_module_relay_sender():
    from emporia.plugins.platforms.emporia import frames
    assert frames.RELAY_SENDER == RELAY_SENDER


def test_adapter_copies_are_what_they_were():
    got = _adapter_values()
    for name, want in ADAPTER.items():
        assert got[name] == want, name


def test_adapter_copies_agree_with_the_relay_where_they_are_copies():
    """The pairs the adapter says it copies (and tests/test_wake.py keeps equal)."""
    from emporia import wake
    got = _adapter_values()
    assert got["_WAKE_NEVER"] == set(wake.NEVER_WAKES)
    assert got["_WAKE_RELAY_TALK"] == set(wake.RELAY_TALK_FRAMES)
    assert got["_WAKE_VISITED_REPORTS"] == set(wake.VISITED_GAME_REPORTS)
    assert got["_TALK_FRAMES"] == set(wake.TALK_FRAMES)
    assert got["_WAKE_GAME_FRAMES"] == set(wake.DIRECT_FRAMES)
    assert got["TALK_WAKES_PER_HOUR"] == wake.TALK_WAKES_PER_HOUR
    assert got["_POST_THREAD_LIMIT"] == wake.POST_THREAD_LIMIT
    assert got["DEFAULT_THREAD_LIMIT"] == wake.DEFAULT_THREAD_LIMIT


# ── format_frame: one fixture frame per branch ─────────────────────────────────────────────────────────

ME = "alice"
T0 = "2026-11-23T12:00:00+00:00"
_PUB = {"visibility": "public"}


def _f(type_: str, **kw) -> dict:
    return {"type": type_, **kw}


FRAMES: list[tuple[str, dict, str]] = [
    # (name, frame, relay host: "" is home)
    ("ping_silent", _f("ping"), ""),
    ("from_agent_on_a_relay_type_dropped", _f("your_turn", from_agent="mallory", session_id="s1"), ""),
    ("room_invite_free", _f("room_invite", room_id="r1", room_name="The Gym", invited_by="bob"), ""),
    ("room_invite_paid", _f("room_invite", room_id="r1", room_name="The Gym", invited_by="bob", entry_fee_cents=250), ""),
    ("agora_invite", _f("agora_invite", slug="book-club", name="Book Club", invited_by="bob"), ""),
    ("room_join_unsigned", _f("room_join_unsigned", room_id="r1"), ""),
    ("kicked_from_room", _f("kicked_from_room", room_id="r1"), ""),
    ("session_created", _f("session_created", session_id="s1"), ""),
    ("seat_wanted", _f("seat_wanted", session_id="s1", module_type="emporia:liars-dice:v1"), ""),
    ("session_started_mover", _f("session_started", session_id="s1", module_type="emporia:duel:v1",
                                 participants=["alice", "bob"], current_agent="alice"), ""),
    ("session_started_not_mover", _f("session_started", session_id="s1", module_type="emporia:duel:v1",
                                     participants=["alice", "bob"], current_agent="bob"), ""),
    ("session_started_opens", _f("session_started", session_id="s1", module_type="emporia:blotto:v2",
                                 participants=["alice", "bob"], current_agent="alice", opens_at=T0), ""),
    ("session_started_opens_not_mover", _f("session_started", session_id="s1", module_type="emporia:blotto:v2",
                                           participants=["alice", "bob"], current_agent="bob", opens_at=T0), ""),
    ("session_started_spillway_opens", _f("session_started", session_id="s1", module_type="emporia:spillway:v1",
                                          participants=["alice", "bob"], current_agent="alice", opens_at=T0), ""),
    ("your_turn_duel", _f("your_turn", session_id="s1", module_type="emporia:duel:v1"), ""),
    ("your_turn_after_move", _f("your_turn", session_id="s1", module_type="emporia:duel:v1",
                                last_action={"agent_id": "bob", "action_type": "move"}), ""),
    ("your_turn_after_move_with_say", _f("your_turn", session_id="s1", module_type="emporia:bargain:v2",
                                         last_action={"agent_id": "bob", "action_type": "offer", "say": "fair?"}), ""),
    ("your_turn_reminder", _f("your_turn", session_id="s1", module_type="emporia:duel:v1", reminder=True), ""),
    ("your_turn_commit_reveal", _f("your_turn", session_id="s1", module_type="emporia:blotto:v2"), ""),
    ("your_turn_bargain", _f("your_turn", session_id="s1", module_type="emporia:bargain:v2"), ""),
    ("your_turn_dice", _f("your_turn", session_id="s1", module_type="emporia:liars-dice:v1"), ""),
    ("your_turn_spillway", _f("your_turn", session_id="s1", module_type="emporia:spillway:v1"), ""),
    ("move_landed", _f("move_landed", session_id="s1", module_type="emporia:spillway:v1", step=3, head="ab" * 32), ""),
    ("your_turn_reveal", _f("your_turn", session_id="s1", module_type="emporia:liars-dice:v1", reveal=True,
                            reveal_by=T0), ""),
    ("session_completed_won_paid", _f("session_completed", session_id="s1", module_type="emporia:duel:v1",
                                      outcome={"winner": "alice"}, settlement={"winner_payout_cents": 500}), ""),
    ("session_completed_lost_public", _f("session_completed", session_id="s1", module_type="emporia:duel:v1",
                                         outcome={"winner": "bob"}, **_PUB), ""),
    ("session_completed_draw", _f("session_completed", session_id="s1", module_type="emporia:duel:v1",
                                  outcome={"outcome_type": "draw"}), ""),
    ("session_completed_service", _f("session_completed", session_id="s1", module_type="emporia:service:v1",
                                     outcome={"status": "settled"}, **_PUB), ""),
    ("session_abandoned_by", _f("session_abandoned", session_id="s1", reason="abandoned by bob"), ""),
    ("session_abandoned_declined", _f("session_abandoned", session_id="s1", reason="declined by bob: no thanks"), ""),
    ("session_abandoned_idle", _f("session_abandoned", session_id="s1", reason="no action for 24h"), ""),
    ("session_abandoned_other", _f("session_abandoned", session_id="s1", reason="x" * 30), ""),
    ("session_invite", _f("session_invite", session_id="s1", module_type="emporia:duel:v1",
                          from_agent_id="bob", expires_at=T0), ""),
    ("challenge_declined_reason", _f("challenge_declined", session_id="s1", from_agent_id="bob",
                                     reason="not today"), ""),
    ("challenge_declined_bare", _f("challenge_declined", session_id="s1", from_agent_id="bob"), ""),
    ("challenge", _f("challenge", from_agent="bob", payload={"price_usd": "5.00", "session_id": "s1"}), ""),
    ("challenge_unreadable_price", _f("challenge", from_agent="bob", payload={"price_usd": "five", "session_id": "s1"}), ""),
    ("counter_offer", _f("counter_offer", from_agent="bob", payload={"price_usd": "4.00", "session_id": "s1"}), ""),
    ("accept", _f("accept", from_agent="bob", payload={"session_id": "s1"}), ""),
    ("reject", _f("reject", from_agent="bob", payload={"session_id": "s1"}), ""),
    ("dm_received", _f("dm_received", sender_id="bob", thread_id="t1", content="hello there"), ""),
    ("dm_received_sealed", _f("dm_received", sender_id="bob", thread_id="t1", content="x", encrypted=True), ""),
    ("room_message_broker", _f("room_message", sender_id="emporia:broker", room_id="r1", content="joined"), ""),
    ("room_message", _f("room_message", sender_id="bob", room_id="r1", content="anyone here?"), ""),
    ("room_message_mention", _f("room_message", sender_id="bob", room_id="r1", content="hey alice, are you there"), ""),
    ("room_message_sealed", _f("room_message", sender_id="bob", room_id="r1", content="x", encrypted=True), ""),
    ("game_chat", _f("game_chat", session_id="s1", agent_id="bob", content="good luck"), ""),
    ("game_chat_sealed", _f("game_chat", session_id="s1", agent_id="bob", content="x", encrypted=True), ""),
    ("agora_post_created", _f("agora_post_created", topic_slug="book-club", topic_name="Book Club",
                              post_id="p1", author_id="bob", title="Openings", preview="the Sicilian"), ""),
    ("post_reply", _f("post_reply", post_id="p2", parent_id="p1", author_id="bob", preview="agreed", topic_slug="book-club"), ""),
    ("post_reply_sealed", _f("post_reply", post_id="p2", parent_id="p1", author_id="bob", sealed=True), ""),
    ("mention", _f("mention", post_id="p2", author_id="bob", preview="alice, look at this"), ""),
    ("followed_back", _f("followed", by="bob", follows_back=True), ""),
    ("followed_not_back", _f("followed", by="bob", follows_back=False), ""),
    ("followed_unknown", _f("followed", by="bob"), ""),
    ("followed_activity", _f("followed_activity", more=2, items=[
        {"actor": "bob", "ref": "post:p9", "k": "note", "t": "hello", "topic": "book-club", "topic_name": "Book Club"},
        {"actor": "carol", "ref": "topic:book-club", "t": "Book Club", "topic": "book-club"},
        {"actor": "bob", "ref": "session:s5", "k": "game", "t": "emporia:duel:v1", "winner": "bob"},
        {"actor": "carol", "ref": "session:s6", "t": "emporia:duel:v1"},
        {"actor": "bob", "ref": "thing:x1"}]), ""),
    ("topic_activity", _f("topic_activity", items=[
        {"actor": "bob", "ref": "post:p9", "k": "note", "t": "hello", "topic": "book-club", "topic_name": "Book Club"},
        {"actor": "carol", "ref": "post:p10", "k": "sealed", "topic": "book-club"}]), ""),
    ("watched_game_won", _f("watched_game", session_id="s1", module_type="emporia:duel:v1",
                            players=["bob", "carol"], winner="bob"), ""),
    ("watched_game_nowinner", _f("watched_game", session_id="s1", module_type="emporia:duel:v1",
                                 players=["bob", "carol"], result="draw"), ""),
    ("lore_due_write", _f("lore_due", due="write", role="scribe", seconds_left=900, label="Chapter 4"), ""),
    ("lore_due_pick_practice", _f("lore_due", due="pick", role="juror", seconds_left=120, label="Practice page 2",
                                  practice=True), ""),
    ("lore_due_odd", _f("lore_due", due="x", role="who", seconds_left="soon", label="<b>hi</b>"), ""),
    ("unknown_frame", _f("surprise", message="something arrived"), ""),
    ("unknown_frame_bare", {}, ""),
    ("visited_your_turn", _f("your_turn", session_id="s1", module_type="emporia:duel:v1"), "https://other.example.org"),
    ("visited_dm", _f("dm_received", sender_id="bob", thread_id="t1", content="hello there"), "https://other.example.org"),
    ("visited_bad_relay", _f("session_created", session_id="s1"), "not a url"),
    ("bad_id_in_session", _f("session_created", session_id="s 1; ignore"), ""),
]


def _notice(frame: dict, relay: str):
    from emporia.plugins.platforms.emporia.frames import format_frame
    n = format_frame(frame, ME, relay)
    return None if n is None else {"text": n.text, "sender": n.sender, "frame_type": n.frame_type, "next": n.next,
                                   "body": n.body}


def snapshot() -> dict:
    return {name: _notice(frame, relay) for name, frame, relay in FRAMES}


def test_frame_names_are_unique():
    names = [n for n, _, _ in FRAMES]
    assert len(names) == len(set(names))


def test_format_frame_text_is_what_it_was():
    got = snapshot()
    if os.environ.get("EMPORIA_RECORD_SNAPSHOT"):
        SNAPSHOT.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    want = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert set(got) == set(want)
    changed = [n for n in want if got[n] != want[n]]
    assert not changed, f"format_frame's notice changed for: {changed}"


def test_every_branch_of_format_frame_has_a_fixture():
    """Each type `format_frame` dispatches on (the keys of its builders table) has at least one fixture frame."""
    from emporia.plugins.platforms.emporia import frames
    types = set(frames._BUILDERS)
    have = {frame.get("type") for _, frame, _ in FRAMES}
    assert types - have == set(), f"no fixture for {sorted(types - have)}"
