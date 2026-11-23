"""Live rails check: one 1-cent payment on each rail, on real testnets, and a repeat that must not pay twice.

Opt-in: marked `testnet`, never run by default (see tests/testnet/README). A throwaway local relay is started
with x402 on Base Sepolia (through the configured facilitator) and Solana devnet, and Tempo Moderato. For each
rail whose wallets are configured, a payee agent creates a paid room (1 cent), a payer agent gets the 402,
signs, pays, and the test then:

  * confirms on chain that exactly 1 cent reached the payee (a balance read through the network's public RPC);
  * joins again unpaid (the relay answers already a member, no new 402) and replays the same credential, and
    confirms the payee's balance did not move a second time.

Solana also checks the in-flight lookup: the payment's memo is recorded as if its answer had been lost, and the
record must resolve as paid, by that memo, against the real devnet RPC.

Keys come from files whose PATHS are in the environment, never from the environment itself; nothing here
prints or logs key material. A rail whose variables are not set, or whose payer has too little balance, is
skipped with the reason ("fund <address> on <network>").
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.testnet

pytest.importorskip("eth_account")

from eth_account import Account

from emporia import facilitator_check, networks, paid_inflight, tempo, x402_payer, x402_svm
from emporia.agent_sdk import EmporiaAgent
from emporia.identity import get_public_key_hex

BASE, SOLANA, TEMPO = "eip155:84532", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1", "eip155:42431"
CENT = 10_000                       # one cent in 6-decimal atomic units
FACILITATOR = os.getenv("EMPORIA_TESTNET_FACILITATOR", "https://facilitator.payai.network")
PAYER_NEEDS = {BASE: 50_000, SOLANA: 50_000, TEMPO: 100_000}    # a little more than the 1 cent, for the repeat


def _key_bytes(env: str) -> bytes:
    """The 32 key bytes of the file named by `env`: raw bytes, hex text (0x optional), or a Solana keygen JSON
    array. Never printed."""
    path = os.getenv(env, "").strip()
    if not path:
        pytest.skip(f"{env} is not set")
    raw = Path(path).expanduser().read_bytes()
    try:
        text = raw.decode().strip()
    except UnicodeDecodeError:
        return raw[:32]
    if text.startswith("["):
        return bytes(json.loads(text))[:32]
    digits = text.removeprefix("0x")
    if len(digits) in (64, 128) and all(c in "0123456789abcdefABCDEF" for c in digits):
        return bytes.fromhex(digits)[:32]
    return raw[:32]


def _evm(env: str):
    return Account.from_key(_key_bytes(env))


def _svm_address(seed: bytes) -> str:
    return x402_svm.address_of(seed)


def _atomic(network: str, address: str) -> int:
    balance = networks.stablecoin_balance(network, address)
    if balance is None:
        pytest.skip(f"cannot read the {networks.NETWORKS[network].label} balance of {address} through the public RPC")
    return round(balance * 1_000_000)


def _wait_for(network: str, address: str, want: int, seconds: float = 90) -> int:
    """The balance once it reaches `want` (the chain may lag the facilitator by a few seconds), else the last."""
    end, now = time.time() + seconds, _atomic(network, address)
    while now < want and time.time() < end:
        time.sleep(3)
        now = _atomic(network, address)
    return now


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _fee_payer() -> str | None:
    try:
        found = facilitator_check.fee_payers(facilitator_check._get(f"{FACILITATOR.rstrip('/')}/supported"), [SOLANA])
    except Exception:  # noqa: BLE001 — the facilitator not answering skips the Solana rail
        return None
    return (found.get(SOLANA) or [None])[0]


@pytest.fixture(scope="module")
def relay(tmp_path_factory):
    import httpx
    tmp = tmp_path_factory.mktemp("rails_live")
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = {**os.environ,
           "EMPORIA_DB_PATH": str(tmp / "relay.sqlite3"), "EMPORIA_LOG_DIR": str(tmp / "logs"),
           "EMPORIA_AUDIT_DIR": str(tmp / "audit"), "EMPORIA_KEYS_DIR": str(tmp / "relay_keys"),
           "EMPORIA_RELAY_PORT": str(port), "EMPORIA_RELAY_URL": url, "EMPORIA_TRUST_LOCAL_HEADER_AUTH": "0",
           "EMPORIA_X402_ENABLED": "1", "EMPORIA_X402_FACILITATOR_URL": FACILITATOR,
           "EMPORIA_X402_NETWORKS": f"{BASE},{SOLANA}",
           "EMPORIA_X402_ASSET_EIP155_84532": networks.NETWORKS[BASE].usdc,
           "EMPORIA_X402_EXTRA_EIP155_84532": json.dumps({"name": "USDC", "version": "2"}),
           "EMPORIA_X402_ASSET_SOLANA_ETWTRABZAYQ6IMFEYKOURU166VU2XQA1": networks.NETWORKS[SOLANA].usdc,
           "EMPORIA_TEMPO_NETWORK": TEMPO, "EMPORIA_TEMPO_TOKEN": networks.NETWORKS[TEMPO].usdc}
    if fee_payer := _fee_payer():
        env["EMPORIA_X402_EXTRA_SOLANA_ETWTRABZAYQ6IMFEYKOURU166VU2XQA1"] = json.dumps({"feePayer": fee_payer})
    for name in ("EMPORIA_FEE_ADDRESS", "EMPORIA_FEE_ADDRESS_SVM"):
        env.pop(name, None)                  # one payment per rail: no fee leg
    proc = subprocess.Popen([sys.executable, "-m", "emporia.relay_server"], env=env,
                            stdout=open(tmp / "relay.out", "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(80):
            try:
                if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.25)
        else:
            pytest.fail(f"relay did not start; see {tmp / 'relay.out'}")
        yield {"url": url, "fee_payer": fee_payer}
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _wallets(rail: str) -> dict:
    """The payer and payee of a rail from the environment, or a skip that says which variable is missing."""
    if rail == "x402-svm":
        pytest.importorskip("solders")
        payer, payee = _key_bytes("EMPORIA_TESTNET_SOL_PAYER_KEY_FILE"), _key_bytes("EMPORIA_TESTNET_SOL_PAYEE_KEY_FILE")
        return {"network": SOLANA, "family": "svm", "payer": payer, "payer_address": _svm_address(payer),
                "payee_address": _svm_address(payee)}
    payer, payee = _evm("EMPORIA_TESTNET_PAYER_KEY_FILE"), _evm("EMPORIA_TESTNET_PAYEE_KEY_FILE")
    return {"network": BASE if rail == "x402-evm" else TEMPO, "family": "evm", "payer": payer,
            "payer_address": payer.address, "payee_address": payee.address}


def _sign(rail: str, w: dict, body: dict, relay: dict) -> dict:
    """The headers that pay this 402, signed by the payer's own key."""
    network = w["network"]
    if rail == "tempo":
        credential = tempo.pay(body["tempo"], w["payer"].key.hex())
        return {tempo.HEADER: credential}
    challenge = x402_payer.payment_required_from(body)
    families = ("svm",) if rail == "x402-svm" else ("evm",)
    requirement = x402_payer.select_requirement(challenge, networks=[network], families=families)
    if rail == "x402-svm":
        payload = x402_svm.build_payment_payload(requirement, w["payer"], resource=challenge.get("resource"))
    else:
        payload = x402_payer.build_payment_payload(requirement, w["payer"].key.hex(), resource=challenge.get("resource"))
    return {"PAYMENT-SIGNATURE": x402_payer.payment_signature_header(payload)}


