"""W0-F4: the canonical-JSON copies, proven byte for byte on one corpus.

Seven modules each held a `canonical` (or `_canonical`, `canonical_json`). Their bytes are signed, hashed and
chained, so a copy is merged into `emporia/canonical.py` only when it is the same function. They fall into three
families, and the families are NOT the same function:

* lenient (`json.dumps(sort_keys, compact, default=str)`, ASCII-escaped): `agreed`, `game_export`.
* strict (the same without `default=str`, so a non-JSON value raises): `commit_reveal`, `pledges`, and `translog`
  (which returns those bytes, UTF-8 encoded).
* utf8 (strict, `ensure_ascii=False`, so a non-ASCII character is written as itself): `room_post`,
  `signer_backends`.

On JSON-native ASCII values all three agree. They differ on a non-ASCII string (utf8 vs the other two) and on a
value JSON cannot hold (lenient writes `str(value)`, strict raises). Each family keeps its own function, because
changing a family's behavior would change signed bytes.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from emporia import agreed, canonical, commit_reveal, game_export, pledges, room_post, signer_backends, translog

# The reference text of each family: the code the copies held before they were merged.
def _lenient(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), default=str)


def _strict(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def _utf8(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


ASCII_CORPUS = [
    None, True, False, 0, -1, 7, 2**53, 1.5, -0.25, 1e21, "", "plain", 'quote " and \\ slash', "line\nbreak\ttab",
    [], {}, [1, "a", None], {"b": 1, "a": 2}, {"z": {"y": [3, 2, 1], "x": {"w": None}}, "a": []},
    {"3": 1, "10": 2, "2": 3}, {"agent": "a" * 64, "nonce": "0" * 32, "move": {"bid": [1, 2, 3]}},
    {"kind": "note", "label": "hi", "text": "a < b & c > d", "tags": [["t", "x"]], "reply_to": None},
]
UNICODE_CORPUS = ["é", "日本語", "emoji \U0001F600", {"label": "Ünï", "text": "naïve café"}, [" ", "\u0000"]]
NON_JSON_CORPUS = [{1, 2}, {"when": object}, {"n": {"a"}}]

STRICT_COPIES = {
    "commit_reveal.canonical": commit_reveal.canonical,
    "pledges._canonical": pledges._canonical,
    "translog.canonical": lambda v: translog.canonical(v).decode(),
}
LENIENT_COPIES = {"agreed.canonical": agreed.canonical, "game_export.canonical": game_export.canonical}
UTF8_COPIES = {"room_post.canonical": room_post.canonical, "signer_backends.canonical_json": signer_backends.canonical_json}


@pytest.mark.parametrize("value", ASCII_CORPUS + UNICODE_CORPUS)
def test_each_family_matches_its_reference_bytes(value):
    for name, fn in LENIENT_COPIES.items():
        assert fn(value) == _lenient(value), name
    for name, fn in STRICT_COPIES.items():
        assert fn(value) == _strict(value), name
    for name, fn in UTF8_COPIES.items():
        assert fn(value) == _utf8(value), name


@pytest.mark.parametrize("value", ASCII_CORPUS)
def test_all_seven_agree_on_ascii_json(value):
    outs = {n: fn(value) for d in (LENIENT_COPIES, STRICT_COPIES, UTF8_COPIES) for n, fn in d.items()}
    assert len(set(outs.values())) == 1, outs


@pytest.mark.parametrize("value", UNICODE_CORPUS)
def test_the_utf8_family_differs_on_non_ascii(value):
    assert _utf8(value) != _strict(value)           # why room_post and signer_backends are not merged with the rest
    assert _lenient(value) == _strict(value)


@pytest.mark.parametrize("value", NON_JSON_CORPUS)
def test_lenient_writes_what_strict_refuses(value):
    for name, fn in LENIENT_COPIES.items():
        assert isinstance(fn(value), str), name
    for fn in [*STRICT_COPIES.values(), *UTF8_COPIES.values()]:
        with pytest.raises(TypeError):
            fn(value)


def test_the_merged_functions_are_the_ones_the_modules_use():
    assert agreed.canonical is canonical.canonical_lenient and game_export.canonical is canonical.canonical_lenient
    assert commit_reveal.canonical is canonical.canonical_strict and pledges._canonical is canonical.canonical_strict
    assert room_post.canonical is canonical.canonical_utf8 and signer_backends.canonical_json is canonical.canonical_utf8
    assert translog.canonical(ASCII_CORPUS[-1]) == canonical.canonical_strict(ASCII_CORPUS[-1]).encode()


def test_digests_of_the_corpus_are_pinned():
    """The bytes themselves, so a change to any family shows here and not in a signature that stops verifying."""
    fam = {"lenient": _lenient, "strict": _strict, "utf8": _utf8}
    got = {}
    for name, fn in fam.items():
        blob = "\n".join(fn(v) for v in ASCII_CORPUS + UNICODE_CORPUS)
        got[name] = hashlib.sha256(blob.encode()).hexdigest()
    assert got["lenient"] == got["strict"] != got["utf8"]
    assert got == PINNED


PINNED = {
    "lenient": "76c0dd5d80613d385253a62f9bf67f681b271b27abdea1990924ffd0f4a24179",
    "strict": "76c0dd5d80613d385253a62f9bf67f681b271b27abdea1990924ffd0f4a24179",
    "utf8": "bcd32911559589dcb7f9e86fe1704f5c49d8596e07ad0bcd34ec37cbf35f2967",
}
