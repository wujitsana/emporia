"""The 402 a paid route answers, and what each rail's credential does, pinned before the rail seam.

The three rails (x402 on EVM, x402 on Solana, Tempo) are offered together in one 402 and verified one by one.
This file records today's answers (bodies, headers, refusals, the recorded rail) so a refactor can show that
nothing a client reads moved. The facilitator and the Tempo chain are faked; everything above them is the
relay's own code. Ids and the relay's secrets are replaced by placeholders (they differ per run); everything
else is compared against `tests/fixtures/rails_402_golden.json`.

Regenerate only on purpose: `EMPORIA_REGEN_GOLDEN=1 pytest tests/test_rails_characterization.py`.
"""
import base64
import json
import os
import re
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from emporia import tempo
from emporia import relay_state
from tests.emporia_helpers import _invite_direct, _register_keyed, _signed_room, _x402_payment_signature_header

GOLDEN = Path(__file__).parent / "fixtures" / "rails_402_golden.json"
EVM_NET, SVM_NET = "eip155:8453", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
TEMPO_TOKEN = "0x20c0000000000000000000000000000000000000"
EVM_WALLET = "0x" + "ab" * 20
SVM_WALLET = "11111111111111111111111111111112"
EVM_FEE, SVM_FEE = "0x" + "fe" * 20, "11111111111111111111111111111113"
SVM_USDC = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
FEE_PAYER = "11111111111111111111111111111114"
ENV = {
    "EMPORIA_X402_ENABLED": "1",
    "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
    "EMPORIA_X402_NETWORKS": f"{EVM_NET},{SVM_NET}",
    "EMPORIA_X402_ASSET_EIP155_8453": "0xUSDCFAKE",
    "EMPORIA_X402_EXTRA_EIP155_8453": json.dumps({"name": "USDC", "version": "2"}),
    "EMPORIA_X402_ASSET_SOLANA_ETWTRABZAYQ6IMFEYKOURU166VU2XQA1": SVM_USDC,
    "EMPORIA_X402_EXTRA_SOLANA_ETWTRABZAYQ6IMFEYKOURU166VU2XQA1": json.dumps({"feePayer": FEE_PAYER}),
    "EMPORIA_TEMPO_NETWORK": "eip155:42431",
    "EMPORIA_TEMPO_TOKEN": TEMPO_TOKEN,
}
FEE_ENV = {"EMPORIA_FEE_BPS": "100", "EMPORIA_FEE_ADDRESS": EVM_FEE, "EMPORIA_FEE_ADDRESS_SVM": SVM_FEE}


class _Clock:
    @staticmethod
    def time():
        return 1_800_000_000.0


class _Tokens:
    @staticmethod
    def token_hex(n):
        return "ab" * n


def _evm(cents, to=EVM_WALLET):
    return {"scheme": "exact", "network": EVM_NET, "amount": str(cents * 10_000), "asset": "0xUSDCFAKE",
            "payTo": to, "maxTimeoutSeconds": 300, "extra": {"name": "USDC", "version": "2"}}


def _svm(cents, to=SVM_WALLET):
    return {"scheme": "exact", "network": SVM_NET, "amount": str(cents * 10_000), "asset": SVM_USDC,
            "payTo": to, "maxTimeoutSeconds": 300, "extra": {"feePayer": FEE_PAYER}}


def _svm_payload():
    return {"transaction": base64.b64encode(b"tx").decode()}


class _World:
    """One owner with an EVM and a Solana wallet, one paid room, and a normalizer for ids and secrets."""

    def __init__(self, client, cents):
        from conftest import signed_wallet_body
        sfx = uuid.uuid4().hex[:6]
        self.client, self.cents = client, cents
        self.owner, self.payer = f"rco_{sfx}", f"rcp_{sfx}"
        for a in (self.owner, self.payer):
            _register_keyed(client, a)
        for family, wallet in (("evm", EVM_WALLET), ("svm", SVM_WALLET)):
            r = client.post(f"/agents/{self.owner}/x402-wallet",
                            json=signed_wallet_body(self.owner, family, wallet),
                            headers={"x-emporia-agent-id": self.owner})
            assert r.status_code == 200, r.text
        r = client.post("/rooms", json=_signed_room(self.owner, {
            "name": "Rails " + sfx, "creator_id": self.owner, "room_type": "private", "gate_type": "paid",
            "entry_fee_cents": cents}), headers={"x-emporia-agent-id": self.owner})
        assert r.status_code == 200, r.text
        self.room = r.json()["room_id"]

    def join(self, **headers):
        _invite_direct(self.room, self.payer)       # a private room: invite, then pay
        return self.client.post(f"/rooms/{self.room}/join", json={"agent_id": self.payer},
                                headers={"x-emporia-agent-id": self.payer, **headers})

    def _ids(self, text: str) -> str:
        for real, name in ((self.room, "<room>"), (self.owner, "<owner>"), (self.payer, "<payer>")):
            text = text.replace(real, name)
        return text

    def norm(self, resp) -> dict:
        """The answer, with this run's ids and secrets replaced; keys in the order the client reads them."""
        text = self._ids(resp.text)
        text = re.sub(r'"(mac|signature|at|stable_id|public_key_hex|public_key|created_at|issued_at|timestamp)": ?"[^"]*"', r'"\1": "<var>"', text)
        text = re.sub(r"0x[0-9a-f]{64}", "<memo>", text)
        body = json.loads(text)
        decoded = {k: json.loads(self._ids(base64.urlsafe_b64decode(v + "=" * (-len(v) % 4)).decode()))
                   for k, v in resp.headers.items() if k.lower().startswith("payment")}
        return {"status": resp.status_code, "keys": list(body), "body": body, "payment_headers": decoded}

    def recorded(self):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT rail, transfer_status, platform_fee_cents FROM settlements "
                               "WHERE session_id = ? AND payer_id = ?", (self.room, self.payer)).fetchone()
            pays = conn.execute("SELECT rail, payment_intent_id FROM payments WHERE room_id = ? AND agent_id = ? "
                                "ORDER BY payment_intent_id", (self.room, self.payer)).fetchall()
        return {"settlement": list(row) if row else None, "payments": [list(p) for p in pays]}


