"""`emporia agent update-8004-image NAME --chain base-sepolia [--agent-id N] [--browser | --from-agent-wallet --max-gas N]
[--dry-run]`: replace the picture inside an agent's existing ERC-8004 registration with its current generated picture.

A person's command (never an MCP tool): it needs a terminal, is refused in an agent's session and while an unattended
turn is live, and pays gas only (`value` 0). The call is the identity registry's `setAgentURI(uint256,string)`, sent by
the token's owner: through the person's browser wallet (`--browser`, the same one-shot local page as `register-8004`;
the CLI never sees a key) or by the agent's own wallet when that wallet owns the token (`--from-agent-wallet`).
Without either, or with `--dry-run`, it prints the call and the old and new registration files and sends nothing.
The chain logic is in `chain_image`; the guards and printing helpers are `agent_card_cli`'s.
"""
from __future__ import annotations

import json
from typing import Any

from emporia import agent_card_cli as C


def _p(msg: str) -> None:
    print(f"agent update-8004-image: {msg}")


def stray_flags(a: Any) -> list[str]:
    """Options of other `emporia agent` actions that were given with this one (the parser takes them all)."""
    return [f for f, v in (("--wait", a.wait), ("--signer", a.signer), ("--no-image", a.no_image),
                           ("--signature", a.signature), ("--issued-at", a.issued_at), ("--handle", a.handle),
                           ("--style", a.style), ("--text", a.text), ("--bio", a.bio), ("--post", a.post),
                           ("--out", a.out), ("--draft", a.draft), ("--agent", a.agent)) if v]


def _check_flags(browser: bool, from_agent_wallet: bool, max_gas: int, dry_run: bool, port: int, listen: str, chain: str,
                 tx: str = "", agent_id: str = "", stray: Any = ()) -> str:
    if stray:
        return f"{', '.join(stray)} {'does' if len(stray) == 1 else 'do'} not apply to update-8004-image"
    if tx and (browser or from_agent_wallet or dry_run or max_gas):
        return "--tx reads a transaction already sent: do not give --browser, --from-agent-wallet, --max-gas or --dry-run with it"
    if (port or listen != "auto") and not browser:
        return "--port and --listen go with --browser"
    if not chain:
        return "--chain is required (base-sepolia is the only one open for now)"
    if browser and from_agent_wallet:
        return "give one of --browser (your wallet owns the identity) or --from-agent-wallet (the agent's own wallet owns it)"
    if max_gas and not from_agent_wallet:
        return "--max-gas goes with --from-agent-wallet"
    if (tx or ((browser or from_agent_wallet) and not dry_run)) and not str(agent_id or "").strip():
        return "--agent-id N is required here (the card's number is not trusted to decide what gets sent or read)"
    return ""


def _print_files(out: dict[str, Any]) -> None:
    print("\n  Registration now on-chain:")
    print(_indent(out["old_file"]))
    print("\n  Registration after the update (only `image` differs):")
    print(_indent(out["new_file"]))


def _indent(doc: dict[str, Any]) -> str:
    """The file as ASCII only (non-ASCII text as \\u escapes): what is on-chain is a stranger's text, and a control,
    bidi or ANSI character must not reach the terminal."""
    text = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True).replace("\x7f", "?")
    return "\n".join("    " + line for line in text.splitlines())


def _print_call(name: str, out: dict[str, Any]) -> bool:
    """The call in words. True when there is nothing to do (the registration already carries the picture)."""
    print(f"  Update {name}'s picture in ERC-8004 #{out['agent_id']} on {out['chain_label']}\n")
    print("  " + out["explain"] + "\n")
    print(f"    identity:   #{out['agent_id']}, owned by {out['owner']}")
    print(f"    registry:   {out['registry']}  (the ERC-8004 identity registry, chain id {out['chain_id']})")
    if out.get("id_from_card"):
        print(f"    (the number #{out['agent_id']} is from {name}'s card on its relay, which is not trusted for what gets "
              "sent: sending needs --agent-id)")
    if out["already"]:
        print("\n  The registration already carries this picture: nothing to do.")
        return True
    if out.get("pending"):
        print("\n  The chain's latest block already holds the new registration; it is not at the safe block yet. "
              "Nothing is sent. Read it once it is final with --tx HASH (the explorer lists the transaction).")
        return True
    if out.get("form_changed"):
        print("    note:       the old registration is stored in a plain-text form; the new one is written in the usual "
              "base64 form (the fields are the same)")
    print(f"    function:   {out['function']}, selector {out['selector']}")
    print("    value:      0 (gas only)")
    print(f"    checked:    the registry would accept it from the owner (simulated now); about {out['gas_estimate']:,} gas")
    _print_files(out)
    print(f"\n    calldata:   {out['calldata']}")
    return False


