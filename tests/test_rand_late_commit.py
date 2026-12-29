"""A commitment added late (`emporia:rand:v1`): a relay that holds one player's commitment back until the round that
decides the draw is public, then adds it, would let that player choose its secret knowing the draw.

With its commitment each player signs the commitments already in (`rand_seen`), so the set is closed behind every
join. The relay refuses a signed set that is not its table's (409: a wrong one, kept, would stop the game for every
other player) and vouches for nothing: the players' clients and `verify` check what they are shown. What a client does:

* a table whose listed seats already disagree: not joined, nothing sent;
* a commitment put in or changed ahead of a seated player, or a signed set the relay kept and then left out: void
  while the relay still takes one (no loser), STOP after;
* a table it saw still open when the round was published, which then filled: STOP (advice on a machine whose clock
  runs ahead of drand's);
* a set it first saw after the round without having looked in between: `unverified_draw` (advice), for the seats
  after its own only;
* a player who signs no set, or a relay that drops the field: as before, nothing refused that was played before.

The client half drives `rand_client` over a table kept here as the relay keeps one (no network); the relay half
drives the real routes and `verify_game`. 2.1.1's own code reading such a game is in tests/test_n1_matrix.py.

Both halves play under the real round rules on the test beacon (`tests/beacon_chain.py`): a round a client reads is
the chain's true signature, a commitment names a round a relay takes (`rand.CLIENT_LEAD_ROUNDS` ahead), and a game is
played once the chain's clock has reached its round."""
import copy
import time
import uuid

import conftest
import pytest
from conftest import _stable_of, make_test_commit, make_test_seen, signed_session_body
from fastapi.testclient import TestClient

from emporia import beacon, identity, rand, rand_client, signing, wire
from tests import beacon_chain as BC
from emporia import relay_server as rs
from emporia.routes.sessions import rand_commits
from emporia.module_sdk import get_interaction_module
from emporia.modules import liars_dice as LD
from emporia.relay_server import app
from emporia.verify import verify_game
from emporia import relay_state
from tests import test_games_pack as GP
from tests.emporia_helpers import _register_keyed
from tests.test_leaving import _signed
from tests.helpers.http import agent_header as _hdr

DICE = "emporia:liars-dice:v1"
SID = "sess_late"
T0 = 1_900_000_000.0
STORED_BEFORE = {"seat", "stable_id", "hash", "beacon_round", "at", "signature"}      # what a relay kept until now
#: The advice as it was worded before a client signed anything: what a table that cannot be checked still gets.
ADVICE = ("this machine first saw every commitment only after the round was published, so it cannot show that "
          "the draw was fixed before the last commitment was in")

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


def _read(rnd, base=None):
    """What a client reads for a round: the installed test beacon's true signature of it."""
    return BC.active().sig(rnd)


class Table:
    """A table as a relay keeps and serves it, and each player's secret record as its tools keep it."""

    def __init__(self, seats: int, keeps_seen: bool = True, ahead: float | None = 0.0):
        self.seats, self.keeps_seen = seats, keeps_seen
        self.ahead = ahead              # what the clock check answers: s ahead of drand's rounds, None = unreachable
        self.commits: dict = {}
        self.recs: dict = {}

    def sess(self, commits=None) -> dict:
        commits = self.commits if commits is None else commits
        players = sorted(commits, key=lambda p: commits[p]["seat"])
        config = {"players": self.seats, "dice": 2, "rand": {"scope": SID, "commits": commits}}
        if len(commits) >= self.seats:
            data = LD.LiarsDiceModule().initial_state(players, config).data
        else:       # still filling: the state is the creator's opening one, the commitments are in the config
            data = {"rand": {"scope": SID, "commits": {p: commits[p] for p in players[:1]}}}
        return {"session_id": SID, "module_type": DICE, "participants": players, "config": config,
                "status": "active" if len(commits) >= self.seats else "waiting", "state": {"data": data}}

    def join(self, name: str, at: float, signs: bool = True, shown=None) -> None:
        """`name` takes the next seat at time `at`, as the tools do it. `signs=False`: a client that signs no set.
        `shown`: the commitments the relay showed it instead of the real ones."""
        seat = len(self.commits)
        before = self.sess(shown) if self.commits else None
        commit, rec = rand_client.make_commit(lambda *a: "sig", SID, name, seat, now=at)
        field = rand_client.bind_seen(lambda *a: "seen-sig", SID, seat, rec, before, now=at) if signs else None
        if seat + 1 >= self.seats:
            rec["seen_all_at"] = at                      # the last to join has seen every commitment
        stored = {"seat": seat, "stable_id": name, **commit}
        if field and self.keeps_seen:
            stored |= {"seen": field["seen"], "seen_signature": field["signature"]}
        self.commits = {**self.commits, name: stored}
        self.recs[name] = rec
        rand_client.note_kept(rec, self.sess(), name)       # the relay's answer to the join, as the tools read it

    def view(self, name: str, at: float, commits=None) -> dict:
        return rand_client.private_view(self.sess(commits), name, self.recs[name], now=at,
                                        fetch=_read,
                                        clock_ahead=lambda: self.ahead)

    @property
    def ready(self) -> float:
        return rand.round_time(max(c["beacon_round"] for c in self.commits.values()))


