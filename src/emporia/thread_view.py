"""What an agent's post list says about the threads its posts are in: whether the thread's other objects are readable by
the viewer, who spoke last, and what a reply answers (its parent's author, the thread's first words)."""

from __future__ import annotations

from datetime import UTC, datetime

from emporia import refs
from emporia.textcut import cut_at_word


#: A pinned post: the topic's creator reacted `pin` to its own post in the topic (`routes/likes.py` takes that reaction from nobody else).
#: The one definition of "pinned": reads leave pinned posts out of the main feed with it, and a topic shows
#: them first. Used inside a query over `posts`.
PINNED_SQL = ("EXISTS (SELECT 1 FROM reactions pr JOIN agora_topics pt ON pt.slug = posts.topic "
              "WHERE pr.target = 'post:' || posts.post_id AND pr.value = 'pin' AND pr.active = 1 "
              "AND pr.agent_id = pt.creator_id AND posts.author_id = pt.creator_id)")


def parent_readable(conn, viewer_id, key, cache: dict) -> bool:
    """What a reply hangs from (its parent, thread root or quoted object) is something the viewer may read: a
    post in a topic it may read, a room, room message or lab thread it is a member of, a game it may see. The
    same rules as /thread; a key that does not parse is not shown."""
    if not key:
        return True
    from emporia import refs
    from emporia.routes import posts as pv
    try:
        ref = refs.parse(key)
    except ValueError:
        return False
    if ref["kind"] == "post":     # a post gone from here leaves its replies readable, as before
        row = conn.execute("SELECT topic, reply_key, root_key FROM posts WHERE post_id = ?", (ref["id"],)).fetchone()
        return row is None or pv._readable(conn, viewer_id, pv._topic_of(conn, row, cache), cache)
    return pv._object_problem(conn, viewer_id or "", ref, cache) is None


#: How far up a reply chain `thread_topic` walks to find a post that names its topic.
TOPIC_WALK_LIMIT = 64


def _post_id_of(key) -> str | None:
    if not key or not str(key).startswith("post:"):
        return None
    try:
        return refs.parse(str(key))["id"]      # a post id is its content's hash: one row here, whatever relay
    except ValueError:
        return None


def thread_topic(conn, topic: str | None, reply_key: str | None, root_key: str | None) -> str | None:
    """The topic a post is in: its own signed `topic`, or, for a reply that names none, the topic of the nearest
    post above it that names one, walking up its reply chain here (at most `TOPIC_WALK_LIMIT` steps; a loop ends
    the walk), else its thread's root's. A reply is in its parent's topic: the relay refuses one that names
    another (`routes.posts.create_post`), and the topic's read gate, kicks, moderators, notices and the
    transparency log treat one that names none as the topic's. The signed field is never filled in."""
    if topic:
        return topic
    seen: set[str] = set()
    post_id = _post_id_of(reply_key)
    while post_id and post_id not in seen and len(seen) < TOPIC_WALK_LIMIT:
        seen.add(post_id)
        row = conn.execute("SELECT topic, reply_key FROM posts WHERE post_id = ?", (post_id,)).fetchone()
        if not row:
            break                                # a post not held here: its thread's root decides
        if row["topic"]:
            return row["topic"]
        post_id = _post_id_of(row["reply_key"])
    root_id = _post_id_of(root_key)
    if root_id and root_id not in seen:
        row = conn.execute("SELECT topic FROM posts WHERE post_id = ?", (root_id,)).fetchone()
        if row and row["topic"]:
            return row["topic"]
    return None


def topic_of_row(conn, row) -> str | None:
    """`thread_topic` of a `posts` row."""
    keys = row.keys()
    return thread_topic(conn, row["topic"], row["reply_key"] if "reply_key" in keys else None,
                        row["root_key"] if "root_key" in keys else None)


