"""An agent's side of replacing the picture inside its ERC-8004 registration (docs/protocol.md section 3.20 item 12).
Run as the agent (its own settings) by `emporia agent update-8004-image`; a person's act, so there is no agent tool.

The registry's `setAgentURI(uint256 agentId, string newURI)` (selector 0x0af28bd3, event `URIUpdated`; read off the
deployed Base Sepolia registry's code on 11-24) is sent by the token's OWNER. The new registration is the one already
on-chain with only `image` replaced by the agent's current generated picture (`erc8004_register.token_picture`).

* `build` reads the owner and the token's current `data:` registration, checks that it names this agent, makes the new
  one, and proves the call with an `eth_call` simulation and a gas estimate from the owner. It sends nothing.
* `quote` / `send` are the `--from-agent-wallet` case (the agent's own wallet is the owner): the same guards as
  `chain_wallet`, one transaction, `value` 0.
* `confirm` reads the receipt at the `safe` block (the registry's own `URIUpdated` log) and then `tokenURI` there: it
  must equal the registration that was sent.

It pays gas and nothing else: every call built here has `value` 0 (`_checked_call` refuses anything else).
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any

from emporia import chain_link, chain_register, erc8004, networks
from emporia import erc8004_register as reg
from emporia import erc8004_wallet as W
from emporia.chain_link import LinkError
from emporia.extras_hint import X402_HINT
from emporia.chain_read import ChainRevert, ChainUnknown

EXPLAIN = ("This replaces the picture inside the agent's ERC-8004 registration with the agent's current generated "
           "picture. Every other field stays exactly as it is on-chain. The identity's owner sends one call to the "
           "registry and pays its gas (test ETH); no value moves and ownership does not change.")


def _linked_id(caip2: str) -> str:
    """The agent's own proven 8004 link on this chain, from its card (the relay's `checked` ones), or a LinkError."""
    from emporia import erc8004_view
    from emporia import mcp_server as m
    profile = m._agent_profile(m.AGENT_ID) or {}
    ids = sorted({str(l.get("agent_id", "")) for l in erc8004_view.erc8004_links(profile.get("links"))
                  if l.get("status") == "checked" and erc8004_view._chain_of(l.get("agent_registry", "")) == caip2
                  and str(l.get("agent_id", "")).isdecimal()})
    if not ids:
        raise LinkError("this agent has no proven ERC-8004 link on that chain on its card: give --agent-id N")
    if len(ids) > 1:
        raise LinkError(f"this agent has several proven ERC-8004 links on that chain ({', '.join(ids)}): give --agent-id N")
    return ids[0]


def _read(reader: Any, registry: str, agent_id: int) -> tuple[str, str]:
    """(owner, current tokenURI) at the reader's block."""
    try:
        owner = W.decode_address(reader.call(registry, erc8004.SEL_OWNER_OF + agent_id.to_bytes(32, "big")))
        uri = reg.decode_token_uri(reader.call(registry, reg.token_uri_calldata(agent_id)))
    except ChainRevert:
        raise LinkError(f"ERC-8004 agent #{agent_id} does not exist in that registry (yet: a new mint is visible here "
                        "after the chain's safe block)") from None
    except ChainUnknown as e:
        raise LinkError(f"the chain could not be read ({e}); nothing changed") from None
    except Exception as e:  # noqa: BLE001 — a malformed answer is 'could not read', not a crash
        raise LinkError(f"the chain's answer was not understood ({type(e).__name__}); nothing changed") from None
    if owner == W.ZERO:
        raise LinkError(f"ERC-8004 agent #{agent_id} has no owner")
    return owner, uri


def _no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def _no_number(text: str) -> Any:
    raise ValueError(f"number {text!r} would not survive being written again")


def strict_registration(uri: str) -> dict[str, Any]:
    """The registration in an on-chain `data:` URI, read so that writing it again changes nothing but what we change:
    refused when a key repeats, a number is not an integer (or is NaN/Infinity), or a string cannot be encoded
    (a lone surrogate). Raises LinkError."""
    from urllib.parse import unquote
    for prefix in (reg.DATA_PREFIX, reg.UTF8_PREFIX, "data:application/json,"):
        if isinstance(uri, str) and uri.startswith(prefix) and len(uri) <= 4 * reg.MAX_URI_BYTES:
            try:
                body = uri[len(prefix):]
                raw = base64.b64decode(body, validate=True) if prefix == reg.DATA_PREFIX else unquote(body).encode()
                doc = json.loads(raw, object_pairs_hook=_no_dupes, parse_float=_no_number, parse_constant=_no_number)
                json.dumps(doc, ensure_ascii=False).encode()
            except (ValueError, TypeError, RecursionError) as e:       # UnicodeError is a ValueError
                raise LinkError(f"the registration on-chain cannot be rewritten without changing more than the picture "
                                f"({type(e).__name__}: {str(e)[:80]}); not touching it") from None
            if not isinstance(doc, dict):
                raise LinkError("the registration on-chain is not a JSON object; not touching it")
            return doc
    raise LinkError("the registration is not an on-chain data: registration (it points elsewhere); this command "
                    "only replaces the picture inside one")