FLAGS = {"error", "unsafe_draw", "unverified_draw", "void"}


# ── the client ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_an_honest_table_of_three_plays_with_no_flag():
    t = Table(3)
    t.join("a", T0)
    assert "waiting" in t.view("a", T0 + 1)
    t.join("b", T0 + 5)
    assert "waiting" in t.view("a", T0 + 6) and "waiting" in t.view("b", T0 + 6)
    t.join("c", T0 + 10)
    # each signed exactly the seats before its own, and the relay kept it with the commitment
    assert t.recs["a"]["bound"] == {} and set(t.recs["b"]["bound"]) == {"a"} and set(t.recs["c"]["bound"]) == {"a", "b"}
    assert all(c["seen"] == rand.seen_hash(t.commits.values(), c["seat"]) for c in t.commits.values())
    assert len({c["seen"] for c in t.commits.values()}) == 3
    for p in "abc":
        assert t.view(p, T0 + 20)["wait_s"] > 0
        view = t.view(p, t.ready + 1)
        assert len(view["dice"]) == 2 and not FLAGS & set(view), view


def test_a_table_seen_open_when_the_round_was_published_and_filled_after_is_refused():
    """The attack itself: two honest players wait, the round they named is published, and only then does the relay
    show a third commitment (signed with an earlier time, naming an earlier round, so the game's round is theirs)."""
    t = Table(3)
    t.join("a", T0)
    t.join("b", T0 + 5)
    ready = t.ready
    assert "waiting" in t.view("a", ready + 2) and "waiting" in t.view("b", ready + 2)
    t.join("x", T0 + 2)
    assert t.ready == ready, "the held-back commitment names a round that is already public"
    for p in "ab":
        view = t.view(p, ready + 5)
        assert "STOP" in view["error"] and "still waiting" in view["unsafe_draw"] and "dice" not in view, view
    # seen open inside the last seconds before the round counts the same (no relay takes a commitment that late)
    t2 = Table(3)
    t2.join("a", T0)
    t2.join("b", T0 + 5)
    assert "waiting" in t2.view("a", t2.ready - 4)
    t2.join("x", T0 + 2)
    assert "STOP" in t2.view("a", t2.ready + 5)["error"]


def test_a_set_first_seen_after_the_round_without_a_look_in_between_is_advice_for_the_later_seats_only():
    """What stays open: a player that did not look between the last join and the round cannot tell a slow read from
    a commitment held back. It is told (advice), names the seats that can be in doubt, and the last to join has none."""
    t = Table(3)
    t.join("a", T0)
    t.join("b", T0 + 5)
    assert "waiting" in t.view("a", T0 + 20) and "waiting" in t.view("b", T0 + 20)      # an early look only
    ready = t.ready
    t.join("x", T0 + 2)
    t.recs["x"]["seen_all_at"] = ready + 3           # when it really came in
    for p, later in (("a", "b, x"), ("b", "x")):
        view = t.view(p, ready + 5)
        assert "error" not in view and len(view["dice"]) == 2, view
        assert view["unverified_draw"].startswith(ADVICE) and f"{later} joined after it" in view["unverified_draw"]
        assert t.recs[p]["unverified_draw"] == view["unverified_draw"]
    last = t.view("x", ready + 5)
    assert not FLAGS & set(last) and len(last["dice"]) == 2, "nobody sits after the last to join"


def test_a_commitment_changed_ahead_of_a_seated_player_stops_it_even_before_its_first_full_view():
    """Before, a client pinned the others' commitments only at its first full view: a swap between its join and that
    view went unseen. What it signed at its join is checked now."""
    t = Table(2)
    t.join("a", T0)
    t.join("b", T0 + 5)
    swapped = {**t.commits, "a": {**t.commits["a"], "hash": "ab" * 32}}
    view = t.view("b", t.ready + 1, swapped)
    assert "STOP" in view["error"] and "a, seated before you" in view["unsafe_draw"], view
    assert "wait_s" in t.view("a", T0 + 20), "the table as it really is plays on"


def test_a_closed_set_that_does_not_hold_is_voided_before_the_round_and_stopped_after():
    """Found while the relay still takes a void, the way out is the void: the game ends with no loser, whoever
    signed or changed what. Only once the round is published (or about to be) is it a STOP."""
    t = Table(2)
    t.join("a", T0)
    t.join("b", T0 + 5)
    swapped = {**t.commits, "a": {**t.commits["a"], "hash": "ab" * 32}}
    early = t.view("b", T0 + 20, swapped)
    assert early["void"] == "late_commit" and "error" not in early and "unsafe_draw" not in early, early
    assert "'void', {'reason': 'late_commit'}" in early["do"] and "a, seated before you" in early["do"]
    assert "no loser" in early["do"] and early["round"] == t.commits["b"]["beacon_round"]
    last = t.view("b", t.ready - rand.VOID_CUTOFF_S - 1, swapped)
    assert last["void"] == "late_commit", "the relay takes a void until one period before the round"
    for at in (t.ready - rand.VOID_CUTOFF_S, t.ready - 1, t.ready + 1):
        view = t.view("b", at, swapped)
        assert "STOP" in view["error"] and "void" not in view and "dice" not in view, (at, view)
    # the same for another player's signed set that is not the table's
    t3 = Table(3)
    t3.join("a", T0)
    t3.join("b", T0 + 5)
    t3.join("c", T0 + 10, shown={"a": t3.commits["a"]})
    for p in "ab":
        early = t3.view(p, T0 + 20)
        assert early["void"] == "late_commit" and "c signed a different set" in early["why"], early
        assert "STOP" in t3.view(p, t3.ready + 1)["error"]


