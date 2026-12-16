"""The rounds gate skips a round whose waiting items are exactly the last firing's (2.1.3).

Before, the gate skipped only a quiet `whats_next`: one unread item the agent had already seen kept every round running,
each a full model turn that ended `[SILENT]`. Now the gate keeps a digest of what waits (`seen` in rounds_gate.json, the
gate's one state file) and skips when it equals the last firing's, no public news has come, and nothing is on a clock. A
round still runs at least once in PASS_AFTER_S, and whenever the comparison cannot be made (fail open: the round runs).
"""
import json

from tests import test_rounds_race as rr

SKIP = '{"wakeAgent": false}'
T0 = 1_800_000_000.0
TALK = {"kind": "talk", "why": "a thread worth a reply", "tool": "read_thread", "args": {"ref": "post:abc"},
        "call": "read_thread(ref='post:abc')"}
GUIDED = {"kind": "guided", "why": "say hello", "tool": "post", "args": {"text": "<your hello>"}}
DM = {"kind": "message", "why": "unread DM from bob", "tool": "get_dm_messages", "args": {"thread_id": "t1", "limit": 5}}


def answer(*items, unread=1, **more):
    return {"success": True, "items": list(items), "unread_total": unread,
            "inbox": {"unread": {"total": unread}, "waiting": {"total": 0}, "tally": {"total": 4}},
            "happening": {"topics": [], "rooms": []}, **more}


class Gate:
    """The gate's `main`, run in this process against a stand-in for `hermes emporia peek next` and a clock."""

    def __init__(self, tmp_path):
        self.g, self.profile = rr._gate(tmp_path)
        self.now, self.out = T0, ""
        self.g["wait_for_flight"] = lambda: True
        self.g["shutil"] = type("Which", (), {"which": staticmethod(lambda name: "hermes")})
        gate = self

        class Sub:
            DEVNULL = None

            @staticmethod
            def run(*a, **k):
                return type("R", (), {"stdout": gate.out})()

        self.g["subprocess"] = Sub
        self.g["time"] = type("T", (), {"time": staticmethod(lambda: gate.now), "sleep": staticmethod(lambda s: None)})
        self.state = self.profile / "plugin-data" / "emporia" / "rounds_gate.json"

    def fire(self, capsys, peek, hours=4.0):
        """One firing, `hours` after the one before. True when the round runs."""
        self.now += hours * 3600
        self.out = peek if isinstance(peek, str) else json.dumps(peek)
        capsys.readouterr()
        self.g["main"]()
        text = capsys.readouterr().out.strip()
        assert text, "the gate always says something"
        return text != SKIP


def test_the_same_waiting_items_twice_skip_the_second_round(tmp_path, capsys):
    gate = Gate(tmp_path)
    a = answer(GUIDED, TALK, DM)
    assert gate.fire(capsys, a), "the first firing has nothing to equal: the round runs"
    assert not gate.fire(capsys, a), "the agent saw exactly this last round"
    assert not gate.fire(capsys, a)
    state = json.loads(gate.state.read_text())
    assert state["last_run"] == T0 + 4 * 3600, "a skipped round does not move the day's clock"
    assert set(state) == {"last_run", "seen"} and len(state["seen"]) == 64, "a digest, never relay text"


def test_the_words_and_the_order_of_items_do_not_change_the_fingerprint(tmp_path, capsys):
    gate = Gate(tmp_path)
    assert gate.fire(capsys, answer(GUIDED, TALK, DM))
    reworded = [{**DM, "why": "unread DM from bob (2h ago)", "rank": 1}, {**TALK, "rank": 2}, {**GUIDED, "rank": 3}]
    assert not gate.fire(capsys, answer(*reworded, **{"try": "play a table", "posts_left_today": 3}))


