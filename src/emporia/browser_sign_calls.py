"""What the browser page shows of the ERC-8004 call the person's wallet will send: `describe_call` decodes the exact
bytes (`register`, `setAgentURI`, `setAgentWallet`) for a person to read, and returns None for anything that is not
exactly a clean encoding of what it shows (the page then shows the raw call only). Pure; no network."""
from __future__ import annotations

import re
import time

_SEL_REGISTER = "f2c298be"           # register(string)                          (erc8004_register.SEL_REGISTER_URI)
_SEL_SET_URI = "0af28bd3"            # setAgentURI(uint256,string)                (erc8004_register.SEL_SET_AGENT_URI)
_SEL_SET_WALLET = "2d1ef5ae"         # setAgentWallet(uint256,address,uint256,bytes) (erc8004_wallet.SEL_SET_AGENT_WALLET)
_REG_SHOWN = {"name", "description", "services", "x402Support", "image", "type", "active", "registrations",
              "supportedTrust"}   # the keys the page shows, or the fixed ones it checks (see describe_call)
_PICTURE = re.compile(r"data:image/(?:svg\+xml|png);base64,[A-Za-z0-9+/=]+")


def _registration_rows(uri: str, raw: bytes) -> dict | None:
    """The rows, picture and sizes of a registration given as an on-chain URI (what `register` and `setAgentURI`
    carry), or None when it has more than the page can show honestly (the raw call only then)."""
    from emporia.erc8004_register import REG_TYPE, decode_data_uri
    doc = decode_data_uri(uri)
    if doc is None:
        return {"rows": [("Registration", "a link, not an on-chain file: " + uri[:200])], "image": None,
                "data_bytes": len(raw), "image_bytes": 0}
    services = doc.get("services") or []
    if not isinstance(services, list) or len(services) > 1:
        return None                 # a second service is not shown here: the raw call only
    svc = next((x for x in services if isinstance(x, dict)), {})
    if set(svc) - {"name", "endpoint", "stableId"}:
        return None
    image = doc.get("image") if isinstance(doc.get("image"), str) and _PICTURE.fullmatch(doc["image"]) else None
    extra = sorted(set(doc) - _REG_SHOWN)
    usual = {"type": REG_TYPE, "active": True, "registrations": [], "supportedTrust": []}
    extra += [k for k, v in usual.items() if k in doc and doc[k] != v and k not in extra]
    picture = ("below, stored on chain in this registration" if image
               else "present, but not a small embedded image: not shown here" if doc.get("image") else "none")
    rows = [("Name", str(doc.get("name") or "")), ("Description", str(doc.get("description") or "")),
            ("Profile", str(svc.get("endpoint") or "")), ("Stable id", str(svc.get("stableId") or "")),
            ("Accepts payments (x402)", "yes" if doc.get("x402Support") else "no"),
            ("Picture", picture),
            ("Also in the file (not shown here)", ", ".join(extra))]
    return {"rows": [(k, v) for k, v in rows if v], "image": image, "data_bytes": len(raw),
            "image_bytes": len(doc["image"].encode()) if isinstance(doc.get("image"), str) else 0}


def describe_call(tx: dict) -> dict | None:
    """The call the wallet will send, decoded from its own bytes for a person to read: `{"kind", "rows": [(label,
    value)], "image"}`, or None when it is not one of the two ERC-8004 calls this page sends, or when the bytes are not
    exactly what a clean encoding of the decoded values gives (extra words, loose padding: the page then shows the raw
    call only). Values are plain text; the page escapes them."""
    try:
        from eth_abi import decode, encode
        raw = bytes.fromhex(str(tx.get("data") or "").removeprefix("0x"))
    except (ImportError, ValueError):
        return None
    sel, body = raw[:4].hex(), raw[4:]
    try:
        if sel == _SEL_REGISTER:
            (uri,) = decode(["string"], body)
            if bytes.fromhex(sel) + encode(["string"], [uri]) != raw:
                return None
            shown = _registration_rows(uri, raw)
            return None if shown is None else {"kind": "register", **shown}
        if sel == _SEL_SET_URI:
            agent_id, uri = decode(["uint256", "string"], body)
            if bytes.fromhex(sel) + encode(["uint256", "string"], [agent_id, uri]) != raw:
                return None
            shown = _registration_rows(uri, raw)
            if shown is None:
                return None
            shown["rows"] = [("Identity", f"ERC-8004 agent #{agent_id}")] + shown["rows"] + [
                ("Unchanged", "who owns the identity, and every balance; no value is sent")]
            return {"kind": "set_uri", "agent_id": int(agent_id), **shown}
        if sel == _SEL_SET_WALLET:
            kinds = ["uint256", "address", "uint256", "bytes"]
            vals = decode(kinds, body)
            if bytes.fromhex(sel) + encode(kinds, list(vals)) != raw:
                return None
            agent_id, wallet, deadline, sig = vals
            until = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(deadline)))
            return {"kind": "set_wallet", "image": None, "rows": [
                ("Identity", f"ERC-8004 agent #{agent_id}"), ("Paid at (new agent wallet)", str(wallet)),
                ("Consent valid until", until),
                ("Consent", f"signed by that wallet ({len(sig)} bytes); the registry checks it"),
                ("Unchanged", "who owns the identity, and every balance")], "data_bytes": len(raw)}
    except Exception:  # noqa: BLE001 — undecodable bytes: show the raw call only, never a guess
        return None
    return None