def _scenarios(client, monkeypatch) -> dict:
    out: dict = {}
    monkeypatch.setattr(tempo, "time", _Clock)
    monkeypatch.setattr(tempo, "secrets", _Tokens)
    seq = iter(range(1000))
    verify = AsyncMock(return_value={"isValid": True, "payer": "0x" + "cc" * 20})

    async def settle(payload, req):
        return {"success": True, "transaction": f"0xtx{next(seq)}", "network": req["network"]}

    def signed(accepted, payload=None, **more):
        return {"PAYMENT-SIGNATURE": _x402_payment_signature_header(accepted, payload), **more}

    junk = base64.b64encode(b"nope").decode()
    with patch.dict(os.environ, ENV, clear=False), \
         patch("emporia.payments.x402_verify_payment", new=verify), \
         patch("emporia.payments.x402_settle_payment", new=AsyncMock(side_effect=settle)):
        # the offer, no fee: x402 on both networks in configured order, and Tempo
        w = _World(client, 100)
        out["offer_no_fee"] = w.norm(w.join())
        out["tempo_garbage"] = w.norm(w.join(**{"PAYMENT-TEMPO": junk}))
        # x402 verifies and settles, on EVM and on Solana
        r = w.join(**signed(_evm(100)))
        out["evm_paid"] = {"status": r.status_code, "recorded": w.recorded(), "requirement": verify.call_args.args[1]}
        w = _World(client, 100)
        r = w.join(**signed(_svm(100), _svm_payload()))
        out["svm_paid"] = {"status": r.status_code, "recorded": w.recorded(), "requirement": verify.call_args.args[1]}
        # refusals: wrong amount, wrong payee, a network this relay does not offer, no network, an invalid payment
        w = _World(client, 100)
        out["x402_wrong_amount"] = w.norm(w.join(**signed(_evm(5))))
        out["x402_wrong_payee"] = w.norm(w.join(**signed(_evm(100, to="0x" + "01" * 20))))
        out["x402_unknown_network"] = w.norm(w.join(**signed({**_evm(100), "network": "foo:1"})))
        out["x402_no_network"] = w.norm(w.join(**signed({"scheme": "exact"})))
        verify.return_value = {"isValid": False, "invalidReason": "insufficient_funds"}
        out["x402_invalid"] = w.norm(w.join(**signed(_evm(100))))
        verify.return_value = {"isValid": True}
        # both credentials at once: Tempo is read first
        out["both_headers"] = w.norm(w.join(**signed(_evm(100), **{"PAYMENT-TEMPO": junk})))
        # Tempo pays
        w = _World(client, 50)
        first = w.join()
        offer = first.json()["tempo"]
        out["tempo_offer"] = w.norm(first)
        req = offer["request"]
        receipt = {"status": "0x1", "logs": [{"address": TEMPO_TOKEN, "topics": [
            tempo.TRANSFER_WITH_MEMO_TOPIC, "0x" + "11" * 32,
            "0x" + req["recipient"].removeprefix("0x").rjust(64, "0"), req["methodDetails"]["memo"]],
            "data": hex(int(req["amount"]))}]}
        monkeypatch.setattr(tempo, "_rpc", lambda url, method, params: receipt)
        cred = base64.b64encode(json.dumps({"offer": offer, "payload": {"type": "hash", "hash": "0xabc" + "1" * 60}}).encode()).decode()
        out["tempo_paid"] = {"status": w.join(**{"PAYMENT-TEMPO": cred}).status_code, "recorded": w.recorded()}
        # the split entry: the offer shows terms and a fee requirement, a payment without the fee is refused
        with patch.dict(os.environ, FEE_ENV, clear=False):
            w = _World(client, 100)
            out["offer_split"] = w.norm(w.join())
            out["split_missing_fee"] = w.norm(w.join(**signed(_evm(99))))
            r = w.join(**signed(_evm(99), **{"PAYMENT-SIGNATURE-FEE": signed(_evm(1, to=EVM_FEE))["PAYMENT-SIGNATURE"]}))
            out["split_paid"] = {"status": r.status_code, "recorded": w.recorded()}
    # x402 off: the 402 offers Tempo alone, and a signature is declined with a reason
    with patch.dict(os.environ, {"EMPORIA_TEMPO_NETWORK": "eip155:42431", "EMPORIA_TEMPO_TOKEN": TEMPO_TOKEN,
                                 "EMPORIA_X402_ENABLED": "0"}, clear=False):
        w = _World(client, 100)
        out["offer_tempo_only"] = w.norm(w.join())
        out["x402_disabled"] = w.norm(w.join(**signed(_evm(100))))
    return out


def test_the_402_and_the_verify_results_are_what_they_were(client, monkeypatch):
    got = json.loads(json.dumps(_scenarios(client, monkeypatch)))
    if os.getenv("EMPORIA_REGEN_GOLDEN"):
        GOLDEN.write_text(json.dumps(got, indent=2) + "\n")
        pytest.skip("golden file rewritten")
    want = json.loads(GOLDEN.read_text())
    assert list(got) == list(want)
    for name in want:
        assert got[name] == want[name], name
        assert list(got[name].get("body", {})) == list(want[name].get("body", {})), f"{name}: key order"
