"""The x402 `exact` scheme on Solana (SVM), the payer's side (P155).

Builds what the x402 v2 spec (`specs/schemes/exact/scheme_exact_svm.md`) asks a
client for: a versioned transaction, partially signed by the payer, carrying
exactly

    1. ComputeBudget SetComputeUnitLimit
    2. ComputeBudget SetComputeUnitPrice   (within the 5 lamports/CU ceiling)
    3. SPL Token TransferChecked           payer's ATA -> payTo's ATA, the exact amount
    4. Memo                                `extra.memo`, or a random 16-byte hex nonce

with the facilitator's `extra.feePayer` as fee payer — account 0, whose
signature slot is left empty for the facilitator, which may sign only to pay
fees. The payer's own signature is the only other one. Nothing else: no ATA
creation, no other programs.

Requires `solders` (Solana's own primitives); imported lazily so a relay or an
agent that never pays on Solana does not need it.
"""

from __future__ import annotations

import base64
import contextvars
import os
import re
import secrets
import struct
import time
from typing import Any

import httpx

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PXnBqCXEpPxuEb"
ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
COMPUTE_BUDGET_PROGRAM = "ComputeBudget111111111111111111111111111111"
MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"

#: Enough for one TransferChecked and a memo.
COMPUTE_UNIT_LIMIT = 20_000
#: In micro-lamports per CU; far under the spec's 5 lamports/CU ceiling.
COMPUTE_UNIT_PRICE = 1
#: Public RPCs by CAIP-2 network, for the recent blockhash when the
#: requirement does not hint one. EMPORIA_X402_SOLANA_RPC_URL overrides.
PUBLIC_RPC = {
    "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp": "https://api.mainnet-beta.solana.com",
    "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1": "https://api.devnet.solana.com",
}


#: A memo this client signs: plain, so a lookup by it cannot be fooled by the RPC's own "[len] a; [len] b" format.
MEMO_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: One Solana RPC URL serves every Solana network, so each URL is checked once against the network it is used for.
_GENESIS_CHECKED: set[tuple[str, str]] = set()
#: getSignaturesForAddress pages of 1000 read before a lookup gives up as unknown (never "not found").
MAX_LOOKUP_PAGES = 10
#: A payment is called gone only when the finalized chain is this many blocks past the last height its blockhash
#: was good for: the RPC behind one URL may be several nodes, and one can be behind the one that answered.
LAST_VALID_MARGIN = 150
#: The (slot, last valid block height) each signed blockhash was fetched with, so the in-flight record is made
#: from the very response the payment was signed against (see `anchor_for`). Small: only recent payments matter.
_ANCHORS: dict[str, tuple[int, int]] = {}


class SvmPayError(RuntimeError):
    """The requirement cannot be paid on Solana, and the message says why."""


def keypair_from_seed(seed: bytes):
    from solders.keypair import Keypair
    if len(seed) != 32:
        raise SvmPayError(f"a Solana key seed is 32 bytes, got {len(seed)}")
    return Keypair.from_seed(seed)


def address_of(seed: bytes) -> str:
    return str(keypair_from_seed(seed).pubkey())


def associated_token_account(owner: str, mint: str, token_program: str = TOKEN_PROGRAM) -> str:
    from solders.pubkey import Pubkey
    ata, _ = Pubkey.find_program_address(
        [bytes(Pubkey.from_string(owner)), bytes(Pubkey.from_string(token_program)),
         bytes(Pubkey.from_string(mint))],
        Pubkey.from_string(ASSOCIATED_TOKEN_PROGRAM))
    return str(ata)


#: When a look at the chain must be over (time.monotonic()), for the requests made within it; None: each has its own time.
READ_UNTIL: contextvars.ContextVar[float | None] = contextvars.ContextVar("emporia_svm_read_until", default=None)


def _post(url: str, method: str, params: list[Any], timeout: float) -> Any:
    from emporia.rpc_safe import describe
    if (until := READ_UNTIL.get()) is not None and (timeout := min(timeout, until - time.monotonic())) <= 0:
        raise SvmPayError("the chain read took too long")
    try:
        r = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=timeout)
        r.raise_for_status()
        body = r.json()
    except (httpx.HTTPError, ValueError) as e:    # httpx's own text names the URL, which may carry a provider key
        raise SvmPayError(describe(e)) from None
    if not isinstance(body, dict) or "result" not in body:
        raise SvmPayError(f"the RPC answered {method} with no result: {r.text[:200]}")
    return body["result"]


