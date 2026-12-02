"""Ending a game: abandon, and the settlement `_finish_session`. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import json
from typing import Any

from emporia import notices, operators
from emporia.game_kit.outcome import counted_winner
from emporia import relay_server as rs
from emporia.standing import is_practice_session
from emporia.module_sdk import (
    PRICE_PURCHASE,
    SessionState,
)


async def _abandon(s: dict[str, Any], reason: str, by: str | None = None) -> list[dict[str, Any]] | None:
    """End a session as abandoned and release every hold; None if it changed
    status meanwhile. Claimed, so an abandon racing a settle (or the sweep
    racing a participant) acts once — the route used to check, then write.

    Review pass 2 (gamify): `by`, a player who abandoned it, is written into the state's
    metadata (`abandoned_by`, public like the rest of the record). Standing used to blame
    whoever's turn it was, so a player could abandon on its opponent's turn and the opponent
    took the walk-away loss in Craft, the Trust penalty and a worst-case Insight call."""
    session_id = s["session_id"]
    if not rs.claim_session_status(session_id, s["status"], "abandoned"):
        return None
    _cancel_reminders(session_id)
    _forget_clock(session_id)
    try:
        notices.drop_watches(session_id)
    except Exception:  # noqa: BLE001 - a stale watch is harmless; the abandon must go on
        rs.logger.exception("drop_watches_failed", extra={"session_id": session_id})
    if by and by in (s.get("participants") or []):
        with rs.DB_LOCK, rs.get_db() as conn:
            row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            try:
                state = json.loads(row["state_json"]) if row else None
            except ValueError:
                state = None
            if isinstance(state, dict):
                state["metadata"] = {**(state.get("metadata") or {}), "abandoned_by": by}
                conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                             (json.dumps(state), session_id))
    payments = rs.get_session_payments(session_id)
    cancel_results = [await _release_hold(p) for p in payments if p.get("payment_intent_id")]
    event = {
        "type": "session_abandoned",
        "session_id": session_id,
        "reason": reason,
        "holds_released": len(cancel_results),
        "cancel_results": cancel_results,
    }
    await rs.broadcast_to_session(session_id, event)
    # As P92 did for a finished session: the session socket reaches only a
    # subscriber, so an agent on its own channel never heard its game ended.
    # Count only: cancel_results names every player's payment.
    for p in s["participants"]:
        await rs.broadcast_to_agent(p, {k: v for k, v in event.items() if k != "cancel_results"})
    return cancel_results


def _store_clock_end(session_id: str, state: SessionState, outcome: dict[str, Any]) -> dict[str, Any]:
    """A game the clock ended keeps ONE end: the state its result was computed on (beacon rounds filled in) and the
    result, kept in `metadata["clock_end"]` (read first by `is_terminal`). Never in `data`: a 2.1.0 client replays the
    signed moves and requires the replay to equal the stored `data`, so the relay adds nothing a move did not write
    (`pending` stays as the last move left it; the game's status says it is over). Returns the stored state."""
    meta = {**state.metadata, "clock_end": json.loads(json.dumps(outcome, default=str))}
    new = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                       metadata=meta).to_dict()
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?", (json.dumps(new), session_id))
    return new


async def _tell_players(s: dict[str, Any], terminal_event: dict[str, Any]) -> None:
    """Each player's own channel hears the end. A game Craft would count but two of its seats are one operator counted
    for no one: its players are told so, plain (additive fields; never on the shared copy, which would say who is whose)."""
    from emporia.routes.standing import _who
    from emporia.standing import counts_for_craft
    try:       # a failed read must not cost a player the frame of its own game's end: fall back to the plain one
        if counts_for_craft(s) and operators.shares_an_operator(s["participants"], _who()):
            terminal_event = {**terminal_event, "counted": False, "counted_note": operators.UNCOUNTED_NOTE}
    except Exception:  # noqa: BLE001
        rs.logger.exception("counted_note_failed", extra={"session_id": s.get("session_id")})
    for p in s["participants"]:
        await rs.broadcast_to_agent(p, terminal_event)


