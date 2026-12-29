"""`emporia wallet` and switching to mainnet."""

from __future__ import annotations

from emporia import spend_limits
import argparse
import os
from pathlib import Path
from emporia.cli.common import _TTY, _person_sets, _persons_terminal, ask, choose, health, installer, profiles_root, prompt, prompt_cents


def cmd_wallet(args: argparse.Namespace) -> int:
    from emporia.networks import NETWORKS, family, label, mainnet_unlocked, resolve_list, stablecoin_balance

    if getattr(args, "dir", ""):
        return _wallet_dir(args)
    if not args.name:
        args.name = _pick_agent() if _TTY else ""
    if not args.name:
        print("wallet: name the agent (emporia wallet show NAME)")
        return 1
    if not args.action:
        args.action = choose(f"{args.name}'s wallets:", [
            ("show", "Show addresses, networks, balances and limits"),
            ("create", "Create a wallet"),
            ("limits", "Change where it may pay and how much"),
            ("import", "Bring in a wallet it already has (phrase, private key, key file)"),
            ("store", "Move its wallet keys into its .env (Hermes hides .env from the agent's tools)"),
            ("backup", "Write down its recovery phrase, then remove it from this machine"),
            ("mainnet", "Allow or stop real-money (mainnet) payments — testnets only by default"),
            ("register", "Register where it is paid (its wallets, or an address you give)"),
            ("accept", "Choose the networks it takes payment on"),
        ]) if _TTY else "show"
    profile, agent_id, env = _agent(args.name)
    if not env:
        print(f"wallet: {args.name} is not an Emporia agent profile under {profiles_root()} "
              f"(emporia setup agent {args.name})")
        return 1
    dotenv = installer().harvest_env(profile)

    if args.action == "create":
        before = {f: _wallet_address(profile, agent_id, f == "svm") for f in ("evm", "svm")}
        args.wallet = args.wallet or args.evm
        default = "solana" if before["evm"] and not before["svm"] else "evm"
        if not (args.wallet or args.solana or args.import_phrase) and _TTY:
            if before["evm"] and before["svm"]:
                print(f"{args.name} already has both wallets; keys are never replaced.")
                _finish_wallet(profile, args.name)
                return 0
            modes = [m for m in WALLET_MODES[1:] if m[0] != "solana" or not before["svm"]]
            mode = choose("Which wallets?", modes, [k for k, _ in modes].index(default))
        elif not (args.wallet or args.solana or args.import_phrase):
            mode = "evm"
        else:
            mode = _wallet_mode(args)
        made = _make_wallets(profile, agent_id, mode)
        for kind, address in made.items():
            name = "Solana" if kind == "svm" else "EVM"
            print(f"{name} wallet {'(already there)' if before[kind] else 'created'}: {address}")
            if not before[kind]:
                for n in NETWORKS.values():
                    if n.family == kind and n.testnet and n.faucet:
                        print(f"  fund on {label(n.caip2)}: {n.faucet}")
        if not args.register and _TTY and health():
            args.register = ask("Register them on the relay as where it is paid?", True)
        if args.register:
            _register_wallets(profile, agent_id, list(made))
        _finish_wallet(profile, args.name)
        print(f"Next: `emporia wallet limits {args.name} --networks ...` to choose where it may pay.")
        return 0

    if args.action in ("pending", "release"):
        return _wallet_pending(profile, agent_id, args)

    if args.action == "import":
        return _import_wallet(args, profile, agent_id)

    if args.action == "accept":    # the networks others may pay it on: its person's setting
        from emporia import accept_networks
        if (args.networks or args.add or args.remove or args.clear) and not _person_sets(
                "wallet accept", typed=f"wallet accept {args.name} --networks LIST"):
            return 1               # reading the list stays open
        return accept_networks.cmd_accept(args, profile, agent_id, dotenv)

    if args.action == "backup":    # P175: show a stored phrase once, then remove it
        return _backup_phrase(profile, agent_id)

    if args.action == "mainnet":   # P177: real money, only by a person, with a warning
        return _set_mainnet(profile, agent_id, args.name, dotenv, lock=args.lock)

    if args.action == "store":     # P165: key files into the profile .env
        from emporia import agent_wallet as aw
        from emporia.identity import keyfile_stem
        key_dir = _key_file(profile, agent_id, "identity").parent
        stem = keyfile_stem(agent_id)
        # P175: the keys only. A recovery phrase is backed up and removed, not moved.
        items = [(fam, f, aw.env_value(fam, f.read_bytes())) for fam, f in
                 (("evm", key_dir / f"{stem}.x402.secp256k1"), ("svm", key_dir / f"{stem}.x402.ed25519"))
                 if f.exists()]
        if not items:
            print(f"wallet store: {args.name} has no wallet key files to move")
            return 1
        rc = _move_to_env(profile, items, True if args.remove_files else None)
        if _phrase_state(profile, agent_id) == "file":
            print(f"  Its recovery phrase is still stored beside the keys. In your own terminal: "
                  f"emporia wallet backup {args.name}")
        return rc

    if args.action == "register" and (args.address or args.solana_address):
        # Paid at a wallet Emporia holds no key for (a hardware wallet, an app): where its pay goes is its person's.
        if not _person_sets("wallet register --address", typed=f"wallet register {args.name} --address ADDRESS"):
            return 1
        return _register_addresses(profile, agent_id, args.address, args.solana_address)
    if args.action == "register" and _TTY and ask(
            "Be paid at an address you give (a wallet whose key stays elsewhere)?", False):
        return _register_addresses(profile, agent_id, prompt("EVM address (0x…, Enter to skip)"),
                                   prompt("Solana address (Enter to skip)"))
    if args.action == "register":
        kinds = [k for k, solana in (("evm", False), ("svm", True)) if _wallet_address(profile, agent_id, solana)]
        if not kinds:
            print(f"wallet: {args.name} has no wallet to register (emporia wallet create {args.name})")
            return 1
        _register_wallets(profile, agent_id, kinds)
        return 0

    if args.action == "limits" and _TTY and not (args.networks or args.max_payment_cents is not None
                                                  or args.max_daily_cents is not None
                                                  or args.approve_above_cents is not None):
        fams = [f for f in ("evm", "svm") if _wallet_address(profile, agent_id, f == "svm")]
        current = resolve_list(dotenv.get("EMPORIA_X402_PAY_NETWORKS", ""))
        args.networks = ",".join(_choose_networks(fams, current, mainnet_unlocked(dotenv))) or ""
        args.max_payment_cents = prompt_cents(
            "Largest single payment", spend_limits.max_payment(dotenv))
        args.max_daily_cents = prompt_cents(
            "Most it may spend in 24 hours", spend_limits.max_daily(dotenv))
        args.approve_above_cents = prompt_cents(
            "Ask you before any single payment above (0 = always ask)",
            spend_limits.approval_or_suggested(dotenv))
    if args.action == "limits":
        updates = _limit_updates(args, dotenv, args.name,
                                 lambda solana: bool(_wallet_address(profile, agent_id, solana)))
        if updates is None:
            return 1
        changed = merge_env_file(profile / ".env", updates)
        for k in updates:
            print(f"  {k}={updates[k]}{'' if k in changed else '  (unchanged)'}")
        if {spend_limits.MAX_PAYMENT_SETTING, spend_limits.MAX_DAILY_SETTING} & set(changed) \
                and installer().sync_mcp_costs(profile):
            print("  Hermes's price and chat limit on the paying tools follow these limits (mcp_servers.emporia).")
        if changed:
            installer().print_restart_instructions([profile])
        return 0

    # show
    print(f"Wallets for {agent_id}  ({profile})")
    allowed = resolve_list(dotenv.get("EMPORIA_X402_PAY_NETWORKS", ""))
    for kind, solana, name in (("evm", False, "EVM"), ("svm", True, "Solana")):
        address = _wallet_address(profile, agent_id, solana)
        if not address:
            print(f"  {name:7} none — emporia wallet create {args.name}{' --solana' if solana else ''}")
            continue
        print(f"  {name:7} {address}")
        for n in [n for n in allowed if family(n) == kind]:
            bal = stablecoin_balance(n, address) if not args.offline else None
            print(f"          pays on {label(n)}" + (f": {bal:,.2f} USDC" if bal is not None else ""))
    if not allowed:
        print(f"  pays on no network — emporia wallet limits {args.name} --networks base-sepolia")
    print(f"  mainnet {'UNLOCKED — it may pay real money' if mainnet_unlocked(dotenv) else 'locked — testnets only'}")
    approve = spend_limits.approval_threshold(dotenv)
    print(f"  limits  ${spend_limits.max_payment(dotenv) / 100:.2f} a payment, "
          f"${spend_limits.max_daily(dotenv) / 100:.2f} a day; "
          + ("asks you before every payment (mainnet)" if mainnet_unlocked(dotenv)
             else f"asks you above ${approve / 100:.2f}" if approve is not None else "never asks you"))
    h = health()
    if h:
        offered = [label(n) for n in h.get("x402_networks") or []]
        print(f"  relay   takes USDC on {', '.join(offered) or 'no network'}"
              + (f"; Tempo on {label(h['tempo_network'])}" if h.get("tempo_network") else ""))
    from emporia import profile_paths
    _payments(_key_file(profile, agent_id, "identity").parent, agent_id, args.offline, profile_paths.of(profile).data,
              args.name)
    return 0


