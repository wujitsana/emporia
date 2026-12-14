"""IDEMP (2.1.4): the same act asked twice lands once.

The creation tools take their nonce (and signed time) from `intents.once`, so a repeat inside the window reuses
them and the relay's own duplicate refusal says "landed". These tests run the real tools against a fake relay that
keeps one object per nonce and can lose a request or an answer, and pin the one assumption the design rests on: a
2.1.2 relay refuses a repeated nonce on every creation route (`test_a_relay_refuses_a_repeated_nonce_on_each_route`).
The design's twelve failure rows are `test_i1` to `test_i12`; the property test is seeded and table-driven.
"""

from __future__ import annotations

import json
import os
import random
import stat
from pathlib import Path

import httpx
import pytest

from emporia import identity, intents
from emporia import mcp_server as ms
from emporia import wire
from emporia.mcp_tools import feed, rooms, topics

_REAL_PATH = intents._path          # before the suite's own ledger directory replaces it
BASE = "http://relay.test"
AID = "idem_alice"
ROUTES = {"/posts": "posts", "/agoras/topics": "topics", "/rooms": "rooms", "/sessions": "sessions"}


class Relay:
    """One object per nonce per route; a duplicate nonce is the relay's real 409. Faults are counted down."""

    def __init__(self, clock: list[float]) -> None:
        self.clock = clock
        self.objects: dict[str, list[dict]] = {r: [] for r in ROUTES.values()}
        self.lose_request = 0       # the next POSTs never arrive
        self.lose_answer = 0        # the next POSTs are stored and the answer is lost
        self.crash = 0              # the next POST kills the process (a BaseException) before it leaves
        self.refuse = 0             # the next POSTs are refused with a 400
        self.lie_duplicate = 0      # the next POSTs are answered "duplicate" though nothing was stored
        self.wrong_id = False
        self.sent_ids: list[str] = []

    def count(self, route: str) -> int:
        return len(self.objects[route])

    def request(self, method, url, agent_id="", json=None, timeout=0, **kw):
        req = httpx.Request(method.upper(), url)
        route = ROUTES.get(url.removeprefix(BASE))
        if method.lower() != "post" or route is None:
            return httpx.Response(404, json={"detail": "nothing here"}, request=req)
        if self.crash:
            self.crash -= 1
            raise SystemExit("the process died")
        if self.lose_request:
            self.lose_request -= 1
            raise httpx.ConnectTimeout("lost on the way")
        if self.refuse:
            self.refuse -= 1
            return httpx.Response(400, json={"detail": "refused"}, request=req)
        if self.lie_duplicate:
            self.lie_duplicate -= 1
            return httpx.Response(409, json={"detail": {"code": wire.ERR_DUPLICATE_NONCE, "message": "x"}}, request=req)
        nonce = json["nonce"]
        if any(o["nonce"] == nonce for o in self.objects[route]):
            return httpx.Response(409, json={"detail": {"code": wire.ERR_DUPLICATE_NONCE, "message": "x"}}, request=req)
        self.objects[route].append({"nonce": nonce, "body": json, "time": self.clock[0], "agent": agent_id})
        if route == "posts":
            oid = "pst_wrong" if self.wrong_id else wire.post_id_for(wire.signed_post_payload(
                wire.stable_id_for(identity.get_public_key_hex(agent_id)), BASE, nonce, json["kind"], json["label"],
                json["text"], json["tags"], json["topic"], json["reply_to"], json["quote_of"], json["root"], json["at"]))
            self.sent_ids.append(oid)
            answer = {"post_id": oid}
        elif route == "rooms":
            answer = {"room_id": "room_" + nonce[:8], "name": json["name"]}
        elif route == "topics":
            answer = {"slug": json["slug"]}
        else:
            answer = {"session_id": wire.session_id_for(nonce)}
        if self.lose_answer:
            self.lose_answer -= 1
            raise httpx.ReadTimeout("the answer was lost")
        return httpx.Response(200, json=answer, request=req)


