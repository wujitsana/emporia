"""The signer's backup, restore, policy and adding an identity."""

from __future__ import annotations

from emporia import profile_paths
from emporia import spend_limits
import argparse
import os
import re
from pathlib import Path
from emporia.cli.common import _persons_terminal, installer, profile_dir, prompt

#: `<agent>.x402.*` files that are the agent's own records, not key material: they stay in the profile on a move.
_AGENT_RECORDS = (".x402.inflight.json", ".x402.blessings.json", ".x402.receipts.json")


def _signer_backup(args: argparse.Namespace) -> int:
    """P293 (2c): `emporia signer backup NAME --out PATH` — the agent's keys the
    signer holds, sealed under a passphrase, for its person to keep off this
    machine. Run from the signer's side, in the person's own terminal."""
    import getpass

    from emporia import signer
    from emporia.identity import _write_secret_atomically
    if not _persons_terminal():
        print("signer backup: only a person backs up an agent's keys, in their own terminal.")
        return 1
    if not args.name or not (signer.agent_dir(args.name) / "policy.json").exists():
        print(f"signer backup: the signer holds no agent {args.name!r}")
        return 1
    out = Path(args.out).expanduser() if args.out else None
    if out is None or out.exists() or not out.parent.is_dir():
        print("signer backup: --out PATH, a file that does not exist yet in a folder that does")
        return 1
    phrase = getpass.getpass("  A passphrase for the backup (12 characters or more; nothing is shown): ")
    if getpass.getpass("  Again: ") != phrase:
        print("signer backup: the two did not match; nothing written")
        return 1
    try:
        data, notes = signer.backup(args.name, phrase)
    except ValueError as e:
        print(f"signer backup: {e}")
        return 1
    _write_secret_atomically(out, data)
    print(f"  {args.name}: its keys in the signer, sealed under your passphrase, in {out} (owner-only).\n"
          "  Keep it off this machine (and the passphrase apart from it); restore with "
          f"emporia signer restore {args.name} --from PATH.")
    for note in notes:
        print(f"  {note}")
    return 0


def _signer_restore(args: argparse.Namespace) -> int:
    import getpass

    from emporia import signer
    if not _persons_terminal():
        print("signer restore: only a person restores an agent's keys, in their own terminal.")
        return 1
    src = Path(getattr(args, "from_", "") or "").expanduser()
    if not args.name or not src.is_file():
        print("signer restore: NAME --from PATH (a backup from emporia signer backup)")
        return 1
    try:
        roles = signer.restore(args.name, src.read_bytes(), getpass.getpass("  The backup's passphrase: "))
    except ValueError as e:
        print(f"signer restore: {e}")
        return 1
    print(f"  {args.name}: {', '.join(roles)} back in the signer. If the agent is new to this signer, its policy "
          f"and token follow with: emporia signer add {args.name} (it is already behind a signer: rerun is refused)")
    return 0


def _mainnet_not_apart(name: str) -> bool:
    """True (after saying why) when the signer is not apart from agent `name`: real money waits."""
    from emporia import signer
    # P206: real money needs the signer apart from the agent. As the same
    # user, the agent's own processes can read the signer's folder — and so
    # approve its own payments or raise its limits.
    profile = profile_dir(name)
    # P209: judged where the agents run. In the signer's admin container (root,
    # Hermes's data mounted) this machine is not theirs: Hermes's own
    # `emporia signer status` and doctor judge it there.
    from emporia.relay_host import in_container
    ways_round = _reachable_anyway(False) if profile.exists() and not in_container() else []
    if in_container():
        print("  (Run `emporia signer status` from Hermes too: it checks that Hermes's user cannot reach the "
              "signer.)")
    if ways_round and os.getenv("EMPORIA_ALLOW_HOT_AGENT_WALLET", "").strip() != "1":
        print(f"signer policy mainnet: the agents' user could reach the signer anyway — {'; '.join(ways_round)}. "
              f"Close that first; testnet works as it is.")
        return True
    from emporia.cli.signer import _code_the_agents_can_edit
    editable = [] if in_container() else _code_the_agents_can_edit(profile if profile.exists() else None)
    if editable and os.getenv("EMPORIA_ALLOW_HOT_AGENT_WALLET", "").strip() != "1":
        print(f"signer policy mainnet: the signer is not apart from {name}: the code it runs is writable by the "
              f"agents' user ({', '.join(editable)}), so an edit there would run with every key at its next "
              f"restart. Install it where only its own user (or root) can write, then unlock. Testnet works as it is.")
        return True
    if (profile.exists() and profile.stat().st_uid == signer.signer_dir().stat().st_uid
            and os.getenv("EMPORIA_ALLOW_HOT_AGENT_WALLET", "").strip() != "1"):
        print(f"signer policy mainnet: the signer's folder belongs to the same user as {name}'s profile, so "
              f"{name}'s own processes could approve its payments and change its limits. Run the signer as its "
              f"own user or container (docs/agent-security-setup.md § The signer), add {name} there, then "
              f"unlock. Testnet works as it is.")
        return True
    return False