def rpc_call(network: str, method: str, params: list[Any], rpc_url: str | None = None, timeout: float = 15) -> Any:
    """One JSON-RPC call to this network's own RPC (`rpc_url`, else EMPORIA_X402_SOLANA_RPC_URL, else the public
    one), returning `result`. Raises SvmPayError, with no URL in its text: a provider key may be in it. The one
    configured URL serves every Solana network, so it is first checked to be this network's: a CAIP-2 Solana id
    is the first 32 characters of the network's genesis hash."""
    url = rpc_url or os.getenv("EMPORIA_X402_SOLANA_RPC_URL", "") or PUBLIC_RPC.get(network, "")
    if not url:
        raise SvmPayError(f"no RPC for {network}: set EMPORIA_X402_SOLANA_RPC_URL")
    if (url, network) not in _GENESIS_CHECKED:
        genesis = _post(url, "getGenesisHash", [], timeout)
        if not network.startswith("solana:") or not str(genesis).startswith(network.split(":", 1)[1]):
            where = ("EMPORIA_X402_SOLANA_RPC_URL" if not rpc_url and os.getenv("EMPORIA_X402_SOLANA_RPC_URL")
                     else "the Solana RPC")
            raise SvmPayError(f"refusing to use this RPC: {where} points at another Solana cluster than {network} "
                              f"(its genesis hash is not this network's). Nothing was signed or sent")
        _GENESIS_CHECKED.add((url, network))
    return _post(url, method, params, timeout)


def _recent_blockhash(network: str, extra: dict[str, Any], rpc_url: str | None) -> tuple[str, int, int]:
    """(blockhash, slot, last valid block height) of one getLatestBlockhash answer: the position on the chain
    the payment is signed at, which is what an interrupted payment is later judged against."""
    # S-5: a blockhash the relay hands over is not used: a Solana transaction names no cluster, so a hint
    # from another cluster would make this payment valid there. It comes from this network's own RPC.
    result = rpc_call(network, "getLatestBlockhash", [{"commitment": "confirmed"}], rpc_url)
    try:
        return (result["value"]["blockhash"], int(result["context"]["slot"]),
                int(result["value"]["lastValidBlockHeight"]))
    except (KeyError, TypeError, ValueError) as e:
        raise SvmPayError(f"the RPC returned no blockhash, slot or block height: {str(result)[:200]}") from e


def note_anchor(blockhash: str, slot: Any, last_valid: Any) -> None:
    """Remember the chain position a blockhash was signed at (here, or told by a signer that signed it)."""
    if not isinstance(blockhash, str) or not blockhash:
        raise ValueError("no blockhash")
    _ANCHORS[blockhash] = (int(slot), int(last_valid))
    while len(_ANCHORS) > 64:
        _ANCHORS.pop(next(iter(_ANCHORS)))


def anchor_of_header(header: str) -> dict[str, Any] | None:
    """{blockhash, slot, last_valid} of the Solana payment in a PAYMENT-SIGNATURE value, if this process signed it:
    what a signer hands back with its header so the agent's process can record the payment."""
    from emporia.payments import extract_x402_payload
    transaction = ((extract_x402_payload(header) or {}).get("payload") or {}).get("transaction") or ""
    blockhash = blockhash_of_transaction(transaction)
    anchor = anchor_for(blockhash or "")
    if not blockhash or anchor is None:
        return None
    return {"blockhash": blockhash, "slot": anchor[0], "last_valid": anchor[1]}


def anchor_for(blockhash: str) -> tuple[int, int] | None:
    """(slot, last valid block height) the payment with this blockhash was signed at, if this process signed it."""
    return _ANCHORS.get(blockhash)


def _account_exists(network: str, address: str, rpc_url: str | None) -> bool | None:
    """Whether a token account exists on the network: None when the RPC cannot say (the payment is then left
    to the blockhash call and the facilitator, which fail loudly on their own)."""
    try:
        result = rpc_call(network, "getAccountInfo", [address, {"encoding": "base64", "commitment": "confirmed"}],
                          rpc_url)
    except SvmPayError:
        return None
    return bool(isinstance(result, dict) and result.get("value"))


