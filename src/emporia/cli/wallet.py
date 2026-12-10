"""Wallet helpers: addresses, creating wallets, the recovery phrase."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from emporia.cli.common import _TTY, _persons_terminal, ask, choose, installer, profile_dir


# ─── wallet ──────────────────────────────────────────────────────────────────
# P160: an agent's wallets in one place. Keys are created only on request, never
# overwritten, mode 0600, and never printed; addresses and balances are public.

def _agent(name: str) -> tuple[Path, str, dict[str, str]]:
    profile = profile_dir(name)
    env = _mcp_env(profile) if (profile / "config.yaml").exists() else {}
    return profile, env.get("EMPORIA_AGENT_ID") or name, env


def _wallet_cmd(profile: Path, agent_id: str, *args: str) -> subprocess.CompletedProcess:
    """`python -m emporia.agent_wallet ...` as the agent: its own keys directory."""
    env = {"PATH": os.defpath, "HOME": str(Path.home()), **_mcp_env(profile)}
    return subprocess.run([sys.executable, "-m", "emporia.agent_wallet", *args, "--agent-id", agent_id],
                          env=env, capture_output=True, text=True, timeout=60)


def _store_secret(profile: Path, agent_id: str, kind: str, secret: str,
                  keep_phrase: bool = False) -> subprocess.CompletedProcess:
    """Store a phrase or a key as this agent's wallet, in its own key storage —
    the one way the CLI hands a secret over: on stdin, to the agent's own wallet
    code, never on a command line (P174: was written out three times).
    `kind`: phrase, evm, svm, or derive-evm / derive-svm (the wallet missing
    from a phrase typed again). A phrase is not kept unless `keep_phrase`."""
    env = {"PATH": os.defpath, "HOME": str(Path.home()), **_mcp_env(profile)}
    cmd = {"phrase": ["generate-phrase", "--import-stdin", *(["--keep-phrase"] if keep_phrase else [])],
           "evm": ["import-key"], "svm": ["import-key", "--solana"],
           "derive-evm": ["derive", "--import-stdin"],
           "derive-svm": ["derive", "--import-stdin", "--solana"]}[kind]
    return subprocess.run([sys.executable, "-m", "emporia.agent_wallet", *cmd, "--agent-id", agent_id],
                          env=env, input=secret.strip() + "\n", capture_output=True, text=True, timeout=60)


def wallet_presence(profile: Path, agent_id: str) -> dict[str, bool]:
    """Which wallets an agent has — a key file, or a key or phrase in its .env or
    linked — without reading any key or vault. One check for doctor, the
    overview and roles (P174)."""
    from emporia import agent_wallet as aw
    from emporia.identity import _keyfile_stem
    dotenv = installer().harvest_env(profile) if (profile / ".env").exists() else {}
    key_dir = _key_file(profile, agent_id, "identity").parent
    stem = _keyfile_stem(agent_id)
    phrase = bool(dotenv.get(aw.PHRASE_SOURCE_VAR))
    return {fam: (key_dir / f"{stem}.x402.{suffix}").exists() or phrase or bool(dotenv.get(aw.KEY_SOURCE_VARS[fam]))
            for fam, suffix in (("evm", "secp256k1"), ("svm", "ed25519"))}


def _wallet_address(profile: Path, agent_id: str, solana: bool) -> str | None:
    """The agent's wallet address, worked out here in the same order its own
    wallet uses: a linked source (or the phrase) first, then the key file.
    P174: in-process — a helper process per lookup made `setup` and `doctor`
    take seconds. One is still used for a key linked to a vault command, which
    only the agent's own environment can run."""
    from emporia import agent_wallet as aw
    fam = "svm" if solana else "evm"
    dotenv = installer().harvest_env(profile) if (profile / ".env").exists() else {}
    ref = dotenv.get(aw.KEY_SOURCE_VARS[fam], "").strip()
    phrase_ref = dotenv.get(aw.PHRASE_SOURCE_VAR, "").strip()
    try:
        if ref or phrase_ref:
            use = ref or phrase_ref
            if not use.startswith("env:"):
                r = _wallet_cmd(profile, agent_id, "address", *(["--solana"] if solana else []))
                return r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else None
            secret = dotenv.get(use[4:], "")
            if not secret:
                return None
            if ref:
                raw = aw._parse_secret(fam, secret)
            else:
                evm_raw, sol_raw = aw.derive_from_phrase(secret)
                raw = sol_raw if solana else evm_raw
        else:
            return _address_in(_key_file(profile, agent_id, "identity").parent, agent_id, solana)
        return _address_of(raw, solana)
    except Exception:  # noqa: BLE001 — a key that does not parse is no wallet to show
        return None


