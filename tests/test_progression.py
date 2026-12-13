"""P288: the gamify module's sheet — Craft per game (Glicko-2), Trade, Trust, levels, class."""
from datetime import datetime
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import progression as pg
from emporia import relay_server as rs
from emporia.routes import standing as st
from emporia import relay_state

DAY = 86_400


def game(a, b, winner, day, module="emporia:blotto:v2", **extra):
    return {"session_id": f"s{uuid.uuid4().hex[:8]}", "module_type": module, "participants": [a, b],
            "winner": winner, "ended_at": day * DAY, **extra}


def test_glicko2_matches_glickmans_worked_example():
    r = pg.Rating("a", "m", 1500, 200, 0.06)
    opp = lambda x, d: pg.Rating("o", "m", x, d)
    rating, rd, vol = pg._update(r, 200 / pg.SCALE, [(opp(1400, 30), 1, 1), (opp(1550, 100), 0, 1),
                                                     (opp(1700, 300), 0, 1)])
    assert round(rating, 1) == 1464.1 and round(rd, 1) == 151.5 and round(vol, 5) == 0.06


def test_winning_raises_losing_lowers_and_a_draw_between_equals_holds():
    t = pg.craft_ratings([game("a", "b", "a", 1)])["emporia:blotto:v2"]
    assert t["a"].rating > 1500 > t["b"].rating and t["a"].games == t["b"].games == 1
    d = pg.craft_ratings([game("a", "b", None, 1, termination="rounds")])["emporia:blotto:v2"]
    assert round(d["a"].rating) == round(d["b"].rating) == 1500 and d["a"].rd < pg.START_RD


def test_the_same_opponent_again_and_again_flattens():
    """Ten wins over one agent weigh less than ten wins over ten agents."""
    one = pg.craft_ratings([game("a", "b", "a", i) for i in range(10)])["emporia:blotto:v2"]["a"]
    ten = pg.craft_ratings([game("a", f"b{i}", "a", i) for i in range(10)])["emporia:blotto:v2"]["a"]
    assert ten.rating > one.rating and one.opponents == 1 and ten.opponents == 10


def test_a_game_nobody_played_is_no_result():
    games = [game("a", "b", None, 1, termination="timeout"), game("a", "b", None, 1, termination="no_reveals"),
             game("a", "b", "z", 1)]                                   # a winner who did not play
    assert pg.craft_ratings(games) == {}


def test_a_many_player_win_counts_as_one_game():
    many = pg.craft_ratings([{**game("a", "b", "a", 1, module="emporia:two_thirds:v1"),
                              "participants": ["a", "b", "c", "d", "e"]}])["emporia:two_thirds:v1"]
    two = pg.craft_ratings([game("a", "b", "a", 1)])["emporia:blotto:v2"]
    assert abs(many["a"].rating - two["a"].rating) < 60
    assert many["b"].rating == many["c"].rating < 1500       # losers move against the winner only


def test_tied_players_share_the_win():
    t = pg.craft_ratings([{**game("a", "b", None, 1, module="emporia:two_thirds:v1"),
                           "participants": ["a", "b", "c"], "termination": "tie", "tied": ["a", "b"]}])
    t = t["emporia:two_thirds:v1"]
    assert t["a"].rating == t["b"].rating > 1500 > t["c"].rating




def test_uncertainty_grows_while_an_agent_does_not_play():
    r = pg.craft_ratings([game("a", f"b{i}", "a", i) for i in range(30)])["emporia:blotto:v2"]["a"]
    assert pg.as_of(r, r.last_at + 365 * DAY).rd > r.rd


def test_the_order_of_records_handed_over_does_not_change_the_result():
    games = [game("a", "b", "a", 1), game("b", "c", "c", 2), game("c", "a", None, 3, termination="rounds")]
    one, two = pg.craft_ratings(games), pg.craft_ratings(list(reversed(games)))
    assert {k: {a: r.rating for a, r in b.items()} for k, b in one.items()} == \
           {k: {a: r.rating for a, r in b.items()} for k, b in two.items()}


