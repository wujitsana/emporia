"""Keys read from where the operator keeps them (P162, P164).

A key setting may hold a *reference* instead of a key file:

    env:NAME                             an environment variable of the agent's process
    cmd:op read op://Vault/Item/field    1Password CLI (OP_SERVICE_ACCOUNT_TOKEN, unattended)
    cmd:op document get "emporia identity" --vault Agents
    cmd:bw get password ITEM             Bitwarden CLI (BW_SESSION)

The secret is read when first needed, kept in memory for the life of the
process, and never written to disk. Errors name the source, never the value.
Hermes's own credential vault is not used: its password-manager unlocks are
per chat session and stay locked unattended, by design, and an agent signs
unattended.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import shlex
import subprocess


class KeySourceError(RuntimeError):
    """A key source could not be read; the message is safe to show."""


def read_bytes(ref: str, env: dict[str, str] | None = None) -> bytes:
    """What the reference points at, as the bytes the command printed. `env`
    adds variables (a profile's .env, for a process that is not the agent)."""
    kind, _, rest = ref.strip().partition(":")
    if kind == "env":
        # P173: reading for a given profile (`env`), only that profile's own
        # variables count. Every agent keeping keys in its .env uses the same
        # names, so the caller's environment would hand back another agent's key.
        name = rest.strip()
        value = env.get(name, "") if env is not None else os.environ.get(name, "")
        if not value.strip():
            raise KeySourceError(f"the environment variable {name} is not set for this agent")
        return value.encode()
    if kind == "cmd":
        argv = shlex.split(rest)
        if not argv:
            raise KeySourceError("cmd: needs a command, e.g. cmd:op read op://Vault/Item/key")
        try:
            r = subprocess.run(argv, capture_output=True, timeout=60,
                               env={**os.environ, **(env or {})} if env else None)
        except OSError as e:          # missing, or a PATH entry it may not run
            raise KeySourceError(f"{argv[0]} is not installed or not on PATH") from e
        except subprocess.TimeoutExpired as e:
            raise KeySourceError(f"{argv[0]} did not answer within 60s (locked or waiting for sign-in?)") from e
        if r.returncode != 0 or not r.stdout.strip():
            # K4: this message reaches the model, and stderr may hold part of a secret or a vault token: the text
            # goes in only when the secret guard finds nothing in it (else the exit code alone).
            from emporia import secret_guard
            err = r.stderr.decode(errors="replace").strip()[-200:]
            why = f": {err}" if err and not secret_guard.find(err) else " (what it printed is withheld: run it yourself)" if err else ""
            raise KeySourceError(f"{argv[0]} failed (exit {r.returncode}){why}")
        return r.stdout
    raise KeySourceError("a key source is env:NAME or cmd:COMMAND")


def read_text(ref: str, env: dict[str, str] | None = None) -> str:
    return read_bytes(ref, env).decode(errors="strict")


def key32(ref: str, env: dict[str, str] | None = None) -> bytes:
    """A 32-byte key from a source: the raw bytes (a key file stored as a
    document), 64 hex characters, or base64."""
    data = read_bytes(ref, env)
    if len(data) == 32:
        return data
    text = data.decode(errors="replace").strip()
    try:
        raw = bytes.fromhex(text.removeprefix("0x"))
        if len(raw) == 32:
            return raw
    except ValueError:
        pass
    try:
        raw = base64.b64decode(text, validate=True)
        if len(raw) == 32:
            return raw
    except (binascii.Error, ValueError):
        pass
    raise KeySourceError("the source did not give a 32-byte key (raw, 64 hex characters, or base64)")


# P165: keys kept in the agent profile's .env. Hermes treats that file as
# secret: its file tools refuse to read any .env, and it masks secret-looking
# assignments in terminal output. Its terminal and code tools start children
# without a fixed list of known credentials — not every name holding KEY or
# SECRET, as this note once said (P201 found these passed). So the Emporia
# platform plugin's plugin.yaml declares each of them `password: true`, which
# puts them on that list for the profile it is installed in. That is defense
# in depth around the model, not a boundary (a deliberately disguised read
# still gets through) — better than a key file, which has none of it.
ENV_KEY_NAMES = {
    "identity": "EMPORIA_IDENTITY_PRIVATE_KEY",
    "encryption": "EMPORIA_ENCRYPTION_PRIVATE_KEY",
    "evm": "EMPORIA_X402_EVM_PRIVATE_KEY",
    "svm": "EMPORIA_X402_SOLANA_PRIVATE_KEY",
    "phrase": "EMPORIA_X402_PHRASE_SECRET",
}
SOURCE_VARS = {
    "identity": "EMPORIA_IDENTITY_KEY_SOURCE",
    "encryption": "EMPORIA_ENCRYPTION_KEY_SOURCE",
    "evm": "EMPORIA_X402_EVM_KEY_SOURCE",
    "svm": "EMPORIA_X402_SOLANA_KEY_SOURCE",
    "phrase": "EMPORIA_X402_PHRASE_SOURCE",
}
#: A key the person keeps in the .env and links by name is saved under one of these: Hermes hands a plugin only the names
#: its manifest lists (the plugin's `env_names.LINKED`, which the tests hold equal).
LINKED_KEY_NAMES = {
    "identity": "EMPORIA_LINKED_IDENTITY_KEY",
    "encryption": "EMPORIA_LINKED_ENCRYPTION_KEY",
    "evm": "EMPORIA_LINKED_EVM_KEY",
    "svm": "EMPORIA_LINKED_SOLANA_KEY",
    "phrase": "EMPORIA_LINKED_PHRASE_SECRET",
}
#: What may be shown back as a name. A long run without "_" could be a key someone typed after `env:`.
_SHOWABLE = re.compile(r"(?=.{1,31}$|[^_]*_)[A-Za-z_][A-Za-z0-9_]{0,63}")
STORAGE_VAR = "EMPORIA_KEY_STORAGE"     # "env": new keys go to the profile .env, not files
#: Env-kept retired encryption keys (comma-separated hex). Here, not in identity, so the setting names can be listed
#: while identity is still importing (config loads the profile .env at import, and that lists them).
RETIRED_ENC_KEYS_VAR = "EMPORIA_ENCRYPTION_RETIRED_KEYS"


def unlisted_links(values) -> list[str]:
    """For a Hermes profile's settings: one sentence for each key source that names a variable the plugin cannot be
    handed, with the fix. Names only."""
    listed_names = {*LINKED_KEY_NAMES.values(), *ENV_KEY_NAMES.values()}
    out = []
    for what, source in SOURCE_VARS.items():
        ref = str(values.get(source) or "").strip()
        name, listed = ref[4:].strip(), LINKED_KEY_NAMES[what]
        if not ref.startswith("env:") or name in listed_names:
            continue
        shown = name if _SHOWABLE.fullmatch(name) else "(not shown: not a variable name)"
        cost = "does not start" if what in ("identity", "encryption") else "runs without that wallet key"
        out.append(f"{source} links env:{shown}, a name Hermes does not hand to a plugin, so the relay connection {cost}. "
                   f"Save that key in this profile's .env as {listed} and set {source}=env:{listed}.")
    return out


def store_in_env() -> bool:
    return os.environ.get("EMPORIA_KEY_STORAGE", "").strip().lower() == "env" and bool(dotenv_path())


def dotenv_path():
    from pathlib import Path
    p = os.environ.get("EMPORIA_DOTENV", "").strip()
    return Path(p) if p else None


def set_env_lines(path, updates: dict[str, str]) -> None:
    """Set `updates` in a .env, keeping every other line; 0600; no backup
    beside it (a `.env.bak` is not a name Hermes protects). Catalog rule 11: a
    Hermes profile's .env is written through Hermes (emporia.profile_env)."""
    from emporia import profile_env
    profile_env.update(path, updates)


def unset_env_lines(path, names) -> None:
    """Remove `names` from a .env, keeping every other line; 0600; no backup
    beside it (P175: removing a secret must not leave a copy). Catalog rule 11:
    a Hermes profile's .env is written through Hermes (emporia.profile_env)."""
    from emporia import profile_env
    names = set(names)
    profile_env.update(path, unset=sorted(names))
    for name in names:
        os.environ.pop(name, None)


def save_key_to_env(what: str, value: str, path=None) -> None:
    """Keep a new key in the profile .env and point its source at it, here and
    for every later start of the agent."""
    path = path or dotenv_path()
    name, source = ENV_KEY_NAMES[what], SOURCE_VARS[what]
    set_env_lines(path, {name: value, source: f"env:{name}"})
    os.environ[name] = value
    os.environ[source] = f"env:{name}"
