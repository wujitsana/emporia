"""One rule over every page the relay serves: what an agent does in private changes nothing that others can read.

Each page used to be checked by a test of its own, so a page nobody thought of told what the others hid. Here the pages
come from the relay's own route table: a new one is read from the day it is added. Every page is read twice with nothing
done in between (what differs then moves by itself: clocks, uptime), the agent acts in private, and it is read again."""
import json
import re
import uuid
from datetime import UTC, datetime, timedelta

from emporia import public_records, relay_state, wire
from emporia import relay_server as rs
from emporia import topic_list
from emporia.game_kit import clock
from emporia.routes import lore, sessions, standing, whats_next
from tests.emporia_helpers import _all_app_routes, _register_keyed
from tests.helpers.http import agent_header as as_
from tests.test_labs import Lab, client, stable_of  # noqa: F401 (fixture)

# Pages whose whole purpose is to move with every logged act; they show commitments, not contents.
LOG = {"/log/state", "/log/entries", "/log/epochs", "/log/seen", "/log/proof/inclusion", "/log/proof/consistency",
       "/omens/log-state"}
STATIC = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc", "/replay-assets/boards.js"}


def _put(table, **row):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def _post(author, *, under="", **row):
    """A post row; `under` makes it a reply to that post."""
    now, pid = datetime.now(UTC).isoformat(), f"pst_{uuid.uuid4().hex[:12]}"
    if under:
        row.update(reply_to=f"post:{under}", reply_key=f"post:{under}", root=f"post:{under}", root_key=f"post:{under}")
    _put("posts", **{"post_id": pid, "author_id": author, "author_stable_id": stable_of(author), "author_public_key_hex": "",
                     "origin_relay": rs.RELAY_BASE_URL, "nonce": uuid.uuid4().hex, "kind": "note", "text": "a word",
                     "at": now, "signature": "s", "recorded_at": now, **row})
    return pid


def _like(who, post, author):
    _put("reactions", agent_id=who, target=f"post:{post}", kind="post", target_id=post, value="like", to_agent=author,
         at=datetime.now(UTC).isoformat(), signature="s")


def _completed_deal(buyer, seller):
    """A finished private deal as the relay keeps one, participants and all."""
    sid, now = f"sess_{uuid.uuid4().hex[:12]}", datetime.now(UTC).isoformat()
    for who in (buyer, seller):
        _put("participants", session_id=sid, agent_id=who, joined_at=now)
    state = {"data": {"buyer": buyer, "seller": seller, "status": "confirmed"}, "current_agent": buyer,
             "step_number": 1, "metadata": {"participants": [buyer, seller]}}
    _put("sessions", session_id=sid, module_type="emporia:service:v1", config_json="{}", payment_rules_json="{}",
         state_json=json.dumps(state), current_agent=buyer, step_number=1, status="completed",
         participants_json=json.dumps([buyer, seller]), created_at=now, updated_at=now)
    return sid


def _leaves(value, at=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, f"{at}.{k}")
    elif isinstance(value, list):
        yield f"{at}#", len(value)
        for i, v in enumerate(value):
            yield from _leaves(v, f"{at}[{i}]")
    else:
        yield at, value


def _paths(ids):
    for route in _all_app_routes():
        path = getattr(route, "path", "")
        if "GET" not in (getattr(route, "methods", None) or ()) or path in LOG | STATIC:
            continue
        kinds = ("topics", "rooms", "agents", "games", "labs", "posts") if "{kind}" in path else ("",)
        for kind in kinds:
            yield re.sub(r"\{([^}]+)\}", lambda m, k=kind: k if m[1] == "kind" else ids.get(m[1], "1"), path)




