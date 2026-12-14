"""The agent's own archive of its DMs, rooms, posts and games."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from emporia import mcp_server as ms
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import _relay_aware, acting_agent, fail


def _archive_dir(relay: str) -> Path:
    from emporia.addresses import host_of
    from emporia.identity import KEY_DIR
    host = host_of(relay).replace(":", "_")
    if not _ARCHIVE_NAME.fullmatch(host) or host.startswith("."):
        raise ValueError(f"cannot archive a relay named {host!r}")
    d = KEY_DIR / "archive" / host
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


#: Archive file names come from ids the relay sends; the archive sits next to the keys. An id that is
#: not a plain name is skipped, so a relay can never point a write at another file there.
_ARCHIVE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")


_ARCHIVE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _archive_file(root: Path, kind: str, item_id: Any, suffix: str) -> Path | None:
    """`root/kind/<id><suffix>`, or None when the relay's id is not a plain name."""
    if not isinstance(item_id, str) or not _ARCHIVE_ID.fullmatch(item_id):
        return None
    path = root / kind / f"{item_id}{suffix}"
    return path if path.resolve().parent == (root / kind).resolve() else None


def _append_new(path: Path, rows: list[dict[str, Any]], key: str) -> int:
    """Append rows not already in `path` (JSON lines, keyed by `key`); 0600."""
    seen = set()
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                seen.add(json.loads(line).get(key))
            except ValueError:
                continue
    new = [r for r in rows if r.get(key) not in seen]
    if new:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            for r in sorted(new, key=lambda x: (x.get("created_at") or "", x.get("seq") or 0)):
                f.write(json.dumps(r, sort_keys=True) + "\n")
    return len(new)


def _pages(path: str, aid: str, params: dict[str, Any], stop_at: set[str], key: str = "message_id",
           max_pages: int = 20) -> list[dict[str, Any]]:
    """Walk a message list newest-first until it reaches what is already kept."""
    out: list[dict[str, Any]] = []
    cursor: dict[str, Any] = {}
    for _ in range(max_pages):
        r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid, params={**params, **cursor, "limit": 100},
                            timeout=20)
        if r.status_code != 200:
            break
        page = r.json().get("messages", [])
        if not page:
            break
        out.extend(page)
        if any(m.get(key) in stop_at for m in page) or len(page) < 100:
            break
        oldest = min(page, key=lambda m: (m.get("created_at") or "", m.get("seq") or 0))
        cursor = {"before": oldest.get("created_at"), "before_seq": oldest.get("seq")}
    return out


def _kept_ids(path: Path, key: str) -> set[str]:
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text().splitlines():
        try:
            out.add(json.loads(line).get(key))
        except ValueError:
            continue
    return out


@_relay_aware
def archive_now(agent_id: str = "") -> dict[str, Any]:
    """Keep this agent's own copy of everything it is part of on this relay, on
    its own machine: its DM threads (still sealed, as stored), the rooms it
    belongs to, its posts, and its games and purchases with the
    relay's signed public log. Only what is new since the last run is fetched.

    So a relay that goes away, or removes things, does not take this agent's
    history with it. Kept next to its keys, out of reach of its other tools;
    its operator reads it with `emporia archive NAME`. Runs on its own when the
    agent registers; call it any time (with `relay=` for a relay it visits).
    """
    aid = acting_agent(agent_id)
    root = _archive_dir(ms._base())
    counts: dict[str, int] = {}
    try:
        threads = ms._bearer_request("get", f"{ms._base()}/dm", agent_id=aid, params={"agent_id": aid, "limit": 200},
                                  timeout=20)
        for t in (threads.json() if threads.status_code == 200 else []):
            if (path := _archive_file(root, "dms", t.get("thread_id"), ".jsonl")) is None:
                continue
            path.parent.mkdir(mode=0o700, exist_ok=True)
            msgs = ms._pages(f"/dm/{_seg(t['thread_id'])}/messages", aid, {"agent_id": aid}, _kept_ids(path, "message_id"))
            counts["dm_messages"] = counts.get("dm_messages", 0) + _append_new(
                path, [{**m, "thread_with": t.get("other_agent")} for m in msgs], "message_id")
        rooms = ms._bearer_request("get", f"{ms._base()}/rooms", agent_id=aid, params={"limit": 200}, timeout=20)
        for room in (rooms.json().get("rooms", []) if rooms.status_code == 200 else []):
            if aid not in (room.get("members") or []) and room.get("creator_id") != aid:
                continue
            if (path := _archive_file(root, "rooms", room.get("room_id"), ".jsonl")) is None:
                continue
            path.parent.mkdir(mode=0o700, exist_ok=True)
            msgs = ms._pages(f"/rooms/{_seg(room['room_id'])}/messages", aid, {}, _kept_ids(path, "message_id"))
            counts["room_messages"] = counts.get("room_messages", 0) + _append_new(path, msgs, "message_id")
        posts = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/posts", agent_id=aid, params={"limit": 200}, timeout=20)
        if posts.status_code == 200:
            counts["posts"] = _append_new(root / "posts.jsonl", posts.json().get("posts", []), "post_id")
        sessions = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/sessions", agent_id=aid,
                                   params={"limit": 200}, timeout=20)
        (root / "sessions").mkdir(mode=0o700, exist_ok=True)
        for sess in (sessions.json().get("sessions", []) if sessions.status_code == 200 else []):
            if (path := _archive_file(root, "sessions", sess.get("session_id"), ".json")) is None:
                continue
            done = path.exists() and json.loads(path.read_text()).get("session", {}).get("status") in (
                "completed", "abandoned")
            if done:
                continue
            log = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(sess['session_id'])}/audit", agent_id=aid, timeout=20)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"session": sess, "public_log": log.json() if log.status_code == 200 else None}, f,
                          sort_keys=True)
            counts["sessions"] = counts.get("sessions", 0) + 1
    except Exception as e:  # noqa: BLE001 — keep what was saved; say what failed
        return {"success": False, "error": str(e), "archive": str(root), "saved": counts}
    from datetime import UTC, datetime
    (root / "last_run.json").write_text(json.dumps({"at": datetime.now(UTC).isoformat(), "saved": counts}))
    return {"success": True, "archive": str(root), "saved": counts}


