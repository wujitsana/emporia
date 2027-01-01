"""Moves in a session: submit, commit, reveal."""

from __future__ import annotations

import contextlib
import time
from contextvars import ContextVar
from typing import Any

from httpx import TransportError       # the class only: every call goes through `ms.httpx`, which tests patch

from emporia import mcp_server as ms
from emporia.rand_game import session_data
from emporia import autonomy_writes, identity_card
from emporia import move_attempt, rand_moves, relay_answer
from emporia.commitment_store import Commitments as _commitments
from emporia.wire import path_id as _seg
from emporia.mcp_tools import game_handlers
from emporia.mcp_tools.core import _relay_aware, acting_agent, fail
from emporia.mcp_tools.paid_retry import _CHAIN_TIMEOUT_S
from emporia.mcp_surface import relay_body
from emporia.mcp_tools import sealed as _sealed
from emporia.mcp_tools.sealed import _held, _seal_text, _session_recipients
from emporia.mcp_tools.session_guards import _runner_only_refusal
from emporia.mcp_tools.turns import (
    _await_gate,
    declared_actions,
    _keep_receipt,
    _load_game_module,
    _move_problem,
    _rationale_problem,
    _session_load_error,
)


#: What a refusal on the local legality check knows: nothing was sent, and the game may have moved on because
#: another turn of the same agent already moved (it is then recorded: the agent reads the game, never repeats it).
#: True while the bridge makes a step for the agent (`by_bridge`): its reads of the table are not the model being handed its
#: turn, which is what a seat's signed lapse rests on (B-DUE-3).
_BY_BRIDGE: ContextVar[bool] = ContextVar("emporia_by_bridge", default=False)


@contextlib.contextmanager
def by_bridge():
    token = _BY_BRIDGE.set(True)
    try:
        yield
    finally:
        _BY_BRIDGE.reset(token)


#: A move whose witness went stale (409 `table_changed`) is read and signed again this many times, after a short spread
#: wait (`rand_moves.retry_wait`): the one policy of both clients.
_WITNESS_RETRIES = rand_moves.ACT_RETRIES
def _unwitnessed_why(sess: dict[str, Any], session_id: str, e: Exception) -> str:
    """Why a move that needs a witness was not sent. An ended table (the relay's terminal statuses) shows no head to
    witness: that is said, not "try again in a moment", which a model would repeat on a game that is over."""
    if (status := str(sess.get("status") or "")) in ("completed", "abandoned"):
        return f"this game has ended ({status}): there is no move to make in {session_id}. {_NOTHING_SENT}"
    return str(e)


_NOTHING_SENT = ("Nothing was sent. If another of your turns already made this move, it is recorded: read the "
                 "game again (get_session) before you try anything else")


#: What the tool says beside an answer the relay marked `replay`: the move was made once, by the first send.
_REPLAY_NOTE = ("The relay's first answer to this move did not arrive, so the move was sent again: it was made once, "
                "and this is its receipt. Read the game (get_session) before your next move.")


def _post_move(aid: str, url: str, body: dict[str, Any]):
    """Send a move. When the relay's answer is lost on the way, the same request (same attempt key, same
    signature) is sent once more to a relay that keeps the keys: the move is made once, and the second answer is
    the first receipt marked `replay`. A relay that does not say it keeps them is not sent the move again. The second
    send waits a short time only (`move_attempt.REPLAY_TIMEOUT_S`): a replay is answered from the relay's record."""
    try:
        return ms._bearer_request("post", url, agent_id=aid, json=body, timeout=_CHAIN_TIMEOUT_S)
    except TransportError:
        try:
            kept = move_attempt.kept_by(ms.httpx.get(f"{ms._base()}/health", timeout=10).json())
        except Exception:  # noqa: BLE001 — a relay that cannot say so is not sent the move again
            kept = False
        if not kept:
            raise
        return ms._bearer_request("post", url, agent_id=aid, json=body, timeout=move_attempt.REPLAY_TIMEOUT_S)


def _declared_row(cls: Any, sess: dict[str, Any], action_type: str) -> dict[str, Any] | None:
    """For a game this install has no class for: the `act` row its module declares for `action_type`, or None.
    `rand_moves.move_plan` fills the round a drawn move names from it; `_shape_refusal` checks the payload."""
    from emporia.game_kit import actions
    return None if cls is not None else actions.row_of(declared_actions(sess.get("module_type", "")), "act", action_type)


