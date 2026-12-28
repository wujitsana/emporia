"""Wallet import, linking, and finding keys already on the machine."""

from __future__ import annotations

import argparse
import os
import shlex
import time
from pathlib import Path
from emporia.cli.common import _TTY, _persons_terminal, ask, choose, choose_many, health, installer, profiles_root, prompt


def _import_wallet(args: argparse.Namespace, profile: Path, agent_id: str) -> int:
    """Bring in a wallet the agent (or its operator) already has. Either copy it
    into the keys folder once (a phrase, a key, a key file, an environment
    variable), or link it (P162): the key stays in an environment variable or a
    password manager and is read only when the wallet signs. A secret is typed
    hidden or read from where it lives, handed over on stdin, never printed; an
    existing key is never replaced."""
    import getpass
    what = "phrase" if args.import_phrase else ("svm" if args.solana else "evm")
    if args.link:
        return _link_wallet(profile, agent_id, what, args.link)
    if args.from_env:
        from emporia import profile_env
        secret = os.environ.get(args.from_env) or profile_env.read_names(profile / ".env", [args.from_env]).get(args.from_env, "")
        if not secret.strip():
            print(f"wallet import: {args.from_env} is not set here or in {profile.name}'s .env")
            return 1
    elif args.key_file:
        secret = Path(args.key_file).expanduser().read_text()
    elif _TTY:
        how = choose("Where is the wallet now?", [
            ("type", "I'll type or paste it (hidden) — a phrase, an EVM key or a Solana key"),
            ("file", "A key file (solana-keygen JSON, or a hex EVM key)"),
            ("env", "An environment variable — copied into the keys folder once"),
            ("link", "1Password, Bitwarden or an environment variable — read each time it signs, "
                     "never stored here"),
            ("receive", "Nothing to import — just be paid at an address I give"),
        ])
        if how == "receive":
            return _register_addresses(profile, agent_id, prompt("EVM address (0x…, Enter to skip)"),
                                       prompt("Solana address (Enter to skip)"))
        what = choose("What is it?", [
            ("phrase", "A recovery phrase (12 or 24 words) — both wallets"),
            ("evm", "An EVM private key (0x…, 64 hex characters)"),
            ("svm", "A Solana secret key (base58 as Phantom exports it, or solana-keygen JSON)"),
        ])
        if how == "link":
            return _link_wallet(profile, agent_id, what, _ask_source())
        if how == "file":
            secret = Path(prompt("Path to the file")).expanduser().read_text()
        elif how == "env":
            name = prompt("Variable name")
            from emporia import profile_env     # the name the person gave, and only it
            secret = os.environ.get(name) or profile_env.read_names(profile / ".env", [name]).get(name, "")
        else:
            secret = getpass.getpass("Paste it (hidden): ")
        if not secret.strip():
            print("wallet import: nothing to import")
            return 1
    else:
        print("wallet import: give --key-file, --from-env or --link (with --solana or --import-phrase), "
              "or run it in a terminal")
        return 1
    r = _store_secret(profile, agent_id, what, secret)
    if r.returncode != 0:
        print(f"wallet import: {r.stderr.strip().removeprefix('error: ')[-300:]}")
        return 1
    for line in r.stdout.splitlines():
        if line.startswith("Address"):
            print(f"Imported — {line}")
    if args.key_file:
        print(f"  The key is now also in {profile.name}'s keys folder (0600). Delete {args.key_file} "
              f"yourself if it should not stay there.")
    return 0


