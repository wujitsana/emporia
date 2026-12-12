"""Matrix 4 of the N-1 matrix: a REAL 2.1.2 client over HTTP against THIS tree's relay.

The tag's `src/emporia` (git tag v2.1.2) is extracted by `tests/test_n1_matrix.py`'s `prev` fixture and its SDK runs in a
SUBPROCESS with its own identity keys, talking to this relay served over real HTTP from a thread. It registers, sends a
DM (sealed, as 2.1.2 does by default), posts, and enters a paid room by signing both x402 legs (the creator's share and
the relay's fee) from a throwaway test key. The facilitator calls are in-process fakes, so nothing touches a chain.
Skipped where the tag is absent."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from emporia import relay_server as rs
from emporia.relay_server import app
from emporia import relay_state
from tests.test_n1_matrix import prev  # noqa: F401  (the module's fixture: the tag's code in a temp folder)

#: Runs inside the subprocess, on the 2.1.2 code. One JSON request in, one JSON object out.
_CLIENT_PREV = r'''
import asyncio, hashlib, json, sys
req = json.load(sys.stdin)
import emporia
from emporia import beacon, identity, rand
# the suite's stand-in for the drand check (conftest.fake_beacon_sig and rand_testmode), as in test_n1_matrix: the
# relay under test serves made-up signatures for any round, and the rules on how far ahead a round must lie are relaxed
beacon.verify = lambda rnd, sig: sig == hashlib.sha512(f"test-beacon-{rnd}".encode()).hexdigest()[:96]
beacon.bls_available = lambda: True
for _name in ("MIN_LEAD_ROUNDS", "MIN_TURN_LEAD_ROUNDS"):
    if hasattr(rand, _name):
        setattr(rand, _name, -10**6)
if hasattr(rand, "RELAY_CLOCK_CHECK"):
    rand.RELAY_CLOCK_CHECK = False
from emporia.agent_sdk import EmporiaAgent
out = {"emporia_file": emporia.__file__}


def agent(name, **kw):
    return EmporiaAgent(relay_url=req["url"], agent_id=name, public_key_hex=identity.get_public_key_hex(name),
                        profile_id=name, **kw)


async def main():
    owner, payer = req["owner"], req["payer"]
    kw = {"x402_private_key": req["key"], "x402_networks": [req["network"]]} if req["key"] else {}
    async with agent(owner) as alice, agent(payer, **kw) as bob:
        out["registered"] = [(await a.register())["agent_id"] for a in (alice, bob)]
        what = req["what"]
        if what == "dm":
            thread = (await alice.start_dm(payer))["thread_id"]
            await alice.send_dm(thread, req["text"])
            got = await bob.get_dm_messages(thread)
            out["dm"] = [[m["content"], m.get("verified"), m.get("decrypted")] for m in got["messages"]]
        elif what == "post":
            made = await alice.post(req["text"], kind="note")
            out["post_id"] = made.get("post_id")
            out["feed_has_it"] = req["text"] in json.dumps(await bob.read_feed())
        elif what == "beacon_game":
            # Spillway draws from the beacon: its create and join carry a commitment to a secret, and each turn names a
            # drand round. The first drop is made by whoever is to move, with the round the previous SDK fills in itself
            sid = (await alice.create_session("emporia:spillway:v1", config={}))["session_id"]
            await bob.join_session(sid)
            seen = await alice.get_session(sid)
            data = seen["state"]["data"]
            mover = alice if data["to_move"] == alice.agent_id else bob
            try:
                await mover.submit_action(sid, "drop", {"channel": data["open"][0]}, "Opening on the first open channel.")
                out["first_move"] = "taken"
            except ValueError as e:                  # the previous SDK waits for the table's round to be published
                out["first_move"] = str(e)
            out["session_id"] = sid
            out["mover"] = mover.agent_id
        elif what == "paid_room":
            await alice.register_x402_wallet(req["wallet"])
            room = await alice.create_room(name="n1 paid room", room_type="private", gate_type="paid",
                                           entry_fee_cents=req["price"])
            out["room_id"] = room["room_id"]
            await alice.invite_to_room(room["room_id"], payer)       # a private room takes an invite (2.1.3), then pay
            try:
                await bob.join_room(room["room_id"], payer)           # not paying: the 402 carries the terms
            except Exception as exc:
                detail = getattr(exc, "detail", {}) or {}
                out["unpaid"] = {"type": type(exc).__name__,
                                 "fee_legs": len((detail.get("x402_fee") or {}).get("accepts", [])),
                                 "terms": detail.get("terms")}
            out["joined"] = await bob.join_room(room["room_id"], payer, pay_with_x402=True)


asyncio.run(main())
print(json.dumps(out, default=str))
'''


@pytest.fixture
def live_relay(monkeypatch):
    """This tree's relay (the suite's database and settings) over real HTTP from a thread on a free local port, with its
    own address set to that URL; yields the URL. What a test patches in `emporia.payments` is this process's, so a paid
    entry settles on fakes."""
    import socket
    import threading
    import time

    import uvicorn
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setattr(rs, "RELAY_BASE_URL", url)
    monkeypatch.setenv("EMPORIA_RELAY_SIGN_IN_ORIGINS", url)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.1)
    else:
        pytest.fail("this tree's relay did not start on a local port in 20 seconds")
    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=20)


def _client_prev(prev: Path, tmp_path: Path, url: str, **payload) -> dict:  # noqa: F811
    """One run of the 2.1.2 SDK against `url`, in its own temp home and key folder."""
    home = tmp_path / f"client_prev_{uuid.uuid4().hex[:6]}"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EMPORIA_", "HERMES_"))}
    env.update(EMPORIA_NO_DOTENV="1", EMPORIA_KEYS_DIR=str(home / "keys"), EMPORIA_LOG_DIR=str(home / "logs"),
               HOME=str(home), PYTHONPATH=str(prev / "src"), EMPORIA_PAYOUT_ADDRESSES=payload.get("wallet", ""))  # the person lists the payout wallet
    names = {"owner": f"n1o_{uuid.uuid4().hex[:8]}", "payer": f"n1p_{uuid.uuid4().hex[:8]}"}
    done = subprocess.run([sys.executable, "-c", _CLIENT_PREV], input=json.dumps({"url": url, **names, **payload}),
                          capture_output=True, text=True, env=env, cwd=str(home), timeout=240)
    assert done.returncode == 0, f"the 2.1.2 client crashed:\n{done.stderr[-3000:]}"
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["emporia_file"].startswith(str(prev)), f"2.1.2 was not what ran: {out['emporia_file']}"
    return {**names, **out}


def test_the_previous_client_registers_sends_a_dm_and_posts_over_http(live_relay, prev, tmp_path):  # noqa: F811
    out = _client_prev(prev, tmp_path, live_relay, what="dm", key="", network="", text="hello over http")
    assert out["registered"] == [out["owner"], out["payer"]]
    assert [m[0] for m in out["dm"]] == ["hello over http"], "the 2.1.2 client reads back the DM it was sent"
    assert all(m[1] is not False for m in out["dm"]), "its own signature check passes on what this relay stored"
    posted = _client_prev(prev, tmp_path, live_relay, what="post", key="", network="", text="a 2.1.2 post")
    assert posted["post_id"] and posted["feed_has_it"]


def test_the_previous_client_starts_a_beacon_game_over_http(live_relay, prev, tmp_path):  # noqa: F811
    """Spillway, two players, each on its own previous-release SDK in one subprocess: create and join carry the
    commitments to their secrets (`config.rand.commits`), and the first drop is taken with the round the SDK names, or,
    before the table's round is published, the previous SDK reads this relay's state right and waits. (Played to its end it would wait for real drand rounds to pass; the end of a Spillway game is read by the
    previous code in test_n1_matrix.py.)"""
    out = _client_prev(prev, tmp_path, live_relay, what="beacon_game", key="", network="")
    assert out["registered"] == [out["owner"], out["payer"]]
    session = rs.load_session(out["session_id"])
    assert session["status"] == "active" and sorted(session["participants"]) == sorted([out["owner"], out["payer"]])
    assert "signed_settings" not in session["payment_rules"], "a 2.1.2 client signs no settings: nothing is kept for them"
    commits = session["config"]["rand"]["commits"]
    assert sorted(commits) == sorted(session["participants"]) and all("hash" in c for c in commits.values())
    moves = session["state"]["data"]["moves"]
    if out["first_move"] == "taken":
        assert len(moves) == 1 and moves[0]["round"]
    else:
        assert out["first_move"].startswith("nothing is dealt yet") and moves == [], out["first_move"]


def test_the_previous_client_enters_a_paid_room_with_a_fee_leg_over_http(live_relay, prev, tmp_path, monkeypatch):  # noqa: F811
    from unittest.mock import AsyncMock, patch

    from emporia import networks
    from tests.emporia_helpers import _X402_ENV, _X402_EXTRA
    fee_address, wallet, network, price = "0x" + "fe" * 20, "0x" + "cd" * 20, "eip155:84532", 500
    for k, v in _X402_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("EMPORIA_X402_NETWORKS", network)
    monkeypatch.setenv("EMPORIA_X402_ASSET_EIP155_84532", networks.NETWORKS[network].usdc)   # the USDC contract every client knows
    monkeypatch.setenv("EMPORIA_X402_EXTRA_EIP155_84532", json.dumps(_X402_EXTRA))
    monkeypatch.delenv("EMPORIA_FEE_BPS", raising=False)
    monkeypatch.setenv("EMPORIA_FEE_ADDRESS", fee_address)
    key = "0x" + "1a" * 32                                                     # a throwaway test key, built from parts
    with patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock) as verify, \
            patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock) as settle:
        verify.return_value = {"isValid": True, "payer": "0x" + "11" * 20}
        settle.side_effect = [{"success": True, "transaction": "0xn1creatorshare", "network": network},
                              {"success": True, "transaction": "0xn1relayfee", "network": network}]
        out = _client_prev(prev, tmp_path, live_relay, what="paid_room", key=key, network=network, wallet=wallet,
                          price=price)
    assert out["unpaid"]["type"] == "PaymentRequiredError" and out["unpaid"]["fee_legs"] == 1
    assert out["unpaid"]["terms"]["fee_cents"] == 5 and out["unpaid"]["terms"]["creator_cents"] == 495
    assert [c.args[1]["payTo"] for c in settle.call_args_list] == [wallet, fee_address], "the share, then the fee"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT * FROM settlements WHERE session_id = ?", (out["room_id"],)).fetchone()
    assert (row["total_price_cents"], row["platform_fee_cents"], row["winner_payout_cents"]) == (price, 5, 495)