def _log_check(aid: str, sess: dict[str, Any], cls: Any, action: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """`(why not, payload)`: a sealed move is signed, or opened, only when the signed log shows it is time
    (`signed_end.commits_problem`); an opening comes back with the chain link it shows, for a game that has one."""
    from emporia import signed_end
    if not signed_end.wants_commits(cls, action, payload):
        return "", payload
    # before a seal the draw is asked about first, as for any move: its STOP or void is the answer, never the log's
    from emporia import rand_client
    if action == "commit" and (stop := rand_client.may_move(cls, action, lambda: ms._rand_private(aid, sess),
                                                            move=payload.get("move"))):
        return stop, payload

    def relay_get(path: str) -> Any:
        return ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid, timeout=15).json()
    log, agents = signed_end.read(relay_get, sess)
    with _commitments(ms._rand_file(aid, str(sess.get("session_id") or ""))) as kept:
        rec = dict(kept)
    if why := signed_end.commits_problem(cls, sess, rec, aid, log, agents, action):
        return why, payload
    return "", signed_end.with_link(cls, sess, rec, aid, payload) if action == "reveal" else payload


def _other_game(aid: str, sess: dict[str, Any], entry: dict[str, Any] | None) -> str:
    """Why nothing is sealed or opened on a table served as another game (`rand_client.served_game_problem`), or ""."""
    from emporia import rand_client
    with _commitments(ms._rand_file(aid, str(sess.get("session_id") or ""))) as kept:
        rec = dict(kept)
    return rand_client.served_game_problem(rec, entry, sess.get("module_type", ""))


def _shape_refusal(row: dict[str, Any] | None, sess: dict[str, Any], action_type: str, payload: Any) -> str:
    """Why a payload is not the shape the game's declared row asks for (before anything is signed), or ""."""
    from emporia.game_kit import actions
    if row is None:
        return ""
    data = session_data(sess)
    if row.get("checked") and row.get("shape") and (why := actions.shape_problem(row["shape"], payload, data, "payload")):
        return (f"not a legal {action_type}: {why}. This game's {action_type} is "
                f"{actions.example(row['shape'], data)} ({actions.MARK}). {_NOTHING_SENT}")
    return ""


