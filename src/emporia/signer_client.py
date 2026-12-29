"""An agent's side of the signer (P203): its wallet calls, sent to the service
that holds its keys. `EMPORIA_SIGNER_URL` is `unix:///path/signer.sock` or
`http://127.0.0.1:PORT`; `EMPORIA_SIGNER_TOKEN` says which agent asks."""

from __future__ import annotations

import os
import time

import httpx

from emporia import relay_answer

_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_TTL_S = 30
#: A Tempo call: the signer prepares the transfer, sends it and waits 60 s for its receipt before it answers.
_TEMPO_TIMEOUT_S = 150


def _detail(r: httpx.Response):
    """What a refusing answer says (see `relay_answer.error_detail`)."""
    return relay_answer.error_detail(r.headers.get("content-type", ""), r.text)


class Client:
    def __init__(self, url: str, token: str, agent_id: str):
        self.url, self.token, self.agent_id = url.strip(), token.strip(), agent_id.strip()

    @classmethod
    def from_env(cls) -> Client:
        return cls(os.getenv("EMPORIA_SIGNER_URL", ""), os.getenv("EMPORIA_SIGNER_TOKEN", ""),
                   os.getenv("EMPORIA_AGENT_ID", ""))

    def _http(self) -> httpx.Client:
        if self.url.startswith("unix://"):
            return httpx.Client(transport=httpx.HTTPTransport(uds=self.url.removeprefix("unix://")),
                                base_url="http://signer", timeout=60)
        return httpx.Client(base_url=self.url.rstrip("/"), timeout=60)

    def _headers(self) -> dict:
        return {"authorization": f"Bearer {self.token}", "x-emporia-agent": self.agent_id}

    def _fail(self, what: str, detail, maybe_sent: bool = False, credential: str = "", hold: bool = False,
              failed: bool = False, sent_by: dict | None = None) -> None:
        """`maybe_sent`: a payment the signer may have made before this failed (paid_inflight keeps its record).
        `credential`: what the relay is handed for a Tempo transfer the signer sent, when it said (the record keeps
        it, and a repeat hands it in). `hold`: it may have sent one and nothing says which, so the record is held
        until its person releases it. `failed`: the signer's word that it was mined and failed on chain. `sent_by`: the
        transfer's sender and nonce, when it said."""
        from emporia.agent_wallet import AgentWalletError
        msg = detail.get("error") if isinstance(detail, dict) else str(detail)
        err = AgentWalletError(f"the signer refused ({what}): {msg}")
        err.maybe_sent, err.credential, err.hold = maybe_sent, credential, hold
        err.failed, err.sent_by = failed, sent_by
        raise err

    def _tempo_fail(self, r: httpx.Response, offer) -> None:
        """A Tempo call the signer did not answer with a header. 401, 403 and 409 are its refusals before anything
        is broadcast. Any other answer comes from the paying itself, and says what became of the transfer:
        `sent: false` (nothing went out), `failed: true` (mined and failed on chain), or a `credential` (the transfer
        to hand in). A 2.1.3 signer has no `failed`: its failed transfer is `sent: true` with no `credential` key at
        all. Anything else, a credential that is not for this offer included, is unknown: held."""
        from emporia import tempo
        detail = _detail(r)
        if r.status_code in (401, 403, 409):
            self._fail("tempo", detail)
        said = detail if isinstance(detail, dict) else {}
        if said.get("sent") is False:
            self._fail("tempo", detail)
        if said.get("failed") is True or (said.get("sent") is True and "failed" not in said and "credential" not in said):
            self._fail("tempo", detail, maybe_sent=True, failed=True)
        credential = said.get("credential")
        credential = credential if tempo.credential_is_for(offer, credential) else ""
        self._fail("tempo", detail, maybe_sent=True, credential=credential, hold=not credential,
                   sent_by=tempo.sender_of(said.get("sent_by")) if credential else None)

    def health(self) -> dict:
        with self._http() as h:
            return h.get("/health").json()

    def wallet(self, fresh: bool = False) -> dict:
        key = (self.url, self.agent_id)
        hit = _CACHE.get(key)
        if hit and not fresh and time.time() - hit[0] < _TTL_S:
            return hit[1]
        try:
            with self._http() as h:
                r = h.get("/v1/wallet", headers=self._headers())
        except httpx.HTTPError as e:
            self._fail("wallet", f"not reachable at {self.url} — {e}")
        if r.status_code != 200:
            self._fail("wallet", _detail(r))
        _CACHE[key] = (time.time(), r.json())
        return r.json()

    def call(self, op: str, payload: dict) -> dict:
        try:
            with self._http() as h:
                if op == "tempo":     # the signer waits a minute for the receipt: outwait it, to hear which transfer
                    h.timeout = httpx.Timeout(_TEMPO_TIMEOUT_S)
                r = h.post(f"/v1/{op}", json=payload, headers=self._headers())
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:      # the request never reached the signer
            self._fail(op, f"not reachable at {self.url} — {e}")
        except httpx.HTTPError as e:      # a Tempo transfer may be on chain while the signer waits for its receipt
            self._fail(op, f"not reachable at {self.url} — {e}", maybe_sent=op == "tempo", hold=op == "tempo")
        if r.status_code != 200 and op == "tempo":
            self._tempo_fail(r, payload.get("offer"))
        if r.status_code != 200:
            self._fail(op, _detail(r))
        _CACHE.pop((self.url, self.agent_id), None)     # spent today changed
        return r.json()


    # ─── P293 (signer phase 2a): signatures, by kind ─────────────────────────

    def _signing(self, path: str, body: dict) -> dict:
        from emporia import signing
        try:
            with self._http() as h:
                r = h.post(path, json=body, headers=self._headers())
        except httpx.HTTPError as e:
            raise signing.Refused(f"the signer is not reachable at {self.url} — {e}") from None
        detail = _detail(r)
        msg = detail.get("error") if isinstance(detail, dict) else str(detail)
        if r.status_code == 429:
            raise signing.Limited(f"the signer: {msg}", float((detail or {}).get("retry_after", 60)))
        if r.status_code != 200:
            raise signing.Refused(f"the signer: {msg}")
        return r.json()

    def sign(self, kind: str, args: list, kwargs: dict) -> str:
        return self._signing("/v1/sign", {"kind": kind, "args": args, "kwargs": kwargs})["signature"]

    def identity(self) -> dict:
        with self._http() as h:
            r = h.get("/v1/identity", headers=self._headers())
        if r.status_code != 200:
            self._fail("identity", _detail(r))
        return r.json()


    def replace_encryption_key(self) -> dict:
        """P293 (2c): a new encryption key made in the signer; its public half and signed binding."""
        return self._signing("/v1/replace-encryption-key", {})

    def open(self, envelope: dict, label: str, aad: bytes) -> str:
        """P293 (2b): the plaintext of one sealed message, opened by the signer."""
        import base64

        from emporia.crypto_box import DecryptionError
        try:
            with self._http() as h:
                r = h.post("/v1/open", json={"envelope": envelope, "label": label,
                                             "aad": base64.b64encode(aad).decode()}, headers=self._headers())
        except httpx.HTTPError as e:
            raise DecryptionError(f"the signer is not reachable at {self.url} — {e}") from None
        if r.status_code != 200:
            detail = _detail(r)
            raise DecryptionError(f"the signer did not open it: "
                                  f"{detail.get('error') if isinstance(detail, dict) else detail}")
        return r.json()["plaintext"]