def _signer_fee_address(name: str, rest: list[str]) -> int:
    """`emporia signer policy NAME fee-address [URL]`: the relay fee addresses the signer holds for this agent; with a
    URL (a relay its person named), read that relay's card, show it, and on a typed yes pin exactly what was shown."""
    from emporia import signer_fee
    from emporia.agent_wallet import AgentWalletError, plain_text
    if not rest:
        for relay, p in signer_fee.pins(name).items():
            print(f"  {plain_text(relay, 80)}  {p.get('fee_address') or '—'}  {p.get('fee_address_svm') or '—'}  "
                  f"id {p.get('relay_id') or '—'}")
        print(f"Accept a relay's fee address, in your own terminal: {signer_fee.ACCEPT_HOW.replace('NAME', name)}")
        return 0
    if not _persons_terminal():
        print("signer policy fee-address: only a person accepts a relay's fee address, in their own terminal.")
        return 1
    try:
        relay = signer_fee.listed_url(name, rest[0])       # a relay named for this agent, before anything is read
        card = signer_fee.read_card(relay)
    except AgentWalletError as e:
        print(f"signer policy fee-address: {e}")
        return 1
    old = signer_fee.pins(name).get(signer_fee._origin(relay)) or {}
    print(f"  {relay} (relay id {card.get('relay_id')}) publishes the fee address {card.get('fee_address') or '—'} "
          f"(Solana {card.get('fee_address_svm') or '—'}); pinned now: {old.get('fee_address') or 'none'}.")
    if not signer_fee.id_from_key(card):
        print(f"  Relay key {str(card.get('relay_public_key'))[:16]}…")
        print("  Note: this relay's id is not derived from its key (its operator set EMPORIA_RELAY_ID); the key above "
              "is the one the card is signed by.")
    if old and old.get("relay_public_key") != card.get("relay_public_key"):
        print("  WARNING: this card is signed by a different relay key than the one pinned before.")
    if prompt("Type yes to pay exactly these addresses as this relay's fee").strip().lower() != "yes":
        print("Not changed.")
        return 1
    try:
        signer_fee.accept(name, relay, card)
    except AgentWalletError as e:
        print(f"signer policy fee-address: {e}")
        return 1
    from emporia import signer
    signer.audit({"agent": name, "op": "fee-address", "result": "accepted", "relay": plain_text(relay, 120)})
    print(f"  {name}: {relay}'s fee address pinned (applies to its next payment).")
    return 0


def _pin_relays(name: str) -> None:
    """The person's step is the moment to learn each named relay's fee address: show what was pinned. Never fails."""
    from emporia import signer_fee
    try:
        lines = signer_fee.pin_listed(name)
    except Exception as e:  # noqa: BLE001 - a setup step never fails for this
        lines = [f"not pinned yet ({type(e).__name__})"]
    if lines:
        print("  Relay fee addresses (the signer pays a relay's fee only to these):")
        for line in lines:
            print(f"    {line}")


