"""`update-8004-image`, the second half: the send with a real quote and signer, the receipt checks, the strict reading of
the old registration, the browser page and the guards. A fake chain and signer; nothing is sent."""
import base64
import importlib.util
import json
import pathlib
from urllib.parse import quote

import pytest

from emporia import browser_sign as bs
from emporia import chain_image, chain_link, chain_register, erc8004, mcp_server
from emporia import erc8004_register as R
from tests.test_erc8004_update_image import (AID, OLD_IMAGE, OWNER, REGISTRY, STABLE, TX, FakeReg, _receipt, fake,  # noqa: F401
                                             registration, run, target)  # noqa: F401
from tests.test_erc8004_wallet import Signer

pytestmark = pytest.mark.skipif(not erc8004.available(), reason="eth-account is not installed")
_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_uic", pathlib.Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


class SendFake(FakeReg):
    def __init__(self):
        super().__init__()
        self.sent = []

    def pin(self):
        return (self.block_number, self.block_hash)

    def fee_data(self):
        return 10**6, 5_000_000

    def balance(self, address):
        return 10**17

    def nonce(self, address, tag="pending"):
        return 7

    def send_raw(self, raw):
        from eth_utils import keccak
        self.sent.append(bytes(raw))
        return "0x" + keccak(raw).hex()


@pytest.fixture
def owned(monkeypatch, target):  # noqa: F811
    """The agent's own wallet owns the token; the chain can quote and send."""
    signer = Signer()
    f = SendFake()
    f.owners[AID] = signer.address.lower()
    f.uris[AID] = R.data_uri(registration())
    monkeypatch.setattr(chain_register, "_reader", lambda caip2, read=None, tag="finalized": f)
    monkeypatch.setattr(chain_register, "own_wallet", lambda: signer)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    return f, signer


def test_the_send_signs_one_setagenturi_call_with_no_value_to_the_registry(owned):
    f, signer = owned
    q = chain_image.quote("base-sepolia", AID, 700_000)
    got = chain_image.send("base-sepolia", AID, 700_000, signer.address, q["calldata_digest"], q["quote"])
    tx = signer.signed_tx[0]
    assert len(signer.signed_tx) == 1 and len(f.sent) == 1 and got["tx_hash"].startswith("0x")
    assert tx["value"] == 0 and tx["to"] == REGISTRY and tx["chainId"] == 84532
    assert tx["data"] == q["calldata"] and tx["data"][:10] == "0x0af28bd3"
    assert tx["gas"] == 523_000 * 5 // 4 and tx["gas"] <= 700_000


def test_a_max_gas_below_the_estimate_is_refused(owned):
    with pytest.raises(chain_link.LinkError, match="over your --max-gas"):
        chain_image.quote("base-sepolia", AID, 100_000)
    with pytest.raises(chain_link.LinkError, match="--max-gas is required"):
        chain_image.quote("base-sepolia", AID, 0)


def test_a_registration_that_changes_between_the_quote_and_the_send_is_refused(owned):
    f, signer = owned
    q = chain_image.quote("base-sepolia", AID, 700_000)
    changed = registration()
    changed["description"] = "Someone else's words."
    f.uris[AID] = R.data_uri(changed)
    with pytest.raises(chain_link.LinkError, match="changed since you confirmed"):
        chain_image.send("base-sepolia", AID, 700_000, signer.address, q["calldata_digest"], q["quote"])
    assert f.sent == [] and signer.signed_tx == []


def test_the_owner_must_be_the_one_confirmed_and_an_agent_session_cannot_send(owned, monkeypatch):
    f, signer = owned
    q = chain_image.quote("base-sepolia", AID, 700_000)
    with pytest.raises(chain_link.LinkError, match="not the wallet you confirmed"):
        chain_image.send("base-sepolia", AID, 700_000, "0x" + "33" * 20, q["calldata_digest"], q["quote"])
    monkeypatch.setenv("HERMES_SESSION_ID", "s1")
    with pytest.raises(chain_link.LinkError, match="person's to do"):
        chain_image.send("base-sepolia", AID, 700_000, signer.address, q["calldata_digest"], q["quote"])
    assert f.sent == []


