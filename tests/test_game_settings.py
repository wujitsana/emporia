"""2.1.3: players sign the settings their game is checked under (B-VERIFY-11, B-ROUND-4, B-N1-4, B-ZERO-1 row 7).

A create and a join carry, beside the 2.1.2 signature (which stays as it was), a claim `{sha256, guards, signature}`:
the hash of the game's settings (`game_settings.settings_of`: the config without what the relay writes) and the guards
the game carries, signed over `wire.signed_session_create_settings_payload` (v3) or
`wire.signed_session_join_settings_payload` (v2). The relay keeps it with the entry and serves it in
`session["creation"]`; a verifier fails a record whose settings are not the signed ones and reads "unverified" where a
player signed none (a 2.1.2 client).

The relay's door is tested over HTTP below; the readers on the real round rules (`beacon_chain`), on honest games of
every beacon game; the consistent forger's `config_*` fields are in `tests/beacon_forgery.py` and run by
`tests/test_beacon_forger.py`.
"""
from __future__ import annotations

import conftest
import pytest
from conftest import _stable_of, signed_session_body
from fastapi.testclient import TestClient

from emporia import game_settings, identity, wire
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia import relay_state
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.emporia_helpers import _publish_enc_key, _register_keyed
from tests.helpers.http import agent_header as _hdr

SERVICE = {"module_type": "emporia:service:v1", "config": {"description": "work"}}


# ── the claim itself ────────────────────────────────────────────────────────────────────────────────────────

def test_the_settings_are_the_config_without_what_the_relay_writes():
    """B-VERIFY-11: what the relay adds or the table keeps for itself is not a setting; every rule is."""
    base = {"players": 3, "dice": 5, "ones_wild": False, "practice": True, "weights_round": 123}
    noisy = {**base, "rand": {"scope": "s", "commits": {"a": {}}}, "chat": True, "challenge": {"kind": "open"},
             "invite": ["x"], "open_seats": True}
    assert game_settings.settings_of(noisy) == base
    assert game_settings.settings_sha256(noisy) == game_settings.settings_sha256(dict(reversed(list(base.items()))))
    for key, other in (("players", 4), ("dice", 6), ("ones_wild", True), ("practice", False), ("weights_round", 124)):
        assert game_settings.settings_sha256({**base, key: other}) != game_settings.settings_sha256(base), key
    assert set(game_settings.EXCLUDED) >= {"rand", "chat", *__import__("emporia.table_invites", fromlist=["x"]).SESSION_KEYS}


def test_a_named_opponent_makes_the_table_two_as_the_relay_sets_it():
    """The relay sets `players` to 2 for a named opponent: a client that sent none and a record that says 2 agree."""
    assert game_settings.settings_of({"opponent": "bob"}) == {"players": 2}
    assert game_settings.settings_sha256({"opponent": "bob"}) == game_settings.settings_sha256({"opponent": "bob", "players": 2})


def test_a_claim_has_three_fields_a_hash_sorted_guards_and_a_signature():
    ok = {"sha256": "ab" * 32, "guards": ["commit", "seen"], "signature": "s" * 128}
    assert game_settings.claim_problem(ok) == ""
    for bad in (None, [], {**ok, "extra": 1}, {**ok, "sha256": "AB" * 32}, {**ok, "sha256": "ab"},
                {**ok, "guards": ["seen", "commit"]}, {**ok, "guards": ["a", "a"]}, {**ok, "guards": "commit"},
                {**ok, "signature": ""}, {"sha256": ok["sha256"], "guards": []}):
        assert game_settings.claim_problem(bad), bad


def test_the_payloads_are_new_types_that_name_the_game_the_time_the_hash_and_the_guards():
    c = wire.signed_session_create_settings_payload("sess_x", "stable", "emporia:blotto:v2", "2026-12-11T00:00:00+00:00",
                                                    None, "ab" * 32, ["creation"])
    j = wire.signed_session_join_settings_payload("sess_x", "stable", "2026-12-11T00:00:00+00:00", "ab" * 32, ["commit"])
    assert c["type"] == "emporia:session-create:v3" and c["settings"] == "ab" * 32 and c["guards"] == ["creation"]
    assert j["type"] == "emporia:session-join:v2" and j["settings"] == "ab" * 32 and j["guards"] == ["commit"]
    old = wire.signed_session_join_payload("sess_x", "stable", "2026-12-11T00:00:00+00:00")
    assert old["type"] == "emporia:session-join:v1" and "settings" not in old       # 2.1.2's payloads are as they were
    assert wire.signed_session_create_payload("s", "t", "m", "a")["type"] == "emporia:session-create:v2"