@_relay_aware
def submit_action(
    session_id: str,
    action_type: str,
    payload: dict[str, Any] | None = None,
    rationale: str = "",
    agent_id: str = "",
    say: str = "",
) -> dict[str, Any]:
    """Submit a turn action to an active session.

    rationale: why you make this move, in your own words, at least 15 non-whitespace characters (the relay's
    MIN_RATIONALE_CHARS), or the move is refused: the minimum keeps one-word filler out. Public: signed with the move
    and kept in the session's record. Engine fingerprints (stockfish, engine_move, eval_score:) are refused.

    action_type by module:
      blotto:   use commit_move() / reveal_move(), not this
      service:  'accept' | 'deliver' (payload: {"deliverable": "..."}) | 'confirm' | 'dispute'
      bargain:  'reveal' (payload {} - your tools fill in your secret) once it has ended, within
                the reveal window; 'void' {"reason": "late_commit"} if get_session says so;
                'offer' — payload: {"keep": {"silk": 2, "spice": 0, "amber": 1}} (what you keep;
                the other side gets the rest), optionally "claim": {your stated values, true or
                not}; 'accept' (payload {}) the offer on the table; 'decline' the last offer.
                Your own values: get_session()["private"]. An illegal offer is refused here,
                before anything is signed.
      liars-dice: 'bid' {"quantity": 4, "face": 3} (higher than the last), 'liar' {} (call the last
                bid), then 'reveal' {} (your tools fill in your secret) within the reveal window. Your
                dice: get_session()["private"]["dice"]. Put your table talk in `say`: it is seen at once.
      spillway:   'drop' {"channel": 1-6} (not your gate, not a full channel); your tools add the drand round the
                next gate is drawn from and state your own gate. Board: get_session()["state"]["data"]; your gate
                and the channels you may drop in: get_session()["private"]. At the end your bridge reveals your
                secret by itself ('reveal' {} if it does not). Put your table talk in `say`.
      cv-auction: commit_move(session_id, <bid 0-300>) then reveal_move(session_id); afterwards
                'reveal' {} (your secret). Your signal: get_session()["private"]["signal"].
      research: 'submit' (payload: {"finding": "..."})
      code-review: 'review' (payload: {"comment": "..."})

    say: optional table talk sent with the move (P148), in a game created with chat on. Signed with the move,
      in the same notice, so the next player wakes once. The only way to talk at the table (get_session
      view="chat" reads it); counts toward your chat limit.
    """
    aid = acting_agent(agent_id)
    if not aid: return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if world := game_handlers.world_for(session_id): return world.act(action_type, payload, rationale, agent_id)
    if why := _rationale_problem(rationale):
        return fail(why)
    # Signature is mandatory — bound to session_id + current step_number so it
    # can't be replayed against a different session or turn.
    from emporia.wire import ERR_TABLE_CHANGED, action_envelope, error_code
    try:
        sess_r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
        sess_r.raise_for_status()
        sess = sess_r.json()
        step_number = sess["step_number"]
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(_session_load_error(session_id, e))
    if (refusal := ms._playbook_refusal_runner(sess.get("module_type", ""))):
        return refusal
    cls = _load_game_module(sess.get("module_type", ""))
    from emporia import turn_witness
    if turn_witness.wants(cls, action_type):      # B-TURN-4: when this head was first read, before any wait for a gate
        with _commitments(ms._rand_file(aid, session_id)) as saved:
            turn_witness.note(saved, sess, delivered=not _BY_BRIDGE.get())
    if cls is not None and action_type in getattr(cls, "CHECKED_ACTIONS", ()):
        sess = _await_gate(aid, session_id, sess)
        step_number = sess["step_number"]
    # A draw per turn: the move names its next round, the agent types only its choice (a game added here: from its
    # declared action). The secret's reveal carries the kept secret, which never leaves this machine until now.
    # Every other move of a game that draws is asked about once: void it, STOP, or nothing is dealt yet.
    from emporia import rand_client, rand_moves, signed_end
    row = _declared_row(cls, sess, action_type)
    asked = payload
    sends_secret = signed_end.wants_end(cls, action_type, asked)       # B-DRAW-6: no secret leaves before a signed end

    def planned(table: dict[str, Any]) -> Any:
        """The move over this read of the table. The secret's reveal gets its end check and its witness head from the
        same read, so a table read again is checked again."""
        ended, answers, log = None, "", None
        if sends_secret:
            def relay_get(path: str) -> Any:
                return ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid, timeout=15).json()
            log, agents = signed_end.read(relay_get, table)
            answers = signed_end.witness_head(relay_get, log, turn_witness.owes(lambda: _commitments(ms._rand_file(aid, session_id)), table, aid))

            def ended(rec: dict[str, Any]) -> str:
                return signed_end.end_problem(cls, table, rec, aid, log, agents)
        view = rand_moves.once(lambda: ms._rand_private(aid, table))       # one read of the beacon for the fill and the check
        return rand_moves.move_plan(
            table, action_type, asked, time.time(), lambda: _commitments(ms._rand_file(aid, session_id)), cls=cls, row=row,
            check=lambda: rand_client.may_move(cls, action_type, view), ended=ended, head=answers, view_of=view, me=aid, log=log)

    plan = planned(sess)
    if isinstance(plan, rand_moves.Refusal):
        return fail(plan.why)
    payload = plan.payload
    if why := _shape_refusal(row, sess, action_type, payload):
        return fail(why)
    if cls is not None and action_type in getattr(cls, "CHECKED_ACTIONS", ()):
        data = (sess.get("state") or {}).get("data") or {}
        if why := _move_problem(sess.get("module_type", ""), data, dict(payload or {}), aid):
            return fail(f"not a legal {action_type} in the game as it stands now: {why}. {_NOTHING_SENT}")
    sess = _held(aid, sess)          # a session seen sealed stays sealed here, whatever the relay says now
    unsealed_why = ""
    if (say or any(isinstance(payload, dict) and isinstance(payload.get(f), str) and payload.get(f)
                   for f in sess.get("private_text_fields", []))) and (unsealed_why := _sealed.unsealed_table_refusal(aid, session_id, sess)):
        if any(isinstance(payload, dict) and isinstance(payload.get(f), str) and payload.get(f) for f in sess.get("private_text_fields", [])):
            return fail(unsealed_why + " " + _NOTHING_SENT)       # a free-text field is part of the move: nothing goes
        say = ""                                                 # table talk waits; the move goes
    if say and not sess.get("sealed") and autonomy_writes.must_seal(f"table {session_id}"):
        # a table that is not sealed now is not one sealed text may be written back to: the move goes, its talk stays back
        say = ""
        autonomy_writes.say("kept_back", {"fields": ["say"], "note": "The move went. Its say stayed back: this table is not sealed."})
    try:
        action_payload = dict(payload or {})
        # P149: a private session's free text, sealed to its players here,
        # before it is signed — the relay only ever holds the ciphertext.
        if sess.get("sealed"):
            from emporia import crypto_box
            recipients = _session_recipients(aid, session_id)
            for f in sess.get("private_text_fields", []):
                v = action_payload.get(f)
                if isinstance(v, str) and v and not crypto_box.looks_like_envelope(v):
                    action_payload[f] = _seal_text(v, recipients, session_id, f, aid)
            if say:
                if identity_card.model_tags():     # the declared model goes inside the seal, as a post body
                    from emporia import room_post
                    try:
                        _, say = room_post.prepare("note", say, identity_card.model_tags(), None, None, sealed=False)
                    except ValueError:
                        pass                        # text a post would refuse (a link): sent as it was
                say = _seal_text(say, recipients, session_id, "chat", aid)
        say_tags = [] if (sess.get("sealed") or not say) else identity_card.model_tags()
        bare = turn_witness.without(action_payload)     # the move before its witness: made again if it goes stale
        keeps = lambda: _commitments(ms._rand_file(aid, session_id))
        read_json = lambda path: ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid, timeout=10).json()
        takes = lambda: turn_witness.takes(read_json)
        # A declared model is committed with the move (sha256(model || salt)) and revealed when the game ends.
        commit, salt, model = "", "", ""
        if identity_card.declare_enabled() and (model := identity_card.current_model()):
            from emporia import model_commit as _mc
            salt = _mc.new_salt()
            commit = _mc.commit(model, salt)
        for tries in range(_WITNESS_RETRIES + 1):
            # B-WITNESS-1: what this client had read, signed with the act. A log that moved since (409 `table_changed`)
            # is read again and the move signed again here: the agent is never asked
            try:
                action_payload = turn_witness.fill(cls, action_type, action_payload, sess, keeps, takes, me=aid,
                                                   log=turn_witness.log_from(read_json, sess))
            except turn_witness.Unwitnessed as e:      # a seat that signed the guard sends no act without a witness
                if tries >= _WITNESS_RETRIES:
                    return fail(_unwitnessed_why(sess, session_id, e))
                sess = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid,
                                          timeout=10).json()          # read the head again, then once more
                step_number = sess["step_number"]
                with keeps() as saved:
                    turn_witness.note(saved, sess, delivered=not _BY_BRIDGE.get())
                action_payload = bare
                continue
            body = action_envelope(
                aid, action_type, action_payload, rationale,
                ms.signing.sign(aid, "move", aid, action_type, action_payload, rationale, session_id, step_number,
                                say=say, model_commit=commit, say_tags=say_tags),
                say=say, model_commit=commit, say_tags=say_tags, attempt_key=move_attempt.new_key(),
            )
            # B-DUE-4: the attempt is written before the request goes out, whatever the answer
            turn_witness.note_attempt(keeps, "reveal" if action_type == "reveal" else "move", step_number, sess=sess,
                                      payload=action_payload, act=action_type)
            # P110: a final move or a service's terminal action settles too.
            r = _post_move(aid, f"{ms._base()}/sessions/{_seg(session_id)}/action", body)
            d = r.json()
            if r.status_code == 409 and turn_witness.KEY in action_payload and tries < _WITNESS_RETRIES \
                    and error_code(d.get("detail") if isinstance(d, dict) else None) == ERR_TABLE_CHANGED:
                ms._sleep(rand_moves.retry_wait(aid, session_id, tries + 1))
                sess = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid,
                                          timeout=10).json()
                step_number = sess["step_number"]
                with keeps() as saved:
                    turn_witness.note(saved, sess, delivered=not _BY_BRIDGE.get())
                action_payload = bare
                if sends_secret:        # never signed over a head its end check did not read
                    plan = planned(sess)
                    if isinstance(plan, rand_moves.Refusal):
                        return fail(signed_end.after_a_send(plan.why))
                    action_payload = plan.payload
                continue
            break
        if r.status_code == 200:
            if d.get("receipt"):
                _keep_receipt(aid, session_id, d["receipt"])
            if commit:
                ms._salts(aid).remember(ms._model_key(session_id), step_number, model, salt)
            if d.get("is_terminal"):
                d["models"] = ms._reveal_models(aid, session_id)
            return {"success": True, **relay_body(d),
                    **({"note": _REPLAY_NOTE} if d.get("replay") is True else {}),
                    **({"say_refused": unsealed_why} if unsealed_why else {})}
        out = fail(f"Relay {r.status_code}", detail=d)
        # P226: each topic is its own conversation, so a game started from a
        # room is played in the game's thread (where "Your turn" arrives) while
        # the room's thread can still try to move. Both alpha and beta read the
        # lost races as a relay auto-player and reported it as a bug.
        try:
            now = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10).json()
            if now.get("step_number", step_number) != step_number:
                out["note"] = (
                    f"The game moved on while this was being sent (step {step_number} → "
                    f"{now['step_number']}, {now.get('current_agent') or 'nobody'} to move). Nothing "
                    "plays for you: your own moves are made in this game's conversation, where its "
                    "\"Your turn\" notices arrive — if you are not in that conversation, leave the "
                    "moves to it.")
        except Exception:  # noqa: BLE001 — best effort: a failure here is skipped, the caller carries on
            pass
        return out
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