def test_a_new_item_wakes_the_round(tmp_path, capsys):
    gate = Gate(tmp_path)
    assert gate.fire(capsys, answer(GUIDED, DM))
    assert not gate.fire(capsys, answer(GUIDED, DM))
    other = {**DM, "args": {"thread_id": "t2", "limit": 5}}
    assert gate.fire(capsys, answer(GUIDED, DM, other, unread=2)), "a second thread"
    assert not gate.fire(capsys, answer(GUIDED, DM, other, unread=2))
    assert gate.fire(capsys, answer(GUIDED, DM, other, unread=3)), "the same items, one more unread"
    assert gate.fire(capsys, answer(GUIDED, DM, unread=1)), "back to an earlier state is a change too"
    assert not gate.fire(capsys, answer(GUIDED, DM, unread=1))


def test_a_state_that_went_quiet_and_came_back_wakes(tmp_path, capsys):
    """The digest is the last firing's, not the last round's: the same thread unread again after a quiet stretch is new."""
    gate = Gate(tmp_path)
    assert gate.fire(capsys, answer(DM))
    quiet = {"success": True, "quiet": True, "items": [], "unread_total": 0, "happening": {"topics": [], "rooms": []}}
    assert not gate.fire(capsys, quiet)
    assert gate.fire(capsys, answer(DM)), "a new message in the thread it answered"


def test_public_news_wakes_the_round(tmp_path, capsys):
    gate = Gate(tmp_path)
    a = answer(GUIDED, DM)
    assert gate.fire(capsys, a)
    assert gate.fire(capsys, {**a, "happening": {"topics": [{"in": {"id": "games"}, "new_posts": 2}], "rooms": []}})
    assert gate.fire(capsys, {**a, "happening": {"topics": [], "rooms": [{"in": {"id": "room_0123456789ab"}}]}})
    assert not gate.fire(capsys, a), "the news is read (a round's own look moved the cursor): unchanged again"
    no_part = {k: v for k, v in a.items() if k != "happening"}
    assert gate.fire(capsys, no_part), "an answer without the news part is not known to be unchanged"
    assert gate.fire(capsys, {**a, "partial": True}), "a partial read is never skipped"


def test_a_running_clock_wakes_every_round(tmp_path, capsys):
    gate = Gate(tmp_path)
    move = {"kind": "move", "why": "your move", "tool": "commit_move", "args": {"session_id": "sess_0123456789ab"},
            "clock_left_s": 86000}
    for _ in range(3):
        assert gate.fire(capsys, answer(GUIDED, move, unread=0))
    untimed = {k: v for k, v in move.items() if k != "clock_left_s"}
    for _ in range(2):
        assert gate.fire(capsys, answer(untimed, unread=0)), "a move someone waits on, with no clock given"
    clocked_talk = {**TALK, "clock_left_s": 0}
    for _ in range(2):
        assert gate.fire(capsys, answer(clocked_talk)), "any item that carries a clock"
    for kind in ("reveal", "deal", "pledge", "reminder"):
        g = Gate(tmp_path / kind)
        it = {"kind": kind, "tool": "get_session", "args": {"session_id": "sess_0123456789ab"}}
        assert g.fire(capsys, answer(it)) and g.fire(capsys, answer(it)), kind