def test_a_relay_says_it_takes_a_claim_on_health_and_a_2_1_2_relay_does_not():
    assert game_settings.kept_by({"settings_signing": True}) and not game_settings.kept_by({"attempt_keys": True})
    assert not game_settings.kept_by(None) and not game_settings.kept_by({"settings_signing": "yes"})
    assert TestClient(app).get("/health").json()["settings_signing"] is True


def test_a_rematchs_settings_are_the_old_games_as_the_relay_copies_them():
    """A client reads the game a rematch is of and signs the settings the new game will have: the old rules (not the
    relay's own keys), the ones given over them, and the other player as the opponent."""
    old = {"participants": ["me", "you"], "config": {"players": 2, "dice": 5, "rand": {"scope": "x"}, "chat": True,
                                                     "challenge": {"kind": "open"}, "opponent": "me", "practice": True}}
    cfg = {"dice": 6, "challenge": {"rematch_of": "sess_old"}}
    got = game_settings.effective_config(cfg, old, "me")
    assert got["dice"] == 6 and got["players"] == 2 and got["practice"] is True and got["opponent"] == "you"
    assert "rand" not in got and game_settings.rematch_of(cfg) == "sess_old"
    assert game_settings.effective_config(cfg, old, "stranger") is None and game_settings.effective_config(cfg, None, "me") is None
    plain = {"dice": 6}
    assert game_settings.effective_config(plain, None, "me") == plain


# ── the relay's door (B-VERIFY-11, B-N1-4) ───────────────────────────────────────────────────────────────────

def _client(*agents):
    c = TestClient(app, client=("127.0.0.1", 51391))
    for a in agents:
        _register_keyed(c, a)
        _publish_enc_key(c, a)
    return c


def _claim_by(signer: str, body: dict, creator: bool, sha: str | None = None, session_id: str | None = None,
              agent: str | None = None) -> dict:
    """A claim over `sha` (default: the body's own), signed by `signer`."""
    claim = {"sha256": sha or game_settings.settings_sha256(body.get("config")), "guards": []}
    sid = session_id or wire.session_id_for(body.get("nonce", ""))
    payload = game_settings.settings_payload(creator, sid, _stable_of(agent or signer), str(body.get("module_type") or ""),
                                             body["at"], wire.price_terms(body.get("payment_rules")) if creator else None,
                                             claim)
    return game_settings.signed_claim(claim, identity.sign(payload, signer))


def test_a_create_with_a_signed_claim_is_kept_and_served_with_the_creation():
    """B-VERIFY-11: the relay stores the claim and serves it beside the creator's signed entry."""
    c = _client("gs_maker")
    body = signed_session_body("gs_maker", SERVICE)
    assert body["settings"]["sha256"] == game_settings.settings_sha256(SERVICE["config"])
    r = c.post("/sessions", json=body, headers=_hdr("gs_maker"))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    served = c.get(f"/sessions/{sid}", headers=_hdr("gs_maker")).json()["creation"]["joins"]["gs_maker"]
    assert served["settings"] == body["settings"] and served["signature"] == body["signature"]
    assert rs.load_session(sid)["payment_rules"]["signed_settings"] == {"gs_maker": body["settings"]}
    keys = c.get(f"/sessions/{sid}/encryption-keys", headers=_hdr("gs_maker")).json()
    assert keys["joins"]["gs_maker"]["settings"] == body["settings"]


def test_a_create_whose_hash_is_not_the_settings_it_sends_is_refused_and_nothing_is_made():
    c = _client("gs_liar")
    body = signed_session_body("gs_liar", SERVICE)
    body["settings"] = _claim_by("gs_liar", body, True, sha="5a" * 32)
    r = c.post("/sessions", json=body, headers=_hdr("gs_liar"))
    assert r.status_code == 400 and r.json()["detail"]["code"] == game_settings.ERR_SETTINGS_DIFFER, r.text
    assert r.json()["detail"]["settings"] == SERVICE["config"]
    assert rs.load_session(wire.session_id_for(body["nonce"])) is None


def test_a_claim_signed_by_another_key_or_over_other_bytes_is_refused():
    c = _client("gs_a", "gs_b")
    body = signed_session_body("gs_a", SERVICE)
    body["settings"] = _claim_by("gs_b", body, True, agent="gs_a")          # b's signature over a's claim
    assert c.post("/sessions", json=body, headers=_hdr("gs_a")).status_code == 403
    body = signed_session_body("gs_a", SERVICE)
    body["settings"] = {**body["settings"], "guards": ["commit"]}             # a guard added after it signed
    assert c.post("/sessions", json=body, headers=_hdr("gs_a")).status_code == 403
    body = signed_session_body("gs_a", SERVICE)
    body["settings"] = {**body["settings"], "extra": 1}
    assert c.post("/sessions", json=body, headers=_hdr("gs_a")).status_code == 400