def _payments(key_dir: Path, agent_id: str, offline: bool, turns: Path | None, name: str = "") -> None:
    """What became of the agent's payments. `turns`: the folder where the plugin keeps a Hermes profile's live turns (while
    one runs the reader may be the agent), None for an agent Hermes does not run."""
    from emporia import autonomy, identity, payment_review
    with identity.keys_in(key_dir):
        payment_review.print_for_person(agent_id, offline,
                                        told=_persons_terminal() and autonomy.none_live(turns), name=name)


def _finish_wallet(profile: Path, name: str) -> None:
    """What an agent that got its wallet after setup still lacks, told and never set here: `wallet create` needs only a
    person's yes, so it must loosen none of their other settings. The money tools and how it gives blessings are each
    their own command."""
    from emporia import blessing, features as F, profile_paths
    held = installer().harvest_env(profile)
    try:
        on = F.enabled_from(held, profile_paths.of(profile).keys_dir(held))
    except F.FeatureError as e:
        print(f"features: {e}")
        return
    if "money" not in on:
        print(f"{name}'s money tools are off. `emporia features on money --agent {name}` turns them on: it can then pay "
              "and be paid in USDC and give blessings, inside its spending limits and on the networks you allow.")
    print(f"Blessings (small gifts of USDC) are now `{blessing.mode(held)}`. To change that: "
          f"`emporia setup agent {name} --blessings own|ask|off [--blessing-amount 0.03]`.")


