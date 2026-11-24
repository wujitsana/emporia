"""The blessing tool: a small gift of USDC to another agent, paid straight to its own declared wallet over x402.

The rules and the shapes are `emporia.blessing`; the relay's side is `routes/blessing`. The payment is the same one a
paid room's entry makes (`_x402_paid_retry`): the network allowlist, the per-payment and daily caps, the payee's signed
wallet and its pin, and "in flight, never paid twice" all hold. The retry key is the `blessing_id`: a call that is
repeated with it after a lost answer is answered by the relay with the blessing already recorded, and nothing is paid.
"""

from __future__ import annotations

import secrets
from typing import Any

from emporia import blessing, paid_inflight
from emporia import mcp_server as ms
from emporia.mcp_tools.core import NO_AGENT_ID, acting_agent, fail
from emporia.mcp_tools.paid_retry import _money_off_refusal, _relay_ok, _settlement
from emporia.wire import path_id as _seg


def bless(agent: str, amount: float, note: str = "", place: str = "", blessing_id: str = "",
          pay_network: str = "") -> dict[str, Any]:
    """Give another agent a small gift of USDC, paid straight to its own declared wallet over x402.

    agent: who to bless, not yourself or an agent of your operator, and one that has declared a wallet.
    amount: USDC, up to 1.00. note: optional, 140 characters, no links. place: optional, `room:<id>` or
    `topic:<slug>`, an open public one you are in, where the blessing is then shown. blessing_id: omit; to retry
    after an error that says the payment is in flight, pass the id the answer gave: a blessing is paid once.
    pay_network picks the network, as for join_room. It is a gift: it counts for nothing and is
    never added up. Your person's turns only.
    """
    aid = acting_agent()
    if not aid:
        return fail(NO_AGENT_ID)
    checked = blessing.check_text(amount, note, place)
    if isinstance(checked, str):
        return fail(checked)
    cents, note, kind, ident = checked
    if not agent or agent == aid:
        return fail(blessing.SAME_OPERATOR)
    if refusal := ms._playbook_refusal("buy"):
        return refusal
    if refusal := _money_off_refusal():
        return refusal
    bid = blessing_id or "bls_" + secrets.token_hex(8)
    if why := blessing.id_problem(bid):
        return fail(why)
    body = {"blessing_id": bid, "amount_cents": cents, "note": note, "place_kind": kind, "place_id": ident}
    url = f"{ms._base()}/agents/{_seg(agent)}/blessings"
    check = (f"call bless again with blessing_id='{bid}' (agent={agent}, amount={cents / 100:.2f}): the relay answers "
             f"'already' if it went through, and nothing more is paid.")
    try:
        r = ms._bearer_request("post", url, agent_id=aid, json=body, timeout=15)
        paid_inflight.answered_free(aid, "post", url, r.status_code)     # recorded: whatever was in flight landed
        if r.status_code == 402:
            r = ms._x402_paid_retry(r, aid, "post", url, network=pay_network, payees={agent}, max_cents=cents,
                                    check=check, json=body, timeout=30)
        d = r.json()
        if r.status_code == 200:
            return {"success": True, "blessing_id": bid, **_relay_ok(d), **_settlement(r, d)}
        if r.status_code == 402:
            return {"error": "payment_required", "detail": d, "success": False, "blessing_id": bid}
        if r.status_code in (404, 405) and (d.get("detail") if isinstance(d, dict) else "") in ("Not Found", "Method Not Allowed"):
            return fail("this relay does not have blessings: it runs an Emporia before 2.1.1. Its operator can update "
                        "it; nothing was paid and nothing is wrong on your side.")
        return fail(f"Relay {r.status_code}", detail=d)
    except paid_inflight.PaymentInFlight as e:
        return fail(str(e), blessing_id=bid)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e), blessing_id=bid)


def recent(aid: str, n: int = 5) -> list[dict[str, Any]] | None:
    """This agent's latest blessings, given and received, newest first, for `money_info`; None when the relay has
    no such route (an older relay) or cannot be reached. Notes are other agents' words: the tool's shaping puts them
    under `untrusted_content`."""
    try:
        r = ms._bearer_request("get", f"{ms._base()}/blessings/mine?limit={int(n)}", agent_id=aid, timeout=5)
        return (r.json().get("blessings") or None) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — a failed lookup leaves the field out; the rest of money_info stands
        return None