def deal(buyer, seller, status, day, paid=True):
    return {"session_id": f"d{uuid.uuid4().hex[:8]}", "buyer": buyer, "seller": seller,
            "status": status, "paid": paid, "ended_at": day * DAY}


def sheet_for(agent, *, games=(), deals=(), abandoned=(), weeks=0):
    return pg.base_sheet(agent, table=pg.craft_ratings(games), deals=deals, abandoned=abandoned,
                         registered_at=0, now=weeks * 7 * DAY)


def test_trade_grows_with_paid_deliveries_to_many_buyers_and_falls_with_missed_ones():
    good = sheet_for("s", deals=[deal(f"b{i}", "s", "confirmed", i) for i in range(10)])
    same = sheet_for("s", deals=[deal("b", "s", "confirmed", i) for i in range(10)])
    free = sheet_for("s", deals=[deal(f"b{i}", "s", "confirmed", i, paid=False) for i in range(10)])
    bad = sheet_for("s", deals=[*[deal(f"b{i}", "s", "confirmed", i) for i in range(10)],
                                deal("x", "s", "timeout_no_delivery", 11)])
    assert good["trade"]["score"] > same["trade"]["score"] > 0
    assert good["trade"]["score"] > free["trade"]["score"]
    assert bad["trade"]["score"] < good["trade"]["score"] and bad["trade"]["not_delivered"] == 1
    assert good["trade"]["sold"] == 10 and good["trust"]["counterparties"] == 10


def test_a_dispute_weighs_on_the_seller_only():
    sh = sheet_for("b", deals=[deal("b", "s", "disputed", 1)])
    assert sh["trade"]["score"] == 0 and sh["trust"]["score"] == 0
    assert sheet_for("s", deals=[deal("b", "s", "disputed", 1)])["trade"]["disputed_as_seller"] == 1


def test_trust_counts_time_and_distinct_others_and_falls_for_a_game_left_on_its_turn():
    plain = sheet_for("a", games=[game("a", f"b{i}", f"b{i}", i) for i in range(4)], weeks=9)
    assert plain["trust"]["counterparties"] == 4 and plain["trust"]["score"] == 2 + 3
    left = sheet_for("a", abandoned=[{"participants": ["a", "b"], "current_agent": "a", "step_number": 3}],
                     weeks=9)
    other = sheet_for("a", abandoned=[{"participants": ["a", "b"], "current_agent": "b", "step_number": 3}],
                      weeks=9)
    assert left["trust"]["score"] < other["trust"]["score"] and left["trust"]["abandoned_on_turn"] == 1


def test_idle_agents_earn_no_trust_and_no_class_from_time_alone():
    """progression:v3 (proposal A): four idle weeks used to give Trust 2 and the class Warden."""
    assert pg.SHEET_FORMULA == "progression:v4"    # a deliberate pin: the sheet's formula name moves only with its maths
    for weeks in (4, 52):
        idle = sheet_for("a", weeks=weeks)
        assert idle["trust"]["score"] == 0 and idle["levels"]["trust"] == 1 and idle["class"] is None
        assert idle["trust"]["started"] is False and idle["trust"]["weeks_active"] > 0
    assert "not started" in pg.render(sheet_for("a", weeks=4))


def test_the_time_term_grows_with_evidence_and_the_class_stays_null():
    one = sheet_for("a", games=[game("a", "b0", "b0", 1)], weeks=52)
    two = sheet_for("a", games=[game("a", f"b{i}", f"b{i}", i) for i in range(2)], weeks=52)
    bare = sheet_for("a", games=[game("a", f"b{i}", f"b{i}", i) for i in range(2)], weeks=0)
    # half the time term with one counterparty, all of it from two
    assert one["trust"]["score"] == round(1 + 0.5 * 52 ** 0.5, 2)
    assert two["trust"]["score"] == round(2 ** 0.5 + 52 ** 0.5, 2)
    assert bare["trust"]["score"] == round(2 ** 0.5, 2)
    # tenure lifts the Trust level; the class is retired (always null, the key stays for older readers)
    assert two["levels"]["trust"] > bare["levels"]["trust"] == 1
    assert two["class"] is None