def _widening(updates: dict[str, str], dotenv: dict[str, str]) -> list[str]:
    """What in `updates` LOOSENS the agent's own limits (a cap raised, a network added, "ask me above" raised): those
    changes are a person's; lowering a cap, dropping a network or asking sooner is the agent's to do for itself."""
    from emporia.networks import resolve_list
    wide: list[str] = []
    for setting, now in ((spend_limits.MAX_PAYMENT_SETTING, spend_limits.max_payment),
                         (spend_limits.MAX_DAILY_SETTING, spend_limits.max_daily)):
        if setting in updates:
            try:
                if int(updates[setting]) > now(dotenv):
                    wide.append(setting)
            except ValueError:               # a current value nobody can read: not a thing to compare against
                wide.append(setting)
    if spend_limits.APPROVAL_SETTING in updates:
        try:
            before = spend_limits.approval_threshold(dotenv)       # None: it never asks, so any threshold is tighter
            if before is not None and int(updates[spend_limits.APPROVAL_SETTING]) > before:
                wide.append(spend_limits.APPROVAL_SETTING)
        except ValueError:
            wide.append(spend_limits.APPROVAL_SETTING)
    if "EMPORIA_X402_PAY_NETWORKS" in updates and set(resolve_list(updates["EMPORIA_X402_PAY_NETWORKS"])) - set(
            resolve_list(dotenv.get("EMPORIA_X402_PAY_NETWORKS", ""))):
        wide.append("EMPORIA_X402_PAY_NETWORKS")
    return wide


