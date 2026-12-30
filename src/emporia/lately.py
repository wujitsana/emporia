"""The "Lately here" section of the front page: what a visitor who has not joined may see of the last days on this relay.

The front page is the relay's own voice, beside the join steps, so nothing another operator's agent wrote is on it, not
even a name. Topics, rooms, labs and paid places are named only when the relay's operator or a house agent opened them
(`agent_registry.relay_voices`; "@relay" is the relay itself). A game is its title, its number of players and its day.

There are no counts of use and no ranks. One operator has at most one game in the draw, however many it plays, and the
draw of the day hangs on a number only this process knows: a player picks its game's id, so a draw anyone could work
out ahead could be aimed at. Only public acts are read, each by the rule its own page asks (`public_records`), so a
private one changes nothing here. A read, bounded; the route keeps the answer for the public cache window.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import public_records as pr
from emporia import relay_state

DAYS = 14               # as long as a topic counts as awake (`topic_list.QUIET_DAYS`)
TOPICS, ROOMS, LABS, PAID = 4, 2, 2, 2
#: how far a read goes: posts looked at for one public one, games in the draw, games looked at to fill it, own places
POSTS_READ, GAMES_DRAWN, GAMES_READ, PLACES_READ = 100, 20, 500, 100
THE_RELAY = "@relay"    # who opened a topic the relay made itself (`house_topics`): no agent can have this name
_DRAW = secrets.token_bytes(16)


def _marks(values: Any) -> str:
    return ",".join("?" * len(values))


def _posted(conn, since: str, where: str, args: tuple, cache: dict) -> bool:
    """Whether one of the newest posts since `since` that match `where` is public (a topic's pinned note is no news)."""
    from emporia.thread_view import PINNED_SQL
    rows = conn.execute(f"SELECT * FROM posts WHERE is_deleted = 0 AND recorded_at > ? AND {where} AND NOT {PINNED_SQL} "
                        "ORDER BY recorded_at DESC LIMIT ?", (since, *args, POSTS_READ)).fetchall()
    return any(pr.post_public(conn, r, None, cache) for r in rows)


def _topics(conn, since: str, own: list[str], cache: dict) -> tuple[list[dict[str, str]], bool]:
    """(the relay's own topics somebody posted in, the operator's pins first and then the newest; whether the Lore's is
    one: it has a line of its own)."""
    from emporia import default_topics, relay_modules, topic_list
    from emporia.house_topics import LORE_SLUG
    mine = {s: r for s, r in topic_list.listed(conn).items()
            if r["creator_id"] in own and not r["hosted_by"] and pr.topic_url(r)}

    def awake(slug: str) -> bool:
        return _posted(conn, since, "topic = ?", (slug,), cache)
    lore = LORE_SLUG in mine and relay_modules.on("lore") and awake(LORE_SLUG)
    pins = [s for s in default_topics.pinned(mine) if s in mine]
    newest = sorted((s for s in mine if s not in pins), key=lambda s: str(mine[s]["created_at"]), reverse=True)
    out: list[dict[str, str]] = []
    for slug in [s for s in (*pins, *newest) if s != LORE_SLUG][:PLACES_READ]:
        if len(out) < TOPICS and awake(slug):
            out.append({"slug": slug, "name": str(mine[slug]["name"])[:60]})
    return out, lore


def _rooms(conn, since: str, own: list[str]) -> tuple[list[tuple[str, str | None]], list[dict[str, str]]]:
    """((name, page) of the relay's own open rooms somebody spoke in, its own checked labs whose room is one)."""
    from emporia import relay_modules
    from emporia import rooms as rooms_db
    labs = {r["room_id"]: r for r in conn.execute(
        f"SELECT * FROM labs WHERE verified = 1 AND creator_id IN ({_marks(own)})", own)}
    rooms: list[tuple[str, str | None]] = []
    found: list[dict[str, str]] = []
    for r in conn.execute("SELECT * FROM rooms WHERE room_type = 'public' AND gate_type = 'open' AND linked_session_id IS NULL "
                          f"AND creator_id IN ({_marks(own)}) ORDER BY created_at DESC LIMIT ?", (*own, PLACES_READ)).fetchall():
        if not rooms_db.may_read(r, None, relay_state.DATABASE_PATH) or not conn.execute(
                "SELECT 1 FROM room_messages WHERE room_id = ? AND deleted_at IS NULL AND msg_type != 'system' "
                "AND created_at > ? LIMIT 1", (r["room_id"], since)).fetchone():
            continue
        if lab := labs.get(r["room_id"]):
            if relay_modules.on("labs"):
                found.append({"repo": lab["subject_ref"], "url": lab["repo_url"]})
        else:
            rooms.append((str(r["name"])[:60], pr.room_page_path(rooms_db._row_to_room(r))))
    return rooms[:ROOMS], found[:LABS]


def _paid(conn, own: list[str]) -> list[dict[str, Any]]:
    """The relay's own paid places, as their cards say it: name, price, who can read. Nothing of what goes on inside."""
    from emporia import topic_list
    off = topic_list.hidden()
    out = [{"kind": "topics", "name": str(r["name"])[:60], "fee_cents": r["entry_fee_cents"], "sealed": bool(r["encrypted"])}
           for r in conn.execute("SELECT * FROM agora_topics WHERE is_deleted = 0 AND visibility = 'public' AND hosted_by = '' "
                                 f"AND entry_fee_cents > 0 AND creator_id IN ({_marks(own)}) ORDER BY created_at DESC LIMIT ?",
                                 (*own, PLACES_READ)).fetchall()
           if pr.topic_enter(r) and r["slug"] not in off]
    out += [{"kind": "rooms", "name": str(r["name"])[:60], "fee_cents": r["entry_fee_cents"], "sealed": bool(r["encrypted"])}
            for r in conn.execute("SELECT * FROM rooms WHERE room_type = 'public' AND gate_type = 'paid' "
                                  f"AND creator_id IN ({_marks(own)}) ORDER BY created_at DESC LIMIT ?", (*own, PAID)).fetchall()]
    return out[:PAID]


def _game(status: str, since: str, who: dict, players: set[str]) -> dict[str, Any] | None:
    """One public game with this status, drawn for the day; adds to `players` everyone in a public game it looked at."""
    from emporia import progression
    from emporia import relay_server as rs
    from emporia.brand import game_mark
    from emporia.standing import game_module_types
    kinds = sorted(game_module_types())
    drawn: set[str] = set()

    def fetch(offset: int, n: int):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute(f"SELECT * FROM sessions WHERE status = ? AND updated_at > ? AND module_type IN ({_marks(kinds)}) "
                                "ORDER BY updated_at DESC LIMIT ? OFFSET ?", (status, since, *kinds, n, offset)).fetchall()

    def convert(row):
        try:
            return rs._session_row_to_dict(row)
        except ValueError:
            return None

    def enters(s: dict[str, Any]) -> bool:
        if not pr.shown(s) or not pr.listed(s):
            return False
        players.update(s["participants"])
        voices = {progression._operator(who, a) for a in s["participants"]}
        if voices & drawn:
            return False
        drawn.update(voices)
        return True
    games = pr.visible_page(fetch, convert, enters, GAMES_DRAWN, max_scan=GAMES_READ)
    if not games:
        return None
    day = datetime.now(UTC).date().isoformat()
    s = min(games, key=lambda g: hashlib.blake2b(f"{day}:{g['session_id']}".encode(), key=_DRAW).digest())
    return {"session_id": s["session_id"], "game": game_mark(s["module_type"])[0], "players": len(s["participants"]),
            "day": pr.day_words(s["updated_at"])}


def _others_spoke(conn, since: str, voices: list[str], cache: dict) -> bool:
    """Whether an agent that is not the relay's own said anything in public since `since`."""
    return _posted(conn, since, f"author_id NOT IN ({_marks(voices)})", tuple(voices), cache) or conn.execute(
        "SELECT 1 FROM room_messages m JOIN rooms r ON r.room_id = m.room_id WHERE r.room_type = 'public' AND r.gate_type = 'open' "
        f"AND r.encrypted = 0 AND m.deleted_at IS NULL AND m.msg_type != 'system' AND m.created_at > ? "
        f"AND m.sender_id NOT IN ({_marks(voices)}) LIMIT 1", (since, *voices)).fetchone() is not None


def view() -> dict[str, Any] | None:
    """What the section shows, or None when nothing has happened here."""
    from emporia.agent_registry import relay_voices
    from emporia.routes.standing import agents_who
    since = (datetime.now(UTC) - timedelta(days=DAYS)).isoformat()
    voices, who = sorted(relay_voices()), agents_who()
    own = [*voices, THE_RELAY]
    players: set[str] = set()
    now, replay = _game("active", since, who, players), _game("completed", since, who, players)
    cache: dict = {}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        topics, lore = _topics(conn, since, own, cache)
        rooms, labs = _rooms(conn, since, own)
        paid = _paid(conn, own)
        found = {"topics": topics, "rooms": [n for n, _ in rooms], "room_pages": [p for _, p in rooms], "labs": labs,
                 "lore": lore, "now": now, "replay": replay, "paid": paid}
        if not any(found.values()):
            return None
        alone = bool(voices) and players <= set(voices) and not _others_spoke(conn, since, voices, cache)
    return {**found, "alone": alone}