def test_a_table_whose_listed_seats_already_disagree_is_not_joined():
    """Before it commits anything a client reads the seats listed: a signed set that is not the commitments listed
    before it would stop the game for everyone, so the table is not joined."""
    t = Table(3)
    t.join("a", T0)
    assert rand_client.table_problem(t.sess()) == "" and rand_client.table_problem(None) == ""
    t.join("b", T0 + 5)
    assert rand_client.table_problem(t.sess()) == ""
    forged = {**t.commits, "b": {**t.commits["b"], "seen": "5a" * 32}}
    why = rand_client.table_problem(t.sess(forged))
    assert why.startswith("b signed a different set of earlier commitments than this table shows"), why
    # a seat that signed no set is no reason, and neither is a relay that keeps none
    old = Table(3)
    old.join("a", T0)
    old.join("old", T0 + 5, signs=False)
    assert rand_client.table_problem(old.sess()) == ""
    assert rand_client.table_problem({"config": {"rand": {"commits": {"a": {"hash": "h"}}}}}) == "", "left to the join"


def test_a_relay_that_kept_the_signed_set_at_the_join_and_drops_it_later_is_refused():
    """The checks run on the set the relay shows under this player's name. One that showed it at the join and leaves
    it out afterwards would turn them off without a sign: the join's answer is remembered, and its absence refused."""
    t = Table(2)
    t.join("a", T0)
    t.join("b", T0 + 5)
    assert t.recs["a"]["kept"] is True and t.recs["b"]["kept"] is True
    dropped = {p: {k: v for k, v in c.items() if k in STORED_BEFORE} for p, c in t.commits.items()}
    for p in "ab":
        assert "is missing from the game now" in rand_client.bound_problem(t.recs[p], dropped, p)
        early = t.view(p, T0 + 20, dropped)
        assert early["void"] == "late_commit" and "missing from the game now" in early["why"], early
        late = t.view(p, t.ready + 1, dropped)
        assert "STOP" in late["error"] and "missing from the game now" in late["unsafe_draw"] and "dice" not in late
    # only this player's own set dropped (for this viewer): the same
    mine = {**t.commits, "b": dropped["b"]}
    assert "STOP" in t.view("b", t.ready + 1, mine)["error"]
    # a relay that never showed it is played as before: nothing was remembered, nothing is refused
    never = Table(2, keeps_seen=False)
    never.join("a", T0)
    never.join("b", T0 + 5)
    assert "kept" not in never.recs["a"] and "kept" not in never.recs["b"]
    assert all(len(never.view(p, never.ready + 1)["dice"]) == 2 for p in "ab")
    # a new commitment for the same game starts again: what an earlier attempt remembered is not carried over
    rec = dict(t.recs["b"])
    rand_client.bind_seen(lambda *a: "seen-sig", SID, 1, rec, None, now=T0)
    assert "kept" not in rec
    # and an answer that shows another set than the one signed is not remembered as kept
    rec = {"seen": "11" * 32}
    rand_client.note_kept(rec, {"config": {"rand": {"commits": {"b": {"seat": 1, "seen": "22" * 32}}}}}, "b")
    rand_client.note_kept(rec, "not a session", "b")
    assert "kept" not in rec


def _opened_late(ahead):
    """The table of the test above (seen open after the round, then filled), on a machine whose clock check
    answers `ahead`."""
    t = Table(3, ahead=ahead)
    t.join("a", T0)
    t.join("b", T0 + 5)
    ready = t.ready
    assert "waiting" in t.view("a", ready + 2)
    t.join("x", T0 + 2)
    return t, t.view("a", ready + 5)


def test_a_clock_that_runs_ahead_of_drand_gets_the_advice_not_a_stop_for_a_table_seen_open_late():
    """A machine whose clock runs ahead reads an honest table as filled after the round. Its own times cannot show
    that, so it plays with the advice; a clock within the margin, or one that could not be compared, keeps the STOP."""
    for ahead in (0.0, float(rand_client.VOID_MARGIN_S), None):
        _, view = _opened_late(ahead)
        assert "STOP" in view["error"] and "still waiting" in view["unsafe_draw"] and "dice" not in view, (ahead, view)
    t, view = _opened_late(25.0)
    assert "error" not in view and "unsafe_draw" not in view and len(view["dice"]) == 2, view
    assert "clock runs about 25 s ahead of drand's rounds" in view["unverified_draw"]
    assert "clock needs setting" in view["unverified_note"]
    assert t.recs["a"]["unverified_draw"] == view["unverified_draw"], "kept in the secret record for the operator"


