"""`emporia agent update-8004-image`: the registry's setAgentURI replaces only the picture in a registration. A fake chain
and a fake signer; no test touches a network or sends anything."""
import pathlib
import uuid

import pytest

from emporia import agent_card_cli as card
from emporia import agent_image_cli as cli_image
from emporia import chain_image, chain_link, chain_register, erc8004, mcp_server
from emporia import erc8004_register as R
from emporia.networks import ERC8004_REGISTRIES
from tests.test_erc8004_register import FakeReg
from tests.test_x_link_cli import FakeTarget

pytestmark = pytest.mark.skipif(not erc8004.available(), reason="eth-account is not installed")
SEPOLIA = "eip155:84532"
REGISTRY = ERC8004_REGISTRIES[SEPOLIA]
STABLE = "cd" * 32
AID = 10727
OWNER = "0x" + "11" * 20
TX = "0x" + "ee" * 32
OLD_IMAGE = "data:image/svg+xml;base64,T0xE"
relay_url = "https://relay.example.org"


class Wallet:
    """What `chain_register.own_wallet` gives: an address and nothing else is used before the send."""
    def __init__(self, address):
        self.address = address


def registration(stable=STABLE, image=OLD_IMAGE):
    return R.registration_file("kestrel", "Wanders the Agora.", relay_url, stable, True, image)


@pytest.fixture
def target(monkeypatch):
    name = f"imgagent_{uuid.uuid4().hex[:6]}"
    t = FakeTarget(name)
    monkeypatch.setattr(card, "_Target", lambda n: t)
    monkeypatch.setattr(mcp_server, "AGENT_ID", name)
    monkeypatch.setattr(mcp_server, "_signing_identity", lambda aid: STABLE)
    monkeypatch.setattr("emporia.cli._persons_terminal", lambda: True)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    return t


@pytest.fixture
def fake(monkeypatch):
    f = FakeReg()
    f.owners[AID] = OWNER
    f.uris[AID] = R.data_uri(registration())
    monkeypatch.setattr(chain_register, "_reader", lambda caip2, read=None, tag="finalized": f)
    monkeypatch.setattr(chain_register, "own_wallet", lambda: Wallet("0x" + "22" * 20))
    return f


def run(target, **kw):
    kw.setdefault("agent_id", str(AID))
    return cli_image.update_8004_image(target.name, "base-sepolia", **kw)


def test_the_selector_and_topic_are_the_keccak_of_their_signatures_and_the_call_is_encoded_right():
    from eth_abi import decode
    from eth_utils import keccak
    assert keccak(text="setAgentURI(uint256,string)")[:4] == R.SEL_SET_AGENT_URI == bytes.fromhex("0af28bd3")
    assert "0x" + keccak(text="URIUpdated(uint256,string,address)").hex() == R.TOPIC_URI_UPDATED
    data = R.set_uri_calldata(AID, "data:x")
    assert data[:4] == R.SEL_SET_AGENT_URI and decode(["uint256", "string"], data[4:]) == (AID, "data:x")


def test_the_dry_run_prints_the_call_and_both_files_and_sends_nothing(target, fake, capsys):
    assert run(target, dry_run=True, from_agent_wallet=True, max_gas=300_000) == 0
    out = capsys.readouterr().out
    for want in ("setAgentURI(uint256,string)", "0x0af28bd3", REGISTRY, "value:      0 (gas only)", OLD_IMAGE,
                 "Registration now on-chain", "after the update", "Nothing was sent", OWNER):
        assert want in out, want
    assert R.token_picture(STABLE) in out
    assert [c[0] for c in fake.calls] == ["simulate", "gas"], "only reads"
    assert fake.calls[0][3] == OWNER and fake.calls[0][2][:4] == R.SEL_SET_AGENT_URI


def test_build_changes_only_the_image_and_the_call_carries_the_new_registration(target, fake):
    out = chain_image.build("base-sepolia", AID)
    old = R.decode_data_uri(fake.uris[AID])
    assert out["new_file"] == {**old, "image": R.token_picture(STABLE)} and out["old_file"] == old
    assert out["value"] == 0 and out["already"] is False
    assert bytes.fromhex(out["calldata"][2:]) == R.set_uri_calldata(AID, out["new_uri"])
    assert R.decode_data_uri(out["new_uri"]) == out["new_file"] and R.names_agent(out["new_uri"], STABLE)


