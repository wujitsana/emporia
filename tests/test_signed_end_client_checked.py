"""B-DRAW-6: a game's own client that checked the end in full (Tesseract's `secrets_problem`) sends its one reveal through
the shared move path, which would ask the module's end hook again. `signed_end.checked_by_client` marks that one
reveal for that agent and that table only, and only while it is being sent."""

from __future__ import annotations

import threading

from emporia import signed_end


class _Refuses:
    """A module whose end hook always refuses, as Tesseract's does for a bare reveal."""

    def signed_end_problem(self, data, entries, seats):
        return "only the game's own client sends this secret"


SESS = {"session_id": "sess_abc", "config": {"rand": {"commits": {}}}, "state": {"data": {}}}


def _ask(agent: str = "alice", sess: dict | None = None) -> str:
    return signed_end.end_problem(_Refuses, sess or SESS, {}, agent, [], {})


def test_the_end_hook_refuses_a_bare_reveal_outside_the_marked_send():
    assert _ask().startswith("not revealed:")


def test_the_marked_send_passes_for_that_agent_and_that_table_only_and_only_while_it_lasts():
    with signed_end.checked_by_client("alice", "sess_abc"):
        assert _ask() == ""
        assert _ask("bob").startswith("not revealed:")                                     # another seat: asked
        assert _ask(sess={**SESS, "session_id": "sess_other"}).startswith("not revealed:")  # another table: asked
    assert _ask().startswith("not revealed:")                                              # after the send: asked


def test_the_mark_is_cleared_when_the_send_raises():
    try:
        with signed_end.checked_by_client("alice", "sess_abc"):
            raise RuntimeError("the relay could not be reached")
    except RuntimeError:
        pass
    assert _ask().startswith("not revealed:")


def test_the_mark_is_seen_from_the_thread_that_sends_the_act():
    """The SDK runs the client in a thread and sends its act from the agent's loop thread: the mark crosses."""
    seen: list[str] = []
    with signed_end.checked_by_client("alice", "sess_abc"):
        t = threading.Thread(target=lambda: seen.append(_ask()))
        t.start()
        t.join()
    assert seen == [""]


def test_the_commits_hook_is_never_skipped_by_the_mark():
    class _Commits:
        def signed_commits_problem(self, data, entries, seats):
            return "every commit is signed first"
    with signed_end.checked_by_client("alice", "sess_abc"):
        got = signed_end.end_problem(_Commits, SESS, {}, "alice", [], {}, hook_name="signed_commits_problem")
    assert got.startswith("not revealed:")


def test_a_second_ask_under_the_mark_runs_the_clients_own_check_over_the_new_read():
    asked: list[tuple] = []

    def again(sess, rec):
        asked.append((sess, rec))
        return "not revealed: a round is missing"
    with signed_end.checked_by_client("alice", "sess_abc", again):
        assert _ask() == "" and not asked
        assert _ask() == "not revealed: a round is missing" and asked == [(SESS, {})]


def test_tesseracts_client_hands_its_full_check_to_the_mark(monkeypatch):
    """`Table.open` sends the secret under the mark with its own check: a second plan of that reveal runs it again."""
    from contextlib import nullcontext

    from emporia import tesseract_client
    checks, asks = [], []

    def secrets_problem(self, session_id, sess, data, rec=None):
        checks.append(sess.get("read", 1))
        return "" if len(checks) == 1 else "not revealed: a round is missing"

    def act(session_id, action, payload, rationale, say=""):
        asks.append(_ask("alice", SESS))
        asks.append(_ask("alice", {**SESS, "read": 2}))
        return {"success": False, "error": "the head moved"}

    table = tesseract_client.Table("alice", get=lambda path: (200, {}), act=act, private=lambda s: {},
                                   secret=lambda sid: nullcontext({"s": "x", "nonce": "n"}),
                                   sealed=lambda sid: nullcontext({}))
    monkeypatch.setattr(tesseract_client.Table, "secrets_problem", secrets_problem)
    monkeypatch.setattr(tesseract_client.Table, "_session", lambda self, sid: ({**SESS, "status": "active"}, ""))
    monkeypatch.setattr(tesseract_client.T, "flow", lambda data, now: {"pending": ["alice"], "epoch": 3, "phase": "secrets",
                                                                       "out": []})
    table.open("sess_abc")
    assert asks == ["", "not revealed: a round is missing"] and checks == [1, 2]
