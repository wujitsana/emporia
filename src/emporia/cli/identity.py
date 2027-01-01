"""`emporia identity`: where an agent's identity and encryption keys are kept."""

from __future__ import annotations

import argparse
import shlex
import subprocess
from pathlib import Path
from emporia import profile_paths
from emporia.cli.common import _TTY, ask, choose, installer, prompt, relay_url


# ─── identity keys ───────────────────────────────────────────────────────────
# P164: an agent's identity (Ed25519) and encryption (X25519) keys may live in a
# password manager instead of files. Linking checks the source gives the SAME
# key — a different one would silently be a different agent.

_KEYS = {"identity": ("EMPORIA_IDENTITY_KEY_SOURCE", ".priv"),
         "encryption": ("EMPORIA_ENCRYPTION_KEY_SOURCE", ".x25519.priv")}


def _key_file(profile: Path, agent_id: str, which: str) -> Path:
    from emporia.identity import keyfile_stem
    key_dir = profile_paths.of(profile).keys_dir(_mcp_env(profile))
    return key_dir / f"{keyfile_stem(agent_id)}{_KEYS[which][1]}"


def _public_of(which: str, raw: bytes) -> str:
    from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
    cls = ed25519.Ed25519PrivateKey if which == "identity" else x25519.X25519PrivateKey
    return cls.from_private_bytes(raw).public_key().public_bytes_raw().hex()


def _expected_public(profile: Path, agent_id: str, which: str) -> str | None:
    """The public key this agent has now: from its key file, else what the relay has registered."""
    f = _key_file(profile, agent_id, which)
    if f.exists():
        return _public_of(which, f.read_bytes())
    import httpx
    try:
        d = httpx.get(f"{relay_url()}/agents/{agent_id}", timeout=5).json()
    except Exception:  # noqa: BLE001
        return None
    return d.get("public_key_hex" if which == "identity" else "encryption_public_key") or None


def _source_env(profile: Path, ref: str) -> dict[str, str]:
    """What a key source a person names is read with: this profile's declared settings, the one variable an
    `env:NAME` names, and (for `cmd:`) the variables of the vault CLI the command names. Not the rest of the .env."""
    from emporia import agent_env, profile_env
    env = dict(installer().harvest_env(profile))
    ref = ref.strip()
    if ref.startswith("env:"):
        env.update(profile_env.read_names(profile / ".env", [ref[4:].strip()]))
    elif ref.startswith("cmd:") and (fam := agent_env.source_families(ref[4:])):
        env.update(profile_env.read_names(profile / ".env", [n for n in agent_env.VAULT_NAMES if n.startswith(fam)]))
    return env


def _link_key(profile: Path, agent_id: str, which: str, ref: str) -> int:
    from emporia.key_source import KeySourceError, key32
    want = _expected_public(profile, agent_id, which)
    if not want:
        print(f"identity: no {which} key to match — neither a key file nor a registered key. "
              f"Linking would make a different agent; nothing changed.")
        return 1
    try:
        got = _public_of(which, key32(ref, _source_env(profile, ref)))
    except (KeySourceError, ValueError) as e:
        print(f"identity: {e}")
        return 1
    if got != want:
        print(f"identity: that source holds a different {which} key (public {got[:12]}…, this agent's is "
              f"{want[:12]}…). Linking it would make a different agent; nothing changed.")
        return 1
    merge_env_file(profile / ".env", {_KEYS[which][0]: ref})
    print(f"{which} key linked: read from the source when needed, public key {got[:12]}… (unchanged)")
    from emporia.key_source import unlisted_links
    for line in unlisted_links({_KEYS[which][0]: ref}):
        print(f"  ! {line}")
    return 0


def _move_to_env(profile: Path, items: list[tuple[str, Path, str]], remove: bool | None,
                 restart_hint: bool = True) -> int:
    """Move key files into the profile .env: (what, file, value) each. The file
    is removed only after the .env is checked to hold the same value. `setup agent`
    says restart once, at its end (restart_hint=False)."""
    from emporia import key_source
    moved = []
    for what, f, value in items:
        merge_env_file(profile / ".env", {key_source.ENV_KEY_NAMES[what]: value,
                                          key_source.SOURCE_VARS[what]: f"env:{key_source.ENV_KEY_NAMES[what]}"})
        if installer().harvest_env(profile).get(key_source.ENV_KEY_NAMES[what]) != value:
            print(f"  {what}: the .env did not take it; the key file stays")
            return 1
        moved.append(f)
        print(f"  {what}: now in {profile.name}'s .env")
    merge_env_file(profile / ".env", {"EMPORIA_KEY_STORAGE": "env"})
    if remove is None:
        remove = ask("Remove the key files now? (The .env holds them; a leftover file is readable by the "
                     "agent's tools, which is what this move is for.)", True)
    for f in moved:
        if remove and f.exists():
            f.unlink()
            print(f"  removed {f.name}")
    if not remove:
        print("  The key files are still there; remove them once the agent has restarted fine.")
    if restart_hint:
        installer().print_restart_instructions([profile])
    return 0


