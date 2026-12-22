"""A game that draws nothing (sealed Blotto) is held to its signed record as one that draws is (audit 12-22).

Three changed records of a real-looking game read "ok" in every reader, with the relay's key pinned: a best of three cut to
its first round (the other player wins), a whole game made up under a real agent's permanent id, and a stored board or a
"forfeit" the signed moves do not give. Each is built here from keys in memory and put through the export check.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization as S
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import calls, commit_reveal, game_export, game_settings, identity, wire
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, load_bundled_modules

load_bundled_modules()
BL = "emporia:blotto:v2"


class K:
    def __init__(self):
        self.priv = ed25519.Ed25519PrivateKey.generate()
        self.pub = self.priv.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw).hex()
        self.stable = wire.stable_id_for(self.pub)

    def sign(self, payload):
        return identity.sign_payload(self.priv, payload)

    def raw(self, data):
        return self.priv.sign(data).hex()


def build(names, keys, relay, rounds_cfg, plays, stables=None, sid="sess_exp0001", sign_cfg=None):
    """A Blotto line. `plays`: (split of seat 0, split of seat 1) a round; `sign_cfg`: the settings the players signed."""
    stables = stables or {n: keys[n].stable for n in names}
    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    at = t0.isoformat()
    config = {"rounds": rounds_cfg, "battlefields": 5, "troops": 100}
    signed_cfg = sign_cfg or config
    mod = MODULE_REGISTRY[BL]()
    state = mod.initial_state(list(names), dict(config))
    moves: list[dict] = [{"session_id": sid, "genesis": True, "block_hash": "GENESIS"}]
    box = {"state": state, "prev": "GENESIS", "step": 0, "result": None}

    def act(who, action, payload):
        ok, why = mod.validate_action(box["state"], SessionAction(who, action, payload))
        assert ok, why
        res = mod.apply_action(box["state"], SessionAction(who, action, payload))
        box["state"] = res.new_state
        if res.artifacts:
            box["result"] = res.artifacts["result"]
        txt = "Reading the other side's earlier rounds"
        sig = keys[who].sign(wire.signed_action_payload(stables[who], action, payload, txt, sid, box["step"]))
        frame = f"{box['prev']}:{who}:{action}:{json.dumps(payload, sort_keys=True)}:{sig}"
        e = {"sender": who, "stable_id": stables[who], "action": action, "payload": payload, "rationale": txt,
             "step_number": box["step"], "say": "", "timestamp": (t0 + timedelta(seconds=30 * (box["step"] + 1))).timestamp(),
             "signature": sig, "block_hash": hashlib.sha256(frame.encode()).hexdigest()}
        moves.append(e)
        box["prev"], box["step"] = e["block_hash"], box["step"] + 1

    for pair in plays:
        nonce = {n: commit_reveal.new_nonce() for n in names}
        for n, m in zip(names, pair, strict=True):
            act(n, "commit", {"commitment": calls.commitment(m, None, nonce[n])})
        for n, m in zip(names, pair, strict=True):
            act(n, "reveal", {"move": m, "nonce": nonce[n]})
    joins = {}
    for i, n in enumerate(names):
        k, st = keys[n], stables[n]
        entry = wire.signed_session_create_payload(sid, st, BL, at) if i == 0 else wire.signed_session_join_payload(sid, st, at)
        claim = game_settings.claim_of(signed_cfg, game_settings.guards_of(mod, signed_cfg))
        claim = game_settings.signed_claim(claim, k.sign(game_settings.settings_payload(i == 0, sid, st, BL, at, None, claim)))
        joins[n] = {"at": at, "stable_id": st, "signature": k.sign(entry), "settings": claim}
    seats = [{"seat": i, "agent_id": n, "stable_id": stables[n], "public_key_hex": keys[n].pub, "key_log": [],
              "operator_distinct": True} for i, n in enumerate(names)]
    return resign({"format": game_export.FORMAT, "session_id": sid, "module": BL, "config": config, "status": "completed",
                   "created_at": at, "ended_at": (t0 + timedelta(minutes=10)).isoformat(), "seats": seats,
                   "creation": {"creator": names[0], "joins": joins, "unsigned": []}, "signed_terms": None, "moves": moves,
                   "table_talk": {"untrusted": True, "note": game_export.UNTRUSTED, "messages": []}, "rand": None,
                   "final_state": box["state"].to_dict(), "result": box["result"]}, relay)


def resign(line, relay):
    body = game_export.referee_body(line["session_id"], BL, line["result"])
    line["referee"] = {"body": body, "relay_public_key": relay.pub, "signature": relay.raw(game_export.referee_bytes(body))}
    return line


WIN_A, WIN_B = ([34, 33, 33, 0, 0], [20] * 5), ([20] * 5, [34, 33, 33, 0, 0])
THREE = {"rounds": 3, "battlefields": 5, "troops": 100}


@pytest.fixture
def game():
    keys, relay = {"ada": K(), "bob": K()}, K()
    return keys, relay, build(["ada", "bob"], keys, relay, 3, [WIN_A, WIN_B, WIN_B])


def why(line, relay=None):
    r = game_export.verify_line(line, relay_key=relay.pub if relay else None)
    return r["verdict"], " | ".join(f["detail"] for f in r["findings"] if f["status"] != "ok")


def test_the_honest_game_reads_ok(game):
    _, relay, line = game
    assert line["result"]["winner"] == "bob" and why(line, relay) == ("ok", "")


def test_a_best_of_three_cut_to_its_first_round_fails(game):
    """Every entry kept is the players' own and the relay signs the other winner: only the settings they signed say three."""
    keys, relay, _ = game
    cut = build(["ada", "bob"], keys, relay, 1, [WIN_A], sign_cfg=THREE)
    verdict, said = why(cut, relay)
    assert cut["result"]["winner"] == "ada" and verdict == "fail" and "signed settings that are not the ones" in said