def update_8004_image(name: str, chain: str, agent_id: str = "", yes: bool = False, browser: bool = False,
                      from_agent_wallet: bool = False, max_gas: int = 0, dry_run: bool = False, port: int = 0,
                      listen: str = "auto", stray: Any = (), tx: str = "") -> int:
    t = C._link_target("update-8004-image", name)      # no such agent, or an unattended turn is live
    if t is None:
        return 1
    if C._refuse_in_agent_session("update-8004-image"):
        return 1
    if why := _check_flags(browser, from_agent_wallet, max_gas, dry_run, port, listen, chain, tx, agent_id, stray):
        _p(why)
        return 1
    if not C._cli()._persons_terminal():
        _p("replacing a registration is the person's act: run it in your own terminal. (--yes does not stand in for it.)")
        return 1
    if tx:
        from emporia import erc8004_register as reg
        if why := reg.tx_problem(tx):
            _p(why)
            return 1
        return _after(t, name, chain, {"agent_id": str(agent_id).strip(), "new_uri": ""}, tx.strip())
    if browser and not dry_run and C._refuse_with_desktop_control("update-8004-image", "--browser has a browser wallet send", t):
        return 1
    if from_agent_wallet and not dry_run and C._refuse_with_desktop_control(
            "update-8004-image", "--from-agent-wallet sends from the agent's wallet", t):
        return 1
    sending = (browser or from_agent_wallet) and not dry_run
    if sending and from_agent_wallet:
        out = C._chain_run(t, "quote", chain, agent_id, max_gas or 0, mod="chain_image")
    else:
        out = C._chain_run(t, "build", chain, agent_id, mod="chain_image")
    if not out.get("success"):
        _p(str(out.get("error")))
        return 1
    if _print_call(name, out):
        return 0
    cmd = f"emporia agent update-8004-image {name} --chain {C._cmd_chain(out['chain'])} --agent-id {out['agent_id']}"
    if not sending:
        print("\n  Nothing was sent." + ("" if dry_run else f" To send it: {cmd} --browser (your wallet owns the identity) "
                                         f"or {cmd} --from-agent-wallet --max-gas N (the agent's own wallet does)."))
        return 0
    if from_agent_wallet:
        return _from_agent_wallet(t, name, chain, out, max_gas)
    return _in_browser(t, name, chain, out, yes, port, listen)


def _from_agent_wallet(t: C._Target, name: str, chain: str, out: dict[str, Any], max_gas: int) -> int:
    from emporia import chain_send
    for line in chain_send.describe(out["quote"]):
        print("    " + line)
    if not C._ask_to_send(f"Send it from {out['wallet']} on {out['chain_label']}? [y/N]"):
        return 0
    sent = C._chain_run(t, "send", chain, out["agent_id"], max_gas, out["owner"], out["calldata_digest"], out["quote"],
                        mod="chain_image")
    if not sent.get("success"):
        _p(str(sent.get("error")))
        if sent.get("timeout"):
            print(f"  The wallet is {out['wallet']}.")
            print("  The wallet may already have sent the transaction. Look at its address on the block explorer before "
                  "running this again: a repeat could send a second update.")
            if sent.get("tx_hash"):
                print(f"  The transaction, if it was sent, is {sent['tx_hash']}: read it with --tx {sent['tx_hash']}.")
        return 1
    print(f"  Sent transaction {sent['tx_hash']} from {sent['wallet']}.")
    return _after(t, name, chain, out, sent["tx_hash"])


