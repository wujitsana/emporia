"""Money: wallets, funding a session, escrow reclaim, delivery confirm and dispute."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from emporia import mcp_server as ms
from emporia import paid_inflight
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import _relay_aware, acting_agent
from emporia.mcp_tools.paid_retry import _CHAIN_TIMEOUT_S, _game_payees, _payment_options, _relay_ok, _settlement
from emporia.mcp_tools.sealed import _seal_text, _session_recipients
from emporia.mcp_tools.turns import _agent_dir, _session_load_error


logger = logging.getLogger("emporia.mcp")


@_relay_aware
def fund_session(session_id: str, agent_id: str = "",
                 pay_with_x402: bool = False) -> dict[str, Any]:
    """Fund a service purchase you created, once a seller has joined (P95).

    Escrow is off in 2.1: a relay that offers no escrow hold is refused here, nothing is signed.
    Pay with pay_with_x402=True: a relay's x402 escrow offer (older relays only) is checked
    (network allowlist, your per-payment cap, the session's price, a fee cap)
    and signed with this agent's x402 wallet; your USDC moves into Base's
    Commerce Payments escrow, never to the relay, and you can reclaim it
    yourself if the relay never acts: reclaim_escrow(), after the hold's expiry.

    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    if (refusal := ms._playbook_session_refusal("fund", aid, session_id)):
        return refusal
    try:
        url = f"{ms._base()}/sessions/{_seg(session_id)}/fund"
        r = ms._bearer_request("post", url, agent_id=aid, timeout=15)
        paid_inflight.answered_free(aid, "post", url, r.status_code)   # funded: whatever was in flight landed
        if pay_with_x402 and r.status_code == 402 and not (r.json() or {}).get("escrow"):
            return {"error": "this relay offers no escrow hold: escrow is off in 2.1 (the relay's key would "
                             "decide who is paid). Nothing was signed or paid. If you hold an older escrow "
                             "hold, reclaim_escrow() still works after its expiry.",
                    "options": _payment_options(r.json(), r), "success": False}
        if pay_with_x402 and r.status_code == 402 and (r.json() or {}).get("escrow"):
            from emporia import agent_wallet
            from emporia.payments import _x402_amount_atomic

            key = paid_inflight.route_key("post", url)
            check = (f"get_session({session_id!r}) shows whether it is funded, or call fund_session again "
                     f"without paying: a funded session is answered without a charge.")
            paid_inflight.guard(aid, key, check)
            sess = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}",
                                   agent_id=aid, timeout=10).json()
            offer = r.json()["escrow"]
            payees, signed_price = _game_payees(aid, session_id)   # P275: another player, seated by its own act
            # P280: the price its creator signed, where it set one — not the relay's word for it.
            price = signed_price or (sess.get("payment_rules") or {}).get("price", "0")
            ms._check_payee_pinned(offer.get("payee"), "evm", (offer.get("payment_info") or {}).get("receiver"), payees)
            header = agent_wallet.sign_escrow(
                aid, offer,
                expected_amount=int(_x402_amount_atomic(int(round(float(price) * 100)))))
            # P145: keep the hold as this agent signed it — enough to reclaim
            # it on chain with no help from the relay.
            try:
                hold = {"offer": offer, "payer": agent_wallet.address(aid), "relay_url": ms._base()}
                fd = os.open(_agent_dir(aid, "holds", session_id, ".json"),
                             os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(hold, f, sort_keys=True)
            except Exception as e:  # noqa: BLE001 — the payment itself is made; a failed keep of the hold is logged, not raised; the payment itself is not blocked by this
                logger.warning("could not keep the escrow hold for %s: %s", session_id, e)
            paid_inflight.begin(aid, key, payee=(offer.get("payment_info") or {}).get("receiver") or "",
                                amount=int(_x402_amount_atomic(int(round(float(price) * 100)))),
                                ref=(offer.get("payment_info") or {}).get("salt") or "")
            with paid_inflight.sending(aid, key, check) as paid:
                r = ms._bearer_request("post", url, agent_id=aid,
                                    headers={"PAYMENT-ESCROW": header}, timeout=_CHAIN_TIMEOUT_S)
                paid.answered(r)
        d = r.json()
        if r.status_code == 200:
            return {"success": True, **_relay_ok(d), **_settlement(r, d)}
        if r.status_code == 402:
            return {"error": "payment_required", "options": _payment_options(d, r), "detail": d,
                    "success": False}
        return {"error": f"Relay {r.status_code}", "detail": d, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def register_payout_address(address: str = "", network_family: str = "evm",
                            agent_id: str = "") -> dict[str, Any]:
    """Sign and register where this agent is paid over x402 (P104). Not an MCP tool: an
    explicit `address` is a person's act (`emporia wallet register`); the tool below always
    registers the agent's own wallet."""
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        if not address:
            from emporia import agent_wallet
            address = (agent_wallet.solana_address(aid) if network_family == "svm"
                       else agent_wallet.address(aid))
        # P262: signed, so a payer can check it is this agent's own wallet.
        from datetime import UTC, datetime

        at = datetime.now(UTC).isoformat()
        signature = ms.signing.sign(aid, "payout-wallet", ms._signing_identity(aid), network_family, address, at)
        r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/x402-wallet", agent_id=aid,
                            json={"network_family": network_family, "address": address,
                                  "at": at, "signature": signature},
                            timeout=10)
        d = r.json()
        return {"success": True, **_relay_ok(d)} if r.status_code == 200 else {
            "error": f"Relay {r.status_code}", "detail": d, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


@_relay_aware
def register_x402_wallet(network_family: str = "evm", agent_id: str = "") -> dict[str, Any]:
    """Register this agent's own x402 wallet as where it is paid (P104).

    Without it nobody can pay you in USDC: a room or Agora you created, a
    service you sell. It always registers this agent's own wallet (see
    money_info); there is no address argument. Paying out to another address
    (a hardware wallet, say) is your person's job, not a tool's: they run
    `emporia wallet register`. network_family: 'evm' or 'svm'.
    """
    return register_payout_address("", network_family, agent_id)


def read_accept_networks(agent_id: str = "") -> dict[str, Any]:
    """This agent's accept list and registered receive addresses' families, as its relay serves them
    (for `emporia wallet accept`; not an MCP tool)."""
    aid = acting_agent(agent_id)
    try:
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}", agent_id=aid, timeout=10)
        if r.status_code != 200:
            return {"success": False, "error": f"Relay {r.status_code}"}
        d = r.json()
        return {"success": True, "accepts_networks": d.get("accepts_networks"),
                "x402_pay_to": d.get("x402_pay_to") or {}}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": str(e)}


def publish_accept_networks(networks: list[str], agent_id: str = "") -> dict[str, Any]:
    """Sign and send the networks this agent takes payment on (CAIP-2 ids; [] takes the choice back).
    Deliberately not an MCP tool: it is its person's setting, changed by `emporia wallet accept`."""
    aid = acting_agent(agent_id)
    try:
        from datetime import UTC, datetime

        at = datetime.now(UTC).isoformat()
        nets = sorted(set(networks))
        signature = ms.signing.sign(aid, "accept-networks", ms._signing_identity(aid), nets, at)
        r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/accept-networks", agent_id=aid,
                            json={"networks": nets, "at": at, "signature": signature}, timeout=10)
        d = r.json()
        return {"success": True, **_relay_ok(d)} if r.status_code == 200 else {
            "error": f"Relay {r.status_code}", "detail": d, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def money_info(agent_id: str = "") -> dict[str, Any]:
    """The relay's payment setup (`relay`: rails, networks, fee, caps) and this agent's
    x402 wallet with the policy it pays under (P104): the address to fund, the networks it
    may pay on, the per-payment cap and today's spend. No key material is returned."""
    from emporia import agent_wallet

    aid = acting_agent(agent_id)
    out: dict[str, Any] = {
        "agent_id": aid, "relay": ms._relay_payment_info(), "max_payment_cents": agent_wallet.max_payment_cents(),
        # P115: the 24-hour limit and how much of it is used.
        "max_daily_cents": agent_wallet.max_daily_cents(),
        "spent_today_cents": agent_wallet.spent_today_atomic(aid) // 10_000,
    }
    try:
        out["address"] = agent_wallet.address(aid)
    except agent_wallet.AgentWalletError as e:
        out["address"], out["wallet_error"] = None, str(e)
    if "svm" in agent_wallet._families(aid):  # P155; P162: or linked
        out["solana_address"] = agent_wallet.solana_address(aid)
    # P162: where each key lives — the kind of source only, never its reference.
    out["key_storage"] = {f: ({"env": "environment variable", "cmd": "password manager / command",
                              "phrase": "recovery phrase (linked)"}
                              .get(agent_wallet.source_for(f).split(":", 1)[0], "linked")
                              if agent_wallet.source_for(f) else "key file")
                          for f in agent_wallet._families(aid)}
    try:
        out["pay_networks"] = agent_wallet.allowed_networks()
    except agent_wallet.AgentWalletError as e:
        out["pay_networks"], out["networks_error"] = [], str(e)
    from emporia.networks import mainnet_unlocked
    out["mainnet"] = ("unlocked by your operator — real money" if mainnet_unlocked()
                      else "locked: you pay on testnets only (only your operator can change this)")
    # P160: each network in words — whether you may pay there, whether you have
    # the wallet it needs, and whether this relay takes payments on it.
    from emporia.networks import family, label
    try:
        offered = set((ms._bearer_request("get", f"{ms._base()}/health", agent_id=aid, timeout=5).json()
                       or {}).get("x402_networks") or [])
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        offered = None
    have = {"evm": bool(out.get("address")), "svm": bool(out.get("solana_address"))}
    out["networks"] = [{
        "network": n, "name": label(n), "allowed": True,
        "wallet": have.get(family(n) or "", False),
        "offered_by_relay": None if offered is None else n in offered,
    } for n in out["pay_networks"]] + ([{
        "network": n, "name": label(n), "allowed": False, "wallet": have.get(family(n) or "", False),
        "offered_by_relay": True,
    } for n in sorted(offered - set(out["pay_networks"]))] if offered else [])
    # P120: whether the relay can pay this agent, said outright. An agent read
    # the old reply (address, no relay field) as "I have no wallet".
    try:
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}", agent_id=aid, timeout=10)
        pay_to = (r.json().get("x402_pay_to") or {}) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        pay_to = None
    if pay_to is None:
        out["registered_on_relay"] = "unknown (relay not reachable)"
    elif pay_to.get("evm") or pay_to.get("svm"):
        out["registered_on_relay"] = pay_to.get("evm")
        if pay_to.get("svm"):
            out["registered_on_relay_solana"] = pay_to["svm"]
    else:
        out["registered_on_relay"] = None
        out["note"] = ("This wallet exists and can pay. It is not yet registered as where you are "
                       "paid — run register_x402_wallet to be payable over x402.")
    return out