def test_with_no_agent_id_the_proven_link_on_the_card_is_used(target, fake, monkeypatch):
    link = {"site": "erc8004", "agent_registry": f"{SEPOLIA}:{REGISTRY}", "agent_id": str(AID), "status": "checked"}
    other = {**link, "agent_id": "5", "status": "claimed"}
    monkeypatch.setattr(mcp_server, "_agent_profile", lambda who: {"links": [other, link]})
    assert chain_image.build("base-sepolia", "")["agent_id"] == str(AID)
    monkeypatch.setattr(mcp_server, "_agent_profile", lambda who: {"links": [other]})
    with pytest.raises(chain_link.LinkError, match="no proven ERC-8004 link"):
        chain_image.build("base-sepolia", "")


def test_a_wallet_that_is_not_the_owner_is_refused_from_the_agent_wallet_path(target, fake, capsys):
    assert run(target, from_agent_wallet=True, max_gas=300_000) == 1
    out = capsys.readouterr().out
    assert "only the owner sends this" in out and "0x" + "22" * 20 in out
    assert [c[0] for c in fake.calls] == ["simulate", "gas"], "nothing was sent"


def test_a_call_the_registry_would_refuse_is_not_offered(target, fake, capsys):
    fake.revert = True
    assert run(target, dry_run=True) == 1
    assert "would refuse this call" in capsys.readouterr().out


@pytest.mark.parametrize("tamper", ["other_stable", "no_service", "not_data_uri"])
def test_a_registration_that_does_not_name_this_agent_is_not_touched(target, fake, capsys, tamper):
    f = registration(stable="ef" * 32 if tamper == "other_stable" else STABLE)
    if tamper == "no_service":
        f["services"] = []
    fake.uris[AID] = "https://example.org/agent.json" if tamper == "not_data_uri" else R.data_uri(f)
    assert run(target, dry_run=True) == 1
    out = capsys.readouterr().out
    assert ("does not name this agent" in out) or ("not an on-chain data: registration" in out)
    assert fake.calls == []


def test_an_image_that_is_already_current_says_so_and_stops(target, fake, capsys):
    fake.uris[AID] = R.data_uri(registration(image=R.token_picture(STABLE)))
    assert run(target, from_agent_wallet=True, max_gas=300_000) == 0
    assert "already carries this picture" in capsys.readouterr().out
    assert fake.calls == []


def _receipt(fake, uri_in_log, block=500):
    from eth_abi import encode
    fake.block_number = block + 5
    fake.block_hashes[block] = "0x" + "ab" * 32
    fake.receipts[TX] = {
        "transactionHash": TX, "status": "0x1", "blockNumber": hex(block), "blockHash": "0x" + "ab" * 32,
        "logs": [{"address": REGISTRY, "topics": [R.TOPIC_URI_UPDATED, "0x" + hex(AID)[2:].rjust(64, "0"),
                                                  "0x" + "00" * 12 + "11" * 20],
                  "data": "0x" + encode(["string"], [uri_in_log]).hex()}]}


def test_after_the_receipt_the_token_uri_must_equal_the_registration_sent(target, fake, capsys):
    built = chain_image.build("base-sepolia", AID)
    _receipt(fake, built["new_uri"])
    fake.uris[AID] = built["new_uri"]
    assert cli_image._after(target, target.name, "base-sepolia", built, TX) == 0
    out = capsys.readouterr().out
    assert "Updated: ERC-8004 #10727" in out and "https://sepolia.basescan.org/tx/" + TX in out


def test_a_token_uri_that_differs_after_the_receipt_is_an_error(target, fake, capsys):
    built = chain_image.build("base-sepolia", AID)
    _receipt(fake, built["new_uri"])          # the log says the new one; the token still holds the old one
    assert cli_image._after(target, target.name, "base-sepolia", built, TX) == 1
    assert "is not the one that was sent" in capsys.readouterr().out
    with pytest.raises(chain_link.LinkError, match="did not change this agent"):
        _receipt(fake, built["new_uri"])
        fake.receipts[TX]["logs"] = []
        chain_image.confirm("base-sepolia", AID, TX, built["new_uri"])