def cmd_identity(args: argparse.Namespace) -> int:
    if not args.name:
        args.name = _pick_agent() if _TTY else ""
    profile, agent_id, env = _agent(args.name)
    if not env:
        print(f"identity: {args.name or '(none)'} is not an Emporia agent profile")
        return 1
    if not args.action:
        args.action = choose(f"{args.name}'s identity and encryption keys:", [
            ("show", "Where they are kept"),
            ("store", "Move them into its .env (recommended) or 1Password"),
            ("link", "Read them from a password manager or env var you already put them in"),
        ]) if _TTY else "show"
    dotenv = installer().harvest_env(profile)

    if args.action == "show":
        print(f"Keys for {agent_id}  ({profile})")
        for which, (var, _) in _KEYS.items():
            ref = dotenv.get(var, "")
            f = _key_file(profile, agent_id, which)
            where = ("linked to " + ("an environment variable" if ref.startswith("env:") else
                                     f"`{shlex.split(ref[4:])[0]}`" if ref.startswith("cmd:") else "a source")
                     if ref else ("key file (0600)" if f.exists() else "none yet — made when its tools first start"))
            print(f"  {which:10} {where}" + (f"   (a key file is also here: {f.name})" if ref and f.exists() else ""))
        return 0

    if args.action == "link":
        which = args.key or (choose("Which key?", [("identity", "Identity (Ed25519) — signs every move"),
                                                   ("encryption", "Encryption (X25519) — opens sealed DMs")])
                             if _TTY else "identity")
        ref = args.source or (_ask_source() if _TTY else "")
        if not ref:
            print("identity link: give --source env:NAME or cmd:COMMAND")
            return 1
        return _link_key(profile, agent_id, which, ref)

    to = args.to or (choose("Move them where?", [
        ("env", "Its profile .env (recommended) — Hermes hides .env files from the agent's tools"),
        ("1password", "1Password (as documents; read with `op` when the agent starts)"),
    ]) if _TTY else "env")
    if to == "env":
        items = [(w, f, f.read_bytes().hex()) for w in ("identity", "encryption")
                 if (f := _key_file(profile, agent_id, w)).exists()]
        if not items:
            print("identity store: no key files to move")
            return 1
        return _move_to_env(profile, items, True if args.remove_files else None)
    # into 1Password as documents, then linked
    vault = args.vault or prompt("1Password vault", "Private")
    rc = 0
    for which in ("identity", "encryption"):
        f = _key_file(profile, agent_id, which)
        if not f.exists():
            print(f"  {which}: no key file here, skipped")
            continue
        title = f"emporia {agent_id} {which} key"
        r = subprocess.run(["op", "document", "create", str(f), "--title", title, "--vault", vault],
                           capture_output=True, text=True, timeout=60) if _which("op") else None
        if r is None or r.returncode != 0:
            print(f"  {which}: 1Password did not take it — "
                  f"{'the op CLI is not installed' if r is None else r.stderr.strip()[-200:]}")
            rc = 1
            continue
        ref = "cmd:op document get " + shlex.quote(title) + " --vault " + shlex.quote(vault)
        if _link_key(profile, agent_id, which, ref) != 0:
            rc = 1
            continue
        if ask(f"  Delete the local {which} key file now that 1Password holds it? Keep it until you have "
               f"checked the agent still starts", False):
            f.unlink()
            print(f"  removed {f.name}")
    if rc == 0:
        print(f"  The agent reads them with `op` when it starts: put OP_SERVICE_ACCOUNT_TOKEN (a service "
              f"account with read access to {vault}) in {profile.name}'s .env, then restart its gateway.")
        installer().print_restart_instructions([profile])
    return rc


def _which(cmd: str) -> bool:
    import shutil
    return shutil.which(cmd) is not None


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.setup_relay import merge_env_file
from emporia.cli.update import _mcp_env
from emporia.cli.wallet import _agent
from emporia.cli.wallet_import import _ask_source, _pick_agent