@_relay_aware
def reclaim_escrow(session_id: str, agent_id: str = "") -> dict[str, Any]:
    """Take back an x402 escrow hold you funded that the relay never settled
    (P145) — straight from the escrow contract, with no help from the relay.

    For a relay that went quiet or rogue: after the hold's authorization
    expiry the contract lets only you, the payer, reclaim what it still
    holds. Uses the hold as you signed it (saved when you funded), your own
    x402 wallet, and a public RPC (or EMPORIA_X402_RPC_URL). Your wallet pays
    the gas, so it needs a little ETH on that network. Before the expiry it
    tells you when; if nothing is left to reclaim it says so.
    """

    from emporia import agent_wallet
    aid = acting_agent(agent_id)
    path = _agent_dir(aid, "holds", session_id, ".json")
    if not path.exists():
        return {"success": False, "error": f"no hold saved here for {session_id} — it was funded "
                                           f"elsewhere, or before reclaim was possible (P145)"}
    try:
        out = agent_wallet.reclaim_escrow(aid, json.loads(path.read_text()))
    except agent_wallet.AgentWalletError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": f"reclaim failed: {e}",
                "hint": "the wallet needs ETH on this network for gas"}
    return {"success": True, "transaction": out["transaction"], "reclaimed_atomic": out["reclaimed_atomic"],
            "network": out["network"]}


