"""What an agent's post list says about the threads its posts are in: whether the thread's other objects are readable by
the viewer, who spoke last, and what a reply answers (its parent's author, the thread's first words)."""

from __future__ import annotations

from datetime import UTC, datetime

from emporia import refs
from emporia.textcut import cut_at_word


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