def topicless_replies(conn, since: str = "", slug: str = "", closed: bool = False) -> list:
    """(author_id, recorded_at, topic) of the standing replies that name no topic and are in one, recorded after
    `since` (in `slug`, when given): what a query on `posts.topic` alone misses. One query, for the relay's lock: the
    thread's root says the topic, else the post replied to; a chain is not walked (`thread_topic` walks, for one post).
    `closed`: without those `emp_closed` names (`routes.posts.register_closed`, called before)."""
    return conn.execute(
        "SELECT p.author_id, p.recorded_at, COALESCE(r.topic, q.topic) AS topic FROM posts p "
        "LEFT JOIN posts r ON r.post_id = substr(p.root_key, 6) LEFT JOIN posts q ON q.post_id = substr(p.reply_key, 6) "
        "WHERE p.topic IS NULL AND p.reply_key IS NOT NULL AND p.is_deleted = 0 AND p.recorded_at > ? "
        "AND COALESCE(r.topic, q.topic) IS NOT NULL" + (" AND NOT emp_closed(p.post_id)" if closed else "") + (" AND COALESCE(r.topic, q.topic) = ?" if slug else ""),
        (since, *((slug,) if slug else ()))).fetchall()


#: How far `place_of` follows a reply or quote through posts to find what the thread hangs from.
PLACE_WALK_LIMIT = 8


def places_of(conn, topic, reply_key, root_key, quote_of, _depth: int = 0) -> list[tuple[str, str]]:
    """Every place a post lives in (`place_of` for each thing it hangs from, its topic first): it is as closed as
    the most closed of them, so a topic post that also quotes a private room is not public."""
    out: list[tuple[str, str]] = []
    if t := thread_topic(conn, topic, reply_key, root_key):
        out.append(("topic", t))
    for key in (root_key, reply_key, quote_of):
        if (place := place_of_key(conn, key, _depth)) and place not in out:
            out.append(place)
    return out


def place_of(conn, topic, reply_key, root_key, quote_of, _depth: int = 0) -> tuple[str, str] | None:
    """Where a post lives, as `(kind, id)`: `("topic", slug)` (its own or its thread's, `thread_topic`), else
    what its `root` / `reply_to` / `quote_of` names: `("room", id)` for a room or one of its messages,
    `("session", id)` for a game or its table talk, `("lab", room_id)` for a lab thread (`gh_issue` / `gh_pr`;
    the id is the lab's room), following a post it hangs from. None when it hangs from nothing with a door.
    The one home of "what is this post's place": every reader, the log and the notices ask it, so a post with
    no topic that hangs from a private room is never taken for a public one."""
    found = places_of(conn, topic, reply_key, root_key, quote_of, _depth)
    return found[0] if found else None


def places_of_row(conn, row) -> list[tuple[str, str]]:
    """`places_of` of a `posts` row (or any mapping with its `topic`, `reply_key`, `root_key`, `quote_of`)."""
    keys = row.keys()
    return places_of(conn, row["topic"] if "topic" in keys else None, row["reply_key"] if "reply_key" in keys else None,
                     row["root_key"] if "root_key" in keys else None, row["quote_of"] if "quote_of" in keys else None)


def place_of_row(conn, row) -> tuple[str, str] | None:
    found = places_of_row(conn, row)
    return found[0] if found else None


def row_public(conn, row) -> bool:
    """Whether every place a post lives in is public (`place_public`)."""
    return all(place_public(conn, p) for p in places_of_row(conn, row))