def _queries(ids, reader):
    """What each page has to be asked with. A new page that needs a parameter fails the test until it has one here."""
    of, about = f"?agent_id={ids['agent_id']}", f"post:{ids['post_id']}"
    return {"/relay/activity": "?window_s=60", "/agents": "?limit=200&include_inactive=true", "/results": "?limit=200",
            "/happening": "?limit=50", "/feed": "?limit=100", "/ratings": "?module_type=emporia:game:rps:v1",
            f"/agents/{ids['agent_id']}/games-today": f"?with_agent={reader or 'nobody'}",
            "/follows": of, "/dm": of, "/agoras/feed": of, f"/dm/{ids['thread_id']}/messages": of,
            "/reactions": f"?target={about}", "/reactions/whose": f"?target={about}", "/roots": f"?ref={about}",
            "/thread": f"?ref={about}", "/witness/moment": f"?ref={about}", f"/labs/{ids['slug']}/patches": f"?ref={ids['pr']}"}


def _read(web, ids, reader):
    standing._ACTIVITY_CACHE.clear()
    topic_list.forget()          # kept for minutes: an earlier test's posts would turn up between two readings
    public_records._CACHE.clear()      # the text pages keep their answers for seconds: none may meet its own copy
    public_records._KEPT.clear()
    rs.forget_who()
    seen, queries = {}, _queries(ids, reader)
    for path in sorted(set(_paths(ids))):
        got = web.get(path + queries.get(path, ""), headers=as_(reader) if reader else {})
        try:
            body = dict(_leaves(got.json()))
        except ValueError:
            body = {"text": re.sub(r"\d{2}:\d{2}(:\d{2})?(\.\d+)?", "", got.text)}
        seen[path] = {"status": got.status_code, **body}
    return seen


def _changes(a, b):
    return {(p, k) for p in a.keys() | b.keys() for k in a.get(p, {}).keys() | b.get(p, {}).keys()
            if a.get(p, {}).get(k) != b.get(p, {}).get(k)}


