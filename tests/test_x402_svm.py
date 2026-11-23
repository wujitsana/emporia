"""P155: an agent pays x402 on Solana — the spec's `exact` SVM transaction,
partially signed, the facilitator as fee payer."""
import base64
import json
import os
import stat
from unittest.mock import patch

import pytest

pytest.importorskip("solders")
from solders.keypair import Keypair
from solders.message import to_bytes_versioned
from solders.transaction import VersionedTransaction

from emporia import agent_wallet, identity, x402_payer, x402_svm
from emporia.agent_wallet import AgentWalletError

DEVNET = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
USDC_DEVNET = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
FEE_PAYER = str(Keypair().pubkey())
PAY_TO = str(Keypair().pubkey())


@pytest.fixture(autouse=True)
def _own_blockhash(monkeypatch):
    """The payer takes the blockhash from its own RPC, never from the relay's hint (money-safety S-5)."""
    monkeypatch.setattr(x402_svm, "_recent_blockhash", lambda network, extra, rpc_url: ("11111111111111111111111111111111", 500, 900))
    monkeypatch.setattr(x402_svm, "_account_exists", lambda network, address, rpc_url: True)


def _requirement(amount=250_000, **extra):
    return {"scheme": "exact", "network": DEVNET, "asset": USDC_DEVNET, "payTo": PAY_TO,
            "amount": str(amount), "maxTimeoutSeconds": 300,
            "extra": {"feePayer": FEE_PAYER, "recentBlockhash": "11111111111111111111111111111111", **extra}}


def _decode(payload):
    return VersionedTransaction.from_bytes(base64.b64decode(payload["payload"]["transaction"]))


def test_the_transaction_is_exactly_what_the_spec_asks_for():
    seed = os.urandom(32)
    tx = _decode(x402_svm.build_payment_payload(_requirement(memo="order-17"), seed))
    m = tx.message
    payer = str(Keypair.from_seed(seed).pubkey())
    assert m.header.num_required_signatures == 2
    assert [str(k) for k in m.account_keys[:2]] == [FEE_PAYER, payer], "fee payer first, then the payer"
    assert tx.signatures[0] == tx.signatures[0].default(), "the facilitator's slot is left empty"
    assert tx.signatures[1].verify(m.account_keys[1], to_bytes_versioned(m))
    programs = [str(m.account_keys[ix.program_id_index]) for ix in m.instructions]
    assert programs == [x402_svm.COMPUTE_BUDGET_PROGRAM, x402_svm.COMPUTE_BUDGET_PROGRAM,
                        x402_svm.TOKEN_PROGRAM, x402_svm.MEMO_PROGRAM]
    limit, price, transfer, memo = (bytes(ix.data) for ix in m.instructions)
    assert limit[0] == 2 and price[0] == 3, "SetComputeUnitLimit, then SetComputeUnitPrice"
    assert int.from_bytes(price[1:], "little") <= 5_000_000, "within 5 lamports per CU"
    assert transfer[0] == 12 and int.from_bytes(transfer[1:9], "little") == 250_000 and transfer[9] == 6
    dest = m.account_keys[m.instructions[2].accounts[2]]
    assert str(dest) == x402_svm.associated_token_account(PAY_TO, USDC_DEVNET)
    assert memo == b"order-17"
    keys_in_instructions = {str(m.account_keys[i]) for ix in m.instructions for i in ix.accounts}
    assert FEE_PAYER not in keys_in_instructions, "the fee payer only pays fees"


def test_without_a_hinted_memo_a_random_nonce_is_used():
    tx = _decode(x402_svm.build_payment_payload(_requirement(), os.urandom(32)))
    memo = bytes(tx.message.instructions[3].data)
    assert len(memo) == 32 and int(memo, 16) >= 0


def test_no_fee_payer_no_payment():
    req = _requirement()
    del req["extra"]["feePayer"]
    with pytest.raises(x402_svm.SvmPayError, match="feePayer"):
        x402_svm.build_payment_payload(req, os.urandom(32))