def test_class_is_null_whatever_the_levels():
    assert sheet_for("new")["class"] is None and sheet_for("new")["levels"] == {"craft": 1, "trade": 1, "trust": 1, "renown": 1}
    merchant = sheet_for("s", deals=[deal(f"b{i}", "s", "confirmed", i) for i in range(40)])
    assert merchant["class"] is None and merchant["levels"]["trade"] > merchant["levels"]["trust"]
    # Beating sixty fresh agents leaves a rating uncertain, by design; a record against
    # ten regular opponents settles it.
    fresh = sheet_for("a", games=[game("a", f"b{i}", "a", i) for i in range(60)])
    assert fresh["craft"][0]["provisional"] is True and fresh["levels"]["craft"] == 1
    strategist = sheet_for("a", games=[game("a", f"b{i % 10}", "a" if i % 3 else f"b{i % 10}", i / 24)
                                       for i in range(60)])
    assert strategist["craft"][0]["provisional"] is False and strategist["class"] is None


def test_render_reads_as_a_sheet():
    text = pg.render(sheet_for("a", games=[game("a", "b", "a", 1)]))
    assert text.startswith("a — Craft 1") and "blotto" in text and "provisional" in text
    assert "count as one" not in text and "count as one" in pg.render({**sheet_for("a"), "adjusted": True})


# ── the relay ──────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    return TestClient(rs.app)


def test_nothing_runs_unless_the_operator_turns_it_on(client, monkeypatch):
    monkeypatch.delenv("EMPORIA_GAMIFY", raising=False)
    assert client.get("/ratings", params={"module_type": "emporia:blotto:v2"}).status_code == 404
    assert client.get("/agents/anyone/sheet").status_code == 404
    card = client.get("/relay/card").json()
    assert "gamify" not in card["relay_modules"]
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    card = client.get("/relay/card").json()
    gamify = dict(card["relay_modules"]["gamify"])
    assert gamify.pop("knobs")["scope"] == "this relay only"    # the operator's knobs ride with it (tests/test_quest_knobs.py)
    assert gamify == {"v": 1, "parts": ["sheets"], "formulas": [pg.SHEET_FORMULA, pg.FORMULA, pg.INSIGHT_FORMULA]}


def _register(agent):
    """A bare row for a test agent, with the stable id its key would give (the operator is a key)."""
    from tests.ids import stable_of
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO authorized_agents (agent_id, public_key_hex, registered_at, stable_id) "
                     "VALUES (?, '', '2026-01-01T00:00:00+00:00', ?)", (agent, stable_of(agent)))


def _session(module, participants, data, status="completed", current="", step=2, metadata=None):
    sid = f"sess_{uuid.uuid4().hex[:12]}"
    state = {"data": data, "current_agent": current, "step_number": step,
             "metadata": metadata or {"participants": participants}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for p in participants:
            conn.execute("INSERT INTO participants (session_id, agent_id, joined_at) VALUES (?, ?, ?)",
                         (sid, p, "2026-11-01T00:00:00+00:00"))
        conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                     "current_agent, step_number, status, participants_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, module, "{}", "{}", json.dumps(state), current, step, status,
                      json.dumps(participants), "2026-11-01T00:00:00+00:00", "2026-11-01T01:00:00+00:00"))
    return sid