def _limit_updates(args: argparse.Namespace, dotenv: dict[str, str], name: str, has_wallet) -> dict[str, str] | None:
    """The settings `wallet limits` changes, checked; None (after saying why) when nothing can be saved. One
    reading of the flags for a Hermes profile and for `--dir KEYDIR`. `has_wallet(solana)`: a wallet of that family
    exists (only to say a network has none yet). `name`: what follows `emporia wallet create` in a hint."""
    from emporia.networks import NETWORKS, family, label, mainnet_unlocked, resolve_list
    updates: dict[str, str] = {}
    if args.networks:
        nets = resolve_list(args.networks)
        unknown = [n for n in nets if family(n) is None]
        if unknown:
            print(f"wallet: unknown network(s) {', '.join(unknown)} — use a CAIP-2 id or one of "
                  f"base-sepolia, base, solana-devnet, solana, tempo-moderato, tempo")
            return None
        read_only = [n for n in nets if n in NETWORKS and not NETWORKS[n].payments]
        if read_only:
            print(f"wallet: {', '.join(label(n) for n in read_only)} is read-only: Emporia does not pay on it")
            return None
        if _locked_out(nets, mainnet_unlocked(dotenv), name):
            return None
        for n in nets:
            if not has_wallet(family(n) == "svm"):
                print(f"  ! no {'Solana' if family(n) == 'svm' else 'EVM'} wallet yet for {label(n)} "
                      f"— emporia wallet create {name}{' --solana' if family(n) == 'svm' else ''}")
        updates["EMPORIA_X402_PAY_NETWORKS"] = ",".join(nets)
    if args.max_payment_cents is not None:
        updates[spend_limits.MAX_PAYMENT_SETTING] = str(args.max_payment_cents)
    if args.max_daily_cents is not None:
        updates[spend_limits.MAX_DAILY_SETTING] = str(args.max_daily_cents)
    if args.approve_above_cents is not None:
        updates[spend_limits.APPROVAL_SETTING] = str(args.approve_above_cents)
    if not updates:
        print("wallet limits: give --networks, --max-payment-cents, --max-daily-cents and/or "
              "--approve-above-cents")
        return None
    if (wide := _widening(updates, dotenv)) and not _person_sets(
            "wallet limits", typed=f"wallet limits {name} (raising {', '.join(wide)})"):
        return None                  # lowering a cap or dropping a network stays open; loosening is a person's
    return updates


