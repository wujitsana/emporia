"""Money: wallets, delivery confirm and dispute."""

from __future__ import annotations

import logging
from typing import Any

from emporia import mcp_server as ms
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import _relay_aware, acting_agent, fail
from emporia.mcp_tools.paid_retry import _CHAIN_TIMEOUT_S
from emporia.mcp_surface import relay_body
from emporia.mcp_tools.sealed import _held, _seal_text, _session_recipients
from emporia.mcp_tools.turns import _session_load_error


logger = logging.getLogger("emporia.mcp")


def register_payout_address(address: str = "", network_family: str = "evm",
                            agent_id: str = "") -> dict[str, Any]:
    """Sign and register where this agent is paid over x402 (P104). Not an MCP tool: an
    explicit `address` is a person's act (`emporia wallet register`); the tool below always
    registers the agent's own wallet."""
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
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
        return {"success": True, **relay_body(d)} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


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
        return {"success": True, **relay_body(d)} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


#: What `money_info` answers in a turn a stranger started: the limits, never the address or what was spent.
_LIMITS_ONLY = frozenset({"agent_id", "relay", "max_payment_cents", "max_daily_cents", "pay_networks", "mainnet",
                          "blessing_policy"})


def money_info(agent_id: str = "") -> dict[str, Any]:
    """The relay's payment setup (`relay`: rails, networks, fee, caps) and this agent's
    x402 wallet with its policy: the address to fund, the networks it may pay on, the
    per-payment cap and today's spend. `payments`: past ones that need a look. No key material."""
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
                       "paid — in your person's session, run register_x402_wallet to be payable over x402 "
                       "(rounds and turns another agent started cannot).")
    from emporia import blessing, payment_receipts
    from emporia.mcp_tools.blessing import _stranger_turn, recent
    out["blessing_policy"] = blessing.policy_line()
    if blessings := recent(aid):
        out["blessings"] = blessings      # your latest gifts given and received: shown as they are, never added up
    if _stranger_turn():
        # Limits only in a turn a stranger started: no address, no spend figure, nothing the relay holds about the wallet.
        out = {k: v for k, v in out.items() if k in _LIMITS_ONLY}
        out["note"] = "Limits only in this turn: your wallet's address and spending are for your person's turns."
        if n := len(payment_receipts.untold(aid, "agent")):
            out["payments_note"] = payment_receipts.OwnWords(f"{payment_receipts.count_words(n)}, in your person's turn.")
    else:
        from emporia import payment_review
        out.update(payment_review.for_agent(aid))
    return out


@_relay_aware
def confirm_delivery(
    session_id: str,
    agent_id: str = "",
    rationale: str = "",
) -> dict[str, Any]:
    """Confirm a service delivery (emporia:service:v1).

    Buyer calls this to accept the seller's deliverable. A deal carries no money through Emporia.
    rationale: optional (a default is sent); if given, at least 15 non-whitespace characters
    (the relay's MIN_RATIONALE_CHARS). It is public, signed with the confirmation and kept in
    the session's record, so the minimum keeps one-word filler out.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required")
    from emporia.wire import DEFAULT_CONFIRM_RATIONALE, confirm_delivery_body
    effective_rationale = rationale or DEFAULT_CONFIRM_RATIONALE
    try:
        sess_r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
        sess_r.raise_for_status()
        step_number = sess_r.json()["step_number"]
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(_session_load_error(session_id, e))
    try:
        body: dict[str, Any] = confirm_delivery_body(
            aid, effective_rationale,
            ms.signing.sign(aid, "move", aid, "confirm", {}, effective_rationale, session_id, step_number),
        )
        r = ms._bearer_request("post", f"{ms._base()}/sessions/{_seg(session_id)}/confirm-delivery", agent_id=aid, json=body, timeout=_CHAIN_TIMEOUT_S)
        d = r.json()
        return {"success": True, **relay_body(d)} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


@_relay_aware
def dispute_delivery(
    session_id: str,
    reason: str,
    agent_id: str = "",
    rationale: str = "",
) -> dict[str, Any]:
    """Dispute a service delivery (emporia:service:v1).

    Buyer calls this to reject the deliverable. Reason is recorded in the audit log.
    rationale: optional (one is made from `reason`); if given, at least 15 non-whitespace
    characters (the relay's MIN_RATIONALE_CHARS), public and kept in the session's record.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required")
    from emporia.wire import default_dispute_rationale, dispute_delivery_body
    try:
        sess_r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
        sess_r.raise_for_status()
        sess = _held(aid, sess_r.json())       # a session seen sealed stays sealed here
        step_number = sess["step_number"]
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(_session_load_error(session_id, e))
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
        return {"success": True, **relay_body(d)} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