def test_a_game_whose_players_signed_no_settings_is_never_ok(game):
    _, relay, line = game
    for j in line["creation"]["joins"].values():
        del j["settings"]
    assert why(line, relay)[0] == "unverified"


@pytest.mark.parametrize("key_log", [[], [{"made": "up"}], "text"])
def test_a_game_made_up_under_a_real_agents_permanent_id_fails(key_log):
    victim, forger, mallory = K(), K(), K()
    line = build(["famous", "mallory"], {"famous": forger, "mallory": mallory}, K(), 1, [WIN_B],
                 stables={"famous": victim.stable, "mallory": mallory.stable})
    line["seats"][0]["key_log"] = key_log
    verdict, said = why(line)
    assert verdict == "fail" and ("not a key of the agent its seat names" in said or "cannot be read" in said), said


def test_an_entry_or_move_that_names_another_agent_than_its_seat_fails(game):
    _, relay, line = game
    other = K().stable
    moved = copy.deepcopy(line)
    moved["moves"][1]["stable_id"] = other
    joined = copy.deepcopy(line)
    joined["creation"]["joins"]["bob"]["stable_id"] = other
    for forged in (moved, joined):
        verdict, said = why(forged, relay)
        assert verdict == "fail" and "names another agent than its seat does" in said


def test_a_game_its_moves_finish_is_not_a_walk_away(game):
    """The relay put a clock end beside the final state and signed it as the result: the check compared it with itself."""
    _, relay, line = game
    line["result"] = {**line["result"], "termination": "forfeit", "reason": "ada left the game", "rounds_won": {"ada": 0, "bob": 3}}
    line["final_state"]["metadata"]["clock_end"] = line["result"]
    verdict, said = why(resign(line, relay), relay)
    assert verdict == "fail" and "the relay declared forfeit" in said


def test_the_stored_board_is_the_one_the_signed_moves_give(game):
    _, relay, line = game
    data = line["final_state"]["data"]
    data["history"][0].update(allocations={"ada": [0, 0, 0, 0, 100], "bob": [20] * 5}, battlefields_won={"ada": 1, "bob": 4}, winner="bob")
    data["wins"] = {"ada": 0, "bob": 3}
    line["result"] = {**line["result"], "rounds_won": {"ada": 0, "bob": 3}}
    verdict, said = why(resign(line, relay), relay)
    assert verdict == "fail" and "does not give the board the relay stored" in said


def test_a_player_who_changed_its_name_since_still_has_its_board(game):
    """The board and the moves keep the name a player had; its seat and its signed entry have the one it has now."""
    keys, relay, line = game
    for part in ("moves", "result"):
        assert "ada" in json.dumps(line[part])
    line["seats"][0]["agent_id"] = "ada_now"
    line["creation"]["creator"] = "ada_now"
    line["creation"]["joins"]["ada_now"] = line["creation"]["joins"].pop("ada")
    line["result"] = json.loads(json.dumps(line["result"]).replace('"ada"', '"ada_now"'))
    said = why(resign(line, relay), relay)[1]
    assert "does not give the board the relay stored" not in said, said


def test_a_deal_whose_state_carries_its_own_clock_is_not_read_as_forged():
    """A deal stores a `deadline`, a research table and a review a `timestamp`: a replay stamps its own, so the board rule is
    for set plays only (every honest deal read "fail" for one evening, 12-22; never released)."""
    from emporia import verify
    from emporia.module_sdk import SessionState
    for name in ("emporia:service:v1", "emporia:research:v1", "emporia:code-review:v1"):
        module = MODULE_REGISTRY[name]()
        config = {"module_type": name, "brief": "read this", "deadline_hours": 24, "topic": "a question", "repo": "o/r", "pr_number": 1}
        try:
            start = module.initial_state(["ada", "bob"], config)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"{name}: {exc}")
        as_kept = start.to_dict()
        as_kept["data"] = {**as_kept["data"], "deadline": "2026-01-01T00:00:00+00:00", "timestamp": 1.0}
        stored = SessionState.from_dict(as_kept)
        session = {"session_id": "s", "module_type": name, "participants": ["ada", "bob"], "config": config, "state": stored.to_dict()}
        status = verify._replay(module, session, [], {"winner": None, "termination": "completed"}, [])[1]
        assert status != verify.FAIL, name
        from emporia import beacon_game
        assert beacon_game.check_record(module, session, {"ada": "a" * 64, "bob": "b" * 64}) is None, name