async def _finish_session(session_id: str, s: dict[str, Any], module, outcome) -> dict[str, Any] | None:
    """Settle a session that just ended and tell everyone (P112: shared by the
    action that ended it and the sweep that ends a timed-out one)."""
    _cancel_reminders(session_id)
    _forget_clock(session_id)
    if module.USES_RAND:     # the round the result came from stays with the game, and the result is logged
        await _persist_beacon(session_id, module)
    if module.USES_RAND or ((rs.load_session(session_id) or {}).get("state") or {}).get("data", {}).get("dealt"):
        _record_rand_result(session_id, outcome)
    module.on_finished(s, outcome)
    settlement_record: dict[str, Any] | None = None
    winner_id = counted_winner(outcome)
    if is_practice_session(s):      # a practice table counts toward nothing: no settlement row, so no win
        winner_id = None
    outcome_type = outcome.get("outcome_type", "won") if isinstance(outcome, dict) else "won"
    payments = rs.get_session_payments(session_id)
    pi_ids = [p["payment_intent_id"] for p in payments]
    total_cents = sum(p["amount_cents"] for p in payments)

    module_purchase = (
        module.PRICE_MODEL == PRICE_PURCHASE
        and bool(_price(s["payment_rules"])[0])
    )
    if module_purchase and winner_id and winner_id != s["participants"][1]:
        # A purchase pays only its seller. Any other winner is the buyer
        # getting their money back, whatever the module called it.
        outcome_type = "refund"
    if outcome_type in ("refund", "draw"):
        # Dispute, timeout, or a draw: cancel all authorized holds — no one
        # is charged. A draw used to reach neither branch (no winner, not a
        # "refund"), so it wrote no settlement row: holds sat until they
        # expired.
        cancel_results = [await _release_hold(p) for p in payments if p.get("payment_intent_id")]
        settlement_record = {
            "session_id": session_id,
            "winner_id": winner_id,
            "outcome_type": outcome_type,
            "status": "refunded",
            "cancel_results": cancel_results,
            "total_price_cents": total_cents,
            "platform_fee_cents": 0,
            "winner_payout_cents": 0,
            "payment_intent_ids": pi_ids,
            "transfer_id": None,
            "transfer_status": "refunded",
        }
        rs.record_settlement(settlement_record)
    elif winner_id:
        from emporia.payments import RAIL_X402
        if total_cents and module_purchase and any(p.get("rail") == RAIL_X402 for p in payments):
            # P99: an x402 escrow hold — capture on chain is the settlement.
            settlement_record = await _settle_escrow_purchase(
                session_id, winner_id, total_cents, payments,
            )
        else:
            # Free session: record outcome with zero financials.
            settlement_record = {
                "session_id": session_id,
                "winner_id": winner_id,
                "outcome_type": outcome_type,
                "total_price_cents": 0,
                "platform_fee_cents": 0,
                "winner_payout_cents": 0,
                "platform_fee_bps": __import__("emporia.fees", fromlist=["x"]).fee_bps(),
                "payment_intent_ids": [],
                "capture_results": [],
                "transfer_id": None,
                "transfer_status": "no_payment",
                "status": "settled",
            }
        rs.record_settlement(settlement_record)

    terminal_event: dict[str, Any] = {
        "type": "session_completed",
        "session_id": session_id,
        "module_type": s["module_type"],
        "outcome": outcome,
        "settlement": settlement_record,
        "visibility": ("public" if rs._session_visibility(s) == "public"
                       else "sealed" if rs.session_sealed(s) else "private"),
    }
    await rs.broadcast_to_session(session_id, terminal_event)
    if rs._session_visibility(s) == "public":
        await rs.broadcast_global(terminal_event)
    # P92: and to each participant's own channel. The session channel only
    # reaches an agent that subscribed to this session's socket; an agent
    # listening on its own channel (the Hermes platform adapter, or a later
    # inbox poll) never heard that its game ended.
    await _tell_players(s, terminal_event)
    try:    # the agents watching it, and the players' followers (a digest), hear of the end once
        await notices.on_game_finished(session_id, s, outcome)
    except Exception:  # noqa: BLE001 - a notice never fails the settlement it follows
        rs.logger.exception("game_finished_notice_failed", extra={"session_id": session_id})
    return settlement_record


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _forget_clock
from emporia.routes.sessions.create import _price
from emporia.routes.sessions.escrow import _release_hold, _settle_escrow_purchase
from emporia.routes.sessions.rand_commits import _persist_beacon, _record_rand_result
from emporia.routes.sessions.reminders import _cancel_reminders