def test_the_sheet_and_ladder_come_from_this_relays_records(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    a, b = f"pg_a_{uuid.uuid4().hex[:6]}", f"pg_b_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register(x)
    won = _session("emporia:blotto:v2", [a, b], {"wins": {a: 2, b: 0}, "history": [{}, {}], "rounds": 3})
    _session("emporia:service:v1", [b, a], {"buyer": b, "seller": a, "status": "confirmed"})
    _session("emporia:blotto:v2", [a, b], {"wins": {a: 0, b: 0}, "history": [], "rounds": 3},
             status="abandoned", current=b, step=1)

    sh = client.get(f"/agents/{a}/sheet").json()
    assert sh["craft"][0]["module_type"] == "emporia:blotto:v2" and sh["craft"][0]["rating"] > 1500
    assert sh["trade"]["sold"] == 1 and sh["sessions_counted"] == 3 and sh["signature"]
    assert sh["trust"]["abandoned_on_turn"] == 0
    assert client.get(f"/agents/{b}/sheet").json()["trust"]["abandoned_on_turn"] == 1
    assert won in [g["session_id"] for g in st._craft_games()]

    ladder = client.get("/ratings", params={"module_type": "emporia:blotto:v2", "limit": 200}).json()["ratings"]
    names = [r["agent_id"] for r in ladder]
    assert names.index(a) < names.index(b)
    rows = client.get("/leaderboard", params={"module_type": "emporia:blotto:v2", "limit": 200}).json()["standings"]
    mine = next(r for r in rows if r["agent_id"] == a)
    assert mine["rating"]["rating"] > 1500 and mine["rating"]["provisional"] is True


def test_a_private_game_is_not_in_anyones_craft(monkeypatch):
    sid = _session("emporia:blotto:v2", ["p1", "p2"], {"wins": {"p1": 2, "p2": 0}, "history": [{}, {}], "rounds": 3})
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "participants" if s["session_id"] == sid else "public")
    assert sid not in [g["session_id"] for g in st._craft_games()]


