"""A public timestamp for a field day's log state (RFC 3161). Pure but for `ask`, which makes one HTTP request.

**Why.** The field counts a commitment only when it sits below a log state "dated at or before the round", and that
date is the relay's own word. After the day's batch is logged and its state signed, and before the day's round, the
relay therefore sends one SHA-256 digest that binds that state (`binding`: relay id, day, log size, log root) to a
public timestamping service and keeps the raw answer. The service signs the digest together with its own time, so
anyone can later check, offline, that this state existed before the round (`scripts/verify_field.py`, with `openssl`).

**What it does not prove.** It shows that this state existed before the round, not that it was the only one. A relay
can prepare several versions of a day before the round, have each one stamped, and later show the one that matched
best. Only a kept copy of the state that somebody else took before the round (`emporia.log_days`), or a public place where
every stamp is visible, closes that. The texts that point at a stamp say so.

**What is sent.** The 32-byte digest and a random nonce, in the fixed DER of a `TimeStampReq`, with a generic
User-Agent: no name, no relay address, no day, nothing about the operator or any agent. Only for a day with at least
one intention to count, on a relay whose transparency log is on. `EMPORIA_FIELD_TIMESTAMP` names the service (the
default is `DEFAULT_URL`, a free public one) or is `off`.

**What the relay checks.** The answer is hostile input: it is capped at `MAX_ANSWER` bytes and read with a few lines of
bounded DER walking (`read`), never a general parser. The relay checks that the request was granted, that the token is
over its own digest and nonce, and that the service's time is near its own. It does not check the service's signature
(that needs the service's certificate and is the verifier's job); an answer that fails a check is not kept.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from emporia.canonical import canonical_strict

SETTING = "EMPORIA_FIELD_TIMESTAMP"
DEFAULT_URL = "https://freetsa.org/tsr"
BINDING_TYPE = "emporia:field-stamp:v1"
#: The most bytes of an answer that are read (a token with the service's certificates is a few kilobytes).
MAX_ANSWER = 64 * 1024
TIMEOUT_S = 5.0
#: The answer's body, however slowly it arrives (`TIMEOUT_S` is per read, so a trickle would never reach it).
TOTAL_S = 20.0
USER_AGENT = "emporia"
#: The service's time may differ from this machine's by this much and still be kept.
MAX_SKEW_S = 300.0

_SHA256_ALG = bytes.fromhex("300d06096086480165030402010500")          # AlgorithmIdentifier: sha256, NULL
_OID_SIGNED_DATA = bytes.fromhex("2a864886f70d010702")                    # 1.2.840.113549.1.7.2
_OID_TST_INFO = bytes.fromhex("2a864886f70d0109100104")                   # 1.2.840.113549.1.9.16.1.4
_OID_SHA256 = bytes.fromhex("608648016503040201")


class Unreadable(ValueError):
    """The answer is not a granted timestamp over this digest, or cannot be read: said in plain words."""


def service(environ: Mapping[str, str] | None = None) -> str:
    """The service's URL, or "" when the setting is `off` (also 0, no, false). Unset: `DEFAULT_URL`. Anything that is
    not an http(s) URL reads as off: a typo never sends a digest somewhere unintended."""
    env = os.environ if environ is None else environ
    raw = str(env.get("EMPORIA_FIELD_TIMESTAMP", "") or "").strip()
    if not raw:
        return DEFAULT_URL
    if raw.lower() in ("off", "0", "no", "false"):
        return ""
    return raw if raw.startswith(("https://", "http://")) else ""


def binding(relay: str, day: str, size: int, root: str) -> dict[str, Any]:
    """What a stamp is over: this relay, this day, this log size and its root."""
    return {"type": BINDING_TYPE, "relay": relay, "day": day, "size": int(size), "root": root}


def digest(relay: str, day: str, size: int, root: str) -> bytes:
    body = binding(relay, day, size, root)
    return hashlib.sha256((body["type"] + "\n").encode() + canonical_strict(body).encode()).digest()


def new_nonce() -> int:
    """A positive 63-bit number: eight DER content bytes with the top bit clear."""
    return secrets.randbits(63) | (1 << 62)


def request(digest32: bytes, nonce: int) -> bytes:
    """The DER of a `TimeStampReq` (RFC 3161): version 1, the SHA-256 digest, a nonce, and "send your certificate"."""
    if len(digest32) != 32 or not 0 < nonce < 1 << 63:
        raise ValueError("a request is over a 32-byte digest and a positive 63-bit nonce")
    imprint = _SHA256_ALG + b"\x04\x20" + digest32
    body = b"\x02\x01\x01" + b"\x30" + bytes([len(imprint)]) + imprint + b"\x02\x08" + nonce.to_bytes(8, "big") \
        + b"\x01\x01\xff"
    return b"\x30" + bytes([len(body)]) + body


# ── reading the answer: a few bounded steps, no general parser ─────────────────────────────────────────

def _tlv(buf: bytes, pos: int, end: int) -> tuple[int, int, int]:
    """(tag, where the content starts, where it ends) of the element at `pos`, inside `buf[:end]`. Definite lengths
    of at most four bytes only; anything else, or an element that runs past `end`, is `Unreadable`."""
    if pos + 2 > end:
        raise Unreadable("the answer ends in the middle of an element")
    tag, first = buf[pos], buf[pos + 1]
    if tag & 0x1F == 0x1F:
        raise Unreadable("the answer uses a tag form a timestamp does not")
    start = pos + 2
    if first < 0x80:
        length = first
    else:
        n = first & 0x7F
        if not 1 <= n <= 4 or start + n > end:
            raise Unreadable("the answer has a length a timestamp does not")
        length = int.from_bytes(buf[start:start + n], "big")
        start += n
    if start + length > end:
        raise Unreadable("an element of the answer runs past its end")
    return tag, start, start + length


def _children(buf: bytes, start: int, end: int, most: int = 16) -> list[tuple[int, int, int]]:
    """The first `most` elements between `start` and `end`."""
    out, pos = [], start
    while pos < end and len(out) < most:
        tag, s, e = _tlv(buf, pos, end)
        out.append((tag, s, e))
        pos = e
    return out


def _want(kids: list[tuple[int, int, int]], i: int, tag: int, what: str) -> tuple[int, int]:
    if i >= len(kids) or kids[i][0] != tag:
        raise Unreadable(f"the answer has no {what} where a timestamp has one")
    return kids[i][1], kids[i][2]


def _time(text: bytes) -> float:
    """Unix time of a DER GeneralizedTime (`YYYYMMDDHHMMSS[.f]Z`)."""
    try:
        s = text.decode("ascii")
        if not s.endswith("Z") or len(s) < 15 or len(s) > 26:
            raise ValueError
        whole, _, frac = s[:-1].partition(".")
        t = datetime.strptime(whole, "%Y%m%d%H%M%S").replace(tzinfo=UTC).timestamp()
        return t + (float("0." + frac) if frac.isdigit() else 0.0)
    except (ValueError, UnicodeDecodeError):
        raise Unreadable("the answer's time is not written as a timestamp writes it") from None


def read(answer: bytes) -> dict[str, Any]:
    """`{"digest": hex, "nonce": int | None, "time": unix seconds}` of a granted `TimeStampResp`, or `Unreadable`.
    Reads only what it names: the status, then the token's signed content (version, policy, the digest, the serial
    number, the time and, when present, the nonce). The signature is not checked here."""
    if not isinstance(answer, bytes | bytearray) or not 0 < len(answer) <= MAX_ANSWER:
        raise Unreadable("the answer is empty or larger than a timestamp is")
    buf = bytes(answer)
    tag, s, e = _tlv(buf, 0, len(buf))
    if tag != 0x30:
        raise Unreadable("the answer is not a timestamp response")
    top = _children(buf, s, e, 2)
    ss, se = _want(top, 0, 0x30, "status")
    st = _children(buf, ss, se, 1)
    vs, ve = _want(st, 0, 0x02, "status number")
    if ve - vs != 1 or buf[vs] not in (0, 1):
        raise Unreadable("the service did not grant the timestamp")
    cs, ce = _want(top, 1, 0x30, "token")
    content = _children(buf, cs, ce, 2)
    os_, oe = _want(content, 0, 0x06, "content type")
    if buf[os_:oe] != _OID_SIGNED_DATA:
        raise Unreadable("the token is not signed data")
    xs, xe = _want(content, 1, 0xA0, "signed data")
    ds, de = _want(_children(buf, xs, xe, 1), 0, 0x30, "signed data")
    signed = _children(buf, ds, de, 3)
    es, ee = _want(signed, 2, 0x30, "signed content")
    encap = _children(buf, es, ee, 2)
    ts, te = _want(encap, 0, 0x06, "signed content type")
    if buf[ts:te] != _OID_TST_INFO:
        raise Unreadable("the token's signed content is not a timestamp")
    ws, we = _want(encap, 1, 0xA0, "signed content")
    ps, pe = _want(_children(buf, ws, we, 1), 0, 0x04, "signed content")
    is_, ie = _want(_children(buf, ps, pe, 1), 0, 0x30, "timestamp")
    info = _children(buf, is_, ie, 10)
    _want(info, 0, 0x02, "version")
    _want(info, 1, 0x06, "policy")
    ms, me = _want(info, 2, 0x30, "digest")
    imprint = _children(buf, ms, me, 2)
    als, ale = _want(imprint, 0, 0x30, "digest algorithm")
    alg = _children(buf, als, ale, 1)
    hs, he = _want(alg, 0, 0x06, "digest algorithm")
    if buf[hs:he] != _OID_SHA256:
        raise Unreadable("the token is not over a SHA-256 digest")
    gs, ge = _want(imprint, 1, 0x04, "digest")
    if ge - gs != 32:
        raise Unreadable("the token's digest is not 32 bytes")
    _want(info, 3, 0x02, "serial number")
    gts, gte = _want(info, 4, 0x18, "time")
    nonce = None
    for tag, a, b in info[5:]:
        if tag == 0x02:                               # accuracy is a SEQUENCE and ordering a BOOLEAN: the nonce is the INTEGER
            if b - a > 9:
                raise Unreadable("the token's nonce is longer than the one sent")
            nonce = int.from_bytes(buf[a:b], "big", signed=True)
            break
    return {"digest": buf[gs:ge].hex(), "nonce": nonce, "time": _time(buf[gts:gte])}


def check(answer: bytes, digest32: bytes, nonce: int, now: float) -> dict[str, Any]:
    """`read(answer)`, held to this request: the same digest, the same nonce, and a time within `MAX_SKEW_S` of
    `now` (this machine's time). `Unreadable` otherwise."""
    got = read(answer)
    if got["digest"] != digest32.hex():
        raise Unreadable("the token is over another digest than the one sent")
    if got["nonce"] != nonce:
        raise Unreadable("the token does not carry the nonce that was sent")
    if abs(got["time"] - now) > MAX_SKEW_S:
        raise Unreadable("the service's time is more than five minutes from this machine's")
    return got


def http_post(url: str, body: bytes) -> bytes:
    """One request to the service: at most `TIMEOUT_S` for a read and `TOTAL_S` for the body, at most `MAX_ANSWER` bytes read,
    no redirect followed."""
    import httpx
    until = time.monotonic() + TOTAL_S
    headers = {"Content-Type": "application/timestamp-query", "Accept": "application/timestamp-reply",
               "User-Agent": USER_AGENT}
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=False) as client, \
            client.stream("POST", url, content=body, headers=headers) as r:
        if r.status_code != 200:
            raise Unreadable(f"the service answered {r.status_code}")
        got = b""
        for chunk in r.iter_bytes():
            got += chunk
            if len(got) > MAX_ANSWER:
                raise Unreadable("the answer is larger than a timestamp is")
            if time.monotonic() > until:
                raise Unreadable(f"the service took longer than {int(TOTAL_S)} seconds")
        return got


def ask(url: str, digest32: bytes, nonce: int, now: float,
        post: Callable[[str, bytes], bytes] = http_post) -> tuple[str, float]:
    """(the raw answer as base64, the service's time) for one request, or `Unreadable` with the reason. Any failure
    of the request itself (no answer, a timeout, a refused connection) is `Unreadable` too: the caller records
    "no timestamp" and goes on."""
    try:
        answer = post(url, request(digest32, nonce))
    except Unreadable:
        raise
    except Exception as e:  # noqa: BLE001 - whatever the request raised, the day simply has no timestamp yet
        raise Unreadable(f"the service did not answer ({type(e).__name__})") from None
    got = check(answer, digest32, nonce, now)
    return base64.b64encode(answer).decode(), got["time"]