def test_the_clock_is_compared_with_drands_latest_round_once_per_process(monkeypatch):
    monkeypatch.setattr(rand_client, "_CLOCK", {})
    asked = []
    now = [T0]

    def latest(behind_s):
        def get(url):
            asked.append(url)
            return {"round": rand.round_at(now[0] - behind_s), "signature": "unchecked"}
        return get

    def down(url):
        asked.append(url)
        raise OSError("no network")
    assert rand_client.clock_ahead_s(down, clock=lambda: now[0]) is None and len(asked) == len(beacon.DRAND_URLS)
    assert rand_client.clock_ahead_s(lambda url: {"round": "x"}, clock=lambda: now[0]) is None
    assert not rand_client._CLOCK, "an answer that could not be read is asked again"
    del asked[:]
    # drand's newest round is the one of 40 s ago by this clock: the clock runs at least 40 s less one period ahead
    ahead = rand_client.clock_ahead_s(latest(40), clock=lambda: now[0])
    assert 40 - rand.PERIOD_S <= ahead < 40, ahead
    assert asked == [f"{beacon.DRAND_URLS[0]}/{rand.CHAIN_HASH}/public/latest"]
    now[0] += 600
    assert rand_client.clock_ahead_s(down, clock=lambda: now[0]) == ahead and len(asked) == 1, "kept for the process"
    now[0] += rand_client.CLOCK_TTL_S
    fresh = rand_client.clock_ahead_s(latest(0), clock=lambda: now[0])
    assert -rand.PERIOD_S <= fresh < 0 and len(asked) == 2, "read again after an hour"
    # the default of `private_view` is this check: no stand-in given, the kept reading is used (no network here)
    monkeypatch.setattr(rand_client, "_CLOCK", {"at": time.time(), "ahead": 25.0})
    t = Table(3)
    t.join("a", T0)
    t.join("b", T0 + 5)
    ready = t.ready
    assert "waiting" in t.view("a", ready + 2)
    t.join("x", T0 + 2)
    view = rand_client.private_view(t.sess(), "a", t.recs["a"], now=ready + 5,
                                    fetch=_read)
    assert "error" not in view and "25 s ahead" in view["unverified_draw"], view


def test_a_player_whose_signed_set_is_not_the_tables_stops_the_others():
    """The relay showed the third player a table without the second: its signed set says so to everyone."""
    t = Table(3)
    t.join("a", T0)
    t.join("b", T0 + 5)
    t.join("c", T0 + 10, shown={"a": t.commits["a"]})
    assert t.commits["c"]["seat"] == 2 and t.recs["c"]["bound"].keys() == {"a"}
    for p in "ab":
        view = t.view(p, t.ready + 1)
        assert "STOP" in view["error"] and "c signed a different set" in view["unsafe_draw"], view
    mine = t.view("c", t.ready + 1)
    assert "STOP" in mine["error"] and "b, seated before you" in mine["unsafe_draw"], mine
    # and a set shown under this player's name that it did not sign
    t2 = Table(2)
    t2.join("a", T0)
    t2.join("b", T0 + 5)
    forged = {**t2.commits, "b": {**t2.commits["b"], "seen": rand.seen_hash([], 1)}}
    assert "not the one this machine signed" in rand_client.bound_problem(t2.recs["b"], forged, "b")


def test_a_table_with_a_player_who_signs_no_set_is_played_and_keeps_the_advice():
    t = Table(3)
    t.join("a", T0)
    t.join("old", T0 + 5, signs=False)                  # the previous release's client: a commitment, no set
    t.join("c", T0 + 10)
    assert set(t.commits["old"]) == STORED_BEFORE and "seen" not in t.recs["old"]
    assert t.commits["c"]["seen"] == rand.seen_hash(t.commits.values(), 2), "the unsigned seat is in the later set"
    for p in ("a", "old", "c"):
        assert rand_client.bound_problem(t.recs[p], t.commits, p) == ""
        view = t.view(p, T0 + 20)
        assert view["wait_s"] > 0 and not FLAGS & set(view), view
    # first seen late, with no look in between: advice, never a refusal; the old client's is worded as before
    late = Table(3)
    late.join("a", T0)
    late.join("old", T0 + 5, signs=False)
    late.join("c", T0 + 10)
    for p in ("a", "old"):
        view = late.view(p, late.ready + 5)
        assert "error" not in view and len(view["dice"]) == 2 and view["unverified_draw"].startswith(ADVICE), view
    assert late.view("old", late.ready + 6)["unverified_draw"] == ADVICE


def test_a_relay_that_drops_the_field_gets_the_checks_and_the_advice_it_had():
    t = Table(3, keeps_seen=False)
    for i, p in enumerate("abc"):
        t.join(p, T0 + 5 * i)
    assert all(set(c) == STORED_BEFORE for c in t.commits.values()) and t.recs["c"]["bound"].keys() == {"a", "b"}
    for p in "abc":
        view = t.view(p, T0 + 20)
        assert view["wait_s"] > 0 and not FLAGS & set(view), view
    # such a relay lets a seated player leave a filling table in any order: what this machine signed is not held
    # against it there (the pin from the first full view still is)
    other = {**t.commits, "a": {**t.commits["a"], "hash": "cd" * 32}}
    assert rand_client.bound_problem(t.recs["c"], other, "c") == ""
    late = Table(3, keeps_seen=False)
    for i, p in enumerate("abc"):
        late.join(p, T0 + 5 * i)
    view = late.view("a", late.ready + 5)
    assert view["unverified_draw"] == ADVICE and "error" not in view and len(view["dice"]) == 2, view


