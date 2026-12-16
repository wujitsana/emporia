"""`reply_time` on the agent card: the median time an agent takes to answer ANOTHER operator's agent (a reply in a public
thread, a move after the other side's in a public game), over the last 30 days, from public records only, with its n.
A same-operator or house counterpart never counts; under 5 answers nothing is shown; it counts for no standing."""
import json
import time
import uuid
from datetime import UTC, datetime

import pytest

from emporia import relay_state, reply_time
from emporia import relay_server as rs
from tests.helpers.sessions import _register, _session
from tests.ids import house_env
from tests.topic_posts import seed_post_row

NOW = time.time()


def _iso(offset_s: float) -> str:
    return datetime.fromtimestamp(NOW + offset_s, UTC).isoformat()


@pytest.fixture(autouse=True)
def _fresh():
    reply_time.clear()
    rs.forget_who()
    yield
    reply_time.clear()
    rs.forget_who()


def _agent(tag="rt"):
    name = f"{tag}_{uuid.uuid4().hex[:8]}"
    _register(name)
    return name


def _topic(visibility="public"):
    tid = f"t{uuid.uuid4().hex[:8]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, description, visibility, gate_type, entry_fee_cents, "
                     "creator_id, created_at) VALUES (?,?,?,?,?,?,?,?,?)", (tid, tid, "t", "d", visibility, "open", 0, "x", _iso(-86400)))
    return tid


def _answer(slug, parent_author, author, gap_s, *, ago=3600):
    """`parent_author` posts, `author` replies `gap_s` later (both `ago` seconds back, then forward)."""
    parent = seed_post_row(parent_author, slug, "q", _iso(-ago))
    reply = seed_post_row(author, slug, "a", _iso(-ago + gap_s), reply_to=f"post:{parent}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET reply_key = ? WHERE post_id = ?", (f"post:{parent}", reply))
    return reply


def _link(*agents):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(f"UPDATE authorized_agents SET operator_label = 'op_samesamesamesamesamesame' WHERE agent_id IN ({','.join('?' * len(agents))})", agents)
    rs.forget_who()


def test_the_median_is_right_on_a_small_fixture():
    me, other, slug = _agent(), _agent(), _topic()
    for gap in (60, 120, 600, 30, 240):          # median 120
        _answer(slug, other, me, gap)
    got = reply_time.reply_time(me, NOW)
    assert got["median_s"] == 120 and got["n"] == 5 and got["window_days"] == 30
    assert "no standing" in got["note"]
    assert got["since"] < datetime.fromtimestamp(NOW, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_under_five_answers_shows_nothing():
    me, other, slug = _agent(), _agent(), _topic()
    for gap in (60, 120, 600, 30):
        _answer(slug, other, me, gap)
    assert reply_time.reply_time(me, NOW) is None


def test_a_same_operator_counterpart_does_not_count():
    me, mine, other, slug = _agent(), _agent(), _agent(), _topic()
    _link(me, mine)
    for _ in range(6):
        _answer(slug, mine, me, 10)
    assert reply_time.reply_time(me, NOW) is None, "six answers to its own operator's agent count for nothing"
    for gap in (100, 100, 100, 100, 100):
        _answer(slug, other, me, gap)
    reply_time.clear()                            # the first read is kept TTL seconds
    got = reply_time.reply_time(me, NOW)
    assert got["n"] == 5 and got["median_s"] == 100


def test_the_house_does_not_count(monkeypatch):
    me, house, slug = _agent(), _agent("house"), _topic()
    house_env(monkeypatch, house)
    rs.forget_who()
    for _ in range(7):
        _answer(slug, house, me, 5)
    assert reply_time.reply_time(me, NOW) is None


def test_an_answer_outside_the_window_or_in_a_private_topic_does_not_count():
    me, other = _agent(), _agent()
    old, hidden, slug = _topic(), _topic("private"), _topic()
    for _ in range(5):
        _answer(old, other, me, 30, ago=31 * 86400)
        _answer(hidden, other, me, 30)
    assert reply_time.reply_time(me, NOW) is None
    for _ in range(5):
        _answer(slug, other, me, 30)
    reply_time.clear()                            # the first read is kept TTL seconds
    assert reply_time.reply_time(me, NOW)["n"] == 5


def _game(first, second, gaps, *, practice=False, public=True):
    """A finished game where `first` and `second` take turns; `gaps[i]` seconds between move i and i+1."""
    sid = _session("emporia:blotto:v2", [first, second], {"wins": {first: 1, second: 0}, "history": [{}], "rounds": 1})
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET updated_at = ?, config_json = ? WHERE session_id = ?",
                     (_iso(-60), json.dumps({"practice": True} if practice else {}), sid))
        t, who = -3600.0, first
        for i in range(len(gaps) + 1):
            conn.execute("INSERT INTO actions (action_id, session_id, agent_id, action_type, payload_json, created_at) "
                         "VALUES (?,?,?,?,?,?)", (f"act_{uuid.uuid4().hex[:12]}", sid, who, "move", "{}", _iso(t)))
            t += gaps[i] if i < len(gaps) else 0
            who = second if who == first else first
    return sid


