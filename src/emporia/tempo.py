"""Tempo — stablecoin payments paid straight to the payee, verified on chain (P156).

MPP's Tempo `charge` method (paymentauth.org/draft-tempo-charge-00), in its
**push** mode: the payer broadcasts a TIP-20 `transferWithMemo` to the payee and
hands the relay the transaction hash; the relay reads the receipt. Nothing is
custodial — the money goes payer → payee, as with x402 `exact`.

Checked live on Tempo's Moderato testnet (chain 42431, 2026-10-24): a standard
EIP-1559 transaction signed by an ordinary EVM key is accepted, its fee is
paid in the stablecoin (no gas token), and the receipt carries a
`TransferWithMemo(from, to, amount, memo)` log with `to` and `memo` indexed.
So an agent's existing EVM wallet pays here unchanged.

The offer binds everything the relay will check — payer, resource, amount,
token, recipient, chain, expiry — under an HMAC keyed with the relay's own
secret, and the on-chain memo is derived from that binding. A hash can be
used once (the payments table's unique reference refuses a replay).

An offer runs out after 15 minutes, but a transfer made for it in time is still taken later: `verify` reads
the time of the block the transfer is in, and accepts it when that is within the offer. So a payer whose
receipt came late, or whose paid request was lost, hands the same transfer in again and is let in.

On the payer's side the transaction's hash is known from the signed bytes before anything is broadcast, so
the payer keeps what the relay is handed for it before the broadcast (`keeping`), every error from the broadcast on
carries it too (`.credential`), and the payer keeps it instead of paying again (`paid_inflight`).
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import hmac
from emporia.canonical import canonical_strict
import json
import os
import re
import secrets
import time
from typing import Any

import httpx

TRANSFER_WITH_MEMO_TOPIC = "0x57bc7354aa85aed339e000bccffabbc529466af35f0772c8f8ee1145927de7f0"
PUBLIC_RPC = {42431: "https://rpc.moderato.tempo.xyz", 4217: "https://rpc.tempo.xyz"}
OFFER_TTL_S = 15 * 60
HEADER = "PAYMENT-TEMPO"
_TX_HASH = re.compile(r"0x[0-9a-fA-F]{64}")
#: The longest hand-in a payer keeps. An offer that would make a longer one is not paid (`check_tempo_fields`).
MAX_CREDENTIAL = 32768
_KEEP: contextvars.ContextVar = contextvars.ContextVar("emporia_tempo_keep", default=None)


@contextlib.contextmanager
def keeping(keep):
    """Within this, `pay` calls `keep(credential, sent_by)` before it broadcasts; an error from it sends nothing."""
    token = _KEEP.set(keep)
    try:
        yield
    finally:
        _KEEP.reset(token)


def fits(offer: dict[str, Any]) -> bool:
    """Whether a transfer made for `offer` would have a hand-in its payer keeps."""
    return len(_credential(offer, "0x" + "0" * 64)) <= MAX_CREDENTIAL


def sender_of(value: Any) -> dict[str, Any] | None:
    """{"from", "nonce"} of a transfer when `value` is that shape, else None."""
    if not isinstance(value, dict):
        return None
    who, nonce = value.get("from"), value.get("nonce")
    if not isinstance(who, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", who) \
            or not isinstance(nonce, int) or isinstance(nonce, bool) or nonce < 0:
        return None
    return {"from": who, "nonce": nonce}


def signed_by(raw: str) -> dict[str, Any] | None:
    """The sender and nonce in a signed EIP-1559 transaction's own bytes, None for anything else. It is the account's
    one plain nonce (`eth_getTransactionCount`): `_prepare` signs no other kind."""
    try:
        from eth_account import Account
        from eth_account.typed_transactions import TypedTransaction
        from hexbytes import HexBytes
        data = HexBytes(raw)
        if data[0] != 2:
            return None
        return sender_of({"from": Account.recover_transaction(raw),
                          "nonce": TypedTransaction.from_bytes(data).as_dict()["nonce"]})
    except Exception:  # noqa: BLE001 - unread: the transfer is then ended by its receipt or its person only
        return None


#: The most a payer lets one transfer cost in fees (gas limit x max fee per gas, in the fee unit of
#: 18 decimals): $0.10. The fee comes from an RPC, which is not trusted to name it.
MAX_FEE_ATTO = 10**17


class TempoError(RuntimeError):
    """A Tempo payment could not be offered, made or verified; the message says why."""


class TempoNotSent(TempoError):
    """The payment failed before any transaction was broadcast: nothing can have been collected."""


class TempoFailed(TempoError):
    """The transfer was mined and failed on chain: it moved nothing, and there is nothing to hand in."""


def config() -> dict[str, Any] | None:
    """The relay's Tempo settings, or None when not fully configured:
    EMPORIA_TEMPO_NETWORK (CAIP-2, e.g. eip155:42431), EMPORIA_TEMPO_TOKEN (the
    TIP-20 stablecoin), EMPORIA_TEMPO_RPC_URL (default: Tempo's public RPC)."""
    network = os.getenv("EMPORIA_TEMPO_NETWORK", "").strip()
    token = os.getenv("EMPORIA_TEMPO_TOKEN", "").strip()
    if not network.startswith("eip155:") or not token:
        return None
    chain_id = int(network.split(":", 1)[1])
    rpc = os.getenv("EMPORIA_TEMPO_RPC_URL", "").strip() or PUBLIC_RPC.get(chain_id, "")
    if not rpc:
        return None
    return {"network": network, "chain_id": chain_id, "token": token.lower(), "rpc": rpc}


def offer_key(secret: bytes) -> bytes:
    """The key an offer is MAC'd with: the relay secret under its own domain label, so an offer's MAC
    is never a sign-in token's signature (which uses the secret itself) and the reverse."""
    return hmac.new(secret, b"emporia:tempo-offer:v1", hashlib.sha256).digest()


def _atomic(amount_cents: int) -> int:
    return amount_cents * 10_000    # TIP-20 stablecoins carry 6 decimals


def _binding(fields: dict[str, Any]) -> bytes:
    return canonical_strict(fields).encode()


def memo_for(fields: dict[str, Any]) -> str:
    """The bytes32 memo the transfer must carry: derived from the bound offer,
    so a transfer made for one offer can never satisfy another."""
    return "0x" + hashlib.sha256(b"emporia-tempo:" + _binding(fields)).hexdigest()


def build_offer(*, amount_cents: int, resource: str, recipient: str, payer_id: str,
                secret: bytes, cfg: dict[str, Any], now: int | None = None) -> dict[str, Any]:
    """The `tempo` part of a 402: MPP's charge request, plus the binding."""
    fields = {
        "id": secrets.token_hex(16), "payer": payer_id, "resource": resource,
        "amount": str(_atomic(amount_cents)), "currency": cfg["token"],
        "recipient": recipient.lower(), "chainId": cfg["chain_id"],
        "expires": (int(time.time()) if now is None else now) + OFFER_TTL_S,
    }
    mac = hmac.new(offer_key(secret), _binding(fields), hashlib.sha256).hexdigest()
    return {
        "method": "tempo", "intent": "charge", "network": cfg["network"], "binding": fields,
        "mac": mac,
        "request": {"amount": fields["amount"], "currency": fields["currency"],
                    "recipient": fields["recipient"],
                    "methodDetails": {"chainId": cfg["chain_id"], "memo": memo_for(fields),
                                      "supportedModes": ["push"]}},
        "pay": (f"Send a TIP-20 transferWithMemo of `amount` of `currency` to `recipient` with "
                f"`memo` on chain {cfg['chain_id']}, then retry with header {HEADER}: "
                f"base64(JSON {{offer, payload: {{type: 'hash', hash}}}})."),
    }


def _rpc(url: str, method: str, params: list) -> Any:
    from emporia.rpc_safe import describe
    try:
        r = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30)
        r.raise_for_status()
    except httpx.HTTPError as e:    # httpx's own text names the URL, which may carry a provider key
        raise TempoError(describe(e)) from None
    body = r.json()
    if "error" in body:
        raise TempoError(f"{method}: {body['error']}")
    return body.get("result")