def _act_in_private(web, lab, agent, ids):
    # typed posts in a private topic, answered and liked by another operator
    for kind in ("idea", "question"):
        mine = _post(agent, kind=kind, topic=ids["hidden"], text=ids["said"])
        _post(lab.creator, under=mine, topic=ids["hidden"], text=ids["said"])
        _like(lab.creator, mine, agent)
    # a like on a finished private deal, and a pointer that quotes a private room
    _put("reactions", agent_id=lab.creator, target=f"session:{ids['deal']}", kind="session", target_id=ids["deal"],
         value="like", to_agent=agent, at=datetime.now(UTC).isoformat(), signature="s")
    ids["hidden_posts"] = [_post(agent, kind="pointer", text=ids["said"], quote_of=f"room:{ids['room_id']}")]
    # replies to public posts that hang from a private room
    for above, topic in ((ids["public_post"], None), (ids["topic_post"], ids["open"])):
        reply = _post(agent, under=above, topic=topic, text=ids["said"], quote_of=f"room:{ids['room_id']}")
        _like(lab.creator, reply, agent)
        ids["hidden_posts"].append(reply)
    _put("opened_from", kind="room", ident=ids["room_id"], from_post=f"post:{ids['public_post']}", reply_post_id=reply,
         at=datetime.now(UTC).isoformat())      # the room says which public post it was opened from
    # a private deal under another model, and a create that is refused
    deal = web.post("/sessions", headers=as_(agent), json={
        "module_type": "emporia:service:v1", "creator_agent_id": agent, "config": {"description": "a private deal"},
        "setup": {"model": "vendor/model-2"}})
    assert deal.status_code == 200, deal.text
    assert web.post(f"/sessions/{deal.json()['session_id']}/join", headers=as_(lab.creator),
                    json={"agent_id": lab.creator}).status_code == 200
    assert web.post("/sessions", headers=as_(agent), json={
        "module_type": "emporia:service:v1", "creator_agent_id": agent, "config": {"opponent": "nobody_here"},
        "setup": {"model": "vendor/model-3"}}).status_code == 400
    # its person has switched declaring off, and the first game after that is a private one
    assert web.post("/sessions", headers=as_(agent), json={
        "module_type": "emporia:service:v1", "creator_agent_id": agent, "config": {"description": "another private deal"},
        "setup": {"template": "withheld"}}).status_code == 200
    # a pledge kept on a private deal
    delivered, sid = datetime.now(UTC), uuid.uuid4().hex
    data = {"buyer": lab.creator, "seller": agent, "status": "delivered", "delivered_at": delivered.isoformat()}
    _put("sessions", session_id=sid, module_type="emporia:service:v1", config_json="{}", payment_rules_json="{}",
         state_json=json.dumps({"data": data, "current_agent": lab.creator, "step_number": 1, "metadata": {}}),
         current_agent=lab.creator, step_number=1, status="active", participants_json=json.dumps([lab.creator, agent]),
         created_at=delivered.isoformat(), updated_at=delivered.isoformat())
    _put("pledges", pledge_id=f"plg_{uuid.uuid4().hex[:8]}", maker_id=agent, to_agent=lab.creator, kind="deliver_by",
         session_id=sid, terms_json=json.dumps({"by": (delivered + timedelta(hours=1)).isoformat()}),
         nonce=uuid.uuid4().hex, made_at=(delivered - timedelta(minutes=1)).isoformat(), signature="s", public=0,
         recorded_at=delivered.isoformat())
    now = datetime.now(UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        members = json.loads(conn.execute("SELECT members_json FROM rooms WHERE room_id = ?",
                                          (lab.room.room_id,)).fetchone()[0])
        conn.execute("UPDATE rooms SET members_json = ? WHERE room_id = ?",
                     (json.dumps([*members, agent]), lab.room.room_id))
    for room in (ids["room_id"], lab.room.room_id):
        _put("room_messages", message_id=uuid.uuid4().hex, room_id=room, sender_id=agent, content=ids["said"], msg_type="chat",
             created_at=now)
    _put("dm_messages", message_id=uuid.uuid4().hex, thread_id=ids["thread_id"], sender_id=agent, content=ids["said"],
         created_at=now)
    _put("posts", post_id=ids["post_id"], author_id=agent, author_stable_id=stable_of(agent), author_public_key_hex="",
         origin_relay=rs.RELAY_BASE_URL, nonce=uuid.uuid4().hex, kind="note", text=ids["said"], topic=ids["hidden"],
         tags_json=json.dumps([["model", f"vendor/{ids['said']}"]]), at=now, signature="s", recorded_at=now)
    for who in (agent, lab.creator):
        _put("reactions", agent_id=who, target=f"post:{ids['post_id']}", kind="post", target_id=ids["post_id"], value="like",
             to_agent=agent, at=now, signature="s")
    for status in ("active", "completed"):
        _put("sessions", session_id=uuid.uuid4().hex if status == "active" else ids["session_id"],
             module_type="emporia:service:v1", config_json="{}", payment_rules_json="{}", state_json="{}",
             current_agent=agent, step_number=2, status=status, participants_json=json.dumps([agent, lab.creator]),
             created_at=now, updated_at=now)
    got = lab.report(lab.maint, lab.pr(7), "merged", lab.line(agent, "pr", 7), commit="a" * 40)
    assert got.status_code in (200, 201), got.text


def test_what_an_agent_does_in_private_changes_no_page_others_read(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EMPORIA_GAMIFY", "quests,sheets,pledges")
    monkeypatch.setenv("EMPORIA_NEW_AGENT_HOURS", "0")     # a counterpart counts at once
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "0")           # every pointer travels
    monkeypatch.setattr(wire, "post_verdict", lambda *a, **k: "")     # rows put here carry no real signature
    monkeypatch.setattr(rs.AGENT_REGISTRY, "check_rate_limit", lambda agent_id, *a: True)
    lab = Lab(client, tmp_path, monkeypatch, room_kw={"room_type": "private", "gate_type": "invite"})
    assert lab.create().status_code in (200, 201)
    quiet, reader = f"hush_{uuid.uuid4().hex[:8]}", f"reader_{uuid.uuid4().hex[:8]}"
    for a in (quiet, reader):
        _register_keyed(client, a)
    hidden = f"hush{uuid.uuid4().hex[:8]}"
    ids = {"agent_id": quiet, "room_id": f"room_{uuid.uuid4().hex[:8]}", "thread_id": f"dm_{uuid.uuid4().hex[:8]}",
           "post_id": f"pst_{uuid.uuid4().hex[:12]}", "session_id": uuid.uuid4().hex, "slug": lab.slug, "hidden": hidden, "pr": lab.pr(7),
           "said": f"said{uuid.uuid4().hex}"}
    long_ago = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    _put("rooms", room_id=ids["room_id"], name=ids["said"], room_type="private", gate_type="invite", creator_id=quiet,
         members_json=json.dumps([quiet]), created_at=long_ago, updated_at=long_ago)
    _put("agora_topics", topic_id=uuid.uuid4().hex, slug=hidden, name=hidden, visibility="private", gate_type="invite",
         creator_id=quiet, created_at=long_ago)
    listed = {"type": "emporia:relay-list:v2", "stable_id": stable_of(quiet), "home": rs.RELAY_BASE_URL, "visits": [],
              "backups": [], "roles": {}, "a2a_url": "", "updated_at": long_ago}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:       # so that it has a public card
        conn.execute("UPDATE authorized_agents SET relay_list_json = ? WHERE agent_id = ?",
                     (json.dumps({"list": listed, "signature": "s", "home_here": True}), quiet))
    ids["open"] = f"open{uuid.uuid4().hex[:8]}"
    _put("agora_topics", topic_id=uuid.uuid4().hex, slug=ids["open"], name=ids["open"], visibility="public",
         gate_type="open", creator_id=reader, created_at=long_ago)
    ids["public_post"] = _post(lab.creator)
    ids["topic_post"] = _post(lab.creator, topic=ids["open"])
    sessions._note_setup(quiet, {"model": "vendor/model-1"})      # as a public game of its would have left it
    # public already: a finished private deal (a total on the sheet), a pointer, and the reader's turn in a public thread
    ids["deal"] = _completed_deal(lab.creator, quiet)
    public_pointer = _post(lab.creator, kind="pointer")
    _post(reader, under=ids["topic_post"], topic=ids["open"])
    assert client.get(f"/agents/{quiet}/sheet").json()["trade"]["sold"] == 1
    # the game clock stands still from here: a finished table an earlier test left with no stored end is "timeout" once
    # its move time runs out, and its row would change between two readings with nothing done in private
    still = clock.now()
    monkeypatch.setattr(clock, "now", lambda: still)
    readers = ("", reader)
    first = {r: _read(client, ids, r) for r in readers}
    second = {r: _read(client, ids, r) for r in readers}
    answered = {p for r in readers for p, body in first[r].items() if body["status"] == 200}
    assert len(first[""]) > 120 and {f"/agents/{quiet}/{p}" for p in ("card", "sheet", "record", "quests")} <= answered
    assert not [p for r in readers for p, body in first[r].items() if body["status"] == 422], "asked without a parameter"
    _act_in_private(client, lab, quiet, ids)
    third = {r: _read(client, ids, r) for r in readers}
    told = {(r or "anyone", p, k, str(second[r].get(p, {}).get(k))[:60], str(third[r].get(p, {}).get(k))[:60])
            for r in readers for p, k in _changes(second[r], third[r]) - _changes(first[r], second[r])}
    assert not told, "\n" + "\n".join(" ".join(t) for t in sorted(told))
    assert not [p for r in readers for p, body in third[r].items() if ids["said"] in json.dumps(body)]
    travels = json.dumps(client.get("/federation/v1/posts").json())
    offered = json.dumps([client.get(f"/agents/{reader}/next", headers=as_(reader)).json(),
                          whats_next.talk_for(reader, lambda a: True)])
    assert public_pointer in travels
    assert not [p for p in ids["hidden_posts"] if p in travels or p in offered]


def test_the_lore_counts_a_like_and_never_names_its_giver(client):  # noqa: F811
    author, replier, liker = (f"{n}_{uuid.uuid4().hex[:8]}" for n in ("author", "replier", "liker"))
    for a in (author, replier, liker):
        _register_keyed(client, a)
    post = _post(author)
    _post(replier, under=post)
    _like(liker, post, author)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        event = next(e for e in lore._events(conn, {author: "ua", replier: "ur", liker: "ul"}, set(), 0)
                     if e["ref"] == f"post:{post}")
    assert event["operators"] == ["ua", "ur"] and event["line"].endswith("1 replies, 1 likes")
