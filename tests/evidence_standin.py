"""Stand-ins for the tests of evidence from outside a relay (`test_log_days.py`, `test_field_stamp.py`): a relay whose
log has real Merkle roots and proofs and serves what `scripts/verify_field.py` and `scripts/verify_omens.py` read, and a
throwaway timestamping authority made with the `openssl` command. No network, no key on disk outside the test's folder."""
from __future__ import annotations

import base64
import copy
import hashlib
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import field, field_stamp, log_days, omens, rand, translog
from emporia import wire_recognition as W

RELAY = "relay-a"
DAY = "2026-11-26"


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


def beacon_sig(seed) -> bytes:
    return hashlib.sha512(f"evidence-beacon-{seed}".encode()).digest()[:48]


def round_t(day: str = DAY) -> float:
    return rand.round_time(omens.day_round(day))


class Relay:
    """A relay's public records as its routes serve them: a log (a list of records, hashed as the relay hashes them),
    a state signed at chosen sizes, field days, omens. `fork()` is a second history from the same key."""

    def __init__(self, priv=None):
        self.priv = priv or ed25519.Ed25519PrivateKey.generate()
        self.key = self.priv.public_key().public_bytes_raw().hex()
        self.log: list[dict] = []
        self.states: dict[int, dict] = {}
        self.rows: dict[str, dict] = {}
        self.omen_rows: dict[str, dict] = {}
        self.stamps: dict[str, dict] = {}

    def fork(self) -> Relay:
        other = Relay(self.priv)
        other.log, other.states = copy.deepcopy(self.log), copy.deepcopy(self.states)
        return other

    # the log
    def append(self, record: dict, at: float) -> int:
        self.log.append({**record, "logged_at": iso(at)})
        return len(self.log) - 1

    def leaves(self, size: int | None = None) -> list[bytes]:
        return [translog.leaf_hash(translog.canonical(r)) for r in self.log[:size]]

    def sign_state(self, at: float) -> dict:
        size = len(self.log)
        state = {"type": translog.STATE_TYPE, "relay_public_key": self.key, "size": size,
                 "root": translog.root(self.leaves()).hex(), "at": iso(at), "epoch": 1}
        state["signature"] = self.priv.sign(translog.state_bytes(state)).hex()
        return self.states.setdefault(size, state)

    def latest(self) -> dict:
        return self.states[max(self.states)]

    # a field day
    def intentions(self, day: str, sig: bytes, n: int, *, match: bool | None = None, seed: str = "") -> list[dict]:
        """`n` sealed intentions. `match` True: each one's nonce is tried until its bit meets the target `sig` gives
        (what only somebody who has the round's signature can do)."""
        made = []
        for i in range(n):
            k = 0
            while True:
                nonce = hashlib.sha256(f"{seed}:{day}:{i}:{k}".encode()).hexdigest()
                c = field.commitment(day, 1, nonce)
                if match is None or (field.target_of(sig, c) == 1) == match:
                    break
                k += 1
            made.append({"token": "u" + hashlib.sha256(f"{seed}{i}".encode()).hexdigest()[:10], "commitment": c,
                         "bit": 1, "nonce": nonce})
        return sorted(made, key=lambda m: m["commitment"])

    def batch(self, day: str, made: list[dict], at: float) -> None:
        for m in made:
            m["index"] = self.append({"kind": "field_commitment", "day": day, "token": m["token"],
                                      "commitment": m["commitment"]}, at)

    def tally(self, day: str, sig: bytes, made: list[dict], cut: int) -> dict:
        matches = sum(1 for m in made if m["bit"] == field.target_of(sig, m["commitment"]))
        body = W.signed_field_day_payload(RELAY, day, omens.day_round(day), sig.hex(), len(made), len(made), matches,
                                          field.FORMULA, cut)
        row = {"day": day, "round": omens.day_round(day), "beacon_sig": sig.hex(), "relay": RELAY,
               "formula": field.FORMULA, "cut": cut,
               "commitments": [{"token": m["token"], "commitment": m["commitment"], "log_index": m["index"]} for m in made],
               "openings": [{k: m[k] for k in ("token", "commitment", "bit", "nonce")} for m in made],
               "tally": {"body": body, "signature": self.priv.sign(W.relay_bytes(body)).hex()}}
        if day in self.stamps:
            row["stamp"] = self.stamps[day]
        self.rows[day] = row
        return row

    def honest_day(self, day: str = DAY, n: int = 6, *, posts: int = 5, sig: bytes | None = None) -> list[dict]:
        """Some posts during the day, the batch half a minute after the cutoff, a state signed with it."""
        sig = sig or beacon_sig(day)
        for i in range(posts):
            self.append({"kind": "post", "post_id": f"p{len(self.log)}", "is_deleted": False}, round_t(day) - 30_000 + i)
        self.sign_state(round_t(day) - 20_000)
        made = self.intentions(day, sig, n, seed="honest")
        self.batch(day, made, field.closes_at(day) + 30)
        self.sign_state(field.closes_at(day) + 31)
        self.tally(day, sig, made, len(self.log))
        return made

    def stamp(self, day: str, sign_request, when: float | None = None) -> dict:
        """Have the stand-in authority stamp the latest state for `day`, as `field_db.stamp_pass` does."""
        state = self.latest()
        digest, nonce = field_stamp.digest(RELAY, day, state["size"], state["root"]), field_stamp.new_nonce()
        answer = sign_request(field_stamp.request(digest, nonce))
        got = field_stamp.check(answer, digest, nonce, when if when is not None else datetime.now(UTC).timestamp())
        self.stamps[day] = {"service": "https://tsa.example/tsr", "size": state["size"], "root": state["root"],
                            "token": base64.b64encode(answer).decode(), "time": iso(got["time"])}
        if day in self.rows:
            self.rows[day]["stamp"] = self.stamps[day]
        return self.stamps[day]

    # what a keeper's bridge does
    def copy_now(self, day: str, kept_at: float, *, round_read: int | None = -1) -> dict:
        read = int((kept_at - rand.GENESIS) // rand.PERIOD_S) + 1 if round_read == -1 else round_read
        return log_days.record(day, self.latest(), kept_at, read)

    # the routes
    def get(self, path: str) -> dict:
        if path.startswith("/health"):
            return {"relay_id": RELAY, "relay_public_key": self.key}
        if path == "/log/state":
            return self.latest()
        if path.startswith("/log/state?size="):
            return self.states[int(path.split("size=")[1])]          # KeyError: no state signed at that size (a 404)
        if path.startswith("/omens/log-state"):
            return self.states[self.omen_rows[path.split("day=")[1]]["cut"]]
        if path == "/field":
            return {"start_day": min(self.rows) if self.rows else DAY}
        if path.startswith("/field/days"):
            after = path.split("after=")[1].split("&")[0] if "after=" in path else ""
            return {"days": [r for d, r in sorted(self.rows.items()) if d > after][:10], "next": None}
        if path.startswith("/omens/days"):
            return {"days": [r for _, r in sorted(self.omen_rows.items())], "next": None}
        if path.startswith("/log/entries?start="):
            start = int(path.split("start=")[1].split("&")[0])
            limit = int(path.split("limit=")[1].split("&")[0])
            return {"entries": [{"index": i, "record": r} for i, r in enumerate(self.log)][start:start + limit]}
        if path.startswith("/log/entries?ref="):
            ref = path.split("ref=")[1].split("&")[0]
            kind, _, ident = ref.partition(":")
            return {"entries": [{"index": i, "record": r} for i, r in enumerate(self.log)
                                if r.get("commitment" if kind == "field_commitment" else "post_id") == ident]}
        if path.startswith("/log/proof/inclusion"):
            index, size = (int(path.split(f"{k}=")[1].split("&")[0]) for k in ("index", "size"))
            if size not in self.states:
                raise KeyError(path)
            return {"index": index, "size": size,
                    "proof": [h.hex() for h in translog.inclusion_proof(index, self.leaves(size))]}
        raise AssertionError(path)


def kept_file(tmp_path: Path, relay_url: str, *records: dict, name: str = "log_days.json") -> Path:
    """A keeper's `log_days.json` holding these records."""
    path = tmp_path / name
    for r in records:
        assert log_days.add(path, relay_url, r)
    return path


# ── a throwaway timestamping authority ────────────────────────────────────────────────────────────────

HAVE_OPENSSL = shutil.which("openssl") is not None

_CNF = """
[ req ]
distinguished_name = dn
prompt = no
[ dn ]
CN = stand-in timestamping
[ ext ]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,timeStamping
[ ca_ext ]
basicConstraints = critical,CA:true
keyUsage = critical,keyCertSign
[ tsa ]
default_tsa = tsa1
[ tsa1 ]
dir = {d}
serial = {d}/serial
crypto_device = builtin
signer_cert = {d}/tsa.crt
certs = {d}/ca.pem
signer_key = {d}/tsa.key
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256
accuracy = secs:1
ordering = no
tsa_name = no
ess_cert_id_chain = no
ess_cert_id_alg = sha256
"""


def authority(folder: Path):
    """(sign(request DER) -> response DER, the authority's root certificate): a timestamping authority whose keys are
    made here, in `folder`, by the `openssl` command, and gone with it."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "cnf").write_text(_CNF.format(d=folder))
    (folder / "serial").write_text("01\n")

    def run(*args: str) -> None:
        subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=folder)
    new_key = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
    run("req", "-x509", *new_key, "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=stand-in root", "-days", "2",
        "-config", "cnf", "-extensions", "ca_ext")
    run("req", "-new", *new_key, "-keyout", "tsa.key", "-out", "tsa.csr", "-config", "cnf")
    run("x509", "-req", "-in", "tsa.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "tsa.crt",
        "-days", "2", "-extfile", "cnf", "-extensions", "ext")

    def sign(request: bytes) -> bytes:
        (folder / "q.tsq").write_bytes(request)
        run("ts", "-reply", "-config", "cnf", "-queryfile", "q.tsq", "-out", "r.tsr")
        return (folder / "r.tsr").read_bytes()
    return sign, folder / "ca.pem"


# ── an answer shaped as a timestamp, for a relay whose clock is not the real one ──────────────────────

def _der(tag: int, content: bytes) -> bytes:
    n = len(content)
    head = bytes([n]) if n < 0x80 else bytes([0x80 | len(n.to_bytes((n.bit_length() + 7) // 8, "big"))]) + \
        n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + head + content


def shaped_answer(request: bytes, when: float, *, status: int = 0) -> bytes:
    """A granted `TimeStampResp` over the digest and nonce of `request`, dated `when`, with no signature in it: what
    the relay reads of an answer (the relay leaves the signature to the verifier), at any time a test's clock says."""
    digest, nonce = request[24:56], request[58:66]
    gen = datetime.fromtimestamp(when, UTC).strftime("%Y%m%d%H%M%SZ").encode()
    imprint = _der(0x30, bytes.fromhex("300d06096086480165030402010500") + _der(0x04, digest))
    info = _der(0x30, _der(0x02, b"\x01") + _der(0x06, bytes.fromhex("2a03")) + imprint + _der(0x02, b"\x07")
                + _der(0x18, gen) + _der(0x02, nonce))
    encap = _der(0x30, _der(0x06, bytes.fromhex("2a864886f70d0109100104")) + _der(0xA0, _der(0x04, info)))
    signed = _der(0x30, _der(0x02, b"\x03") + _der(0x31, b"") + encap + _der(0x31, b""))
    token = _der(0x30, _der(0x06, bytes.fromhex("2a864886f70d010702")) + _der(0xA0, signed))
    return _der(0x30, _der(0x30, _der(0x02, bytes([status]))) + (token if status in (0, 1) else b""))