def verify(credential: str, *, payer_id: str, resource: str, amount_cents: int,
           recipient: str, secret: bytes, cfg: dict[str, Any],
           now: int | None = None) -> str:
    """The transaction hash, once the receipt shows this exact payment."""
    try:
        sent = json.loads(base64.b64decode(credential, validate=True))
        offer, payload = sent["offer"], sent["payload"]
        fields = offer["binding"]
    except Exception as e:
        raise TempoError(f"{HEADER} must be base64(JSON {{offer, payload}})") from e
    mac = str(offer.get("mac", ""))
    if not mac.isascii() or not hmac.compare_digest(hmac.new(offer_key(secret), _binding(fields), hashlib.sha256).hexdigest(),
                                                    mac):
        raise TempoError("this offer was not issued by this relay, or was altered")
    expected = {"payer": payer_id, "resource": resource, "amount": str(_atomic(amount_cents)),
                "currency": cfg["token"], "recipient": recipient.lower(), "chainId": cfg["chain_id"]}
    for k, v in expected.items():
        if fields.get(k) != v:
            raise TempoError(f"this offer was for a different {k}")
    if payload.get("type") != "hash" or not str(payload.get("hash", "")).startswith("0x"):
        raise TempoError("only push mode is accepted: payload {type: 'hash', hash}")
    # An offer past its expiry is still good for a transfer that was mined within it (read below, from the
    # block's own time): the payer sent it in time, and only the receipt or the paid request came late.
    expired = (int(time.time()) if now is None else now) > int(fields["expires"])
    tx_hash = payload["hash"]
    receipt = _rpc(cfg["rpc"], "eth_getTransactionReceipt", [tx_hash])
    if not receipt:
        if expired:     # whatever is mined from here on is mined after the offer ran out
            raise TempoError("this offer expired; ask for a new one")
        raise TempoError(f"{tx_hash} has no receipt yet; retry once it is mined")
    if int(receipt.get("status", "0x0"), 16) != 1:
        raise TempoError(f"{tx_hash} failed on chain")
    want_to = "0x" + recipient.lower().removeprefix("0x").rjust(64, "0")
    memo = memo_for(fields)
    for log in receipt.get("logs", []):
        topics = [t.lower() for t in log.get("topics", [])]
        if (log.get("address", "").lower() == cfg["token"] and len(topics) == 4
                and topics[0] == TRANSFER_WITH_MEMO_TOPIC and topics[2] == want_to
                and topics[3] == memo and int(log.get("data", "0x0"), 16) >= int(expected["amount"])):
            if expired and not _mined_by(cfg["rpc"], receipt, int(fields["expires"])):
                raise TempoError("this offer expired before its transfer was mined; ask for a new one")
            return tx_hash
    raise TempoError(f"{tx_hash} carries no transferWithMemo of {expected['amount']} to "
                     f"{recipient} with this offer's memo")