@pytest.fixture
def wallet_env(tmp_path):
    env = {"EMPORIA_X402_PAY_NETWORKS": DEVNET, "EMPORIA_X402_MAX_PAYMENT_CENTS": "500",
           "EMPORIA_X402_MAX_DAILY_CENTS": "60"}
    with patch.object(identity, "KEY_DIR", tmp_path), patch.dict(os.environ, env):
        yield tmp_path


def _challenge(amount):
    from conftest import payee_for
    return {"x402": {"x402Version": 2, "resource": {"url": "http://relay/rooms/r1/join"},
                     "accepts": [_requirement(amount)]}, "payee": payee_for(svm=PAY_TO)}


def test_an_agent_with_a_solana_wallet_pays_on_solana_within_its_caps(wallet_env):
    addr = agent_wallet.generate_solana("sol_payer")
    path = agent_wallet.solana_wallet_path("sol_payer")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and len(path.read_bytes()) == 32
    assert agent_wallet.solana_address("sol_payer") == addr
    header = agent_wallet.sign_exact("sol_payer", _challenge(250_000))
    # The header is base64url, unpadded (x402_payer.payment_signature_header).
    payload = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))
    assert payload["accepted"]["network"] == DEVNET
    assert str(_decode(payload).message.account_keys[1]) == addr
    agent_wallet.sign_exact("sol_payer", _challenge(250_000))
    with pytest.raises(AgentWalletError, match="daily cap"):
        agent_wallet.sign_exact("sol_payer", _challenge(250_000))   # $0.75 > $0.60 a day
    with pytest.raises(AgentWalletError, match="per-payment cap"):
        agent_wallet.sign_exact("sol_payer", _challenge(6_000_000))


def test_a_payer_without_a_solana_wallet_does_not_pick_solana():
    challenge = {"accepts": [_requirement()]}
    with pytest.raises(x402_payer.X402PayerError, match="no svm wallet"):
        x402_payer.select_requirement(challenge, networks=[DEVNET], families=("evm",))
    assert x402_payer.select_requirement(challenge, networks=[DEVNET], families=("evm", "svm"))


def test_a_payee_with_no_token_account_is_named_before_anything_is_signed(monkeypatch):
    asked = []
    monkeypatch.setattr(x402_svm, "_account_exists", lambda network, address, rpc_url: asked.append(address) or False)
    with pytest.raises(x402_svm.SvmPayError, match="no USDC token account") as e:
        x402_svm.build_payment_payload(_requirement(), os.urandom(32))
    assert PAY_TO in str(e.value) and "Nothing was signed" in str(e.value)
    assert asked == [x402_svm.associated_token_account(PAY_TO, USDC_DEVNET)], "the payee's account for the mint"


def test_an_rpc_that_cannot_say_does_not_block_the_payment(monkeypatch):
    def down(network, method, params, rpc_url=None, timeout=15):
        raise x402_svm.SvmPayError("down")
    monkeypatch.undo()
    monkeypatch.setattr(x402_svm, "rpc_call", down)
    assert x402_svm._account_exists(DEVNET, "addr", None) is None


def test_account_exists_reads_the_rpc_answer(monkeypatch):
    monkeypatch.undo()
    answers = iter([{"value": None}, {"value": {"lamports": 1}}])
    monkeypatch.setattr(x402_svm, "rpc_call", lambda *a, **k: next(answers))
    assert x402_svm._account_exists(DEVNET, "addr", None) is False
    assert x402_svm._account_exists(DEVNET, "addr", None) is True


@pytest.mark.parametrize("memo", ["a; [1] b", "[1] x", "has space", "x" * 65, "ünï"])
def test_a_memo_a_lookup_could_not_match_is_refused_before_signing(memo):
    with pytest.raises(x402_svm.SvmPayError, match="memo"):
        x402_svm.build_payment_payload(_requirement(memo=memo), os.urandom(32))


