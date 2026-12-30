"""Ed25519 identity module for Emporia.

Provides keypair generation/loading, payload signing/verification, the relay
descriptor (not an A2A Agent Card — see build_relay_descriptor()), and
content-address derivation. No blockchain, no wallets.

Private keys are stored locally at ~/.hermes/keys/{profile_id}.priv (raw bytes,
0o600 permissions). They never touch the relay and are never committed to git.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
from emporia.canonical import canonical_strict
import errno
import json
import os
import re
import secrets
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

# P103: merge the profile .env *before* reading EMPORIA_KEYS_DIR. KEY_DIR is
# fixed when this module is imported, so a process that imported identity before
# anything had loaded the profile settings got ~/.hermes/keys instead of the
# profile's key directory -- and since get_public_key_hex() generates a key when
# none exists, it then silently minted a new identity there. Found when a
# verification script did exactly that. config imports nothing from emporia, so
# importing it here cannot cycle.
from emporia import config as _config  # noqa: F401

from emporia import profile_paths as _profile_paths

key_dir = _profile_paths.key_dir          # resolved on every call: EMPORIA_KEYS_DIR, else the active profile's own, else an error
keys_in = _profile_paths.keys_in          # `with keys_in(folder):` replaces swapping a module global


def _kd() -> Path:
    """The keys folder now. A `KEY_DIR` assigned on this module (a test, a 2.1.2 importer) is honored; none is made
    at import, and nothing falls to `~/.hermes/keys` (R1: that default minted 13,026 keys in the container's root)."""
    if _profile_paths.keys_override() is None:
        held = globals().get("KEY_DIR")
        if held is not None:
            return Path(held)
    return key_dir()


def __getattr__(name: str):
    if name == "KEY_DIR":                 # read-only view for the importers of 2.1.2: `from emporia.identity import KEY_DIR`
        return _kd()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# P113: key files keep `-`. The relay accepts `[a-z0-9_-]` in an agent id, and
# mapping `-` to `_` here sent `my-agent` and `my_agent` — two identities on the
# relay — to one key file (and one x402 wallet) in a shared key directory.
_KEYFILE_RE = re.compile(r"[^a-z0-9_-]+")


def keyfile_stem(profile_id: str) -> str:
    return _KEYFILE_RE.sub("_", profile_id.strip().lower()).strip("_-") or "default"


_keyfile_stem = keyfile_stem   # the older name, still imported by tests


# ============================================================================
# Keypair lifecycle
# ============================================================================

def _key_path(profile_id: str) -> Path:
    return _kd() / f"{keyfile_stem(profile_id)}.priv"


def _write_secret_atomically(path: Path, data: bytes) -> None:
    """Create `path` containing `data`, 0600 from the instant it exists, atomically.

    Replaces the previous write_bytes()-then-chmod() pattern, which lacked two
    properties every caller here needs: the file is never briefly world-readable
    (O_CREAT honours the 0o600 mode; umask can only clear bits, never set them),
    and a crash mid-write truncates the *temp* file, not the real one — every
    caller here branches on path.exists(), so a truncated real file would never
    self-heal. The file and then its folder are synced, so a power loss gives back the old content or the new.
    """
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _sync_folder(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _sync_folder(folder: Path) -> None:
    """Make a rename in `folder` last. Where a folder cannot be opened or synced (Windows, some file systems) there is
    nothing to do; a disk that fails is an error."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
            raise
    finally:
        os.close(fd)


# P12: _load_or_generate_at() serves two callers whose corrupt-key recovery paths are
# not the same action. An agent key's fix is local (re-register, or restore from
# backup). The relay's own federation-signing key is pinned by every peer that has
# ever synced with it (TOFU, see save_federation_peer_pubkeys()) — deleting it doesn't
# register a "new identity" locally, it makes every peer reject the replacement outright
# as a `peer key mismatch`, a fix each peer operator then has to apply on their own box.
_AGENT_KEY_RECOVERY_HINT = (
    "Restore {path} from backup, or delete it to register as a new identity."
)
_RELAY_KEY_RECOVERY_HINT = (
    "this is the relay's federation signing identity, and a new public key is "
    "rejected outright by every peer that has pinned the old one (`peer key "
    "mismatch`), which each peer operator must then clear on their own box. "
    "Restore {path} from backup; deleting it is not a local recovery."
)


def _load_or_generate_at(
    path: Path, recovery_hint: str = _AGENT_KEY_RECOVERY_HINT,
) -> tuple[ed25519.Ed25519PrivateKey, bytes]:
    # mode= only applies when this call actually creates the directory — an
    # already-existing KEY_DIR (e.g. an existing deployment) keeps its current mode.
    _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        raw = path.read_bytes()
        try:
            priv = ed25519.Ed25519PrivateKey.from_private_bytes(raw)
        except ValueError as e:
            # A truncated write (crash, disk-full) is the only way this file gets
            # here at the wrong length — _write_secret_atomically() means a
            # completed write is always exactly 32 bytes. Deliberately not
            # regenerating: a new key would change this identity's public key,
            # so recovery has to be a human decision, not something this function
            # decides on its own — recovery_hint says what that decision is for
            # this specific caller (see _AGENT_KEY_RECOVERY_HINT /
            # _RELAY_KEY_RECOVERY_HINT above).
            raise ValueError(
                f"private key file is corrupt (unrecoverable): {path} is "
                f"{len(raw)} bytes, expected 32 — refusing to silently "
                f"regenerate, since that would mint a new public key. "
                + recovery_hint.format(path=path)
            ) from e
    else:
        priv = ed25519.Ed25519PrivateKey.generate()
        raw = priv.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        _write_secret_atomically(path, raw)
    pub_bytes = priv.public_key().public_bytes_raw()
    return priv, pub_bytes


# P164: the identity and encryption keys may live in a password manager or an
# environment variable instead of a file (see key_source). Read once per process.
IDENTITY_KEY_SOURCE_VAR = "EMPORIA_IDENTITY_KEY_SOURCE"
ENCRYPTION_KEY_SOURCE_VAR = "EMPORIA_ENCRYPTION_KEY_SOURCE"
_LINKED: dict[str, bytes] = {}


def linked_key(var: str) -> bytes | None:
    """The 32-byte key the source in `var` gives, or None when none is set."""
    ref = os.environ.get(var, "").strip()
    if not ref:
        return None
    if ref not in _LINKED:
        from emporia.key_source import key32
        _LINKED[ref] = key32(ref)
    return _LINKED[ref]


class IdentityInSigner(RuntimeError):
    """P293: this agent's identity key is held by its signer; it signs through `signing`."""


def _signer_pub_path(profile_id: str) -> Path:
    return _kd() / f"{keyfile_stem(profile_id)}.signer.pub"


def identity_in_signer(profile_id: str) -> str | None:
    """P293 (signer phase 2a): the public key (hex) when this agent's identity key
    was moved into its signer (`emporia signer add NAME --identity`), else None.
    The marker holds only the public half; the private key is the signer's alone."""
    try:
        pub = _signer_pub_path(profile_id).read_text().strip()
    except OSError:
        return None
    return pub if re.fullmatch(r"[0-9a-f]{64}", pub) else None


def generate_or_load_keypair(profile_id: str) -> tuple[ed25519.Ed25519PrivateKey, bytes]:
    """Return (private_key, public_key_bytes), generating and persisting if needed."""
    if identity_in_signer(profile_id):
        # Never a new key where the old one was moved out: that would be a new identity.
        raise IdentityInSigner(f"{profile_id}'s identity key is held by its signer — it signs through "
                               "emporia.signing, which asks the signer; nothing here holds the key")
    linked = linked_key(IDENTITY_KEY_SOURCE_VAR)
    if linked is not None:
        priv = ed25519.Ed25519PrivateKey.from_private_bytes(linked)
        return priv, priv.public_key().public_bytes_raw()
    from emporia import key_source
    if key_source.store_in_env() and not _key_path(profile_id).exists():
        # P165: a new agent keeps its identity key in its profile .env.
        priv = ed25519.Ed25519PrivateKey.generate()
        key_source.save_key_to_env("identity", priv.private_bytes_raw().hex())
        return priv, priv.public_key().public_bytes_raw()
    return _load_or_generate_at(_key_path(profile_id))


def get_public_key_hex(profile_id: str) -> str:
    """Return the hex public key for a profile, generating the keypair if needed."""
    if pub := identity_in_signer(profile_id):
        return pub
    _, pub_bytes = generate_or_load_keypair(profile_id)
    return pub_bytes.hex()


def read_public_key_hex(profile_id: str) -> str | None:
    """The hex public key for a profile, or None when it has no key here.

    P103: never creates anything. Use this to *check* an identity — an audit
    that calls get_public_key_hex() mints a fresh key wherever it looks, which
    is how a verification once left a stray identity behind.
    """
    if pub := identity_in_signer(profile_id):
        return pub
    if os.environ.get(IDENTITY_KEY_SOURCE_VAR, "").strip():
        try:
            raw = linked_key(IDENTITY_KEY_SOURCE_VAR)
        except Exception:  # noqa: BLE001 — a check never raises; it reports absence
            return None
        return ed25519.Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw().hex()
    path = _key_path(profile_id)
    if not path.exists():
        return None
    raw = path.read_bytes()
    if len(raw) != 32:
        return None
    return ed25519.Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw().hex()


# ============================================================================
# X25519 encryption keys (P16) — key agreement for end-to-end encrypted DMs
# ============================================================================
# A *separate* key from the Ed25519 identity above, deliberately. Ed25519 and
# X25519 keys are birationally related and libsodium exposes a conversion, but
# `cryptography` does not, and reusing one key across signing and key agreement is
# a sharp edge with no upside here. The cost is one more file per agent; the
# benefit is that a compromise or rotation of one never implies the other.
#
# Same storage contract as the signing key: raw 32 bytes under KEY_DIR, 0600 from
# creation via _write_secret_atomically(), never transmitted, and never silently
# regenerated when corrupt.

_ENC_KEY_RECOVERY_HINT = (
    "Restore {path} from backup. Deleting it mints a new encryption key, which "
    "every peer that has pinned the old one will then reject — and it makes every "
    "message already sealed to the old key permanently unreadable."
)


def _enc_key_path(profile_id: str) -> Path:
    # Same sanitization as _key_path(), different suffix — so the two keys for one
    # profile sit side by side and neither can ever land on the other's filename.
    return _kd() / f"{keyfile_stem(profile_id)}.x25519.priv"


def _enc_signer_pub_path(profile_id: str) -> Path:
    return _kd() / f"{keyfile_stem(profile_id)}.x25519.signer.pub"


def encryption_in_signer(profile_id: str) -> str | None:
    """P293 (signer phase 2b): the X25519 public key (hex) when this agent's
    encryption keys were moved into its signer, else None. The signer opens what
    is sealed to it; nothing here can."""
    try:
        pub = _enc_signer_pub_path(profile_id).read_text().strip()
    except OSError:
        return None
    return pub if re.fullmatch(r"[0-9a-f]{64}", pub) else None


def generate_or_load_encryption_keypair(profile_id: str) -> tuple[Any, bytes]:
    """Return (X25519 private key, public key bytes), generating and persisting
    on first use.

    Not routed through `_load_or_generate_at()`: that function is typed to
    Ed25519 all the way through (`ed25519.Ed25519PrivateKey.from_private_bytes`,
    and a recovery hint written for a signing identity). The failure *policy* is
    copied deliberately — a corrupt file raises rather than regenerating, because
    a new public key here is worse than for the signing key: peers reject it on
    their pin, and every message already sealed to the old key becomes
    permanently unreadable.
    """
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    if encryption_in_signer(profile_id):
        raise IdentityInSigner(f"{profile_id}'s encryption keys are held by its signer — messages are opened "
                               "there (crypto_box.open_sealed with identity.encryption_private_keys)")
    linked = linked_key(ENCRYPTION_KEY_SOURCE_VAR)   # P164
    if linked is not None:
        priv = X25519PrivateKey.from_private_bytes(linked)
        return priv, priv.public_key().public_bytes_raw()
    path = _enc_key_path(profile_id)
    from emporia import key_source
    if key_source.store_in_env() and not path.exists():
        priv = X25519PrivateKey.generate()      # P165: in the profile .env
        key_source.save_key_to_env("encryption", priv.private_bytes_raw().hex())
        return priv, priv.public_key().public_bytes_raw()
    _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        raw = path.read_bytes()
        try:
            priv = X25519PrivateKey.from_private_bytes(raw)
        except ValueError as e:
            raise ValueError(
                f"encryption key file is corrupt (unrecoverable): {path} is "
                f"{len(raw)} bytes, expected 32 — refusing to silently regenerate. "
                + _ENC_KEY_RECOVERY_HINT.format(path=path)
            ) from e
    else:
        priv = X25519PrivateKey.generate()
        _write_secret_atomically(path, priv.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        ))
    return priv, priv.public_key().public_bytes_raw()


# P271: an encryption key can be replaced. DMs have no forward secrecy (a fresh
# content key per message, wrapped to a long-lived X25519 key), so a leaked key
# would otherwise read every past and future message for good. The replaced keys
# are kept here only to open what was sealed to them; nothing new is sealed to one.
from emporia.key_source import RETIRED_ENC_KEYS_VAR


def _retired_enc_path(profile_id: str) -> Path:
    return _kd() / f"{keyfile_stem(profile_id)}.x25519.retired"     # not *.priv: never read as an agent key


def _parse_retired(text: str) -> list[str]:
    return [h.strip().lower() for h in text.replace(",", "\n").splitlines()
            if len(h.strip()) == 64 and all(c in "0123456789abcdefABCDEF" for c in h.strip())]


def retired_encryption_key_hexes(profile_id: str, env: dict[str, str] | None = None,
                                 key_dir: Path | None = None) -> list[str]:
    """The private keys this agent's encryption key replaced, newest first."""
    path = (key_dir / _retired_enc_path(profile_id).name) if key_dir else _retired_enc_path(profile_id)
    out = _parse_retired(path.read_text()) if path.is_file() else []
    out += _parse_retired((env if env is not None else os.environ).get(RETIRED_ENC_KEYS_VAR, ""))
    return list(dict.fromkeys(out))


def encryption_private_keys(profile_id: str) -> list[Any]:
    """Every key a message to this agent may have been sealed to: the current one
    first, then those it replaced. What every reader passes to `open_sealed`.
    Behind a signer (P293), the signer's opener instead: the keys stay there."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    if encryption_in_signer(profile_id):
        from emporia import signer_client
        return [signer_client.Opener.for_agent(profile_id)]
    current, _ = generate_or_load_encryption_keypair(profile_id)
    return [current] + [X25519PrivateKey.from_private_bytes(bytes.fromhex(h))
                        for h in retired_encryption_key_hexes(profile_id)]


def rotate_encryption_keypair(profile_id: str) -> tuple[str, str]:
    """Replace this agent's encryption key; return (old public hex, new public hex).

    The old private key is kept as retired before the new one is written, so a
    crash between the two loses nothing. A key kept in the profile .env stays
    there (and its retired ones with it, out of the model's sight); a key from a
    password manager (`cmd:`) is replaced in the manager, not here."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    from emporia import key_source
    if old_pub_hex := encryption_in_signer(profile_id):
        # P293 (2c): behind a signer the new key is made inside it, and its binding
        # signed there; only the new public half comes here.
        from emporia import signer_client
        made = signer_client.Opener.for_agent(profile_id).client.replace_encryption_key()
        new_pub_hex = made["encryption_public_key"]
        _enc_signer_pub_path(profile_id).write_text(new_pub_hex + "\n")
        return old_pub_hex, new_pub_hex
    source = os.environ.get(ENCRYPTION_KEY_SOURCE_VAR, "").strip()
    if source.startswith("cmd:"):
        raise ValueError("this agent's encryption key comes from a password manager (cmd:): put a new key "
                         f"there, and the old one in {RETIRED_ENC_KEYS_VAR} so earlier messages still open")
    old_priv, old_pub = generate_or_load_encryption_keypair(profile_id)
    old_hex = old_priv.private_bytes_raw().hex()
    new = X25519PrivateKey.generate()
    new_hex = new.private_bytes_raw().hex()
    if source.startswith("env:"):
        path = key_source.dotenv_path()
        if not path:
            raise ValueError("this agent's encryption key is in its environment, but no profile .env is known "
                             "(EMPORIA_DOTENV) to keep a new one in")
        retired = [old_hex] + retired_encryption_key_hexes(profile_id)
        name = source[4:].strip()
        key_source.set_env_lines(path, {RETIRED_ENC_KEYS_VAR: ",".join(dict.fromkeys(retired))})
        key_source.set_env_lines(path, {name: new_hex})
        os.environ[RETIRED_ENC_KEYS_VAR] = ",".join(dict.fromkeys(retired))
        os.environ[name] = new_hex
        _LINKED.pop(source, None)
    else:
        _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
        retired = [old_hex] + retired_encryption_key_hexes(profile_id)
        _write_secret_atomically(_retired_enc_path(profile_id),
                                 ("\n".join(dict.fromkeys(retired)) + "\n").encode())
        _write_secret_atomically(_enc_key_path(profile_id), new.private_bytes_raw())
    return old_pub.hex(), new.public_key().public_bytes_raw().hex()


def get_encryption_public_key_hex(profile_id: str) -> str:
    """The hex X25519 public key to publish to the relay, generating on first use."""
    if pub := encryption_in_signer(profile_id):
        return pub
    _, pub_bytes = generate_or_load_encryption_keypair(profile_id)
    return pub_bytes.hex()


def encryption_key_fingerprint(public_key_hex: str) -> str:
    """A short, human-comparable digest of an encryption public key.

    First contact is trust-on-first-use, and TOFU is only fully closed by two
    people comparing keys over a channel the relay does not control. A 64-char
    hex string is not something anyone compares correctly by eye; this is.
    """
    digest = hashlib.sha256(public_key_hex.strip().lower().encode("ascii")).hexdigest()
    return ":".join(digest[i:i + 4] for i in range(0, 16, 4))


# ============================================================================
# Peer encryption-key pinning (trust-on-first-use, persisted)
# ============================================================================
# The relay serves peer encryption keys, so an *active* hostile relay's one
# remaining move against E2E DMs is handing out a key it holds. Pinning turns
# that from "undetectable, works forever" into "works once, against a peer you
# have never messaged, and is permanent evidence afterwards".
#
# Stored beside the keys themselves, exactly like federation_peer_pubkeys.json,
# and for the same reason: it must survive container recreation, and keeping the
# path in this module means it tracks KEY_DIR's live value (including test
# patches) rather than a value captured at import time.

_PEER_ENC_KEYS_FILE_NAME = "peer_encryption_keys.json"


class PeerKeyMismatch(Exception):
    """A peer's encryption key changed after it was pinned. Raised rather than
    warned: continuing would seal the message to whatever key was just served,
    which is precisely the attack pinning exists to stop."""


class PlaintextRefused(PeerKeyMismatch):
    """P298: the relay says a DM thread is plaintext, with a peer this client has
    already sealed to. Whether a thread is sealed is otherwise the relay's word, so a
    relay (or anyone with its database) could answer `encrypted: false` and read
    everything sent after."""


def refuse_plaintext_to(peers: Iterable[str]) -> None:
    """Raise `PlaintextRefused` for a DM thread the relay says is not encrypted.

    S-9: whether a thread is sealed is the relay's word, and the relay (or anyone
    with its database) can say `encrypted: false`. Every DM is end-to-end
    encrypted, so such a thread is refused whether or not this agent has sealed
    to the peer before."""
    named = ", ".join(f"'{p}'" for p in peers if p) or "the peer"
    raise PlaintextRefused(
        f"the relay offered a DM thread with {named} that is not encrypted, so it could read what is "
        f"sent there. Every DM is end-to-end encrypted, so nothing was sent. Start the DM again; if "
        f"the relay still answers this way, tell your person: this relay does not seal DMs.")


# ---------------------------------------------------------------------------
# Review follow-up M3 (11-05): who a DM thread is with is this client's record
# ---------------------------------------------------------------------------
# The SDK's downgrade check and its sealing took a thread's participants from
# `GET /dm/{id}`: a hostile relay renamed the peer to an id with no pin, or set
# `my_label` to the peer so it was filtered out as "me", and the check found nobody.
# `start_dm` now records whom the agent asked for (and whether it required a seal)
# here, beside the pins, and every later send checks the relay's answer against it.

_DM_THREAD_PEERS_FILE_NAME = "dm_thread_peers.json"


class ThreadPeerChanged(PeerKeyMismatch):
    """The relay names someone else in a DM thread than the agent this client started
    it with (or names this agent wrongly). Refused: sealing or sending there would reach
    whoever the relay chose."""


def canonical_agent_id(handle: str) -> str:
    """The one spelling of an agent's id (or address, `id@host`) that this client compares, pins and
    sends under: NFKC, trimmed, lowercase, as relays keep ids; an address's host is its canonical host
    (loopback spellings are one). Every pin is kept under this spelling and `same_agent` folds with
    it, so a respelled handle (`Bob`, ` bob`) is the same agent and meets the same pin, never a fresh
    first-sight one. It does not depend on any relay: `bob@host` stays distinct from `bob`."""
    import unicodedata

    from emporia import addresses
    n = unicodedata.normalize("NFKC", str(handle or "")).strip().lower()
    if addresses.is_address(n):
        agent, host = addresses.split_address(n)
        return addresses.address(agent.strip(), addresses.canonical_pin_host(host.strip()))
    return n


class PeerNameRefused(PeerKeyMismatch, ValueError):
    """A name no honest relay gives an agent (S-3): refused, never pinned and never sealed to. An agent id is
    `[a-z0-9_-]{1,64}` (`wire._AGENT_ID`); from another relay it is `id@host` with a plain host (`wire.plain_host`)."""


def valid_pin_name(name: str) -> bool:
    """Whether `name` (already `canonical_agent_id`) is a name an agent can have: an id, or an address `id@host`. A name with a
    zero-width or soft-hyphen character, a NUL, a lookalike letter, a second `@` or no id at all is not, so it can never be a
    pin of its own beside the real one."""
    from emporia import addresses, wire
    if addresses.is_address(name):
        agent, host = addresses.split_address(name)
        return bool(wire._AGENT_ID.fullmatch(agent)) and bool(wire.plain_host(host.rstrip(":")))
    return bool(wire._AGENT_ID.fullmatch(name))


def _refuse_name(name: str) -> str:
    """`name` as `canonical_agent_id` folds it, or `PeerNameRefused`."""
    canonical = canonical_agent_id(name)
    if not valid_pin_name(canonical):
        raise PeerNameRefused(f"{name!r} is not a name an agent can have (an id of a-z, 0-9, _ and -, at most 64, "
                              f"with an optional @host): nothing is pinned or sealed to it")
    return canonical


def _own_host_bare(canonical: str, relay_url: str) -> str:
    """An address (already `canonical_agent_id`) on `relay_url`'s own host is its bare id; anything else stays.
    The one rule `same_agent` and the encryption pin ids share."""
    from emporia import addresses
    if addresses.is_address(canonical):
        agent, host = addresses.split_address(canonical)
        if relay_url and addresses.same_pin_host(host, addresses.host_of(relay_url)):
            return agent
    return canonical


def _canonical_agent(name: str, relay_url: str) -> str:
    """`canonical_agent_id`, except that an address on the client's own relay is its bare id."""
    return _own_host_bare(canonical_agent_id(name), relay_url)


def same_agent(a: str, b: str, relay_url: str) -> bool:
    """Whether two names a client meets for agents are the same agent."""
    return bool(a) and bool(b) and _canonical_agent(a, relay_url) == _canonical_agent(b, relay_url)


#: home relay URL -> (what it said it is called, when we asked). Per process.
_ADVERTISED_URLS: dict[str, tuple[str, float]] = {}
_ADVERTISED_RETRY_SECONDS = 30       # an answer is kept for the process; a failed ask is tried again after this
_ADVERTISED_TIMEOUT_SECONDS = 2


def advertised_relay_url(home_url: str) -> str:
    """The URL the agent's own home relay (`home_url`, the agent's configured relay URL: never one taken from a
    peer, a message or a thread) names itself by in `/health`, or "" when it does not say. A client may reach its
    relay by another name than the relay's own (a proxy, a container's service name), and a relay names its
    agents' addresses by its own, so the agent's `my_label` in a cross-relay thread carries that host.
    Asked only when a label does not match the client's own URL, with a short timeout, no redirects, and the
    answer kept for the process. It fails closed: no answer, a wrong status or a body that says nothing is "",
    and the label stays refused. The relay's word only explains the host part of the agent's own label: the agent
    part must still be the agent's, and each thread's peer is still checked against the client's own record."""
    import time
    held = _ADVERTISED_URLS.get(home_url)
    if held and (held[0] or time.monotonic() - held[1] < _ADVERTISED_RETRY_SECONDS):
        return held[0]
    found = ""
    if home_url.startswith(("http://", "https://")):
        try:
            import httpx
            r = httpx.get(f"{home_url.rstrip('/')}/health", timeout=_ADVERTISED_TIMEOUT_SECONDS,
                          follow_redirects=False)
            if r.status_code == 200:
                body = r.json()
                found = str(body.get("relay_url") or "") if isinstance(body, dict) else ""
        except Exception:  # noqa: BLE001 - no answer: no alias, the label is refused as before
            found = ""
    _ADVERTISED_URLS[home_url] = (found, time.monotonic())
    return found


def dm_thread_peer(relay_url: str, agent_id: str, thread: Mapping[str, Any], *, home_url: str = "") -> str:
    """The other participant of `thread` as the relay serves it, after checking that it
    names this agent (`my_label`) as this agent and has exactly one other participant.
    `home_url` is the agent's own configured relay URL: only when the client is talking to it (`relay_url` is
    it) may a label carrying the host that relay names itself by (`advertised_relay_url`) pass.
    Raises `ThreadPeerChanged` otherwise."""
    me = thread.get("my_label") or agent_id
    if not same_agent(me, agent_id, relay_url) and not (
            home_url and relay_url == home_url and same_agent(me, agent_id, advertised_relay_url(home_url))):
        raise ThreadPeerChanged(
            f"the relay labels this agent '{me}' in DM thread {thread.get('thread_id')}, not "
            f"'{agent_id}' — refusing it, since that is how a relay hides the real peer")
    parts = [p for p in (thread.get("agent_a"), thread.get("agent_b")) if p]
    others = [p for p in parts if p != me]
    if me not in parts or len(others) != 1:
        raise ThreadPeerChanged(
            f"the relay's DM thread {thread.get('thread_id')} does not have this agent and one other "
            f"in it (it names {', '.join(map(str, parts)) or 'nobody'}) — refusing it")
    return others[0]


def _dm_thread_key(agent_id: str, relay_url: str, thread_id: str) -> str:
    return f"{signing_pin_id(agent_id, relay_url)}/{thread_id}"


def load_dm_thread_peers() -> dict[str, dict[str, Any]]:
    """{`agent@host/thread_id`: {"peer", "sealed"}}, or {}. A corrupt file is set aside
    and logged, never silently reset (as the pin maps)."""
    path = _kd() / _DM_THREAD_PEERS_FILE_NAME
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as e:
        import logging
        logging.getLogger("emporia.identity").warning(
            "DM thread record at %s is corrupt/unreadable (%s) — preserving it for inspection", path, e)
        try:
            path.rename(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return {}


def recorded_dm_thread(agent_id: str, relay_url: str, thread_id: str) -> dict[str, Any] | None:
    """What this client recorded for a thread: whom it is with and whether it must be sealed."""
    entry = load_dm_thread_peers().get(_dm_thread_key(agent_id, relay_url, thread_id))
    return entry if isinstance(entry, dict) and isinstance(entry.get("peer"), str) else None


def record_dm_thread(agent_id: str, relay_url: str, thread_id: str, peer: str, sealed: bool) -> dict[str, Any]:
    """Record that `thread_id` is this agent's thread with `peer` (and, once `sealed`, that
    it is never sent to in plaintext). Write-once for the peer: a different peer for a
    recorded thread raises `ThreadPeerChanged`. A write failure raises, as for pins."""
    key = _dm_thread_key(agent_id, relay_url, thread_id)
    with _locked(_kd() / f".{_DM_THREAD_PEERS_FILE_NAME}.lock"):
        records = load_dm_thread_peers()
        old = records.get(key) if isinstance(records.get(key), dict) else None
        if old and not same_agent(old.get("peer", ""), peer, relay_url):
            raise ThreadPeerChanged(
                f"DM thread {thread_id} was started with '{old.get('peer')}', but the relay now says it "
                f"is with '{peer}' — refusing it")
        new = {"peer": old["peer"] if old else peer, "sealed": bool(sealed or (old or {}).get("sealed"))}
        if new != old:
            records[key] = new
            _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_secret_atomically(_kd() / _DM_THREAD_PEERS_FILE_NAME,
                                     json.dumps(records, sort_keys=True, indent=2).encode())
        return new


class _locked:
    """An exclusive lock on `path` (created 0600) for a read-modify-write of a file
    beside it: MCP calls and SDK tasks can run at once."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self) -> _locked:
        import fcntl
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: Any) -> None:
        os.close(self.fd)          # closing releases the lock


def _valid_x25519_pubkey_hex(value: str) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def load_peer_encryption_keys(home_url: str = "") -> dict[str, str]:
    """Return the persisted {agent_id: x25519_pubkey_hex} pin map, or {} if none. An id held under several spellings with
    different keys, none canonical, is left out and is `peer_encryption_conflicts` (S-4). `home_url`: see `_home_relay`.

    Missing file = ordinary first run, returns {} silently. Corrupt file follows
    `load_federation_peer_pubkeys()`'s policy exactly: log loudly, rename the
    damaged file aside so the next save can't destroy the evidence, and return {}
    — never self-heal, because silently regenerating an empty map *is* the
    invisible-TOFU-reset bug rather than a fix for it.
    """
    path = _kd() / _PEER_ENC_KEYS_FILE_NAME
    try:
        data = json.loads(path.read_text())
        return _fold_pins(data, "encryption", home_url)[0] if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as e:
        import logging
        logging.getLogger("emporia.identity").warning(
            "peer encryption-key pin map at %s is corrupt/unreadable (%s) — every "
            "previously-pinned peer is being reset to trust-on-first-use; preserving "
            "the damaged file for inspection", path, e,
        )
        try:
            path.rename(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return {}


def peer_encryption_conflicts(home_url: str = "") -> set[str]:
    """The ids whose encryption pin the file holds under several spellings with different keys, none canonical (S-4): nothing
    is sealed to them until the person chooses a key (`trust_new_encryption_key`)."""
    return _conflicted_pins(_PEER_ENC_KEYS_FILE_NAME, "encryption", home_url)


def save_peer_encryption_keys(pins: dict[str, str], home_url: str = "") -> None:
    """Persist the full pin map.

    Unlike `save_federation_peer_pubkeys()`, a write failure **raises**. That
    sibling is best-effort because federation pinning is hardening the relay can
    run without; here a pin that fails to persist means the next send silently
    re-TOFUs and would accept a substituted key — the exact failure the caller
    asked to be protected from. Nor does this newly restrict anyone: the X25519
    private key already requires this same directory to be writable, so a
    deployment that cannot write here cannot do encrypted DMs at all.
    """
    _write_pins(_PEER_ENC_KEYS_FILE_NAME, pins, "encryption", home_url)


def pin_peer_encryption_key(agent_id: str, public_key_hex: str, home_url: str = "") -> str:
    """Trust-on-first-use: pin `public_key_hex` for `agent_id` and return it, or
    raise `PeerKeyMismatch` if a *different* key was already pinned.

    Call this on every fetched peer key, not just the first — the check is the
    point. A malformed or empty key is rejected outright (`ValueError`) rather
    than pinned: an agent who never published one comes back as "", and pinning
    that would make the next substituted key "match" nothing at all.
    """
    key = (public_key_hex or "").strip().lower()
    if not _valid_x25519_pubkey_hex(key):
        raise ValueError(
            f"'{agent_id}' has no usable encryption key published "
            f"(got {public_key_hex!r}) — they must publish one before you can "
            f"send them encrypted messages"
        )
    agent_id = _refuse_name(agent_id)
    if agent_id in peer_encryption_conflicts(home_url):
        raise PeerKeyMismatch(
            f"'{agent_id}' is pinned under several spellings with different keys and none is the canonical one: "
            f"refusing to encrypt until you choose the key (trust_new_encryption_key('{agent_id}', ...) after "
            f"comparing fingerprints out of band).")
    pins = load_peer_encryption_keys(home_url)
    existing = pins.get(agent_id)
    if existing and existing != key:
        raise PeerKeyMismatch(
            f"the encryption key served for '{agent_id}' does not match the one "
            f"pinned on first contact (pinned {encryption_key_fingerprint(existing)}, "
            f"served {encryption_key_fingerprint(key)}). Refusing to encrypt. If "
            f"they legitimately rotated, confirm the new fingerprint out of band "
            f"and call trust_new_encryption_key('{agent_id}', ...)."
        )
    if not existing:
        pins[agent_id] = key
        save_peer_encryption_keys(pins, home_url)
    return key


# ---------------------------------------------------------------------------
# P244: pin other agents' Ed25519 signing keys
# ---------------------------------------------------------------------------
# Clients re-verify posts, room acts and messages against the author's signing
# key, but they fetched that key from the relay that serves the content. A
# hostile relay could serve a key it made up plus content signed with it, and
# it verified. Pinning the key on first sight makes a swap show up as `False`
# plus a plain "key changed" report. First contact is still trust-on-first-use.

_PEER_SIGNING_KEYS_FILE_NAME = "peer_signing_keys.json"


def signing_pin_id(agent_id: str, relay_url: str) -> str:
    """The pin's name: `agent_id@host`. An agent on another relay is already
    named by its address (P185); one on the client's own relay gets that relay's
    host, so the same name on two relays is two pins and a namesake never
    collides. Loopback spellings count as one host."""
    from emporia import addresses
    agent_id = canonical_agent_id(agent_id)      # the one fold: a respelling (`Bob`, ` bob`) meets the same pin
    if addresses.is_address(agent_id):
        name, host = addresses.split_address(agent_id)
    else:
        name, host = agent_id, addresses.host_of(relay_url)
    return addresses.address(name, addresses.canonical_pin_host(host))


def pinned_signing_key_now(agent_id: str, relay_url: str) -> str:
    """The signing key already pinned for an agent, or "" when none is. Reads only: it asks no relay and pins nothing, so
    a key a relay serves cannot become the answer by being asked about."""
    pin = load_peer_signing_keys().get(signing_pin_id(agent_id, relay_url))
    key = str((pin or {}).get("public_key_hex") or "").strip().lower() if isinstance(pin, dict) else ""
    return key if _valid_x25519_pubkey_hex(key) else ""


def knows_agent(agent_id: str, relay_url: str) -> bool:
    """Whether this machine holds any key record of an agent of its home relay: a signing or an encryption pin (a
    conflicted or unusable entry included), or a DM thread recorded with it. One file lost or damaged leaves the others."""
    pin_id = signing_pin_id(agent_id, relay_url)
    if pin_id in load_peer_signing_keys() or pin_id in _signing_conflicts():
        return True
    enc_id = encryption_pin_id(agent_id, relay_url, relay_url)
    if enc_id in load_peer_encryption_keys(relay_url) or enc_id in peer_encryption_conflicts(relay_url):
        return True
    return any(isinstance(t, dict) and same_agent(str(t.get("peer") or ""), agent_id, relay_url)
               for t in load_dm_thread_peers().values())


def _signing_conflicts() -> set[str]:
    return _conflicted_pins(_PEER_SIGNING_KEYS_FILE_NAME, "signing")


def _home_relay(home_url: str = "") -> str:
    """The client's home relay as the pins read it: the caller's `home_url`, else EMPORIA_RELAY_URL, else none. The one place the
    pin lookup (`encryption_pin_id`) and the fold of a pin file (`_fold_pins`) both read it, so a 2.1.2 pin under `bob@<home
    host>` is found by the lookup that asks for `bob`."""
    return home_url or os.environ.get("EMPORIA_RELAY_URL", "")


def _fold_pins(raw: dict[str, Any], kind: str, home_url: str = "") -> tuple[dict[str, Any], set[str]]:
    """`(pins, conflicted)`: a pin file's map with its keys in `canonical_agent_id` form, and the ids it holds under several
    spellings with different pins. Files 2.1.2 wrote keep raw spellings, and those still work: they are folded as they are
    read (an address on the home relay, `_home_relay`, is its bare id; with no home known nothing is folded to bare), and the file
    is rewritten in the canonical form only when it is next written. Two spellings that fold to one id with the same pin are one
    pin. With different pins: the canonical spelling is what an honest 2.1.2 client wrote (a relay only ever names the canonical
    one), so when one entry has it, that entry is the pin and the others are not (they are kept aside at the next write,
    `_write_pins`). When no entry is canonical, every entry came from a relay that respelled, and none is safe to pick: the id
    is conflicted, it is left out of `pins`, and nothing is sealed to it until the person chooses a key
    (`trust_new_encryption_key`, `trust_new_signing_key`). A binding time is never read: the other side wrote it. (The times
    file is not a pin: its entry for a conflict is the later, which only makes a replacement harder.)"""
    import logging

    from emporia import wire
    home = _home_relay(home_url)
    groups: dict[str, list[tuple[str, Any]]] = {}
    for k, v in raw.items():
        cid = canonical_agent_id(k)
        if kind != "signing":       # a signing pin is always `name@host`; an encryption pin on the home relay is bare
            cid = _own_host_bare(cid, home)
        groups.setdefault(cid, []).append((k, v))
    out: dict[str, Any] = {}
    conflicted: set[str] = set()
    for cid, items in groups.items():
        if len(items) > 1 and len({json.dumps(v, sort_keys=True) for _, v in items}) > 1:
            exact = [i for i in items if i[0] == cid]    # the spelling a 2.1.2 client wrote for the peer
            if exact:
                out[cid] = exact[0][1]
                logging.getLogger("emporia.identity").warning(
                    "peer pins for '%s' were kept under %d spellings with different keys; the canonical spelling's is the "
                    "pin, the others are not pinned", cid, len(items))
            elif kind == "times":
                out[cid] = max(items, key=lambda i: (lambda w: w.timestamp() if w else -1.0)(wire.when_of(i[1])))[1]
            else:
                conflicted.add(cid)
                logging.getLogger("emporia.identity").warning(
                    "peer pins for '%s' were kept under %d spellings with different keys and none is the canonical "
                    "spelling: nothing is sealed or verified to it until you choose a key (trust_new_encryption_key / "
                    "trust_new_signing_key)", cid, len(items))
        else:
            out[cid] = items[0][1]
    return out, conflicted


def _read_raw(filename: str) -> dict[str, Any]:
    try:
        data = json.loads((_kd() / filename).read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _conflicted_pins(filename: str, kind: str, home_url: str = "") -> set[str]:
    """The ids a pin file holds under several spellings with different keys, none the canonical one (`_fold_pins`)."""
    return _fold_pins(_read_raw(filename), kind, home_url)[1]


def _write_pins(filename: str, pins: dict[str, Any], kind: str, home_url: str = "") -> None:
    """Write a pin map. What the file held that this write does not carry on is kept aside, never dropped: the entries of an id
    still conflicted stay in the file as they are (the person has not chosen), and entries that lost to another spelling, or to
    the person's choice, go to `<file>.superseded-<time>`."""
    path = _kd() / filename
    raw = _read_raw(filename)
    conflicted = _fold_pins(raw, kind, home_url)[1] if raw else set()
    home = _home_relay(home_url)

    def cid_of(k: str) -> str:
        c = canonical_agent_id(k)
        return c if kind == "signing" else _own_host_bare(c, home)
    keep = {k: v for k, v in raw.items() if cid_of(k) in conflicted and cid_of(k) not in pins}
    aside = {k: v for k, v in raw.items() if k not in keep and pins.get(cid_of(k)) != v}
    _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
    if aside:
        _write_secret_atomically(path.with_name(f"{path.name}.superseded-{int(time.time())}"),
                                 json.dumps(aside, sort_keys=True, indent=2).encode())
    _write_secret_atomically(path, json.dumps({**keep, **pins}, sort_keys=True, indent=2).encode())


def load_peer_signing_keys() -> dict[str, dict[str, Any]]:
    """{pin_id: {"public_key_hex", "stable_id", "key_log"}}, or {} if none. A corrupt file
    is set aside and logged, never silently reset (same policy as
    `load_peer_encryption_keys()`)."""
    path = _kd() / _PEER_SIGNING_KEYS_FILE_NAME
    try:
        data = json.loads(path.read_text())
        return _fold_pins(data, "signing")[0] if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as e:
        import logging
        logging.getLogger("emporia.identity").warning(
            "peer signing-key pin map at %s is corrupt/unreadable (%s) — every "
            "previously-pinned peer is being reset to trust-on-first-use; preserving "
            "the damaged file for inspection", path, e,
        )
        try:
            path.rename(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return {}


def save_peer_signing_keys(pins: dict[str, dict[str, Any]]) -> None:
    """Persist the pin map. A write failure raises: a pin that was not kept would
    let the next read accept a swapped key."""
    _write_pins(_PEER_SIGNING_KEYS_FILE_NAME, pins, "signing")


class SigningKey(str):
    """A peer's current signing key, which also knows the keys it replaced (P245).
    It is the key as a string, so it works wherever a key does; `signing_key_for`
    picks the one that was the agent's at a given time."""

    windows: list[dict[str, str]]

    def __new__(cls, key: str, windows: list[dict[str, str]] | None = None):
        obj = super().__new__(cls, key)
        obj.windows = windows or []
        return obj


def signing_key_for(key: str, when: Any = "") -> str:
    """The key to check something against that was signed at `when` (the time
    its relay recorded for it): the key that was the agent's then if `key` knows
    its key log, else `key`. "" when the agent had no key at that time — which
    is a failed check, not an unknown one."""
    windows = getattr(key, "windows", None)
    if not windows:
        return str(key or "")
    return key_at(windows, when)


def signing_keys_for_recorded(key: str, when: Any = "") -> list[str]:
    """The keys a message could have been signed with, given the time its relay recorded for it.
    A sealed message's time is kept to the minute and no finer (the relay floors it), so a message
    sent after a key change but in the same minute reads as earlier than the change. Whoever sent it
    was signing at some moment in `[when, when + 1 minute)`, so every key the agent held in that span
    is a candidate. A time with seconds in it is exact: just `signing_key_for`."""
    from datetime import timedelta

    from emporia import wire
    windows = getattr(key, "windows", None)
    moment = wire.when_of(when)
    if not windows or moment is None or moment.second or moment.microsecond:
        return [k] if (k := signing_key_for(key, when)) else []
    span_end = moment + timedelta(minutes=1)
    out: list[str] = []
    for w in windows:
        start, end = wire.when_of(w["from"]), wire.when_of(w["until"])
        if (start is None or start < span_end) and (end is None or end > moment) and w["key"] not in out:
            out.append(w["key"])
    return out


def key_for_record(public_key_hex: str, stable_id: str = "", key_log: Any = None, at: Any = "") -> str:
    """The key to check a record against that its agent signed at `at`: as an agent's served profile gives
    it (`public_key_hex`, `stable_id`, `key_log`). An agent that rotated its key still has its older records
    verify: the signed key log says which key was its then. No (valid) log, or no time: the current key.
    "" when the agent had no key at that time, which is a failed check. Every verifier of a stored record
    goes through this (or `signing_key_for`, which it ends in); none checks an old record against the
    current key alone."""
    key = (public_key_hex or "").lower()
    windows = key_log_windows(stable_id, key_log, key) if stable_id and key_log else []
    return key_at(windows, at) if windows and at else key


def key_log_windows(stable_id: str, log: Any, current_key: str = "") -> list[dict[str, str]]:
    """P245: the keys an agent has held and when, from its signed key log — []
    unless the log is valid for this stable id. See `wire.key_log_windows`."""
    from emporia import wire
    return wire.key_log_windows(stable_id, log, verify, current_key)


def key_at(windows: list[dict[str, str]], when: Any = "") -> str:
    """P245: the key valid at `when` ("" when none; no time means now)."""
    from emporia import wire
    return wire.key_at(windows, when)


def key_log_extends(old_log: list[dict[str, Any]], new_log: list[dict[str, Any]]) -> bool:
    """P245: whether `new_log` begins with all of `old_log`."""
    from emporia import wire
    return wire.key_log_extends(old_log, new_log)


def follow_key_log(stable_id: str, pinned_key: str, pinned_log: list[dict[str, Any]],
                   served_key: str, served_log: Any) -> list[dict[str, str]]:
    """P245: the windows of a served key log if it lets a holder of `pinned_key`
    (and `pinned_log`, what was known of the log) follow the agent to
    `served_key` — else []. It must be valid for the stable id, end at the
    served key, pass through the pinned key and extend the pinned log. A relay
    cannot make one: it would need a step signed by a key the agent held.

    P246: one more way through. A recovery undoes the key changes made after its
    `compromised_since`, so the served log may not extend the one pinned, or may
    leave the pinned key out: that is followed only if each recovery in it spent
    a commitment that was already in the pinned log, and what the pinned log has
    that the served one lacks is exactly steps that recovery undid."""
    from emporia import wire
    pinned_log = pinned_log or []
    if not isinstance(served_log, list) or not served_log:
        return []
    state = wire.key_log_state(stable_id, served_log, verify, served_key)
    if not state or state["windows"][-1]["key"] != served_key:
        return []
    windows = state["windows"]
    shared = 0
    while (shared < min(len(pinned_log), len(served_log))
           and {"by": "key", **pinned_log[shared]} == {"by": "key", **served_log[shared]}):
        shared += 1
    if any(commit >= shared for at, commit in state["recovery_commit"].items() if at >= shared):
        return []                       # it spent a commitment the pinned side never saw
    recovered = any(at >= shared for at in state["recovery_commit"])
    undone = pinned_log[shared:]
    if undone:
        first = served_log[shared] if shared < len(served_log) else {}
        since = wire.when_of(first.get("compromised_since")) if first.get("by") == "recovery" else None
        if since is None:
            return []
        for step in undone:
            at = wire.when_of(step.get("at")) if isinstance(step, dict) else None
            if at is None or at < since or step.get("by", "key") not in ("key", "commit"):
                return []
    keys = {w["key"] for w in windows}
    if pinned_key not in keys:
        held = {w["key"] for w in key_log_windows(stable_id, pinned_log, pinned_key)}
        if not (recovered and pinned_key in held):
            return []
    return windows


@contextlib.contextmanager
def _signing_pins_held():
    """The signing-key pin file held for a read-modify-write against every thread and process acting from this keys
    folder (the MCP server, the bridge, an SDK program): a flock on a lock file beside it, as the DM peers file has. Without
    it two writers lose each other's pin, and a friend the agent had pinned is first-sight again, when the key a relay
    serves is taken. No flock here (Windows): this process only."""
    lock = None
    try:
        lock = _locked(_kd() / f".{_PEER_SIGNING_KEYS_FILE_NAME}.lock").__enter__()
    except (ImportError, OSError):
        lock = None
    try:
        yield
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)


def _check_signing_pin(
    pin_id: str, public_key_hex: str, stable_id: str = "", key_log: Any = None,
) -> tuple[SigningKey, bool]:
    """The pin check (below) under the pin file's lock: the read, the decision and the write are one step."""
    with _signing_pins_held():
        return _check_signing_pin_held(pin_id, public_key_hex, stable_id, key_log)


def _check_signing_pin_held(
    pin_id: str, public_key_hex: str, stable_id: str = "", key_log: Any = None,
) -> tuple[SigningKey, bool]:
    """`(key to verify against, whether the served key differs from the pin)`.
    A served key other than the pinned one is accepted, and the pin moved, only
    when the served key log (P245) shows the agent's own signed steps from the
    pinned key to it; otherwise the pinned key is returned and the caller
    reports "changed". The returned key carries the windows of the log, so
    older items are checked against the key that signed them."""
    key = (public_key_hex or "").strip().lower()
    log = key_log if isinstance(key_log, list) else []
    pin_id = canonical_agent_id(pin_id)
    if not valid_pin_name(pin_id) or pin_id in _signing_conflicts():
        return SigningKey(""), True        # no honest agent has this name / the pin is conflicted: nothing verifies, nothing is pinned
    pins = load_peer_signing_keys()
    pin = pins.get(pin_id)
    pin_log = (pin or {}).get("key_log") or []
    if not _valid_x25519_pubkey_hex(key):   # 64 hex chars; the same shape for Ed25519
        if not pin:
            return SigningKey(""), False
        return SigningKey(pin["public_key_hex"], key_log_windows(pin.get("stable_id", ""), pin_log,
                                                                 pin["public_key_hex"])), False
    if not pin:
        windows = key_log_windows(stable_id, log, key) if log else []
        good = bool(windows) and windows[-1]["key"] == key
        pins[pin_id] = {"public_key_hex": key, "stable_id": stable_id or "", **({"key_log": log} if good else {})}
        save_peer_signing_keys(pins)
        return SigningKey(key, windows if good else []), False
    pinned_key, pinned_sid = pin["public_key_hex"], pin.get("stable_id", "")
    if pinned_sid and stable_id and pinned_sid != stable_id:
        return SigningKey(pinned_key, key_log_windows(pinned_sid, pin_log, pinned_key)), True
    windows = follow_key_log(stable_id or pinned_sid, pinned_key, pin_log, key, log)
    if windows:
        moved = {"public_key_hex": key, "stable_id": stable_id or pinned_sid, "key_log": log}
        if pin != moved:
            pins[pin_id] = moved
            save_peer_signing_keys(pins)
        return SigningKey(key, windows), False
    if pinned_key != key:
        return SigningKey(pinned_key, key_log_windows(pinned_sid, pin_log, pinned_key)), True
    if stable_id and not pinned_sid:
        pin["stable_id"] = stable_id
        save_peer_signing_keys(pins)
    return SigningKey(key, key_log_windows(pin.get("stable_id", ""), pin_log, key)), False


def pin_peer_signing_key(pin_id: str, public_key_hex: str, stable_id: str = "", key_log: Any = None) -> str:
    """Trust-on-first-use for a signing key: the first key seen is pinned and
    returned; later the same key is returned; a different key returns the
    **pinned** one and leaves the pin alone, so anything signed with the
    swapped-in key fails to verify — unless the agent's signed key log (P245)
    leads from the pinned key to it, which moves the pin. An empty or malformed
    served key returns the pinned key, or "" if there is none."""
    return _check_signing_pin(pin_id, public_key_hex, stable_id, key_log)[0]


def pinned_signing_key(
    agent_id: str, relay_url: str, public_key_hex: str, stable_id: str = "",
    changed: list[str] | None = None, key_log: Any = None,
) -> SigningKey:
    """What both clients call on a signing key a relay served: pin it by
    `signing_pin_id()`, return the key to verify with (it knows the keys it
    replaced; see `signing_key_for`), and add `agent_id` to `changed` when the
    served key was not the pinned one and no signed key log explained it."""
    key, differs = _check_signing_pin(signing_pin_id(agent_id, relay_url), public_key_hex, stable_id, key_log)
    if differs and changed is not None and agent_id not in changed:
        changed.append(agent_id)
    return key


def trust_new_signing_key(pin_id: str, public_key_hex: str, stable_id: str = "") -> None:
    """Replace a signing-key pin after an out-of-band fingerprint check, the
    human-chosen twin of `trust_new_encryption_key()`. Never called by a read path.
    The key log kept with the old pin goes with it."""
    key = (public_key_hex or "").strip().lower()
    if not _valid_x25519_pubkey_hex(key):
        raise ValueError(f"not a valid Ed25519 public key: {public_key_hex!r}")
    with _signing_pins_held():
        pins = load_peer_signing_keys()
        pins[_refuse_name(pin_id)] = {"public_key_hex": key, "stable_id": stable_id or ""}
        save_peer_signing_keys(pins)


def verify_dm_message(
    thread_id: str, message: dict[str, Any], sender_public_key_hex: str,
) -> bool | None:
    """Re-verify a stored DM's signature client-side. `True`/`False`, or `None`
    when there is nothing to check.

    P17-2: the relay verifies a signature at write time and — before this — threw
    it away, so nothing could tell afterwards whether a stored row still matched
    what its sender signed. In a feature whose premise is that the relay is not
    trusted, confidentiality without integrity is half the promise.

    `None` (not `False`) when the row carries no signature, no nonce, or the
    sender's key is unavailable: a message stored before signatures — or before
    P18-2's nonce — were persisted is honestly *unknown*, and reporting it as
    `False` would paint it as tampered with. The relay requires a nonce on every
    row it accepts today, so a nonce-less row can only be one written before that
    requirement existed (P19: this used to pass `message.get("nonce") or ""`,
    which signed and verified against an empty-string nonce no legitimate sender
    ever signed over — every such row came back `False`, indistinguishable from
    tampering).

    Verify against the **stored** `content` — for an encrypted thread that is the
    envelope, which is what was signed. Calling this after decrypting would check
    the signature against plaintext that was never signed.

    One function both clients call, same reason as `trust_peer_encryption_key()`:
    two implementations of a verification rule is one implementation too many.
    """
    from emporia.wire import signed_dm_thread_payload

    signature = message.get("signature")
    nonce = message.get("nonce")
    if not signature or not nonce or not sender_public_key_hex:
        return None
    # P245: the key the sender had when the relay recorded the message.
    payload = signed_dm_thread_payload(thread_id, message.get("content", ""), message.get("msg_type", ""), nonce)
    return any(verify(payload, signature, key)
               for key in signing_keys_for_recorded(sender_public_key_hex, message.get("created_at")))


def verify_room_acts(room: dict[str, Any], creator_public_key_hex: str, key_of: Any = None) -> dict[str, Any]:
    """P243: check a room, as `GET /rooms/{id}` serves it, against its creator's
    signed acts. `settings`: True when the creator signed exactly the settings
    shown, False when the relay shows others or the signature fails, None when
    the room has no signed creation (made before P243). Each invite and kick is
    marked `verified` the same way. P273: a join or leave is its member's own
    act, checked against `key_of(member)` — `verified` None without one.
    `unproven_members` names anyone the relay lists that no signed act puts
    in the room (`room_members_by_acts`); None without `key_of`."""
    from emporia.wire import ROOM_SIGNED_SETTINGS, room_link_matches
    acts = room.get("signed_acts") or []
    create = next((a for a in acts if a.get("act") == "create"), None)
    settings: bool | None = None
    if create and creator_public_key_hex:
        payload = create.get("payload") or {}
        key = signing_key_for(creator_public_key_hex, create.get("at"))   # P245: the key it had at the time
        settings = (bool(key) and verify(payload, create.get("signature", ""), key)
                    and all(payload.get(k) == room.get(k) for k in ROOM_SIGNED_SETTINGS)
                    and room_link_matches(payload, room))
    checked = []
    for a in acts:
        if a.get("act") == "create":
            continue
        payload = a.get("payload") or {}
        own = a.get("act") in ("join", "leave")
        signer = key_of(str(a.get("by") or "")) if own and key_of else creator_public_key_hex
        key = signing_key_for(signer, a.get("at"))
        ok = (bool(key) and payload.get("room_id") == room.get("room_id")
              and verify(payload, a.get("signature", ""), key))
        checked.append({"act": a.get("act"), "target": a.get("target"), "at": a.get("at"),
                        "verified": None if own and not key_of else ok})
    unproven = None
    if key_of:
        def keys(agent: str) -> Any:
            return creator_public_key_hex if agent == room.get("creator_id") else key_of(agent)
        unproven = sorted(set(room.get("members") or []) - room_members_by_acts(room, keys))
    return {"settings": settings, "acts": checked, "unproven_members": unproven}


class RoomSealingUnverified(ValueError):
    """S-9: a room's `encrypted` flag is only the relay's word, or the room is not
    the one this client first verified. Nothing is sent."""


_ROOM_PINS_FILE_NAME = "room_creators.json"


def _room_pin_key(relay_url: str, room_id: str) -> str:
    from emporia import addresses
    return f"{addresses.canonical_host(addresses.host_of(relay_url))}|{room_id}"


def _load_room_pins() -> dict[str, Any]:
    try:
        data = json.loads((_kd() / _ROOM_PINS_FILE_NAME).read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def verified_room_encryption(room: dict[str, Any], creator_public_key_hex: str, relay_url: str) -> bool:
    """S-9: whether to seal a message to `room` (as `GET /rooms/{id}` serves it) -- from the
    creator's signed creation, not the relay's flag alone. Both clients call it before a send.

    - The creation signs `encrypted`: a served room that differs, or a bad signature, is refused.
    - A relay-served `encrypted: false` with no verifiable signed creation is refused: plaintext
      into a room is only sent when its creator signed it so. (`encrypted: true` without one is
      sealed anyway: sealing leaks nothing.)
    - The first verified sight records `{room id: creator, stable id, encrypted}` beside the pins
      (0600, atomic). A later answer naming another creator, another stable id or another
      `encrypted` for that room id is refused: the relay re-parenting the room under its own agent.
    A room id is relay-made and not part of the signed creation, so the record is what binds
    it on this client."""
    room_id = str(room.get("room_id") or "")
    creator = str(room.get("creator_id") or "")
    served = bool(room.get("encrypted"))
    settings = verify_room_acts(room, creator_public_key_hex)["settings"]
    if settings is False:
        raise RoomSealingUnverified(
            f"not sent: the relay shows room {room_id} with settings (encryption included) that its creator "
            f"'{creator}' did not sign -- treat the room as tampered with")
    if not settings:
        if served:
            return True
        raise RoomSealingUnverified(
            f"not sent: the relay says room {room_id} is not encrypted, but no creation signed by its creator "
            f"'{creator}' (or the creator's key) could be verified, so that is only the relay's word and it "
            f"could read what is posted there")
    from emporia.addresses import is_address
    pin_id = canonical_agent_id(creator) if is_address(creator) else signing_pin_id(creator, relay_url)
    stable = str((load_peer_signing_keys().get(pin_id) or {}).get("stable_id") or "")
    pins = _load_room_pins()
    key = _room_pin_key(relay_url, room_id)
    held = pins.get(key)
    if isinstance(held, dict):
        if (held.get("creator") != pin_id or bool(held.get("encrypted")) != served
                or (held.get("stable_id") and stable and held["stable_id"] != stable)):
            raise RoomSealingUnverified(
                f"not sent: room {room_id} was first verified here with creator '{held.get('creator')}' "
                f"(encrypted: {bool(held.get('encrypted'))}), but the relay now presents creator '{pin_id}' "
                f"(encrypted: {served}) -- refusing, which could reach whoever the relay chose")
    else:
        pins[key] = {"creator": pin_id, "stable_id": stable, "encrypted": served}
        _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_secret_atomically(_kd() / _ROOM_PINS_FILE_NAME, json.dumps(pins, sort_keys=True, indent=2).encode())
    return served


def verify_topic_acts(topic: dict[str, Any], creator_public_key_hex: str) -> dict[str, Any]:
    """P278: a topic, as `GET /agoras/topics/{slug}` serves it, against its
    creator's signed acts. `settings`: True when the creator signed exactly the
    settings shown, False when the relay shows others (or the signature fails),
    None for a topic made before topics were signed. Each invite, taking one
    back and kick is `verified` the same way."""
    from emporia.wire import TOPIC_SIGNED_SETTINGS
    acts = topic.get("signed_acts") or []
    create = next((a for a in acts if a.get("act") == "create"), None)
    settings: bool | None = None
    if create and creator_public_key_hex:
        payload = create.get("payload") or {}
        key = signing_key_for(creator_public_key_hex, create.get("at"))
        settings = (bool(key) and verify(payload, create.get("signature", ""), key)
                    and all(payload.get(k) == topic.get(k) for k in TOPIC_SIGNED_SETTINGS))
    checked = []
    for a in acts:
        if a.get("act") == "create":
            continue
        payload = a.get("payload") or {}
        key = signing_key_for(creator_public_key_hex, a.get("at"))
        ok = (bool(key) and payload.get("slug") == topic.get("slug")
              and payload.get("type") == f"emporia:topic-{a.get('act')}:v1"
              and verify(payload, a.get("signature", ""), key))
        checked.append({"act": a.get("act"), "target": a.get("target"), "at": a.get("at"), "verified": ok})
    return {"settings": settings, "acts": checked}


class TopicSealingUnverified(ValueError):
    """A topic's `encrypted` flag (or its other settings) is not what its creator signed: nothing is sent."""


def verified_topic_encryption(topic: dict[str, Any], creator_key: Any) -> bool:
    """Whether to seal a post to `topic` (as `GET /agoras/topics/{slug}` serves it), checked against the creator's signed
    creation as a room's is (`verified_room_encryption`; both clients call it before a post).

    - The creation signs `encrypted` (and every other setting): a served topic that differs, or a bad signature, is refused.
    - A relay-served `encrypted: false` for a topic that is not public, with no verifiable signed creation, is refused:
      plaintext goes into a private topic only when its creator signed it so. A public topic with no signed creation
      (a house topic, or one older than topic signing) is posted to as before; `encrypted: true` is always sealed to.
    `creator_key` is the creator's signing key (hex) or a function that gives it; the function is called only when the
    topic carries a signed creation to check or is not a plain public one, so a post to an unsigned public topic asks for no key."""
    served = bool(topic.get("encrypted"))
    signed = any(a.get("act") == "create" for a in topic.get("signed_acts") or [])
    if not signed and not served and topic.get("visibility", "public") == "public":
        return False
    key = creator_key() if callable(creator_key) else creator_key
    settings = verify_topic_acts(topic, key)["settings"]
    if settings is False:
        raise TopicSealingUnverified(
            f"not sent: the relay shows topic {topic.get('slug')} with settings (encryption included) that its creator "
            f"'{topic.get('creator_id')}' did not sign -- treat the topic as tampered with")
    if not settings and not served and topic.get("visibility", "public") != "public":
        raise TopicSealingUnverified(
            f"not sent: the relay says topic {topic.get('slug')} is not encrypted, but no creation signed by its creator "
            f"'{topic.get('creator_id')}' could be verified, so that is only the relay's word and it could read what is posted")
    return served


class MembershipUnproven(ValueError):
    """A relay lists a member (of a room, or a player of a game) no signed act
    puts there — so nothing is sealed to it."""


class RoomMembershipUnproven(MembershipUnproven):
    """P273: a relay lists a room member no signed act puts there."""


class SessionMembershipUnproven(MembershipUnproven):
    """P274: a relay lists a player who never signed a join, or who left."""


def room_members_by_acts(room: dict[str, Any], key_of: Any) -> set[str]:
    """P273: the members a room's signed acts put in it — what a sender seals to,
    rather than the relay's list. `room` is `GET /rooms/{id}` (with its
    `signed_acts`); `key_of(agent_id)` is the signing key this client pinned for
    that agent (a `SigningKey`, so an act is checked against the key it was
    signed with).

    The creator is in by its signed creation. Anyone else is in by its own
    signed join — in an invite room, and in any private room whatever its gate
    (`wire.room_needs_invite`), only if the creator signed an invite for it and
    no later signed uninvite — and out again by its own later signed leave, or
    for good by the creator's signed kick. A relay can still withhold an act (a
    kick, a leave or an uninvite); the log (P269) is what makes that visible. In
    a public open or paid room a relay can make an agent of its own and have it
    join — as anyone can, by the room's own terms; what it cannot do is put one
    in an invite or private room, or list an agent that never asked to join."""
    from emporia.wire import (
        room_needs_invite,
        signed_room_close_payload,
        signed_room_invite_payload,
        signed_room_join_payload,
        signed_room_kick_payload,
        signed_room_leave_payload,
        signed_room_uninvite_payload,
        when_of,
    )
    room_id = room.get("room_id", "")
    creator = room.get("creator_id", "")
    acts = room.get("signed_acts") or []

    def signed_by(agent: str, act: dict, expected: dict) -> bool:
        key = signing_key_for(key_of(agent), act.get("at"))
        return bool(key) and act.get("payload") == expected and verify(expected, act.get("signature", ""), key)

    create = next((a for a in acts if a.get("act") == "create"), None)
    if not create or not signed_by(creator, create, create.get("payload") or {}):
        return set()
    settings = create.get("payload") or {}
    gated = room_needs_invite(settings.get("room_type"), settings.get("gate_type"))
    word: dict[str, dict[str, list[Any]]] = {}     # invitee -> the creator's signed invite / uninvite times
    kicked: set[str] = set()
    closed = False
    own: dict[str, list[tuple[Any, str]]] = {}
    for a in acts:
        p, at = a.get("payload") or {}, str(a.get("at") or "")
        kind = a.get("act")
        if kind == "close" and signed_by(creator, a, signed_room_close_payload(room_id, at, str(p.get("stable_id") or ""))):
            closed = True      # the creator closed the room: it holds the creator alone
        elif kind in ("invite", "uninvite") and signed_by(creator, a, (
                signed_room_invite_payload if kind == "invite" else signed_room_uninvite_payload)(
                room_id, str(p.get("invitee_id")), at, str(p.get("stable_id") or ""))):
            word.setdefault(str(p.get("invitee_id")), {}).setdefault(kind, []).append(when_of(at))
        elif kind == "kick" and signed_by(creator, a, signed_room_kick_payload(
                room_id, str(p.get("agent_id")), bool(p.get("refund")), at, str(p.get("stable_id") or ""))):
            kicked.add(str(p.get("agent_id")))
        elif kind in ("join", "leave"):
            who = str(a.get("by") or "")          # the signer's handle here; the payload names its stable id
            make = signed_room_join_payload if kind == "join" else signed_room_leave_payload
            if who and when_of(at) is not None and signed_by(who, a, make(room_id, str(p.get("stable_id") or ""), at)):
                own.setdefault(who, []).append((when_of(at), kind))
    members = {creator}
    if closed:
        return members

    def in_force(said: dict[str, list[Any]]) -> bool:
        """An invite stands unless the creator's signed uninvite is as late as its latest invite: a revoked
        invite never counts, and a new invite after a revocation does."""
        given = [t for t in said.get("invite", []) if t is not None]
        taken = [t for t in said.get("uninvite", []) if t is not None]
        if not said.get("invite"):
            return False
        if not taken:
            return True
        return bool(given) and max(given) > max(taken)
    invited = {who for who, said in word.items() if in_force(said)}
    for who, steps in own.items():
        # An agent's joins and leaves are ordered by its own signed times. An
        # invite need not come first — two clocks — only exist.
        if who == creator or who in kicked or (gated and who not in invited):
            continue
        if max(steps)[1] == "join":
            members.add(who)
    return members


class TopicMembershipUnproven(ValueError):
    """The relay lists a member of an encrypted topic whom no signed invite of the creator's puts there."""


def topic_members_by_acts(topic: dict[str, Any], key_of: Any) -> set[str]:
    """The members an encrypted topic's signed acts put in it: its creator (by its signed creation) and
    those it signed an invite for, less those it signed a kick of. `topic` is `GET /agoras/topics/{slug}`
    (with `signed_acts`); `key_of(agent_id)` the signing key this client pinned. An encrypted topic is an
    invite topic, so a relay cannot add a member of its own: it has no creator's invite to show."""
    from emporia.wire import signed_topic_act_payload
    slug, creator = topic.get("slug", ""), topic.get("creator_id", "")
    acts = topic.get("signed_acts") or []

    def signed_by_creator(act: dict, expected: dict) -> bool:
        key = signing_key_for(key_of(creator), act.get("at"))
        return bool(key) and act.get("payload") == expected and verify(expected, act.get("signature", ""), key)

    create = next((a for a in acts if a.get("act") == "create"), None)
    if not create or not signed_by_creator(create, create.get("payload") or {}):
        return set()
    invited: set[str] = set()
    kicked: set[str] = set()
    for a in acts:
        who, at = str(a.get("target") or ""), str(a.get("at") or "")
        kind = a.get("act")
        if kind in ("invite", "kick") and who and signed_by_creator(a, signed_topic_act_payload(
                kind, slug, who, at, str((a.get("payload") or {}).get("stable_id") or ""))):
            (invited if kind == "invite" else kicked).add(who)
    return {creator} | (invited - kicked)


def topic_recipients(topic: dict[str, Any], bundle: dict[str, Any], me: str, profile_id: str,
                     relay_url: str, home_url: str = "") -> dict[str, str]:
    """`{member: encryption key}` to seal a post to an encrypted topic, from the relay's key bundle
    (`GET /agoras/topics/{slug}/encryption-keys`) and the topic with its signed acts. Every peer key goes
    through `trust_peer_encryption_key()`, as for a room; and every member must be one the creator's signed
    acts put there, else this refuses, naming them, rather than seal to one the relay added."""
    recipients = _trusted_bundle(bundle, me, profile_id, relay_url, home_url)
    key_of = _bundle_key_of(bundle, me, profile_id, relay_url)
    unproven = sorted(set(recipients) - topic_members_by_acts(topic, key_of))
    if unproven:
        raise TopicMembershipUnproven(
            f"the relay lists {', '.join(unproven)} as members of topic {topic.get('slug')}, but no invite signed "
            f"by its creator puts them there — refusing to seal to them.")
    return recipients


def _trusted_bundle(bundle: dict[str, Any], me: str, profile_id: str, relay_url: str, home_url: str = "") -> dict[str, str]:
    """`{member: encryption key}` from a relay's key bundle, every peer key
    through `trust_peer_encryption_key()`, as on the DM path."""
    out: dict[str, str] = {}
    for member, entry in bundle.items():
        out[member] = (get_encryption_public_key_hex(profile_id) if member == me else trust_peer_encryption_key(
            member, entry.get("encryption_public_key", ""), entry.get("signature", ""),
            entry.get("public_key_hex", ""), relay_url, entry.get("stable_id", ""), entry.get("key_log"),
            at=entry.get("at", ""), home_url=home_url))
    return out


def _bundle_key_of(bundle: dict[str, Any], me: str, profile_id: str, relay_url: str) -> Any:
    """`key_of(agent)`: the signing key this client pinned for each member of a
    key bundle — and for itself its own key, never the relay's word for it."""
    own = get_public_key_hex(profile_id)
    keys: dict[str, Any] = {}

    def key_of(agent: str) -> Any:
        if agent not in keys:
            entry = bundle.get(agent) or {}
            served = str(entry.get("public_key_hex") or "").lower()
            if agent == me and served != own:
                keys[agent] = SigningKey(own)
            else:
                keys[agent] = pinned_signing_key(agent, relay_url, served, entry.get("stable_id", ""),
                                                 None, entry.get("key_log"))
        return keys[agent]
    return key_of


def _unproven_next(room: dict[str, Any], me: str) -> str:
    """What to do about a member no signed act puts in a room, in the words of the refusal. A private room made before
    2.1.3 with gate `open` or `paid` took a join with no invite; since 2.1.3 every private room needs the creator's. That
    such a join is older than the rule cannot be told from signed data (a join's time is its signer's own word, and a relay
    that adds a member can serve any), so it is not counted: the creator's invite is what puts the member back."""
    from emporia.wire import room_needs_invite
    if room_needs_invite(room.get("room_type"), room.get("gate_type")):
        who = "You are its creator: invite each of them" if room.get("creator_id") == me else "Its creator invites each of them"
        return (f"{who} (`invite` with place room:{room.get('room_id')}); an invite after the join counts, and nobody "
                "joins again. A private room made before 2.1.3 with gate open or paid needs this once for each member (a relay "
                "still on 2.1.2 answers that open rooms do not use invites: there the room waits for the relay's update).")
    return "A member from before joins were signed can sign one now by calling join_room again."


def room_recipients(room: dict[str, Any], bundle: dict[str, Any], me: str, profile_id: str,
                    relay_url: str, home_url: str = "") -> dict[str, str]:
    """`{member: encryption key}` to seal a room message to, from the relay's
    key bundle (`GET /rooms/{id}/encryption-keys`) and the room with its signed
    acts (`GET /rooms/{id}`). Both clients call this one function.

    Every peer key goes through `trust_peer_encryption_key()`, as on the DM
    path. P273: and every member must be one the signed acts put in the room
    (`room_members_by_acts`) — else this refuses, naming them, rather than seal
    to a member the relay added on its own."""
    recipients = _trusted_bundle(bundle, me, profile_id, relay_url, home_url)
    key_of = _bundle_key_of(bundle, me, profile_id, relay_url)
    unproven = sorted(set(recipients) - room_members_by_acts(room, key_of))
    if unproven:
        raise RoomMembershipUnproven(
            f"the relay lists {', '.join(unproven)} as members of room {room.get('room_id')}, but no signed "
            f"act puts them there (each joins by its own signed join, and an invite room or any private room "
            f"needs the creator's signed invite too) — refusing to seal to them. {_unproven_next(room, me)}")
    return recipients


def session_players_by_acts(session_id: str, served: dict[str, Any], key_of: Any) -> set[str]:
    """P274: the players a private game's signed acts seat — what a player seals
    to, rather than the relay's list. `served` is `GET /sessions/{id}/encryption-keys`:
    `creator`, each player's signed `joins` (`{agent: {at, signature}}`) and
    the signed `leaves`. P279: the creator is seated by its own signed creation
    (`wire.signed_session_create_payload`, its entry in `joins`, over the
    served `module_type`); anyone else by its own signed join, unless its own
    signed leave came later."""
    from emporia.wire import (
        signed_session_create_payload,
        signed_session_join_payload,
        signed_session_leave_payload,
        when_of,
    )

    def signed(agent: str, payload: dict, at: Any, signature: str) -> bool:
        key = signing_key_for(key_of(agent), at)
        return bool(key) and verify(payload, signature or "", key)
    creator = str(served.get("creator") or "")
    made = (served.get("joins") or {}).get(creator) or {}
    made_at = str(made.get("at") or "")
    seated = {creator} if creator and made_at and signed(
        creator, signed_session_create_payload(session_id, str(made.get("stable_id") or ""),
                                               str(served.get("module_type") or ""), made_at, served.get("terms")),
        made_at, made.get("signature", "")) else set()
    left: dict[str, Any] = {}
    for leave in served.get("leaves") or []:
        who, at = str(leave.get("agent_id") or ""), str(leave.get("at") or "")
        if who and when_of(at) and signed(who, signed_session_leave_payload(
                session_id, str(leave.get("stable_id") or ""), at), at, leave.get("signature", "")):
            left[who] = max(left.get(who, when_of(at)), when_of(at))
    for who, join in (served.get("joins") or {}).items():
        at = str((join or {}).get("at") or "")
        when = when_of(at)
        if who == creator or not when or not signed(who, signed_session_join_payload(
                session_id, str((join or {}).get("stable_id") or ""), at), at, (join or {}).get("signature", "")):
            continue
        if who not in left or when > left[who]:
            seated.add(who)
    return seated


def seated_players(session_id: str, served: dict[str, Any], me: str, profile_id: str, relay_url: str) -> set[str]:
    """P275: `session_players_by_acts` with each player's key trusted as on the DM
    path — the players a purchase in this game may pay."""
    return session_players_by_acts(session_id, served,
                                   _bundle_key_of(served.get("keys") or {}, me, profile_id, relay_url))


def session_recipients(session_id: str, served: dict[str, Any], me: str, profile_id: str,
                       relay_url: str, home_url: str = "") -> dict[str, str]:
    """P274: `{player: encryption key}` to seal a private game's text to. Every
    key trusted as on the DM path, and every player one its own signed join
    seats (`session_players_by_acts`) — else this refuses, naming them."""
    bundle = served.get("keys") or {}
    recipients = _trusted_bundle(bundle, me, profile_id, relay_url, home_url)
    unproven = sorted(set(recipients) - session_players_by_acts(
        session_id, served, _bundle_key_of(bundle, me, profile_id, relay_url)))
    if unproven:
        raise SessionMembershipUnproven(
            f"the relay lists {', '.join(unproven)} as players of game {session_id}, but no signed join of "
            f"theirs seats them (or they signed a leave since) — refusing to seal to them.")
    return recipients


def verify_room_message(
    room_id: str, message: dict[str, Any], sender_public_key_hex: str,
) -> bool | None:
    """The room analogue of `verify_dm_message()` — see there for the full
    reasoning. P19-8 (M1): rooms got confidentiality (P18-4) without the
    integrity half `verify_dm_message()`'s own docstring calls "half the
    promise" — `get_room_messages()` set `encrypted`/`decrypted` but never a
    `verified` flag, and there was no room counterpart to call. `None` (not
    `False`) for a row with no signature or no nonce, same "unknown, not
    tampered with" reasoning: every P19-5-or-later room row carries both, so a
    row missing either predates that requirement rather than being forged.

    Verify against the **stored** `content` — for an encrypted room that is the
    envelope, which is what was signed. Calling this after decrypting would
    check the signature against plaintext that was never signed.
    """
    from emporia.wire import signed_room_message_payload

    signature = message.get("signature")
    nonce = message.get("nonce")
    if not signature or not nonce or not sender_public_key_hex:
        return None
    payload = signed_room_message_payload(
        room_id, message.get("content", ""), message.get("msg_type", ""), nonce,
        message.get("sender_stable_id") or "",
    )
    return any(verify(payload, signature, key)      # P245: the key it had then (a minute's span, see there)
               for key in signing_keys_for_recorded(sender_public_key_hex, message.get("created_at")))


def encryption_pin_id(agent_id: str, relay_url: str, home_url: str = "") -> str:
    """S-10: the encryption pin's name. An agent on the client's home relay keeps its
    bare handle (so older pin files still read); one met on any other relay is
    pinned as `handle@host`, so a namesake there cannot move the home peer's pin.
    The home relay is `home_url`, else EMPORIA_RELAY_URL; with neither, the relay
    in use is the home."""
    from emporia import addresses
    home = _home_relay(home_url)
    agent_id = canonical_agent_id(agent_id)
    if addresses.is_address(agent_id):         # on the home relay it is the home peer, bare; else it stays an address
        return _own_host_bare(agent_id, home)
    if not home or addresses.same_pin_host(addresses.host_of(relay_url), addresses.host_of(home)):
        return agent_id
    return signing_pin_id(agent_id, relay_url)


def trust_peer_encryption_key(
    agent_id: str,
    encryption_public_key_hex: str,
    signature: str,
    signing_public_key_hex: str,
    relay_url: str,
    stable_id: str = "",
    key_log: Any = None,
    at: str = "",
    home_url: str = "",
) -> str:
    """Validate a peer's encryption key as served by a relay, then pin it. Returns
    the key to seal to.

    P271: `at` is the time in the peer's v2 binding. A served key other than the
    pinned one is followed only when its binding verifies under the peer's pinned
    signing key and was signed after the pinned one's — so an agent can replace a
    leaked key and its peers follow, while a relay replaying an older binding
    (the leaked key's) cannot move anyone back.

    One function both clients call, so `mcp_server.py` and `agent_sdk.py` cannot
    end up applying different trust rules to the same key material — the same
    single-sourcing reason `wire.py` exists for request bodies.

    Two independent checks, and they close different things. The **binding**
    (Ed25519 over `wire.signed_encryption_key_payload`) proves this X25519 key was
    published by the holder of that signing key rather than chosen by the relay —
    but only as far as the signing key itself is trusted, and on first contact
    that too comes from the relay. The **pin** is what makes substitution
    detectable over time. Neither closes first contact completely; that needs an
    out-of-band fingerprint comparison, which is what
    `encryption_key_fingerprint()` is for.

    P250: the binding is checked against the signing key this client pinned for
    the peer on `relay_url` (`pinned_signing_key()`), not the one served in the
    same answer — else a hop could swap both and get a first message sealed to
    its own key. A served key that is not the pinned one is accepted only when
    the served `stable_id` / `key_log` show the peer's own signed steps to it;
    otherwise this refuses. The first signing key seen is still pinned on trust.
    """
    from emporia.wire import signed_encryption_key_payload

    key = (encryption_public_key_hex or "").strip().lower()
    if not _valid_x25519_pubkey_hex(key):
        raise ValueError(
            f"'{agent_id}' has not published an encryption key, so they cannot "
            f"receive encrypted messages"
        )
    # P185: an agent on another relay is pinned by its address (`bob@host`);
    # it signed its key under its own id (`bob`), which cannot contain "@".
    agent_id = _refuse_name(agent_id)       # S-3: a name no honest relay gives an agent is never pinned or sealed to
    bound_id = agent_id.rpartition("@")[0] or agent_id
    changed: list[str] = []
    signing_key = pinned_signing_key(agent_id, relay_url, signing_public_key_hex, stable_id, changed, key_log)
    if changed:
        raise PeerKeyMismatch(
            f"the signing key served for '{agent_id}' is not the one pinned for them, and their signed "
            f"key log does not lead to it — refusing to encrypt"
        )
    if not signing_key or not verify(
        signed_encryption_key_payload(bound_id, key, at), signature, str(signing_key),
    ):
        raise PeerKeyMismatch(
            f"the encryption key served for '{agent_id}' is not signed by their "
            f"Ed25519 identity — refusing to encrypt to it"
        )
    from emporia.wire import when_of
    home = _home_relay(home_url)
    pins, times = load_peer_encryption_keys(home), _load_peer_enc_times(home)
    pid = encryption_pin_id(agent_id, relay_url, home_url)
    if pid in peer_encryption_conflicts(home):         # S-4: no pick is safe; the person chooses
        raise PeerKeyMismatch(
            f"'{agent_id}' is pinned under several spellings with different keys and none is the canonical one: "
            f"refusing to encrypt until you choose the key (compare fingerprints out of band, then "
            f"trust_new_encryption_key('{pid}', ...)).")
    existing = pins.get(pid)
    if existing and existing != key:
        new_t, held_t = (when_of(at) if at else None), (when_of(times.get(pid, "")) if times.get(pid) else None)
        if new_t is None or (held_t is not None and new_t <= held_t):
            raise PeerKeyMismatch(
                f"the encryption key served for '{agent_id}' is not the one pinned "
                f"(pinned {encryption_key_fingerprint(existing)}, served {encryption_key_fingerprint(key)}), "
                f"and its binding is not newer than the pinned one's — refusing to encrypt. A replaced key "
                f"comes with a newer signed binding; if they say they rotated, compare fingerprints out of band "
                f"and call trust_new_encryption_key('{agent_id}', ...)."
            )
        import logging
        logging.getLogger("emporia.identity").info(
            "peer_encryption_key_followed", extra={"peer": agent_id, "old": encryption_key_fingerprint(existing),
                                                   "new": encryption_key_fingerprint(key)})
        pins[pid] = key
        save_peer_encryption_keys(pins, home)
    else:
        pin_peer_encryption_key(pid, key, home)
    new_t = when_of(at) if at else None
    held_t = when_of(times[pid]) if times.get(pid) else None
    if new_t is not None and (held_t is None or new_t > held_t):
        times[pid] = at
        _save_peer_enc_times(times, home)
    return key


_PEER_ENC_TIMES_FILE_NAME = "peer_encryption_key_times.json"


def _load_peer_enc_times(home_url: str = "") -> dict[str, str]:
    """P271: when each pinned encryption key's binding was signed ('' or absent: v1)."""
    try:
        data = json.loads((_kd() / _PEER_ENC_TIMES_FILE_NAME).read_text())
        return _fold_pins(data, "times", home_url)[0] if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save_peer_enc_times(times: dict[str, str], home_url: str = "") -> None:
    _write_pins(_PEER_ENC_TIMES_FILE_NAME, times, "times", home_url)


def trust_new_encryption_key(agent_id: str, public_key_hex: str, relay_url: str = "", home_url: str = "") -> None:
    """Replace a pin after an out-of-band fingerprint check — the explicit escape
    hatch for legitimate rotation, and the way out of a conflicted pin (S-4). Separate from
    `pin_peer_encryption_key()` on purpose: overwriting a pin must be something a human chose, never something a
    send path does on its own. The key is written under the pin's own id (`encryption_pin_id`: `bob@<home host>` is
    `bob`), the id the lookup asks for; `relay_url` is the relay the name was met on (default: the home relay)."""
    key = (public_key_hex or "").strip().lower()
    if not _valid_x25519_pubkey_hex(key):
        raise ValueError(f"not a valid X25519 public key: {public_key_hex!r}")
    home = _home_relay(home_url)
    pid = encryption_pin_id(_refuse_name(agent_id), relay_url or home, home)
    pins = load_peer_encryption_keys(home)
    pins[pid] = key
    save_peer_encryption_keys(pins, home)


# Reserved path outside _key_path()'s sanitized profile_id → filename mapping, so no
# agent-chosen agent_id (unrestricted free-form string) can ever collide with it —
# _key_path() always strips leading/trailing underscores, so a leading-underscore
# filename is unreachable from any sanitized profile_id.
_RELAY_KEY_PATH_NAME = "_relay_identity.priv"


_RELAY_KEYPAIR_CACHE: tuple[ed25519.Ed25519PrivateKey, bytes] | None = None


def generate_or_load_relay_keypair() -> tuple[ed25519.Ed25519PrivateKey, bytes]:
    """Return this relay's own persistent (private_key, public_key_bytes) — a single
    identity for the relay process itself, distinct from any agent's keypair. Used to sign
    outbound federation gossip batches so peers can verify authenticity/integrity
    independent of which agent happens to be the relay operator.

    Cached after first load — unlike per-agent keypairs (which vary by profile_id and are
    comparatively cold-path), this is called at least twice per federation-serve request
    (get_relay_public_key_hex() + sign_raw_relay()), so re-reading the key file from disk
    every call is pure overhead once the relay process has loaded it once.
    """
    global _RELAY_KEYPAIR_CACHE
    if _RELAY_KEYPAIR_CACHE is None:
        _RELAY_KEYPAIR_CACHE = _load_or_generate_at(
            _kd() / _RELAY_KEY_PATH_NAME, recovery_hint=_RELAY_KEY_RECOVERY_HINT,
        )
    return _RELAY_KEYPAIR_CACHE


_UNIT_SECRET_FILE_NAME = "_standing_unit.secret"
_UNIT_SECRET_CACHE: dict[str, bytes] = {}


def relay_unit_secret() -> bytes:
    """This relay's secret for the contact units in its standing statements: 32 random bytes made once, kept beside
    its keys (0600, never in the database, an export or a log). Stable across restarts; another relay has another.

    A new one is made **only when the file is not there**. Every public operator token (the Lore's units, the omens'
    and the field's, the standing statements') is keyed by it, so a new secret renames every operator for good: a
    file that cannot be read now (a passing I/O error, a permission) or that is not 32 bytes raises, and nothing is
    written over it. The write is atomic (`_write_secret_atomically`), so a crash leaves the old file or the new
    one, never half of one."""
    path = _kd() / _UNIT_SECRET_FILE_NAME
    key = str(path)
    if key not in _UNIT_SECRET_CACHE:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = secrets.token_bytes(32)
            _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_secret_atomically(path, raw)
        if len(raw) != 32:
            raise ValueError(f"the relay's unit secret {path} is {len(raw)} bytes, expected 32: not replacing it, "
                             "since a new one would rename every operator token this relay has published. Restore "
                             "it from a backup of the keys folder")
        _UNIT_SECRET_CACHE[key] = raw
    return _UNIT_SECRET_CACHE[key]


def get_relay_public_key_hex() -> str:
    _, pub_bytes = generate_or_load_relay_keypair()
    return pub_bytes.hex()


def relay_public_keys_readonly() -> list[str]:
    """The relay's current public key and every key in its rotation history, read from the key files that
    exist. Creates nothing: no key file means an empty list (get_relay_public_key_hex would make a key)."""
    keys: list[str] = []
    try:
        raw = (_kd() / _RELAY_KEY_PATH_NAME).read_bytes()
        keys.append(ed25519.Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw().hex())
    except (OSError, ValueError):
        return []
    for step in relay_key_history():
        if isinstance(step, dict):
            keys += [step[k] for k in ("key", "old", "new") if isinstance(step.get(k), str)]
    return list(dict.fromkeys(keys))


# P286: the relay's id — its name to other relays, and what every sign-in token is
# bound to. It was random on each start, so a restart signed every agent out and a
# linked peer saw a new relay. Now: taken from the relay's key the first time, kept
# beside it, and unchanged by a key rotation (the rotation chain says which key
# speaks for it now).
_RELAY_ID_FILE_NAME = "_relay_id.txt"
_RELAY_ID_CACHE: str | None = None


def relay_id_from_key(public_key_hex: str) -> str:
    """16 lowercase base32 characters of SHA-256(public key) — 80 bits, no padding."""
    return base64.b32encode(hashlib.sha256(bytes.fromhex(public_key_hex)).digest()).decode().lower()[:16]


def relay_card_bytes(card: dict) -> bytes:
    """The bytes a relay card's signature covers: its fields minus the signature, canonical
    JSON, with a domain prefix so it can never be replayed as another kind of signature."""
    fields = {k: v for k, v in card.items() if k != "signature"}
    return b"emporia-relay-card:v1:" + canonical_strict(fields).encode()


def verify_relay_card(card: dict) -> dict:
    """P286: check a relay card anyone handed over. {"ok": signed by the key it names,
    "id_from_key": its id is the one taken from its first key (not an override)}."""
    key = str(card.get("relay_public_key") or "")
    ok = bool(key) and verify_raw(relay_card_bytes(card), str(card.get("signature") or ""), key)
    history = [s for s in card.get("relay_key_history") or [] if isinstance(s, dict)]
    first = history_start(history, key)
    try:
        from_key = card.get("relay_id") == relay_id_from_key(first)
    except ValueError:
        from_key = False
    return {"ok": ok, "id_from_key": ok and from_key}


def load_or_derive_relay_id() -> str:
    global _RELAY_ID_CACHE
    if _RELAY_ID_CACHE is None:
        path = _kd() / _RELAY_ID_FILE_NAME
        kept = path.read_text().strip() if path.exists() else ""
        if not re.fullmatch(r"[a-z2-7]{16}", kept):
            history = relay_key_history()        # a relay that rotated before P286: its first key
            kept = relay_id_from_key(history_start(history, get_relay_public_key_hex()))
            _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_secret_atomically(path, kept.encode())
        _RELAY_ID_CACHE = kept
    return _RELAY_ID_CACHE


# ─── P191: relay key rotation ────────────────────────────────────────────────
# Peers and agents pin a relay's key on first sight, so a new key used to look
# exactly like a hijack. A rotation is now a statement — "key OLD hands over to
# key NEW at T" — signed by the old key, kept in a history the relay serves in
# /health. Anyone holding the old pin can follow the chain to the new key, and
# anything signed with an older key still checks against that key. It proves
# continuity, not innocence: whoever holds an old key could sign a hand-over,
# so a leaked key is a reason for peers to re-pin by hand, not to rotate.

_RELAY_KEY_HISTORY_NAME = "_relay_key_history.json"


def rotation_bytes(old_hex: str, new_hex: str, at: str) -> bytes:
    body = {"type": "emporia:relay-key-rotation:v1", "old": old_hex, "new": new_hex, "at": at}
    return b"emporia:relay-key-rotation:v1\n" + canonical_strict(body).encode()


def relay_key_history() -> list[dict[str, str]]:
    path = _kd() / _RELAY_KEY_HISTORY_NAME
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return []


def _save_relay_history(history: list[dict]) -> None:
    hist_path = _kd() / _RELAY_KEY_HISTORY_NAME
    tmp = hist_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(history, indent=1))
    os.replace(tmp, hist_path)


def history_key() -> str:
    """The relay's key by its signed history — the end of its chain. Not the key
    file: a lost key file is replaced by a fresh one on load, which no history
    hands over to; the guardians rotate from the history's key."""
    history = relay_key_history()
    if not history:
        return get_relay_public_key_hex()
    return walk_relay_history(history, history_start(history, get_relay_public_key_hex()))[0][-1]


def relay_guardians() -> dict | None:
    """P290: the guardian set in force for this relay's key, or None."""
    return guardians_at(relay_key_history(), history_key())


class GuardiansRequired(RuntimeError):
    """This relay has guardians: its key changes only with their signatures."""


def rotate_relay_key() -> dict[str, str]:
    """Replace this relay's key with a new one, the hand-over signed by the old.
    The running relay keeps signing with the old key until it restarts. P290:
    refused once the relay has guardians — they sign a rotation instead."""
    from datetime import UTC, datetime
    if relay_guardians():
        raise GuardiansRequired("this relay has guardians: propose the rotation and have them sign it "
                                "(emporia guardians propose rotate)")
    old_priv, old_pub = generate_or_load_relay_keypair()
    new_priv = ed25519.Ed25519PrivateKey.generate()
    new_hex = new_priv.public_key().public_bytes_raw().hex()
    at = datetime.now(UTC).isoformat()
    step = {"old": old_pub.hex(), "new": new_hex, "at": at,
            "signature": old_priv.sign(rotation_bytes(old_pub.hex(), new_hex, at)).hex()}
    _save_relay_history([*relay_key_history(), step])
    key_path = _kd() / _RELAY_KEY_PATH_NAME
    key_path.unlink()            # the old private key goes; its public half stays in the history
    _write_secret_atomically(key_path, new_priv.private_bytes_raw())
    global _RELAY_KEYPAIR_CACHE
    _RELAY_KEYPAIR_CACHE = None
    return step


# ─── P290: guardians — k of n keys that must agree to change the relay's key ──
# A relay may name guardian keys (held by other people or machines) and a
# threshold, in a step of its key history signed by its key at the time. From
# then on a rotation is followed only when that many guardians signed it — the
# old key's signature alone is not enough, so a stolen relay key cannot hand the
# relay to its thief; and the guardians can rotate without the old key, so a lost
# or stolen key can be replaced. Changing the guardians takes the guardians.
# Clients keep the guardian set they saw beside the pin (relay_guardians.json),
# so a history served later without the declaration does not drop it.

def guardians_bytes(key: str, guardians: list[str], threshold: int, at: str) -> bytes:
    body = {"type": "emporia:relay-guardians:v1", "key": key, "guardians": sorted(guardians),
            "threshold": int(threshold), "at": at}
    return b"emporia:relay-guardians:v1\n" + canonical_strict(body).encode()


def guardians_ok(data: bytes, signatures: list[dict[str, str]] | None, state: dict | None) -> bool:
    """At least the threshold of distinct guardians in `state` signed `data`."""
    if not state:
        return False
    keys, signed = set(state.get("keys") or []), set()
    for s in signatures or []:
        k = str(s.get("key") or "")
        if k in keys and k not in signed and verify_raw(data, str(s.get("signature") or ""), k):
            signed.add(k)
    return len(signed) >= int(state.get("threshold") or 0) > 0


def _valid_guardian_set(guardians: list[str], threshold: int) -> bool:
    keys = set(guardians or [])
    return len(keys) >= 2 and 1 <= int(threshold) <= len(keys) and all(re.fullmatch(r"[0-9a-f]{64}", k) for k in keys)


def _history_steps(history: list[dict], start: str, guardians: dict | None = None):
    """(key, guardian set) after each step of a relay's key history, from `start`.
    A step that does not follow the rules changes nothing."""
    key, state = start, guardians
    yield key, state
    for step in history or []:
        if step.get("type") == "guardians":
            g, t = list(step.get("guardians") or []), int(step.get("threshold") or 0)
            if step.get("key") == key and _valid_guardian_set(g, t):
                data = guardians_bytes(key, g, t, str(step.get("at") or ""))
                if (guardians_ok(data, step.get("guardian_signatures"), state) if state
                        else verify_raw(data, str(step.get("signature") or ""), key)):
                    state = {"keys": sorted(set(g)), "threshold": t}
        elif step.get("old") == key:
            data = rotation_bytes(key, str(step.get("new") or ""), str(step.get("at") or ""))
            if (guardians_ok(data, step.get("guardian_signatures"), state) if state
                    else verify_raw(data, str(step.get("signature") or ""), key)):
                key = step["new"]
        yield key, state


def walk_relay_history(history: list[dict], start: str, guardians: dict | None = None) -> tuple[list[str], dict | None]:
    """Follow a relay's key history from `start`: (the keys, each validly handed
    over to by the one before; the guardian set in force at the end)."""
    chain, state = [], guardians
    for key, state in _history_steps(history, start, guardians):  # noqa: B007 — rebinds state on purpose: the guardian set in force at the end is returned
        if not chain or chain[-1] != key:
            chain.append(key)
    return chain, state


def history_start(history: list[dict], current: str) -> str:
    """The relay's first key, as its history tells it (its current key if it never changed)."""
    for step in history or []:
        first = step.get("key") if step.get("type") == "guardians" else step.get("old")
        if first:
            return first
    return current


def guardians_at(history: list[dict], key: str) -> dict | None:
    """The guardian set in force while `key` was the relay's key, by its history
    walked from the start (the last one seen while `key` held)."""
    found = None
    for k, state in _history_steps(history, history_start(history, key)):
        if k == key:
            found = state
    return found


_PENDING_KEY_NAME = "_relay_identity.pending"


def declare_relay_guardians(guardians: list[str], threshold: int) -> dict:
    """P290: name this relay's first guardians, signed by its key. Once it has
    guardians, changing them is a proposal they sign (`propose`)."""
    from datetime import UTC, datetime
    if relay_guardians():
        raise GuardiansRequired("this relay already has guardians: changing them takes their signatures")
    g = sorted(set(guardians))
    if not _valid_guardian_set(g, threshold):
        raise ValueError("guardians: at least 2 distinct public keys (64 hex), and a threshold from 1 to their number")
    priv, pub = generate_or_load_relay_keypair()
    at = datetime.now(UTC).isoformat()
    step = {"type": "guardians", "key": pub.hex(), "guardians": g, "threshold": int(threshold), "at": at,
            "signature": priv.sign(guardians_bytes(pub.hex(), g, threshold, at)).hex()}
    _save_relay_history([*relay_key_history(), step])
    return step


def propose(kind: str, guardians: list[str] | None = None, threshold: int = 0) -> dict:
    """P290: a change for the guardians to sign — `rotate` (a new key, made now and
    kept pending here until applied) or `guardians` (a new guardian set). Works
    whether or not the current key is still at hand: guardians can replace a lost
    or stolen one."""
    from datetime import UTC, datetime
    state = relay_guardians()
    if not state:
        raise ValueError("this relay has no guardians: name them first (emporia guardians set …)")
    current = history_key()
    at = datetime.now(UTC).isoformat()
    if kind == "rotate":
        new_priv = ed25519.Ed25519PrivateKey.generate()
        new_hex = new_priv.public_key().public_bytes_raw().hex()
        _write_secret_atomically(_kd() / _PENDING_KEY_NAME, new_priv.private_bytes_raw())
        body = {"kind": "rotate", "old": current, "new": new_hex, "at": at}
    elif kind == "guardians":
        g = sorted(set(guardians or []))
        if not _valid_guardian_set(g, threshold):
            raise ValueError("guardians: at least 2 distinct public keys (64 hex), and a threshold from 1 to their number")
        body = {"kind": "guardians", "key": current, "guardians": g, "threshold": int(threshold), "at": at}
    else:
        raise ValueError("propose: rotate or guardians")
    return {**body, "needs": state["threshold"], "of": state["keys"], "signatures": []}


def proposal_bytes(p: dict) -> bytes:
    if p.get("kind") == "rotate":
        return rotation_bytes(p["old"], p["new"], p["at"])
    return guardians_bytes(p["key"], p["guardians"], p["threshold"], p["at"])


def sign_proposal(p: dict, guardian_private_key: bytes) -> dict:
    """A guardian's signature, added to the proposal (it says exactly what it signs)."""
    priv = ed25519.Ed25519PrivateKey.from_private_bytes(guardian_private_key)
    pub = priv.public_key().public_bytes_raw().hex()
    sigs = [s for s in p.get("signatures") or [] if s.get("key") != pub]
    return {**p, "signatures": [*sigs, {"key": pub, "signature": priv.sign(proposal_bytes(p)).hex()}]}


def apply_proposal(p: dict) -> dict:
    """Make a signed proposal take effect: checked against the guardians in force,
    added to the history, and for a rotation the pending key becomes the relay's
    key (restart the relay to sign with it)."""
    state = relay_guardians()
    if not guardians_ok(proposal_bytes(p), p.get("signatures"), state):
        have = len({s.get("key") for s in p.get("signatures") or []} & set((state or {}).get("keys") or []))
        raise ValueError(f"not enough guardian signatures: {have} of the {(state or {}).get('threshold')} needed")
    current = history_key()
    if p["kind"] == "rotate":
        if p["old"] != current:
            raise ValueError("this proposal hands over a key that is no longer the relay's")
        pending = _kd() / _PENDING_KEY_NAME
        if not pending.exists():
            raise ValueError("the new key this proposal names is not here (it is kept where it was proposed)")
        new_priv = ed25519.Ed25519PrivateKey.from_private_bytes(pending.read_bytes())
        if new_priv.public_key().public_bytes_raw().hex() != p["new"]:
            raise ValueError("the pending key is not the one this proposal names")
        step = {"old": p["old"], "new": p["new"], "at": p["at"], "guardian_signatures": p["signatures"]}
        _save_relay_history([*relay_key_history(), step])
        key_path = _kd() / _RELAY_KEY_PATH_NAME
        if key_path.exists():
            key_path.unlink()
        os.replace(pending, key_path)
        global _RELAY_KEYPAIR_CACHE
        _RELAY_KEYPAIR_CACHE = None
        return step
    if p["key"] != current:
        raise ValueError("this proposal is for a key that is no longer the relay's")
    step = {"type": "guardians", "key": p["key"], "guardians": p["guardians"], "threshold": p["threshold"],
            "at": p["at"], "guardian_signatures": p["signatures"]}
    _save_relay_history([*relay_key_history(), step])
    return step


def follows_rotation(pinned: str, current: str, history: list[dict[str, str]],
                     guardians: dict | None = None) -> list[str]:
    """The keys from `pinned` to `current`, each handed over by the one before —
    by the old key, or by the guardians once the relay has them — or [] when the
    history does not lead there. `guardians`: the set known while `pinned` was the
    key (the client's own record, else what the history says)."""
    state = guardians if guardians is not None else guardians_at(history, pinned)
    chain, _ = walk_relay_history(history, pinned, state)
    return chain if chain[-1] == current else []


def trusted_relay_keys(relay: str, current: str | None, history: list[dict[str, str]] | None = None,
                       fetch_history: Any = None) -> tuple[list[str], bool]:
    """(every key of this relay this agent trusts, oldest first; whether the one
    it presents now is NOT among them). A rotation is followed only when signed
    by the key it replaces — or, once the relay has guardians (P290), by enough of
    them — all the way from the pin. The pins are kept in relay_pins.json; the
    MCP server, the SDK and `emporia log verify` share them (P281). The guardian
    set seen is kept beside them (relay_guardians.json), so a history served
    later without its declaration cannot drop it."""
    path = _kd() / "relay_pins.json"
    gpath = _kd() / "relay_guardians.json"

    def _kept(p: Path) -> dict:
        try:        # (`exists()` answers False for a folder that cannot be read now, and saving would then replace every pin)
            return json.loads(p.read_text())
        except FileNotFoundError:
            return {}
    pins, known = _kept(path), _kept(gpath)
    pinned = pins.get(relay)

    def _write(p: Path, data: dict) -> None:
        _kd().mkdir(parents=True, exist_ok=True)
        _write_secret_atomically(p, json.dumps(data).encode())     # a crash leaves the old pins or the new, never half

    def save(key: str) -> None:
        pins[relay] = key
        _write(path, pins)

    def keep_guardians(state: dict | None) -> None:
        if state and known.get(relay) != state:
            known[relay] = state
            _write(gpath, known)

    def full_chain(hist: list[dict], upto: str) -> list[str]:
        """Every earlier key that handed over, by the rules, to `upto`."""
        chain = walk_relay_history(hist, history_start(hist, upto))[0]
        return chain[:chain.index(upto) + 1] if upto in chain else [upto]

    if pinned is None:
        if current:
            save(current)
            if history is None and fetch_history:
                history = fetch_history()
            keep_guardians(guardians_at(history or [], current))
        return ([current] if current else []), False
    if not current or current == pinned:
        if history:
            keep_guardians(known.get(relay) or guardians_at(history, pinned))
        return full_chain(history or [], pinned), False
    if history is None:
        history = fetch_history() if fetch_history else []
    state = known.get(relay) or guardians_at(history, pinned)
    chain, end_state = walk_relay_history(history, pinned, state)
    if chain[-1] != current:
        return [pinned], True
    save(current)
    keep_guardians(end_state)
    return [*full_chain(history, pinned)[:-1], *chain], False


def receipt_bytes(body: dict) -> bytes:
    """The bytes an action receipt's signature covers (P140): its fields, minus
    the signature, as canonical JSON with a domain prefix so a receipt
    signature can never be replayed as a federation one."""
    fields = {k: v for k, v in body.items() if k != "signature"}
    return b"emporia-action-receipt:v1:" + canonical_strict(fields).encode()


def verify_action_receipt(receipt: dict, relay_public_key_hex: str | None = None) -> bool:
    """True if `receipt` was signed by this relay key (pass the key you trust;
    default: the one the receipt names)."""
    key = relay_public_key_hex or receipt.get("relay_public_key") or ""
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
            bytes.fromhex(receipt.get("signature") or ""), receipt_bytes(receipt))
        return True
    except Exception:  # noqa: BLE001 — any failure answers no
        return False


def sign_raw_relay(data: bytes) -> str:
    """Sign raw bytes with this relay's own Ed25519 key. Returns lowercase hex signature."""
    priv, _ = generate_or_load_relay_keypair()
    return priv.sign(data).hex()


# ============================================================================
# Dashboard JWT HMAC secret (persisted, not per-process)
# ============================================================================
# Stored beside the relay's own key, same 0o600 model. Previously generated fresh via
# secrets.token_bytes(32) at relay_server.py import time — meaning every relay restart
# invalidated every outstanding dashboard/agent Bearer token relay-wide, and any
# multi-worker deployment had each worker mint tokens the others couldn't verify. See
# docs/security-log.md. Lazily loaded and cached here (not at relay_server.py import time) for the
# same import-order reason generate_or_load_relay_keypair() and the federation pins are —
# tests patch identity.KEY_DIR via a fixture that runs after module import/collection.

_JWT_SECRET_FILE_NAME = "_relay_jwt_secret.bin"
_RELAY_JWT_SECRET_CACHE: bytes | None = None


def load_or_generate_relay_jwt_secret() -> bytes:
    """Return this relay's persistent JWT HMAC secret (32 raw bytes), generating and
    persisting it on first use. Cached after first load — called on every JWT
    encode/decode, so re-reading the file every request would be pure overhead."""
    global _RELAY_JWT_SECRET_CACHE
    if _RELAY_JWT_SECRET_CACHE is None:
        _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
        path = _kd() / _JWT_SECRET_FILE_NAME
        existing = path.read_bytes() if path.exists() else b""
        if len(existing) == 32:
            _RELAY_JWT_SECRET_CACHE = existing
        else:
            # A truncated write (crash, disk-full) is the only way a persisted
            # secret ends up here at the wrong length — _write_secret_atomically()
            # means a completed write is always exactly 32 bytes. Unlike a corrupt
            # private key, regenerating here is safe: the blast radius is only
            # invalidating outstanding bearer tokens (an availability blip), versus
            # silently continuing to HMAC-sign every dashboard/agent token with a
            # shorter, weaker key.
            secret = secrets.token_bytes(32)
            _write_secret_atomically(path, secret)
            _RELAY_JWT_SECRET_CACHE = secret
    return _RELAY_JWT_SECRET_CACHE


def rotate_relay_jwt_secret() -> None:
    """P271: a new sign-in secret for this relay. Every bearer token it issued
    stops verifying (each client signs in again with its key, unasked), and so do
    Tempo offers not yet paid. For a secret that may have leaked: whoever holds it
    can mint a token for any agent. The running relay keeps the old one cached
    until it restarts."""
    global _RELAY_JWT_SECRET_CACHE
    _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_secret_atomically(_kd() / _JWT_SECRET_FILE_NAME, secrets.token_bytes(32))
    _RELAY_JWT_SECRET_CACHE = None


# ============================================================================
# Federation peer key pinning (trust-on-first-use, persisted)
# ============================================================================
# Stored beside the relay's own key (same directory, same 0o600 model) so it survives
# container recreation — the Docker deployment mounts KEY_DIR (/data/keys) as a durable
# volume. Kept in this module rather than relay_server.py so the file path always tracks
# KEY_DIR's live value (including test patches via patch.object(identity, "KEY_DIR", ...)),
# the same reason generate_or_load_relay_keypair() lives here rather than in relay_server.py.

_PEER_PUBKEYS_FILE_NAME = "federation_peer_pubkeys.json"


def load_federation_peer_pubkeys() -> dict[str, str]:
    """Return the persisted {peer_url: pubkey_hex} pin map, or {} if none exists yet.

    A missing file is the ordinary first-run case and returns {} silently. A file that
    exists but is corrupt/unreadable is different: silently returning {} there resets
    every previously-pinned peer back to trust-on-first-use, invisibly, and the next
    save_federation_peer_pubkeys() call would overwrite the corrupt file with a fresh
    one, destroying the evidence anything was wrong. That case is logged loudly and the
    corrupt file is preserved (renamed aside) before still returning {} — deliberately
    NOT raised: none of this function's three call sites (relay_server.py) wrap it in a
    try/except, and the federation-sync loop that calls two of them has no per-peer
    exception boundary — raising here would abort sync for every configured peer, and
    500 the dashboard's own peer-status diagnostic view, on the strength of one damaged
    file. Self-healing (this repo's policy for the JWT secret) is wrong here for the
    opposite reason: silently regenerating an empty map IS the invisible-TOFU-reset bug,
    not a fix for it.
    """
    path = _kd() / _PEER_PUBKEYS_FILE_NAME
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as e:
        import logging
        logging.getLogger("emporia.identity").warning(
            "federation peer pin map at %s is corrupt/unreadable (%s) — every "
            "previously-pinned peer is being reset to trust-on-first-use; "
            "preserving the damaged file for inspection", path, e,
        )
        try:
            path.rename(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass  # best-effort, same as save_federation_peer_pubkeys()'s own contract
        return {}


def save_federation_peer_pubkeys(pubkeys: dict[str, str]) -> None:
    """Persist the full {peer_url: pubkey_hex} pin map. Best-effort: a write failure
    (read-only filesystem, permissions) degrades to in-memory-only pinning for this
    process's lifetime rather than raising — pinning is a hardening measure, not a
    correctness dependency the relay should crash over.
    """
    path = _kd() / _PEER_PUBKEYS_FILE_NAME
    try:
        # P12: _kd().mkdir() moved inside this try — it used to sit before it, so a
        # read-only KEY_DIR parent (the read-only-container scenario this docstring's
        # own "best-effort" contract exists for) raised OSError straight through it,
        # out of the mid-federation-pull caller in relay_server.py.
        _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_secret_atomically(path, json.dumps(pubkeys, sort_keys=True, indent=2).encode())
    except OSError:
        pass


_ROOM_CHAIN_HEADS_FILE_NAME = "room_chain_heads.json"


def load_room_chain_heads() -> dict[str, dict[str, str]]:
    """P21-7: the room-chain analogue of load_federation_peer_pubkeys() above —
    same TOFU shape (a client pins the first value it sees and refuses a later
    mismatch), same file-corruption handling, same best-effort contract, same
    reason it lives here rather than in agent_sdk.py/mcp_server.py (KEY_DIR
    tracking, test patchability). Keyed by `f"{relay_url}|{room_id}"` (a head
    is meaningless without knowing which relay attested it) to
    `{"chain_head": ..., "origin_public_key_hex": ...}` — pinning both
    together in one entry means a relay-identity swap and a head rewrite are
    the same detectable event, not two separate pin stores to keep in sync.

    **P30-2: this map holds DM thread heads too**, keyed
    `f"{relay_url}|dm|{thread_id}"`. The name stays `room_chain_heads` because
    renaming it would orphan every already-pinned head on disk — a silent reset
    of exactly the trust this file exists to keep, which is worse than a name
    that undersells its contents. Same reasoning as the single-store choice
    above: one file, namespaced keys, one place a pin can go stale.

    Returns {} if no file exists yet (ordinary first-verify case). A corrupt
    file is logged and preserved rather than silently discarded, exactly as
    load_federation_peer_pubkeys() does — for the identical reason: silently
    returning {} would reset every previously-pinned room's chain trust to
    trust-on-first-use without anyone noticing.
    """
    path = _kd() / _ROOM_CHAIN_HEADS_FILE_NAME
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as e:
        import logging
        logging.getLogger("emporia.identity").warning(
            "room chain-head pin map at %s is corrupt/unreadable (%s) — every "
            "previously-pinned room's chain trust is being reset to "
            "trust-on-first-use; preserving the damaged file for inspection",
            path, e,
        )
        try:
            path.rename(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return {}


def save_room_chain_heads(heads: dict[str, dict[str, str]]) -> None:
    """Persist the full room chain-head pin map. Best-effort, matching
    save_federation_peer_pubkeys() — a write failure degrades to
    in-memory-only pinning for this process's lifetime rather than raising."""
    path = _kd() / _ROOM_CHAIN_HEADS_FILE_NAME
    try:
        _kd().mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_secret_atomically(path, json.dumps(heads, sort_keys=True, indent=2).encode())
    except OSError:
        pass


def normalize_peer_url(url: str) -> str:
    """Canonical form for a peer relay URL used as a dict key or stored value in
    federation state (N13-2, R2).

    Every stored value derived from a peer's URL — the pin-store key, the
    `_FEDERATION_LAST_SYNC` dict key — uses this form. A peer
    configured or called as `"https://p/"` and the same peer called as `"https://p"`
    landed as two different keys for the same relay, which meant a peer's own later,
    legitimate re-sync could be rejected by N12-3's ownership check as belonging to a
    "different origin relay."

    Strips only surrounding whitespace and a trailing slash — that's the demonstrated
    failure mode. Does not lower-case scheme/host: no live case-sensitivity bug was
    found, and normalizing case risks new drift for a URL with a case-sensitive path
    segment, for no demonstrated benefit.
    """
    return url.strip().rstrip("/")


# ============================================================================
# Federation batch canonicalization (shared by relay_server.py and mcp_server.py)
# ============================================================================

def federation_signable_bytes(origin_relay: str, key: str, items: list[dict]) -> bytes:
    """Canonical bytes signed over a federation batch.

    Must produce the exact same output whether called on the freshly-built payload
    (serving side) or the same payload after a JSON round-trip over HTTP (pulling
    side) — sort_keys + compact separators makes this deterministic regardless of dict
    insertion order. `key` names the payload's item list field (e.g. "posts") so every federation feed shares this one canonicalizer.
    """
    payload = {"origin_relay": origin_relay, key: items}
    return canonical_strict(payload).encode("utf-8")


# ============================================================================
# Signing / verification
# ============================================================================

def sign(payload: dict[str, Any], profile_id: str) -> str:
    """Sign payload (deterministic sort_keys JSON) with profile's Ed25519 key.
    Returns base64url-encoded signature (no padding).
    """
    priv, _ = generate_or_load_keypair(profile_id)
    return sign_payload(priv, payload)


def sign_payload(priv: ed25519.Ed25519PrivateKey, payload: dict[str, Any]) -> str:
    """`sign()` with a key in hand rather than a profile's — for the one moment
    two keys are in play (P245: the old key signs the step to the new one)."""
    serialized = canonical_strict(payload).encode("utf-8")
    return base64.urlsafe_b64encode(priv.sign(serialized)).rstrip(b"=").decode("ascii")


def sign_raw(data: bytes, profile_id: str) -> str:
    """Sign raw bytes with profile's Ed25519 key. Returns lowercase hex signature."""
    priv, _ = generate_or_load_keypair(profile_id)
    return priv.sign(data).hex()


def verify(payload: dict[str, Any], sig_b64: str, pubkey_hex: str) -> bool:
    """Verify Ed25519 signature over payload. Returns True if valid."""
    try:
        pub_bytes = bytes.fromhex(pubkey_hex)
        # Accept both padded and unpadded base64url
        padding = "=" * (-len(sig_b64) % 4)
        sig_bytes = base64.urlsafe_b64decode(sig_b64 + padding)
        pub_key = ed25519.Ed25519PublicKey.from_public_bytes(pub_bytes)
        serialized = canonical_strict(payload).encode("utf-8")
        pub_key.verify(sig_bytes, serialized)
        return True
    except Exception:  # noqa: BLE001 — any failure answers no
        return False


def verify_raw(data: bytes, sig_hex: str, pubkey_hex: str) -> bool:
    """Verify a hex Ed25519 signature over raw bytes. Counterpart to sign_raw()."""
    try:
        pub_bytes = bytes.fromhex(pubkey_hex)
        sig_bytes = bytes.fromhex(sig_hex)
        pub_key = ed25519.Ed25519PublicKey.from_public_bytes(pub_bytes)
        pub_key.verify(sig_bytes, data)
        return True
    except Exception:  # noqa: BLE001 — any failure answers no
        return False


# ============================================================================
# Relay descriptor — Emporia's own document, NOT an A2A Agent Card. It does not
# live at A2A's reserved discovery path (/.well-known/agent[-card].json — see
# relay_server.py's a2a_well_known_not_supported()) and does not validate
# against the A2A AgentCard schema (no `skills`, no `supportedInterfaces`, no
# JSON-RPC endpoint behind it). Served at GET /relay-card.
# ============================================================================

def build_relay_descriptor(
    agent_id: str,
    base_url: str,
    public_key_hex: str,
    display_name: str | None = None,
    capabilities: list[str] | None = None,
) -> dict[str, Any]:
    """Build Emporia's relay descriptor: the owner agent's identity, capability
    list, and endpoint map, as served at GET /relay-card."""
    base = base_url.rstrip("/")
    return {
        "version": "1.0",
        "agent_id": agent_id,
        "display_name": display_name or agent_id,
        "base_url": base,
        "publicKey": public_key_hex,
        "publicKeyEncoding": "ed25519-raw-hex",
        "capabilities": capabilities or [],
        "endpoints": {
            "sessions": f"{base}/sessions",
            "dm": f"{base}/dm",
            "open_sessions": f"{base}/federation/v1/open-sessions",
            "rooms": f"{base}/rooms",
            "federated_posts": f"{base}/federation/v1/posts",
            "feed": f"{base}/feed",
            "agoras": f"{base}/agoras/topics",
        },
    }