class Opener:
    """What `identity.encryption_private_keys` gives for an agent whose encryption
    keys are in its signer: `crypto_box.open_sealed` hands it the envelope and the
    context it was sealed to, and the signer opens it. No key on this side."""

    def __init__(self, client: Client):
        self.client = client

    @classmethod
    def for_agent(cls, agent_id: str) -> Opener:
        from emporia.identity import IdentityInSigner, keyfile_stem
        client = Client.from_env()
        if not client.url or keyfile_stem(client.agent_id) != keyfile_stem(agent_id):
            raise IdentityInSigner(f"{agent_id}'s encryption keys are in its signer, but this process is set up "
                                   f"to ask it as {client.agent_id or 'no agent'}")
        return cls(client)

    def open_sealed(self, envelope: dict, agent_id: str, aad: bytes) -> str:
        return self.client.open(envelope, agent_id, aad)


class Admin:
    """The operator's side: pending approvals. Needs the admin token, which only
    the signer's user can read."""

    def __init__(self, url: str, token: str):
        self.client = Client(url, token, "")

    def intents(self) -> list[dict]:
        with self.client._http() as h:
            r = h.get("/admin/intents", headers={"authorization": f"Bearer {self.client.token}"})
        r.raise_for_status()
        return r.json()["intents"]

    def log(self, agent_id: str = "", limit: int = 50) -> list[dict]:
        """P293: what the signer signed and refused — kinds, results, reasons; never content."""
        with self.client._http() as h:
            r = h.get("/admin/log", params={"agent": agent_id, "limit": limit},
                      headers={"authorization": f"Bearer {self.client.token}"})
        r.raise_for_status()
        return r.json()["entries"]

    def decide(self, intent_id: str, approve: bool) -> dict:
        with self.client._http() as h:
            r = h.post(f"/admin/intents/{intent_id}/{'approve' if approve else 'deny'}",
                       headers={"authorization": f"Bearer {self.client.token}"})
        if r.status_code != 200:
            raise RuntimeError(_detail(r))
        return r.json()