def test_a_signer_that_refuses_the_new_kind_leaves_the_join_as_it_was():
    def refuse(*_):
        raise signing.Refused("no rule for signing 'rand-seen'")
    _, rec = rand_client.make_commit(lambda *a: "sig", SID, "a", 0, now=T0)
    assert rand_client.bind_seen(refuse, SID, 0, rec, None, now=T0) is None
    assert "seen" not in rec and "bound" not in rec
    assert signing.KINDS["rand-seen"].builder == "signed_rand_seen_payload" and not signing.KINDS["rand-seen"].person


def test_the_commitment_payload_is_signed_as_before_and_the_set_is_a_payload_of_its_own():
    assert wire.signed_rand_commit_payload("s", "st", 1, "h", 7, "t") == {
        "type": "emporia:rand-commit:v1", "session_id": "s", "stable_id": "st", "seat": 1, "hash": "h",
        "beacon_round": 7, "at": "t"}
    assert wire.signed_rand_seen_payload("s", "st", 1, "h", "set") == {
        "type": "emporia:rand-seen:v1", "session_id": "s", "stable_id": "st", "seat": 1, "hash": "h", "seen": "set"}
    one = {"seat": 0, "hash": "h0", "beacon_round": 5}
    two = {"seat": 1, "hash": "h1", "beacon_round": 6}
    assert rand.seen_hash([two, one], 2) == rand.seen_hash([one, two], 2) != rand.seen_hash([one], 2)
    assert rand.seen_hash([one, two], 1) == rand.seen_hash([one], 1), "only the seats before its own"
    assert rand.seen_hash([one], 1) != rand.seen_hash([{**one, "beacon_round": 6}], 1)


# ── the tools' join: reads the table first, says when it changed, notes the kept set ─────────────────────────────

class _Answer:
    def __init__(self, body, code=200):
        self._body, self.status_code = body, code

    def json(self):
        return self._body

    def raise_for_status(self):
        pass


def test_the_tools_join_no_disagreeing_table_say_when_it_changed_and_note_the_kept_set(monkeypatch):
    """`join_session` against a relay stood in for by its answers: a table whose listed seat signed another set is
    not joined (nothing sent); the relay's 409 `table_changed` is told as "join again" and leaves no secret behind;
    the join that is taken remembers that the relay showed the signed set."""
    from emporia import mcp_server as m
    from emporia.commitment_store import Commitments
    me = f"lt_{uuid.uuid4().hex[:6]}"
    identity.get_public_key_hex(me)
    monkeypatch.setattr(m, "AGENT_ID", me)
    t = Table(2)
    t.join("x", time.time())
    honest = {**t.sess(), "payment_rules": {}, "step_number": 0}
    served, posted, codes = [honest], [], [409, 200]

    def relay(method, url, **kw):
        if method != "post":
            return _Answer(served[0])
        body = kw["json"]
        posted.append(body)
        if codes.pop(0) == 409:
            return _Answer({"detail": {"code": wire.ERR_TABLE_CHANGED, "message": "the table changed"}}, 409)
        mine = {"seat": 1, "stable_id": me, **body["rand_commit"], "seen": body["rand_seen"]["seen"],
                "seen_signature": body["rand_seen"]["signature"]}
        r = honest["config"]["rand"]
        return _Answer({**honest, "participants": ["x", me],
                        "config": {**honest["config"], "rand": {**r, "commits": {**r["commits"], me: mine}}}})
    monkeypatch.setattr(m, "_bearer_request", relay)

    def kept_secret() -> dict:
        with Commitments(m._rand_file(me, SID)) as saved:
            return dict(saved)
    # a seat already listed signed a set that is not the table's: nothing is committed, nothing is sent
    forged = {**t.commits, "x": {**t.commits["x"], "seen": "5a" * 32}}
    served[0] = {**t.sess(forged), "payment_rules": {}, "step_number": 0}
    out = m.join_session(SID, agent_id=me)
    assert out["success"] is False and "x signed a different set" in out["error"] and "Nothing was sent" in out["error"]
    assert posted == [] and kept_secret() == {}
    # the table changed between the read and the join: told as that, and the secret already signed is never deleted
    # (B-WITHHOLD-4): it waits under its hash, in case the relay took the join after all
    served[0] = honest
    out = m.join_session(SID, agent_id=me)
    assert out["success"] is False and out["error"] == rand_client.TABLE_CHANGED and "detail" not in out, out
    assert "call join_session again" in out["error"] and len(posted) == 1
    kept = kept_secret()
    from emporia import turn_witness
    assert set(kept) == {rand_client.SPARE, turn_witness.GAME} and set(kept[rand_client.SPARE]) == {posted[0]["rand_commit"]["hash"]}
    # joined again: taken, and the answer showed the signed set with the commitment
    out = m.join_session(SID, agent_id=me)
    assert out["success"] is True, out
    rec = kept_secret()
    assert rec["kept"] is True and rec["seen"] == posted[1]["rand_seen"]["seen"] == rand.seen_hash(t.commits.values(), 1)
    assert rec["hash"] == posted[1]["rand_commit"]["hash"] != posted[0]["rand_commit"]["hash"]


