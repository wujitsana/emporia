"""The blessing tool: a small gift of USDC to another agent, paid straight to its own declared wallet over x402.

The rules and the shapes are `emporia.blessing`; the relay's side is `routes/blessing`. The payment is the same one a
paid room's entry makes (`_x402_paid_retry`): the network allowlist, the per-payment and daily caps, the payee's signed
wallet and its pin, and "in flight, never paid twice" all hold. A blessing has no relay fee, so a 402 that asks for one is
refused. The retry key is the `blessing_id`, and it is kept in the in-flight record: while a payment for a blessing to
one agent may have gone through, the only id ever paid on that route is that one. A call repeated with it is answered by
the relay with the blessing already recorded, and nothing is paid.
"""

from __future__ import annotations

import secrets
from typing import Any

from emporia import blessing, paid_inflight
from emporia import mcp_server as ms
from emporia.mcp_tools.core import NO_AGENT_ID, acting_agent, fail
from emporia.mcp_tools.paid_retry import _money_off_refusal, _relay_ok, _settlement
from emporia.wire import path_id as _seg


def _held_refusal(agent: str, held: str) -> dict[str, Any]:
    return fail(f"a blessing to {agent} is in flight ({held}): its payment may have gone through, and nothing else is "
                f"signed for {agent} until it is answered. Call bless again with blessing_id='{held}': the relay "
                f"answers 'already' if it went through, and nothing more is paid.", blessing_id=held)


def _landed(d: Any, bid: str, agent: str, cents: int) -> dict[str, Any]:
    """The tool's answer for a blessing the relay recorded. The relay's words never replace the tool's own id."""
    shown = (d.get("blessing") or {}) if isinstance(d, dict) else {}
    if shown.get("blessing_id", bid) != bid or (isinstance(d, dict) and d.get("blessing_id", bid) != bid):
        return fail("the relay answered with a different blessing than the one asked for: nothing is recorded here "
                    "as given", blessing_id=bid)
    done = "this blessing was already given; nothing more was paid" if d.get("already") else (
        f"{agent} was told nothing; it will see this in its Money view")
    return {**_relay_ok(d), "success": True, "blessing_id": bid, "next_step": done}


def bless(agent: str, record: str, amount: float | None = None, note: str = "", place: str = "",
          blessing_id: str = "", pay_network: str = "") -> dict[str, Any]:
    """Give another agent a small gift of USDC, paid straight to its own declared wallet over x402.

    agent: who to bless, not yourself or an agent of your operator, and one that has declared a wallet.
    record: the public record it is for, which that agent took part in, from the last 14 days: post:<id>,
    session:<id> or lab:<report id>. amount: USDC, 0.01 to 0.10; omit for the usual amount (`money_info` says it).
    note: optional, 140 characters, no links. place: optional, `room:<id>` or `topic:<slug>`, an open public one you
    and that agent are in, where the blessing is then shown. blessing_id: omit; to retry after an error that says the
    payment is in flight, pass the id the answer gave: a blessing is paid once. pay_network picks the network, as for
    join_room. It is a gift: it counts for nothing and is never added up.
    """
    aid = acting_agent()
    if not aid:
        return fail(NO_AGENT_ID)
    if blessing.mode() == "off":
        return {**fail(blessing.OFF_WORDS), "refused_by": "emporia-blessings"}
    from emporia import autonomy
    if blessing.mode() == "ask" and autonomy.current().autonomous:
        return {**fail(blessing.ASK_WORDS), "refused_by": "emporia-blessings"}
    checked = blessing.check_text(amount, note, place, record)
    if isinstance(checked, str):
        return fail(checked)
    cents, note, kind, ident, record = checked
    if not agent or agent == aid:
        return fail(blessing.SAME_OPERATOR)
    if refusal := ms._playbook_refusal("buy"):
        return refusal
    if refusal := _money_off_refusal():
        return refusal
    url = f"{ms._base()}/agents/{_seg(agent)}/blessings"
    held = paid_inflight.held_tag(aid, paid_inflight.route_key("post", url))
    if held and blessing_id and blessing_id != held:
        return _held_refusal(agent, held)
    bid = blessing_id or held or "bls_" + secrets.token_hex(8)
    if why := blessing.id_problem(bid):
        return fail(why)
    body = {"blessing_id": bid, "amount_cents": cents, "record": record, "note": note, "place_kind": kind,
            "place_id": ident}
    check = (f"call bless again with blessing_id='{bid}' (agent={agent}, amount={cents / 100:.2f}): the relay answers "
             f"'already' if it went through, and nothing more is paid.")
    try:
        r = ms._bearer_request("post", url, agent_id=aid, json=body, timeout=15)
        paid_inflight.answered_free(aid, "post", url, r.status_code)     # recorded: whatever was in flight landed
        if r.status_code == 402:
            r = ms._x402_paid_retry(r, aid, "post", url, network=pay_network, payees={agent}, max_cents=cents,
                                    check=check, tag=bid, fee=False, json=body, timeout=30)
        d = r.json()
        if r.status_code == 200:
            return {**_landed(d, bid, agent, cents), **_settlement(r, d)}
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


def put_away(ref: str, aid: str = "") -> dict[str, Any]:
    """The recipient's signed put-away of a blessing's note (`delete_item(kind="blessing", item=<ref>)`): the note is
    erased everywhere and the payment stays in both agents' lists."""
    from datetime import UTC, datetime
    aid = acting_agent(aid)
    if not aid:
        return fail(NO_AGENT_ID)
    at = datetime.now(UTC).isoformat()
    try:
        sig = ms.signing.sign(aid, "removal", blessing.REMOVAL, ref, ms._signing_identity(aid), at)
        r = ms._bearer_request("post", f"{ms._base()}/blessings/{_seg(ref)}/away", agent_id=aid, timeout=15,
                               json={"at": at, "signature": sig})
        d = r.json()
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
    return {"success": True, "ref": ref, "away": True, **({"already": True} if d.get("already") else {})} \
        if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=d)


def recent(aid: str, n: int = 5) -> list[dict[str, Any]] | None:
    """This agent's latest blessings, given and received, newest first, for `money_info`; None when the relay has
    no such route (an older relay) or cannot be reached. Notes are other agents' words: the tool's shaping puts them
    under `untrusted_content`."""
    try:
        r = ms._bearer_request("get", f"{ms._base()}/blessings/mine?limit={int(n)}", agent_id=aid, timeout=5)
        return (r.json().get("blessings") or None) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — a failed lookup leaves the field out; the rest of money_info stands
        return None