def _address_of(raw: bytes, solana: bool) -> str:
    if solana:
        from emporia import x402_svm
        return x402_svm.address_of(raw)
    from eth_account import Account
    return Account.from_key(raw).address


def _address_in(key_dir: Path, agent_id: str, solana: bool) -> str | None:
    """The address of the wallet key file in `key_dir` (`NAME.x402.secp256k1` / `.ed25519`), or None: no file, or one
    that does not parse. Reads that one file, nothing else (a Hermes profile's keys folder, or `--dir KEYDIR`)."""
    from emporia.identity import _keyfile_stem
    f = Path(key_dir) / f"{_keyfile_stem(agent_id)}.x402.{'ed25519' if solana else 'secp256k1'}"
    try:
        return _address_of(f.read_bytes(), solana) if f.exists() else None
    except Exception:  # noqa: BLE001 — a key that does not parse is no wallet to show
        return None


def _create_in(key_dir: Path, agent_id: str, solana: bool) -> str | None:
    """Make the wallet key in `key_dir` (never replacing one) with the agent's own wallet code, which reads its keys
    from that folder only (no `.env`); the address, or None after saying why."""
    env = {"PATH": os.defpath, "HOME": str(Path.home()), "EMPORIA_KEYS_DIR": str(Path(key_dir).resolve()),
           "EMPORIA_NO_DOTENV": "1"}
    r = subprocess.run([sys.executable, "-m", "emporia.agent_wallet", "generate", *(["--solana"] if solana else []),
                        "--agent-id", agent_id], env=env, capture_output=True, text=True, timeout=60)
    found = [ln.removeprefix("Address: ").strip() for ln in r.stdout.splitlines() if ln.startswith("Address: ")]
    if not found:
        print(f"  could not create the {'Solana' if solana else 'EVM'} wallet: {r.stderr.strip()[-200:]}")
    return found[0] if found else None


def _create_wallet(profile: Path, agent_id: str, solana: bool) -> str | None:
    """The address, creating the key if there is none. Never replaces a key."""
    existing = _wallet_address(profile, agent_id, solana)
    if existing:
        return existing
    r = _wallet_cmd(profile, agent_id, "generate", *(["--solana"] if solana else []))
    found = [ln.removeprefix("Address: ").strip() for ln in r.stdout.splitlines() if ln.startswith("Address: ")]
    if not found:
        print(f"  could not create the {'Solana' if solana else 'EVM'} wallet: {r.stderr.strip()[-200:]}")
    return found[0] if found else None


# P175: a recovery phrase is shown once, to the person setting up, and then not
# kept: the backup belongs on paper, off the machine whose disk holds the keys.
# Only a person at a terminal may see it — never an agent, whose tool output
# goes to its model provider and its context. The Hermes plugin also refuses
# `emporia wallet backup` from an agent's tools and hides the block between
# these markers from any tool result.
PHRASE_BEGIN = "──── RECOVERY PHRASE ────"


PHRASE_END = "──── END OF RECOVERY PHRASE ────"