def build_payment_payload(requirement: dict[str, Any], seed: bytes, *,
                          resource: dict[str, Any] | None = None,
                          rpc_url: str | None = None) -> dict[str, Any]:
    """Sign one Solana requirement into an x402 v2 PaymentPayload."""
    from solders.hash import Hash
    from solders.instruction import AccountMeta, Instruction
    from solders.message import MessageV0, to_bytes_versioned
    from solders.pubkey import Pubkey
    from solders.signature import Signature
    from solders.transaction import VersionedTransaction

    extra = requirement.get("extra") or {}
    fee_payer, mint = extra.get("feePayer"), requirement.get("asset")
    pay_to, amount = requirement.get("payTo"), requirement.get("amount")
    if not fee_payer:
        raise SvmPayError("the requirement names no feePayer (extra.feePayer)")
    if not mint or not pay_to or amount is None:
        raise SvmPayError("the requirement is missing asset/payTo/amount")
    network = requirement.get("network") or ""
    try:
        if isinstance(amount, bool) or int(str(amount).strip()) <= 0 or not str(amount).strip().isdigit():
            raise ValueError
    except ValueError:
        raise SvmPayError(f"refusing to sign: the amount {str(amount)[:24]!r} is not a positive whole number") from None
    # S-5: only the network's own USDC mint is signed for (the person's EMPORIA_X402_ASSET_<NETWORK> may name
    # another), with 6 decimals, so the daily caps count dollars and the cluster is the one named.
    from emporia import networks as _networks
    for what, address in (("payee", pay_to), ("fee payer", fee_payer)):
        if not _networks.is_address("svm", address):
            raise SvmPayError(f"refusing to sign: the {what} the relay names, {str(address)[:48]!r}, is not an address")
    if not _networks.known_token(network, mint):
        raise SvmPayError(f"refusing to sign: the relay asked for mint {str(mint)[:48]!r} on {network}, which is "
                          f"not the USDC mint this client knows for that network")
    token_program = extra.get("tokenProgram") or TOKEN_PROGRAM
    if token_program not in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        raise SvmPayError(f"unexpected token program {token_program}")
    try:
        decimals = int(extra.get("decimals", 6))
    except (TypeError, ValueError):
        raise SvmPayError("extra.decimals is not a number") from None
    if decimals != 6:
        raise SvmPayError(f"refusing to sign: the token has {decimals} decimals, this client pays 6-decimal USDC only")
    memo = extra.get("memo") or secrets.token_hex(16)
    if not isinstance(memo, str) or not MEMO_RE.fullmatch(memo):
        raise SvmPayError("refusing to sign: extra.memo is not 1 to 64 letters, digits, '_' or '-'")

    # P293: a seed here, or the signer's back end (pubkey() and sign_message(), as a Keypair).
    keypair = keypair_from_seed(seed) if isinstance(seed, (bytes, bytearray)) else seed
    owner = keypair.pubkey()
    if str(owner) == fee_payer:
        raise SvmPayError("the fee payer must not be the payer")
    source = Pubkey.from_string(associated_token_account(str(owner), mint, token_program))
    dest = Pubkey.from_string(associated_token_account(pay_to, mint, token_program))
    instructions = [
        Instruction(Pubkey.from_string(COMPUTE_BUDGET_PROGRAM),
                    bytes([2]) + struct.pack("<I", COMPUTE_UNIT_LIMIT), []),
        Instruction(Pubkey.from_string(COMPUTE_BUDGET_PROGRAM),
                    bytes([3]) + struct.pack("<Q", COMPUTE_UNIT_PRICE), []),
        Instruction(Pubkey.from_string(token_program),
                    bytes([12]) + struct.pack("<Q", int(amount)) + bytes([decimals]),
                    [AccountMeta(source, is_signer=False, is_writable=True),
                     AccountMeta(Pubkey.from_string(mint), is_signer=False, is_writable=False),
                     AccountMeta(dest, is_signer=False, is_writable=True),
                     AccountMeta(owner, is_signer=True, is_writable=False)]),
        Instruction(Pubkey.from_string(MEMO_PROGRAM), memo.encode(), []),
    ]
    if _account_exists(network, str(dest), rpc_url) is False:
        raise SvmPayError(
            f"the payee has no USDC token account on {network}: {pay_to} has never received this token there, "
            f"and a payment cannot create the account. Nothing was signed. The payee must receive any amount of "
            f"it once (or create the account) before it can be paid")
    blockhash, slot, last_valid = _recent_blockhash(network, extra, rpc_url)
    note_anchor(blockhash, slot, last_valid)
    message = MessageV0.try_compile(Pubkey.from_string(fee_payer), instructions, [],
                                    Hash.from_string(blockhash))
    # Signature slots follow the message's signers: the fee payer first (left
    # empty for the facilitator), then the payer.
    signers = list(message.account_keys[:message.header.num_required_signatures])
    signatures = [keypair.sign_message(to_bytes_versioned(message)) if k == owner
                  else Signature.default() for k in signers]
    tx = VersionedTransaction.populate(message, signatures)
    payload: dict[str, Any] = {
        "x402Version": 2,
        "accepted": requirement,
        "payload": {"transaction": base64.b64encode(bytes(tx)).decode()},
    }
    if resource:
        payload["resource"] = resource
    return payload