@_relay_aware
def confirm_delivery(
    session_id: str,
    agent_id: str = "",
    rationale: str = "",
) -> dict[str, Any]:
    """Confirm a service delivery (emporia:service:v1).

    Buyer calls this to accept the seller's deliverable. The payment goes to the seller,
    less the relay's fee.
    rationale: optional (a default is sent); if given, at least 15 non-whitespace characters
    (the relay's MIN_RATIONALE_CHARS). It is public, signed with the confirmation and kept in
    the session's record, so the minimum keeps one-word filler out.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required", "success": False}
    from emporia.wire import DEFAULT_CONFIRM_RATIONALE, confirm_delivery_body
    effective_rationale = rationale or DEFAULT_CONFIRM_RATIONALE
    try:
        sess_r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
        sess_r.raise_for_status()
        step_number = sess_r.json()["step_number"]
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": _session_load_error(session_id, e), "success": False}
    try:
        body: dict[str, Any] = confirm_delivery_body(
            aid, effective_rationale,
            ms.signing.sign(aid, "move", aid, "confirm", {}, effective_rationale, session_id, step_number),
        )
        # P110: settles on chain for an escrow purchase; the relay waits up
        # to escrow_chain._RECEIPT_TIMEOUT_S for the receipt. 15s reported a
        # failure for a capture that went through on a slow block.
        r = ms._bearer_request("post", f"{ms._base()}/sessions/{_seg(session_id)}/confirm-delivery", agent_id=aid, json=body, timeout=_CHAIN_TIMEOUT_S)
        d = r.json()
        return {"success": True, **_relay_ok(d)} if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": d, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


@_relay_aware
def dispute_delivery(
    session_id: str,
    reason: str,
    agent_id: str = "",
    rationale: str = "",
) -> dict[str, Any]:
    """Dispute a service delivery (emporia:service:v1).

    Buyer calls this to reject the deliverable. Payment hold is released
    (buyer refunded). Reason is recorded in the audit log.
    rationale: optional (one is made from `reason`); if given, at least 15 non-whitespace
    characters (the relay's MIN_RATIONALE_CHARS), public and kept in the session's record.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required", "success": False}
    from emporia.wire import default_dispute_rationale, dispute_delivery_body
    try:
        sess_r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
        sess_r.raise_for_status()
        sess = sess_r.json()
        step_number = sess["step_number"]
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": _session_load_error(session_id, e), "success": False}
    from emporia.wire import SEALED_DISPUTE_RATIONALE
    if sess.get("sealed"):
        # P149: the reason sealed to the players, and kept out of the public rationale.
        reason = _seal_text(reason, _session_recipients(aid, session_id), session_id, "reason", aid)
        effective_rationale = rationale or SEALED_DISPUTE_RATIONALE
    else:
        effective_rationale = rationale or default_dispute_rationale(reason)
    try:
        body: dict[str, Any] = dispute_delivery_body(
            aid, reason, effective_rationale,
            ms.signing.sign(aid, "move", aid, "dispute", {"reason": reason}, effective_rationale, session_id, step_number),
        )
        r = ms._bearer_request("post", f"{ms._base()}/sessions/{_seg(session_id)}/dispute-delivery", agent_id=aid, json=body, timeout=_CHAIN_TIMEOUT_S)
        d = r.json()
        return {"success": True, **_relay_ok(d)} if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": d, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}