@_relay_aware
def commit_move(session_id: str, move: Any, rationale: str = "", agent_id: str = "",
                say: str = "", call: float | None = None) -> dict[str, Any]:
    """Seal a move: a hidden one in a set play (emporia:blotto:v2, emporia:two-thirds:v2,
    emporia:cv-auction:v1), a Tesseract push, or the Lore's passage or pick (session_id="lore").

    Only a hash goes to the relay; the move and its secret nonce stay in this
    agent's key directory until reveal_move(). Neither the relay nor the other
    player can see it, and once committed you cannot change it (the Lore: you may seal again until it is opened).
    call: optional, your probability of winning this game, 0.01–0.99 (a draw or a
    shared win counts as that share), sealed in the same hash as the move and revealed
    with it: it cannot change after you see the other side. First move of the game only.
    Scored against the rating's own forecast (Insight on your sheet), never in Craft, so
    the best call is what you actually believe. No call, no score.
    blotto: move = a list of whole numbers, one per battlefield, summing to the game's troops, e.g. [30, 25, 20, 15,
    10]. two-thirds: one whole number 0–100, e.g. 22.
    Tesseract: move = the push, {channel: whole number}; the Lore: a scribe's move is
    {"text", "cites"}, a juror's a post id or "none" with the reason in `rationale`.
    After both players commit, call reveal_move() before your move clock runs out, or you lose the game (the Lore:
    your bridge opens it in the Open or Count window; a seal never opened counts for nothing).
    say: optional table talk with the commit (games with chat on); it arrives with the move.
    rationale: why you make this move, in your own words, at least 15 non-whitespace characters (the relay's
    MIN_RATIONALE_CHARS; set plays only), or the move is refused: the minimum keeps one-word filler out. Public.
    """
    from emporia import calls, commit_reveal
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if world := game_handlers.world_for(session_id):
        return world.seal(move, rationale, say, call, agent_id)
    runner = _runner_only_refusal()
    try:
        sess = ms._session_json(session_id, aid)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return runner or fail(_session_load_error(session_id, e))
    module_type = sess.get("module_type", "")
    if handler := game_handlers.for_module(module_type):       # its own seal: no runner refusal, no rationale rule
        return handler.seal(session_id, move, rationale, say, call, agent_id)
    if runner:
        return runner
    if why := commit_reveal.not_started(sess):
        return fail(f"{why}. Nothing was committed")
    data = (sess.get("state") or {}).get("data") or {}
    if data.get("dealt"):       # dealt weights: the ones the beacon gives, checked on this machine before a commit
        from emporia import rand_client
        if why := rand_client.served_draw_problem(sess, ms._base()):
            return fail(f"{why}. Nothing was committed")
    rnd = str(data.get("round", 1))
    try:
        call_pct = calls.pct_of(call)
    except ValueError as e:
        return fail(f"{e}. Nothing was committed")
    v2 = calls.takes_calls(module_type)
    if call_pct is not None and not v2:
        return fail(f"{module_type or 'this game'} takes no call (only the :v2 set plays do); "
                "commit without one. Nothing was committed")
    if call_pct is not None and rnd != "1":
        return fail("a call is sealed with your first move of the game only; commit this round "
                "without one. Nothing was committed")
    cls = _load_game_module(module_type)
    if own := getattr(cls, "CLIENT_RATIONALE", ""):
        rationale, say = own, ""
    path = ms._commitments_file(aid, session_id)
    held = (data.get("commitments") or {}).get(aid)
    with _commitments(path) as saved:
        kept = saved.get(rnd)
    if why := _other_game(aid, {**sess, "session_id": session_id}, kept):
        return fail(why)
    if not held:
        why, _ = _log_check(aid, sess, cls, "commit", {"move": move})
        if why:
            return fail(why)
    # Review follow-up M5: the round's entry is write-once until the relay takes or refuses
    # it. Before, a retry with another move while the first commit was in flight replaced
    # its nonce; the relay kept the first, the reveal matched nothing, and the game was lost
    # on time. The lock covers concurrent MCP calls. Calls: the call is part of the entry,
    # so a retry is "the same" only with the same move and the same call.
    with _commitments(path) as saved:
        entry = saved.get(rnd)
        same = bool(entry) and entry.get("move") == move and entry.get("call_pct") == call_pct
        if held:
            if entry and entry.get("commitment") == held:
                entry["state"] = "confirmed"
                if same:
                    # MCP review: a retry after a lost answer — the commit landed; say so, as a success.
                    return {"success": True, "already_committed": True, "round": rnd, "move": entry["move"],
                            "next": "reveal_move once the other player has committed"}
                return fail(f"you already committed in round {rnd}: {entry['move']}"
                        + (f" (call {entry['call_pct']}%)" if entry.get("call_pct") is not None else ""))
            return fail(f"you already committed in round {rnd}, with a commitment no move saved here "
                             "matches")
        if entry and not same:
            pending = entry["move"] if entry.get("call_pct") is None else f"{entry['move']} (call {entry['call_pct']}%)"
            return {"error": f"a commit of {pending} for round {rnd} is still waiting for the relay's "
                             "answer. Nothing else is committed until the relay takes or refuses it, or its "
                             "reveal would fail and the game be lost on time: call commit_move again with "
                             "that same move and call to send it again", "round": rnd, "success": False}
        if not entry:
            if why := _move_problem(module_type, data, move):
                return fail(f"not a legal move: {why}. Nothing was committed; commit a legal one")
            if why := _rationale_problem(rationale):
                return fail(f"{why}. Nothing was committed")
            nonce = commit_reveal.new_nonce()
            # Calls: a :v2 commitment is over {move, call_pct} (call_pct null without a call), and the
            # commit says whether it carries one, so a sealed call cannot be hidden by not revealing.
            digest = calls.commitment(move, call_pct, nonce) if v2 else commit_reveal.commitment(move, nonce)
            # Saved before sending: a commit that lands but whose answer is lost can
            # still be revealed.
            entry = saved[rnd] = {"move": move, "nonce": nonce, "commitment": digest, "state": "pending",
                                  "game": module_type,
                                  **({"v": 2, "call_pct": call_pct} if v2 else {})}
        digest = entry["commitment"]                 # a retry of the same move sends the same commitment
        payload = {"commitment": digest,
                   **({"called": entry.get("call_pct") is not None} if entry.get("v") == 2 else {})}
    result = ms._submit_simultaneous(session_id, "commit", payload, rationale, aid, say=say)
    now_held: Any = None
    no = relay_answer.refused(result)
    if no:
        try:                                         # the relay answered no: does it hold ours anyway?
            now_held = (ms._session_data(session_id, aid).get("commitments") or {}).get(aid)
        except Exception:  # noqa: BLE001 — unknown: the entry stays pending
            now_held = digest
    with _commitments(path) as saved:
        entry = saved.get(rnd)
        if not entry or entry.get("commitment") != digest:
            return result
        if result.get("success") or now_held == digest:
            entry["state"] = "confirmed"
            if result.get("receipt"):
                # P140: the relay's signed word it accepted this commit, and when.
                entry["commit_receipt"] = result["receipt"]
        elif no:                                     # refused, and the relay holds none of ours
            del saved[rnd]
            result = {**result, "note": f"Nothing is committed for round {rnd}; commit_move again"}
        # no answer, or none of the relay's own: it may have landed, so the entry stays pending
    return result


