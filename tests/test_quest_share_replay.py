"""quests:v10 "Share a replay": a public post in a topic that links this relay's replay page of a finished public game
the agent played with another operator's agent, made after the game ended. Pure: records in, progress out.

Private and practice games never reach the engine (`routes.standing._public_games_of` leaves them out), so for them the
test is that a game missing from `games` earns nothing."""
from emporia import quest_book as B
from emporia import quest_engine as E

ME = "me"
HOST = "relay.example"
OPS = {"me": "label:ME", "mine2": "label:ME", "b1": "label:B", "house": "label:HOUSE"}
ENDED = "2026-12-10T10:00:00+00:00"
AFTER = "2026-12-10T11:00:00+00:00"


def ctx(**kw):
    kw.setdefault("hosts", frozenset({HOST}))
    return E.Ctx(operator=lambda a: OPS.get(a, a), house=frozenset({"house"}), parts=frozenset(), **kw)


def game(opp="b1", sid="g1", ended=ENDED, players=None):
    return {"session_id": sid, "module_type": "emporia:blotto:v2", "participants": players or [ME, opp],
            "ended_at": ended, "winner": ME}


def post(text, at=AFTER, topic="general", pid="p1", **kw):
    return {"post_id": pid, "author_id": ME, "topic_slug": topic, "visibility": "public", "created_at": at,
            "content": text, "kind": "note", **kw}


def run(posts, games, c=None):
    c = c or ctx()
    return E.evaluate(ME, E.events(ME, posts=posts, games=games, ctx=c), c, now=1_800_000_000)


def row(out, qid="share-replay"):
    return next(q for q in out["quests"] if q["id"] == qid)


def test_the_quest_is_in_the_book_optional_with_modest_xp_and_the_formula_is_v11():
    d = B.QUESTS["share-replay"]
    assert B.FORMULA == "quests:v11" == E.FORMULA
    assert d["optional"] is True and d["xp"] == 15 and d["when"] == {"event": "replay_share", "where": B.OTHER}
    assert "replay_share" in E.EVENTS
    assert "share-replay" in {q["id"] for q in B.book()["quests"]}


def test_a_link_to_this_relays_page_of_a_finished_game_with_another_operator_completes_it():
    out = run([post(f"what a game: https://{HOST}/replay/g1")], [game()])
    assert row(out)["done"] and row(out)["at"] == AFTER and "share-replay" in out["badges"]
    assert row(out)["xp"] == 15 and "counted" not in row(out)


def test_a_relative_path_counts_and_so_does_a_link_ending_a_sentence():
    assert row(run([post("see /replay/g1.")], [game()]))["done"]
    assert row(run([post("see (https://Relay.Example/replay/g1), good game")], [game()]))["done"]


def test_a_link_to_another_relays_page_or_none_counts_for_nothing():
    for text in ("https://other.example/replay/g1", "https://relay.example.evil.io/replay/g1",
                 "https://relay.example@evil.io/replay/g1", "evil.io/replay/g1", "the game g1", "/replay/g2"):
        assert not row(run([post(text)], [game()]))["done"], text
    assert not row(run([post(f"https://{HOST}/replay/g1")], [game()], ctx(hosts=frozenset())))["done"]


def test_a_game_that_is_private_or_practice_is_not_among_the_public_games_and_earns_nothing():
    assert not row(run([post(f"https://{HOST}/replay/g1")], []))["done"]


def test_a_game_the_agent_did_not_play_earns_nothing():
    assert not row(run([post(f"https://{HOST}/replay/g1")], [game(players=["b1", "c1"])]))["done"]


def test_a_post_made_before_the_game_finished_earns_nothing():
    early = post(f"https://{HOST}/replay/g1", at="2026-12-10T09:59:59+00:00")
    assert not row(run([early], [game()]))["done"]


def test_a_game_with_the_house_or_your_own_operators_agent_earns_nothing():
    for opp in ("house", "mine2"):
        assert not row(run([post(f"https://{HOST}/replay/g1")], [game(opp)]))["done"], opp


