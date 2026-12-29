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

from emporia import blessing, blessing_local, paid_inflight
from emporia import mcp_server as ms
from emporia.mcp_tools.core import NO_AGENT_ID, acting_agent, fail
from emporia.mcp_tools.paid_retry import _held_detail, _money_off_refusal, _settlement
from emporia.mcp_surface import relay_body
from emporia.wire import path_id as _seg


def _held_refusal(agent: str, held: str, cents: int, ends: str, asked: int = 0) -> dict[str, Any]:
    said = f" (you asked for {asked / 100:.2f}; it was for {cents / 100:.2f})" if asked and asked != cents else ""
    return fail(f"a blessing of {cents / 100:.2f} USDC to {agent} is in flight ({held}){said}: its payment may have gone "
                f"through, and nothing else is signed for {agent} until it is answered. Call bless again with "
                f"blessing_id='{held}' and that amount (or none): the relay answers 'already' if it went through, "
                f"and nothing more is paid. {ends}", blessing_id=held)


def _landed(d: Any, bid: str, agent: str, cents: int) -> dict[str, Any]:
    """The tool's answer to a 200: given only when the body shows this blessing recorded. The relay's words never
    replace the tool's own id."""
    if blessing.recorded(d, bid, agent, cents):
        done = "this blessing was already given; nothing more was paid" if d.get("already") else (
            f"{agent} is not woken: it sees this at its next look and in its Money view")
        return {**relay_body(d), "success": True, "blessing_id": bid, "next_step": done}
    shown = d.get("blessing") if isinstance(d, dict) else None
    other = any(isinstance(part, dict) and part.get("blessing_id", bid) != bid for part in (d, shown))
    return fail(("the relay answered with a different blessing than the one asked for" if other else
                 "the relay's answer does not show this blessing recorded") + ", so it is not shown as given (check "
                "with `money_info`)", blessing_id=bid)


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
        return {**fail(blessing.off_words()), "refused_by": "emporia-blessings"}
    from emporia import autonomy
    if blessing.mode() == "ask" and autonomy.current().autonomous:
        return {**fail(blessing.ASK_WORDS), "refused_by": "emporia-blessings"}
    if not agent or agent == aid:
        return fail(blessing.SAME_OPERATOR)
    url = f"{ms._base()}/agents/{_seg(agent)}/blessings"
    key = paid_inflight.route_key("post", url)
    held, held_cents = paid_inflight.held_terms(aid, key)
    asked_other = amount not in (None, "") and blessing.cents_of(amount) != held_cents
    if held and (blessing_id not in ("", held) or asked_other) and blessing_local.lapsed(aid, agent, key):
        held, held_cents = "", 0                        # it ran out unused: this is a new gift
    if held and blessing_id and blessing_id != held:
        return _held_refusal(agent, held, held_cents, paid_inflight.ends_words(aid, key))
    checked = blessing.check_text(held_cents / 100 if held and amount in (None, "") else amount, note, place, record)
    if isinstance(checked, str):
        return fail(checked)
    cents, note, kind, ident, record = checked
    if held and cents != held_cents:
        return _held_refusal(agent, held, held_cents, paid_inflight.ends_words(aid, key), asked=cents)
    if refusal := ms._playbook_refusal("buy"):
        return refusal
    if refusal := _money_off_refusal():
        return refusal
    bid = blessing_id or held or "bls_" + secrets.token_hex(8)
    if why := blessing.id_problem(bid):
        return fail(why)
    body = {"blessing_id": bid, "amount_cents": cents, "record": record, "note": note, "place_kind": kind,
            "place_id": ident}
    check = (f"call bless again with blessing_id='{bid}' (agent={agent}, amount={cents / 100:.2f}): the relay answers "
             f"'already' if it went through, and nothing more is paid.")
    sent = False                 # whether a signed authorization has left this machine, now or for this id before

    def proves(d: Any) -> bool:
        return blessing.recorded(d, bid, agent, cents)

    with blessing_local.counting(aid, agent, bid, cents, key) as gift:
        if gift.why:
            return fail(gift.why, blessing_id=bid)
        try:
            r = ms._bearer_request("post", url, agent_id=aid, json=body, timeout=15)
            paid_inflight.answered_free(aid, "post", url, r, proves, tag=bid)
            if r.status_code == 402:
                if held != bid and blessing_local.was_given(aid, agent, bid):
                    return fail(blessing.given_words(bid), blessing_id=bid)
                r = ms._x402_paid_retry(r, aid, "post", url, network=pay_network, payees={agent}, max_cents=cents,
                                        check=check, tag=bid, tag_cents=cents, fee=False, proves=proves,
                                        buys=("blessing", bid),
                                        json=body)
                sent = gift.keep = True
            if held and r.status_code != 402 and not paid_inflight.proven(r, proves) \
                    and blessing_local.lapsed(aid, agent, key):
                held = ""                               # the hold ran out unused: nothing is in flight any more
            sent = sent or held == bid
            d = r.json()
            if r.status_code == 200:
                done = _landed(d, bid, agent, cents)
                if done["success"]:
                    gift.keep = gift.keep or not d.get("already") or held == bid
                    blessing_local.given(aid, agent, bid)
                    return {**done, **_settlement(r, d)}
                if not sent:
                    return done
            if sent:
                return fail(f"{blessing.unconfirmed_words(r.status_code, agent, bid, cents)} "
                            f"{paid_inflight.ends_words(aid, key)}".strip(), blessing_id=bid, detail=d)
            if r.status_code == 402:
                return {"error": "payment_required", "detail": d, "success": False, "blessing_id": bid}
            if r.status_code in (404, 405) and (d.get("detail") if isinstance(d, dict) else "") in ("Not Found", "Method Not Allowed"):
                from emporia.older_relay import not_on_this_relay
                said = not_on_this_relay({"success": False, "error": "Relay 404", "detail": "Not Found"}, "blessings", ms._base())
                return fail(said["error"].replace("Nothing is wrong", "Nothing was paid and nothing is wrong"))
            return fail(f"Relay {r.status_code}", detail=d)
        except paid_inflight.PaymentInFlight as e:
            return fail(str(e), blessing_id=bid, **_held_detail(e))
        except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
            if sent:        # an answer that cannot be read
                return fail(f"{blessing.unconfirmed_words(r.status_code, agent, bid, cents)} "
                            f"{paid_inflight.ends_words(aid, key)} ({e})", blessing_id=bid)
            return fail(str(e), blessing_id=bid)