def _mined_by(rpc: str, receipt: dict[str, Any], deadline: int) -> bool:
    """Whether the block this receipt is in was made at or before `deadline` (the offer's expiry), by the block's
    own timestamp as the relay's RPC gives it. A block that cannot be read, or has no time, is not in time."""
    block_hash = receipt.get("blockHash")
    if not block_hash:
        return False
    block = _rpc(rpc, "eth_getBlockByHash", [block_hash, False])
    try:
        return 0 < int(block["timestamp"], 16) <= deadline
    except (KeyError, TypeError, ValueError):
        return False


def pay(offer: dict[str, Any], private_key: str, *, rpc_url: str | None = None,
        wait_s: float = 60.0) -> str:
    """The payer's side: send the transferWithMemo the offer asks for, wait for
    it, and return the credential for the retry. The agent wallet applies its
    caps before calling this."""
    req = offer["request"]
    try:
        chain_id = int(req["methodDetails"]["chainId"])
    except (KeyError, TypeError, ValueError):
        raise TempoNotSent("the offer names no readable chain id") from None
    network = str(offer.get("network") or "")
    if network:       # S-3: the chain is the network's, never the request's own word
        try:
            net_chain = int(network.split(":", 1)[1])
        except (IndexError, ValueError):
            raise TempoNotSent(f"cannot read a chain id out of network {network!r}") from None
        if net_chain != chain_id:
            raise TempoNotSent(f"the offer is for {network} but asks to be signed for chain {chain_id}")
    if int(req["amount"]) <= 0:
        raise TempoNotSent("the amount must be more than zero")
    own_rpc = os.getenv("EMPORIA_TEMPO_RPC_URL", "") if (
        not network or os.getenv("EMPORIA_TEMPO_NETWORK", "").strip() == network) else ""
    url = rpc_url or own_rpc or PUBLIC_RPC.get(chain_id, "")
    if not url:
        raise TempoNotSent(f"no RPC for Tempo chain {chain_id}: set EMPORIA_TEMPO_RPC_URL")
    try:
        acct, tx = _prepare(offer, private_key, url, chain_id)
        raw = "0x" + bytes(acct.sign_transaction(tx)).hex()
    except TempoNotSent:
        raise
    except Exception as e:      # everything up to here happens before anything is broadcast
        from emporia.rpc_safe import describe
        raise TempoNotSent(describe(e)[:300]) from e
    return _send_and_wait(offer, url, raw, wait_s)