def test_an_rpc_of_another_network_is_refused(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(x402_svm, "_GENESIS_CHECKED", set())
    monkeypatch.setattr(x402_svm, "_post", lambda url, method, params, timeout: "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpAAAA")
    with pytest.raises(x402_svm.SvmPayError, match="points at another Solana cluster"):
        x402_svm.rpc_call(DEVNET, "getBlockHeight", [], "https://rpc.example")


def test_an_rpc_of_the_right_network_is_checked_once(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(x402_svm, "_GENESIS_CHECKED", set())
    calls = []

    def post(url, method, params, timeout):
        calls.append(method)
        return "EtWTRABZaYq6iMfeYKouRu166VU2xqa1ZZZZ" if method == "getGenesisHash" else 7
    monkeypatch.setattr(x402_svm, "_post", post)
    assert x402_svm.rpc_call(DEVNET, "getBlockHeight", [], "https://rpc.example") == 7
    assert x402_svm.rpc_call(DEVNET, "getBlockHeight", [], "https://rpc.example") == 7
    assert calls == ["getGenesisHash", "getBlockHeight", "getBlockHeight"]


class _FakeSigner:
    """A signer in another process: it signs a Solana payment (filling ITS OWN anchors, then forgotten here) and
    answers with the header and, if it is a current one, where on the chain the payment was signed."""

    def __init__(self, tells_anchor):
        self.tells_anchor, self.called = tells_anchor, []

    def wallet(self, fresh=False):
        return {"mainnet": False, "pay_networks": [DEVNET]}

    def call(self, op, payload):
        self.called.append(op)
        requirement = payload["body"]["x402"]["accepts"][0]
        header = x402_payer.payment_signature_header(x402_svm.build_payment_payload(requirement, os.urandom(32)))
        answer = {"header": header}
        if self.tells_anchor:
            answer["anchor"] = x402_svm.anchor_of_header(header)
        x402_svm._ANCHORS.clear()           # the agent's process never saw it
        return answer


def _behind(monkeypatch, signer):
    from emporia import autonomy
    spent = []
    monkeypatch.setattr(agent_wallet, "remote", lambda: signer)
    monkeypatch.setattr(agent_wallet, "_families", lambda aid: ("svm",))
    monkeypatch.setattr(autonomy, "gate_spend", lambda amount: "")
    monkeypatch.setattr(autonomy, "refund_spend", lambda amount: spent.append(amount))
    return spent


def test_a_payment_signed_behind_a_signer_is_recorded_from_the_anchor_the_signer_returns(wallet_env, monkeypatch):
    from emporia import paid_inflight
    spent = _behind(monkeypatch, _FakeSigner(tells_anchor=True))
    header = agent_wallet.sign_exact("sol_payer", _challenge(250_000))
    found = paid_inflight.x402_authorization({"PAYMENT-SIGNATURE": header})
    assert (found["svm"]["slot"], found["svm"]["last_valid"]) == (500, 900) and spent == []


def test_an_anchor_that_belongs_to_another_payment_is_not_taken(wallet_env, monkeypatch):
    from emporia import paid_inflight

    class Wrong(_FakeSigner):
        def call(self, op, payload):
            answer = super().call(op, payload)
            answer["anchor"] = {"blockhash": "22222222222222222222222222222222", "slot": 1, "last_valid": 2}
            return answer
    _behind(monkeypatch, Wrong(tells_anchor=False))
    with pytest.raises(paid_inflight.PaymentNotRecorded):
        agent_wallet.sign_exact("sol_payer", _challenge(250_000))


def test_an_older_signer_that_returns_no_anchor_means_the_payment_is_refused_before_it_is_sent(wallet_env, monkeypatch):
    from emporia import paid_inflight
    spent = _behind(monkeypatch, _FakeSigner(tells_anchor=False))
    with pytest.raises(paid_inflight.PaymentNotRecorded, match="Nothing was sent"):
        agent_wallet.sign_exact("sol_payer", _challenge(250_000))
    assert spent == [250_000], "the unattended allowance counted for it is given back"


def test_a_local_payment_that_cannot_be_recorded_gives_its_charges_back(wallet_env, monkeypatch):
    from emporia import paid_inflight
    agent_wallet.generate_solana("sol_payer")
    x402_svm._ANCHORS.clear()
    monkeypatch.setattr(x402_svm, "note_anchor", lambda *a: None)       # nothing remembers where it was signed
    with pytest.raises(paid_inflight.PaymentNotRecorded):
        agent_wallet.sign_exact("sol_payer", _challenge(250_000))
    assert agent_wallet.ledger_spent("sol_payer") == 0, "the daily total is given back"