def test_an_update_already_sent_but_not_yet_safe_is_not_sent_again(target, monkeypatch, capsys):  # noqa: F811
    class Lagging(FakeReg):
        """`call` answers at the safe block; `simulate` of tokenURI (an eth_call at latest) is a block ahead."""
        def simulate(self, to, data, sender):
            if bytes(data)[:4] == R.SEL_TOKEN_URI:
                from eth_abi import encode
                return encode(["string"], [R.data_uri({**registration(), "image": R.token_picture(STABLE)})])
            return super().simulate(to, data, sender)

    safe = Lagging()
    safe.owners[AID] = OWNER
    safe.uris[AID] = R.data_uri(registration())
    monkeypatch.setattr(chain_register, "_reader", lambda c, read=None, tag="finalized": safe)
    out = chain_image.build("base-sepolia", AID)
    assert out["pending"] is True and "calldata" not in out
    assert run(target, dry_run=True) == 0
    assert "not at the safe block yet" in capsys.readouterr().out


@pytest.mark.parametrize("mutate", [
    lambda r: r["logs"].append(dict(r["logs"][0])),                                                   # two logs
    lambda r: r["logs"][0]["topics"].__setitem__(1, "0x" + hex(AID + 1)[2:].rjust(64, "0")),          # another agent's
])
def test_two_uri_updated_logs_or_a_log_for_another_agent_are_not_trusted(target, fake, mutate):  # noqa: F811
    built = chain_image.build("base-sepolia", AID)
    _receipt(fake, built["new_uri"])
    mutate(fake.receipts[TX])
    with pytest.raises(chain_link.LinkError, match="did not change this agent"):
        chain_image.confirm("base-sepolia", AID, TX, built["new_uri"])


def test_a_block_hash_mismatch_and_a_receipt_above_the_safe_block_are_not_trusted(target, fake):  # noqa: F811
    built = chain_image.build("base-sepolia", AID)
    _receipt(fake, built["new_uri"])
    fake.uris[AID] = built["new_uri"]
    fake.block_hashes[500] = "0x" + "cd" * 32
    with pytest.raises(chain_link.LinkError, match="not the chain's block"):
        chain_image.confirm("base-sepolia", AID, TX, built["new_uri"])
    _receipt(fake, built["new_uri"])
    fake.block_number = 400
    with pytest.raises(chain_link.LinkError, match="blocks behind"):
        chain_image.confirm("base-sepolia", AID, TX, built["new_uri"])


def test_tx_reads_a_transaction_already_sent_and_checks_it_is_this_agents_picture(target, fake, capsys):  # noqa: F811
    built = chain_image.build("base-sepolia", AID)
    _receipt(fake, built["new_uri"])
    fake.uris[AID] = built["new_uri"]
    assert run(target, tx=TX) == 0 and "Updated:" in capsys.readouterr().out
    wrong = R.data_uri({**registration(), "image": OLD_IMAGE})            # a receipt that left the old picture in
    _receipt(fake, wrong)
    fake.uris[AID] = wrong
    assert run(target, tx=TX) == 1
    assert "current picture" in capsys.readouterr().out
    assert run(target, tx=TX, agent_id="") == 1 and run(target, tx=TX, dry_run=True) == 1


def _uri(text):
    return R.DATA_PREFIX + base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize("extra", [',"name":"b"', ',"price":1.5', ',"v":NaN', ',"v":Infinity', ',"d":"\\ud800"'])
def test_an_old_registration_that_would_not_survive_being_written_again_is_not_touched(target, fake, extra):  # noqa: F811
    fake.uris[AID] = _uri(json.dumps(registration())[:-1] + extra + "}")
    with pytest.raises(chain_link.LinkError, match="cannot be rewritten"):
        chain_image.build("base-sepolia", AID)


def test_a_plain_text_old_registration_is_read_and_rewritten_in_the_usual_form(target, fake, capsys):  # noqa: F811
    fake.uris[AID] = "data:application/json;utf8," + quote(json.dumps(registration()))
    out = chain_image.build("base-sepolia", AID)
    assert out["form_changed"] is True and out["new_uri"].startswith(R.DATA_PREFIX)
    assert out["new_file"] == {**registration(), "image": R.token_picture(STABLE)}
    assert run(target, dry_run=True) == 0 and "plain-text form" in capsys.readouterr().out