def _prepare(offer, private_key, url, chain_id):
    from eth_abi import encode
    from eth_utils import keccak, to_checksum_address

    req = offer["request"]
    from emporia.operator_signer import as_evm_signer
    acct = as_evm_signer(private_key)      # P293: a key here, or the signer's back end
    token = to_checksum_address(req["currency"])
    data = keccak(text="transferWithMemo(address,uint256,bytes32)")[:4] + encode(
        ["address", "uint256", "bytes32"],
        [to_checksum_address(req["recipient"]), int(req["amount"]),
         bytes.fromhex(req["methodDetails"]["memo"].removeprefix("0x"))])
    call = {"from": acct.address, "to": token, "data": "0x" + data.hex()}
    gas = int(_rpc(url, "eth_estimateGas", [call]), 16)
    base = int((_rpc(url, "eth_getBlockByNumber", ["latest", False]) or {}).get("baseFeePerGas", "0x0"), 16)
    tip = int(_rpc(url, "eth_maxPriorityFeePerGas", []), 16)
    tx = {"type": 2, "chainId": chain_id, "to": token, "value": 0, "data": "0x" + data.hex(),
          "gas": int(gas * 1.3), "maxFeePerGas": base * 2 + tip, "maxPriorityFeePerGas": tip,
          "nonce": int(_rpc(url, "eth_getTransactionCount", [acct.address, "pending"]), 16)}
    if tx["gas"] * tx["maxFeePerGas"] > MAX_FEE_ATTO:
        raise TempoNotSent(f"the RPC's fee for this transfer ({tx['gas'] * tx['maxFeePerGas']}) is above the "
                           f"ceiling this client allows ({MAX_FEE_ATTO}); not sent")
    return acct, tx


def _hash_of(raw: str) -> str:
    """The hash of a signed transaction, from its bytes: known before it is broadcast, whatever the RPC answers."""
    from eth_utils import keccak
    return "0x" + keccak(bytes.fromhex(raw.removeprefix("0x"))).hex()