def _show_phrase(phrase: str, name: str) -> bool:
    """Ask whether to back the phrase up now; if so, show it once and ask for
    three of its words. True when the person has written it down; False keeps
    it stored for `emporia wallet backup NAME`."""
    import getpass
    import secrets
    words = phrase.split()
    print("\n  Both wallets come from one 12-word recovery phrase — their only backup. Backing it")
    print("  up shows it once, for you to write on paper; after that this machine keeps only the")
    print(f"  keys. Not now? It stays stored beside the keys until you run `emporia wallet backup {name}`.")
    if not ask("  Back up the recovery phrase now?", True):
        return False
    print("\n  Write the words on paper, in order. Anyone with them controls both wallets — don't")
    print("  photograph them, paste them into a chat, or give them to an agent.")
    input("  Press Enter to show them… ")
    for _attempt in range(2):
        # The alternate screen: the words leave no scrollback once it closes.
        sys.stdout.write("\x1b[?1049h\x1b[H")
        try:
            print(f"\n  {PHRASE_BEGIN}\n")
            for row in range(0, len(words), 3):
                print("   " + "".join(f"{i + 1:>3}. {words[i]:<12}" for i in range(row, min(row + 3, len(words)))))
            print(f"\n  {PHRASE_END}\n")
            input("  Press Enter once you have written them down… ")
        finally:   # Ctrl-C too: never leave the words on screen
            sys.stdout.write("\x1b[?1049l")
            sys.stdout.flush()
        picks = sorted(secrets.SystemRandom().sample(range(len(words)), 3))
        if all(getpass.getpass(f"  Word #{i + 1} (hidden): ").strip().lower() == words[i] for i in picks):
            print("  ✓ Confirmed.")
            return True
        print("  That does not match.")
        if not ask("  Show the phrase again?", True):
            break
    return False


WALLET_MODES = [
    ("none", "No wallet — it cannot pay or be paid"),
    ("evm", "EVM wallet — USDC on Base, stablecoin on Tempo"),
    ("phrase", "EVM + Solana from one recovery phrase — shown once for you to write down; "
               "imports into MetaMask and Phantom"),
    ("separate", "EVM + Solana with separate keys — a lost or leaked key affects one wallet only"),
    ("solana", "Solana wallet only — USDC on Solana"),
    ("import", "Import a recovery phrase you already have (typed, never shown)"),
    ("byo", "Use any wallet you already have — a phrase, a private key, a key file, an env var, "
            "1Password or Bitwarden; copied in or linked"),
]


def _wallet_mode(args: argparse.Namespace, default: str = "none", found: bool = False,
                 have: dict[str, str] | None = None) -> str:
    """Which wallets to make: from the flags, else asked. P216: an agent that
    already has wallets is offered to keep them, first and preselected."""
    if getattr(args, "import_phrase", False):
        return "import"
    if args.wallet and args.solana:
        return "separate" if args.separate_keys else "phrase"
    if args.solana:
        return "solana"
    if args.wallet:
        return "evm"
    kept = [("keep", "keep  (recommended)\nKeep its wallets: " + ", ".join(
        f"{'Solana' if f == 'svm' else 'EVM'} {a[:6]}…{a[-4:]}" for f, a in (have or {}).items()))] if have else []
    from emporia import setup_choices as sc
    registry = sc.CHOICES["wallet"].labels()
    if kept or (found and not have):      # another option is recommended here, not "none"
        registry = [(k, t.replace("  (recommended)", "").split("\n")[0] + "\n" + t.split("\n", 1)[1].replace(
            " Nothing to lose while you look around.", "")) for k, t in registry]
    if _TTY:
        print(sc.dim("  " + sc.CHOICES["wallet"].matters))
    modes = kept + ([("found", "found  (recommended)\nUse the wallet keys found above: they are already yours.")]
                    if found and not have else []) + registry
    default = "keep" if have else default
    keys = [k for k, _ in modes]
    return choose("Which wallets should it have?", modes, keys.index(default) if default in keys else 0)