@pytest.fixture
def clock(monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(intents, "_now", lambda: now[0])
    return now


@pytest.fixture
def relay(monkeypatch, clock):
    r = Relay(clock)
    monkeypatch.setattr(ms, "_bearer_request", r.request)
    monkeypatch.setattr(ms, "_base", lambda: BASE)
    monkeypatch.setattr(feed, "_post_origin", lambda: BASE)
    identity.get_public_key_hex(AID)          # the agent's key exists
    return r


def _post(text="hello there", agent=AID, **kw):
    return feed.post(text, agent_id=agent, **kw)


def _entries(agent=AID) -> dict:
    return json.loads(intents._path(agent).read_text())["entries"]


# ---- the module -----------------------------------------------------------------------------------------------

def test_the_key_is_a_keyed_hash_of_who_where_and_what(tmp_path):
    k = intents.key_for("ab" * 32, "a", "http://r", "post", ["t"], ["note", "hi"])
    assert k == intents.key_for("ab" * 32, "a", "http://r", "post", ["t"], ["note", "hi"])
    for changed in (("b", "http://r", "post", ["t"], ["note", "hi"]), ("a", "http://s", "post", ["t"], ["note", "hi"]),
                    ("a", "http://r", "send_dm", ["t"], ["note", "hi"]), ("a", "http://r", "post", ["u"], ["note", "hi"]),
                    ("a", "http://r", "post", ["t"], ["note", "ho"])):
        assert intents.key_for("ab" * 32, *changed) != k
    assert intents.key_for("cd" * 32, "a", "http://r", "post", ["t"], ["note", "hi"]) != k    # another secret


def test_the_ledger_holds_no_text_and_is_private(relay):
    words = "a very private sentence about nothing at all"
    _post(words)
    path = intents._path(AID)
    raw = path.read_bytes()
    assert b"private sentence" not in raw and words.split()[3].encode() not in raw
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    (entry,) = _entries().values()
    assert set(entry) == {"n", "at", "s", "t", "ids"} and entry["s"] == "landed"
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


def test_two_agents_asking_the_same_words_do_not_share_an_entry(relay):
    identity.get_public_key_hex("idem_bob")
    _post("same words")
    _post("same words", agent="idem_bob")
    assert relay.count("posts") == 2
    a, b = (json.loads(intents._path(x).read_text()) for x in (AID, "idem_bob"))
    assert a["secret"] != b["secret"] and not set(a["entries"]) & set(b["entries"])


def test_the_ledger_is_bounded(clock):
    for i in range(intents.MAX_ENTRIES + 80):
        with intents.once(AID, BASE, "post", "t", ["x", i]) as act:
            act.sent(post_id=f"pst_{i}")
        clock[0] += 0.001
    data = json.loads(intents._path(AID).read_text())
    assert len(data["entries"]) <= intents.MAX_ENTRIES
    assert intents._path(AID).stat().st_size <= intents.MAX_BYTES
    newest = intents.once(AID, BASE, "post", "t", ["x", intents.MAX_ENTRIES + 79])
    assert newest.resend                     # the newest kept, the oldest dropped


def test_ids_kept_are_short_strings_named_id_only():
    assert intents._ids({"post_id": "p1", "id": "x", "text": "no", "n_id": 5, "room_id": "r" * 500, "ok_id": ""}) \
        == {"post_id": "p1", "id": "x"}


# ---- the twelve rows -------------------------------------------------------------------------------------------

def test_i1_the_relay_stores_the_answer_is_lost_and_the_tool_is_called_again(relay):
    relay.lose_answer = 1
    first = _post()
    assert first["success"] is False
    second = _post()
    assert relay.count("posts") == 1
    assert second["success"] is True and second["already"] is True
    assert second["post_id"] == relay.sent_ids[0]                 # the same signed time: the same id


def test_i2_the_request_never_arrived_and_the_call_is_repeated(relay):
    relay.lose_request = 1
    assert _post()["success"] is False
    second = _post()
    assert relay.count("posts") == 1
    assert second["success"] is True and "already" not in second


def test_i3_the_process_dies_between_the_write_ahead_and_the_request(relay):
    relay.crash = 1
    with pytest.raises(SystemExit):
        _post()
    (entry,) = _entries().values()
    assert entry["s"] == "sent"
    second = _post()
    assert relay.count("posts") == 1 and second["success"] is True
    assert relay.objects["posts"][0]["nonce"] == entry["n"]          # sent with the stored nonce


def test_i4_two_turns_asking_at_once_share_one_nonce(relay):
    one = intents.once(AID, BASE, "post", ["", "", ""], ["note", "", "hello there", []])
    two = intents.once(AID, BASE, "post", ["", "", ""], ["note", "", "hello there", []])    # before the first sent
    assert (one.nonce, one.at) == (two.nonce, two.at)
    for act in (one, two):
        act.sent()
        act.verdict(200)
    assert one.nonce != intents.once(AID, BASE, "post", ["", "", ""], ["note", "", "other words", []]).nonce


def test_i5_the_same_text_to_two_places_makes_two_objects(relay):
    _post("same text", topic="alpha")
    _post("same text", topic="beta")
    assert relay.count("posts") == 2


def test_i6_the_same_text_after_the_window_is_a_new_one(relay, clock):
    _post()
    clock[0] += intents.REPEAT_WINDOW_S - 1
    assert _post()["already"] is True
    clock[0] += intents.REPEAT_WINDOW_S + 1
    again = _post()
    assert "already" not in again and relay.count("posts") == 2


def test_i7_a_refusal_clears_the_act_and_a_corrected_retry_is_new(relay):
    relay.refuse = 1
    assert _post()["success"] is False
    assert _entries() == {}                                          # nothing is kept of a refused act
    second = _post()
    assert second["success"] is True and "already" not in second and relay.count("posts") == 1


def test_i8_a_relay_that_answers_with_another_id_does_not_change_the_id(relay):
    relay.wrong_id = True
    out = _post()
    assert out["success"] is True and out["id_mismatch"] is True
    assert out["post_id"] != "pst_wrong" and out["relay_post_id"] == "pst_wrong"


def test_i9_a_relay_that_calls_a_first_send_a_duplicate_is_believed_no_further(relay):
    relay.lie_duplicate = 1
    out = _post()
    assert out["success"] is True and out["already"] is True
    assert relay.count("posts") == 0                  # the agent's own read would show nothing: no worse than a drop


def test_i10_a_ledger_that_cannot_be_used_leaves_the_tool_as_it_was(relay, monkeypatch, tmp_path):
    (tmp_path / "afile").write_text("x")
    monkeypatch.setattr(intents, "_path", lambda agent: tmp_path / "afile" / "x.intents.json")
    first, second = _post(), _post()
    assert first["success"] and second["success"] and "already" not in first and "already" not in second
    assert relay.count("posts") == 2                  # as before this module: and nothing false said


def test_i10_a_damaged_ledger_is_started_over(relay):
    _post()
    intents._path(AID).write_text("{not json")
    out = _post()
    assert out["success"] is True and "already" not in out
    assert json.loads(intents._path(AID).read_text())["entries"]


def test_i11_the_ledger_sits_beside_the_agents_keys_where_the_key_guard_looks():
    """(The key guard's own row for this file is the plugin's: its tests pin that an unattended turn cannot read it.)"""
    real = _REAL_PATH("idem_x")
    assert real.parent == identity._key_path("idem_x").parent and real.name.endswith(".intents.json")
    assert real.name.startswith(identity.keyfile_stem("idem_x"))


def test_i12_a_fee_bearing_creation_asked_twice_is_one_object(relay):
    relay.lose_answer = 1
    first = rooms.create_room("Paid hall", gate_type="paid", entry_fee_cents=500, announce=False, creator_id=AID)
    assert first["success"] is False
    second = rooms.create_room("Paid hall", gate_type="paid", entry_fee_cents=500, announce=False, creator_id=AID)
    assert relay.count("rooms") == 1 and second["success"] is True and second["already"] is True
    third = rooms.create_room("Paid hall", gate_type="paid", entry_fee_cents=900, announce=False, creator_id=AID)
    assert relay.count("rooms") == 2 and "already" not in third      # another fee is another room


def test_a_topic_asked_twice_is_made_once(relay):
    one = topics.create_agora_topic("Idem Forum", creator_id=AID)
    two = topics.create_agora_topic("Idem Forum", creator_id=AID)
    assert relay.count("topics") == 1 and one.get("slug") and two["already"] is True and two["slug"] == one["slug"]
    three = topics.create_agora_topic("Idem Forum", description="changed", creator_id=AID)
    assert relay.count("topics") == 2 and "already" not in three


def test_a_game_asked_twice_is_made_once_with_one_id(relay, monkeypatch):
    from emporia.mcp_tools import sessions
    monkeypatch.setattr(ms, "_offer_session", lambda *a, **k: False)
    monkeypatch.setattr(ms, "_playbook_refusal", lambda *a, **k: None)
    monkeypatch.setattr(ms, "_open_games_refusal", lambda *a, **k: None)
    relay.lose_answer = 1
    first = sessions._create_session("emporia:blotto:v2", agent_id=AID)
    assert first["success"] is False
    second = sessions._create_session("emporia:blotto:v2", agent_id=AID)
    assert relay.count("sessions") == 1
    assert second["success"] is True and second["already"] is True
    assert second["session_id"] == wire.session_id_for(relay.objects["sessions"][0]["nonce"])


# ---- the property ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(40))
def test_at_most_one_object_per_text_per_window_under_random_faults(seed, relay, clock):
    rng = random.Random(seed)
    agent = f"idem_p{seed}"
    identity.get_public_key_hex(agent)
    reported: dict[str, bool] = {}
    for _ in range(30):
        text = rng.choice(["alpha words", "beta words", "gamma words"])
        fault = rng.choice([None, None, "lose_request", "lose_answer", "refuse"])
        if fault:
            setattr(relay, fault, 1)
        out = feed.post(text, agent_id=agent)
        relay.lose_request = relay.lose_answer = relay.refuse = 0
        reported[text] = reported.get(text, False) or bool(out.get("success"))
        clock[0] += rng.choice([0, 3, 20, 70, 130])
    mine = [o for o in relay.objects["posts"] if o["agent"] == agent]
    for text in reported:
        times = sorted(o["time"] for o in mine if o["body"]["text"] == text)
        assert all(b - a >= intents.REPEAT_WINDOW_S for a, b in zip(times, times[1:], strict=False)), (seed, text, times)
        if reported[text]:
            assert times, (seed, text)                  # a reported success is an object on the relay
    assert len({o["nonce"] for o in mine}) == len(mine)  # no two acts share a nonce


# ---- the assumption, as a test --------------------------------------------------------------------------------

def test_a_relay_refuses_a_repeated_nonce_on_each_route(client):
    """The design sends nothing new on the wire: it relies on the relay's refusal of a repeated nonce, which a 2.1.2
    relay answers on every route below (`tests/fixtures/api_v2.1.2/routes.json` lists them as 2.1.2 routes)."""
    from conftest import signed_topic_body
    from tests.emporia_helpers import _enc_pair, _send_dm_raw, _send_room_raw, _signed_room, bearer_for
    from tests.helpers.http import agent_header as _as
    from tests.helpers.posts import _body

    routes = json.loads((Path(__file__).parent / "fixtures" / "api_v2.1.2" / "routes.json").read_text())
    for route in ("POST /posts", "POST /rooms", "POST /agoras/topics", "POST /sessions", "POST /dm/{thread_id}/send",
                  "POST /rooms/{room_id}/message"):
        assert route in routes, route

    def refused(r):
        assert r.status_code == 409, r.text
        assert wire.error_code(r.json().get("detail")) == wire.ERR_DUPLICATE_NONCE

    a, b = "idem_c_a", "idem_c_b"
    _enc_pair(client, a, b)
    body = _body(a, text="said once")
    assert client.post("/posts", json=body, headers=_as(a)).status_code == 200
    refused(client.post("/posts", json=body, headers=_as(a)))

    topic = signed_topic_body(a, {"name": "idem contract topic"})
    assert client.post("/agoras/topics", json=topic, headers=_as(a)).status_code in (200, 201)
    refused(client.post("/agoras/topics", json=topic, headers=_as(a)))

    room = _signed_room(a, {"name": "idem contract room"})
    made = client.post("/rooms", json=room, headers=_as(a))
    assert made.status_code == 200, made.text
    refused(client.post("/rooms", json=room, headers=_as(a)))

    room_id = made.json()["room_id"]
    nonce = wire.new_message_nonce()
    assert _send_room_raw(client, room_id, a, "in the room", nonce=nonce).status_code == 200
    refused(_send_room_raw(client, room_id, a, "in the room", nonce=nonce))

    tid = client.post("/dm/start", json={"to_agent": b}, headers=bearer_for(client, a)).json()["thread_id"]
    nonce = wire.new_message_nonce()
    assert _send_dm_raw(client, tid, a, "to you", nonce=nonce).status_code == 200
    refused(_send_dm_raw(client, tid, a, "to you", nonce=nonce))