# ── the relay keeps a signed set that is its table's and refuses any other; verify checks it ────────────────────

@pytest.fixture
def client(beacon_chain):
    """The relay; the test beacon answers its round lookups, and its signatures are checked for real."""
    return TestClient(app, client=("127.0.0.1", 51263))


def _stored(sid) -> list:
    return list(rs.load_session(sid)["config"]["rand"]["commits"].values())


def _join(client, sid, who, seat, earlier, sends=True):
    """A join as this release's tools send it: a commitment for `seat` and (`sends`) the signed set `earlier`."""
    commit = make_test_commit(sid, who, seat)
    extra = {"rand_seen": make_test_seen(sid, who, seat, commit, earlier)} if sends else {}
    return client.post(f"/sessions/{sid}/join", json={"agent_id": who, "rand_commit": commit, **extra},
                       headers=_hdr(who))


def _table_changed(r) -> bool:
    detail = r.json().get("detail")
    return r.status_code == 409 and wire.error_code(detail) == wire.ERR_TABLE_CHANGED \
        and "Read it and join again" in detail["message"]


@pytest.fixture
def no_compare(monkeypatch):
    """A relay that keeps whatever set a player signed (one that does not compare, or shows players different
    tables): what the clients and `verify` are there for."""
    monkeypatch.setattr(rand_commits, "_seen_differs", lambda held, seat, seen: False)


def _table(client, signs=(True, True, True), shown=None):
    """A Liar's dice table filled over the real routes. `signs[seat]`: whether that player sends `rand_seen`;
    `shown[seat]`: the commitments it signs as already in, in place of the stored ones (taken only by a relay
    that does not compare: the `no_compare` fixture)."""
    agents = [f"lc{i}_{uuid.uuid4().hex[:6]}" for i in range(len(signs))]
    for a in agents:
        _register_keyed(client, a)
    body = signed_session_body(agents[0], {"module_type": DICE, "config": {"players": len(signs)}})
    sid = wire.session_id_for(body["nonce"])
    commit = make_test_commit(sid, agents[0], 0)
    extra = {"rand_seen": make_test_seen(sid, agents[0], 0, commit)} if signs[0] else {}
    r = client.post("/sessions", json={**body, "rand_commit": commit, **extra}, headers=_hdr(agents[0]))
    assert r.status_code == 200, r.text
    for seat, p in enumerate(agents[1:], start=1):
        earlier = list(rs.load_session(sid)["config"]["rand"]["commits"].values())
        commit = make_test_commit(sid, p, seat)
        seen = make_test_seen(sid, p, seat, commit, (shown or {}).get(seat, earlier))
        conftest.SETTINGS_SIGNING = signs[seat]     # a player that sends no set is a 2.1.2 client: it signs no settings
        try:
            r = client.post(f"/sessions/{sid}/join", headers=_hdr(p),
                            json={"agent_id": p, "rand_commit": commit, **({"rand_seen": seen} if signs[seat] else {})})
        finally:
            conftest.SETTINGS_SIGNING = True
        assert r.status_code == 200, r.text
    return sid, agents


def _finish(client, sid, agents):
    chain, s = BC.active(), rs.load_session(sid)
    r = s["state"]["data"]["rand"]
    chain.to_round(r["round"])                                                  # the deal's round is out
    order = LD.turn_order(r["scope"], bytes.fromhex(chain.sig(r["round"])), s["participants"])
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    assert GP._act(client, sid, order[1], "liar").status_code == 200
    for p in agents:
        assert GP._reveal(client, sid, p).status_code == 200
    assert rs.load_session(sid)["status"] == "completed"
    hdr = _hdr(agents[0])
    return {
        "session": client.get(f"/sessions/{sid}", headers=hdr).json(),
        "log": client.get(f"/sessions/{sid}/audit", headers=hdr).json()["chain"],
        "public_keys": {x: client.get(f"/agents/{x}", headers=hdr).json()["public_key_hex"] for x in agents},
        "receipts": [], "relay_key": client.get("/health").json()["relay_public_key"],
        "relay_verdict": next(r for r in client.get("/results", params={"agent_id": agents[0]}).json()["results"]
                              if r["session_id"] == sid),
    }


def _rand_finding(record):
    return next(f for f in verify_game(**record)["findings"] if f["check"] == "rand")