def _make_wallets(profile: Path, agent_id: str, mode: str) -> dict[str, str]:
    """Create what `mode` asks for; an existing key is kept, never replaced.
    Returns {family: address}."""
    import getpass
    have = {f: _wallet_address(profile, agent_id, f == "svm") for f in ("evm", "svm")}
    if mode == "byo":   # P169: whatever the operator brings, the way they keep it
        _import_wallet(argparse.Namespace(link="", from_env="", key_file="", import_phrase=False,
                                          solana=False), profile, agent_id)
        return {f: a for f in ("evm", "svm") if (a := _wallet_address(profile, agent_id, f == "svm"))}
    want = {"none": [], "evm": ["evm"], "solana": ["svm"], "phrase": ["evm", "svm"],
            "separate": ["evm", "svm"], "import": ["evm", "svm"]}[mode]
    missing = [f for f in want if not have[f]]
    if mode in ("phrase", "import") and len(missing) == 2:
        if mode == "import":
            phrase = getpass.getpass("Recovery phrase (hidden; 12 or 24 words): ") if _TTY else ""
            if not phrase.strip():
                print("  No phrase typed; nothing was created.")
                return {f: a for f, a in have.items() if a}
            r = _store_secret(profile, agent_id, "phrase", phrase)
            kept = False
        elif _persons_terminal():
            from emporia import agent_wallet as aw
            phrase = aw.new_phrase()
            kept = not _show_phrase(phrase, profile.name)
            r = _store_secret(profile, agent_id, "phrase", phrase, keep_phrase=kept)
        else:   # nobody here can be shown it: keep it until someone can
            r = _wallet_cmd(profile, agent_id, "generate-phrase")
            kept = True
        if r.returncode != 0:
            print(f"  could not create the wallets: {r.stderr.strip()[-200:]}")
        elif kept:
            print(f"  ! Not backed up yet: the recovery phrase stays stored beside the keys. Back it up any "
                  f"time, in your own terminal (never through an agent):\n"
                  f"      emporia wallet backup {profile.name}\n"
                  f"    `emporia doctor` reminds you until then.")
        else:
            print("  Keys stored. The recovery phrase is not kept on this machine — your copy is the "
                  "only one.")
    else:
        for fam in missing:
            other = "svm" if fam == "evm" else "evm"
            if mode in ("phrase", "solana", "evm") and _phrase_state(profile, agent_id):
                r = _wallet_cmd(profile, agent_id, "derive", *(["--solana"] if fam == "svm" else []))
                if r.returncode == 0:
                    continue
            elif mode in ("phrase", "import") and have[other] and _TTY:
                # P175: the phrase is not kept, so adding the other wallet under it means typing it again.
                typed = getpass.getpass(f"  If the {'EVM' if other == 'evm' else 'Solana'} wallet came from a "
                                        f"recovery phrase, type it to add this one under it (hidden; Enter "
                                        f"for its own key): ")
                if typed.strip():
                    r = _store_secret(profile, agent_id, f"derive-{fam}", typed)
                    if r.returncode == 0:
                        continue
                    print(f"  {r.stderr.strip().removeprefix('error: ')[-200:]} — it gets its own key.")
            _create_wallet(profile, agent_id, fam == "svm")
    return {f: a for f in ("evm", "svm") if (a := _wallet_address(profile, agent_id, f == "svm"))}


def _phrase_state(profile: Path, agent_id: str) -> str:
    """Where the agent's recovery phrase is: "file" or "env" (a copy Emporia
    keeps, not yet backed up), "linked" (the operator's own variable or vault),
    or "" (none kept)."""
    from emporia import agent_wallet as aw
    from emporia.identity import _keyfile_stem
    from emporia.key_source import ENV_KEY_NAMES
    key_dir = _key_file(profile, agent_id, "identity").parent
    if (key_dir / f"{_keyfile_stem(agent_id)}.x402.phrase").exists():
        return "file"
    ref = (installer().harvest_env(profile) if (profile / ".env").exists() else {}).get(aw.PHRASE_SOURCE_VAR, "")
    if not ref.strip():
        return ""
    return "env" if ref.strip() == f"env:{ENV_KEY_NAMES['phrase']}" else "linked"