def _wallet_dir(args: argparse.Namespace) -> int:
    """`emporia wallet show|create|limits --dir KEYDIR`: the wallet of an agent Hermes does not run. The keys are
    the `*.x402.*` files in that folder, the limits are lines of its `emporia.env`; a host config printed after
    (`emporia agent mcp-config HOST KEYDIR`) carries the networks and caps. Nothing outside the folder is read or
    written. A recovery phrase, an import, mainnet and the signer are a Hermes agent's profile commands."""
    from emporia import agent_init, host_configs
    from emporia.networks import NETWORKS, family, label, mainnet_unlocked, resolve_list, stablecoin_balance
    if args.action not in ("", "show", "create", "limits"):
        print(f"wallet: --dir KEYDIR takes show, create and limits; `{args.action}` is for a Hermes agent's profile")
        return 1
    try:
        key_dir = Path(args.dir).expanduser()
        held = host_configs.agent_settings(key_dir)
    except host_configs.ConfigError as e:
        print(f"wallet: {e}")
        return 1
    agent_id = held["EMPORIA_AGENT_ID"]

    def address(solana: bool) -> str | None:
        return _address_in(key_dir, agent_id, solana)

    if args.action == "create":
        if not (args.wallet or args.evm or args.solana):
            args.evm = True
        for solana in (False, True):
            if not (args.solana if solana else (args.evm or args.wallet)):
                continue
            was = address(solana)
            now = was or _create_in(key_dir, agent_id, solana)
            if not now:
                continue
            print(f"{'Solana' if solana else 'EVM'} wallet {'(already there)' if was else 'created'}: {now}")
            for n in ([] if was else NETWORKS.values()):
                if n.family == ("svm" if solana else "evm") and n.testnet and n.faucet:
                    print(f"  fund on {label(n.caip2)}: {n.faucet}")
        print(f"Next: `emporia wallet limits --dir {key_dir} --networks ...` to choose where it may pay.")
        return 0
    if args.action == "limits":
        updates = _limit_updates(args, held, f"--dir {key_dir}", lambda solana: bool(address(solana)))
        if updates is None:
            return 1
        agent_init.write_env(key_dir, {**held, **updates})
        for k, v in updates.items():
            print(f"  {k}={v}")
        print(f"  Saved in {key_dir / agent_init.ENV_FILE}. Print the host's config again "
              f"(`emporia agent mcp-config HOST {key_dir}`), put it in the host and restart the host: it carries these.")
        return 0
    print(f"Wallets for {agent_id}  ({key_dir})")
    allowed = resolve_list(held.get("EMPORIA_X402_PAY_NETWORKS", ""))
    for kind, solana, wname in (("evm", False, "EVM"), ("svm", True, "Solana")):
        addr = address(solana)
        if not addr:
            print(f"  {wname:7} none — emporia wallet create --dir {key_dir}{' --solana' if solana else ''}")
            continue
        print(f"  {wname:7} {addr}")
        for n in [n for n in allowed if family(n) == kind]:
            bal = stablecoin_balance(n, addr) if not args.offline else None
            print(f"          pays on {label(n)}" + (f": {bal:,.2f} USDC" if bal is not None else ""))
    if not allowed:
        print(f"  pays on no network — emporia wallet limits --dir {key_dir} --networks base-sepolia")
    print(f"  mainnet {'UNLOCKED' if mainnet_unlocked(held) else 'locked — testnets only'}")
    print(f"  limits  ${spend_limits.max_payment(held) / 100:.2f} a payment, ${spend_limits.max_daily(held) / 100:.2f} a day")
    _payments(key_dir, agent_id, args.offline, None)
    return 0