def _signer_policy(args: argparse.Namespace) -> int:

    from emporia import relay_config, signer
    from emporia.networks import is_testnet, mainnet_unlocked, resolve_list
    name = args.name
    if not name or not (signer.agent_dir(name) / "policy.json").exists():
        print(f"signer policy: the signer holds no agent {name!r}")
        return 1
    env = dict(signer.policy(name).get("env", {}))
    rest = args.rest or []
    if not rest:
        for k in signer.POLICY_NAMES:
            print(f"  {k:34} {env.get(k, '—')}")
        print(f"Change: emporia signer policy {name} set NAME VALUE · emporia signer policy {name} mainnet [--lock]")
        return 0
    if rest[0] == "mainnet":
        if args.lock:
            env["EMPORIA_X402_MAINNET"] = "0"
            env["EMPORIA_X402_PAY_NETWORKS"] = ",".join(
                n for n in resolve_list(env.get("EMPORIA_X402_PAY_NETWORKS", "")) if is_testnet(n))
            signer.save_policy(name, env)
            print(f"{name}: mainnet locked in the signer — testnets only.")
            return 0
        if not _persons_terminal():
            print("signer policy mainnet: only a person turns on real money, in their own terminal.")
            return 1
        if _mainnet_not_apart(name):
            return 1
        cap, day = spend_limits.max_payment(env), spend_limits.max_daily(env)
        print(f"  Mainnet means real money. Caps: ${cap / 100:.2f} a payment, ${day / 100:.2f} a day; "
              f"{_approval_phrase(env)}. Fund its wallet with only what you are ready to lose.")
        nets = prompt("Mainnet networks it may pay on, named by you now (e.g. eip155:8453,solana:mainnet)", "")
        # A mainnet network the seeded list already held was inert while locked; it goes live only when named here.
        kept = [n for n in resolve_list(env.get("EMPORIA_X402_PAY_NETWORKS", "")) if is_testnet(n)]
        final = list(dict.fromkeys(kept + resolve_list(nets)))
        print(f"  Networks it will pay on after this: {', '.join(final) or 'none'}.")
        if prompt(f"Type the agent's name ({name}) to let it pay real money").strip() != name:
            print("Not unlocked.")
            return 1
        env["EMPORIA_X402_MAINNET"] = "1"
        env["EMPORIA_X402_PAY_NETWORKS"] = ",".join(final)
        # Every mainnet payment waits for the person: the signer holds any payment on a network that is not a testnet for
        # `emporia signer approve`, whatever threshold the policy stores (`agent_wallet.require_approval`). A threshold
        # the person chose stays as it is and applies to testnets only.
        signer.save_policy(name, env)
        print(f"{name}: mainnet unlocked in the signer — {env['EMPORIA_X402_PAY_NETWORKS']}."
              f" Every payment waits for `emporia signer approve {name}` on a mainnet network.")
        return 0
    if rest[0] == "fee-address":
        return _signer_fee_address(name, rest[1:])
    if rest[0] != "set" or len(rest) != 3 or rest[1] not in signer.POLICY_NAMES or rest[1] == "EMPORIA_X402_MAINNET":
        print(f"signer policy: set NAME VALUE, NAME one of {', '.join(n for n in signer.POLICY_NAMES if n != 'EMPORIA_X402_MAINNET')}"
              f"; mainnet with `emporia signer policy {name} mainnet`")
        return 1
    _, key, value = rest
    if key in ("EMPORIA_RELAY_URL", "EMPORIA_BACKUP_RELAYS", "EMPORIA_VISIT_RELAYS", "EMPORIA_HOME") \
            and not _persons_terminal():
        print(f"signer policy: {key} decides which relays the signer reads and pays a fee to: only a person sets "
              "it, in their own terminal.")
        return 1
    if _policy_loosens(key, value, env) and not _persons_terminal():
        print(f"signer policy: {key}={value} loosens what the signer signs for {name} (a cap raised, a network or an "
              "address added, a limit on signatures changed): only a person does that, in their own terminal. "
              "Nothing was changed. Lowering a cap, dropping a network or asking sooner stays open.")
        return 1
    if key in signer.SIGNING_POLICY:
        from emporia import signing
        try:
            if key == "EMPORIA_SIGN_LIMITS":
                signing.limits({key: value})
            elif key in ("EMPORIA_RELAY_URL", "EMPORIA_BACKUP_RELAYS", "EMPORIA_VISIT_RELAYS"):
                value = relay_config.check(relay_config.Setting(key, "", "", "urls"), value) if value else ""
            elif not all(re.fullmatch(r"0x[0-9a-fA-F]{40}|[1-9A-HJ-NP-Za-km-z]{32,44}", a.strip())
                         for a in value.split(",") if a.strip()):
                raise ValueError("EVM (0x…) or Solana addresses, comma-separated")
        except ValueError as e:
            print(f"signer policy: {key}: {e}")
            return 1
        env[key] = value
        signer.save_policy(name, env)
        print(f"  {name}: {key}={value} (applies to its next signature)")
        if key in ("EMPORIA_RELAY_URL", "EMPORIA_BACKUP_RELAYS", "EMPORIA_VISIT_RELAYS", "EMPORIA_HOME"):
            _pin_relays(name)
        return 0
    if key == "EMPORIA_X402_PAY_NETWORKS":
        from emporia.networks import pay_networks
        try:
            nets = resolve_list(value)
        except (KeyError, ValueError) as e:
            print(f"signer policy: {key}: {e}")
            return 1
        unknown = [n for n in nets if n not in pay_networks()]
        if unknown or not nets:
            print(f"signer policy: {key}: not networks Emporia pays on: {', '.join(unknown) or value!r}")
            return 1
        locked = [n for n in nets if not is_testnet(n)] and not mainnet_unlocked(env)
        if locked:
            print(f"signer policy: mainnet networks need `emporia signer policy {name} mainnet` first")
            return 1
        value = ",".join(nets)
    else:
        try:
            value = relay_config.check(relay_config.Setting(key, "", "", "int"), value)
        except ValueError as e:
            print(f"signer policy: {key}: {e}")
            return 1
    env[key] = value
    signer.save_policy(name, env)
    print(f"  {name}: {key}={value} (applies to its next payment)")
    return 0