def _transaction(transaction_b64: str):
    from solders.transaction import VersionedTransaction
    try:
        return VersionedTransaction.from_bytes(base64.b64decode(transaction_b64))
    except (ValueError, TypeError):
        return None


def memo_of_transaction(transaction_b64: str) -> str | None:
    """The text of the Memo instruction in a signed x402 transaction: the one thing in it that is this payment's
    own (a Solana payment has no nonce), so it is what an interrupted payment is looked up by."""
    tx = _transaction(transaction_b64)
    if tx is None:
        return None
    keys = tx.message.account_keys
    for ix in tx.message.instructions:
        if str(keys[ix.program_id_index]) == MEMO_PROGRAM:
            return bytes(ix.data).decode("utf-8", "replace")
    return None


def amount_of_transaction(transaction_b64: str) -> int | None:
    """What a signed x402 transaction moves, in atomic units: its one TransferChecked instruction. None when it has
    none, or more than one."""
    tx = _transaction(transaction_b64)
    if tx is None:
        return None
    keys = tx.message.account_keys
    found = [struct.unpack("<Q", bytes(ix.data)[1:9])[0] for ix in tx.message.instructions
             if str(keys[ix.program_id_index]) in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM)
             and len(bytes(ix.data)) == 10 and bytes(ix.data)[0] == 12]
    return found[0] if len(found) == 1 else None


def blockhash_of_transaction(transaction_b64: str) -> str | None:
    tx = _transaction(transaction_b64)
    return None if tx is None else str(tx.message.recent_blockhash)


def window_over(network: str, last_valid_height: int, rpc_url: str | None = None) -> tuple[bool, int]:
    """(whether the finalized chain is LAST_VALID_MARGIN blocks past `last_valid_height`, the finalized slot that
    answer was read at). A transaction whose blockhash expired can never land once that is true. The slot is
    given to the lookup as its minimum context, so the lookup is never read from a node behind this one."""
    epoch = rpc_call(network, "getEpochInfo", [{"commitment": "finalized"}], rpc_url)
    try:
        height, slot = int(epoch["blockHeight"]), int(epoch["absoluteSlot"])
    except (KeyError, TypeError, ValueError) as e:
        raise SvmPayError("the RPC returned no finalized block height") from e
    return height > int(last_valid_height) + LAST_VALID_MARGIN, slot


def chain_time(network: str, rpc_url: str | None = None) -> int:
    """The finalized chain's own time: the block time of its finalized slot."""
    slot = rpc_call(network, "getSlot", [{"commitment": "finalized"}], rpc_url)
    return int(rpc_call(network, "getBlockTime", [int(slot)], rpc_url))


class LookupIncomplete(SvmPayError):
    """A lookup read its pages and went no further: `cursor` is the last signature it read, to resume from."""

    def __init__(self, message: str, cursor: str | None = None):
        super().__init__(message)
        self.cursor = cursor


#: Transactions read one by one, when the RPC has no memo index (every row comes back with a null memo).
MAX_TRANSACTION_READS = 50