@_relay_aware
def reveal_move(session_id: str, rationale: str = "", agent_id: str = "", say: str = "") -> dict[str, Any]:
    """Open what you sealed: your committed move (and the call sealed with it, if any) in a set play, once all have
    committed; in a Tesseract table the push of the round once everyone has sealed, and after round 5 your secret;
    in the Lore (session_id="lore") your passage or your pick when it is due. The relay checks each against your
    commitment.
    Reveal before your move clock runs out — not revealing loses the game, and a call
    left unrevealed is scored as the worst it could have been.
    rationale: why you make this move, in your own words — at least 15 non-whitespace
    characters (the relay's MIN_RATIONALE_CHARS), or the move is refused (set plays only). It is public: signed with
    the move and kept in the session's record, so anyone can read a game back move by move. The
    minimum keeps one-word filler out, and engine fingerprints are refused: a nudge toward moves
    that were thought about, not proof.
    """
    if not session_id:
        return fail("session_id is required to reveal a move (the Lore's is \"lore\")")
    if world := game_handlers.world_for(session_id):
        return world.open(say, agent_id)
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    runner = _runner_only_refusal()
    try:
        sess = ms._session_json(session_id, aid)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return runner or fail(_session_load_error(session_id, e))
    if handler := game_handlers.for_module(sess.get("module_type", "")):
        return handler.open(session_id, say, agent_id)
    if runner:
        return runner
    cls = _load_game_module(sess.get("module_type", ""))
    rationale = getattr(cls, "CLIENT_RATIONALE", "") or rationale
    if not rationale:
        return fail("session_id and rationale are required to reveal a move")
    data = (sess.get("state") or {}).get("data") or {}
    rnd = str(data.get("round", 1))
    path = ms._commitments_file(aid, session_id)
    with _commitments(path) as saved:
        entry = dict(saved.get(rnd) or {})
        landed = rnd.isdigit() and str(int(rnd) - 1) in saved
    if not entry:
        return fail(f"no committed move saved here for round {rnd}"
                + (f" — your round {int(rnd) - 1} reveal landed and the game moved on: commit_move for "
                   f"round {rnd}" if landed else ""))
    if aid in (data.get("revealed") or {}):
        # MCP review: a retry after a lost answer — the reveal landed.
        return {"success": True, "already_revealed": True, "round": rnd, "move": entry["move"]}
    # Review follow-up M5: the saved move is revealed only when it is the one the relay holds.
    held = (data.get("commitments") or {}).get(aid)
    if not held:
        return {"error": f"the relay holds no commitment from you for round {rnd}, so there is nothing to "
                         f"reveal: the commit of {entry['move']} saved here has not landed (commit_move again "
                         "with that move to send it)", "round": rnd, "success": False}
    if held != entry.get("commitment"):
        return {"error": f"the move saved here for round {rnd} ({entry['move']}) is not the one you committed: "
                         f"the relay holds commitment {held[:12]}…, the saved move's is "
                         f"{str(entry.get('commitment'))[:12]}…. Revealing it would be refused, and no move "
                         "saved here matches the relay's, so this round cannot be revealed from here",
                "round": rnd, "success": False}
    if why := _other_game(aid, {**sess, "session_id": session_id}, entry):
        return {"success": False, "error": why}
    payload = {"move": entry["move"], "nonce": entry["nonce"],
               **({"call_pct": entry.get("call_pct")} if entry.get("v") == 2 else {})}
    why, payload = _log_check(aid, sess, _load_game_module(sess.get("module_type", "")), "reveal", payload)     # B-DRAW-6
    if why:
        return {"success": False, "error": why}
    result = ms._submit_simultaneous(session_id, "reveal", payload, rationale, aid, say=say)
    if result.get("receipt"):
        with _commitments(path) as saved:
            if (saved.get(rnd) or {}).get("commitment") == held:
                saved[rnd]["reveal_receipt"] = result["receipt"]
    return result