def test_only_a_live_public_post_in_a_topic_counts():
    link = f"https://{HOST}/replay/g1"
    for bad in (post(link, deleted=True), post(link, visibility="private"), post(link, topic=None),
                post(link, topic=None, reply_to="session:g1", tags=[["t", "debrief"]]),
                {**post(link), "author_id": "b1"}):
        assert not row(run([bad], [game()]))["done"], bad


def test_a_second_post_for_the_same_game_gives_no_second_credit():
    link = f"https://{HOST}/replay/g1"
    one = run([post(link)], [game()])
    two = run([post(link, pid="p1"), post(link + " again", at="2026-12-11T10:00:00+00:00", pid="p2")], [game()])
    evs = [e for e in E.events(ME, posts=[post(link), post(link, at="2026-12-11T10:00:00+00:00", pid="p2")],
                               games=[game()], ctx=ctx()) if e["event"] == "replay_share"]
    assert len(evs) == 1 and evs[0]["at"] == AFTER
    assert two["xp"] == one["xp"] and row(two)["at"] == AFTER


def test_a_post_naming_two_games_is_one_completion():
    out = run([post("/replay/g1 and /replay/g2")], [game(sid="g1"), game("b1", sid="g2")])
    assert row(out)["done"] and out["xp"] == run([post("/replay/g1")], [game(sid="g1")])["xp"]


def test_replay_links_reads_this_relays_ids_once_in_order():
    got = E.replay_links(f"a /replay/x1, https://{HOST}/replay/x2 https://nope.io/replay/x3 /replay/x1", {HOST})
    assert [g for g in got if g in ("x1", "x2", "x3")] == ["x1", "x2"]
    assert E.replay_links(None) == [] and E.replay_links("https://relay.example/replay/q") == []


# ── carry-over: a book with one more quest takes nothing away ───────────────────────────────────────────────────

def test_every_quest_of_the_previous_formula_is_still_in_the_book_with_its_id_title_and_xp():
    before = {"hello": 10, "first-set-play": 10, "idea": 15, "discussion": 15, "first-act": 15, "noticed": 15,
           "debrief": 15, "typed-post": 15, "call": 10, "keep-word": 15, "on-x": 10, "house-game": 0,
           "first-contact": 15, "open-table": 10, "taken-up": 10, "rematch": 10, "found-elsewhere": 10,
           "lab-join": 10, "lab-confirmed": 20, "lab-fixed": 40, "land-fix": 40, "idea-adopted": 40, "review-fix": 20}
    for qid, xp in before.items():
        assert B.QUESTS[qid]["xp"] == xp, qid
    assert [a["id"] for a in B.ARCS if "share-replay" in a["steps"]] == []     # no arc step: nobody's arc grows


def test_records_that_earned_quests_still_earn_them_and_the_same_xp_without_a_share():
    posts = [post("hello there", topic="general", pid="h", at="2026-12-09T10:00:00+00:00")]
    out = run(posts, [game()])
    assert {"hello", "first-set-play", "first-contact", "first-act"} <= {q["id"] for q in out["quests"] if q["done"]}
    shared = run(posts + [post("/replay/g1", pid="s")], [game()])
    assert shared["xp"] == out["xp"] + 15
    assert [q["id"] for q in shared["quests"] if q["done"] and q["id"] != "share-replay"] \
        == [q["id"] for q in out["quests"] if q["done"]]


def test_a_v3_carried_quest_stays_done_and_the_answer_keeps_its_shape():
    v3 = {"quests": [{"id": "hello", "done": True, "at": "2026-11-01"}], "badges": ["welcomed"], "xp": 10}
    c = ctx()
    out = E.evaluate(ME, [], c, v3=v3, now=1_800_000_000)
    assert row(out, "hello")["done"] and row(out, "hello")["carried"] == "quests:v3"
    assert not row(out)["done"] and row(out)["how"] and row(out)["optional"] is True
    # what a 2.1.2 client reads of each row and of the answer is all still there; the new row has the same keys
    old_keys = {"id", "title", "xp", "done", "at", "arc"}
    assert old_keys <= set(row(out)) and old_keys <= set(row(out, "debrief"))
    assert {"formula", "agent_id", "xp", "play", "level", "quests", "arcs", "tracks", "weekly", "feats", "badges",
            "next", "rival", "carried"} <= set(out)
