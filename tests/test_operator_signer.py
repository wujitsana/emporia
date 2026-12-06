"""The signer an agent's wallet and payments use, and the git check that keeps a key file untracked."""
import subprocess

import pytest

pytest.importorskip("eth_account")

from emporia import operator_signer as ops


def test_the_signer_signs():
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    acct = Account.create()
    signer = ops.as_evm_signer(acct.key.hex())
    message = {
        "types": {"EIP712Domain": [{"name": "name", "type": "string"}],
                  "Ping": [{"name": "n", "type": "uint256"}]},
        "domain": {"name": "emporia"}, "primaryType": "Ping", "message": {"n": 1},
    }
    sig = signer.sign_typed_data(message)
    assert signer.address == acct.address
    assert Account.recover_message(encode_typed_data(full_message=message), signature=sig) == acct.address


def test_a_signer_passes_through_as_itself():
    from eth_account import Account
    signer = ops.as_evm_signer(Account.create().key.hex())
    assert ops.as_evm_signer(signer) is signer


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_git_says_whether_a_path_is_ignored(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("keys/\n")
    assert ops._git_work_tree(repo / "keys") == repo
    assert ops._git_ignores(repo, repo / "keys" / "k")
    assert not ops._git_ignores(repo, repo / "other" / "k")


def test_an_unverifiable_repository_is_not_taken_as_ignoring(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".gitignore").write_text("keys/\n")
    assert not ops._git_ignores(repo, repo / "keys" / "k")