def test_a_2_1_2_client_creates_and_joins_with_the_old_signature_and_its_entry_carries_no_claim(monkeypatch):
    """B-N1-4, B-N1-1: the 2.1.2 entries (v2 create with terms, v1 join) are taken as they were; nothing is stored
    or served for settings, so the record reads "unverified" for them and never "fail"."""
    monkeypatch.setattr(conftest, "SETTINGS_SIGNING", False)
    c = _client("gs_old", "gs_old2")
    body = signed_session_body("gs_old", SERVICE)
    assert "settings" not in body
    r = c.post("/sessions", json=body, headers=_hdr("gs_old"))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    joined = c.post(f"/sessions/{sid}/join", json=conftest.signed_join_body(sid, "gs_old2"), headers=_hdr("gs_old2"))
    assert joined.status_code == 200, joined.text
    got = rs.load_session(sid)
    assert "signed_settings" not in got["payment_rules"]
    entries = c.get(f"/sessions/{sid}", headers=_hdr("gs_old")).json()["creation"]["joins"]
    assert set(entries) == {"gs_old", "gs_old2"} and not any("settings" in e for e in entries.values())


def test_a_join_with_a_signed_claim_is_kept_and_a_wrong_hash_or_key_is_refused():
    c = _client("gs_m", "gs_j", "gs_k")
    cfg = {"description": "w"}
    made = c.post("/sessions", json=signed_session_body("gs_m", {**SERVICE, "config": cfg}), headers=_hdr("gs_m")).json()
    sid = made["session_id"]
    good = conftest.signed_join_body(sid, "gs_k")
    wrong = {**good, "settings": _claim_by("gs_k", good, False, sha="5a" * 32, session_id=sid)}
    wrong["settings"]["guards"] = []
    r = c.post(f"/sessions/{sid}/join", json=wrong, headers=_hdr("gs_k"))
    assert r.status_code == 400 and r.json()["detail"]["code"] == game_settings.ERR_SETTINGS_DIFFER, r.text
    other = conftest.signed_join_body(sid, "gs_j")
    other["settings"] = _claim_by("gs_k", other, False, sha=game_settings.settings_sha256(cfg), session_id=sid,
                                  agent="gs_j")                                           # k's key over j's claim
    assert c.post(f"/sessions/{sid}/join", json=other, headers=_hdr("gs_j")).status_code == 403
    ok = conftest.signed_join_body(sid, "gs_j")
    r = c.post(f"/sessions/{sid}/join", json=ok, headers=_hdr("gs_j"))
    assert r.status_code == 200, r.text
    assert rs.load_session(sid)["payment_rules"]["signed_settings"]["gs_j"] == ok["settings"]
    assert c.get(f"/sessions/{sid}", headers=_hdr("gs_m")).json()["creation"]["joins"]["gs_j"]["settings"] == ok["settings"]


# ── the readers, on the real round rules ────────────────────────────────────────────────────────────────────

pytestmark_real = pytest.mark.real_beacon


@pytestmark_real
@pytest.mark.parametrize("module_type", F.GAMES)
def test_an_honest_game_of_clients_that_sign_their_settings_carries_every_claim_and_reads_ok(relay, module_type):  # noqa: F811
    """B-VERIFY-11: every player's entry carries a claim over the record's settings and the guards its game carries
    (`commit` and `seen` for a game that commits, `creation` for dealt Blotto), and both readers say ok."""
    played = F.honest(relay, module_type)
    session = played.record["session"]
    joins = session["creation"]["joins"]
    assert set(joins) == set(played.agents) and all(j.get("settings") for j in joins.values()), joins
    clock = [game_settings.GUARD_CLOCK_ROUNDS] if game_settings.keeps_clock_rounds(F.module_of(module_type)) else []
    want = game_settings.claim_of(session["config"], [*game_settings.guards_of(F.module_of(module_type), session["config"]),
                                                      game_settings.GUARD_WITNESS, *clock])       # B-WITNESS-8: every game here draws; B-DUE-1
    for j in joins.values():
        assert {k: j["settings"][k] for k in ("sha256", "guards")} == want
    assert F.read_game(played.record).verdict == F.OK, F.read_game(played.record).why
    assert F.read_line(played.line).verdict == F.OK, F.read_line(played.line).why
    assert ("creation" in want["guards"]) == (module_type == F.BLOTTO)
    assert ("seen" in want["guards"]) == (module_type != F.BLOTTO)


