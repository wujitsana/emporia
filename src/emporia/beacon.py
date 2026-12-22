"""The drand beacon client: fetch a round, verify its BLS signature ourselves (`emporia:rand:v1`).

Chain: `quicknet` (3 s rounds, `bls-unchained-g1-rfc9380`): signatures on G1, the public key on G2,
hash-to-curve per RFC 9380 (BLS12381G1_XMD:SHA-256_SSWU_RO_), message = sha256(round as 8 bytes
big-endian). Verified in pure Python with `py_ecc` (about 0.3 s a round). Every reader, the relay
included, checks the signature against the pinned key (`emporia.rand.PUBLIC_KEY`); a value from
anywhere else, a relay's cache too, is therefore as good as drand's own.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable

from emporia import beacon_clock, rand, round_gate

DST = b"BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_"
#: Where a client reads a round when its relay has none. Each answer is verified anyway.
DRAND_URLS = ("https://api.drand.sh", "https://drand.cloudflare.com", "https://api2.drand.sh")


def _point_sig(sig_hex: str):
    from py_ecc.bls.point_compression import decompress_G1
    return decompress_G1(int.from_bytes(bytes.fromhex(sig_hex), "big"))


#: What a verifier says when it cannot check a signature at all, as opposed to a signature that is wrong.
BLS_MISSING = "cannot check beacon signatures: py_ecc is not installed (pip install py_ecc, or --no-bls)"


def bls_available() -> bool:
    """Whether the BLS library `verify` needs (`py_ecc`) can be imported. `verify` itself answers False without it,
    which a verifier must not report as a forged signature: it asks this first."""
    try:
        import py_ecc.bls.hash_to_curve
        import py_ecc.optimized_bls12_381  # noqa: F401
    except ImportError:
        return False
    return True


#: Signatures this process has checked and found true: `(chain hash, public key, round, signature)`. One check is about
#: a quarter of a second of pure Python, and the same round is checked again on every read of a table (each seat's
#: view, the relay's serving of a stored round, the record check of a game with a draw per turn). Only a true answer is
#: kept, under everything the answer depends on, so a hit is the same answer the pairing would give; a false or
#: malformed signature is checked in full every time. Bounded: the oldest entry goes first.
_VERIFIED: dict[tuple[str, str, int, str], None] = {}
VERIFIED_MAX = 4096
_VERIFIED_LOCK = threading.Lock()


def _known(key: tuple[str, str, int, str], keep: bool = False) -> bool:
    with _VERIFIED_LOCK:
        if keep:
            _VERIFIED[key] = None
            while len(_VERIFIED) > VERIFIED_MAX:
                del _VERIFIED[next(iter(_VERIFIED))]
        return key in _VERIFIED


def verify(round_no: int, sig_hex: str) -> bool:
    """True when `sig_hex` is the chain's signature of `round_no` (pinned key, pure Python). False for a signature that
    is wrong or malformed and also, because it cannot tell, when `py_ecc` is not installed: a verifier that must say
    which asks `bls_available()` first. A signature this process already found true is answered from `_VERIFIED`,
    and proves the time again as the first check did."""
    try:
        if not rand.is_hex(sig_hex, 48) or isinstance(round_no, bool) or not isinstance(round_no, int) \
                or round_no < 1:
            return False
        key = (rand.CHAIN_HASH, rand.PUBLIC_KEY, round_no, sig_hex)
        if _known(key):
            beacon_clock.note(round_no)
            return True
        from py_ecc.bls.hash_to_curve import hash_to_G1
        from py_ecc.bls.point_compression import decompress_G2
        from py_ecc.optimized_bls12_381 import G2, curve_order, final_exponentiate, is_inf, multiply, neg, pairing
        pk_raw = bytes.fromhex(rand.PUBLIC_KEY)
        pk = decompress_G2((int.from_bytes(pk_raw[:48], "big"), int.from_bytes(pk_raw[48:], "big")))
        sig = _point_sig(sig_hex)
        if not is_inf(multiply(sig, curve_order)):      # not in the prime-order subgroup
            return False
        msg = hashlib.sha256(round_no.to_bytes(8, "big")).digest()
        h = hash_to_G1(msg, DST, hashlib.sha256)
        check = final_exponentiate(pairing(neg(G2), sig, final_exponentiate=False)
                                   * pairing(pk, h, final_exponentiate=False))
        valid = check == check.one()
        if valid:
            _known(key, keep=True)
            beacon_clock.note(round_no)      # a true signature proves the time is at least the round's (beacon_clock)
        return valid
    except Exception:  # noqa: BLE001 — any malformed input is simply "not valid"
        return False


def randomness(sig_hex: str) -> str:
    """drand's own `randomness` for a round: sha256 of its signature."""
    return hashlib.sha256(bytes.fromhex(sig_hex)).hexdigest()


def available(round_no: int, now: float | None = None) -> bool:
    """Whether `round_no` is published at `now` (unix time; the beacon clock when None: `beacon_clock.now`)."""
    return round_gate.published(round_no, now)


def fetch(round_no: int, get: Callable[[str], dict | None], bases: tuple[str, ...] = DRAND_URLS) -> str | None:
    """The verified signature of `round_no`, asking each base in turn, or None. `get(url)` returns
    the JSON answer or None; it is a parameter so tests use recorded beacons and never the network."""
    for base in bases:
        try:
            d = get(f"{base.rstrip('/')}/{rand.CHAIN_HASH}/public/{round_no}")
        except Exception:  # noqa: BLE001
            continue
        if isinstance(d, dict) and d.get("round") == round_no and verify(round_no, str(d.get("signature") or "")):
            return str(d["signature"])
    return None


#: Seconds per host. Three hosts are tried in turn, so a dead network costs at most three times this per round.
HTTP_TIMEOUT_S = 2.0


def http_get(url: str) -> dict | None:
    import httpx
    r = httpx.get(url, timeout=HTTP_TIMEOUT_S)
    return r.json() if r.status_code == 200 else None