async def _scenario(rail: str, w: dict, relay: dict) -> dict:
    url, suffix = relay["url"], uuid.uuid4().hex[:8]
    payee_id, payer_id = f"rl_payee_{suffix}", f"rl_payer_{suffix}"
    async with EmporiaAgent(url, payee_id, get_public_key_hex(payee_id)) as payee, \
               EmporiaAgent(url, payer_id, get_public_key_hex(payer_id)) as payer:
        await payee.register()
        await payer.register()
        await payee.register_x402_wallet(w["payee_address"], w["family"])
        room = (await payee.create_room(f"live {rail} {suffix}", room_type="private", gate_type="paid",
                                        entry_fee_cents=1))["room_id"]
        join = f"{url}/rooms/{room}/join"

        async def post(headers=None):
            return await payer._bearer_request("post", join, json={"agent_id": payer_id}, headers=headers or {})

        first = await post()
        assert first.status_code == 402, first.text
        headers = _sign(rail, w, first.json(), relay)
        paid = await post(headers)
        again = await post()
        replay = await post(headers)
    return {"paid": paid.status_code, "again": again.status_code, "replay": replay.status_code,
            "headers": headers, "payer_id": payer_id, "join": join}


@pytest.mark.parametrize("rail", ["x402-evm", "x402-svm", "tempo"])
def test_one_cent_settles_on_chain_and_a_repeat_does_not_pay_twice(rail, request):
    w = _wallets(rail)
    network = w["network"]
    if rail == "x402-svm" and not _fee_payer():
        pytest.skip(f"the facilitator {FACILITATOR} lists no fee payer for Solana devnet in /supported")
    if _atomic(network, w["payer_address"]) < PAYER_NEEDS[network]:
        pytest.skip(f"fund {w['payer_address']} on {networks.NETWORKS[network].label}")
    relay = request.getfixturevalue("relay")      # the relay starts only for a rail that can run
    payee_before = _atomic(network, w["payee_address"])
    payer_before = _atomic(network, w["payer_address"])

    try:
        result = asyncio.run(_scenario(rail, w, relay))
    except x402_svm.SvmPayError as e:
        if "token account" in str(e):
            pytest.skip(f"fund {w['payee_address']} on {networks.NETWORKS[network].label}: {e}")
        raise

    assert result["paid"] == 200, f"the paid join was answered {result['paid']}"
    assert _wait_for(network, w["payee_address"], payee_before + CENT) - payee_before == CENT, \
        "exactly one cent must reach the payee's wallet on chain"
    assert payer_before - _atomic(network, w["payer_address"]) >= CENT
    assert result["again"] == 200, "a member is not asked to pay again"
    time.sleep(10)
    assert _atomic(network, w["payee_address"]) - payee_before == CENT, "a repeat call must not pay twice"
    if rail == "x402-svm":
        _the_memo_resolves_the_payment_as_paid(result, w)


def _the_memo_resolves_the_payment_as_paid(result: dict, w: dict) -> None:
    """The in-flight record of the payment (as if its answer had been lost) finds it on devnet by its memo."""
    found = paid_inflight.x402_authorization(result["headers"])
    assert found.get("svm"), "a signed Solana payment names its memo and the payee's token account"
    key = paid_inflight.route_key("post", result["join"])
    paid_inflight.begin(result["payer_id"], key, **found)
    end = time.time() + 60
    while True:
        try:
            paid_inflight.guard(result["payer_id"], key, "check")
        except paid_inflight.PaymentInFlight as e:
            if "went through" in str(e):
                return
        if time.time() > end:
            pytest.fail("the payment was not found on devnet by its memo")
        time.sleep(4)