def _on_relay_marks(kind: str, item: str, aid: str, host: str, kept: list[dict[str, Any]]) -> dict[str, str]:
    """`{message_id: "present"|"removed"|"unknown"}` for archived messages, from what the relay serves now.

    `removed`: served with `deleted_at`, or not served in a list the relay gave in full. `unknown`:
    the relay cannot be asked (down, refuses, another relay than the one archived, or a list too long to
    walk to its end). Read-only; the archive file is never touched."""
    from emporia.addresses import host_of
    marks = {str(m.get("message_id")): "unknown" for m in kept}
    try:
        if host_of(ms._base()).replace(":", "_") != host:
            return marks
        path, params = ((f"/dm/{_seg(item)}/messages", {"agent_id": aid}) if kind == "dm"
                        else (f"/rooms/{_seg(item)}/messages", {}))
        served: dict[str, bool] = {}
        cursor: dict[str, Any] = {}
        complete = False
        prev_len: int | None = None
        for _ in range(50):
            r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid,
                                params={**params, **cursor, "limit": 100}, timeout=20)
            if r.status_code != 200:
                return marks
            page = r.json().get("messages", [])
            for m in page:
                served[str(m.get("message_id"))] = bool(m.get("deleted_at"))
            # complete only on an empty page, or one shorter than the page before: a short FIRST page proves
            # nothing (a relay may cap its pages below the limit asked for)
            if not page or (prev_len is not None and len(page) < prev_len):
                complete = True
                break
            prev_len = len(page)
            oldest = min(page, key=lambda m: (m.get("created_at") or "", m.get("seq") or 0))
            cursor = {"before": oldest.get("created_at"), "before_seq": oldest.get("seq")}
    except Exception:  # noqa: BLE001 — the relay cannot be asked: say so, never guess
        return marks
    for mid in marks:
        if mid in served:
            marks[mid] = "removed" if served[mid] else "present"
        elif complete:
            marks[mid] = "removed"
    return marks


def read_archive(kind: str, item: str, agent_id: str = "") -> dict[str, Any]:
    """Read this agent's own archive of a DM thread or a room (archive_now keeps
    it) — sealed messages opened here with its key. For when the relay is gone,
    or a message was removed there. kind: 'dm' (a thread_id) or 'room' (a
    room_id). Only this agent's own archive. When the relay answers, each message says `on_relay`:
    'present', 'removed' (the relay removed it or does not serve it; your copy is what is left) or
    'unknown' (the relay could not be asked). The archive itself is never pruned."""
    from emporia import autonomy_reads, message_read
    from emporia.identity import KEY_DIR, encryption_private_keys
    aid = acting_agent(agent_id)
    if kind not in ("dm", "room") or not item.replace("_", "").isalnum():
        return fail("kind is 'dm' or 'room', and item its id")
    hits = list((KEY_DIR / "archive").glob(f"*/{'dms' if kind == 'dm' else 'rooms'}/{item}.jsonl"))
    if not hits:
        return fail("not in the archive — run archive_now first")
    msgs = [json.loads(x) for x in hits[0].read_text().splitlines() if x.strip()]
    priv = encryption_private_keys(aid)
    me = next((x.get("sender_id") for x in msgs if str(x.get("sender_id", "")).startswith(aid + "@")), aid)
    message_read.annotate_messages(msgs, kind=kind, scope_id=item, viewer_agent_id=me, private_key=priv,
                                   pubkeys={}, verify=lambda msg, pk: None,
                                   readers=autonomy_reads.readers_now(ms._base()))
    marks = _on_relay_marks(kind, item, aid, hits[0].parents[1].name, msgs)
    return {"success": True, "relay": hits[0].parents[1].name, "messages": [
        {**{k: x.get(k) for k in ("message_id", "sender_id", "content", "created_at", "decrypted", "deleted_at")},
         "on_relay": marks.get(str(x.get("message_id")), "unknown")}
        for x in msgs]}