def _ask_source() -> str:
    """Where a linked key lives, as a source reference (never the secret)."""
    where = choose("Where does it live?", [
        ("op", "1Password — `op read` (needs OP_SERVICE_ACCOUNT_TOKEN in its .env)"),
        ("bw", "Bitwarden — `bw get` (needs BW_SESSION)"),
        ("vault", "HashiCorp Vault — `vault kv get` (needs VAULT_ADDR, VAULT_TOKEN)"),
        ("aws", "AWS Secrets Manager — `aws secretsmanager` (needs AWS credentials)"),
        ("gcp", "Google Secret Manager — `gcloud secrets` (needs a service account)"),
        ("azure", "Azure Key Vault — `az keyvault secret` (needs a service principal)"),
        ("doppler", "Doppler — `doppler secrets get` (needs DOPPLER_TOKEN)"),
        ("infisical", "Infisical — `infisical secrets get` (needs INFISICAL_TOKEN)"),
        ("env", "An environment variable in its .env"),
        ("cmd", "Another command that prints it"),
    ])
    if where == "op":
        return "cmd:op read " + shlex.quote(prompt("1Password reference (op://Vault/Item/field)"))
    if where == "bw":
        field = choose("Which field?", [("password", "password"), ("notes", "notes")])
        return f"cmd:bw get {field} " + shlex.quote(prompt("Item name or id"))
    if where == "vault":
        return (f"cmd:vault kv get -field={shlex.quote(prompt('Field', 'key'))} "
                + shlex.quote(prompt("Secret path (e.g. secret/emporia/alpha)")))
    if where == "aws":
        return ("cmd:aws secretsmanager get-secret-value --query SecretString --output text --secret-id "
                + shlex.quote(prompt("Secret name or ARN")))
    if where == "gcp":
        return "cmd:gcloud secrets versions access latest --secret=" + shlex.quote(prompt("Secret name"))
    if where == "azure":
        return (f"cmd:az keyvault secret show --query value -o tsv --vault-name "
                f"{shlex.quote(prompt('Vault name'))} --name {shlex.quote(prompt('Secret name'))}")
    if where == "doppler":
        return "cmd:doppler secrets get --plain " + shlex.quote(prompt("Secret name"))
    if where == "infisical":
        return "cmd:infisical secrets get --plain " + shlex.quote(prompt("Secret name"))
    if where == "env":
        return "env:" + prompt("Variable name")
    return "cmd:" + prompt("Command")


def _link_wallet(profile: Path, agent_id: str, what: str, ref: str) -> int:
    """Point the wallet at a key source, after reading it once to show the
    address it gives. Only the reference is written to the profile's .env."""
    from eth_account import Account

    from emporia import agent_wallet as aw
    from emporia import x402_svm
    if not ref.startswith(("env:", "cmd:")):
        print("wallet link: a source is env:NAME or cmd:COMMAND")
        return 1
    families = ["evm", "svm"] if what == "phrase" else [what]
    from emporia.key_source import KeySourceError, read_text
    try:
        # P173: read with this agent's own environment only — never the CLI's,
        # which may hold another profile's key under the same name.
        secret = read_text(ref, env=_source_env(profile, ref))
        addresses = {}
        if what == "phrase":
            evm_raw, sol_raw = aw.derive_from_phrase(secret)
            raws = {"evm": evm_raw, "svm": sol_raw}
        else:
            raws = {what: aw._parse_secret(what, secret)}
        for fam in families:
            addresses[fam] = Account.from_key(raws[fam]).address if fam == "evm" else x402_svm.address_of(raws[fam])
    except (KeySourceError, aw.AgentWalletError, ValueError) as e:
        print(f"wallet link: {e}")
        return 1
    var = aw.PHRASE_SOURCE_VAR if what == "phrase" else aw.KEY_SOURCE_VARS[what]
    merge_env_file(profile / ".env", {var: ref})
    for fam, address in addresses.items():
        print(f"{'Solana' if fam == 'svm' else 'EVM'} wallet linked: {address}  (read when it signs; "
              f"not stored here)")
    if any(_wallet_address(profile, agent_id, f == "svm") for f in families) and \
            any((profile / "home").rglob(f"*.x402.{'secp256k1' if f == 'evm' else 'ed25519'}") for f in families):
        print("  A key file exists too; the linked source is used instead of it.")
    if ref.startswith("cmd:"):
        tool = ref[4:].split()[0] if ref[4:].split() else ""
        print(f"  The agent runs `{tool}` itself each time it starts signing, so {tool} must work in its "
              f"process: 1Password — OP_SERVICE_ACCOUNT_TOKEN in {profile.name}'s .env; Bitwarden — "
              f"BW_SESSION. Then restart its gateway.")
    installer().print_restart_instructions([profile])
    return 0