def _memo_in_transactions(network: str, memo: str, signatures: list[str], rpc_url: str | None) -> str | None:
    """The signature among `signatures` whose transaction carries the Memo instruction `memo`, else None. More
    than MAX_TRANSACTION_READS of them, or a transaction the RPC cannot return, is unknown (raises)."""
    if len(signatures) > MAX_TRANSACTION_READS:
        raise SvmPayError(f"the RPC gives no memos and {len(signatures)} transfers are in the window: cannot say")
    for signature in signatures:
        tx = rpc_call(network, "getTransaction", [signature, {"encoding": "jsonParsed", "commitment": "finalized",
                                                              "maxSupportedTransactionVersion": 0}], rpc_url)
        try:
            instructions = tx["transaction"]["message"]["instructions"]
        except (KeyError, TypeError) as e:
            raise SvmPayError("the RPC returned no transaction for a transfer in the window") from e
        if any(isinstance(i, dict) and i.get("program") == "spl-memo" and i.get("parsed") == memo for i in instructions):
            return signature
    return None


def find_payment(network: str, token_account: str, memo: str, min_slot: int, rpc_url: str | None = None,
                 context_slot: int | None = None, max_slot: int | None = None,
                 before: str | None = None) -> str | None:
    """The signature of a finalized, successful transfer into `token_account` that carries `memo` and sits in a
    slot from `min_slot` on, else None (which means not there: history was read back past `min_slot`, by a row from
    before it or by an empty page of a node that still keeps that slot).
    Anything the RPC leaves unclear raises SvmPayError, which a caller treats as unknown, never as not found: a
    non-list answer, a row with no slot, a row with no memo field at all, history longer than MAX_LOOKUP_PAGES
    pages of 1000 (LookupIncomplete, with the cursor to resume from). A row whose memo is null is an ordinary
    transfer without one and is skipped, unless no row has a memo at all (an RPC without a memo index): those rows
    are then read as transactions, a few at a time. The RPC returns each signature's memo as "[length] text",
    several joined by "; ". `context_slot`: the lookup must be read at or after this slot (minContextSlot), so a
    node behind the one that judged the window cannot answer. `max_slot`: rows above it are not looked at (the
    window was over there: nothing can have landed since). `before`: resume below this signature."""
    memoless: list[str] = []
    memos_seen = False
    for _ in range(MAX_LOOKUP_PAGES):
        options: dict[str, Any] = {"limit": 1000, "commitment": "finalized"}
        if before:
            options["before"] = before
        if context_slot is not None:
            options["minContextSlot"] = context_slot
        rows = rpc_call(network, "getSignaturesForAddress", [token_account, options], rpc_url)
        if not isinstance(rows, list):
            raise SvmPayError("the RPC returned no signature list")
        for row in rows:
            slot = row.get("slot") if isinstance(row, dict) else None
            if not isinstance(slot, int):
                raise SvmPayError("the RPC returned a signature with no slot")
            if slot < min_slot:
                return None if memos_seen else _memo_in_transactions(network, memo, memoless, rpc_url)
            if row.get("err") or (max_slot is not None and slot > max_slot):
                continue
            if "memo" not in row:
                raise SvmPayError("the RPC leaves the memo field out of its answer")
            if row["memo"] is None:
                memoless.append(str(row.get("signature") or ""))        # an ordinary transfer, or no memo index
                continue
            memos_seen = True
            if memo in re.sub(r"\[\d+\] ", "", str(row["memo"])).split("; "):
                return str(row.get("signature") or "")
        if not rows:
            # The end of what this node keeps, which is the end of the history only if it keeps the window's first slot.
            # (Behind a load balancer another node may answer this one: a public RPC's word, as every read here is.)
            first = rpc_call(network, "getFirstAvailableBlock", [], rpc_url)
            if not isinstance(first, int) or isinstance(first, bool) or first > min_slot:
                raise SvmPayError("the RPC no longer keeps the slots the payment could be in: it cannot say")
            return None if memos_seen else _memo_in_transactions(network, memo, memoless, rpc_url)
        before = rows[-1].get("signature")
    raise LookupIncomplete(f"more than {MAX_LOOKUP_PAGES * 1000} transfers since the payment: cannot say yet", before)