def _in_browser(t: C._Target, name: str, chain: str, built: dict[str, Any], yes: bool, port: int, listen: str) -> int:
    """`--browser`: one local page that has the owner's wallet send the call, then read the result."""
    from emporia import browser_sign
    cli = C._cli()
    addr = C._browser_listen("update-8004-image", port, listen)
    if addr is None:
        return 1
    if not yes and cli.prompt(f"Open the page that asks your wallet to send this on {built['chain_label']}? [y/N]",
                              "n").lower() not in ("y", "yes"):
        print("  nothing sent.")
        return 0
    summary = (f"Sends setAgentURI to the ERC-8004 identity registry {built['registry']} on {built['chain_label']}, for "
               f"identity #{built['agent_id']}. Pick the account that owns the identity ({built['owner']}) in your wallet; "
               f"the registry refuses any other. It replaces the picture in {name}'s registration and nothing else; "
               "ownership and funds do not change and no value is sent. Emporia sends nothing itself; your wallet shows "
               "the gas" + (" (test ETH)." if "testnet" in built["chain_label"] else ".")
               + " Your wallet shows this call as raw data; this page shows it decoded.")
    try:
        page = browser_sign.SendPage({"chain_id": built["chain_id"], "to": built["registry"], "data": built["calldata"],
                                      "function": "setAgentURI(uint256 agentId, string newURI)"},
                                     chain_label=built["chain_label"], agent_name=name, summary=summary, port=port,
                                     listen=addr).start()
    except browser_sign.BrowserSignError as e:
        _p(str(e))
        return 1
    C._announce_page(page, chain_label=built["chain_label"], registry=built["registry"], what="transaction",
                     lead=f"Open this page in the browser that has your wallet. It works while this command runs "
                     f"(up to {int(page.timeout // 60)} min); Ctrl-C cancels.")
    try:
        got = page.wait()
    except browser_sign.BrowserSignError as e:
        _p(str(e))
        return 1
    except KeyboardInterrupt:
        page.close()
        print("\n  cancelled. Nothing was sent from here, but your wallet may already have sent the transaction: look at "
              "its account on the block explorer before running this again (a repeat could send a second update). "
              "If it did, read it with --tx HASH.")
        return 1
    print(f"  Your wallet sent transaction {got['tx_hash']} from {got['account']}.")
    return _after(t, name, chain, built, got["tx_hash"])


def _after(t: C._Target, name: str, chain: str, built: dict[str, Any], tx: str) -> int:
    """Wait for the receipt to reach the safe block, then check the token's registration equals the one sent."""
    from emporia import networks

    def ask() -> dict[str, Any]:
        return C._chain_run(t, "confirm", chain, built["agent_id"], tx, built["new_uri"], mod="chain_image")

    out = C._wait_for(ask, lambda o: bool(o.get("success")) or not C._not_yet(o), "the transaction to be safe",
                      f"emporia agent update-8004-image {name} --chain {C._cmd_chain(chain)} --agent-id {built['agent_id']} "
                      f"--tx {tx}")
    if out is None:
        return 1
    if not out.get("success"):
        _p(str(out.get("error")))
        print(f"  The transaction is {tx}.")
        return 1
    print(f"  Updated: ERC-8004 #{out['agent_id']}'s registration on-chain equals the new one (read at block "
          f"{out['read_at_block']}; the update is in block {out['block_number']}).")
    n = networks.NETWORKS.get(out["chain"])
    reg_addr = networks.ERC8004_REGISTRIES.get(out["chain"], "")
    if n and n.explorer:
        print(f"    {'transaction:':<14}{n.explorer}{tx}")
    if n and n.token_explorer and reg_addr:
        print(f"    {'identity:':<14}{n.token_explorer.format(addr=reg_addr, id=out['agent_id'])}")
    print("  The dashboard keeps what it read from the chain in memory for 10 minutes, per console process; no file is "
          f"cached for {name}, so there is nothing to refresh here. It shows the new picture on its next read.")
    return 0