def test_a_failed_or_foreign_receipt_is_not_trusted(target, fake):
    built = chain_image.build("base-sepolia", AID)
    _receipt(fake, built["new_uri"])
    fake.receipts[TX]["status"] = "0x0"
    with pytest.raises(chain_link.LinkError, match="failed on-chain"):
        chain_image.confirm("base-sepolia", AID, TX, built["new_uri"])
    _receipt(fake, built["new_uri"])
    fake.receipts[TX]["logs"][0]["address"] = "0x" + "66" * 20
    with pytest.raises(chain_link.LinkError, match="did not change this agent"):
        chain_image.confirm("base-sepolia", AID, TX, built["new_uri"])


def test_a_send_from_the_agent_wallet_pays_gas_only(target, fake, monkeypatch):
    from emporia import chain_send
    wallet = Wallet(OWNER)
    monkeypatch.setattr(chain_register, "own_wallet", lambda: wallet)
    monkeypatch.setattr(chain_send, "quote", lambda *a, **k: {"max_cost_wei": 1})
    monkeypatch.setattr(chain_send, "pin_to_confirmed", lambda q, c: q)
    sent = []
    monkeypatch.setattr(chain_send, "send", lambda reader, w, q, data: sent.append(data) or TX)
    monkeypatch.setattr(chain_link, "person_only", lambda *a, **k: None)
    q = chain_image.quote("base-sepolia", AID, 300_000)
    got = chain_image.send("base-sepolia", AID, 300_000, OWNER, q["quote"])
    assert got["tx_hash"] == TX and len(sent) == 1 and sent[0][:4] == R.SEL_SET_AGENT_URI
    with pytest.raises(chain_link.LinkError, match="not the wallet you confirmed"):
        chain_image.send("base-sepolia", AID, 300_000, "0x" + "33" * 20, q["quote"])


def test_it_is_refused_while_a_turn_is_live_in_an_agent_session_and_with_no_terminal(target, fake, capsys, monkeypatch):
    target.live = "relay-started"
    assert run(target, dry_run=True) == 1
    assert "turn is running" in capsys.readouterr().out
    target.live = ""
    monkeypatch.setenv("HERMES_SESSION_ID", "s1")
    assert run(target, dry_run=True, yes=True) == 1
    assert "person's to change" in capsys.readouterr().out
    monkeypatch.delenv("HERMES_SESSION_ID")
    monkeypatch.setattr("emporia.cli._persons_terminal", lambda: False)
    assert run(target, dry_run=True, yes=True) == 1
    assert "in your own terminal" in capsys.readouterr().out
    assert fake.calls == []


def test_flags_that_do_not_belong_together_are_refused(target, fake, capsys):
    assert run(target, browser=True, from_agent_wallet=True) == 1
    assert run(target, max_gas=5) == 1
    assert run(target, port=9999) == 1
    assert cli_image.update_8004_image(target.name, "") == 1
    assert cli_image.update_8004_image(target.name, "base") == 1      # the chain is refused: testnet only
    assert fake.calls == []


def test_it_is_not_an_mcp_tool_and_not_reachable_from_the_server_or_the_console():
    base = pathlib.Path(__file__).resolve().parent.parent
    assert not any("update_8004" in n.lower() or "agenturi" in n.lower() for n in dir(mcp_server))
    for root in ("src/emporia", "hermes_plugin"):
        for f in (base / root).rglob("*.py"):
            if f.name in {"chain_image.py", "agent_image_cli.py", "erc8004_register.py", "parser_agent.py", "key_guard.py"}:
                continue
            text = f.read_text()
            # An import of the new modules, not the word: the console's `chain_image` route (the cached link image) is older.
            for needle in ("emporia.chain_image", "from .chain_image", "from . import chain_image", "agent_image_cli", "update_8004_image"):
                assert needle not in text, f"{f.name}: {needle}"
    from emporia import autonomy
    assert not any("8004" in t for t in autonomy.MONEY_TOOLS | autonomy.WRITE_TOOLS)
    assert "update-8004-image" in (base / "hermes_plugin/emporia/key_guard.py").read_text()