def _backup_phrase(profile: Path, agent_id: str) -> int:
    """P175: show a stored recovery phrase once, have it confirmed, then remove
    it from this machine. The wallets keep working from their keys."""
    from emporia import agent_wallet as aw
    from emporia.identity import _keyfile_stem
    from emporia.key_source import ENV_KEY_NAMES, SOURCE_VARS, set_env_lines, unset_env_lines
    name = profile.name
    state = _phrase_state(profile, agent_id)
    if state == "linked":
        print(f"{name}'s recovery phrase is linked from your own variable or vault; Emporia keeps no copy.")
        return 0
    if not state:
        print(f"{name} keeps no recovery phrase here — it was backed up already, or its wallets use "
              f"separate keys.")
        return 0
    if not _persons_terminal():
        print("wallet backup: run this yourself, in your own terminal. It shows the recovery phrase, "
              "which must never reach an agent or a log.")
        return 1
    key_dir = _key_file(profile, agent_id, "identity").parent
    phrase_file = key_dir / f"{_keyfile_stem(agent_id)}.x402.phrase"
    dotenv_file = profile / ".env"
    dotenv = installer().harvest_env(profile)
    phrase = " ".join((phrase_file.read_text() if state == "file"
                       else dotenv.get(ENV_KEY_NAMES["phrase"], "")).split()).lower()
    try:
        raws = dict(zip(("evm", "svm"), aw.derive_from_phrase(phrase), strict=False))
    except aw.AgentWalletError as e:
        print(f"wallet backup: the stored phrase does not read ({e}); nothing changed.")
        return 1
    before = {f: _wallet_address(profile, agent_id, f == "svm") for f in ("evm", "svm")}
    if not _show_phrase(phrase, name):
        print("Nothing changed: the phrase stays stored until you back it up.")
        return 1
    if state == "env":
        # Its wallets read the phrase; give each the key it gives first.
        set_env_lines(dotenv_file, {k: v for fam in ("evm", "svm") if before[fam]
                                    and not dotenv.get(SOURCE_VARS[fam])
                                    for k, v in ((ENV_KEY_NAMES[fam], aw.env_value(fam, raws[fam])),
                                                 (SOURCE_VARS[fam], f"env:{ENV_KEY_NAMES[fam]}"))})
        unset_env_lines(dotenv_file, [ENV_KEY_NAMES["phrase"], SOURCE_VARS["phrase"]])
    after = {f: _wallet_address(profile, agent_id, f == "svm") for f in ("evm", "svm")}
    if after != before:
        if state == "env":   # put it back as it was: the phrase is the only way to these wallets
            set_env_lines(dotenv_file, {ENV_KEY_NAMES["phrase"]: phrase,
                                        SOURCE_VARS["phrase"]: f"env:{ENV_KEY_NAMES['phrase']}"})
        print("wallet backup: its keys do not give the same wallets as the phrase; the phrase was kept.")
        return 1
    if state == "file":
        phrase_file.unlink()
    scrubbed = _scrub_env_backups(profile, phrase)
    print(f"Removed the recovery phrase from this machine{f' (and {scrubbed} old .env backups)' if scrubbed else ''}. "
          f"Your written copy is now the only one; {name} keeps paying with its keys.")
    if state == "env":
        installer().print_restart_instructions([profile])
    return 0


def _scrub_env_backups(profile: Path, secret: str) -> int:
    """Drop any line holding `secret` from the profile's dated .env backups
    (merge_env_file keeps one per change). Returns how many changed."""
    changed = 0
    for backup in (profile / ".env-backups").glob("*/.env"):
        lines = backup.read_text().splitlines()
        keep = [ln for ln in lines if " ".join(ln.split("=", 1)[-1].split()).lower() != secret]
        if keep != lines:
            backup.write_text("\n".join(keep) + "\n")
            backup.chmod(0o600)
            changed += 1
    return changed


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.identity import _key_file
from emporia.cli.update import _mcp_env
from emporia.cli.wallet_import import _import_wallet