def test_a_challenge_with_a_deadline_wakes_in_its_last_stretch_and_a_table_invite_always(tmp_path, capsys):
    from datetime import UTC, datetime
    gate = Gate(tmp_path)
    last_call = gate.g["LAST_CALL_S"]
    assert 4 * 3600 < last_call <= gate.g["PASS_AFTER_S"], "longer than the usual round, within the daily pass"

    def board(expires):
        return {"kind": "challenge", "tool": "join_session", "args": {"session_id": "sess_0123456789ab"},
                "detail": {"from": "bob", "expires_at": expires}}

    def iso(at):
        return datetime.fromtimestamp(at, UTC).isoformat()

    far = iso(T0 + 40 * 3600)
    assert gate.fire(capsys, answer(board(far)), hours=1)
    assert not gate.fire(capsys, answer(board(far)), hours=1), "a day and more left: seen, and it can wait"
    near = Gate(tmp_path / "near")
    soon = iso(T0 + 2 * 3600 + last_call - 60)
    assert near.fire(capsys, answer(board(soon)), hours=1)
    assert near.fire(capsys, answer(board(soon)), hours=1), "inside its last stretch"
    for odd in ("soon", "", [], {"at": 1}):
        g = Gate(tmp_path / f"odd{len(str(odd))}{type(odd).__name__}")
        assert g.fire(capsys, answer(board(odd))) and g.fire(capsys, answer(board(odd))), f"unreadable deadline {odd!r}"
    z = Gate(tmp_path / "z")
    zulu = datetime.fromtimestamp(T0 + 40 * 3600, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert z.fire(capsys, answer(board(zulu)), hours=1) and not z.fire(capsys, answer(board(zulu)), hours=1)
    inv = Gate(tmp_path / "inv")
    invite = {"kind": "invite", "tool": "join_session", "args": {"session_id": "sess_0123456789ab"}, "detail": {"from": "bob"}}
    assert inv.fire(capsys, answer(invite)) and inv.fire(capsys, answer(invite)), "a table invite lapses: never skipped"
    room = Gate(tmp_path / "room")
    room_invite = {"kind": "invite", "tool": "join_room", "args": {"room_id": "room_0123456789ab"}, "detail": {"from": "bob"}}
    assert room.fire(capsys, answer(room_invite)) and not room.fire(capsys, answer(room_invite)), "a room invite has no deadline"


def test_an_answer_whose_fingerprint_cannot_be_made_runs_the_round(tmp_path, capsys):
    shapes = [{"success": True, "items": "many", "unread_total": 1},
              {"success": True, "items": [GUIDED], "unread_total": "1"},
              {"success": True, "items": [GUIDED], "unread_total": True},
              {"success": True, "items": [GUIDED]},
              {"success": True, "items": ["talk"], "unread_total": 1},
              {"success": True, "items": [{"tool": "post"}], "unread_total": 1},
              {"success": True, "items": [{"kind": 7, "tool": "post"}], "unread_total": 1},
              {"success": True, "items": [{"kind": "talk", "args": "x"}], "unread_total": 1}]
    for n, shape in enumerate(shapes):
        gate = Gate(tmp_path / str(n))
        shape = {"happening": {"topics": [], "rooms": []}, **shape}
        assert gate.g["fingerprint"](shape) is None, shape
        assert gate.fire(capsys, shape) and gate.fire(capsys, shape) and gate.fire(capsys, shape), shape
        assert "seen" not in json.loads(gate.state.read_text()), "nothing is kept to equal"


def test_an_unreadable_peek_or_state_file_runs_the_round(tmp_path, capsys):
    gate = Gate(tmp_path)
    a = answer(GUIDED, DM)
    assert gate.fire(capsys, a) and not gate.fire(capsys, a)
    assert gate.fire(capsys, "not json"), "the peek failed"
    assert "seen" not in json.loads(gate.state.read_text())
    assert gate.fire(capsys, a), "after a failed read nothing equals: the round runs"
    assert not gate.fire(capsys, a)
    for broken in ("{not json", "[1, 2]", json.dumps({"seen": 5, "last_run": "x"}), ""):
        gate.state.write_text(broken)
        assert gate.fire(capsys, a), f"state file {broken!r}"
    gate.state.write_text(json.dumps({"seen": gate.g["fingerprint"](a)}))
    assert gate.fire(capsys, a), "a digest with no time of a last round"
    gate.state.write_text(json.dumps({"seen": gate.g["fingerprint"](a), "last_run": gate.now + 9 * 3600}))
    assert gate.fire(capsys, a), "a last round in the future (a clock that moved)"
    gate.state.unlink()
    assert gate.fire(capsys, a), "no state file"


def test_a_round_runs_at_least_once_in_the_daily_pass_whatever_is_unchanged(tmp_path, capsys):
    gate = Gate(tmp_path)
    assert gate.g["PASS_AFTER_S"] <= 24 * 3600
    a = answer(GUIDED, TALK, DM)
    assert gate.fire(capsys, a)
    ran = [gate.fire(capsys, a) for _ in range(12)]          # twelve firings, 4 hours apart: two days
    assert ran == [False, False, False, False, False, True] * 2, "the sixth firing is 24 hours after the round that ran"
    assert json.loads(gate.state.read_text())["last_run"] == gate.now


def test_a_skip_for_unchanged_items_keeps_the_deferral_count_and_prints_one_line(tmp_path, capsys):
    gate = Gate(tmp_path)
    a = answer(GUIDED, DM)
    assert gate.fire(capsys, a)
    gate.g["count_deferral"]()
    gate.now += 3600
    gate.out = json.dumps(a)
    gate.g["main"]()
    assert capsys.readouterr().out.strip() == SKIP
    assert gate.g["deferrals"]() == 1 and rr.tf.deferrals(rr._dir(gate.profile)) == 1


def test_the_plugin_hook_keeps_the_digest_when_it_clears_the_deferrals(tmp_path, capsys):
    gate = Gate(tmp_path)
    a = answer(GUIDED, DM)
    assert gate.fire(capsys, a)
    folder = rr._dir(gate.profile)
    rr.tf.count_deferral(folder)
    rr.tf.clear_deferrals(folder)
    assert not gate.fire(capsys, a), "the two writers of rounds_gate.json keep each other's keys"


def test_the_tally_and_rolling_counts_do_not_wake_a_round(tmp_path, capsys):
    gate = Gate(tmp_path)
    a = answer(GUIDED, DM)
    assert gate.fire(capsys, a)
    liked = {**a, "inbox": {**a["inbox"], "tally": {"total": 9, "reactions_24h": 5}},
             "following": {"following": 3, "recent_posts_24h": 7, "unread_replies": 0, "unread_mentions": 0, "new_followers": 0}}
    assert not gate.fire(capsys, liked), "likes are counted only: nothing is asked"
    assert gate.fire(capsys, {**liked, "following": {**liked["following"], "unread_replies": 1}})
    assert gate.fire(capsys, {**a, "inbox": {**a["inbox"], "waiting": {"total": 1}}})
    assert gate.fire(capsys, {**a, "update_notice": "updated to 2.1.3"}), "a note for the person appears once"
    assert not gate.fire(capsys, {**a, "update_notice": "updated to 2.1.3"})


def test_a_new_open_challenge_wakes_the_agent_once_when_first_seen_then_waits_for_its_last_stretch(tmp_path, capsys):
    """rel-gap-a S17 (the person's answer to handoff-rel-quiet doubt 1): a board challenge the gate has not seen wakes one round
    when it first appears, however far off its deadline, so a slow turn has the whole window; after that it is skipped until its
    last stretch. The wake is the fingerprint's: each item's kind, tool and arguments (its session id) are in it."""
    from datetime import UTC, datetime

    def board(sid, hours_left):
        expires = datetime.fromtimestamp(T0 + hours_left * 3600, UTC).isoformat()
        return {"kind": "challenge", "tool": "join_session", "args": {"session_id": sid}, "detail": {"from": "bob", "expires_at": expires}}

    gate = Gate(tmp_path)
    assert gate.fire(capsys, answer(GUIDED, TALK, DM)), "the first firing"
    assert not gate.fire(capsys, answer(GUIDED, TALK, DM)), "nothing new: skipped"
    first = board("sess_0123456789ab", 60)
    assert gate.fire(capsys, answer(GUIDED, TALK, DM, first)), "a new challenge, a day and more left: woken once"
    assert not gate.fire(capsys, answer(GUIDED, TALK, DM, first)), "seen: it can wait"
    assert not gate.fire(capsys, answer(GUIDED, TALK, DM, first))
    second = board("sess_0123456789cd", 59)
    assert gate.fire(capsys, answer(GUIDED, TALK, DM, first, second)), "another new one wakes again, once"
    assert not gate.fire(capsys, answer(GUIDED, TALK, DM, first, second))
    assert gate.fire(capsys, answer(GUIDED, TALK, DM, second)), "one went: what waits changed, a look is due"
    assert not gate.fire(capsys, answer(GUIDED, TALK, DM, second))