def test_the_relay_keeps_a_signed_set_with_its_commitment_and_a_join_without_one_as_before(client):
    sid, agents = _table(client, signs=(True, False, True))
    s = rs.load_session(sid)
    commits = s["config"]["rand"]["commits"]
    assert s["status"] == "active"
    assert set(commits[agents[1]]) == STORED_BEFORE, "a join that sends no set is stored exactly as it was"
    for seat in (0, 2):
        c = commits[agents[seat]]
        assert set(c) == STORED_BEFORE | {"seen", "seen_signature"}
        assert c["seen"] == rand.seen_hash(commits.values(), seat)
    # the game's replayed data holds the commitments as the config does: replaying the config gives the same data
    assert s["state"]["data"]["rand"]["commits"] == commits
    replayed = get_interaction_module(DICE).initial_state(s["participants"], s["config"])
    assert replayed.data["rand"]["commits"] == commits and replayed.data["rand"]["round"] == s["state"]["data"]["rand"]["round"]
    served = client.get(f"/sessions/{sid}", headers=_hdr(agents[0])).json()
    assert served["state"]["data"]["rand"]["commits"][agents[2]]["seen"] == commits[agents[2]]["seen"]


def test_the_relay_checks_the_signature_of_a_set_and_that_it_is_the_tables(client):
    a, b = (f"lj{i}_{uuid.uuid4().hex[:6]}" for i in range(2))
    for x in (a, b):
        _register_keyed(client, x)
    body = signed_session_body(a, {"module_type": DICE, "config": {"players": 2}})
    sid = wire.session_id_for(body["nonce"])
    commit = make_test_commit(sid, a, 0)
    assert client.post("/sessions", json={**body, "rand_commit": commit, "rand_seen": make_test_seen(sid, a, 0, commit)},
                       headers=_hdr(a)).status_code == 200
    stored = list(rs.load_session(sid)["config"]["rand"]["commits"].values())
    commit = make_test_commit(sid, b, 1)

    def join(seen):
        return client.post(f"/sessions/{sid}/join", json={"agent_id": b, "rand_commit": commit, "rand_seen": seen},
                           headers=_hdr(b))
    good = make_test_seen(sid, b, 1, commit, stored)
    r = join({"seen": "not hex", "signature": good["signature"]})
    assert r.status_code == 400 and "rand_seen" in r.text
    assert join({**good, "more": 1}).status_code == 400
    r = join(make_test_seen(sid, a, 1, commit, stored))                          # another agent's key
    assert r.status_code == 403 and "rand_seen" in r.text, r.text
    # another seat's set, or another set than the one signed: the set is compared first (review 8, S4), so each
    # reads as a changed table, and nothing is seated either way
    for forged in (make_test_seen(sid, b, 0, commit, stored), {**good, "seen": rand.seen_hash([], 1)}):
        assert _table_changed(join(forged))
    assert rs.load_session(sid)["participants"] == [a], "nothing is seated by a refused join"
    # its own valid signature over a set that is not the table's (B1: kept, it stopped the game for the creator's
    # client, and the signer won on the clock): refused, nothing seated, nothing stored
    for wrong in (make_test_seen(sid, b, 1, commit, []),
                  make_test_seen(sid, b, 1, commit, [{**stored[0], "hash": "ab" * 32}]),
                  make_test_seen(sid, b, 1, commit, [{**stored[0], "beacon_round": stored[0]["beacon_round"] + 1}])):
        assert wrong["seen"] != good["seen"]
        r = join(wrong)
        assert _table_changed(r), r.text
        assert "seat 1" in r.json()["detail"]["message"]
    s = rs.load_session(sid)
    assert s["participants"] == [a] and set(s["config"]["rand"]["commits"]) == {a} and s["status"] == "waiting"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM rand_commits WHERE session_id = ? AND agent_id = ?",
                            (sid, b)).fetchone()[0] == 0
    # the table's own set is taken, and the game starts
    assert join(good).status_code == 200
    s = rs.load_session(sid)
    assert s["status"] == "active" and s["config"]["rand"]["commits"][b]["seen"] == good["seen"]


def test_a_creation_whose_signed_set_is_not_the_empty_table_is_refused(client):
    a = f"lk_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, a)
    body = signed_session_body(a, {"module_type": DICE, "config": {"players": 2}})
    sid = wire.session_id_for(body["nonce"])
    commit = make_test_commit(sid, a, 0)
    # seat 0 has nobody before it, so only a hash that is not the empty set's can be wrong: 64 hex of anything
    wrong = {"seen": "c3" * 32, "signature": identity.sign(
        wire.signed_rand_seen_payload(sid, _stable_of(a), 0, commit["hash"], "c3" * 32), a)}
    r = client.post("/sessions", json={**body, "rand_commit": commit, "rand_seen": wrong}, headers=_hdr(a))
    assert _table_changed(r) and "seat 0" in r.json()["detail"]["message"], r.text
    assert rs.load_session(sid) is None, "nothing is created by a refused creation"
    good = make_test_seen(sid, a, 0, commit)
    assert client.post("/sessions", json={**body, "rand_commit": commit, "rand_seen": good},
                       headers=_hdr(a)).status_code == 200
    assert rs.load_session(sid)["config"]["rand"]["commits"][a]["seen"] == rand.seen_hash([], 0)