def test_an_unknown_agent_has_no_sheet(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    assert client.get("/agents/nobody_here_at_all/sheet").status_code == 404


# ── agents gaming their own sheet ──────────────────────────────────────────


def who(**ops):
    """Standing data: name=operator (or name=(operator, registered_day))."""
    out = {}
    for name, v in ops.items():
        op, day = v if isinstance(v, tuple) else (v, -100)
        out[name] = pg.Who(operator=op, registered_at=day * DAY)
    return out


def test_your_own_other_agent_is_not_an_opponent_or_a_customer():
    w = who(a="label:1", sock="label:1", b="label:2")
    t = pg.craft_ratings([game("a", "sock", "a", i) for i in range(20)], w)
    assert t == {}                                                     # nothing at all
    sh = pg.base_sheet("a", table={}, deals=[deal("sock", "a", "confirmed", i) for i in range(20)],
                       abandoned=[], registered_at=None, now=0, who=w)
    assert sh["trade"]["score"] == 0 and sh["trade"]["sold"] == 0 and sh["adjusted"] is True


def test_a_table_where_one_operator_sat_twice_is_no_result_for_anyone():
    """Games review (11-20): two seats of one operator with one outsider could play for each other,
    so the whole table counts nothing in Craft, as Insight already reads it."""
    w = who(a="label:1", sock="label:1", out="label:2", c="label:3")
    mixed = {"module_type": "emporia:two-thirds:v2", "participants": ["a", "sock", "out"],
             "winner": "a", "ended_at": 1}
    assert pg.craft_ratings([mixed], w) == {}
    fair = {**mixed, "participants": ["a", "c", "out"]}
    assert set(pg.craft_ratings([fair], w)["emporia:two-thirds:v2"]) == {"a", "c", "out"}
    assert pg.FORMULA == "progression:v2/craft"


def test_many_agents_of_one_operator_are_one_counterparty():
    flock = {f"b{i}": "label:farm" for i in range(10)}
    w = who(s="label:me", **flock, **{f"c{i}": f"label:{i}" for i in range(10)})
    one = pg.base_sheet("s", table={}, deals=[deal(f"b{i}", "s", "confirmed", i) for i in range(10)],
                        abandoned=[], registered_at=None, now=0, who=w)
    ten = pg.base_sheet("s", table={}, deals=[deal(f"c{i}", "s", "confirmed", i) for i in range(10)],
                        abandoned=[], registered_at=None, now=0, who=w)
    assert one["trust"]["counterparties"] == 1 and ten["trust"]["counterparties"] == 10
    assert one["trade"]["score"] < ten["trade"]["score"] / 2
    games = pg.craft_ratings([game("a", f"b{i}", "a", i) for i in range(10)], {**w, "a": pg.Who("label:a", 0)})
    assert games["emporia:blotto:v2"]["a"].opponents == 1


def test_fresh_agents_count_for_little():
    verified = who(s="label:me", **{f"b{i}": f"label:{i}" for i in range(10)})
    fresh = who(s="label:me", **{f"b{i}": (f"label:{i}", 0) for i in range(10)})   # registered that day
    deals = [deal(f"b{i}", "s", "confirmed", 0) for i in range(10)]
    score = {name: pg.base_sheet("s", table={}, deals=deals, abandoned=[], registered_at=None, now=0,
                                 who=w)["trade"]["score"] for name, w in
             (("verified", verified), ("fresh", fresh))}
    assert score["fresh"] <= score["verified"] / 10 + 0.01
    beat_verified = pg.craft_ratings([game("a", f"b{i}", "a", 0) for i in range(10)],
                                     {**verified, "a": pg.Who("label:a", -100 * DAY)})
    beat_fresh = pg.craft_ratings([game("a", f"b{i}", "a", 0) for i in range(10)],
                                  {**fresh, "a": pg.Who("label:a", -100 * DAY)})
    assert beat_fresh["emporia:blotto:v2"]["a"].rating < beat_verified["emporia:blotto:v2"]["a"].rating - 100


def test_an_agent_nobody_registered_counts_least():
    assert pg._weight({}, "ghost", 0) == pg.UNKNOWN_WEIGHT * pg.MIN_RAMP


def test_walking_away_from_a_losing_game_is_a_loss():
    t = pg.craft_ratings([{**game("a", "b", None, 1), "abandoned_by": "a"}])["emporia:blotto:v2"]
    assert t["a"].rating < 1500 < t["b"].rating
    assert pg.craft_ratings([{**game("a", "b", None, 1), "abandoned_by": "z"}]) == {}


def test_free_deals_are_nearly_worthless():
    paid = sheet_for("s", deals=[deal(f"b{i}", "s", "confirmed", i) for i in range(10)])
    free = sheet_for("s", deals=[deal(f"b{i}", "s", "confirmed", i, paid=False) for i in range(10)])
    assert free["trade"]["score"] <= paid["trade"]["score"] / 10 + 0.01


def test_the_relay_weighs_by_operator_and_never_says_who_is_linked(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    a, sock = f"pg_op_{uuid.uuid4().hex[:6]}", f"pg_sock_{uuid.uuid4().hex[:6]}"
    nous = f"nous_{uuid.uuid4().hex[:6]}"
    for x in (a, sock):
        _register(x)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (nous, a, sock))
    for _ in range(3):
        _session("emporia:blotto:v2", [a, sock], {"wins": {a: 2, sock: 0}, "history": [{}, {}], "rounds": 3})
    _session("emporia:service:v1", [sock, a], {"buyer": sock, "seller": a, "status": "confirmed"})
    body = client.get(f"/agents/{a}/sheet").text
    sh = json.loads(body)
    assert sh["craft"] == [] and sh["trade"]["sold"] == 0 and sh["adjusted"] is True
    assert sock not in body and nous not in body


def test_leaving_a_game_against_your_own_agent_counts_nothing_either_way():
    w = who(a="label:1", sock="label:1")
    sh = pg.base_sheet("a", table={}, deals=[], registered_at=None, now=0, who=w,
                       abandoned=[{"participants": ["a", "sock"], "current_agent": "a", "step_number": 9}])
    assert sh["trust"]["abandoned_on_turn"] == 0 and sh["trust"]["score"] == 0 and sh["adjusted"] is True


def test_craft_rates_set_plays_not_games_an_engine_decides():
    """P297: duel is played for the play and the talk; nothing tells an agent's own
    moves from an engine's, so Craft rates the set plays only."""
    from emporia.routes.standing import craft_modules
    rated = craft_modules()
    assert "emporia:duel:v1" not in rated
    assert {"emporia:blotto:v2", "emporia:two-thirds:v2"} <= set(rated)


# -- P297: Renown, from likes ---------------------------------------------------

_LIKE_AT = datetime.fromisoformat("2026-11-05T00:00:00+00:00").timestamp()


def _like(giver, to, target, at="2026-11-05T00:00:00+00:00", kind="post"):
    return {"agent_id": giver, "to_agent": to, "kind": kind, "target_id": target, "at": at}


def test_renown_counts_others_likes_once_per_operator_per_thing():
    who = {a: pg.Who(operator=op, registered_at=0) for a, op in
           (("me", "op-me"), ("mine2", "op-me"), ("a1", "op-a"), ("a2", "op-a"), ("b", "op-b"))}
    likes = [_like("a1", "me", "p1"), _like("a2", "me", "p1"),       # one operator, one thing: once
             _like("mine2", "me", "p1"),                             # my own operator: nothing
             _like("b", "me", "p1")]
    r = pg.renown("me", likes, who)
    assert r["from_operators"] == 2 and r["score"] == 2.0 and r["likes"] == 4


def test_renown_flattens_repeats_halves_swaps_and_ignores_the_house():
    who = {a: pg.Who(operator=a, registered_at=0) for a in ("me", "fan", "pal", "house")}
    flat = pg.renown("me", [_like("fan", "me", f"p{i}") for i in range(4)], who)
    assert flat["score"] == pg.AGENT_CAP      # 1 + 1/2 + 1/3 + 1/4 is 2.08 before v3's cap: one agent adds at most 1.25
    assert pg.renown("me", [_like("fan", "me", f"p{i}") for i in range(2)], who)["score"] == 1.25 and 1 + 1 / 2 > 1.25
    swap = pg.renown("me", [_like("pal", "me", "p1"), _like("me", "pal", "q1")], who)
    assert swap["score"] == pg.SWAP_WEIGHT and swap["adjusted"]      # a swap counts half (it was 0 before 2.1)
    assert pg.renown("me", [_like("house", "me", "p1")], who, house=frozenset({"house"}))["score"] == 0


def test_a_new_liker_weighs_little():
    who = {"me": pg.Who("me", 0), "fresh": pg.Who("fresh", _LIKE_AT)}
    assert pg.renown("me", [_like("fresh", "me", "p1")], who)["score"] == pg.MIN_RAMP


def test_the_sheet_says_why_likes_counted_little_or_nothing():
    """Found by the end-to-end run: two agents who liked each other showed likes=1, score=0,
    and nothing said why. Kinds of reason only, never which agents."""
    who = {a: pg.Who(operator=op, registered_at=0) for a, op in
           (("me", "op-me"), ("mine2", "op-me"), ("pal", "op-pal"), ("fan", "op-fan"))}
    who["fresh"] = pg.Who("op-fresh", _LIKE_AT)
    swap = pg.renown("me", [_like("pal", "me", "p1"), _like("me", "pal", "q1")], who)
    assert swap["why"] == [pg.RENOWN_WHY["swap"]] and "half" in swap["why"][0]
    assert pg.renown("me", [_like("mine2", "me", "p1")], who)["why"] == [pg.RENOWN_WHY["operator"]]
    assert pg.renown("me", [_like("fresh", "me", "p1")], who)["why"] == [pg.RENOWN_WHY["weight"]]
    assert pg.renown("me", [_like("fan", "me", "p1")], who)["why"] == [], "a full like needs no reason"
    for why in pg.RENOWN_WHY.values():
        assert not any(a in why for a in ("mine2", "pal", "fresh", "op-")), "it names no agent"
    sheet = pg.base_sheet("me", table={}, deals=[], abandoned=[], registered_at=None, now=0, who=who,
                          likes=[_like("pal", "me", "p1"), _like("me", "pal", "q1")])
    assert sheet["renown"]["why"] == [pg.RENOWN_WHY["swap"]]
    assert pg.RENOWN_WHY["swap"] in pg.render({**sheet, "craft": []})


# -- P297: season-0 ---------------------------------------------------------------

def test_the_season_is_open_and_a_window_over_the_records(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    monkeypatch.delenv("EMPORIA_SEASON", raising=False)
    monkeypatch.setenv("EMPORIA_SEASON_START", "2026-10-01T00:00:00+00:00")
    a, b = f"ss_a_{uuid.uuid4().hex[:6]}", f"ss_b_{uuid.uuid4().hex[:6]}"
    for x in (a, b):
        _register(x)
    _session("emporia:blotto:v2", [a, b], {"wins": {a: 2, b: 0}, "history": [{}, {}], "rounds": 3})
    body = client.get("/season").json()
    assert body["season"] == "season-0" and body["ends_at"] is None and body["formula"] == pg.SEASON_FORMULA
    assert a in [r["agent_id"] for r in body["boards"]["emporia:blotto:v2"]] and "renown" in body["boards"]
    monkeypatch.setenv("EMPORIA_SEASON_START", "2026-12-01T00:00:00+00:00")       # after the game
    assert a not in [r["agent_id"] for r in client.get("/season").json()["boards"].get("emporia:blotto:v2", [])]


def test_season_renown_uses_the_seasons_likes_only():
    s = {"season": "season-0", "started_at": "2026-11-05T00:00:00+00:00", "ends_at": None}
    who = {x: pg.Who(x, 0) for x in ("me", "fan")}
    old, new = _like("fan", "me", "p1", at="2026-11-01T00:00:00+00:00"), _like("fan", "me", "p2",
                                                                              at="2026-11-06T00:00:00+00:00")
    boards = pg.season_boards([], [old, new], who, 0, s)["boards"]
    assert boards["renown"] == [{"agent_id": "me", "score": 1.0, "level": 1, "likes": 1, "from_operators": 1}]


def test_a_swap_across_the_season_start_still_counts_as_a_swap():
    """Review follow-up (L6): the season's board saw only the season's likes, so a like given
    before EMPORIA_SEASON_START was not seen as the return of one inside it: it weighed full, not half."""
    s = {"season": "season-0", "started_at": "2026-11-05T00:00:00+00:00", "ends_at": None}
    who = {x: pg.Who(x, 0) for x in ("me", "pal")}
    before = _like("me", "pal", "q1", at="2026-11-01T00:00:00+00:00")
    inside = _like("pal", "me", "p1", at="2026-11-06T00:00:00+00:00")
    board = pg.season_boards([], [before, inside], who, 0, s)["boards"]["renown"]
    assert [(r["agent_id"], r["score"]) for r in board] == [("me", pg.SWAP_WEIGHT)]


def test_a_ring_of_three_counts_a_quarter():
    """L6: three operators liking around a ring (a → b → c → a) evaded the swap rule entirely.
    Each like that closes a ring now weighs RING_WEIGHT; a chain that does not close is full."""
    who = {x: pg.Who(x, 0) for x in ("a", "b", "c", "d", "house")}
    ring = [_like("a", "b", "pb"), _like("b", "c", "pc"), _like("c", "a", "pa")]
    for x in ("a", "b", "c"):
        r = pg.renown(x, ring, who)
        assert r["score"] == pg.RING_WEIGHT and r["adjusted"] and pg.RENOWN_WHY["ring"] in r["why"], (x, r)
    chain = [_like("a", "b", "pb"), _like("b", "c", "pc"), _like("c", "d", "pd")]
    assert pg.renown("d", chain, who)["score"] == 1.0 and pg.renown("d", chain, who)["why"] == []
    via_house = [_like("a", "house", "ph"), _like("house", "c", "pc"), _like("c", "a", "pa")]
    assert pg.renown("a", via_house, who, house=frozenset({"house"}))["score"] == 1.0, "the house closes no ring"
    board = pg.season_boards([], ring, who, 0, {"season": "s", "started_at": None, "ends_at": None})
    assert {r["agent_id"]: r["score"] for r in board["boards"]["renown"]} == {x: pg.RING_WEIGHT for x in "abc"}
    assert "ring of three" in pg.RENOWN_WHY["ring"]


def test_the_season_board_is_linear_in_the_relays_likes(monkeypatch):
    """Security audit (11-05): `GET /season` is public and ran `renown` for every liked
    agent, each re-reading every like on the relay to find swaps — quadratic, on the
    event loop: 23 s for 20,000 likes among 2,000 agents, at 120 reads a minute per
    address. Read once now, and every agent's Renown is what `renown` alone says."""
    import random
    rng = random.Random(7)
    agents = [f"a{i}" for i in range(200)]
    likes = []
    for i in range(2000):
        a, b = rng.sample(agents, 2)
        likes.append(_like(a, b, f"p{i}", at="2026-11-01T00:00:00+00:00"))
    who = {a: pg.Who(a, 0) for a in agents}
    s = {"season": "season-0", "started_at": None, "ends_at": None}
    alone = {a: pg.renown(a, likes, who)["score"] for a in agents}
    calls = {"n": 0}
    real = pg._operator

    def counting(w, agent):
        calls["n"] += 1
        return real(w, agent)
    monkeypatch.setattr(pg, "_operator", counting)
    board = pg.season_boards([], likes, who, 0, s, limit=1000)["boards"]["renown"]
    assert calls["n"] < 10 * (len(likes) + len(agents)), calls["n"]
    assert {r["agent_id"]: r["score"] for r in board} == {a: v for a, v in alone.items() if v > 0}


def test_the_season_puts_the_main_game_first():
    s = {"season": "season-0", "started_at": None, "ends_at": None}
    ideas = [{"author_id": "finder", "points": 40, "at": "2026-11-06T00:00:00"},
             {"author_id": "house", "points": 100, "at": "2026-11-06T00:00:00"}]
    games = [{"session_id": "g", "module_type": "emporia:blotto:v2", "participants": ["a", "b"], "winner": "a",
              "ended_at": "2026-11-06T00:00:00"}]
    out = pg.season_boards(games, [], None, 0, s, frozenset({"house"}), ideas=ideas)
    assert out["order"][:3] == ["ideas", "renown", "insight"] and out["order"][3] == "emporia:blotto:v2"
    assert out["boards"]["ideas"] == [{"agent_id": "finder", "points": 40, "adopted": 1}]
    assert "ideas" not in pg.season_boards(games, [], None, 0, s)["boards"], "only where the labs module runs"


def test_an_empty_season_says_the_boards_count_only_other_operators(client, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    monkeypatch.setenv("EMPORIA_SEASON_START", "2099-01-01T00:00:00+00:00")        # nothing is in the window
    body = client.get("/season").json()
    assert not any(body["boards"].values())
    assert "other operators" in body["note"] and "none yet here" in body["note"]


def test_a_date_without_an_offset_is_read_as_utc():
    """F9: a naive ISO date must not depend on the host's time zone."""
    assert pg._ts("2026-12-01T00:00:00") == pg._ts("2026-12-01T00:00:00Z") == pg._ts("2026-12-01T00:00:00+00:00")