def test_a_registration_too_large_with_the_picture_has_its_own_message(target, fake):  # noqa: F811
    fake.uris[AID] = R.data_uri({**registration(), "description": "x" * 5400})
    with pytest.raises(chain_link.LinkError, match="too large for this command") as e:
        chain_image.build("base-sepolia", AID)
    assert "bio" not in str(e.value)


def test_several_proven_links_on_the_chain_need_an_agent_id(target, fake, monkeypatch):  # noqa: F811
    link = {"site": "erc8004", "agent_registry": f"eip155:84532:{REGISTRY}", "status": "checked"}
    monkeypatch.setattr(mcp_server, "_agent_profile",
                        lambda who: {"links": [{**link, "agent_id": "5"}, {**link, "agent_id": "6"}]})
    with pytest.raises(chain_link.LinkError, match="several proven"):
        chain_image.build("base-sepolia", "")


def test_sending_needs_an_agent_id_but_a_dry_run_may_use_the_card_and_says_so(target, fake, monkeypatch, capsys):  # noqa: F811
    link = {"site": "erc8004", "agent_registry": f"eip155:84532:{REGISTRY}", "status": "checked", "agent_id": str(AID)}
    monkeypatch.setattr(mcp_server, "_agent_profile", lambda who: {"links": [link]})
    assert run(target, agent_id="", browser=True) == 1
    assert "--agent-id N is required" in capsys.readouterr().out
    assert run(target, agent_id="", from_agent_wallet=True, max_gas=5) == 1
    assert run(target, agent_id="", dry_run=True) == 0
    assert "is from" in capsys.readouterr().out


def test_options_of_other_actions_are_refused(target, fake, capsys):  # noqa: F811
    assert run(target, dry_run=True, stray=["--wait", "--signer"]) == 1
    assert "--wait, --signer do not apply" in capsys.readouterr().out
    assert fake.calls == []


def test_the_old_registration_is_printed_as_ascii_only(target, fake, capsys):  # noqa: F811
    old = registration()
    old["description"] = "hi ‮\x1b[31m\x85 there \x7f"
    fake.uris[AID] = R.data_uri(old)
    assert run(target, dry_run=True) == 0
    out = capsys.readouterr().out
    for bad in ("‮", "\x1b", "\x85", "\x7f"):
        assert bad not in out


# -- the browser page ----------------------------------------------------------------------------------------------
def _page_tx(fake):  # noqa: F811
    out = chain_image.build("base-sepolia", AID)
    return {"chain_id": 84532, "to": REGISTRY, "data": out["calldata"],
            "function": "setAgentURI(uint256 agentId, string newURI)"}


def test_the_page_decodes_setagenturi_and_shows_the_new_picture(target, fake):  # noqa: F811
    tx = _page_tx(fake)
    call = bs.describe_call(tx)
    assert call["kind"] == "set_uri" and call["agent_id"] == AID and call["image"] == R.token_picture(STABLE)
    rows = dict(call["rows"])
    assert rows["Identity"] == f"ERC-8004 agent #{AID}" and rows["Name"] == "kestrel" and rows["Stable id"] == STABLE
    page = bs.SendPage(tx, chain_label="Base Sepolia (testnet)", agent_name="kestrel", summary="s").render("n0nce")
    assert "Update the picture of kestrel&rsquo;s ERC-8004 identity #10727" in page and "Send the update" in page
    assert f'<img src="{R.token_picture(STABLE)}"' in page and "could not be read here" not in page
    assert "Send the registration" not in page and "setAgentURI" in page


def test_a_call_that_is_not_a_clean_encoding_is_shown_raw_only(target, fake):  # noqa: F811
    tx = _page_tx(fake)
    loose = {**tx, "data": tx["data"] + "00" * 32}
    assert bs.describe_call(loose) is None
    page = bs.SendPage(loose, chain_label="Base Sepolia (testnet)", agent_name="kestrel", summary="s").render("n0nce")
    assert "could not be read here" in page


# -- the guards ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("command", [
    "emporia agent update-8004-image beta --chain base-sepolia --dry-run",
    "hermes emporia agent update-8004-image beta --chain base-sepolia --agent-id 10784 --from-agent-wallet --max-gas 400000",
    "python -c 'from emporia import chain_image; chain_image.build(\"base-sepolia\", 1)'",
])
def test_the_key_guard_blocks_the_command_and_its_module_for_an_agents_terminal(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out and out["action"] == "block", command