def new_registration(old: dict[str, Any], image: str) -> dict[str, Any]:
    """`old` with only `image` replaced."""
    if not (isinstance(image, str) and image[:11].lower() == "data:image/" and len(image) <= 2048):
        raise LinkError("the picture must be a small on-chain data:image/ URI")
    return {**old, "image": image}


def _checked_call(registry: str, agent_id: int, uri: str) -> dict[str, Any]:
    """The one call this module builds: setAgentURI on the registry, `value` 0. Anything else is refused."""
    call = {"to": registry, "data": reg.set_uri_calldata(agent_id, uri), "value": 0}
    if call["value"] != 0 or not call["data"].startswith(reg.SEL_SET_AGENT_URI):
        raise LinkError("internal check: this command sends only setAgentURI with no value")
    return call


def build(chain: str, agent_id: Any = "", *, read: Any = None, stable: str | None = None, image: str | None = None,
          sender: str = "") -> dict[str, Any]:
    """Read on-chain, make the new registration, simulate the call from the owner (or `sender`, a test seam)."""
    if not erc8004.available():
        raise LinkError("these checks need eth-account (the x402 extra): " + X402_HINT)
    caip2 = chain_register._chain(chain)
    me, stable_id = chain_link._me(stable)
    aid = chain_link._agent_id(agent_id) if str(agent_id or "").strip() else _linked_id(caip2)
    registry = networks.ERC8004_REGISTRIES[caip2]
    reader = chain_register._reader(caip2, read, "safe")
    owner, old_uri = _read(reader, registry, int(aid))
    old = strict_registration(old_uri)
    if not reg.names_agent(old_uri, stable_id):
        raise LinkError(f"ERC-8004 #{aid}'s registration does not name this agent ({me}, stable id {stable_id[:12]}...): "
                        "not touching it")
    try:
        pic = image if image is not None else reg.token_picture(stable_id)
        new = new_registration(old, pic)
        new_uri = reg.data_uri(new)
    except reg.RegisterError as e:
        if "at most" in str(e):
            raise LinkError(f"the registration with the new picture is too large for this command (over "
                            f"{reg.MAX_URI_BYTES:,} bytes once written); nothing changed") from None
        raise LinkError(str(e)) from None
    except UnicodeError:
        raise LinkError("the registration holds text that cannot be written again; not touching it") from None
    out: dict[str, Any] = {"chain": caip2, "chain_label": networks.label(caip2), "chain_id": int(caip2.split(":", 1)[1]),
                           "registry": registry, "agent": me, "stable_id": stable_id, "agent_id": aid, "owner": owner,
                           "old_file": old, "new_file": new, "old_uri": old_uri, "new_uri": new_uri,
                           "already": old.get("image") == new.get("image"), "pending": False, "value": 0,
                           "id_from_card": not str(agent_id or "").strip(),
                           "form_changed": not old_uri.startswith(reg.DATA_PREFIX), "explain": EXPLAIN,
                           "selector": "0x" + reg.SEL_SET_AGENT_URI.hex(), "function": "setAgentURI(uint256,string)"}
    if out["already"]:
        return out
    try:
        # an unpinned eth_call at `latest` (the reader itself stays pinned at the safe block)
        latest_uri = reg.decode_token_uri(reader.simulate(registry, reg.token_uri_calldata(int(aid)), owner))
    except (ChainRevert, ChainUnknown, ValueError, TypeError):
        raise LinkError("the token's latest registration could not be read, so a pending update cannot be ruled out; "
                        "nothing changed. Try again") from None
    if latest_uri == new_uri:
        out["pending"] = True       # sent already, not yet at the safe block: sending again would be a second update
        return out
    call = _checked_call(registry, int(aid), new_uri)
    out["calldata"] = "0x" + call["data"].hex()
    out["calldata_digest"] = chain_register._digest(call["data"])
    try:
        who = sender or owner
        reader.simulate(registry, call["data"], who)
        out["gas_estimate"] = reader.estimate_gas(registry, call["data"], who)
    except ChainRevert as e:
        raise LinkError(f"the registry would refuse this call from the owner ({e}); nothing to send") from None
    except ChainUnknown as e:
        raise LinkError(f"the chain could not be asked ({e}); nothing changed") from None
    out["simulated"] = True
    return out


def quote(chain: str, agent_id: Any, max_gas: Any, *, read: Any = None, signer: Any = None,
          stable: str | None = None, image: str | None = None) -> dict[str, Any]:
    """`build` for the case the agent's own wallet is the owner (and so sends), plus the cost quote."""
    from emporia import chain_send
    wallet = signer or chain_register.own_wallet()
    out = build(chain, agent_id, read=read, stable=stable, image=image)
    if out["already"] or out["pending"]:
        return out
    if not W.same(out["owner"], wallet.address):
        raise LinkError(f"ERC-8004 agent #{out['agent_id']} is owned by {out['owner']}, not by this agent's wallet "
                        f"({wallet.address}): only the owner sends this. Use --browser, with the owner's wallet")
    out["wallet"] = wallet.address
    out["quote"] = chain_send.quote(chain_register._reader(out["chain"], read, "safe"), wallet.address, out["registry"],
                                    bytes.fromhex(out["calldata"][2:]), max_gas, chain_id=out["chain_id"])
    return out