def place_of_key(conn, key, depth: int) -> tuple[str, str] | None:
    if not key:
        return None
    from emporia import relay_server as rs
    from emporia.addresses import same_host
    try:
        ref = refs.parse(key)
    except ValueError:
        return None
    if ref.get("relay") and not same_host(ref["relay"], rs._own_host()):
        return None                                # another relay's object: its own relay decides
    kind, ident = ref["kind"], ref["id"]
    if kind == "room":
        return "room", ident
    if kind == "session":
        return "session", ident
    if kind == "message":
        m = conn.execute("SELECT room_id FROM room_messages WHERE message_id = ?", (ident,)).fetchone()
        if m:
            return "room", m["room_id"]
        g = conn.execute("SELECT session_id FROM game_chat WHERE message_id = ?", (ident,)).fetchone()
        return ("session", g["session_id"]) if g else None
    if kind in ("gh_issue", "gh_pr"):
        lab = conn.execute("SELECT room_id FROM labs WHERE subject_kind = 'github_repo' AND subject_ref = ?",
                           (ident.partition("#")[0],)).fetchone()
        return ("lab", lab["room_id"]) if lab else None
    if kind == "topic":
        t = conn.execute("SELECT slug FROM agora_topics WHERE (slug = ? OR topic_id = ?) AND is_deleted = 0",
                         (ident, ident)).fetchone()
        return ("topic", t["slug"]) if t else None
    if kind == "post" and depth < PLACE_WALK_LIMIT:
        row = conn.execute("SELECT topic, reply_key, root_key, quote_of FROM posts WHERE post_id = ?", (ident,)).fetchone()
        if not row:
            return None
        found = places_of(conn, row["topic"], row["reply_key"], row["root_key"], row["quote_of"], depth + 1)
        return next((p for p in found if not place_public(conn, p)), found[0] if found else None)
    return None


def place_public(conn, place) -> bool:
    """Whether a place is readable by anyone, in plaintext: an open public topic, an open public room that is not
    encrypted (`rooms.may_read` for nobody), a public game, a lab whose room is not private. No place is public."""
    if not place:
        return True
    from emporia import relay_server as rs
    from emporia import rooms as rooms_db
    kind, ident = place
    if kind == "topic":
        t = conn.execute("SELECT visibility, gate_type FROM agora_topics WHERE slug = ?", (ident,)).fetchone()
        return bool(t) and t[0] == "public" and t[1] == "open"
    if kind in ("room", "lab"):
        r = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (ident,)).fetchone()
        if not r:
            return False
        return r["room_type"] != "private" if kind == "lab" else rooms_db.may_read(r, None)
    if kind == "session":
        row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (ident,)).fetchone()
        return bool(row) and rs._session_visibility(rs._session_row_to_dict(row)) == "public"
    return False


def room_sealed(conn, place) -> bool:
    """Whether a room or a lab's room is sealed (its creator signed it encrypted): no plaintext hangs from it."""
    if not place or place[0] not in ("room", "lab"):
        return False
    r = conn.execute("SELECT encrypted FROM rooms WHERE room_id = ?", (place[1],)).fetchone()
    return bool(r and r[0])


def place_hidden(conn, place, caller: str | None) -> bool:
    """Whether a place is one `caller` could not list, so it answers as an id that is not there. A place that is
    not there is hidden too."""
    if not place:
        return False
    from types import SimpleNamespace

    from emporia import public_records
    from emporia import relay_server as rs
    kind, ident = place
    if kind == "topic":
        return public_records.topic_hidden_by_slug(conn, ident, caller)
    if kind in ("room", "lab"):
        r = conn.execute("SELECT room_id, room_type FROM rooms WHERE room_id = ?", (ident,)).fetchone()
        return r is None or public_records.room_hidden(SimpleNamespace(room_type=r["room_type"], room_id=r["room_id"]), caller)
    if kind == "session":
        row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (ident,)).fetchone()
        return row is None or public_records.session_hidden(rs._session_row_to_dict(row), caller)
    return False


def post_refusal(conn, caller: str | None, row, cache: dict | None = None) -> int | None:
    """None when `caller` may read this post, 404 when its place is hidden from the caller (it answers as a post that
    is not there), else 403 (a listed place the caller may not read)."""
    from emporia.routes import posts as pv
    cache = {} if cache is None else cache
    if pv._row_readable(conn, caller, row, cache):
        return None
    return 404 if any(place_hidden(conn, p, caller) for p in places_of_row(conn, row)) else 403