def _register_addresses(profile: Path, agent_id: str, evm: str, svm: str) -> int:
    """Register payout addresses with no key here: the agent can be paid there,
    and pays from its own wallets (if any) as before."""
    if not (evm or svm):
        print("wallet register: no address given")
        return 1
    if not health():
        print("wallet register: the relay is not answering (emporia relay start)")
        return 1
    code = "from emporia import mcp_server as m\n" + "".join(
        f"w = m.register_payout_address(address={a!r}, agent_id={agent_id!r}, network_family={f!r})\n"
        f"print({f!r}, 'registered' if w.get('success') else (w.get('error'), w.get('detail')))\n"
        for f, a in (("evm", evm), ("svm", svm)) if a)
    r = _as_agent(profile, code)
    print("  " + (r.stdout.strip().replace("\n", "\n  ") or r.stderr.strip()[-300:]))
    return 0 if r.returncode == 0 and "registered" in r.stdout else 1


def _choose_networks(families: list[str], current: list[str], mainnet: bool = False) -> list[str]:
    """Where it may pay: ticked are the current ones, else what the relay takes.
    P177: testnets only, unless mainnet is unlocked for this agent."""
    from emporia.networks import NETWORKS, family, is_testnet, label, pay_networks
    h = health() or {}
    offered = list(dict.fromkeys([*(h.get("x402_networks") or []),
                                  *([h["tempo_network"]] if h.get("tempo_network") else [])]))
    candidates = [n for n in dict.fromkeys([*offered, *current,
                                            *(k for k, v in pay_networks().items() if v.testnet or mainnet)])
                  if family(n) in families and (mainnet or is_testnet(n))
                  and (n not in NETWORKS or NETWORKS[n].payments)]
    ticked = set(current) or set(_default_networks(families, mainnet))
    opts = [(n, f"{label(n)}{'  — this relay takes it' if n in offered else ''}") for n in candidates]
    if not mainnet:
        print("  Testnets only: mainnet (real money) is locked. Its operator can unlock it later, in "
              "their own terminal: emporia wallet mainnet NAME")
    return choose_many("Where may it pay? (it never pays anywhere else)", opts, ticked) if opts else []


def _locked_out(nets: list[str], mainnet: bool, name: str) -> bool:
    """True (and says why) when `nets` names a mainnet network while mainnet is locked."""
    from emporia.networks import is_testnet, label
    live = [n for n in nets if not is_testnet(n)]
    if live and not mainnet:
        print(f"  {', '.join(label(n) for n in live)}: mainnet (real money) is locked for {name or 'a new agent'}. "
              f"Test on testnets first; to unlock, in your own terminal: emporia wallet mainnet {name or 'NAME'}")
        return True
    return False


# P169: bring your own keys. Wallet keys an operator already has, under the
# names other agent tools use, or Solana's default key file. Only the address
# each gives is ever shown.
_BYO_ENV = {
    "evm": ("EVM_PRIVATE_KEY", "ETH_PRIVATE_KEY", "WALLET_PRIVATE_KEY", "X402_PRIVATE_KEY", "PRIVATE_KEY"),
    "svm": ("SOLANA_PRIVATE_KEY", "SOL_PRIVATE_KEY"),
    "phrase": ("MNEMONIC", "SEED_PHRASE", "WALLET_MNEMONIC", "RECOVERY_PHRASE"),
}


_BYO_FILES = {"svm": ("~/.config/solana/id.json",)}


def _address_for(kind: str, secret: str) -> str | None:
    """The address a secret gives, or None if it is not one."""
    from emporia import agent_wallet
    try:
        if kind == "phrase":
            evm, sol = agent_wallet.derive_from_phrase(secret)
            from eth_account import Account

            from emporia import x402_svm
            return f"{Account.from_key(evm).address} / {x402_svm.address_of(sol)}"
        raw = agent_wallet._parse_secret(kind, secret)
        if kind == "evm":
            from eth_account import Account
            return Account.from_key(raw).address
        from emporia import x402_svm
        return x402_svm.address_of(raw)
    except Exception:  # noqa: BLE001 — not a key of this kind
        return None