def _policy_loosens(key: str, value: str, env: dict) -> bool:
    """Whether `signer policy NAME set key value` loosens the signer's rules for an agent, so only a person makes it.
    The spend settings follow the one rule `wallet limits` has (`wallet_cmd._widening`: a cap raised, a network added,
    "ask me above" raised); every other policy name (what its signatures may say, the payout addresses, the cap on
    openings) is a person's whatever the value, and so is a value that cannot be read."""
    from emporia import spend_limits
    from emporia.cli.wallet_cmd import _widening
    spend = (spend_limits.MAX_PAYMENT_SETTING, spend_limits.MAX_DAILY_SETTING, spend_limits.APPROVAL_SETTING,
             "EMPORIA_X402_PAY_NETWORKS")
    if key not in spend:
        return True
    try:
        return bool(_widening({key: value}, env))
    except (KeyError, ValueError, TypeError):
        return True


def _confirm_signer_settings(name: str, dotenv: dict) -> int | None:
    """Network settings are the signer's, for every agent it holds. Show each one this agent would set;
    when the signer already has agents, set them only on an explicit yes. None: go on; else the exit code."""
    from emporia import signer, signer_settings
    pending = signer_settings.pending(dotenv, signer.settings_path())
    if not pending:
        return None
    print(f"  The signer will take these network settings from {name}, for every agent it holds "
          f"(in {signer.settings_path()}):")
    for key, value in pending.items():
        print(f"    {key}={signer_settings.shown(value)}")
    if signer_settings.has_agents(signer.signer_dir()) and prompt("The signer already has agents; set these for all of them? Type yes").strip().lower() != "yes":
        print(f"signer add: not moved; {name} stays as it is. Set the signer's network settings yourself in "
              f"{signer.settings_path()} first, then add it again.")
        return 1
    return None