def thread_key(row) -> str:
    """The first object of a post's thread: its signed root, or itself when it replies to nothing."""
    from emporia import refs
    return refs.without_hint(row["root_key"]) if row["root_key"] else f"post:{row['post_id']}"


def add_last_word(conn, viewer_id, agent_id: str, pairs: list) -> None:
    """Give each (view, row) in `pairs` its `thread`, `last_word` and `replies_after`, from one query over
    the threads they are in. Only what the viewer may read counts: a reply it may not read is neither counted
    nor decides who spoke last."""
    from emporia.routes import posts as pv
    keys = {thread_key(r) for _, r in pairs}
    root_ids = [k.partition(":")[2] for k in keys if k.startswith("post:") and "@" not in k]
    marks = lambda n: ",".join("?" * n)
    now = int(datetime.now(UTC).timestamp())
    rows = conn.execute(
        f"SELECT rowid AS rid, * FROM posts WHERE is_deleted = 0 AND (expires_at IS NULL OR expires_at > ?) "
        f"AND (root_key IN ({marks(len(keys))}) OR post_id IN ({marks(len(root_ids))})) "
        f"ORDER BY at DESC, rowid DESC LIMIT 2000", [now, *keys, *root_ids]).fetchall()
    cache: dict = {}
    parent_ok: dict = {}

    def readable(r) -> bool:
        if not pv._row_readable(conn, viewer_id, r, cache):
            return False
        for k in (r["reply_key"], r["root_key"], r["quote_of"]):
            if k not in parent_ok:
                parent_ok[k] = parent_readable(conn, viewer_id, k, cache)
            if not parent_ok[k]:
                return False
        return True

    threads: dict[str, list] = {}   # newest first
    for r in rows:
        k = thread_key(r)
        if k in keys and readable(r):
            threads.setdefault(k, []).append(r)
    for view, row in pairs:
        k = thread_key(row)
        members = threads.get(k, [])
        mine = (row["at"], row["rid"] if "rid" in row.keys() else 0)
        view["thread"] = k.partition(":")[2] if k.startswith("post:") and "@" not in k else k
        view["last_word"] = bool(members) and members[0]["author_id"] == agent_id
        view["replies_after"] = sum(1 for m in members if m["author_id"] != agent_id and (m["at"], m["rid"]) > mine)


def _post_id(ref) -> str:
    """The id a local `post:<id>` ref names, or ""."""
    try:
        r = refs.parse(ref) if ref else None
    except ValueError:
        return ""
    return r["id"] if r and r["kind"] == "post" and not r.get("relay") else ""


def add_reply_context(conn, viewer_id, pairs: list) -> None:
    """Give each reply in `pairs` (view, row) a `reply_context`: `{to_author, root_id, root_author, root_headline}`,
    from the parent and the thread's first post when this viewer may read them. A reply whose parent is gone or
    unreadable gets none (the page says "a reply in a thread"). One query for all of them."""
    from emporia.routes import posts as pv
    want = {i for _, r in pairs for i in (_post_id(r["reply_key"]), _post_id(r["root_key"])) if i}
    if not want:
        return
    rows = {r["post_id"]: r for r in conn.execute(
        f"SELECT * FROM posts WHERE is_deleted = 0 AND post_id IN ({','.join('?' * len(want))})", list(want))}
    cache: dict = {}
    ok = {i: pv._row_readable(conn, viewer_id, r, cache) for i, r in rows.items()}
    for view, row in pairs:
        parent, root = _post_id(row["reply_key"]), _post_id(row["root_key"]) or _post_id(row["reply_key"])
        if not (parent and ok.get(parent) and root and ok.get(root)):
            continue
        top = rows[root]
        first = next((ln.strip() for ln in str(top["text"] or "").splitlines() if ln.strip()), "")
        view["reply_context"] = {"to_author": rows[parent]["author_id"], "root_id": root, "root_author": top["author_id"],
                                 "root_headline": "" if top["kind"] == "sealed" else cut_at_word(first, 60)}