def byo_candidates(profile: Path) -> list[dict[str, str]]:
    """Wallet keys already on this machine: {kind, where, ref, address}. `ref`
    is how to link it (env:NAME) or the file to read; never the secret."""
    found: list[dict[str, str]] = []
    dotenv = installer().harvest_env(profile) if (profile / ".env").exists() else {}
    for kind, names in _BYO_ENV.items():
        for name in names:
            value = os.environ.get(name) or dotenv.get(name)
            if value and (address := _address_for(kind, value)):
                found.append({"kind": kind, "where": f"${name}", "ref": f"env:{name}", "address": address})
    for kind, paths in _BYO_FILES.items():
        for raw_path in paths:
            path = Path(raw_path).expanduser()
            if path.is_file() and (address := _address_for(kind, path.read_text(errors="replace"))):
                found.append({"kind": kind, "where": str(path), "ref": f"file:{path}", "address": address})
    return found


_KIND_NAME = {"evm": "EVM key", "svm": "Solana key", "phrase": "recovery phrase"}


def _use_found(profile: Path, agent_id: str, found: dict[str, str], how: str) -> bool:
    """Link (`env:` only — a file is copied) or copy a found key into the agent's
    storage. Never replaces a key it already has."""
    kind = found["kind"]
    if how == "link" and found["ref"].startswith("env:") \
            and found["ref"][4:] not in installer().harvest_env(profile):
        # Only this shell has it: the agent's own process will not, so a link
        # would leave it without a wallet. Copy it instead, and say so.
        print(f"  {found['where']} is set in this shell, not in {profile.name}'s .env, so the agent "
              f"could not read it later — copying it instead of linking.")
        how = "copy"
    if how == "link" and found["ref"].startswith("env:"):
        return _link_wallet(profile, agent_id, kind, found["ref"]) == 0
    secret = (Path(found["ref"][5:]).read_text() if found["ref"].startswith("file:")
              else os.environ.get(found["ref"][4:]) or installer().harvest_env(profile).get(found["ref"][4:], ""))
    r = _store_secret(profile, agent_id, kind, secret)
    if r.returncode != 0:
        print(f"  could not use the {_KIND_NAME[kind]} from {found['where']}: "
              f"{r.stderr.strip().removeprefix('error: ')[-200:]}")
        return False
    print(f"  {_KIND_NAME[kind]} from {found['where']} copied into its key storage ({found['address']})")
    return True


def _offer_found_keys(profile: Path, agent_id: str, choice: str = "") -> list[str]:
    """Offer wallet keys found on this machine; returns the families now set up."""
    found = [f for f in byo_candidates(profile)]
    have = {f for f in ("evm", "svm") if _wallet_address(profile, agent_id, f == "svm")}
    found = [f for f in found if not ({"evm", "svm"} if f["kind"] == "phrase" else {f["kind"]}) <= have]
    if not found:
        return []
    print("\nWallet keys already on this machine (bring your own):")
    for f in found:
        print(f"  · {_KIND_NAME[f['kind']]} in {f['where']} → {f['address']}")
    used: list[str] = []
    for f in found:
        how = choice or (choose(f"Use the {_KIND_NAME[f['kind']]} in {f['where']}?", [
            ("link", "Yes — link to it: read where it is each time it signs, never copied (env vars only)")
            if f["ref"].startswith("env:") else
            ("copy", "Yes — copy it into this agent's key storage"),
            *([("copy", "Yes — copy it into this agent's key storage")] if f["ref"].startswith("env:") else []),
            ("skip", "No"),
        ]) if _TTY else "skip")
        if how == "link" and not f["ref"].startswith("env:"):
            how = "copy"   # a key file is copied; linking reads env vars and commands
        if how in ("link", "copy") and _use_found(profile, agent_id, f, how):
            used += ["evm", "svm"] if f["kind"] == "phrase" else [f["kind"]]
    return used


