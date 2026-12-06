"""Signers for key-held transactions: the wallet an agent holds, and Tempo and x402 payments.

`LocalKeySigner` holds a secp256k1 key in this process and signs typed data and transactions with it.
`as_evm_signer` turns a hex key into one (a signer passes through), so a key held by a back end signs
the same way as one held here. `_git_work_tree` and `_git_ignores` let the wallet code check that a key
file is never written where git could track it.

`eth-account` comes from the `x402` extra; it is imported only when a signer is made.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class LocalKeySigner:
    """A secp256k1 key held by this process. Never logged, never returned."""

    _account: object

    @property
    def address(self) -> str:
        return self._account.address

    @property
    def backend(self) -> str:
        return "env"

    def sign_typed_data(self, full_message: dict) -> str:
        return "0x" + bytes(self._account.sign_typed_data(full_message=full_message).signature).hex()

    def sign_transaction(self, tx: dict) -> bytes:
        return bytes(self._account.sign_transaction(tx).raw_transaction)


def as_evm_signer(key):
    """P293: a private key (hex) as a signer; a signer as itself. What the payment
    modules take, so a key held by a back end signs the same way as one here."""
    if isinstance(key, (str, bytes)):
        from eth_account import Account
        return LocalKeySigner(Account.from_key(key))
    return key


def _git_work_tree(path: Path) -> Path | None:
    """The git working tree `path` sits inside, if any."""
    for parent in (path, *path.parents):
        if (parent / ".git").exists():
            return parent
    return None


def _git_ignores(repo: Path, path: Path) -> bool:
    """Does git itself say `path` is ignored in `repo`? False when it cannot
    say — no git binary, not a real repository — since an unverified "probably
    ignored" is exactly how a key gets committed."""
    import subprocess

    try:
        return subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "-q", str(path)],
            capture_output=True, timeout=10,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