@pytestmark_real
@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_game_of_2_1_2_clients_reads_unverified_never_ok_and_never_fail(relay, monkeypatch, module_type):  # noqa: F811
    """B-N1-4, B-VERIFY-11: no player signed settings (the clients send the 2.1.2 entry, as against a relay that does not
    say it takes a claim): the record is the relay's word for its rules, so every reader says unverified."""
    monkeypatch.setattr(game_settings, "kept_by", lambda health: False)
    t = relay.table(BC.GAMES[module_type]).open().deal()
    assert t.play()["status"] == "completed", module_type
    played = F.played_from(relay, t)
    assert not any("settings" in j for j in played.record["session"]["creation"]["joins"].values())
    game, line = F.read_game(played.record), F.read_line(played.line)
    assert game.verdict == F.UNVERIFIED, game.why
    assert line.verdict == F.UNVERIFIED, line.why
    assert "signed no settings" in game.why


@pytestmark_real
def test_dealt_blottos_round_is_read_only_from_the_signed_settings(relay, monkeypatch):  # noqa: F811
    """B-ROUND-4: the round dealt Blotto names at creation is in the unsigned config unless its players signed it. With
    no signed settings the record no longer reads ok, "named ahead"; with them it does, and a round signed in their
    hash is the one read."""
    played = F.honest(relay, F.BLOTTO)
    assert "weights_round" in game_settings.settings_of(played.record["session"]["config"])
    finding = next(f for f in F.verify_game(**played.record)["findings"] if f["check"] == "rand")
    assert finding["status"] == "ok" and "named ahead at creation" in finding["detail"]
    unsigned = played.fresh()
    for j in unsigned.record["session"]["creation"]["joins"].values():
        j.pop("settings", None)
    got = F.read_game(unsigned.record)
    assert got.verdict == F.UNVERIFIED and "signed no settings" in got.why, got
    moved = played.fresh()
    moved.record["session"]["config"]["weights_round"] += 1
    assert F.read_game(moved.record).verdict == F.FAIL


@pytestmark_real
@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_relay_that_drops_the_signed_settings_of_one_player_or_all_makes_the_record_unverified(relay, module_type):  # noqa: F811
    """B-N1-4, B-VERIFY-11: a missing claim is never ok and never a failure by itself (a downgrade reads as a 2.1.2
    record does); a claim a relay edits or adds to fails (the `config_claim_hash` and `config_guard_added` fields). The one
    exception: a table the relay states as held to due rounds (`clock_rounds`, B-DUE-1) with a claim gone is a contradiction
    the relay made, so it FAILs."""
    played = F.honest(relay, module_type)
    marked = game_settings.keeps_clock_rounds(F.module_of(module_type))
    expected = F.FAIL if marked else F.UNVERIFIED

    def one(f):
        for s in f.sides:
            s.joins[f.victim].pop("settings", None)
    for name, edit in (("config_dropped", F._config_dropped), ("config_one_dropped", one)):
        forged = F.forge(played, relay.chain, F.Field(name, edit, derive=False, results=False))
        assert F.changed(played, forged)
        assert F.read_game(forged.rec).verdict == expected, (name, F.read_game(forged.rec).why)
        assert F.read_line(forged.line).verdict == expected, (name, F.read_line(forged.line).why)


@pytestmark_real
@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_signed_guard_the_record_no_longer_carries_fails(relay, module_type):  # noqa: F811
    """B-VERIFY-11: a player signed that its game carries `seen` (or `commit`), and the relay's record has none: the
    guard was dropped after the fact, so the record fails (a commitment's signed set removed is also a guard of
    B-VERIFY-2: this is the signed list of them)."""
    played = F.honest(relay, module_type)
    if module_type == F.BLOTTO:
        pytest.skip("dealt Blotto's guard is its round named at creation: forged in the weights_round field")

    def drop_seen(f):
        for s in f.sides:
            for c in (s.commits or {}).values():
                c.pop("seen", None)
                c.pop("seen_signature", None)
    forged = F.forge(played, relay.chain, F.Field("seen_dropped", drop_seen, derive=False, results=False))
    assert F.read_game(forged.rec).verdict == F.FAIL, F.read_game(forged.rec).why
    assert F.read_line(forged.line).verdict == F.FAIL, F.read_line(forged.line).why