def _register_wallets(profile: Path, agent_id: str, families: list[str]) -> None:
    if not health():
        print("  Not registered: the relay is not answering (emporia relay start, then "
              f"`emporia wallet register {profile.name}`).")
        return
    code = "from emporia import mcp_server as m\n" + "".join(
        f"w = m.register_x402_wallet(agent_id={agent_id!r}, network_family={f!r})\n"
        f"print({f!r}, 'registered' if w.get('success') else (w.get('error') or w.get('detail')))\n"
        for f in families)
    r = _as_agent(profile, code)
    for line in (r.stdout.strip() or r.stderr.strip()[-300:]).splitlines():
        print(f"  {'EVM' if line.startswith('evm') else 'Solana' if line.startswith('svm') else ''} "
              f"{line.split(' ', 1)[-1]}")


def _default_networks(families: list[str], mainnet: bool = False) -> list[str]:
    """What an agent pays on by default: the relay's x402 networks it has a
    wallet for, plus Tempo for an EVM wallet; Base Sepolia (Solana devnet)
    when the relay offers none. Testnets only while mainnet is locked."""
    from emporia.networks import NETWORKS, family, is_testnet, pay_networks
    h = health() or {}
    nets = [n for n in (h.get("x402_networks") or []) if family(n) in families]
    if "evm" in families and h.get("tempo_network"):
        nets.append(h["tempo_network"])
    # a read-only network a relay lists is never somewhere to pay
    nets = [n for n in nets if (mainnet or is_testnet(n)) and (n not in NETWORKS or n in pay_networks())]
    return nets or ((["eip155:84532"] if "evm" in families else [])
                    + (["solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"] if families == ["svm"] else []))


def _pick_agent() -> str:
    names = [p.name for p, _ in _agent_profiles(profiles_root())]
    if not names:
        return ""
    return choose("Which agent?", [(n, n) for n in names])


def _wallet_pending(profile: Path, agent_id: str, args: argparse.Namespace) -> int:
    """`wallet pending NAME`: the payments this agent sent whose answer never came back, which are held (nothing
    more is signed for their route). `wallet release NAME --route ROUTE`: drop one so the route may be paid
    again; for its person, once they have checked that the payment did not go through."""

    from emporia import identity, paid_inflight, payment_receipts
    with identity.keys_in(_key_file(profile, agent_id, "identity").parent):
        if args.action == "pending":
            held = paid_inflight.pending(agent_id)
            for e in held:
                when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(e.get("at") or 0)))
                state = ("paid, not yet credited" if e.get("landed") else
                         "sent on Tempo, not yet credited (the same transfer is handed in again)" if e.get("tempo")
                         else "maybe sent on Tempo by the signer, which did not say (look for a transfer with memo "
                              f"{e.get('ref') or 'unknown'} to the payee; held until you release it)" if e.get("hold")
                         else "sent, answer lost")
                print(f"{e['route']}\n  {e['amount']} (atomic) to {e.get('payee') or 'the payee'}, {when}: {state}")
            if not held:
                print(f"{args.name} has no payment in flight.")
            else:
                print(f"To pay one again, once you have checked it did not go through: "
                      f"emporia wallet release {args.name} --route ROUTE")
            return 0
        if not args.route:
            print(f"wallet release: name the route (emporia wallet pending {args.name} lists them)")
            return 1
        if not _persons_terminal():
            print("wallet release: only a person releases a held payment: run it in your own terminal "
                  "(it asks you to confirm)")
            return 1
        if not ask(f"Release {args.route}? It may then be paid once more, the next time it asks for money. Only do this when you "
                   f"have checked that an open payment did not go through, or want it paid once more.", False):
            print("Kept.")
            return 0
        try:
            released = paid_inflight.release(agent_id, args.route)
        except paid_inflight.AgentWalletError as e:      # an agent's turn nobody started is running
            print(f"wallet release: {e}")
            return 1
        if not released:
            print(f"wallet release: {args.name} has nothing that stops a payment for {args.route}")
            return 1
        print(f"Released: {args.route} may be paid once more, within 24 hours.")
        if left := payment_receipts.still_collectible(agent_id, args.route):
            print(left)
        return 0


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.doctor import _agent_profiles
from emporia.cli.identity import _key_file, _source_env
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.update import _as_agent
from emporia.cli.wallet import _store_secret, _wallet_address