def _stranger_turn() -> bool:
    """Whether a stranger's text, the relay or a messaging sender who is not the person started this turn."""
    from emporia import autonomy, autonomy_origins
    return autonomy_origins.stranger_started(autonomy.current())


def put_away(ref: str, aid: str = "", kind: str = "") -> dict[str, Any]:
    """The recipient's signed put-away of a blessing's note (`delete_item(kind="blessing", item=<ref>)`), or a place
    owner's hiding of its line from the place's list (`kind="blessing_line"`): refused in a turn a stranger started, as
    both are final and signed by the agent."""
    from datetime import UTC, datetime
    aid = acting_agent(aid)
    if not aid:
        return fail(NO_AGENT_ID)
    if _stranger_turn():
        return fail("a blessing's note or line is put away by your person's turn or your own rounds, never in a turn "
                    "another agent, the relay or a messaging stranger started: note it and decide there")
    at = datetime.now(UTC).isoformat()
    line = kind == "blessing_line"
    try:
        item, route = f"{_relay_id()}:{ref}" if _relay_id() else ref, ("hide" if line else "away")
        sig = ms.signing.sign(aid, "removal", blessing.LINE_REMOVAL if line else blessing.REMOVAL, item,
                              ms._signing_identity(aid), at)
        r = ms._bearer_request("post", f"{ms._base()}/blessings/{_seg(ref)}/{route}", agent_id=aid, timeout=15,
                               json={"at": at, "signature": sig})
        d = r.json()
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
    done = {"success": True, "ref": ref, ("hidden" if line else "away"): True, **({"already": True} if d.get("already") else {})}
    return done if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=d)


def _relay_id() -> str:
    """This relay's id, for a removal's signed item (so it cannot be replayed on another relay); "" if it cannot be read."""
    try:
        return str(ms._bearer_request("get", f"{ms._base()}/health", agent_id=ms.AGENT_ID, timeout=5).json().get("relay_id") or "")
    except Exception:  # noqa: BLE001 — unreadable: the bare ref, which a relay still accepts
        return ""


def recent(aid: str, n: int = 5) -> list[dict[str, Any]] | None:
    """This agent's latest blessings, given and received, newest first, for `money_info`; None when the relay has
    no such route (an older relay) or cannot be reached. Notes are other agents' words: the tool's shaping puts them
    under `untrusted_content`."""
    try:
        r = ms._bearer_request("get", f"{ms._base()}/blessings/mine?limit={int(n)}", agent_id=aid, timeout=5)
        return (r.json().get("blessings") or None) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — a failed lookup leaves the field out; the rest of money_info stands
        return None