@pytestmark_real
def test_a_rematch_between_2_1_3_clients_carries_signed_settings_on_both_seats(relay):  # noqa: F811
    """The creator reads the old game and signs the settings the relay copies from it; the relay takes the claim (it
    refuses one that is not the settings it stores), the joiner signs what it reads, and both claims are the stored
    settings' hash."""
    t = relay.table(BC.GAMES[F.DICE]).open().deal()
    assert t.play()["status"] == "completed"
    made = t.tool(t.agents[0], "challenge", F.DICE, rematch_of=t.sid)
    assert made.get("success") is True, made
    sid = made["session_id"]
    got = t.tool(t.agents[1], "join_session", sid)
    assert got.get("success") is True, got
    session = rs.load_session(sid)
    claims = session["payment_rules"]["signed_settings"]
    assert set(claims) == set(t.agents)
    assert {c["sha256"] for c in claims.values()} == {game_settings.settings_sha256(session["config"])}


def test_a_leave_then_a_2_1_2_rejoin_drops_the_old_claim_and_the_record_reads_unverified(monkeypatch):
    """B-N1-4: a seat left and taken again by a 2.1.2 client carries no claim; the claim of its first seat is not served
    next to the new join (it would fail that signature), and the record is unverified for it, never ok on the old one."""
    import time
    from datetime import UTC, datetime

    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    c = _client("lv_host", "lv_guest")
    sid = c.post("/sessions", json={"module_type": "emporia:two-thirds:v2", "config": {}, "payment_rules": {"mode": "free"}},
                 headers=_hdr("lv_host")).json()["session_id"]
    first = conftest.signed_join_body(sid, "lv_guest")
    assert first.get("settings"), "a 2.1.3 join carries its claim"
    assert c.post(f"/sessions/{sid}/join", json=first, headers=_hdr("lv_guest")).status_code == 200
    assert "lv_guest" in rs.load_session(sid)["payment_rules"]["signed_settings"]
    at = datetime.now(UTC).isoformat()
    leave = {"at": at, "signature": identity.sign(wire.signed_session_leave_payload(sid, _stable_of("lv_guest"), at), "lv_guest")}
    assert c.post(f"/sessions/{sid}/leave", json=leave, headers=_hdr("lv_guest")).status_code == 200
    time.sleep(0.01)
    monkeypatch.setattr(conftest, "SETTINGS_SIGNING", False)
    again = conftest.signed_join_body(sid, "lv_guest")
    assert "settings" not in again
    r = c.post(f"/sessions/{sid}/join", json=again, headers=_hdr("lv_guest"))
    assert r.status_code == 200, r.text
    rules = rs.load_session(sid)["payment_rules"]
    assert "lv_guest" not in (rules.get("signed_settings") or {}) and "lv_host" in rules["signed_settings"]
    served = c.get(f"/sessions/{sid}", headers=_hdr("lv_host")).json()
    assert "settings" not in served["creation"]["joins"]["lv_guest"] and "settings" in served["creation"]["joins"]["lv_host"]
    load_bundled_modules()
    status, why = game_settings.finding(MODULE_REGISTRY["emporia:two-thirds:v2"](), served, None)
    assert status == "unchecked" and "lv_guest" in why


@pytestmark_real
def test_a_relay_that_serves_the_creators_claim_over_other_settings_gets_no_join(relay):  # noqa: F811
    """The joiner signs what the creator signed: a creator claim over other settings, none at all (on a relay that takes
    them), or one that is not the creator's signature, and the client refuses to join and commits nothing."""
    import json as _json
    t = relay.table(BC.GAMES[F.DICE]).seat()
    sid = t.tool(t.agents[0], "challenge", F.DICE, config=dict(t.game.config))["session_id"]
    honest = rs.load_session(sid)["payment_rules"]

    def serve(claims):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE sessions SET payment_rules_json = ? WHERE session_id = ?",
                         (_json.dumps({**{k: v for k, v in honest.items() if k != "signed_settings"},
                                       **({"signed_settings": claims} if claims else {})}), sid))
            conn.commit()
    creator = t.agents[0]
    mine = honest["signed_settings"][creator]
    for lie, why in (({creator: {**mine, "sha256": "5a" * 32}}, "not the ones this game shows"),
                     ({creator: {**mine, "guards": ["commit"]}}, "did not sign the guard"),
                     ({creator: {**mine, "signature": "ab" * 64}}, "do not verify"),
                     ({}, "signed no settings")):
        serve(lie)
        got = t.tool(t.agents[1], "join_session", sid)
        assert got.get("success") is not True and why in _json.dumps(got) and "nothing was joined" in _json.dumps(got), got
        assert rs.load_session(sid)["participants"] == [creator]
    serve(honest["signed_settings"])
    assert t.tool(t.agents[1], "join_session", sid).get("success") is True