def send(chain: str, agent_id: Any, max_gas: Any, expect_owner: str, expect_digest: str, confirmed: dict[str, Any], *, read: Any = None,
         signer: Any = None, stable: str | None = None, image: str | None = None) -> dict[str, Any]:
    """Quote again, refuse if the owner is not the one the person confirmed, send one transaction from the agent's own
    wallet with the gas limit and max fee the person confirmed. The answer is the hash; `confirm` takes it from there."""
    from emporia import chain_send
    chain_link.person_only("sending from the agent's own wallet", chain_link.agent_profile())
    wallet = signer or chain_register.own_wallet()
    q = quote(chain, agent_id, max_gas, read=read, signer=wallet, stable=stable, image=image)
    if q["already"] or q["pending"]:
        raise LinkError("the registration already carries this picture (or an update is waiting to be final): "
                        "nothing to send")
    pinned = chain_send.pin_to_confirmed(q["quote"], confirmed)
    if q["calldata_digest"] != expect_digest:
        raise LinkError("the registration on-chain or the picture changed since you confirmed it: nothing sent; run "
                        "the command again")
    if not W.same(q["owner"], expect_owner):
        raise LinkError("the identity's owner is not the wallet you confirmed: nothing sent; run the command again")
    call = _checked_call(q["registry"], int(q["agent_id"]), q["new_uri"])
    tx_hash = chain_send.send(chain_register._reader(q["chain"], read, "safe"), wallet, pinned, call["data"])
    return {"tx_hash": tx_hash, "wallet": wallet.address, "chain": q["chain"], "chain_label": q["chain_label"],
            "max_cost_wei": pinned["max_cost_wei"]}


def confirm(chain: str, agent_id: Any, tx_hash: str, expected_uri: str = "", *, read: Any = None,
            stable: str | None = None, image: str | None = None) -> dict[str, Any]:
    """The receipt at the `safe` block, then `tokenURI` there: it must equal `expected_uri`, the registration sent.
    With no `expected_uri` (`--tx`, a transaction sent earlier) the registration in the receipt must name this agent and
    carry its current picture, and still be the token's URI."""
    caip2 = chain_register._chain(chain)
    aid = chain_link._agent_id(agent_id)
    registry = networks.ERC8004_REGISTRIES[caip2]
    if why := reg.tx_problem(tx_hash):
        raise LinkError(why)
    tx_hash = tx_hash.strip().lower()
    reader = chain_register._reader(caip2, read, "safe")
    try:
        number = reader.block_number
        receipt = reader.receipt(tx_hash)
        if receipt is None:
            raise LinkError("that transaction is not mined yet (or the hash is wrong); try again in a minute")
        try:
            got = reg.uri_from_receipt(receipt, registry, tx_hash, int(aid))
        except reg.RegisterError as e:
            raise LinkError(str(e)) from None
        if got["block_number"] > number:
            raise LinkError(f"mined in block {got['block_number']}, but the chain's safe block is {number}, "
                            f"{got['block_number'] - number} blocks behind: run it again later")
        if reader.block_hash_at(got["block_number"]).lower() != got["block_hash"]:
            raise LinkError("the receipt's block is not the chain's block at that height: not trusting it")
        owner, uri_now = _read(reader, registry, int(aid))
    except ChainUnknown as e:
        raise LinkError(f"the chain could not be read ({e}); nothing changed") from None
    except LinkError:
        raise
    except Exception as e:  # noqa: BLE001
        raise LinkError(f"the chain's answer was not understood ({type(e).__name__}); nothing changed") from None
    if not expected_uri:
        _, stable_id = chain_link._me(stable)
        try:
            doc = strict_registration(got["agent_uri"])
            pic = image if image is not None else reg.token_picture(stable_id)
        except reg.RegisterError as e:
            raise LinkError(str(e)) from None
        if not reg.names_agent(got["agent_uri"], stable_id) or doc.get("image") != pic:
            raise LinkError("that transaction did not put this agent's current picture into a registration that names "
                            "it; not trusting it")
        expected_uri = got["agent_uri"]
    if uri_now != expected_uri or got["agent_uri"] != expected_uri:
        raise LinkError(f"the token's registration on-chain (block {number}) is not the one that was sent: check "
                        f"transaction {tx_hash} on the explorer before sending anything again")
    return {"chain": caip2, "chain_label": networks.label(caip2), "agent_id": aid, "tx": tx_hash, "owner": owner,
            "updated_by": got["updated_by"], "block_number": got["block_number"], "read_at_block": number,
            "read_at": int(time.time()), "matches": True}