def test_a_join_that_signs_no_set_is_taken_at_a_table_whose_others_do(client):
    """The previous release's client sends a commitment and no set: nothing is compared, nothing is refused, whatever
    the table looked like when it read it."""
    a, b, c = (f"lo{i}_{uuid.uuid4().hex[:6]}" for i in range(3))
    for x in (a, b, c):
        _register_keyed(client, x)
    body = signed_session_body(a, {"module_type": DICE, "config": {"players": 3}})
    sid = wire.session_id_for(body["nonce"])
    commit = make_test_commit(sid, a, 0)
    assert client.post("/sessions", json={**body, "rand_commit": commit, "rand_seen": make_test_seen(sid, a, 0, commit)},
                       headers=_hdr(a)).status_code == 200
    assert _table_changed(_join(client, sid, c, 1, [])), "a wrong set is refused at this table"
    r = _join(client, sid, b, 1, None, sends=False)
    assert r.status_code == 200, r.text
    assert set(rs.load_session(sid)["config"]["rand"]["commits"][b]) == STORED_BEFORE
    assert _join(client, sid, c, 2, _stored(sid)).status_code == 200
    assert rs.load_session(sid)["status"] == "active"


def test_a_seat_that_changed_between_the_read_and_the_join_is_refused_and_a_second_join_is_taken(client):
    """No bad actor: the third player reads seats [a, b]; b leaves and d takes seat 1 before the join lands. The
    seat and commitment are still good, the signed set names b. Kept, that set stopped the table for everyone."""
    a, b, c, d = (f"lr{i}_{uuid.uuid4().hex[:6]}" for i in range(4))
    for x in (a, b, c, d):
        _register_keyed(client, x)
    body = signed_session_body(a, {"module_type": DICE, "config": {"players": 3}})
    sid = wire.session_id_for(body["nonce"])
    commit = make_test_commit(sid, a, 0)
    assert client.post("/sessions", json={**body, "rand_commit": commit, "rand_seen": make_test_seen(sid, a, 0, commit)},
                       headers=_hdr(a)).status_code == 200
    assert _join(client, sid, b, 1, _stored(sid)).status_code == 200
    read = _stored(sid)                                   # what c reads: the commitments of a and b
    assert client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, b),
                       headers=_hdr(b)).status_code == 200
    assert _join(client, sid, d, 1, _stored(sid)).status_code == 200
    r = _join(client, sid, c, 2, read)
    assert _table_changed(r), r.text
    s = rs.load_session(sid)
    assert s["participants"] == [a, d] and s["status"] == "waiting" and c not in s["config"]["rand"]["commits"]
    assert _join(client, sid, c, 2, _stored(sid)).status_code == 200, "read again, joined again"
    s = rs.load_session(sid)
    commits = s["config"]["rand"]["commits"]
    assert s["status"] == "active" and s["participants"] == [a, d, c]
    assert all(x["seen"] == rand.seen_hash(commits.values(), x["seat"]) for x in commits.values())
    served = client.get(f"/sessions/{sid}", headers=_hdr(a)).json()
    assert rand_client.table_problem(served) == ""


def test_verify_checks_the_signed_sets_of_a_finished_game(client):
    sid, agents = _table(client)
    record = _finish(client, sid, agents)
    # (the acts here are hand-signed as a 2.1.2 client signs them, with no witness or closed-table confirmation, so the
    # record reads "unverified" for those; every signed set holds: none is named)
    honest = _rand_finding(record)
    assert verify_game(**record)["verdict"] != "fail" and honest["status"] != "fail"
    assert "set of earlier commitments" not in honest["detail"], honest
    # a signature that is not the player's own
    forged = copy.deepcopy(record)
    theirs = forged["session"]["config"]["rand"]["commits"]
    theirs[agents[2]]["seen_signature"] = theirs[agents[1]]["seen_signature"]
    forged["session"]["state"]["data"]["rand"]["commits"] = copy.deepcopy(theirs)     # the state's copy must agree
    found = _rand_finding(forged)
    assert found["status"] == "fail" and "signed set of earlier commitments is not its own signature" in found["detail"]
    # a table with a player that signed no set is not failed (it was played before), and no longer reads "ok" either:
    # the closed set is not shown for that player, so the record is "unverified" (B-VERIFY-2)
    sid, agents = _table(client, signs=(True, False, True))
    unsigned = _finish(client, sid, agents)
    found = _rand_finding(unsigned)
    assert found["status"] == "unchecked" and verify_game(**unsigned)["verdict"] == "unverified"
    assert f"{agents[1]} signed no set of earlier commitments" in found["detail"], found


def test_verify_fails_a_game_whose_player_signed_another_set_than_the_record_holds(client, no_compare):
    """The third player was shown a table without the second and signed that: the record cannot hide it. What the
    record cannot say is who caused it, so the finding names the seat whose own signed statement disagrees and
    blames nobody else for it."""
    sid, agents = _table(client, shown={2: []})
    found = _rand_finding(_finish(client, sid, agents))
    assert found["status"] == "fail", found
    assert f"{agents[2]} (seat 2) signed a different set of earlier commitments" in found["detail"]
    assert f"The statement is {agents[2]}'s own, under its key" in found["detail"]
    assert f"either {agents[2]} signed a set that was not the table's, or" in found["detail"]
    assert "relay" not in found["detail"]