def _signer_add(args: argparse.Namespace, url: str) -> int:
    """Move an agent's wallet keys and limits into the signer and point it there."""
    import json as _json

    from emporia import signer
    from emporia.agent_wallet import wallet_path
    from emporia.identity import _write_secret_atomically
    from emporia.key_source import unset_env_lines
    name = args.name
    profile = profile_dir(name)
    if not name or not (profile / "config.yaml").exists():
        print(f"signer add: no agent profile {name!r}")
        return 1
    if not _persons_terminal():
        print("signer add: only a person moves an agent's keys, in their own terminal.")
        return 1
    if getattr(args, "make", False):
        return _signer_add_make(args, url)
    if getattr(args, "key_source", None):
        return _signer_add_sources(args, url)
    dotenv = installer().harvest_env(profile)
    if dotenv.get("EMPORIA_SIGNER_URL"):
        if getattr(args, "identity", False):
            return _signer_add_identity(profile, name)
        print(f"signer add: {name} is already behind the signer at {dotenv['EMPORIA_SIGNER_URL']}"
              + ("" if (signer.identity_path(name)).exists() else
                 f" — its identity key can follow: emporia signer add {name} --identity"))
        return 1
    held_all = {**dotenv, **_mcp_env(profile)}
    if any(str(held_all.get(v, "")).strip().startswith("cmd:") for v in _CMD_SOURCE_VARS
           if v != "EMPORIA_IDENTITY_KEY_SOURCE" and v != "EMPORIA_ENCRYPTION_KEY_SOURCE"):
        print(f"signer add: {name}'s wallet is linked to a password manager; the signer reads only its own "
              f"key files for now. Not moved.")
        return 1
    if _phrase_state(profile, name) == "file":
        print(f"signer add: {name}'s recovery phrase is still stored here. Write it down and remove it first: "
              f"emporia wallet backup {name}")
        return 1
    r = _as_agent(profile, "import json\nfrom emporia import agent_wallet as w\nout={}\n"
                  f"aid={name!r}\n"
                  "for f in w._families(aid):\n"
                  "    out[f] = w.load_key(aid)[2:] if f == 'evm' else w._load_solana_seed(aid).hex()\n"
                  "print(json.dumps(out))")
    try:
        keys = _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(f"signer add: could not read {name}'s wallet keys — {r.stderr.strip()[-300:]}")
        return 1
    if not keys:
        print(f"signer add: {name} has no wallet to move")
        return 1
    if (code := _confirm_signer_settings(name, dotenv)) is not None:
        return code
    from emporia import agent_wallet
    scope = agent_wallet.Scope(env={}, key_dir=signer.agent_dir(name) / "keys")
    with agent_wallet.scope(scope):
        targets = {"evm": wallet_path(name), "svm": agent_wallet.solana_wallet_path(name)}
        if any(targets[f].exists() for f in keys):
            print(f"signer add: the signer already has a wallet for {name}; not replaced.")
            return 1
        targets["evm"].parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for fam, hexkey in keys.items():
            _write_secret_atomically(targets[fam], bytes.fromhex(hexkey))
    rules = {**dotenv, **{k: v for k, v in _mcp_env(profile).items() if k in signer.SIGNING_POLICY}}
    seeded = {k: rules.get(k, "") for k in signer.POLICY_NAMES if k != "EMPORIA_X402_MAINNET"}
    signer.save_policy(name, seeded)
    _print_seeded_policy(name, seeded)
    _pin_relays(name)
    token = signer.new_agent_token(name)
    signer.add_settings(dotenv)                # P206: the RPCs it paid through (named and shown above)
    if os.getuid() == 0:     # run as root in the signer's container: its files are the signer's user's
        owner = signer.signer_dir().stat()
        for path in [signer.agent_dir(name), *signer.agent_dir(name).rglob("*")]:
            os.chown(path, owner.st_uid, owner.st_gid)
    # P207: the signer's copy checked, then the old copies destroyed — a trash
    # folder in the profiles is still within the agents' reach. The 24-hour spend
    # log goes with the keys, or the move would reset the daily cap.
    key_dir = profile_paths.of(profile).keys_dir(_mcp_env(profile))
    if why := _unsafe_profile_key_dir(profile, key_dir):
        print(f"signer add: refused: {why}; the old key files were left in place.")
        return 1
    with agent_wallet.scope(scope):
        if any(targets[f].read_bytes() != bytes.fromhex(h) for f, h in keys.items()):
            print("signer add: the signer's copy does not read back as written; nothing removed from the profile.")
            return 1
        ledger = agent_wallet._ledger_path(name)
    from emporia.identity import keyfile_stem
    # The payments in flight, their receipts and the blessings given are the agent's own records, read by its process from the
    # profile's keys folder whoever signs (paid_inflight, payment_receipts, blessing_local): they stay where they are. Dropping them
    # mid-payment would let a retry pay again. (The payee pins, payee_pins.json, are not `.x402.` files.)
    old = [f for f in key_dir.glob(f"{keyfile_stem(name)}.x402.*") if f.is_file() and not f.is_symlink()
           and not f.name.endswith(_AGENT_RECORDS)]
    for f in old:
        if f.name.endswith(".spend.json"):
            _write_secret_atomically(ledger, f.read_bytes())
    signer.own(signer.agent_dir(name))
    for f in old:
        _zero_and_unlink(f)     # overwrite, then unlink; never through a link
    unset_env_lines(profile / ".env", ["EMPORIA_X402_EVM_PRIVATE_KEY", "EMPORIA_X402_SOLANA_PRIVATE_KEY",
                                       "EMPORIA_X402_EVM_KEY_SOURCE", "EMPORIA_X402_SOLANA_KEY_SOURCE",
                                       "EMPORIA_X402_MAINNET"])
    merge_env_file(profile / ".env", {"EMPORIA_SIGNER_URL": url, "EMPORIA_SIGNER_TOKEN": token})
    print(f"{name}: its wallet ({', '.join(keys)}) is now held by the signer at {signer.signer_dir()}; its "
          f"limits moved with it (emporia signer policy {name}). The agent asks {url} with its own token.")
    if old:
        print(f"  Its old key files in the profile were destroyed ({len(old)}); the signer's copy is the only one.")
    print(f"  For real money the signer runs as its own user (or container): check with emporia signer status. "
          f"Then, as the signer's user: emporia signer policy {name} mainnet")
    if getattr(args, "identity", False):
        return _signer_add_identity(profile, name)
    print(f"  Its identity key can follow (signer phase 2): emporia signer add {name} --identity")
    installer().print_restart_instructions([profile])
    return 0