def _send_and_wait(offer, url, raw, wait_s):
    """Broadcast `raw` and wait for its receipt. The payer keeps the hand-in first (`keeping`). From the broadcast on
    the transfer may be on chain, so every error carries `.credential` (the offer and the transaction's hash, from the
    signed bytes) and `.sent_by`: the payer keeps it and hands the same transfer in again, never a second one. The
    one exception is a transfer that failed on chain (TempoFailed, a receipt that says status 0): it moved nothing."""
    try:
        tx_hash = _hash_of(raw)
    except (ValueError, TypeError, AttributeError) as e:      # nothing has been broadcast yet
        raise TempoNotSent(f"the signed transaction could not be read ({type(e).__name__})") from None
    sent_by = signed_by(raw)
    if keep := _KEEP.get():
        try:
            keep(_credential(offer, tx_hash), sent_by)
        except Exception as e:      # noqa: BLE001 - what cannot be kept is not broadcast
            raise TempoNotSent(f"the transfer could not be recorded ({type(e).__name__}), so it was not sent") from None
    try:
        _rpc(url, "eth_sendRawTransaction", [raw])      # its answer names nothing: the hash is the signed bytes' own
        deadline = time.time() + wait_s
        trouble = ""
        while time.time() < deadline:
            try:
                receipt = _rpc(url, "eth_getTransactionReceipt", [tx_hash])
            except TempoError as e:     # one failed read says nothing about the transfer: keep waiting
                receipt, trouble = None, f" (the last read failed: {e})"
            if receipt:
                status = int(receipt["status"], 16)      # no status: not known, never "failed"
                if status == 0:
                    raise TempoFailed(f"the transfer {tx_hash} failed on chain")
                if status != 1:
                    raise TempoError(f"{tx_hash} has a receipt with an unknown status")
                return _credential(offer, tx_hash)
            time.sleep(1)
        raise TempoError(f"no receipt for {tx_hash} within {wait_s:.0f}s{trouble}")
    except TempoFailed:
        raise
    except Exception as e:
        from emporia.rpc_safe import describe
        err = e if isinstance(e, TempoError) else TempoError(describe(e)[:300])
        err.credential = _credential(offer, tx_hash)    # it may be mined, now or later: the payer keeps it
        err.sent_by = sent_by
        if err is e:
            raise
        raise err from None


def credential_is_for(offer: Any, credential: Any) -> bool:
    """Whether `credential` is a transfer's hand-in for this very `offer` (the same offer, a transaction hash):
    what a payer checks before it keeps one that its signer named."""
    try:
        if not isinstance(credential, str) or len(credential) > MAX_CREDENTIAL:
            return False
        sent = json.loads(base64.b64decode(credential, validate=True))
        payload = sent["payload"]
        return sent["offer"] == offer and payload["type"] == "hash" and bool(_TX_HASH.fullmatch(payload["hash"]))
    except Exception:  # noqa: BLE001 - anything unreadable is not a credential
        return False


def outcome(e: BaseException) -> dict[str, Any]:
    """What a failed `pay` says about the transfer, for whoever asked on the payer's behalf (the signer's answer):
    `sent` False when nothing was broadcast, else True. `failed` True: mined and failed on chain, the only way it is
    said; False with no `credential`: not known. `credential` (and `sent_by`): a transfer to hand in. A 2.1.3 signer
    says no `failed`, and `sent` with no `credential` for a failed one."""
    if isinstance(e, TempoNotSent):
        return {"sent": False}
    if isinstance(e, TempoFailed):
        return {"sent": True, "failed": True}
    credential, sent_by = getattr(e, "credential", ""), getattr(e, "sent_by", None)
    return {"sent": True, "failed": False, **({"credential": credential} if credential else {}),
            **({"sent_by": sent_by} if sent_by else {})}


def _credential(offer, tx_hash) -> str:
    return base64.b64encode(json.dumps(
        {"offer": offer, "payload": {"type": "hash", "hash": tx_hash}}).encode()).decode()