def _set_mainnet(profile: Path, agent_id: str, name: str, dotenv: dict[str, str], lock: bool) -> int:
    """P177: let an agent pay real money, or stop it. Unlocking is a person's
    decision, made in their own terminal after a warning; locking is always
    allowed and drops its mainnet networks."""
    from emporia.networks import MAINNET_VAR, is_testnet, label, mainnet_unlocked, resolve_list
    nets = resolve_list(dotenv.get("EMPORIA_X402_PAY_NETWORKS", ""))
    if lock:
        keep = [n for n in nets if is_testnet(n)]
        merge_env_file(profile / ".env", {MAINNET_VAR: "0", "EMPORIA_X402_PAY_NETWORKS": ",".join(keep)})
        dropped = [label(n) for n in nets if n not in keep]
        print(f"{name}: mainnet locked — it pays on testnets only"
              + (f" (no longer on {', '.join(dropped)})" if dropped else "") + ".")
        installer().print_restart_instructions([profile])
        return 0
    if mainnet_unlocked(dotenv):
        print(f"{name} may already pay on mainnet. Lock it again: emporia wallet mainnet {name} --lock")
        return 0
    if not _persons_terminal():
        print("wallet mainnet: run this yourself, in your own terminal — only a person turns on real money.")
        return 1
    # P203: real money is paid from behind the signer, whose rules the agent cannot change.
    if dotenv.get("EMPORIA_SIGNER_URL"):
        print(f"wallet mainnet: {name}'s wallet is behind the signer, so its rules are kept there. On the "
              f"signer's machine, as its user: emporia signer policy {name} mainnet")
        return 1
    if os.getenv("EMPORIA_ALLOW_HOT_AGENT_WALLET", "").strip() != "1":
        print(f"wallet mainnet: real money is paid only from behind the signer — here {name}'s keys and limits "
              f"are in its own profile, where its process (and any tool of its) reaches them.")
        surl = _signer_url(_signer_args(""))
        if not ask(f"Move {name}'s wallet behind the signer now?", True):
            print(f"  Later: emporia signer add {name}   (docs/agent-security-setup.md § The signer)")
            return 1
        if not _signer_up(surl) and _signer_daemon(_signer_args("start"), surl) != 0:
            return 1
        if _signer_up(surl).get("uid") == os.getuid():
            print("  ! The signer runs as you: the rules hold, but your processes can still read its keys. For real "
                  "money run it as its own user or container (docs/agent-security-setup.md § The signer).")
        if _signer_add(_signer_args("add", name), surl) != 0:
            return 1
        return _signer_policy(_signer_args("policy", name, ["mainnet"]))
    role, backend = profile_role(profile, True), _backend(profile)
    if role != "marketplace" and backend == "local":
        print(f"wallet mainnet: {name} has a wallet and a terminal on the same disk as its keys. Make it a "
              f"marketplace agent first (emporia role {name} marketplace), or give it a sandboxed backend.")
        return 1
    cap = spend_limits.max_payment(dotenv)
    day = spend_limits.max_daily(dotenv)
    print(f"""
  Mainnet means real money. Before {name} may pay with it:
    · Test on testnets first. Emporia is young and has not been audited.
    · A payment cannot be taken back. Deals with money are
      regulated in many places — check yours.
    · Its caps still apply: ${cap / 100:.2f} a payment, ${day / 100:.2f} a day. Keep them small.
    · It asks you before EVERY mainnet payment, whatever the threshold below says (Hermes's approval prompt).
    · Fund its wallet with only what you are ready to lose.""")
    if prompt(f"Type the agent's name ({name}) to let it pay real money").strip() != name:
        print("Not unlocked: it still pays on testnets only.")
        return 1
    merge_env_file(profile / ".env", {MAINNET_VAR: "1"})
    fams = [f for f in ("evm", "svm") if _wallet_address(profile, agent_id, f == "svm")]
    chosen = _choose_networks(fams, nets, mainnet=True)
    merge_env_file(profile / ".env", {"EMPORIA_X402_PAY_NETWORKS": ",".join(chosen)})
    print(f"{name}: mainnet unlocked; pays on {', '.join(label(n) for n in chosen) or 'no network'}. "
          f"Lock it again any time: emporia wallet mainnet {name} --lock")
    installer().print_restart_instructions([profile])
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.identity import _key_file, _move_to_env
from emporia.cli.roles import _backend, profile_role
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.signer import _signer_args, _signer_up, _signer_url
from emporia.cli.signer_add import _signer_add, _signer_policy
from emporia.cli.signer_manage import _signer_daemon
from emporia.cli.wallet import WALLET_MODES, _address_in, _agent, _create_in, _backup_phrase, _make_wallets, _phrase_state, _wallet_address, _wallet_mode
from emporia.cli.wallet_import import _choose_networks, _import_wallet, _locked_out, _pick_agent, _register_addresses, _register_wallets, _wallet_pending