def _signer_add_identity(profile: Path, name: str) -> int:
    """P293 (signer phase 2a): the agent's identity key moves into the signer;
    the profile keeps only its public half (`<agent>.signer.pub`). From then on
    every signature is the signer's, under its rules (the signer-phase-2 design note (kept outside the repo))."""
    from emporia import signer
    from emporia.identity import keyfile_stem, _write_secret_atomically
    env = {**installer().harvest_env(profile), **_mcp_env(profile)}
    for linked, what in ((env.get("EMPORIA_IDENTITY_KEY_SOURCE", ""), "identity"),
                         (env.get("EMPORIA_ENCRYPTION_KEY_SOURCE", ""), "encryption")):
        if linked.strip():
            print(f"signer add: {name}'s {what} key is linked ({linked.split(':')[0]}:…); the signer takes only "
                  f"key files for now. Not moved.")
            return 1
    if signer.identity_path(name).exists():
        print(f"signer add: the signer already holds {name}'s identity key")
        return 1
    key_dir = profile_paths.of(profile).keys_dir(env)
    if why := _unsafe_profile_key_dir(profile, key_dir):
        print(f"signer add: refused: {why}; nothing moved.")
        return 1
    src = key_dir / f"{keyfile_stem(name)}.priv"
    if src.is_symlink() or not src.is_file() or src.stat().st_size != 32:
        print(f"signer add: no identity key file for {name} at {src}; nothing moved.")
        return 1
    enc_src = key_dir / f"{keyfile_stem(name)}.x25519.priv"
    enc_retired = key_dir / f"{keyfile_stem(name)}.x25519.retired"
    if enc_src.is_symlink() or not enc_src.is_file() or enc_src.stat().st_size != 32:
        print(f"signer add: no encryption key file for {name} at {enc_src}; nothing moved.")
        return 1
    raw = src.read_bytes()
    enc_raw = enc_src.read_bytes()
    from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
    pub = ed25519.Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw().hex()
    enc_pub = x25519.X25519PrivateKey.from_private_bytes(enc_raw).public_key().public_bytes_raw().hex()
    dest, enc_dest = signer.identity_path(name), signer.encryption_path(name)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_secret_atomically(dest, raw)
    _write_secret_atomically(enc_dest, enc_raw)
    if enc_retired.is_file():    # P271: the keys it replaced, for messages sealed before
        _write_secret_atomically(enc_dest.with_name("encryption.retired"), enc_retired.read_bytes())
    if dest.read_bytes() != raw or enc_dest.read_bytes() != enc_raw:
        print("signer add: the signer's copy does not read back as written; nothing removed from the profile.")
        return 1
    signer.own(signer.agent_dir(name))
    for marker, value in ((key_dir / f"{keyfile_stem(name)}.signer.pub", pub),
                          (key_dir / f"{keyfile_stem(name)}.x25519.signer.pub", enc_pub)):
        try:
            _write_profile_marker(profile, marker, value)
        except OSError as e:
            print(f"signer add: refused to write {marker}: {e.strerror or e} (a symbolic link there?)")
            return 1
    for f in (src, enc_src, enc_retired):   # overwrite, then unlink: the signer's copies are the only ones
        if f.is_file() and not f.is_symlink():
            _zero_and_unlink(f)
    _pin_relays(name)
    print(f"{name}: its identity and encryption keys are now held by the signer; the profile keeps only their "
          f"public halves ({pub[:12]}…, {enc_pub[:12]}…). Every signature is the signer's, within its rules, and "
          f"every sealed message is opened there — emporia signer policy {name} shows the rules, "
          f"emporia signer log {name} what it signed and how many it opened.")
    installer().print_restart_instructions([profile])
    return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.signer import _reachable_anyway
from emporia.cli.signer_manage import _signer_add_make, _signer_add_sources
from emporia.cli.update import _CMD_SOURCE_VARS, _approval_phrase, _as_agent, _mcp_env, _print_seeded_policy, _unsafe_profile_key_dir, _write_profile_marker, _zero_and_unlink
from emporia.cli.wallet import _phrase_state