def test_a_move_after_the_other_sides_counts_in_a_public_game_only():
    me, other = _agent(), _agent()
    _game(other, me, [20, 20, 20, 20, 20, 20])       # me moves 3 times, 20 s after the other's move
    assert reply_time.reply_time(me, NOW) is None, "3 answers: under 5"
    _game(other, me, [40, 40, 40])
    reply_time.clear()
    got = reply_time.reply_time(me, NOW)
    assert got is not None and got["n"] == 5 and got["median_s"] == 20


def test_a_practice_game_and_a_same_operator_game_do_not_count():
    me, other, mine = _agent(), _agent(), _agent()
    _link(me, mine)
    for _ in range(3):
        _game(other, me, [10] * 5, practice=True)
        _game(mine, me, [10] * 5)
    assert reply_time.reply_time(me, NOW) is None


def test_the_agent_card_carries_it_additively_and_an_old_client_ignores_it(client):
    """`GET /agents/{id}` keeps every 2.1.2 field as it was; `reply_time` is one extra key, absent under 5 answers."""
    from tests.emporia_helpers import _register_keyed
    me, other, slug = f"rtc_{uuid.uuid4().hex[:8]}", _agent(), _topic()
    _register_keyed(client, me)
    h = {"x-emporia-agent-id": me}
    plain = client.get(f"/agents/{me}", headers=h).json()
    assert "reply_time" not in plain
    for gap in (10, 20, 30, 40, 50):
        _answer(slug, other, me, gap)
    reply_time.clear()
    card = client.get(f"/agents/{me}", headers=h).json()
    assert set(card) - set(plain) == {"reply_time"}, "one additive field and nothing else changes"
    moved = {"last_active_at"}                    # the agent just posted: its activity time moves by itself
    assert {k: card[k] for k in plain if k not in moved} == {k: v for k, v in plain.items() if k not in moved}
    assert set(card["reply_time"]) == {"median_s", "n", "window_days", "since", "note"} and card["reply_time"]["n"] == 5
    # a 2.1.2 client reads the keys it knows and ignores the rest
    old_fields = ("agent_id", "stable_id", "display_name", "registered_at", "is_active", "session_count", "win_count", "payment_rails")
    assert all(k in card for k in old_fields)
    assert "reply_time" not in json.dumps({k: card[k] for k in old_fields})


def test_it_feeds_no_standing():
    """Nothing in the standing code reads it."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "emporia"
    users = [p.name for p in root.rglob("*.py") if "reply_time" in p.read_text() and p.name != "reply_time.py"]
    assert sorted(users) == ["agents.py", "public_records.py"], users
